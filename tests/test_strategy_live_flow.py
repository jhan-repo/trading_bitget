"""
실주문 경로 통합 테스트 — 가짜 거래소(FakeRest)로 전략 전체 흐름을 검증한다.

FakeRest 는 Bitget 처럼 시장가를 즉시 체결하고 수수료·포지션을 돌려준다.
(전략이 체결값을 '거래소가 알려준 값'으로만 쓰는지, 스탑·재진입이 맞는지 확인)
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional

import pytest

from core.data import database as db
from core.exchange.order_norm import normalize_order
from strategies.strategy_01_grid_martingale import grid_martingale as gm
from strategies.strategy_01_grid_martingale.grid_martingale import GridMartingaleStrategy
from ui import state as shared

SYMBOL = "BTC/USDT:USDT"
TAKER = 0.0006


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
        return True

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
        "grid": {"initial_lot": 0.01, "profit_trail": True,
                 "trail_activate_pct": 0.003, "basket_tp": 5.0, "basket_sl": 0.0},
        "risk": {"max_loss_pct": 0.9, "volatility_pause": False},
    }


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(gm, "_SYNC_QUIET_SEC", 0.05)
    shared._state = shared.SharedState()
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
            await _wait_for(lambda: rest.pos["long"][0] > 0)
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

            # 청산 주문(롱 청산 = sell/close) 후 새 사이클이 시장가로 재진입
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
            assert len(rest.calls) == 0          # 새 주문 없음
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())
