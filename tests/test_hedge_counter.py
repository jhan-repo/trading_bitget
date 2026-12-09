"""첫 물타기 체결 때 반대 방향 진입, 이후에는 물타기 중지와 비중 이동."""
from __future__ import annotations

import asyncio

import pytest

from core.data import database as db
from strategies.strategy_01_grid_martingale.grid_martingale import GridMartingaleStrategy
from strategies.strategy_01_grid_martingale.hedge_cycle import (
    CycleView,
    adverse_allowed,
    counter_side_on_adverse_fill,
    decide,
    first_base_adverse_fill,
    profit_side,
    shift_pair,
)
from tests.test_scale_entry_bar import _drain
from tests.test_strategy_live_flow import FakeRest, _config, _wait_for, reset_shared


def _counter(**overrides: object) -> str:
    base = dict(
        filled_side="long",
        entries_before=1,
        other_qty=0.0,
        paused=False,
        other_enabled=True,
        fill_kind="adverse",
        at_base_interval=True,
        long_margin=10.0,
        short_margin=0.0,
        extra_margin=10.0,
        investment=100.0,
    )
    base.update(overrides)
    return counter_side_on_adverse_fill(**base)  # type: ignore[arg-type]


def test_first_base_adverse_fill_opens_the_other_side() -> None:
    assert first_base_adverse_fill("long", 1, "adverse", True) is True
    assert _counter() == "short"
    assert _counter(filled_side="short", short_margin=10.0, long_margin=0.0) == "long"


def test_counter_is_skipped_when_already_hedged_paused_or_disabled() -> None:
    assert _counter(other_qty=0.001) == ""
    assert _counter(paused=True) == ""
    assert _counter(other_enabled=False) == ""


def test_counter_is_the_first_loss_add_even_after_a_chase() -> None:
    """추격이 먼저 체결돼 진입 횟수가 2여도, 첫 손실 물타기면 반대를 연다."""
    assert _counter(entries_before=0) == ""
    assert _counter(entries_before=2, adverse_before=0) == "short"
    assert _counter(
        filled_side="short", entries_before=2, adverse_before=0,
        short_margin=10.0, long_margin=0.0,
    ) == "long"
    assert _counter(entries_before=2, adverse_before=1) == ""
    assert _counter(fill_kind="chase") == ""
    assert _counter(fill_kind="") == ""
    # 간격이 기본이 아니어도 첫 손실 물타기면 연다.
    assert _counter(at_base_interval=False) == "short"
    assert first_base_adverse_fill("long", 2, "adverse", True, 0) is True
    assert first_base_adverse_fill("long", 2, "adverse", True, 1) is False


def test_counter_respects_the_margin_limit() -> None:
    assert _counter(long_margin=80.0, extra_margin=30.0, investment=100.0) == ""
    assert _counter(extra_margin=0.0) == ""
    # 투자금이 없으면 한도 검사 없이 연다 (다른 신규 진입과 같다).
    assert _counter(investment=0.0, long_margin=10_000.0, extra_margin=10.0) == "short"


def test_solo_under_bars_do_not_open_the_other_side() -> None:
    solo = CycleView(
        long_qty=0.0016, short_qty=0.0,
        long_entries=1, under_long=5, confirm_bars=3,
        long_net=-1.0, stage="final", trend="bullish",
        adverse_martingale=True, max_entries=8,
    )
    winner, loser, active = shift_pair(solo)
    assert (winner, loser, active) == ("", "", False)
    assert adverse_allowed(solo, "long", active) is False
    plain = CycleView(
        long_qty=0.0016, short_qty=0.0,
        long_entries=1, under_long=5, confirm_bars=3,
        long_net=-1.0, adverse_martingale=True, max_entries=8,
    )
    assert shift_pair(plain) == ("", "", False)
    assert adverse_allowed(plain, "long", False) is True


def test_under_bars_still_shift_when_both_sides_are_open() -> None:
    both = CycleView(
        long_qty=0.002, short_qty=0.001,
        long_entries=2, short_entries=1,
        under_long=3, confirm_bars=3,
        long_net=-2.0, short_net=-0.2,
        max_entries=8,
    )
    winner, loser, active = shift_pair(both)
    assert active is True
    assert winner == "short" and loser == "long"


def test_adverse_add_stops_once_both_sides_are_open() -> None:
    both = CycleView(
        long_qty=0.002, short_qty=0.001,
        long_entries=2, short_entries=1,
        long_adverse_hit=True, adverse_martingale=True,
        long_net=-1.0, short_net=-0.2,
        max_entries=8,
    )
    assert adverse_allowed(both, "long", False) is False
    assert decide(both).action != "adverse_add"

    solo = CycleView(
        long_qty=0.002, short_qty=0.0,
        long_entries=1, long_adverse_hit=True,
        adverse_martingale=True, max_entries=8,
    )
    assert adverse_allowed(solo, "long", False) is True
    assert decide(solo).action == "adverse_add"


def test_profit_side_scales_until_net_flips_then_only_trims_the_loser() -> None:
    assert profit_side(CycleView(long_qty=1, short_qty=1, long_net=-1, short_net=-0.2)) == ""
    assert profit_side(CycleView(long_qty=1, short_qty=1, long_net=-2, short_net=1)) == "short"

    before = CycleView(
        price=90.0,
        long_qty=1.0, short_qty=0.4,
        long_entries=2, short_entries=1,
        long_net=-3.0, short_net=1.0,
        scale_hit=True,
        partial_close_ratio=0.5,
        max_entries=8,
        investment=100.0,
        winner_add_margin=5.0,
        chase_adds=True,
    )
    opening = decide(before)
    assert opening.action == "scale"
    assert opening.winner == "short" and opening.loser == "long"
    assert opening.reduce_loser is True and opening.add_winner is True
    assert opening.net_with_winner is False

    after = CycleView(
        price=80.0,
        long_qty=0.4, short_qty=1.2,
        long_entries=2, short_entries=2,
        long_net=-1.0, short_net=4.0,
        scale_hit=True,
        partial_close_ratio=0.5,
        max_entries=8,
        investment=100.0,
        winner_add_margin=5.0,
        chase_adds=True,
    )
    trimming = decide(after)
    assert trimming.action == "scale"
    assert trimming.reduce_loser is True and trimming.add_winner is False
    assert trimming.net_with_winner is True

    chasing = decide(CycleView(
        price=80.0,
        long_qty=0.4, short_qty=1.2,
        long_entries=2, short_entries=2,
        long_net=-1.0, short_net=4.0,
        short_chase_hit=True,
        scale_hit=False,
        max_entries=8,
        investment=100.0,
        winner_add_margin=5.0,
        chase_adds=True,
    ))
    assert chasing.action == "chase_add"
    assert chasing.action_side == "short"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    import strategies.strategy_01_grid_martingale.grid_martingale as gm
    monkeypatch.setattr(gm, "_SYNC_QUIET_SEC", 0.05)
    monkeypatch.setattr(gm, "_SYNC_INTERVAL_SEC", 10_000.0)
    reset_shared(60_000.0)
    return tmp_path


def _hedge_config(rest: FakeRest, **grid: object) -> dict:
    cfg = _config(rest)
    cfg["leverage"] = 10
    cfg["investment_usdt"] = 1_000.0
    cfg["grid"]["first_entry_usdt"] = 10.0
    cfg["grid"]["first_entry_unit"] = "cost-usdt"
    cfg["grid"]["base_interval"] = 0.06
    cfg["grid"]["winner_add_interval"] = 0.06
    cfg["grid"]["lot_multiplier"] = 1.2
    cfg["grid"]["profit_trail"] = False
    cfg["grid"]["basket_sl"] = 0.0
    cfg["grid"]["basket_tp"] = 5.0
    cfg["trend"] = {"confirm_bars": 3, "partial_close_ratio": 0.5}
    cfg["grid"].update(grid)
    return cfg


def test_first_adverse_fill_opens_short_at_the_first_entry_size(env) -> None:
    async def scenario() -> None:
        await db.init(str(env / "hedge.db"))
        rest = FakeRest()
        rest.price = 60_000.0
        strat = GridMartingaleStrategy(_hedge_config(rest))
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat.is_active and strat._awaiting_entry)
            shared_px(60_000.0)
            from ui import state as shared
            shared.update_state(cmd_start_long=True, last_price=60_000.0)
            await _wait_for(lambda: strat._tracker is not None and strat._tracker.long_qty > 0)
            assert strat._tracker is not None
            first = strat._tracker.long_qty
            avg = strat._tracker.long_avg_price
            level = avg * (1.0 - 0.06 / 10.0)

            await strat.on_ticker(avg, 1)
            await _drain(strat)
            shown = shared.get_state()
            assert shown.counter_side == "short"
            assert shown.counter_price == pytest.approx(level)
            assert shown.counter_qty == pytest.approx(strat._get_lot(1, avg))
            through = level - 1.0
            rest.price = through
            shared_px(through)
            await strat.on_ticker(through, 2)
            await _drain(strat)

            assert strat._tracker.long_entries == 2
            assert strat._tracker.long_qty > first
            assert strat._tracker.short_qty == pytest.approx(strat._get_lot(1, through))
            assert strat._tracker.short_entries == 1
            # 체결 틱은 물타기 전에 그리드를 잡아 둔다. 다음 틱에서 양쪽이면 끈다.
            await strat.on_ticker(through, 3)
            await _drain(strat)
            assert strat._long_grid.level == 0.0
            assert strat._tracker.short_qty == pytest.approx(strat._get_lot(1, through))
            longs_after = _open_count(rest, "long")
            short_lot = strat._tracker.short_qty
            long_qty = strat._tracker.long_qty

            # 더 내려도 롱 물타기는 없다. 숏은 늘리되, 롱은 손익 마진 위일 때만 줄인다.
            deeper = through * 0.97
            rest.price = deeper
            shared_px(deeper)
            await strat.on_ticker(deeper, 4)
            await _drain(strat)
            assert strat._tracker.long_entries == 2
            assert _open_count(rest, "long") == longs_after
            assert strat._tracker.long_qty == pytest.approx(long_qty)
            assert strat._tracker.short_qty > short_lot
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def test_short_rises_into_first_loss_add_opens_long_despite_pullback(env) -> None:
    """숏 진입 뒤 하락 추격이 먼저 체결돼도, 이후 상승한 첫 물타기는 롱을 연다.

    방향봉이 상승 눌림(warning)이고 stop_reverse_on_trend 가 켜져 있어도 같다.
    """
    async def scenario() -> None:
        await db.init(str(env / "hedge-short-counter.db"))
        rest = FakeRest()
        rest.price = 46_650.0
        strat = GridMartingaleStrategy(_hedge_config(rest, stop_reverse_on_trend=True))
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat.is_active and strat._awaiting_entry)
            from ui import state as shared
            from strategies.strategy_01_grid_martingale.trend_detector import (
                ReverseStage, TrendState,
            )
            shared.update_state(cmd_start_short=True, last_price=46_650.0)
            await _wait_for(lambda: strat._tracker is not None and strat._tracker.short_qty > 0)
            assert strat._tracker is not None
            shared_px(rest.price)
            await strat.on_ticker(rest.price, 1)
            await _drain(strat)

            # 가격이 먼저 내려 이익 방향 추격이 체결된다. 이때는 롱을 열지 않는다.
            # 레벨을 0.3%보다 멀리 지나야 지정가 대신 시장가로 체결된다.
            chase = strat._chase_level("short") * (1.0 - 0.004)
            assert chase > 0
            rest.price = chase
            shared_px(chase)
            await strat.on_ticker(chase, 2)
            await _drain(strat)
            assert strat._tracker.short_entries >= 2
            assert strat._tracker.long_qty == 0

            # 그 다음 가격이 올라 첫 손실 물타기가 체결된다. 눌림·추세 차단과 무관하게 롱.
            strat.stop_reverse_on_trend = True
            assert strat._trend_detector is not None
            strat._trend_detector._trend = TrendState.BULLISH
            strat._trend_detector._reverse_stage = ReverseStage.WARNING
            adverse = strat._tracker.short_avg_price * (1.0 + 0.06 / 10.0) + 5.0
            rest.price = adverse
            shared_px(adverse)
            await strat.on_ticker(adverse, 3)
            await _drain(strat)
            assert strat._tracker.long_qty == pytest.approx(strat._get_lot(1, adverse))
            assert strat._tracker.long_entries == 1
            assert strat._adverse_fills["short"] >= 1
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def test_disabled_short_and_tight_margin_do_not_open_the_counter(env) -> None:
    async def scenario() -> None:
        await db.init(str(env / "hedge-skip.db"))
        rest = FakeRest()
        rest.price = 60_000.0
        strat = GridMartingaleStrategy(_hedge_config(rest, use_short=False))
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat.is_active and strat._awaiting_entry)
            from ui import state as shared
            shared.update_state(cmd_start_long=True, last_price=60_000.0)
            await _wait_for(lambda: strat._tracker is not None and strat._tracker.long_qty > 0)
            assert strat._tracker is not None
            level = strat._tracker.long_avg_price * (1.0 - 0.06 / 10.0)
            through = level - 1.0
            rest.price = through
            shared_px(through)
            await strat.on_ticker(strat._tracker.long_avg_price, 1)
            await _drain(strat)
            await strat.on_ticker(through, 2)
            await _drain(strat)
            assert strat._tracker.long_entries == 2
            assert strat._tracker.short_qty == 0
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

        await db.init(str(env / "hedge-margin.db"))
        rest = FakeRest()
        rest.price = 60_000.0
        # 롱 물타기 증거금은 들어가지만, 반대 첫 진입까지 더하면 한도를 넘긴다.
        strat = GridMartingaleStrategy(_hedge_config(rest))
        strat.investment = 25.0
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat.is_active and strat._awaiting_entry)
            from ui import state as shared
            shared.update_state(cmd_start_long=True, last_price=60_000.0)
            await _wait_for(lambda: strat._tracker is not None and strat._tracker.long_qty > 0)
            assert strat._tracker is not None
            level = strat._tracker.long_avg_price * (1.0 - 0.06 / 10.0)
            through = level - 1.0
            rest.price = through
            shared_px(through)
            await strat.on_ticker(strat._tracker.long_avg_price, 1)
            await _drain(strat)
            await strat.on_ticker(through, 2)
            await _drain(strat)
            assert strat._tracker.long_entries == 2
            assert strat._tracker.short_qty == 0
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def _open_count(rest: FakeRest, hold: str) -> int:
    return sum(1 for c in rest.calls if c["hold"] == hold and c["trade"] == "open")


def shared_px(price: float) -> None:
    from ui import state as shared
    shared.update_state(
        last_price=price, bid_price=price - 0.1, ask_price=price + 0.1,
    )
