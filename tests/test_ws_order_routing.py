"""BitgetRest.place_order 의 WS 우선 전송·REST 폴백·불확실 결과 처리 검증 (가짜 거래소/가짜 WS)."""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional

import ccxt.async_support as ccxt
import pytest
from ccxt.base.errors import OrderNotFound

from core.exchange import bitget_rest as br
from core.exchange.bitget_rest import BitgetRest
from core.exchange.bitget_ws_trade import (
    OrderOutcomeUnknown, WsOrderRejected, WsTradeUncertain, WsTradeUnavailable,
)
from core.order import order_manager as om

SYMBOL = "BTC/USDT:USDT"


class FakeWs:
    def __init__(self) -> None:
        self.ready = True
        self.calls: List[Any] = []
        self.error: Optional[Exception] = None

    async def place_order(self, category: str, order: Dict[str, str]) -> Dict[str, Any]:
        self.calls.append((category, order))
        if self.error:
            raise self.error
        return {"order_id": "W1", "client_oid": order["clientOid"],
                "ctime": 1750034397008, "rtt_ms": 12.3}


class FakeExchange:
    def __init__(self) -> None:
        self.created: List[Dict[str, Any]] = []
        self.found: Optional[Dict[str, Any]] = None
        self.fetch_calls = 0

    def market(self, symbol: str) -> Dict[str, Any]:
        return {"id": "BTCUSDT", "quote": "USDT", "inverse": False}

    def amount_to_precision(self, symbol: str, qty: float) -> str:
        return f"{qty:.4f}"

    def price_to_precision(self, symbol: str, price: float) -> str:
        return f"{price:.1f}"

    async def create_order(self, **kw: Any) -> Dict[str, Any]:
        self.created.append(kw)
        return {"id": "R1", "clientOrderId": kw["params"].get("clientOrderId"), "symbol": kw["symbol"],
                "type": kw["type"], "side": kw["side"], "amount": kw["amount"],
                "price": kw.get("price"), "status": "open", "filled": 0}

    async def fetch_order(self, order_id: str, symbol: str, params: Optional[dict] = None) -> Dict[str, Any]:
        self.fetch_calls += 1
        if self.found is None:
            raise OrderNotFound("not found")
        return self.found


@pytest.fixture()
def env(monkeypatch):
    monkeypatch.setattr(br, "_RECOVER_DELAY", 0.0)
    rest = BitgetRest("k", "s", "p", demo=True)
    rest._exchange = FakeExchange()
    ws = FakeWs()
    rest.attach_ws_trade(ws)           # type: ignore[arg-type]
    return rest, rest._exchange, ws


def _place(rest: BitgetRest, **kw: Any) -> Dict[str, Any]:
    args: Dict[str, Any] = dict(symbol=SYMBOL, side="buy", order_type="market", qty=0.01,
                                hold_side="long", trade_side="open")
    args.update(kw)
    return asyncio.run(rest.place_order(**args))


def test_ws_is_used_when_ready_and_request_is_correct(env) -> None:
    rest, ex, ws = env
    o = _place(rest, side="sell", hold_side="short", order_type="limit", price=60000.04,
               tif="post_only", client_oid="tb_x1")
    assert ex.created == []                                    # REST 는 쓰이지 않는다
    category, args = ws.calls[0]
    assert category == "usdt-futures"
    assert args == {"symbol": "BTCUSDT", "orderType": "limit", "qty": "0.0100", "side": "sell",
                    "posSide": "short", "marginMode": "isolated", "clientOid": "tb_x1",
                    "price": "60000.0", "timeInForce": "post_only"}
    assert o["order_id"] == "W1" and o["client_oid"] == "tb_x1"
    assert o["status"] == "new" and o["hold_side"] == "short" and o["trade_side"] == "open"
    assert o["is_maker"] is True and o["price"] == 60000.0 and o["qty"] == 0.01


def test_market_order_has_no_price_or_tif_and_gets_client_oid(env) -> None:
    rest, ex, ws = env
    o = _place(rest, side="sell", hold_side="long", trade_side="close")     # 롱 청산
    _, args = ws.calls[0]
    assert "price" not in args and "timeInForce" not in args
    assert args["side"] == "sell" and args["posSide"] == "long"
    assert args["clientOid"].startswith("tb_") and len(args["clientOid"]) <= 32
    assert o["trade_side"] == "close" and o["is_maker"] is False


def test_falls_back_to_rest_when_ws_not_ready_or_not_attached(env) -> None:
    rest, ex, ws = env
    ws.ready = False
    o = _place(rest, client_oid="tb_a")
    assert ws.calls == [] and ex.created[0]["params"]["clientOrderId"] == "tb_a"
    assert o["order_id"] == "R1"

    ws.ready = True
    rest.attach_ws_trade(None)                                 # execution.ws_order=false
    _place(rest, client_oid="tb_b")
    assert ws.calls == [] and len(ex.created) == 2


def test_unavailable_ws_falls_back_to_rest_with_same_client_oid(env) -> None:
    rest, ex, ws = env
    ws.error = WsTradeUnavailable("끊김")
    o = _place(rest, client_oid="tb_c")
    assert ex.created[0]["params"]["clientOrderId"] == "tb_c" and o["order_id"] == "R1"


def test_exchange_rejection_is_raised_and_never_resent(env) -> None:
    rest, ex, ws = env
    ws.error = WsOrderRejected("40762", "The order size is greater than the max open size")
    with pytest.raises(ccxt.ExchangeError) as ei:
        _place(rest)
    assert "40762" in str(ei.value)
    assert ex.created == []                                    # 거절된 주문을 REST 로 다시 보내지 않는다


def test_uncertain_result_is_resolved_by_client_oid_lookup(env) -> None:
    rest, ex, ws = env
    ws.error = WsTradeUncertain("ACK 시간초과")
    ex.found = {"id": "X77", "clientOrderId": "tb_d", "symbol": SYMBOL, "type": "market", "side": "buy",
                "amount": 0.01, "average": 60000.0, "filled": 0.01, "status": "closed"}
    o = _place(rest, client_oid="tb_d")
    assert o["order_id"] == "X77" and o["status"] == "filled"
    assert ex.created == []                                    # 이미 들어간 주문 — 이중 전송 없음


def test_uncertain_open_order_is_not_resent_when_not_found(env) -> None:
    rest, ex, ws = env
    ws.error = WsTradeUncertain("연결 끊김")
    with pytest.raises(OrderOutcomeUnknown):
        _place(rest, client_oid="tb_e", trade_side="open")
    assert ex.created == [] and ex.fetch_calls == br._RECOVER_TRIES


def test_uncertain_close_order_is_resent_by_rest_when_not_found(env) -> None:
    rest, ex, ws = env
    ws.error = WsTradeUncertain("연결 끊김")
    o = _place(rest, client_oid="tb_f", side="sell", trade_side="close")
    assert ex.created[0]["params"]["clientOrderId"] == "tb_f"       # 같은 clientOid
    assert ex.created[0]["params"]["reduceOnly"] is True and o["order_id"] == "R1"


def test_request_build_failure_falls_back_to_rest_error_path(env) -> None:
    rest, ex, ws = env

    def boom(symbol: str, qty: float) -> str:
        raise ValueError("amount must be greater than minimum")
    ex.amount_to_precision = boom                              # type: ignore[assignment]
    _place(rest, client_oid="tb_g")
    assert ws.calls == [] and len(ex.created) == 1             # REST 가 같은 오류를 정식으로 보고한다


# ── OrderManager: WS 로 막 접수한 주문은 조회 API 에 늦게 보일 수 있다 ───────────────────

class _LateRest:
    def __init__(self, misses: int) -> None:
        self.misses = misses
        self.fetches = 0

    async def fetch_order(self, order_id: str, symbol: str, hold_side: str = "", trade_side: str = ""):
        self.fetches += 1
        if self.fetches <= self.misses:
            raise OrderNotFound("order does not exist")
        return {"order_id": order_id, "status": "filled", "cum_exec_qty": 0.01, "avg_price": 60000.0,
                "fee": 0.36, "hold_side": hold_side, "trade_side": trade_side}


def test_settle_tolerates_order_not_visible_right_after_ack() -> None:
    rest = _LateRest(misses=2)
    mgr = om.OrderManager(rest=rest, symbol=SYMBOL)           # type: ignore[arg-type]
    mgr._meta["W1"] = ("long", "open")
    o = asyncio.run(mgr._settle("W1", wait_terminal=False))
    assert o["status"] == "filled" and rest.fetches == 3


def test_settle_gives_up_after_retries_and_reports_error() -> None:
    rest = _LateRest(misses=99)
    mgr = om.OrderManager(rest=rest, symbol=SYMBOL)           # type: ignore[arg-type]
    mgr._meta["W2"] = ("long", "open")
    with pytest.raises(OrderNotFound):
        asyncio.run(mgr._settle("W2", wait_terminal=False))
    assert rest.fetches == om._NOT_FOUND_RETRIES + 1


def test_poll_delay_starts_short() -> None:
    assert om._poll_delay(0) == pytest.approx(0.05)
    assert om._poll_delay(2) == pytest.approx(0.15)
    assert om._poll_delay(50) == om._POLL_DELAY
