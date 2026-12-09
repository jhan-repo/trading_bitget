"""2026-11-30 21:50 KST 데모 바스켓 #19.

진입 직후 같은 5분봉(종가=체결가)을 본전 이탈로 세지 않는다.
한쪽만 있을 때 본전 아래 종가가 confirm_bars 만큼 모여도 반대 방향은 열지 않는다.
숏·롱 추격 지정가는 호가를 가로지르면 그 가격에 걸지 않는다.
레벨을 조금 넘기면 호가의 post_only 를 먼저 걸고, 멀리 통과하면 시장가 한 번이다.
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List

import pytest

from core.data import database as db
from core.exchange.order_norm import normalize_order
from core.order.position_tracker import PositionTracker
from strategies.strategy_01_grid_martingale import grid_martingale as gm
from strategies.strategy_01_grid_martingale.grid_martingale import GridMartingaleStrategy
from strategies.strategy_01_grid_martingale.hedge_cycle import CycleView, decide, price_distance
from strategies.strategy_01_grid_martingale import resting_add
from strategies.strategy_01_grid_martingale.resting_add import (
    limit_can_rest,
    plan_resting_add,
    price_through,
)
from tests.test_strategy_live_flow import FakeRest, _config, _wait_for, reset_shared
from ui import state as shared

@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(gm, "_SYNC_QUIET_SEC", 0.05)
    monkeypatch.setattr(gm, "_SYNC_INTERVAL_SEC", 10_000.0)
    reset_shared()
    return tmp_path


ENTRY = 59407.2
QTY = 0.0017
FEE = 0.040397
# 로그 21:44:10 / 21:45 / 21:50 종가. 진입봉 종가는 체결가와 같다.
ENTRY_CLOSE = 59407.2
BAR_59392 = 59392.0
BAR_59442 = 59442.0
BAR_59380 = 59380.0
# 로그의 숏 추격 지정가. 당시 현재가는 약 59442.
SHORT_CHASE = 59026.20
LAST = 59442.0


def _booked_long() -> GridMartingaleStrategy:
    strat = GridMartingaleStrategy({
        "symbol": "BTC/USDT:USDT",
        "leverage": 10,
        "investment_usdt": 100.0,
        "direction_tf": "5m",
        "grid": {
            "initial_lot": QTY,
            "base_interval": 0.06,
            "winner_add_interval": 0.06,
            "taker_fee_rate": 0.0004,
            "partial_close_ratio": 0.5,
            "profit_trail": True,
        },
        "trend": {"confirm_bars": 3},
    })
    strat._tracker = PositionTracker(leverage=10, investment_usdt=100.0)
    assert strat._tracker is not None
    strat._tracker.long_qty = QTY
    strat._tracker.long_avg_price = ENTRY
    strat._tracker.long_entries = 1
    strat._long_open_fee = FEE
    strat.confirm_bars = 3
    strat._leader = "long"
    return strat


def test_entry_bar_is_not_counted_and_scale_waits_one_interval() -> None:
    """21:44:10 체결 봉은 제외. 비중 이동 가격은 본전에서 한 칸 더 가야 닿는다."""
    strat = _booked_long()
    opened = 1_764_512_649_000  # 21:44:09 KST 근처
    strat._opened_ms["long"] = opened
    dur = 300_000
    entry_open = opened - (opened % dur)

    strat._update_under_bars(ENTRY_CLOSE, entry_open)
    assert strat._under_bars["long"] == 0

    strat._update_under_bars(BAR_59392, entry_open + dur)
    strat._update_under_bars(BAR_59442, entry_open + 2 * dur)
    assert strat._under_bars["long"] == 2

    strat._update_under_bars(BAR_59380, entry_open + 3 * dur)
    assert strat._under_bars["long"] == 3

    eb = strat._even_break_of("long")
    assert eb > ENTRY
    assert BAR_59442 < eb
    dist = price_distance(0.06, 10)
    strat._arm_initial_scale("short", "long", BAR_59380)
    assert strat._scale_level == pytest.approx(eb * (1.0 - dist))
    assert strat._scale_level < BAR_59442
    # 로그의 59442 == 59442 에서는 닿지 않는다
    assert strat._scale_price_hit(BAR_59442) is False
    assert strat._scale_price_hit(ENTRY_CLOSE) is False
    assert strat._scale_price_hit(strat._scale_level) is True
    assert strat._scale_price_hit(strat._scale_level - 1) is True


def test_three_closes_under_break_do_not_open_the_other_side(env) -> None:
    """한쪽만 있으면 본전 아래 3봉으로 숏을 열거나 롱을 줄이지 않는다."""

    async def scenario() -> None:
        await db.init(str(env / "scale.db"))
        rest = FakeRest()
        rest.price = ENTRY
        cfg = _config(rest)
        cfg["leverage"] = 10
        cfg["direction_tf"] = "5m"
        cfg["investment_usdt"] = 100.0
        cfg["grid"]["initial_lot"] = QTY
        cfg["grid"]["first_entry_usdt"] = QTY * ENTRY
        cfg["grid"]["first_entry_unit"] = "value-usdt"
        cfg["grid"]["base_interval"] = 0.06
        cfg["grid"]["winner_add_interval"] = 0.06
        cfg["grid"]["taker_fee_rate"] = 0.0006
        cfg["grid"]["profit_trail"] = False
        cfg["trend"] = {"confirm_bars": 3}
        strat = GridMartingaleStrategy(cfg)
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat.is_active and strat._awaiting_entry)
            shared.update_state(
                cmd_start_long=True, last_price=ENTRY,
                bid_price=ENTRY - 0.1, ask_price=ENTRY + 0.1,
            )
            await _wait_for(lambda: strat._tracker is not None and strat._tracker.long_qty > 0)
            opened = strat._opened_ms["long"]
            assert opened > 0
            dur = 300_000
            entry_open = opened - (opened % dur)
            long_qty = strat._tracker.long_qty

            async def bar(ts: int, close: float) -> None:
                rest.price = close
                shared.update_state(bid_price=close - 0.1, ask_price=close + 0.1, last_price=close)
                await strat.on_kline("5m", [{
                    "ts": ts, "open": close, "high": close, "low": close, "close": close,
                }])
                await strat.on_ticker(close, ts)

            await bar(entry_open, ENTRY_CLOSE)
            assert strat._under_bars["long"] == 0

            await bar(entry_open + dur, BAR_59392)
            await bar(entry_open + 2 * dur, BAR_59442)
            assert strat._under_bars["long"] == 2
            assert strat._tracker.short_qty == 0
            assert strat._tracker.long_qty == pytest.approx(long_qty)

            await bar(entry_open + 3 * dur, BAR_59380)
            assert strat._under_bars["long"] == 3
            assert strat._tracker.short_qty == 0
            assert strat._tracker.long_qty == pytest.approx(long_qty)
            assert strat._scale_level == 0.0
            shown = shared.get_state()
            assert shown.winner_side == ""
            assert shown.hedge_phase != "scale"
            assert shown.scale_price == 0.0
            assert shown.short_qty == 0

            # 예전에는 본전에서 한 칸 더 내리면 숏을 열었다. 그 가격까지 가도 열지 않는다.
            deeper = BAR_59380 - 50.0
            rest.price = deeper
            shared.update_state(bid_price=deeper - 0.1, ask_price=deeper + 0.1, last_price=deeper)
            await strat.on_ticker(deeper, entry_open + 4 * dur)
            await _drain(strat)
            assert strat._tracker.short_qty == 0
            assert strat._tracker.long_qty == pytest.approx(long_qty)
            shorts = [c for c in rest.calls if c["hold"] == "short" and c["trade"] == "open"]
            assert shorts == []
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def _chase_plan(side: str, level: float, last: float, bid: float, ask: float, through: bool) -> Any:
    return plan_resting_add(
        adverse_allowed=False,
        adverse_level=0.0,
        adverse_qty=0.0,
        adverse_through=False,
        chase_allowed=True,
        chase_level=level,
        chase_qty=0.002,
        chase_through=through,
        has_resting=False,
        resting_kind="",
        resting_price=0.0,
        resting_qty=0.0,
        side=side,
        last=last,
        bid=bid,
        ask=ask,
    )


def test_short_and_long_chase_are_not_posted_on_the_wrong_side() -> None:
    assert limit_can_rest("short", SHORT_CHASE, LAST, LAST - 0.1, LAST + 0.1) is False
    assert price_through("short", SHORT_CHASE, LAST, LAST - 0.1, LAST + 0.1, kind="chase") is False
    short = _chase_plan("short", SHORT_CHASE, LAST, LAST - 0.1, LAST + 0.1, False)
    assert short.action == "none" and short.kind == "chase"

    # 걸려 있던 잘못된 지정가는 다시 걸지 않고 한 번 취소한다
    stuck = plan_resting_add(
        adverse_allowed=False, adverse_level=0, adverse_qty=0, adverse_through=False,
        chase_allowed=True, chase_level=SHORT_CHASE, chase_qty=0.002, chase_through=False,
        has_resting=True, resting_kind="chase", resting_price=SHORT_CHASE, resting_qty=0.002,
        side="short", last=LAST, bid=LAST - 0.1, ask=LAST + 0.1,
    )
    assert stuck.action == "cancel"

    assert limit_can_rest("long", 59718.6, 59295.9, 59295.8, 59296.0) is False
    long = _chase_plan("long", 59718.6, 59295.9, 59295.8, 59296.0, False)
    assert long.action == "none" and long.kind == "chase"

    # 조금 넘기면 시장가 대신 호가 post_only. 멀리 지나면 시장가 한 번.
    fallen = _chase_plan("short", SHORT_CHASE, SHORT_CHASE - 10, SHORT_CHASE - 11, SHORT_CHASE - 9, True)
    assert fallen.action == "place" and fallen.kind == "chase"
    assert fallen.level == pytest.approx(SHORT_CHASE - 9)
    risen = _chase_plan("long", 59718.6, 59740.0, 59739.0, 59741.0, True)
    assert risen.action == "place" and risen.kind == "chase"
    assert risen.level == pytest.approx(59739.0)
    deep = _chase_plan("long", 59718.6, 59718.6 * 1.004, 59718.6 * 1.004 - 0.1, 59718.6 * 1.004 + 0.1, True)
    assert deep.action == "market" and deep.kind == "chase"

    # 물타기 지정가는 호가 바깥(롱은 아래, 숏은 위)이라 그대로 둔다
    adverse = plan_resting_add(
        adverse_allowed=True, adverse_level=59050.76, adverse_qty=0.002, adverse_through=False,
        chase_allowed=False, chase_level=0, chase_qty=0, chase_through=False,
        has_resting=False, resting_kind="", resting_price=0, resting_qty=0,
        side="long", last=LAST, bid=LAST - 0.1, ask=LAST + 0.1,
    )
    assert adverse.action == "place" and adverse.kind == "adverse"


class _RejectCrossing(FakeRest):
    """Bitget post_only: 호가를 가로지르면 체결하지 않고 취소로 끝낸다."""

    async def place_order(self, symbol, side, order_type, qty, price=None, tif="gtc",
                          hold_side="long", trade_side="open", reduce_only=False,
                          client_oid=None):
        if order_type == "limit" and price is not None and trade_side == "open":
            px = float(price)
            crosses = (hold_side == "long" and self.price < px) or (
                hold_side == "short" and self.price > px
            )
            if crosses:
                self.calls.append({
                    "side": side, "type": order_type, "qty": qty, "price": px,
                    "tif": tif, "hold": hold_side, "trade": trade_side,
                })
                self._seq += 1
                oid = f"x{self._seq}"
                self.orders[oid] = {
                    "id": oid, "clientOrderId": client_oid, "symbol": symbol,
                    "type": order_type, "side": side, "amount": qty, "price": px,
                    "average": None, "filled": 0, "status": "canceled",
                    "reduceOnly": False, "fee": None,
                    "info": {"posSide": hold_side},
                }
                return normalize_order(
                    self.orders[oid], hold_side=hold_side, trade_side=trade_side,
                )
        return await super().place_order(
            symbol, side, order_type, qty, price, tif, hold_side, trade_side,
            reduce_only, client_oid,
        )


def test_chase_through_is_one_market_not_a_cancel_loop(env, monkeypatch) -> None:
    """추격은 조금 넘기면 post_only 한 번, 멀리 지나면 시장가 한 번. 같은 가격을 반복하지 않는다."""

    async def _one(side: str) -> None:
        await db.init(str(env / f"chase_{side}.db"))
        rest = _RejectCrossing()
        rest.price = ENTRY
        cfg = _config(rest)
        cfg["leverage"] = 10
        cfg["direction_tf"] = "5m"
        cfg["investment_usdt"] = 500.0
        cfg["grid"]["initial_lot"] = QTY
        cfg["grid"]["first_entry_usdt"] = QTY * ENTRY
        cfg["grid"]["first_entry_unit"] = "value-usdt"
        cfg["grid"]["base_interval"] = 0.06
        cfg["grid"]["winner_add_interval"] = 0.06
        cfg["grid"]["adverse_martingale"] = False
        cfg["grid"]["chase_adds"] = True
        cfg["grid"]["profit_trail"] = False
        cfg["grid"]["taker_fee_rate"] = 0.0006
        strat = GridMartingaleStrategy(cfg)
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat.is_active and strat._awaiting_entry)
            shared.update_state(last_price=ENTRY)
            if side == "long":
                shared.update_state(cmd_start_long=True)
            else:
                shared.update_state(cmd_start_short=True)
            await _wait_for(lambda: strat._tracker is not None and (
                strat._tracker.long_qty > 0 if side == "long" else strat._tracker.short_qty > 0
            ))
            await _drain(strat)
            held = strat._tracker.long_qty if side == "long" else strat._tracker.short_qty

            def limits() -> List[Dict[str, Any]]:
                return [c for c in rest.calls if c["type"] == "limit" and c["hold"] == side]

            for i in range(6):
                shared.update_state(
                    bid_price=rest.price - 0.1, ask_price=rest.price + 0.1, last_price=rest.price,
                )
                await strat.on_ticker(rest.price, 10 + i)
                await _drain(strat)
            assert limits() == []
            assert (strat._tracker.long_qty if side == "long" else strat._tracker.short_qty) == pytest.approx(held)

            level = strat._chase_level(side)
            assert level > 0
            if side == "long":
                assert level > rest.price
                rest.price = level + 5
            else:
                assert level < rest.price
                rest.price = level - 5
            shared.update_state(
                bid_price=rest.price - 0.1, ask_price=rest.price + 0.1, last_price=rest.price,
            )
            await strat.on_ticker(rest.price, 100)
            await _drain(strat)
            markets = [
                c for c in rest.calls
                if c["type"] == "market" and c["hold"] == side and c["trade"] == "open"
            ]
            # 5포인트만 넘긴 추격은 테이커 대신 호가 post_only 한 번
            assert len(markets) == 1
            assert len(limits()) == 1
            assert limits()[0]["tif"] == "post_only"
            for i in range(4):
                await strat.on_ticker(rest.price, 200 + i)
                await _drain(strat)
            assert len(limits()) == 1
            markets_after = [
                c for c in rest.calls
                if c["type"] == "market" and c["hold"] == side and c["trade"] == "open"
            ]
            assert len(markets_after) == 1
            if side == "long":
                rest.price = level * 1.004
            else:
                rest.price = level * 0.996
            shared.update_state(
                bid_price=rest.price - 0.1, ask_price=rest.price + 0.1, last_price=rest.price,
            )
            await strat.on_ticker(rest.price, 300)
            await _drain(strat)
            markets_deep = [
                c for c in rest.calls
                if c["type"] == "market" and c["hold"] == side and c["trade"] == "open"
            ]
            assert len(markets_deep) == 2  # 첫 진입 + 멀리 통과한 추격 한 번
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    async def both() -> None:
        await _one("long")
        reset_shared(ENTRY)
        await _one("short")

    asyncio.run(both())

    # 거절된 지정가를 다시 걸지 않는지: 호가 판정을 꺼도 루프는 한 번에서 멈춘다.
    async def rejected_once() -> None:
        await db.init(str(env / "chase_reject.db"))
        rest = _RejectCrossing()
        rest.price = ENTRY
        cfg = _config(rest)
        cfg["leverage"] = 10
        cfg["investment_usdt"] = 500.0
        cfg["grid"]["initial_lot"] = QTY
        cfg["grid"]["first_entry_usdt"] = QTY * ENTRY
        cfg["grid"]["first_entry_unit"] = "value-usdt"
        cfg["grid"]["winner_add_interval"] = 0.06
        cfg["grid"]["base_interval"] = 0.06
        cfg["grid"]["adverse_martingale"] = False
        cfg["grid"]["chase_adds"] = True
        cfg["grid"]["profit_trail"] = False
        reset_shared(ENTRY)
        monkeypatch.setattr(resting_add, "limit_can_rest", lambda *a, **k: True)
        strat = GridMartingaleStrategy(cfg)
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat.is_active and strat._awaiting_entry)
            shared.update_state(cmd_start_short=True)
            await _wait_for(lambda: strat._tracker is not None and strat._tracker.short_qty > 0)
            await _drain(strat)
            for i in range(8):
                shared.update_state(bid_price=rest.price - 0.1, ask_price=rest.price + 0.1)
                await strat.on_ticker(rest.price, 300 + i)
                await _drain(strat)
            limits = [c for c in rest.calls if c["type"] == "limit" and c["hold"] == "short"]
            assert len(limits) == 1
            assert all(c["price"] < rest.price for c in limits)
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(rejected_once())


def test_stop_hit_logs_once_and_does_not_close_the_winning_long(env) -> None:
    """롱이 이익인데 스탑에 닿아도 롱을 닫지 않고, 도달 로그는 한 번만 남긴다."""

    async def scenario() -> None:
        await db.init(str(env / "stop.db"))
        rest = FakeRest()
        rest.price = 59407.2
        rest.pos["long"] = [0.0009, 59407.2]
        rest.pos["short"] = [0.0017, 59441.9]
        cfg = _config(rest)
        cfg["leverage"] = 10
        cfg["grid"]["first_entry_unit"] = "value-usdt"
        cfg["grid"]["adverse_martingale"] = False
        cfg["grid"]["chase_adds"] = False
        cfg["grid"]["profit_trail"] = True
        # 이 상승은 비중 이동 한 칸(기본 0.6%)을 넘는다. 스탑만 보려면 그 칸을 멀리 둔다.
        cfg["grid"]["winner_add_interval"] = 0.5
        cfg["grid"]["trail_activate_pct"] = 0.003
        cfg["grid"]["trail_large_profit_pct"] = 0.01
        strat = GridMartingaleStrategy(cfg)
        task = asyncio.create_task(strat.start())
        messages: List[str] = []
        real_info = gm.async_logger.info

        def capture(msg: str, module: str = "") -> None:
            messages.append(msg)
            real_info(msg, module)

        monkey_info = capture
        gm.async_logger.info = monkey_info  # type: ignore[method-assign]
        try:
            await _wait_for(lambda: strat._tracker is not None and strat._tracker.long_qty > 0)
            strat._leader = "short"
            shared.update_state(leader_side="short")
            for px in (59600.0, 59750.0, 59890.0):
                rest.price = px
                await strat.on_ticker(px, int(px))
            assert strat._tracker.long_qty == pytest.approx(0.0009)
            stop = strat._long_stop
            assert stop > 59407.2
            pullback = stop - 5
            rest.price = pullback
            for i in range(12):
                await strat.on_ticker(pullback, 7000 + i)
                await _drain(strat)
            assert strat._tracker.long_qty == pytest.approx(0.0009)
            assert strat._tracker.short_qty == 0
            assert strat._leader == "long"
            hits = [m for m in messages if "스탑 도달" in m]
            assert len(hits) == 1
        finally:
            gm.async_logger.info = real_info  # type: ignore[method-assign]
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def test_close_laggard_names_the_losing_short_when_long_is_ahead() -> None:
    view = CycleView(
        price=59716.6,
        long_qty=0.0009,
        short_qty=0.0017,
        long_entries=1,
        short_entries=1,
        long_net=0.26,
        short_net=-0.44,
        long_trail_hit=True,
        confirm_bars=3,
        investment=100.0,
    )
    decision = decide(view)
    assert decision.action == "close_laggard"
    assert decision.winner == "long"
    assert decision.loser == "short"
    assert decision.action_side == "short"


def test_stop_reached_line_is_once_per_stop() -> None:
    strat = _booked_long()
    strat._order_mgr = object()  # type: ignore[assignment]
    strat.profit_trail = True
    strat.trail_activate_pct = 0.003
    strat.trail_large_profit_pct = 0.01
    strat.trail_stop_pct = 0.75
    strat.trail_keep_small = 2.0 / 3.0
    strat.trail_keep_large = 0.75
    strat.avg_exit_profit_pct = 0.0
    strat._tracker.long_qty = 0.01  # type: ignore[union-attr]
    strat._tracker.long_avg_price = 60000.0  # type: ignore[union-attr]
    strat._long_peak = 62000.0
    strat._long_open_fee = 0.0
    messages: List[str] = []
    real = gm.async_logger.info
    gm.async_logger.info = lambda msg, module="": messages.append(msg)  # type: ignore[method-assign]
    try:
        async def run() -> None:
            # 스탑이 현재가보다 아래일 때만 잠긴다. 그 다음 되돌림에서 한 번만 도달을 찍는다.
            await strat._advance_side_stop("long", 61600.0)
            for _ in range(25):
                await strat._advance_side_stop("long", 61400.0)
        asyncio.run(run())
    finally:
        gm.async_logger.info = real  # type: ignore[method-assign]
    hits = [m for m in messages if "스탑 도달" in m]
    assert len(hits) == 1
    assert strat._long_stop == pytest.approx(61500.0)


def test_fee_breakeven_does_not_arm_a_stop_before_the_one_percent_exit() -> None:
    """수수료 본전만 넘긴 가격에는 스탑을 걸지 않는다. 청산선은 평균 +1%다."""
    strat = _booked_long()
    strat.avg_exit_profit_pct = 0.01
    strat.profit_trail = True
    strat.trail_activate_pct = 0.003
    strat.trail_keep_small = 0.65
    strat._order_mgr = object()  # type: ignore[assignment]
    strat._tracker.long_qty = 0.0089  # type: ignore[union-attr]
    strat._tracker.long_avg_price = 60706.25  # type: ignore[union-attr]
    strat._long_open_fee = 0.18

    async def run() -> None:
        await strat._advance_side_stop("long", 60990.0)

    asyncio.run(run())
    exit_px = strat._avg_exit_of("long")
    # 진입 수수료와 청산 테이커를 반영하면 평균+1% 가격보다 더 위다.
    assert exit_px > 60706.25 * 1.01
    assert 60990.0 < exit_px
    assert strat._long_stop == 0.0
    assert strat._even_break_of("long") < exit_px


async def _drain(strat: GridMartingaleStrategy) -> None:
    for _ in range(40):
        if not any(strat._grid_busy.values()) and not strat._bg_tasks:
            return
        await asyncio.sleep(0.02)
    if strat._bg_tasks:
        await asyncio.gather(*list(strat._bg_tasks), return_exceptions=True)
