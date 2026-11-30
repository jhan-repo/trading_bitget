"""
실주문 경로 통합 테스트 — 가짜 거래소(FakeRest)로 전략 전체 흐름을 검증한다.

FakeRest 는 Bitget 처럼 시장가를 즉시 체결하고 수수료·포지션을 돌려준다.
(전략이 체결값을 '거래소가 알려준 값'으로만 쓰는지, 스탑·재진입이 맞는지 확인)
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List, Optional
from unittest.mock import patch

import pytest

from core.data import database as db
from core.exchange.order_norm import normalize_order
from strategies.strategy_01_grid_martingale import grid_martingale as gm
from strategies.strategy_01_grid_martingale.grid_martingale import GridMartingaleStrategy
from ui import state as shared

SYMBOL = "BTC/USDT:USDT"
TAKER = 0.0006
FAKE_PRICE = 59676.9


class FakeRest:
    """주문을 받아 즉시 체결하는 최소한의 거래소 흉내."""

    def __init__(self) -> None:
        self.price = 59676.9
        self.orders: Dict[str, Dict[str, Any]] = {}
        self.calls: List[Dict[str, Any]] = []
        self.pos = {"long": [0.0, 0.0], "short": [0.0, 0.0]}  # side → [qty, avg]
        self._seq = 0
        self.fail_next_order: Optional[Exception] = None

    async def cancel_bot_orders(self, symbol: str) -> int:
        return 0

    async def cancel_order(self, order_id: str, symbol: str) -> bool:
        order = self.orders.get(order_id)
        if order is not None and order.get("status") == "open":
            order["status"] = "canceled"
            order["filled"] = 0
        return True

    async def fetch_open_orders(self, symbol: str) -> List[Dict[str, Any]]:
        return [o for o in self.orders.values() if o.get("status") == "open"]

    async def fetch_order_fee(self, *a: Any, **k: Any) -> float:
        return 0.0

    async def fetch_positions(self, symbol: str) -> List[Dict[str, Any]]:
        out = []
        for side, (qty, avg) in self.pos.items():
            if qty > 1e-12:
                out.append({"side": side, "qty": qty, "avg_price": avg, "liq_price": 1.0,
                            "margin": qty * avg, "unrealized_pnl": 0.0})
        return out

    async def place_order(self, symbol, side, order_type, qty, price=None, tif="gtc",
                          hold_side="long", trade_side="open", reduce_only=False,
                          client_oid=None):
        if self.fail_next_order:
            exc, self.fail_next_order = self.fail_next_order, None
            raise exc
        self.calls.append({"side": side, "type": order_type, "qty": qty, "price": price,
                           "tif": tif, "hold": hold_side, "trade": trade_side})
        self._seq += 1
        oid = f"o{self._seq}"
        # 레벨을 통과하지 않은 post_only 는 체결하지 않고 호가에 남겨 둔다.
        if order_type == "limit" and price is not None and trade_side == "open":
            px = float(price)
            through = (hold_side == "long" and self.price < px) or (
                hold_side == "short" and self.price > px
            )
            if not through:
                self.orders[oid] = {
                    "id": oid, "clientOrderId": client_oid, "symbol": symbol, "type": order_type,
                    "side": side, "amount": qty, "price": px, "average": None, "filled": 0,
                    "status": "open", "reduceOnly": False, "postOnly": tif == "post_only",
                    "timeInForce": tif, "fee": None,
                    "info": {"posSide": hold_side},
                }
                return normalize_order(self.orders[oid], hold_side=hold_side, trade_side=trade_side)
        fill_price = self.price
        q, avg = self.pos[hold_side]
        if trade_side == "open":
            new_q = q + qty
            self.pos[hold_side] = [new_q, (avg * q + fill_price * qty) / new_q]
        else:
            self.pos[hold_side] = [max(0.0, q - qty), avg]
        self.orders[oid] = {
            "id": oid, "clientOrderId": client_oid, "symbol": symbol, "type": order_type,
            "side": side, "amount": qty, "average": fill_price, "filled": qty,
            "status": "closed", "reduceOnly": trade_side == "close",
            "fee": {"cost": fill_price * qty * TAKER, "currency": "USDT"},
            "info": {"posSide": hold_side},
        }
        return normalize_order({**self.orders[oid], "filled": 0, "status": "open"},
                               hold_side=hold_side, trade_side=trade_side)

    async def fetch_order(self, order_id, symbol, hold_side="", trade_side=""):
        return normalize_order(self.orders[order_id], hold_side=hold_side, trade_side=trade_side)


async def push_reentry_move(
    strat: GridMartingaleStrategy,
    price: float,
    *,
    side: str = "long",
    points: float | None = None,
) -> None:
    """기준 봉 시가를 맞춰, price 가 그 시가에서 side 쪽으로 points 만큼 온 상태를 넣는다.

    points 를 생략하면 전략에 저장된 기준(기본 250)과 같게 맞춘다.
    그보다 작게 주면 범위 안이라 진입하지 않는다.
    """
    from strategies.strategy_01_grid_martingale.reentry_move import timeframe_ms

    need = float(strat.reentry_points if points is None else points)
    dur = timeframe_ms(strat.reentry_tf) or 300_000
    now_ms = int(time.time() * 1000)
    period = (now_ms // dur) * dur
    if now_ms - period > dur - 5_000:
        now_ms = period + dur // 2
        period = (now_ms // dur) * dur
    now_sec = now_ms / 1000.0
    opened = float(price) - need if side == "long" else float(price) + need
    candle = {
        "ts": period,
        "open": opened,
        "high": max(float(price), opened),
        "low": min(float(price), opened),
        "close": float(price),
        "volume": 0.0,
    }
    with patch(
        "strategies.strategy_01_grid_martingale.grid_martingale.time.time",
        return_value=now_sec,
    ):
        await strat.on_kline(strat.reentry_tf, [candle])
        if strat._pending_reentry:
            await strat.on_ticker(float(price), now_ms)


async def _wait_for(cond, timeout: float = 5.0) -> None:
    loop = asyncio.get_event_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        if cond():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("조건이 시간 안에 충족되지 않음")


def _config(rest: FakeRest) -> Dict[str, Any]:
    return {
        "symbol": SYMBOL, "leverage": 1, "investment_usdt": 100.0,
        "direction_tf": "5m", "entry_tf": "1m", "_rest": rest,
        "grid": {
            "initial_lot": 0.01,
            # 0.01 BTC × 가짜 현재가. 가격이 FAKE_PRICE 이면 기존 테스트의 수량 0.01 과 같다.
            "first_entry_usdt": 0.01 * FAKE_PRICE,
            "profit_trail": True,
            "trail_activate_pct": 0.003, "basket_tp": 5.0, "basket_sl": 0.0,
        },
        "risk": {"max_loss_pct": 0.9, "volatility_pause": False},
    }


def reset_shared(price: float = FAKE_PRICE) -> None:
    """테스트용 공유 상태. 진입 금액은 이 가격으로 나눈다."""
    shared._state = shared.SharedState()
    if price > 0:
        shared.update_state(last_price=price)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(gm, "_SYNC_QUIET_SEC", 0.05)
    reset_shared()
    return tmp_path


def test_entry_is_real_order_and_stop_waits_then_exits_and_reenters(env) -> None:
    async def scenario() -> None:
        await db.init(str(env / "t.db"))
        rest = FakeRest()
        strat = GridMartingaleStrategy(_config(rest))
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat.is_active and strat._awaiting_entry)

            # 1) 대시보드에서 롱 선택 → 실제 시장가 주문이 거래소로 나간다
            shared.update_state(cmd_start_long=True)
            await _wait_for(lambda: rest.pos["long"][0] > 0 and not strat._entry_inflight)
            assert rest.calls[0]["type"] == "market" and rest.calls[0]["side"] == "buy"
            assert rest.calls[0]["hold"] == "long" and rest.calls[0]["trade"] == "open"
            assert strat._tracker.long_qty == pytest.approx(0.01)
            assert strat._tracker.long_avg_price == pytest.approx(59676.9)
            # 수수료는 거래소가 준 값 그대로 (0.06%)
            assert strat._order_mgr.total_fee == pytest.approx(59676.9 * 0.01 * TAKER)

            # 2) 로그의 상황: +0.11% 올랐다가 진입가 아래로 → 예전엔 즉시 청산됐지만 이제는 유지
            ts = 1
            for p in (59700.0, 59742.9, 59674.8):
                rest.price = p
                await strat.on_ticker(p, ts)
                ts += 1
            assert strat._tracker.long_qty == pytest.approx(0.01)
            assert len(rest.calls) == 1

            # 3) 충분히 오른 뒤(+0.37%) 되돌림이 스탑에 닿으면 청산 → 자동 재진입
            for p in (59800.0, 59900.0):
                rest.price = p
                await strat.on_ticker(p, ts)
                ts += 1
            rest.price = 59800.0
            await strat.on_ticker(59800.0, ts)

            # 청산 직후에는 시장가 재진입을 하지 않고, 기준 시가 대비 포인트 이동을 기다린다.
            await _wait_for(lambda: any(c["trade"] == "close" for c in rest.calls))
            await _wait_for(lambda: strat._pending_reentry and strat._awaiting_entry)
            assert sum(1 for c in rest.calls if c["trade"] == "open" and c["type"] == "market") == 1
            await push_reentry_move(strat, rest.price, side="long")
            await _wait_for(lambda: len(rest.calls) >= 3)
            assert rest.calls[1]["trade"] == "close" and rest.calls[1]["hold"] == "long"
            assert rest.calls[1]["side"] == "sell"
            assert rest.calls[2]["trade"] == "open"
            await _wait_for(lambda: strat._tracker.long_qty > 0 or strat._tracker.short_qty > 0)
            assert not strat._awaiting_entry
            assert strat._basket_open

            # 실현손익 + 수수료가 DB 바스켓에 거래소 값으로 기록됐는지
            conn = await db.get_conn()
            async with conn.execute(
                "SELECT result, total_fee FROM baskets WHERE end_at IS NOT NULL"
            ) as cur:
                rows = await cur.fetchall()
            assert len(rows) == 1 and rows[0]["result"] == "tp"
            assert rows[0]["total_fee"] > 0
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def test_first_entry_amount_sets_lot_and_martingale_base(env) -> None:
    async def scenario() -> None:
        await db.init(str(env / "t4.db"))
        rest = FakeRest()
        cfg = _config(rest)
        cfg["grid"]["lot_multiplier"] = 1.2
        strat = GridMartingaleStrategy(cfg)
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat.is_active and strat._awaiting_entry)
            await strat.on_ticker(59676.9, 1)
            # 대시보드: 금액 596.769 USDT + 롱 → 수량 0.01 이 아니라 금액÷현재가
            shared.update_state(cmd_first_entry_usdt=1193.538, cmd_start_long=True)
            await _wait_for(lambda: rest.pos["long"][0] > 0)
            assert rest.calls[0]["qty"] == pytest.approx(0.02, rel=1e-4)
            assert strat.initial_lot == pytest.approx(0.02, rel=1e-4)
            # 마틴게일 2회차 = 1회차 × 1.2
            assert strat._get_lot(2) == pytest.approx(0.02 * 1.2, rel=1e-4)
            assert shared.get_state().first_entry_usdt == pytest.approx(1193.538)
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def test_first_entry_rounds_to_nearest_step_not_down(env) -> None:
    """10 USDT 는 0.0001 BTC(5.97 USDT, 내림)가 아니라 가장 가까운 0.0002 BTC 로 진입한다."""
    async def scenario() -> None:
        await db.init(str(env / "t7.db"))
        rest = FakeRest()
        rest.qty_step = lambda symbol: 0.0001            # type: ignore[attr-defined]
        rest.min_amount = lambda symbol: 0.0001          # type: ignore[attr-defined]
        cfg = _config(rest)
        cfg["grid"]["lot_multiplier"] = 1.2
        strat = GridMartingaleStrategy(cfg)
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat.is_active and strat._awaiting_entry)
            await strat.on_ticker(59676.9, 1)
            shared.update_state(cmd_first_entry_usdt=10.0, cmd_start_long=True)
            await _wait_for(lambda: rest.pos["long"][0] > 0)
            assert rest.calls[0]["qty"] == pytest.approx(0.0002)
            # 마틴게일은 반올림 전 수량(0.0001676)에서 키운다: 2회차 0.000201→0.0002, 5회차 0.000347→0.0003
            assert strat._get_lot(2) == pytest.approx(0.0002)
            assert strat._get_lot(5) == pytest.approx(0.0003)
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def test_cost_basis_is_kept_for_reentry_and_martingale(env) -> None:
    """첫 진입 cost 가 재진입에도, 마틴게일 각 회차에도 USDT 기준으로 유지된다."""
    rest = FakeRest()
    rest.qty_step = lambda symbol: 0.0001                # type: ignore[attr-defined]
    rest.min_amount = lambda symbol: 0.0001              # type: ignore[attr-defined]
    cfg = _config(rest)
    cfg["grid"].update({"lot_multiplier": 1.2, "first_entry_usdt": 120.0})
    strat = GridMartingaleStrategy(cfg)
    strat._rest = rest
    strat._last_ticker_price = 60000.0
    # 재진입: 같은 120 USDT 를 그 시점 가격으로 환산 (가격이 달라지면 수량만 달라진다)
    assert strat._lot_from_usdt(strat.first_entry_usdt) == pytest.approx(0.002)      # 120/60000
    strat._last_ticker_price = 40000.0
    assert strat._lot_from_usdt(strat.first_entry_usdt) == pytest.approx(0.003)      # 120/40000
    # 마틴게일: N회차 cost = 120 × 1.2^(N-1) 을 그 회차 진입가로 환산
    assert strat._get_lot(1, 60000.0) == pytest.approx(0.002)
    assert strat._get_lot(2, 60000.0) == pytest.approx(0.0024)                       # 144 USDT
    assert strat._get_lot(2, 48000.0) == pytest.approx(0.003)                        # 144/48000
    assert strat._get_lot(3, 60000.0) == pytest.approx(0.0029)                       # 172.8/60000=0.00288


def test_cost_usdt_scales_notional_by_leverage_and_value_does_not(env) -> None:
    """cost-usdt 는 증거금, value-usdt 는 명목가치. 단위를 바꾸면 다음 랏도 바뀐다."""
    import json

    rest = FakeRest()
    rest.qty_step = lambda symbol: 0.0001                # type: ignore[attr-defined]
    rest.min_amount = lambda symbol: 0.0001              # type: ignore[attr-defined]
    cfg = _config(rest)
    cfg["leverage"] = 10
    cfg["grid"].update({
        "lot_multiplier": 1.2,
        "first_entry_usdt": 120.0,
    })
    strat = GridMartingaleStrategy(cfg)
    strat._rest = rest
    strat._last_ticker_price = 60000.0
    assert strat.first_entry_unit == "cost-usdt"
    # 증거금 120 × 10배 = 명목 1200 → 0.02 BTC. 2회차는 0.024
    assert strat._lot_from_usdt(120.0) == pytest.approx(0.02)
    assert strat._get_lot(2, 60000.0) == pytest.approx(0.024)

    strat._apply_knobs(json.dumps({"first_entry_unit": "value-usdt"}))
    assert strat.first_entry_unit == "value-usdt"
    assert shared.get_state().first_entry_unit == "value-usdt"
    # 같은 120 은 이제 명목 120 → 0.002 BTC
    assert strat._lot_from_usdt(120.0) == pytest.approx(0.002)
    assert strat._get_lot(1, 60000.0) == pytest.approx(0.002)
    assert strat._get_lot(2, 60000.0) == pytest.approx(0.0024)


def _margin_rest(initial: str, stuck: bool = False) -> FakeRest:
    rest = FakeRest()
    rest.mode = initial
    rest.mm_calls = []

    async def fetch_margin_mode(symbol):
        return rest.mode

    async def set_margin_mode(symbol, mm=None):
        return True

    async def set_leverage(symbol, lev, mm=None):
        rest.mm_calls.append((lev, mm))
        if not stuck:
            rest.mode = mm
        return True
    rest.fetch_margin_mode = fetch_margin_mode            # type: ignore[attr-defined]
    rest.set_margin_mode = set_margin_mode                # type: ignore[attr-defined]
    rest.set_leverage = set_leverage                      # type: ignore[attr-defined]
    return rest


def test_dashboard_margin_mode_is_applied_before_entry(env) -> None:
    async def scenario() -> None:
        await db.init(str(env / "t8.db"))
        rest = _margin_rest("crossed")          # 거래소는 교차 상태
        strat = GridMartingaleStrategy(_config(rest))
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat.is_active and strat._awaiting_entry)
            shared.update_state(cmd_margin_mode="isolated", cmd_start_long=True)
            await _wait_for(lambda: rest.pos["long"][0] > 0)
            assert rest.mm_calls == [(1, "isolated")]
            assert shared.get_state().margin_mode == "isolated"
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def test_entry_leverage_overrides_config(env) -> None:
    """매매 페이지에서 고른 레버리지를 진입 전에 거래소와 전략에 반영한다."""
    async def scenario() -> None:
        await db.init(str(env / "t8b.db"))
        rest = _margin_rest("isolated")
        strat = GridMartingaleStrategy(_config(rest))
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat.is_active and strat._awaiting_entry)
            shared.update_state(cmd_margin_mode="isolated", cmd_leverage=8,
                                cmd_investment_usdt=250.0, cmd_start_long=True)
            await _wait_for(lambda: rest.pos["long"][0] > 0)
            assert rest.mm_calls == [(8, "isolated")]
            assert strat.leverage == 8 and strat.investment == pytest.approx(250.0)
            assert shared.get_state().leverage == 8
            assert strat._long_grid.leverage == 8
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def test_margin_readback_mismatch_still_enters_once(env) -> None:
    """설정 조회가 교차로 남아도 레버리지 요청이 성공하면 한 번만 진입한다."""
    async def scenario() -> None:
        await db.init(str(env / "t9.db"))
        rest = _margin_rest("crossed", stuck=True)
        strat = GridMartingaleStrategy(_config(rest))
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat.is_active and strat._awaiting_entry)
            shared.update_state(cmd_margin_mode="isolated", cmd_start_long=True)
            await _wait_for(lambda: rest.pos["long"][0] > 0)
            assert len(rest.mm_calls) == 1
            assert rest.calls[0]["trade"] == "open"
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def test_leverage_rejection_blocks_entry(env) -> None:
    async def scenario() -> None:
        await db.init(str(env / "t9b.db"))
        rest = _margin_rest("crossed", stuck=True)

        async def set_leverage(symbol, lev, mm=None):
            rest.mm_calls.append((lev, mm))
            return False

        rest.set_leverage = set_leverage  # type: ignore[method-assign]
        strat = GridMartingaleStrategy(_config(rest))
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat.is_active and strat._awaiting_entry)
            shared.update_state(cmd_margin_mode="isolated", cmd_start_long=True)
            await _wait_for(lambda: "거부" in shared.get_state().last_error)
            await asyncio.sleep(0.3)
            assert len(rest.calls) == 0 and strat._awaiting_entry
            assert len(rest.mm_calls) == 1
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def test_margin_mode_command_travels_over_ui_bridge(tmp_path, monkeypatch) -> None:
    from utils import instance
    monkeypatch.setenv("TRADING_ROLE", "ui")
    monkeypatch.setenv("TRADING_PROFILE", "demo")
    path = tmp_path / "cmd.json"
    monkeypatch.setattr(instance, "cmd_file", lambda profile: path)
    shared.update_state(cmd_start_long=True, cmd_margin_mode="cross", cmd_leverage=10)
    import json
    assert json.loads(path.read_text()) == {
        "cmd_start_long": True, "cmd_margin_mode": "crossed", "cmd_leverage": 10,
    }
    assert shared.normalize_margin_mode("Isolated") == "isolated"
    assert shared.normalize_margin_mode("zzz") == ""


def test_auto_reentry_off_waits_after_basket_close(env) -> None:
    """체크박스로 자동 재진입을 끄면 청산 뒤 대시보드 대기 상태로 멈춘다."""
    async def scenario() -> None:
        await db.init(str(env / "t10.db"))
        rest = FakeRest()
        strat = GridMartingaleStrategy(_config(rest))
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat.is_active and strat._awaiting_entry)
            shared.update_state(cmd_auto_reentry="off", cmd_start_long=True)
            await _wait_for(lambda: rest.pos["long"][0] > 0)
            assert shared.get_state().auto_reentry is False

            # 스탑 청산 유도 (기존 테스트와 동일하게 수익→되돌림)
            ts = 1
            for p in (59800.0, 59900.0):
                rest.price = p
                await strat.on_ticker(p, ts)
                ts += 1
            rest.price = 59800.0
            await strat.on_ticker(59800.0, ts)

            await _wait_for(lambda: any(c["trade"] == "close" for c in rest.calls))
            await _wait_for(lambda: strat._awaiting_entry)
            # 재진입 시장가는 없다. 청산 전에 걸어 둔 그리드 지정가는 진입이 아니다.
            assert sum(1 for c in rest.calls if c["trade"] == "open" and c["type"] == "market") == 1
            assert shared.get_state().awaiting_entry is True
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def test_force_close_long_from_dashboard(env) -> None:
    """대시보드 롱 강제청산 → 시장가 청산 후 대기 상태(자동 재진입 없음)."""
    async def scenario() -> None:
        await db.init(str(env / "t_force.db"))
        rest = FakeRest()
        strat = GridMartingaleStrategy(_config(rest))
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat.is_active and strat._awaiting_entry)
            await strat.on_ticker(59676.9, 1)
            shared.update_state(cmd_start_long=True)
            await _wait_for(lambda: rest.pos["long"][0] > 0)
            open_count = sum(1 for c in rest.calls if c["trade"] == "open")

            shared.update_state(cmd_close_long=True)
            await _wait_for(lambda: any(c["trade"] == "close" and c["hold"] == "long"
                                        for c in rest.calls))
            await _wait_for(lambda: strat._awaiting_entry)
            assert rest.pos["long"][0] == 0.0
            assert sum(1 for c in rest.calls if c["trade"] == "open") == open_count
            assert shared.get_state().awaiting_entry is True
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def test_force_close_command_travels_over_ui_bridge(tmp_path, monkeypatch) -> None:
    from utils import instance
    monkeypatch.setenv("TRADING_ROLE", "ui")
    monkeypatch.setenv("TRADING_PROFILE", "demo")
    path = tmp_path / "cmd_force.json"
    monkeypatch.setattr(instance, "cmd_file", lambda profile: path)
    shared.update_state(cmd_close_short=True)
    import json
    assert json.loads(path.read_text()) == {"cmd_close_short": True}


def test_bitget_external_close_resets_dashboard_to_awaiting(env) -> None:
    """Bitget 에서 직접 청산하면 로컬도 비우고 첫 진입 대기로 돌아간다."""
    async def scenario() -> None:
        await db.init(str(env / "t_ext_flat.db"))
        rest = FakeRest()
        strat = GridMartingaleStrategy(_config(rest))
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat.is_active and strat._awaiting_entry)
            await strat.on_ticker(59676.9, 1)
            shared.update_state(cmd_start_long=True)
            await _wait_for(lambda: rest.pos["long"][0] > 0 and not strat._awaiting_entry)
            await _wait_for(lambda: shared.get_state().long_qty > 0)
            assert strat._tracker.long_qty > 0

            # 거래소에서 수동 청산된 것처럼 포지션을 비운다 (봇 주문 없음)
            rest.pos["long"] = [0.0, 0.0]
            await strat._reconcile_exchange_positions(force=True, reason="periodic")
            await _wait_for(lambda: strat._awaiting_entry)
            st = shared.get_state()
            assert st.long_qty == 0.0
            assert st.awaiting_entry is True
            assert st.initial_direction == ""
            assert not any(c["trade"] == "close" for c in rest.calls)
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def test_start_adopts_existing_bitget_position(env) -> None:
    """시작 시 Bitget 에 포지션이 있으면 인수해 진입 중 상태로 연결한다."""
    async def scenario() -> None:
        await db.init(str(env / "t_adopt.db"))
        rest = FakeRest()
        rest.pos["long"] = [0.01, 59676.9]
        strat = GridMartingaleStrategy(_config(rest))
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat.is_active and not strat._awaiting_entry)
            st = shared.get_state()
            assert st.long_qty == 0.01
            assert st.awaiting_entry is False
            assert st.initial_direction == "long"
            assert st.cycle_status_ko == "Bitget 기준으로 포지션 진행 중"
            assert st.next_action_ko == "포지션 유지"
            assert len(rest.calls) == 0  # 새로 주문하지 않고 인수만
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def test_first_entry_amount_too_small_is_rejected(env) -> None:
    async def scenario() -> None:
        await db.init(str(env / "t5.db"))
        rest = FakeRest()
        rest.min_amount = lambda symbol: 0.001          # type: ignore[attr-defined]
        strat = GridMartingaleStrategy(_config(rest))
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat.is_active and strat._awaiting_entry)
            await strat.on_ticker(59676.9, 1)
            shared.update_state(cmd_first_entry_usdt=10.0, cmd_start_long=True)   # 0.000167 < 0.001
            await _wait_for(lambda: "너무 작습니다" in shared.get_state().last_error)
            await _wait_for(lambda: strat._awaiting_entry)
            assert len(rest.calls) == 0
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def test_first_entry_below_precision_gives_min_cost_hint(env) -> None:
    """ccxt 가 '최소 수량 정밀도' 예외를 던져도 원인(최소 cost)을 알려 준다."""
    async def scenario() -> None:
        await db.init(str(env / "t6.db"))
        rest = FakeRest()

        def _prec(symbol, qty):
            raise RuntimeError("bitget amount of BTC/USDT:USDT must be greater than "
                               "minimum amount precision of 0.0001")
        rest.amount_to_precision = _prec                 # type: ignore[attr-defined]
        strat = GridMartingaleStrategy(_config(rest))
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat.is_active and strat._awaiting_entry)
            await strat.on_ticker(59676.9, 1)
            shared.update_state(cmd_first_entry_usdt=3.0, cmd_start_long=True)
            await _wait_for(lambda: "너무 작습니다" in shared.get_state().last_error)
            assert "금액을 늘려" in shared.get_state().last_error
            await _wait_for(lambda: strat._awaiting_entry)
            assert len(rest.calls) == 0
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def test_order_rejection_keeps_engine_alive_and_waits_for_retry(env) -> None:
    async def scenario() -> None:
        await db.init(str(env / "t2.db"))
        rest = FakeRest()
        rest.fail_next_order = RuntimeError("40014 Incorrect permissions")
        strat = GridMartingaleStrategy(_config(rest))
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat.is_active and strat._awaiting_entry)
            shared.update_state(cmd_start_long=True)
            await _wait_for(lambda: "Incorrect permissions" in shared.get_state().last_error)
            # 예외로 죽지 않고 다시 진입 대기 상태로 돌아온다
            await _wait_for(lambda: strat._awaiting_entry)
            assert not task.done()
            assert rest.pos["long"][0] == 0

            # 재시도하면 정상 진입
            shared.update_state(cmd_start_long=True)
            await _wait_for(lambda: rest.pos["long"][0] > 0)
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def test_existing_exchange_position_is_adopted_at_start(env) -> None:
    async def scenario() -> None:
        await db.init(str(env / "t3.db"))
        rest = FakeRest()
        rest.pos["short"] = [0.02, 60000.0]
        strat = GridMartingaleStrategy(_config(rest))
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat.is_active and strat._tracker is not None)
            await _wait_for(lambda: strat._tracker.short_qty > 0)
            assert strat._tracker.short_avg_price == 60000.0
            assert not strat._awaiting_entry     # 이미 포지션이 있으면 방향 선택을 기다리지 않는다
            assert shared.get_state().cycle_status_ko == "Bitget 기준으로 포지션 진행 중"
            assert len(rest.calls) == 0          # 새 주문 없음
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def test_grid_add_entry_fires_on_tick_without_bar_close(env) -> None:
    """추가 진입은 봉 마감이 아니라 ticker 로 그리드 가격에 닿는 즉시 나간다."""
    async def scenario() -> None:
        await db.init(str(env / "t11.db"))
        rest = FakeRest()
        strat = GridMartingaleStrategy(_config(rest))
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat.is_active and strat._awaiting_entry)
            shared.update_state(cmd_start_long=True)
            await _wait_for(lambda: rest.pos["long"][0] > 0)

            # 평균가에 있으면 그리드 가격에 post_only 를 미리 건다. 봉 마감은 기다리지 않는다.
            avg = strat._tracker.long_avg_price
            level = avg * (1 - 0.06)
            await strat.on_ticker(avg, 1)
            await _wait_for(lambda: any(c["type"] == "limit" for c in rest.calls))
            assert strat._long_grid.level == pytest.approx(level)
            assert shared.get_state().long_grid_price == pytest.approx(level)
            assert rest.calls[-1]["type"] == "limit" and rest.calls[-1]["price"] == pytest.approx(level)

            # 아직 그리드 위 → 시장가 추가 없음
            rest.price = level + 50
            await strat.on_ticker(level + 50, 2)
            await asyncio.sleep(0.1)
            assert sum(1 for c in rest.calls if c["type"] == "market") == 1

            # 그리드를 통과하면 그 틱에 지정가를 취소하고 시장가로 체결
            rest.price = level - 100
            await strat.on_ticker(level - 100, 3)
            await _wait_for(lambda: strat._tracker.long_entries == 2)
            markets = [c for c in rest.calls if c["type"] == "market" and c["trade"] == "open"]
            assert len(markets) == 2
            assert markets[-1]["hold"] == "long" and markets[-1]["qty"] == pytest.approx(
                strat._get_lot(2, level - 100)
            )

            # 같은 가격에서 시장가를 한 번 더 내지 않는다. 다음 칸 지정가는 더 아래다.
            await strat.on_ticker(level - 100, 4)
            await asyncio.sleep(0.8)
            await strat.on_ticker(level - 100, 5)
            await asyncio.sleep(0.2)
            assert sum(1 for c in rest.calls if c["type"] == "market" and c["trade"] == "open") == 2
            assert strat._long_grid.level < level
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def test_grid_add_rests_at_level_and_markets_when_through(env) -> None:
    """레벨 안이면 그 가격에 post_only. 이미 통과했으면 시장가."""
    async def scenario() -> None:
        await db.init(str(env / "t12.db"))
        rest = FakeRest()
        rest.pos["short"] = [0.02, 60000.0]            # 숏만 보유한 채 시작
        strat = GridMartingaleStrategy(_config(rest))
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat._tracker is not None and strat._tracker.short_qty > 0)
            level = 60000.0 * (1 + 0.06)
            await strat.on_ticker(60000.0, 1)
            assert strat._short_grid.level == pytest.approx(level)
            assert shared.get_state().short_grid_price == pytest.approx(level)
            await _wait_for(lambda: any(c["type"] == "limit" for c in rest.calls))
            call = next(c for c in rest.calls if c["type"] == "limit")
            assert call["hold"] == "short" and call["side"] == "sell" and call["trade"] == "open"
            assert call["tif"] == "post_only" and call["price"] == pytest.approx(level)

            rest.price = level + 200
            shared.update_state(bid_price=level + 199, ask_price=level + 201)
            await strat.on_ticker(level + 200, 2)
            await _wait_for(lambda: any(c["type"] == "market" and c["hold"] == "short" for c in rest.calls))
            market = next(c for c in rest.calls if c["type"] == "market" and c["hold"] == "short")
            assert market["trade"] == "open" and market["side"] == "sell"
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def test_grid_is_not_watched_while_paused_or_waiting(env) -> None:
    async def scenario() -> None:
        await db.init(str(env / "t13.db"))
        rest = FakeRest()
        rest.pos["long"] = [0.01, 60000.0]
        strat = GridMartingaleStrategy(_config(rest))
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat._tracker is not None and strat._tracker.long_qty > 0)
            level = 60000.0 * 0.94
            shared.update_state(is_paused=True)
            rest.price = level - 100
            await strat.on_ticker(level - 100, 1)
            await asyncio.sleep(0.2)
            assert len(rest.calls) == 0                 # 일시정지 중에는 진입하지 않는다
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def test_periodic_sync_picks_up_external_position_change(env, monkeypatch) -> None:
    """봉 마감 동기화가 없어도, 수동 주문 등으로 어긋난 포지션이 주기적으로 맞춰진다."""
    monkeypatch.setattr(gm, "_SYNC_INTERVAL_SEC", 0.1)

    async def scenario() -> None:
        await db.init(str(env / "t14.db"))
        rest = FakeRest()
        rest.pos["long"] = [0.01, 60000.0]
        strat = GridMartingaleStrategy(_config(rest))
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat._tracker is not None and strat._tracker.long_qty > 0)
            await strat.on_ticker(60000.0, 1)
            rest.pos["long"] = [0.03, 59000.0]               # 거래소에서 수동으로 추가 매수
            ts = 2
            end = asyncio.get_event_loop().time() + 3.0
            while strat._tracker.long_qty < 0.029 and asyncio.get_event_loop().time() < end:
                await strat.on_ticker(60000.0, ts)
                ts += 1
                await asyncio.sleep(0.05)
            assert strat._tracker.long_qty == pytest.approx(0.03)
            assert strat._tracker.long_avg_price == pytest.approx(59000.0)
            # 그리드 가격도 새 평균가 기준으로 바뀐다
            await strat.on_ticker(60000.0, ts)
            assert strat._long_grid.level == pytest.approx(59000.0 * 0.94)
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def test_unknown_order_outcome_resyncs_position_instead_of_resending(env) -> None:
    """WS 주문 결과를 확인하지 못하면 재전송하지 않고, 거래소 포지션으로 장부를 확정한다."""
    from core.exchange.bitget_ws_trade import OrderOutcomeUnknown

    async def scenario() -> None:
        await db.init(str(env / "t15.db"))
        rest = FakeRest()
        rest.pos["long"] = [0.01, 60000.0]
        strat = GridMartingaleStrategy(_config(rest))
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat._tracker is not None and strat._tracker.long_qty > 0)
            await strat.on_ticker(60000.0, 1)
            await asyncio.sleep(0.2)                         # 첫 주기 동기화가 끝나길 기다린다
            level = 60000.0 * 0.94
            # 주문은 실제로 체결됐지만(거래소 포지션 증가) 응답을 못 받은 상황
            rest.pos["long"] = [0.022, 58000.0]
            rest.fail_next_order = OrderOutcomeUnknown("ACK 시간초과")
            before = len(rest.calls)                       # 통과 전에 걸어 둔 지정가
            rest.price = level - 100
            await strat.on_ticker(level - 100, 2)
            await _wait_for(lambda: strat._tracker.long_qty > 0.021)
            assert strat._tracker.long_avg_price == pytest.approx(58000.0)
            assert len(rest.calls) == before               # 결과 불명 주문은 다시 보내지 않았다
            assert "결과 불명" in shared.get_state().last_error
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def _step_qty(usdt: float, price: float, mult: float = 1.0, step: float = 0.0001) -> float:
    raw = usdt * mult / price
    return round(max(1, round(raw / step)) * step, 10)


def test_persist_first_entry_usdt_keeps_other_grid_fields(tmp_path, monkeypatch) -> None:
    """첫 진입 금액만 프로필 설정에 남기고 간격·손절 한도는 그대로 둔다."""
    from utils import instance as inst

    path = tmp_path / "settings.demo.yaml"
    path.write_text(
        "grid:\n  initial_lot: 0.01\n  basket_sl: 0.15\n  base_interval: 0.06\n"
        "risk:\n  max_loss_pct: 0.3\n"
        "trading:\n  symbol: BTC\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(inst, "settings_path", lambda profile: path)
    monkeypatch.delenv("TRADING_PROFILE", raising=False)
    assert inst.persist_first_entry_usdt(100.0, "demo") is True
    loaded = inst.load_settings("demo")
    assert loaded["grid"]["first_entry_usdt"] == pytest.approx(100.0)
    assert loaded["grid"]["initial_lot"] == pytest.approx(0.01)
    assert loaded["grid"]["basket_sl"] == pytest.approx(0.15)
    assert loaded["grid"]["base_interval"] == pytest.approx(0.06)
    assert loaded["risk"]["max_loss_pct"] == pytest.approx(0.3)
    assert inst.persist_first_entry_usdt(100.0, "demo") is True
    assert inst.persist_first_entry_usdt(999.0, None) is False
    assert inst.load_settings("demo")["grid"]["first_entry_usdt"] == pytest.approx(100.0)
    assert "first_entry_unit" not in inst.load_settings("demo")["grid"]
    assert inst.persist_first_entry_usdt(100.0, "demo", "value-usdt") is True
    assert inst.load_settings("demo")["grid"]["first_entry_unit"] == "value-usdt"
    assert inst.load_settings("demo")["grid"]["basket_sl"] == pytest.approx(0.15)
    assert inst.persist_first_entry_usdt(100.0, "demo", "cost-usdt") is True
    assert inst.load_settings("demo")["grid"]["first_entry_unit"] == "cost-usdt"
    assert inst.load_settings("demo")["grid"]["first_entry_usdt"] == pytest.approx(100.0)


def test_start_uses_saved_usdt_not_initial_lot(env) -> None:
    """시작 명령에 금액을 다시 싣지 않아도, 설정에 남은 USDT 로 수량을 계산한다."""
    async def scenario() -> None:
        await db.init(str(env / "t_saved_usdt.db"))
        rest = FakeRest()
        rest.price = 50000.0
        cfg = _config(rest)
        cfg["grid"]["first_entry_usdt"] = 100.0
        cfg["grid"]["initial_lot"] = 0.01
        reset_shared(50000.0)
        strat = GridMartingaleStrategy(cfg)
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat.is_active and strat._awaiting_entry)
            shared.update_state(cmd_start_long=True)
            await _wait_for(lambda: rest.pos["long"][0] > 0)
            assert rest.calls[0]["qty"] == pytest.approx(0.002)
            assert rest.calls[0]["qty"] != pytest.approx(0.01)
            assert strat.first_entry_usdt == pytest.approx(100.0)
            assert shared.get_state().first_entry_usdt == pytest.approx(100.0)
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def test_zero_usdt_does_not_open_initial_lot(env) -> None:
    """금액이 없으면 initial_lot 0.01 로 들어가지 않고 매매 페이지에서 기다린다."""
    async def scenario() -> None:
        await db.init(str(env / "t_zero_usdt.db"))
        rest = FakeRest()
        rest.price = 59550.8
        cfg = _config(rest)
        cfg["grid"]["first_entry_usdt"] = 0.0
        cfg["grid"]["initial_lot"] = 0.01
        reset_shared(59550.8)
        strat = GridMartingaleStrategy(cfg)
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat.is_active and strat._awaiting_entry)
            shared.update_state(cmd_start_long=True)
            await _wait_for(
                lambda: "첫 진입 금액" in shared.get_state().last_error and strat._awaiting_entry
            )
            await asyncio.sleep(0.4)
            assert rest.calls == []
            assert strat._awaiting_entry
            assert "initial_lot" in shared.get_state().last_error
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def test_restart_reentry_uses_saved_usdt_at_the_new_price(env) -> None:
    """재시작 후 남은 포지션을 인수한 뒤 청산하면, 재진입은 저장 금액 ÷ 새 가격이다.

    칸의 금액을 바꾸면 직전 체결 수량이나 initial_lot 0.01 이 아니라 그 금액을 쓴다.
    """
    import json

    async def scenario() -> None:
        await db.init(str(env / "t_reentry_usdt.db"))
        rest = FakeRest()
        rest.qty_step = lambda symbol: 0.0001            # type: ignore[attr-defined]
        rest.min_amount = lambda symbol: 0.0001          # type: ignore[attr-defined]
        price = 59550.8
        rest.price = price
        rest.pos["long"] = [0.0009, price]
        cfg = _config(rest)
        cfg["leverage"] = 10
        cfg["grid"].update({
            "first_entry_usdt": 100.0,
            "first_entry_unit": "value-usdt",
            "initial_lot": 0.01,
            "lot_multiplier": 1.2,
            "profit_trail": False,
            "chase_adds": False,
            "adverse_martingale": False,
        })
        reset_shared(price)
        strat = GridMartingaleStrategy(cfg)
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat.is_active and not strat._awaiting_entry)
            assert len(rest.calls) == 0
            assert strat._tracker.long_qty == pytest.approx(0.0009)
            assert strat.first_entry_usdt == pytest.approx(100.0)
            # 남은 0.0009 × 1.2(0.0011) 이나 initial_lot 0.01 × 1.2(0.012) 가 아니다
            assert strat._get_lot(2, price) == pytest.approx(_step_qty(100.0, price, 1.2))
            assert strat._get_lot(2, price) == pytest.approx(0.002)
            assert strat._get_lot(2, price) != pytest.approx(0.0011)
            assert strat._get_lot(2, price) != pytest.approx(0.012)

            strat._last_ticker_price = price
            shared.update_state(cmd_apply_strategy=json.dumps({"first_entry_usdt": 250.0}))
            await strat._handle_commands()
            assert strat.first_entry_usdt == pytest.approx(250.0)
            assert strat._get_lot(2, price) == pytest.approx(_step_qty(250.0, price, 1.2))

            await strat._execute_basket_close("tp", restart=True)
            assert strat._pending_reentry
            assert not any(c["trade"] == "open" for c in rest.calls)
            await push_reentry_move(strat, price, side="long")
            await _wait_for(lambda: any(c["trade"] == "open" for c in rest.calls))
            opened = [c for c in rest.calls if c["trade"] == "open" and c["type"] == "market"]
            assert opened
            got = opened[-1]["qty"]
            assert got == pytest.approx(_step_qty(250.0, price))
            assert got == pytest.approx(0.0042)
            assert got != pytest.approx(0.01)
            assert got != pytest.approx(0.0009)
            assert got != pytest.approx(_step_qty(100.0, price))
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())
