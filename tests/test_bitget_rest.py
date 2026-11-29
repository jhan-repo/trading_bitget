"""BitgetRest â€” ì£¼ë¬¸ íŒŒë¼ë¯¸í„° êµ¬ì„±ê³¼ API í‚¤ ê¶Œí•œ íŒì • (ë„¤íŠ¸ì›Œí¬ ì—†ì´ ccxt í˜¸ì¶œì„ ê°€ë¡œì±ˆë‹¤)."""
from __future__ import annotations

import asyncio
from typing import Any, Dict

import ccxt.async_support as ccxt

from core.exchange.bitget_rest import BitgetRest
from utils import api_permission as perm


class _Ex:
    """ccxt ê±°ë˜ì†Œ ëŒ€ì—­."""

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
    assert "tradeSide" not in p and "holdSide" not in p   # ccxt ê°€ ë³€í™˜í•œë‹¤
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


class _LevEx(_Ex):
    def __init__(self, mode: str = "crossed") -> None:
        super().__init__()
        self.lev_calls: list = []
        self.mode = mode
        self.markets = {"BTC/USDT:USDT": {"id": "BTCUSDT"}}

    async def set_leverage(self, leverage: Any, symbol: Any, params: Any = None) -> Dict[str, Any]:
        self.lev_calls.append((leverage, symbol, dict(params or {})))
        return {}

    async def privateUtaGetV3AccountSettings(self) -> Dict[str, Any]:
        return {"data": {"symbolConfigList": [
            {"category": "USDT-FUTURES", "symbol": "ETHUSDT", "marginMode": "crossed"},
            {"category": "USDT-FUTURES", "symbol": "BTCUSDT", "marginMode": self.mode}]}}


def test_uta_set_leverage_sends_isolated_margin_mode_per_side() -> None:
    """UTA ? marginMode ? ???? ??? ?? ? ??? ??? ???? ???? ??."""
    r = BitgetRest("k", "s", "p", demo=True)
    ex = _LevEx()
    r._exchange = ex  # type: ignore[assignment]
    r.is_uta = True
    assert asyncio.run(r.set_leverage("BTC/USDT:USDT", 3, "isolated")) is True
    assert [c[2] for c in ex.lev_calls] == [
        {"marginMode": "isolated", "posSide": "long"},
        {"marginMode": "isolated", "posSide": "short"},
    ]


def test_uta_set_leverage_crossed_single_call() -> None:
    r = BitgetRest("k", "s", "p", demo=True)
    ex = _LevEx()
    r._exchange = ex  # type: ignore[assignment]
    r.is_uta = True
    asyncio.run(r.set_leverage("BTC/USDT:USDT", 3, "crossed"))
    assert [c[2] for c in ex.lev_calls] == [{"marginMode": "crossed"}]


def test_fetch_margin_mode_reads_symbol_config() -> None:
    r = BitgetRest("k", "s", "p", demo=True)
    ex = _LevEx(mode="isolated")
    r._exchange = ex  # type: ignore[assignment]
    r.is_uta = True
    assert asyncio.run(r.fetch_margin_mode("BTC/USDT:USDT")) == "isolated"
    ex.mode = "crossed"
    assert asyncio.run(r.fetch_margin_mode("BTC/USDT:USDT")) == "crossed"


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


class _AcctEx(_Ex):
    def __init__(self, uta_equity: str, classic_equity: str) -> None:
        super().__init__()
        self._u, self._c = uta_equity, classic_equity

    async def privateUtaGetV3AccountSettings(self) -> Dict[str, Any]:
        return {"data": {"accountMode": "hybrid"}}

    async def privateUtaGetV3AccountAssets(self, params: Any = None) -> Dict[str, Any]:
        return {"data": {"usdtEquity": self._u, "assets": []}}

    async def privateMixGetV2MixAccountAccounts(self, params: Any = None) -> Dict[str, Any]:
        return {"data": [{"marginCoin": "USDT", "accountEquity": self._c, "available": self._c}]}


def _detect(uta_eq: str, classic_eq: str) -> bool:
    r = BitgetRest("k", "s", "p", demo=True)
    ex = _AcctEx(uta_eq, classic_eq)
    r._exchange = ex  # type: ignore[assignment]
    return asyncio.run(r.detect_account_type())


def test_funds_only_in_classic_futures_routes_to_classic_api() -> None:
    # UTA ¼³Á¤Àº Á¶È¸µÇÁö¸¸ UTA ÀÚ»ê 0, Å¬·¡½Ä ¼±¹°¿¡¸¸ 10000 USDT ¡æ Å¬·¡½Ä API ·Î ÁÖ¹®ÇØ¾ß Áõ°Å±İÀÌ ÀâÈù´Ù
    assert _detect("0", "10000") is False


def test_uta_with_funds_stays_uta() -> None:
    assert _detect("10000", "0") is True
    assert _detect("10000", "500") is True


def test_empty_everywhere_keeps_uta() -> None:
    assert _detect("0", "0") is True
