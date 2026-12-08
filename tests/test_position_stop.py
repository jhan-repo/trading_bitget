"""본전 보호 스탑을 Bitget 포지션 스탑으로 거는 경로.

엔진 계산과 거래소 주문이 같은 가격(본전 또는 더 이익인 잠금)을 쓰는지,
추가 진입 뒤에만 더 타이트하게 고치는지, 스탑 체결을 신규 진입으로 보지 않는지 확인한다.
"""
from __future__ import annotations

import asyncio
import math
from typing import Any, Dict, Optional

import pytest

from core.data import database as db
from core.exchange.bitget_rest import BitgetRest, StrategyOrderMissing
from core.order.position_tracker import PositionTracker
from strategies.strategy_01_grid_martingale import grid_martingale as gm
from strategies.strategy_01_grid_martingale.grid_martingale import GridMartingaleStrategy
from strategies.strategy_01_grid_martingale.position_stop import WorkingStop, plan_exchange_stop
from tests.test_strategy_live_flow import (
    SYMBOL, FakeRest, _config, _wait_for, push_reentry_move, reset_shared,
)
from ui import state as shared


def test_plan_places_once_and_does_not_chase_every_tick() -> None:
    eps = 0.006
    creep = 6.0
    assert plan_exchange_stop(
        "short", 59188.7, 59111.0, 0.022, 59333.0, 59284.67, None,
        eps=eps, creep=creep,
    ) == "place"
    working = WorkingStop("sl1", 59188.7, qty=0.022, avg=59333.0, even_break=59284.67)
    # 같은 가격·같은 평단이면 주문을 건드리지 않는다.
    assert plan_exchange_stop(
        "short", 59188.7, 59111.0, 0.022, 59333.0, 59284.67, working,
        eps=eps, creep=creep,
    ) == "keep"
    # 고점이 1달러 더 가도 간격이 creep 보다 작으면 수정하지 않는다.
    assert plan_exchange_stop(
        "short", 59188.0, 59110.0, 0.022, 59333.0, 59284.67, working,
        eps=eps, creep=creep,
    ) == "keep"
    # 충분히 더 이익이면 수정. 손실 쪽(더 높은 숏 스탑)으로는 안 올린다.
    assert plan_exchange_stop(
        "short", 59116.0, 59000.0, 0.022, 59333.0, 59284.67, working,
        eps=eps, creep=creep,
    ) == "modify"
    assert plan_exchange_stop(
        "short", 59200.0, 59111.0, 0.022, 59333.0, 59284.67, working,
        eps=eps, creep=creep,
    ) == "keep"


def test_plan_tightens_after_avg_change_and_never_toward_a_loss() -> None:
    eps = 0.006
    creep = 1000.0  # 고점 갱신만으로는 수정하지 않는 간격
    working = WorkingStop("sl1", 59188.7, qty=0.022, avg=59333.0, even_break=59284.67)
    # 평단·본전이 바뀌어 새 스탑이 더 이익이면 creep 을 기다리지 않는다.
    assert plan_exchange_stop(
        "short", 59140.0, 59111.0, 0.044, 59220.0, 59170.0, working,
        eps=eps, creep=creep,
    ) == "modify"
    # 걸려 있는 가격이 새 본전 손실 쪽이면 바로 당긴다.
    stale = WorkingStop("sl1", 59220.0, qty=0.022, avg=59333.0, even_break=59284.67)
    assert plan_exchange_stop(
        "short", 59180.0, 59150.0, 0.022, 59333.0, 59190.0, stale,
        eps=eps, creep=creep,
    ) == "modify"
    # 롱은 더 높은 스탑만 수정이다.
    long_working = WorkingStop("slL", 60117.0, qty=1.0, avg=60000.0, even_break=60048.0)
    assert plan_exchange_stop(
        "long", 60180.0, 60250.0, 1.0, 60000.0, 60048.0, long_working,
        eps=eps, creep=6.0,
    ) == "modify"
    assert plan_exchange_stop(
        "long", 60100.0, 60250.0, 1.0, 60000.0, 60048.0, long_working,
        eps=eps, creep=6.0,
    ) == "keep"
    assert plan_exchange_stop(
        "long", 0.0, 60000.0, 0.0, 0.0, 0.0, long_working, eps=eps, creep=6.0,
    ) == "cancel"


def test_plan_does_not_rest_a_new_stop_already_through_the_market() -> None:
    assert plan_exchange_stop(
        "short", 59188.7, 59200.0, 0.022, 59333.0, 59284.67, None,
        eps=0.01, creep=6.0,
    ) == "keep"
    assert plan_exchange_stop(
        "long", 60117.0, 60100.0, 1.0, 60000.0, 60048.0, None,
        eps=0.01, creep=6.0,
    ) == "keep"
    # 이미 걸린 스탑을 현재가 너머로 옮기면 25586 이 반복된다. 그대로 둔다.
    working = WorkingStop("slL", 46550.7, qty=0.0027, avg=45834.0, even_break=45871.0)
    assert plan_exchange_stop(
        "long", 46825.6, 46821.4, 0.0029, 46362.0, 46404.0, working,
        eps=0.005, creep=4.6,
    ) == "keep"
    short = WorkingStop("slS", 47000.0, qty=0.01, avg=47200.0, even_break=47150.0)
    assert plan_exchange_stop(
        "short", 46800.0, 46810.0, 0.01, 47200.0, 47150.0, short,
        eps=0.005, creep=4.6,
    ) == "keep"


def test_plan_keeps_the_same_exchange_tick_when_identity_shifts() -> None:
    """호가가 같으면 평단·본전이 조금 달라도 수정하지 않는다."""
    working = WorkingStop("slL", 46825.6, qty=0.0029, avg=46362.0, even_break=46404.0)
    assert plan_exchange_stop(
        "long", 46825.6, 46840.0, 0.0029, 46362.0166, 46404.0725, working,
        eps=0.0005, creep=4.6,
    ) == "keep"


class _StopEx:
    def __init__(self, *, round_up: bool) -> None:
        self.round_up = round_up
        self.bodies: list = []
        self.markets = {"BTC/USDT:USDT": {"id": "BTCUSDT"}}

    def price_to_precision(self, symbol: str, price: float) -> str:
        scaled = float(price) * 10
        nudged = math.ceil(scaled - 1e-9) if self.round_up else math.floor(scaled + 1e-9)
        return f"{nudged / 10:.1f}"

    async def privateUtaPostV3TradePlaceStrategyOrder(self, body: Dict[str, Any]) -> Dict[str, Any]:
        self.bodies.append(body)
        return {"code": "00000", "data": {"orderId": "sl1", "clientOid": body["clientOid"]}}


def _rest(round_up: bool = True) -> tuple[BitgetRest, _StopEx]:
    rest = BitgetRest("k", "s", "p", demo=True)
    ex = _StopEx(round_up=round_up)
    rest._exchange = ex  # type: ignore[assignment]
    rest.margin_mode = "isolated"
    return rest, ex


def test_stop_trigger_price_uses_the_exchange_tick() -> None:
    rest, _ = _rest(round_up=False)
    # BTC 호가는 0.1. 46825.6368 은 거래소에서 46825.6 이다.
    assert rest.stop_trigger_price(
        "BTC/USDT:USDT", "long", 46825.6368, 46404.0725,
    ) == 46825.6


def test_modify_stop_treats_the_same_tick_as_success() -> None:
    rest, ex = _rest(round_up=False)

    async def modify(body: Dict[str, Any]) -> Dict[str, Any]:
        ex.bodies.append(body)
        raise RuntimeError(
            'bitget {"code":"25600","msg":"No changes made to the TP/SL order"}'
        )

    ex.privateUtaPostV3TradeModifyStrategyOrder = modify  # type: ignore[attr-defined]
    ok = asyncio.run(rest.modify_position_stop(
        "BTC/USDT:USDT", "sl1", 46825.6368, "tb_slx",
        hold_side="long", even_break=46404.0725,
    ))
    assert ok is True
    assert ex.bodies[0]["stopLoss"] == "46825.6"


def test_place_stop_is_reduce_only_hedge_isolated_and_not_past_breakeven() -> None:
    rest, ex = _rest(round_up=True)
    # 숏: 호가가 본전 위로 반올림되면 본전 이하로 당긴다.
    placed = asyncio.run(rest.place_position_stop(
        "BTC/USDT:USDT", "short", 100.01, "tb_slabc", even_break=100.01,
    ))
    body = ex.bodies[0]
    assert body["category"] == "USDT-FUTURES"
    assert body["symbol"] == "BTCUSDT"
    assert body["type"] == "tpsl" and body["tpslMode"] == "full"
    assert body["marginMode"] == "isolated"
    assert body["posSide"] == "short" and body["side"] == "buy"
    assert body["reduceOnly"] == "yes"
    assert body["slOrderType"] == "market" and body["slTriggerBy"] == "market"
    assert "takeProfit" not in body
    assert float(body["stopLoss"]) <= 100.01
    assert placed["order_id"] == "sl1"
    assert placed["client_oid"] == "tb_slabc"

    rest_l, ex_l = _rest(round_up=False)
    asyncio.run(rest_l.place_position_stop(
        "BTC/USDT:USDT", "long", 100.09, "tb_sllong", even_break=100.09,
    ))
    long_body = ex_l.bodies[0]
    assert long_body["posSide"] == "long" and long_body["side"] == "sell"
    assert long_body["reduceOnly"] == "yes" and long_body["marginMode"] == "isolated"
    assert float(long_body["stopLoss"]) >= 100.09


class StopRest(FakeRest):
    """전략 테스트용. 포지션 스탑 호출만 기록하고 네트워크는 없다."""

    def __init__(self) -> None:
        super().__init__()
        self.placed: list = []
        self.modified: list = []
        self.cancelled: list = []
        self.stop_status = "pending"
        self.order_cancels: list = []
        self.cancel_missing = False
        self.reject_close = ""  # "" | "flat" | "open"

    async def cancel_order(self, order_id: str, symbol: str) -> bool:
        self.order_cancels.append(order_id)
        return await super().cancel_order(order_id, symbol)

    async def place_position_stop(self, symbol: str, hold_side: str, trigger_price: float,
                                  client_oid: str, even_break: float = 0.0) -> Dict[str, Any]:
        self.placed.append({
            "symbol": symbol, "hold_side": hold_side, "trigger": trigger_price,
            "client_oid": client_oid, "even_break": even_break,
        })
        return {"order_id": f"sl-{hold_side}", "client_oid": client_oid, "trigger_price": trigger_price}

    async def modify_position_stop(self, symbol: str, order_id: str, trigger_price: float,
                                   client_oid: str = "", hold_side: str = "",
                                   even_break: float = 0.0) -> bool:
        self.modified.append({
            "order_id": order_id, "trigger": trigger_price,
            "hold_side": hold_side, "even_break": even_break,
        })
        return True

    async def cancel_position_stop(self, order_id: str = "", client_oid: str = "") -> bool:
        self.cancelled.append({"order_id": order_id, "client_oid": client_oid})
        if self.cancel_missing:
            raise StrategyOrderMissing(
                'bitget {"code":"25575","msg":"strategy ID could not be found"}'
            )
        return True

    async def place_order(self, symbol, side, order_type, qty, price=None, tif="gtc",
                          hold_side="long", trade_side="open", reduce_only=False,
                          client_oid=None):
        if self.reject_close and trade_side == "close":
            if self.reject_close == "flat":
                self.pos[hold_side] = [0.0, 0.0]
            raise RuntimeError("bitget 22002 No position to close")
        return await super().place_order(
            symbol, side, order_type, qty, price, tif,
            hold_side, trade_side, reduce_only, client_oid,
        )

    async def find_position_stop(self, symbol: str, hold_side: str) -> Optional[Dict[str, Any]]:
        return None

    async def position_stop_status(self, order_id: str, symbol: str = "") -> str:
        return self.stop_status


def _armed_config(rest: StopRest) -> Dict[str, Any]:
    cfg = _config(rest)
    cfg["grid"]["chase_adds"] = False
    cfg["grid"]["adverse_martingale"] = False
    cfg["grid"]["profit_trail"] = True
    cfg["grid"]["trail_activate_pct"] = 0.003
    cfg["grid"]["avg_exit_profit_pct"] = 0.0
    cfg["grid"]["trail_keep_small"] = 0.65
    cfg["grid"]["trail_keep_large"] = 0.75
    cfg["grid"]["taker_fee_rate"] = 0.0006
    return cfg


def test_schedule_skips_modify_when_the_bitget_tick_is_unchanged() -> None:
    rest = StopRest()

    def snap(symbol: str, side: str, price: float, even_break: float = 0.0) -> float:
        return math.floor(float(price) * 10 + 1e-9) / 10.0

    rest.stop_trigger_price = snap  # type: ignore[attr-defined]
    strat = GridMartingaleStrategy(_armed_config(rest))
    strat._rest = rest
    strat._ex_stop["long"] = {
        "order_id": "sl-long",
        "client_oid": "tb_slx",
        "price": 46825.6,
        "qty": 0.0029,
        "avg": 46362.0,
        "even_break": 46404.0,
    }
    strat._schedule_exchange_stop(
        "long", 46825.6368, 0.0029, 46362.0166, 46404.0725, 46840.0,
    )
    assert rest.modified == []
    assert rest.placed == []


def test_unchanged_stop_modify_is_remembered_without_retry() -> None:
    async def scenario() -> None:
        rest = StopRest()

        async def modify(symbol, order_id, trigger_price, client_oid="",
                         hold_side="", even_break=0.0):
            rest.modified.append(trigger_price)
            raise RuntimeError(
                'bitget {"code":"25600","msg":"No changes made to the TP/SL order; '
                'please modify before submitting"}'
            )

        rest.modify_position_stop = modify  # type: ignore[method-assign]
        strat = GridMartingaleStrategy(_armed_config(rest))
        strat._rest = rest
        strat._ex_stop["long"] = {
            "order_id": "sl-long",
            "client_oid": "tb_slx",
            "price": 46550.7,
            "qty": 0.0027,
            "avg": 45834.0,
            "even_break": 45871.0,
        }
        await strat._apply_exchange_stop(
            "long", "modify", 46825.6, 0.0029, 46362.0166, 46404.0725,
        )
        assert strat._ex_stop["long"]["price"] == 46825.6
        assert strat._stop_next_try["long"] == 0.0
        assert strat._stop_busy["long"] is False

        strat._schedule_exchange_stop(
            "long", 46825.6, 0.0029, 46362.0166, 46404.0725, 46840.0,
        )
        assert len(rest.modified) == 1

    asyncio.run(scenario())


async def _quiet(strat: GridMartingaleStrategy) -> None:
    for _ in range(30):
        if not strat._bg_tasks and not any(strat._stop_busy.values()):
            return
        if strat._bg_tasks:
            await asyncio.gather(*list(strat._bg_tasks), return_exceptions=True)
        await asyncio.sleep(0.01)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(gm, "_SYNC_QUIET_SEC", 0.05)
    monkeypatch.setattr(gm, "_SYNC_INTERVAL_SEC", 10_000.0)
    reset_shared()
    return tmp_path


def test_exchange_stop_matches_tighter_trail_for_long_and_short(env) -> None:
    async def scenario() -> None:
        await db.init(str(env / "stops.db"))
        rest = StopRest()
        rest.price = 59333.0
        rest.pos["short"] = [0.022, 59333.0]
        rest.pos["long"] = [0.01, 60000.0]
        strat = GridMartingaleStrategy(_armed_config(rest))
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat._tracker is not None and strat._tracker.short_qty > 0)
            strat._short_open_fee = 0.28070015468
            strat._long_open_fee = 60000.0 * 0.01 * 0.0002

            await strat.on_ticker(59111.0, 1)
            await _quiet(strat)
            short_eb = strat._even_break_of("short")
            assert strat._short_stop > 0
            assert strat._short_stop <= short_eb
            assert rest.placed, "숏 스탑이 거래소에 걸리지 않았습니다"
            short_order = next(p for p in rest.placed if p["hold_side"] == "short")
            assert short_order["trigger"] <= short_eb + 1e-6
            assert short_order["trigger"] == pytest.approx(strat._short_stop)
            assert short_order["client_oid"].startswith("tb_sl")
            assert strat._order_mgr is not None
            assert strat._order_mgr._by_client[short_order["client_oid"]] == ("short", "close")

            # 같은 틱을 다시 봐도 취소·재주문을 반복하지 않는다.
            placed_n = len(rest.placed)
            await strat.on_ticker(59111.0, 2)
            await _quiet(strat)
            assert len(rest.placed) == placed_n
            assert rest.modified == []

            # 저점이 1달러만 갱신되면 거래소 스탑은 그대로다.
            await strat.on_ticker(59110.0, 3)
            await _quiet(strat)
            assert rest.modified == []

            # 저점이 충분히 더 가면 더 이익인 가격으로만 수정한다.
            await strat.on_ticker(59000.0, 4)
            await _quiet(strat)
            assert rest.modified
            assert rest.modified[-1]["trigger"] < short_order["trigger"]
            assert rest.modified[-1]["trigger"] <= strat._even_break_of("short") + 1e-6
            assert rest.modified[-1]["trigger"] == pytest.approx(strat._short_stop)

            # 롱은 숏 스탑을 건드리지 않도록 그 방향만 계산한다.
            # (한 틱의 가격이 숏 스탑을 동시에 치면 숏이 먼저 청산된다.)
            await strat._advance_side_stop("long", 60180.0)
            await _quiet(strat)
            long_eb = strat._even_break_of("long")
            assert strat._long_stop >= long_eb
            long_order = next(p for p in rest.placed if p["hold_side"] == "long")
            assert long_order["trigger"] >= long_eb - 1e-6
            assert long_order["trigger"] == pytest.approx(strat._long_stop)
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def test_add_tightens_exchange_stop_without_moving_it_to_a_loss(env) -> None:
    async def scenario() -> None:
        await db.init(str(env / "add.db"))
        rest = StopRest()
        rest.price = 59333.0
        rest.pos["short"] = [0.022, 59333.0]
        strat = GridMartingaleStrategy(_armed_config(rest))
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat._tracker is not None and strat._tracker.short_qty > 0)
            strat._short_open_fee = 0.28070015468
            await strat.on_ticker(59111.0, 1)
            await _quiet(strat)
            first = strat._short_stop
            assert first <= strat._even_break_of("short")

            # 더 낮은 가격에 같은 수량 추가 → 평단·본전이 내려가고 스탑은 더 이익이거나 같다.
            assert strat._tracker is not None
            strat._tracker.short_qty = 0.044
            strat._tracker.short_avg_price = (59333.0 * 0.022 + 59111.0 * 0.022) / 0.044
            strat._short_open_fee += 59111.0 * 0.022 * 0.0002
            await strat.on_ticker(59111.0, 2)
            await _quiet(strat)
            assert strat._short_stop <= strat._even_break_of("short") + 1e-6
            assert strat._short_stop <= first + 1e-6
            if rest.modified:
                assert rest.modified[-1]["trigger"] <= first + 1e-6
                assert rest.modified[-1]["trigger"] <= strat._even_break_of("short") + 1e-6
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def test_stop_fill_is_a_close_and_follows_reentry_rules(env) -> None:
    async def scenario() -> None:
        await db.init(str(env / "fill.db"))
        rest = StopRest()
        rest.price = 59333.0
        rest.pos["short"] = [0.022, 59333.0]
        strat = GridMartingaleStrategy(_armed_config(rest))
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat._tracker is not None and not strat._awaiting_entry)
            strat._short_open_fee = 0.28070015468
            await strat.on_ticker(59111.0, 1)
            await _quiet(strat)
            assert strat._ex_stop["short"]["order_id"]

            # 스탑 자식 주문은 clientOid 가 우리 것이면 청산이지 신규 진입이 아니다.
            assert strat._order_mgr is not None
            coid = strat._ex_stop["short"]["client_oid"]
            hold, trade = strat._sides_for_fill({
                "order_id": "child1",
                "client_oid": coid,
                "side": "buy",
                "hold_side": "short",
                "trade_side": "open",
                "info": {"posSide": "short", "side": "buy"},
            })
            assert (hold, trade) == ("short", "close")

            strat._pending["short"] = "resting-add"
            rest.orders["resting-add"] = {
                "id": "resting-add", "symbol": SYMBOL, "side": "sell", "amount": 0.01,
                "filled": 0, "status": "canceled", "info": {"posSide": "short"},
            }
            before = len(rest.calls)
            rest.pos["short"] = [0.0, 0.0]
            rest.stop_status = "filled"
            shared.update_state(auto_reentry=True)
            await strat._reconcile_exchange_positions(force=True, reason="tick")
            await _quiet(strat)
            assert strat._pending["short"] == ""
            assert "resting-add" in rest.order_cancels
            assert [c for c in rest.calls[before:] if c["trade"] == "open"] == []
            assert strat._pending_reentry and strat._awaiting_entry
            await push_reentry_move(strat, rest.price, side="long")
            await _quiet(strat)
            opens = [c for c in rest.calls[before:] if c["trade"] == "open"]
            assert opens, "스탑 체결 뒤 포인트 이동으로 재진입이 없습니다"
            assert all(c["trade"] != "open" or c["hold"] in ("long", "short") for c in opens)
            # 사라진 숏을 다시 '진입 체결'로 더하지 않는다. 재진입은 새 주문이다.
            assert strat._tracker is not None
            assert not strat._awaiting_entry
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def test_cancelled_stop_flat_is_not_treated_as_our_fill(env) -> None:
    """포지션만 사라지고 스탑은 체결이 아니면 외부 청산이라 재진입하지 않는다."""
    async def scenario() -> None:
        await db.init(str(env / "manual.db"))
        rest = StopRest()
        rest.price = 59333.0
        rest.pos["short"] = [0.022, 59333.0]
        strat = GridMartingaleStrategy(_armed_config(rest))
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat._tracker is not None and strat._tracker.short_qty > 0)
            await strat.on_ticker(59111.0, 1)
            await _quiet(strat)
            before = len(rest.calls)
            rest.pos["short"] = [0.0, 0.0]
            rest.stop_status = "cancelled"
            await strat._reconcile_exchange_positions(force=True, reason="tick")
            await _quiet(strat)
            assert [c for c in rest.calls[before:] if c["trade"] == "open"] == []
            assert strat._awaiting_entry
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def test_registered_stop_does_not_increase_position() -> None:
    """주문 장부에 청산으로 적힌 스탑은 수량을 늘리지 않는다."""
    t = PositionTracker()
    t.on_order_filled({
        "hold_side": "short", "trade_side": "open",
        "avg_price": 59333.0, "cum_exec_qty": 0.022,
    })
    t.on_order_filled({
        "hold_side": "short", "trade_side": "close",
        "avg_price": 59188.7, "cum_exec_qty": 0.022,
    })
    assert t.short_qty == 0
    assert t.long_qty == 0


def test_cancel_missing_strategy_does_not_warn(monkeypatch) -> None:
    rest, _ex = _rest()

    class _CancelEx(_StopEx):
        async def privateUtaPostV3TradeCancelStrategyOrder(self, body: Dict[str, Any]) -> Dict[str, Any]:
            raise RuntimeError(
                'bitget {"code":"25575","msg":"Failed to stop the strategy because the corresponding strategy ID could not be found"}'
            )

    rest._exchange = _CancelEx(round_up=True)  # type: ignore[assignment]
    warnings: list = []
    monkeypatch.setattr(BitgetRest, "_warn", lambda self, msg: warnings.append(msg))
    with pytest.raises(StrategyOrderMissing):
        asyncio.run(rest.cancel_position_stop(order_id="sl1"))
    assert warnings == []


def _capture_logs(monkeypatch):
    infos: list = []
    warns: list = []
    errors: list = []
    monkeypatch.setattr(gm.async_logger, "info", lambda msg, module="": infos.append(msg))
    monkeypatch.setattr(gm.async_logger, "warning", lambda msg, module="": warns.append(msg))
    monkeypatch.setattr(gm.async_logger, "error", lambda msg, module="": errors.append(msg))
    return infos, warns, errors


def test_stop_already_closed_is_info_and_finishes_the_basket(env, monkeypatch) -> None:
    """스탑이 먼저 청산하면 25575 를 실패로 남기지 않고 바스켓을 마감한다."""
    infos, warns, errors = _capture_logs(monkeypatch)

    async def scenario() -> None:
        await db.init(str(env / "already.db"))
        rest = StopRest()
        rest.price = 59401.6
        rest.pos["long"] = [0.0017, 59287.5]
        strat = GridMartingaleStrategy(_armed_config(rest))
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat._tracker is not None and strat._tracker.long_qty > 0)
            strat._remember_exchange_stop(
                "long", "sl-long", "tb_sllong", 59415.81, 0.0017, 59287.5, 59346.87,
            )
            rest.cancel_missing = True
            rest.pos["long"] = [0.0, 0.0]
            shared.update_state(auto_reentry=False, last_error="")
            before = len(rest.calls)
            await strat._close_side("long", 0.0017, 59401.6)
            await _quiet(strat)
            closes = [c for c in rest.calls[before:] if c["trade"] == "close"]
            assert closes == []
            assert any("long 거래소 스탑이 이미 청산함" in m for m in infos)
            assert not any("취소 실패" in m or "주문 거부" in m for m in warns + errors)
            assert shared.get_state().last_error == ""
            assert strat._awaiting_entry
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def test_missing_stop_keeps_warning_when_position_remains(env, monkeypatch) -> None:
    infos, warns, errors = _capture_logs(monkeypatch)

    async def scenario() -> None:
        await db.init(str(env / "remains.db"))
        rest = StopRest()
        rest.price = 59401.6
        rest.pos["long"] = [0.0017, 59287.5]
        strat = GridMartingaleStrategy(_armed_config(rest))
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat._tracker is not None and strat._tracker.long_qty > 0)
            strat._remember_exchange_stop(
                "long", "sl-long", "tb_sllong", 59415.81, 0.0017, 59287.5, 59346.87,
            )
            rest.cancel_missing = True
            shared.update_state(last_error="")
            await strat._close_side("long", 0.0017, 59401.6)
            await _quiet(strat)
            assert any("포지션이 남아 있습니다" in m for m in warns)
            assert any(c["trade"] == "close" and c["hold"] == "long" for c in rest.calls)
            assert shared.get_state().last_error == ""
            assert not any("주문 거부" in m for m in errors)
            assert not any("이미 청산함" in m for m in infos)
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def test_no_position_close_is_info_when_flat(env, monkeypatch) -> None:
    infos, warns, errors = _capture_logs(monkeypatch)

    async def scenario() -> None:
        await db.init(str(env / "nopos.db"))
        rest = StopRest()
        rest.price = 59401.6
        rest.pos["long"] = [0.0017, 59287.5]
        strat = GridMartingaleStrategy(_armed_config(rest))
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat._tracker is not None and strat._tracker.long_qty > 0)
            strat._remember_exchange_stop(
                "long", "sl-long", "tb_sllong", 59415.81, 0.0017, 59287.5, 59346.87,
            )
            rest.reject_close = "flat"
            shared.update_state(auto_reentry=False, last_error="")
            await strat._close_side("long", 0.0017, 59401.6)
            await _quiet(strat)
            assert any("long 거래소 스탑이 이미 청산함" in m for m in infos)
            assert not any("주문 거부" in m or "청산 주문 실패" in m for m in errors)
            assert shared.get_state().last_error == ""
            assert strat._awaiting_entry
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def test_no_position_close_stays_error_when_position_remains(env, monkeypatch) -> None:
    _infos, _warns, errors = _capture_logs(monkeypatch)

    async def scenario() -> None:
        await db.init(str(env / "still.db"))
        rest = StopRest()
        rest.price = 59401.6
        rest.pos["long"] = [0.0017, 59287.5]
        strat = GridMartingaleStrategy(_armed_config(rest))
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat._tracker is not None and strat._tracker.long_qty > 0)
            strat._remember_exchange_stop(
                "long", "sl-long", "tb_sllong", 59415.81, 0.0017, 59287.5, 59346.87,
            )
            rest.reject_close = "open"
            shared.update_state(last_error="")
            await strat._close_side("long", 0.0017, 59401.6)
            await _quiet(strat)
            assert shared.get_state().last_error
            assert "포지션이 남아 있는데" in shared.get_state().last_error
            assert any("포지션이 남아 있는데" in m for m in errors)
            assert not any("주문 거부" in m for m in errors)
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())
