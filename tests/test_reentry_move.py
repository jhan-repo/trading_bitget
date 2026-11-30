"""청산 후 재진입은 기준 타임프레임 시가에서 설정 포인트 이상 움직일 때만 한다."""
from __future__ import annotations

import asyncio
import json
import pytest

from core.data import database as db
from strategies.strategy_01_grid_martingale import grid_martingale as gm
from strategies.strategy_01_grid_martingale.grid_martingale import GridMartingaleStrategy
from strategies.strategy_01_grid_martingale.reentry_move import (
    DEFAULT_REENTRY_POINTS,
    DEFAULT_REENTRY_TF,
    current_window_open,
    normalize_points,
    normalize_timeframe,
    reentry_side,
    wait_text,
)
from tests.test_position_stop import StopRest
from tests.test_strategy_live_flow import (
    _config,
    _wait_for,
    push_reentry_move,
    reset_shared,
)
from ui import state as shared


def test_direction_is_price_versus_window_open_not_candle_body() -> None:
    assert DEFAULT_REENTRY_TF == "5m"
    assert DEFAULT_REENTRY_POINTS == 250.0
    # 시가 대비 +250 이상이면 롱. 몸통(종가-시가)이 아니라 현재가다.
    assert reentry_side(60250.0, 60000.0, 250) == "long"
    assert reentry_side(60000.0 + 250.0, 60000.0, 250) == "long"
    assert reentry_side(59750.0, 60000.0, 250) == "short"
    assert reentry_side(60000.0 - 250.0, 60000.0, 250) == "short"
    # 범위 안(정확히 250 미만)은 기다린다. 249 도, 몸통이 커 보여도 현재가가 안이면 빈 값.
    assert reentry_side(60249.0, 60000.0, 250) == ""
    assert reentry_side(59751.0, 60000.0, 250) == ""
    assert reentry_side(60000.0, 60000.0, 250) == ""
    # 위·아래가 동시에 성립하면 짧은 움직임으로 들어가지 않는다.
    assert reentry_side(60000.0, 60000.0, 0) == ""
    assert normalize_points(None) == 250.0
    assert normalize_points(0) == 250.0
    assert normalize_points("400") == 400.0
    assert normalize_timeframe("5M") == "5m"
    assert normalize_timeframe("1h") == "1H"
    assert normalize_timeframe("nope") == ""


def test_only_the_current_period_open_counts() -> None:
    dur = 300_000
    now = 1_700_000_100_000
    period = (now // dur) * dur
    previous = {
        "ts": period - dur,
        "open": 50000.0,  # 이전 봉은 이미 1,000 포인트 위지만 창이 지났다
        "high": 62000.0,
        "low": 50000.0,
        "close": 61000.0,
    }
    forming = {
        "ts": period,
        "open": 61000.0,
        "high": 64000.0,   # 꼬리는 위·아래 모두 넘는다
        "low": 58000.0,
        "close": 61010.0,  # 몸통은 10. 현재가가 범위 안이면 신호가 아니다
    }
    assert current_window_open([previous], "5m", now) is None
    assert current_window_open([previous, forming], "5m", now) == pytest.approx(61000.0)
    # 진행 중 봉의 시가 대비 현재가. 고가·저가·몸통은 방향이 아니다.
    assert reentry_side(61010.0, 61000.0, 250) == ""
    assert reentry_side(61250.0, 61000.0, 250) == "long"
    assert reentry_side(60750.0, 61000.0, 250) == "short"
    assert "250" in wait_text("5m", 250)
    assert "5m" in wait_text("5m", 250)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(gm, "_SYNC_QUIET_SEC", 0.05)
    reset_shared()
    return tmp_path


def _market_opens(rest) -> list:
    return [c for c in rest.calls if c["trade"] == "open" and c["type"] == "market"]


def test_default_threshold_waits_then_enters_that_side(env) -> None:
    async def scenario() -> None:
        await db.init(str(env / "re.db"))
        from tests.test_strategy_live_flow import FakeRest

        rest = FakeRest()
        strat = GridMartingaleStrategy(_config(rest))
        task = asyncio.create_task(strat.start())
        try:
            assert strat.reentry_tf == "5m"
            assert strat.reentry_points == pytest.approx(250.0)
            assert strat.direction_tf == "5m"
            await _wait_for(lambda: strat.is_active and strat._awaiting_entry)
            shared.update_state(cmd_start_long=True)
            await _wait_for(lambda: rest.pos["long"][0] > 0)
            before = len(_market_opens(rest))
            await strat._execute_basket_close("tp", restart=True)
            assert strat._tracker is not None and strat._tracker.is_flat
            assert strat._pending_reentry and strat._awaiting_entry
            assert shared.get_state().awaiting_entry is True
            assert "250" in shared.get_state().cycle_status_ko
            assert "포인트" in shared.get_state().cycle_status_ko
            assert len(_market_opens(rest)) == before

            price = float(strat._last_ticker_price or rest.price)
            # 시가에서 10포인트만 움직이면 기본 250 안이라 기다린다.
            await push_reentry_move(strat, price, side="long", points=10)
            await asyncio.sleep(0.05)
            assert len(_market_opens(rest)) == before
            assert strat._pending_reentry

            # 249 포인트는 아직이다. 250 이 되면 롱. 방금 롱을 닫았어도 같은 방향이 허용된다.
            await push_reentry_move(strat, price, side="long", points=249)
            await asyncio.sleep(0.05)
            assert len(_market_opens(rest)) == before
            await push_reentry_move(strat, price, side="long", points=250)
            await _wait_for(lambda: rest.pos["long"][0] > 0 and not strat._entry_inflight)
            assert _market_opens(rest)[-1]["hold"] == "long"
            assert len(_market_opens(rest)) == before + 1
            assert not strat._awaiting_entry
            assert not strat._pending_reentry
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def test_later_window_and_custom_points_and_short(env) -> None:
    async def scenario() -> None:
        await db.init(str(env / "re2.db"))
        from tests.test_strategy_live_flow import FakeRest

        rest = FakeRest()
        cfg = _config(rest)
        cfg["reentry_points"] = 400
        cfg["reentry_tf"] = "15m"
        strat = GridMartingaleStrategy(cfg)
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat.is_active and strat._awaiting_entry)
            assert strat.reentry_points == pytest.approx(400)
            assert strat.reentry_tf == "15m"
            assert strat.direction_tf == "5m"
            assert strat.confirm_bars == 3
            shared.update_state(cmd_start_long=True)
            await _wait_for(lambda: rest.pos["long"][0] > 0)
            await strat._execute_basket_close("tp", restart=True)
            before = len(_market_opens(rest))

            # 이전 15분봉의 큰 움직임은 현재 창이 아니면 무시한다.
            from strategies.strategy_01_grid_martingale.reentry_move import timeframe_ms
            import time
            from unittest.mock import patch

            now_ms = int(time.time() * 1000)
            dur = timeframe_ms("15m")
            period = (now_ms // dur) * dur
            if now_ms - period > dur - 5_000:
                now_ms = period + dur // 2
                period = (now_ms // dur) * dur
            price = float(strat._last_ticker_price or rest.price)
            old = {
                "ts": period - dur,
                "open": price - 5_000,
                "high": price,
                "low": price - 5_000,
                "close": price,
                "volume": 0.0,
            }
            with patch(
                "strategies.strategy_01_grid_martingale.grid_martingale.time.time",
                return_value=now_ms / 1000.0,
            ):
                await strat.on_kline("15m", [old])
                await strat.on_ticker(price, now_ms)
            assert strat._pending_reentry
            assert len(_market_opens(rest)) == before

            # 현재 창에서 399 는 대기, 400 아래면 숏. 직전 포지션은 롱이었다.
            await push_reentry_move(strat, price, side="short", points=399)
            await asyncio.sleep(0.05)
            assert len(_market_opens(rest)) == before
            await push_reentry_move(strat, price, side="short", points=400)
            await _wait_for(lambda: rest.pos["short"][0] > 0)
            assert _market_opens(rest)[-1]["hold"] == "short"
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def test_trade_page_points_reach_the_engine_without_editing_code(env) -> None:
    async def scenario() -> None:
        await db.init(str(env / "re3.db"))
        from tests.test_strategy_live_flow import FakeRest

        rest = FakeRest()
        strat = GridMartingaleStrategy(_config(rest))
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat.is_active and strat._awaiting_entry)
            shared.update_state(cmd_start_long=True)
            await _wait_for(lambda: rest.pos["long"][0] > 0)
            await strat._execute_basket_close("tp", restart=True)
            before = len(_market_opens(rest))
            shared.update_state(cmd_apply_strategy=json.dumps({
                "reentry_tf": "1H",
                "reentry_points": 300,
            }))
            await strat._handle_commands()
            assert strat.reentry_tf == "1H"
            assert strat.reentry_points == pytest.approx(300)
            assert strat.direction_tf == "5m"
            assert "300" in shared.get_state().cycle_status_ko
            price = float(strat._last_ticker_price or rest.price)
            await push_reentry_move(strat, price, side="long", points=250)
            await asyncio.sleep(0.05)
            assert len(_market_opens(rest)) == before
            await push_reentry_move(strat, price, side="long", points=300)
            await _wait_for(lambda: rest.pos["long"][0] > 0)
            assert _market_opens(rest)[-1]["hold"] == "long"
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def test_missing_amount_does_not_fall_back_to_initial_lot(env) -> None:
    async def scenario() -> None:
        await db.init(str(env / "re4.db"))
        from tests.test_strategy_live_flow import FakeRest

        rest = FakeRest()
        strat = GridMartingaleStrategy(_config(rest))
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat.is_active and strat._awaiting_entry)
            shared.update_state(cmd_first_entry_usdt=100.0, cmd_start_long=True)
            await _wait_for(lambda: rest.pos["long"][0] > 0)
            before = len(_market_opens(rest))
            strat.first_entry_usdt = 0.0
            await strat._execute_basket_close("tp", restart=True)
            assert strat._pending_reentry
            price = float(strat._last_ticker_price or rest.price)
            await push_reentry_move(strat, price, side="long")
            await _wait_for(lambda: "첫 진입 금액" in shared.get_state().last_error)
            await asyncio.sleep(0.1)
            assert len(_market_opens(rest)) == before
            assert strat._awaiting_entry
            assert "initial_lot" in shared.get_state().last_error
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def test_manual_close_does_not_auto_enter_after_a_qualifying_move(env) -> None:
    async def scenario() -> None:
        await db.init(str(env / "re5.db"))
        from tests.test_strategy_live_flow import FakeRest

        rest = FakeRest()
        strat = GridMartingaleStrategy(_config(rest))
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat.is_active and strat._awaiting_entry)
            shared.update_state(cmd_start_long=True)
            await _wait_for(lambda: rest.pos["long"][0] > 0)
            opens = len(_market_opens(rest))
            shared.update_state(cmd_close_long=True)
            await _wait_for(lambda: strat._awaiting_entry and rest.pos["long"][0] == 0)
            assert not strat._pending_reentry
            price = float(strat._last_ticker_price or rest.price)
            await push_reentry_move(strat, price, side="long", points=250)
            await push_reentry_move(strat, price, side="short", points=400)
            await asyncio.sleep(0.2)
            assert len(_market_opens(rest)) == opens
            assert strat._awaiting_entry
            assert not strat._pending_reentry
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def test_sl_already_flat_22002_waits_then_enters(env) -> None:
    """비트겟 스탑이 먼저 체결되면 시장가 청산은 22002. 그때 수량 0에서 멈추지 않는다."""
    async def scenario() -> None:
        await db.init(str(env / "re6.db"))
        rest = StopRest()
        rest.price = 59415.81
        rest.pos["long"] = [0.0017, 59000.0]
        strat = GridMartingaleStrategy(_config(rest))
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat.is_active and strat._tracker and strat._tracker.long_qty > 0)
            assert strat._tracker is not None
            strat._ex_stop["long"] = {
                "order_id": "sl-long",
                "client_oid": "tb_sl_long",
                "price": 59415.81,
                "qty": strat._tracker.long_qty,
                "avg": 59000.0,
                "even_break": 59000.0,
            }
            # 취소는 25575 처럼 실패하고, 스탑 조회는 주문을 못 찾는다. 포지션은 이미 없다.
            rest.stop_status = "unknown"
            rest.cancel_missing = True
            rest.pos["long"] = [0.0, 0.0]
            rest.reject_close = "flat"
            shared.update_state(last_error="")
            qty = strat._tracker.long_qty
            await strat._close_side("long", qty, rest.price)
            assert strat._tracker.is_flat
            assert strat._pending_reentry
            assert strat._awaiting_entry
            assert shared.get_state().awaiting_entry is True
            assert shared.get_state().last_error == ""
            assert "포인트" in shared.get_state().cycle_status_ko
            assert _market_opens(rest) == []
            # 같은 방향(롱)도 포인트가 위로 250 이면 들어간다.
            await push_reentry_move(strat, rest.price, side="long", points=250)
            await _wait_for(lambda: rest.pos["long"][0] > 0 and not strat._entry_inflight)
            assert _market_opens(rest)[-1]["hold"] == "long"
            assert not strat._awaiting_entry
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def test_22002_while_flat_uses_already_closed_message_then_waits(env) -> None:
    """22002 로 포지션이 비어 있으면 오류 대신 '이미 청산함'이고, 재진입은 포인트 대기다."""
    async def scenario() -> None:
        await db.init(str(env / "re7.db"))
        rest = StopRest()
        rest.pos["long"] = [0.01, 60000.0]
        strat = GridMartingaleStrategy(_config(rest))
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat._tracker is not None and strat._tracker.long_qty > 0)
            assert strat._tracker is not None
            strat._ex_stop["long"] = {
                "order_id": "sl-long",
                "client_oid": "tb_sl_long",
                "price": 59000.0,
                "qty": strat._tracker.long_qty,
                "avg": 60000.0,
                "even_break": 60000.0,
            }
            rest.reject_close = "flat"
            shared.update_state(last_error="")
            before = len(_market_opens(rest))
            await strat._close_side("long", strat._tracker.long_qty, rest.price)
            assert strat._tracker.is_flat
            assert strat._pending_reentry and strat._awaiting_entry
            assert shared.get_state().last_error == ""
            assert "포인트" in shared.get_state().cycle_status_ko
            assert len(_market_opens(rest)) == before
            await push_reentry_move(strat, rest.price, side="long", points=250)
            await _wait_for(lambda: rest.pos["long"][0] > 0 and not strat._entry_inflight)
            assert _market_opens(rest)[-1]["hold"] == "long"
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def test_persist_reentry_rule_keeps_symbol_and_direction_tf(tmp_path, monkeypatch) -> None:
    from utils import instance as inst

    path = tmp_path / "settings.demo.yaml"
    path.write_text(
        "timeframe:\n  direction_tf: 15m\n  entry_tf: 1m\n"
        "trading:\n  symbol: BTC\n"
        "grid:\n  basket_sl: 0.15\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(inst, "settings_path", lambda profile: path)
    monkeypatch.delenv("TRADING_PROFILE", raising=False)
    assert inst.persist_reentry_rule("5m", 250, "demo") is True
    loaded = inst.load_settings("demo")
    assert loaded["timeframe"]["reentry_tf"] == "5m"
    assert loaded["timeframe"]["reentry_points"] == pytest.approx(250)
    assert loaded["timeframe"]["direction_tf"] == "15m"
    assert loaded["timeframe"]["entry_tf"] == "1m"
    assert loaded["trading"]["symbol"] == "BTC"
    assert loaded["grid"]["basket_sl"] == pytest.approx(0.15)
    assert inst.persist_reentry_rule("5m", 250, "demo") is True
    assert inst.persist_reentry_rule("nope", 250, "demo") is False
    assert inst.persist_reentry_rule("1H", 0, "demo") is False
    assert inst.load_settings("demo")["timeframe"]["reentry_tf"] == "5m"
    assert inst.persist_reentry_rule("15m", 400, "demo") is True
    again = inst.load_settings("demo")
    assert again["timeframe"]["reentry_tf"] == "15m"
    assert again["timeframe"]["reentry_points"] == pytest.approx(400)
    assert again["trading"]["symbol"] == "BTC"
    assert again["timeframe"]["direction_tf"] == "15m"
    assert inst.persist_reentry_rule("5m", 250, None) is False
