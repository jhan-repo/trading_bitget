"""BitgetRest — 주문 파라미터 구성과 API 키 권한 판정 (네트워크 없이 ccxt 호출을 가로챈다)."""
from __future__ import annotations

import asyncio
from typing import Any, Dict

import ccxt.async_support as ccxt

from core.exchange.bitget_rest import BitgetRest
from utils import api_permission as perm


class _Ex:
    """ccxt 거래소 대역."""

    def __init__(self) -> None:
        self.created: Dict[str, Any] = {}
        self.options: Dict[str, Any] = {}
        self.account_info: Any = None
        self.cancel_exc: Exception | None = None

    async def create_order(self, **kw: Any) -> Dict[str, Any]:
        self.created = kw
        return {"id": "42", "clientOrderId": kw["params"].get("clientOrderId"),
                "symbol": kw["symbol"], "type": kw["type"], "side": kw["side"],
                "amount": kw["amount"], "info": {}}

    async def privateSpotGetV2SpotAccountInfo(self) -> Dict[str, Any]:
        if isinstance(self.account_info, Exception):
            raise self.account_info
        return {"data": {"authorities": self.account_info}}

    async def cancel_order(self, order_id: str, symbol: str) -> None:
        if self.cancel_exc:
            raise self.cancel_exc


def _rest(uta: bool = False) -> tuple[BitgetRest, _Ex]:
    r = BitgetRest("k", "s", "p", demo=True)
    ex = _Ex()
    r._exchange = ex  # type: ignore[assignment]
    r.is_uta = uta
    return r, ex


def test_classic_close_uses_hedged_reduce_only_and_margin_mode() -> None:
    r, ex = _rest(uta=False)
    asyncio.run(r.place_order("BTC/USDT:USDT", "sell", "market", 0.01,
                              hold_side="long", trade_side="close", client_oid="tb_1"))
    p = ex.created["params"]
    assert p["hedged"] is True and p["reduceOnly"] is True
    assert p["marginMode"] == "isolated" and p["clientOrderId"] == "tb_1"
    assert "tradeSide" not in p and "holdSide" not in p   # ccxt 가 변환한다
    assert ex.created["price"] is None


def test_open_post_only_limit_has_no_reduce_only() -> None:
    r, ex = _rest(uta=False)
    asyncio.run(r.place_order("BTC/USDT:USDT", "buy", "limit", 0.01, price=59000.0,
                              tif="post_only", hold_side="long", trade_side="open"))
    p = ex.created["params"]
    assert p["postOnly"] is True and "reduceOnly" not in p
    assert ex.created["price"] == 59000.0


def test_uta_orders_skip_margin_mode() -> None:
    r, ex = _rest(uta=True)
    asyncio.run(r.place_order("BTC/USDT:USDT", "buy", "market", 0.01))
    assert "marginMode" not in ex.created["params"]


def test_permission_write_from_authorities() -> None:
    r, ex = _rest()
    ex.account_info = ["cpor", "coow"]
    info = asyncio.run(r.check_permissions("BTC/USDT:USDT"))
    assert info["level"] == perm.LEVEL_WRITE and info["source"] == "account_info"


def test_permission_read_from_authorities() -> None:
    r, ex = _rest()
    ex.account_info = ["cpor", "coor"]
    info = asyncio.run(r.check_permissions("BTC/USDT:USDT"))
    assert info["level"] == perm.LEVEL_READ


def test_permission_probe_read_only_key_gets_permission_denied() -> None:
    r, ex = _rest()
    ex.account_info = ccxt.PermissionDenied("40014 Incorrect permissions")
    ex.cancel_exc = ccxt.PermissionDenied("40014 Incorrect permissions")
    info = asyncio.run(r.check_permissions("BTC/USDT:USDT"))
    assert info["level"] == perm.LEVEL_READ and info["source"] == "probe"


def test_permission_probe_write_key_gets_order_not_found() -> None:
    r, ex = _rest()
    ex.account_info = ccxt.PermissionDenied("spot permission required")
    ex.cancel_exc = ccxt.OrderNotFound("40109 order not found")
    info = asyncio.run(r.check_permissions("BTC/USDT:USDT"))
    assert info["level"] == perm.LEVEL_WRITE and info["source"] == "probe"
