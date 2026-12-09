"""BitgetRest — UTA 주문 파라미터 구성, 계정 확인, 레버리지/마진 모드, API 키 권한 판정
(네트워크 없이 ccxt 호출을 가로챈다)."""
from __future__ import annotations

import asyncio
from typing import Any, Dict

import ccxt.async_support as ccxt
import pytest

from core.exchange.bitget_rest import BitgetRest
from utils import api_permission as perm


class _Ex:
    """ccxt 거래소 대역."""

    def __init__(self) -> None:
        self.created: Dict[str, Any] = {}
        self.options: Dict[str, Any] = {}
        self.account_info: Any = None
        self.cancel_exc: Exception | None = None
        self.time_syncs = 0

    async def load_time_difference(self) -> int:
        self.time_syncs += 1
        self.options["timeDifference"] = 0
        return 0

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


def _rest() -> tuple[BitgetRest, _Ex]:
    r = BitgetRest("k", "s", "p", demo=True)
    ex = _Ex()
    r._exchange = ex  # type: ignore[assignment]
    return r, ex


def test_exchange_is_pinned_to_uta_api() -> None:
    r = BitgetRest("k", "s", "p", demo=True)
    assert r._exchange.options["uta"] is True
    assert r._exchange.options["adjustForTimeDifference"] is True


def test_close_uses_hedged_reduce_only_without_margin_mode() -> None:
    r, ex = _rest()
    asyncio.run(r.place_order("BTC/USDT:USDT", "sell", "market", 0.01,
                              hold_side="long", trade_side="close", client_oid="tb_1"))
    p = ex.created["params"]
    assert p["hedged"] is True and p["reduceOnly"] is True and p["clientOrderId"] == "tb_1"
    assert p["marginMode"] == "isolated"                  # 생략하면 UTA 가 교차로 접수한다
    assert "tradeSide" not in p and "holdSide" not in p   # ccxt 가 변환한다
    assert ex.created["price"] is None


def test_open_post_only_limit_has_no_reduce_only() -> None:
    r, ex = _rest()
    asyncio.run(r.place_order("BTC/USDT:USDT", "buy", "limit", 0.01, price=59000.0,
                              tif="post_only", hold_side="long", trade_side="open"))
    p = ex.created["params"]
    assert p["postOnly"] is True and "reduceOnly" not in p and p["marginMode"] == "isolated"
    assert ex.created["price"] == 59000.0


class _LevEx(_Ex):
    def __init__(self, mode: str = "crossed") -> None:
        super().__init__()
        self.lev_calls: list = []
        self.mode = mode
        self.stick_on: str | None = None
        self.markets = {"BTC/USDT:USDT": {"id": "BTCUSDT"}}

    async def privateUtaPostV3AccountSetLeverage(self, body: Dict[str, Any]) -> Dict[str, Any]:
        self.lev_calls.append(dict(body))
        if self.stick_on is None or self.stick_on in body:
            self.mode = str(body.get("marginMode") or self.mode)
        return {"code": "00000", "msg": "success", "data": "success"}

    async def privateUtaGetV3AccountSettings(self) -> Dict[str, Any]:
        return {"data": {"symbolConfigList": [
            {"category": "USDT-FUTURES", "symbol": "ETHUSDT", "marginMode": "crossed"},
            {"category": "USDT-FUTURES", "symbol": "BTCUSDT", "marginMode": self.mode}]}}


def test_set_leverage_sends_margin_mode_with_leverage_directly() -> None:
    """coin 없이 marginMode+leverage 를 UTA set-leverage 로 보낸다."""
    r = BitgetRest("k", "s", "p", demo=True)
    ex = _LevEx()
    r._exchange = ex  # type: ignore[assignment]
    assert asyncio.run(r.set_leverage("BTC/USDT:USDT", 3, "isolated")) is True
    assert ex.lev_calls == [{
        "category": "USDT-FUTURES",
        "symbol": "BTCUSDT",
        "marginMode": "isolated",
        "leverage": "3",
    }]


def test_set_leverage_retries_with_both_sides_when_mode_stays_crossed() -> None:
    r = BitgetRest("k", "s", "p", demo=True)
    ex = _LevEx()
    ex.stick_on = "longLeverage"
    r._exchange = ex  # type: ignore[assignment]
    assert asyncio.run(r.set_leverage("BTC/USDT:USDT", 3, "isolated")) is True
    assert "longLeverage" not in ex.lev_calls[0]
    assert ex.lev_calls[1]["longLeverage"] == "3"
    assert ex.lev_calls[1]["shortLeverage"] == "3"
    assert ex.mode == "isolated"


def test_set_leverage_keeps_order_mode_when_settings_stay_crossed() -> None:
    """계정 설정이 교차로 남아도 요청은 성공이고, 주문에 실을 모드는 격리로 기억한다."""
    r = BitgetRest("k", "s", "p", demo=True)
    ex = _LevEx()
    ex.stick_on = "never"
    r._exchange = ex  # type: ignore[assignment]
    assert asyncio.run(r.set_leverage("BTC/USDT:USDT", 3, "isolated")) is True
    assert len(ex.lev_calls) == 2
    assert ex.mode == "crossed"
    assert r.margin_mode == "isolated"


def test_set_leverage_crossed_single_call() -> None:
    r = BitgetRest("k", "s", "p", demo=True)
    ex = _LevEx()
    r._exchange = ex  # type: ignore[assignment]
    asyncio.run(r.set_leverage("BTC/USDT:USDT", 3, "crossed"))
    assert ex.lev_calls == [{
        "category": "USDT-FUTURES",
        "symbol": "BTCUSDT",
        "marginMode": "crossed",
        "leverage": "3",
    }]


def test_set_margin_mode_only_normalizes_and_remembers() -> None:
    r, _ = _rest()
    assert asyncio.run(r.set_margin_mode("BTC/USDT:USDT", "cross")) is True
    assert r.margin_mode == "crossed"
    assert asyncio.run(r.set_margin_mode("BTC/USDT:USDT", "isolate")) is True
    assert r.margin_mode == "isolated"


def test_fetch_margin_mode_reads_symbol_config() -> None:
    r = BitgetRest("k", "s", "p", demo=True)
    ex = _LevEx(mode="isolated")
    r._exchange = ex  # type: ignore[assignment]
    assert asyncio.run(r.fetch_margin_mode("BTC/USDT:USDT")) == "isolated"
    ex.mode = "crossed"
    assert asyncio.run(r.fetch_margin_mode("BTC/USDT:USDT")) == "crossed"


# ── UTA 계정 확인 ─────────────────────────────────────────────────────────────

class _AcctEx(_Ex):
    def __init__(self, settings_exc: Exception | None = None) -> None:
        super().__init__()
        self.settings_exc = settings_exc

    async def privateUtaGetV3AccountSettings(self) -> Dict[str, Any]:
        if self.settings_exc:
            raise self.settings_exc
        return {"data": {"accountMode": "hybrid"}}

    async def fetch_balance(self, params: Any = None) -> Dict[str, Any]:
        return {"USDT": {"total": 10.0, "free": 10.0, "used": 0.0}}


def _acct_rest(exc: Exception | None = None) -> BitgetRest:
    r = BitgetRest("k", "s", "p", demo=True)
    r._exchange = _AcctEx(exc)  # type: ignore[assignment]
    return r


def test_verify_credentials_passes_for_uta_account() -> None:
    asyncio.run(_acct_rest().verify_credentials())


def test_non_uta_account_is_rejected_with_clear_message() -> None:
    r = _acct_rest(ccxt.ExchangeError("40084 Please upgrade to UTA"))
    with pytest.raises(ValueError) as ei:
        asyncio.run(r.verify_credentials())
    assert "UTA" in str(ei.value) and "클래식" in str(ei.value)


def test_env_mismatch_is_reported_as_env_error_not_as_non_uta() -> None:
    r = _acct_rest(ccxt.AuthenticationError("30017 Current environment does not match the API Key"))
    with pytest.raises(ValueError) as ei:
        asyncio.run(r.verify_credentials())
    assert "30017" in str(ei.value) and "클래식" not in str(ei.value)


def test_timestamp_expired_is_not_reported_as_non_uta() -> None:
    r = _acct_rest(ccxt.InvalidNonce(
        'bitget {"code":"40008","msg":"Request timestamp expired","requestTime":1,"data":null}'
    ))
    with pytest.raises(ValueError) as ei:
        asyncio.run(r.verify_credentials())
    msg = str(ei.value)
    assert "40008" in msg and "시계" in msg and "클래식" not in msg


class _SkewEx(_AcctEx):
    def __init__(self) -> None:
        super().__init__(ccxt.InvalidNonce(
            'bitget {"code":"40008","msg":"Request timestamp expired"}'
        ))
        self.calls = 0

    async def load_time_difference(self) -> int:
        self.time_syncs += 1
        self.options["timeDifference"] = 43_000
        return 43_000

    async def privateUtaGetV3AccountSettings(self) -> Dict[str, Any]:
        self.calls += 1
        if self.calls == 1:
            raise self.settings_exc  # type: ignore[misc]
        return {"data": {"accountMode": "hybrid"}}


def test_timestamp_error_retries_after_clock_sync() -> None:
    r = BitgetRest("k", "s", "p", demo=True)
    ex = _SkewEx()
    r._exchange = ex  # type: ignore[assignment]
    asyncio.run(r.verify_credentials())
    assert ex.calls == 2 and ex.time_syncs == 2
    assert r.time_difference_ms == 43_000


# ── API 키 권한 판정 ──────────────────────────────────────────────────────────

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


def test_set_position_mode_uses_uta_hold_mode() -> None:
    """클래식 set_position_mode 가 아니라 UTA set-hold-mode 로 헤지를 건다."""
    class _Hold(_Ex):
        def __init__(self) -> None:
            super().__init__()
            self.mode = "one_way_mode"
            self.bodies: list = []
            self.classic = 0

        async def privateUtaGetV3AccountSettings(self) -> Dict[str, Any]:
            return {"data": {"holdMode": self.mode, "symbolConfigList": []}}

        async def privateUtaPostV3AccountSetHoldMode(self, body: Dict[str, Any]) -> Dict[str, Any]:
            self.bodies.append(dict(body))
            self.mode = str(body.get("holdMode"))
            return {"code": "00000", "msg": "success"}

        async def set_position_mode(self, *a: Any, **k: Any) -> None:
            self.classic += 1

    r = BitgetRest("k", "s", "p", demo=True)
    ex = _Hold()
    r._exchange = ex  # type: ignore[assignment]
    assert asyncio.run(r.set_position_mode("BTC/USDT:USDT", hedge=True)) is True
    assert ex.bodies == [{"holdMode": "hedge_mode"}]
    assert ex.classic == 0
    assert asyncio.run(r.fetch_position_mode()) == "hedge_mode"
    # 이미 헤지면 다시 쓰지 않는다
    assert asyncio.run(r.set_position_mode("BTC/USDT:USDT", hedge=True)) is True
    assert len(ex.bodies) == 1


def test_permission_probe_write_key_gets_order_not_found() -> None:
    r, ex = _rest()
    ex.account_info = ccxt.PermissionDenied("spot permission required")
    ex.cancel_exc = ccxt.OrderNotFound("40109 order not found")
    info = asyncio.run(r.check_permissions("BTC/USDT:USDT"))
    assert info["level"] == perm.LEVEL_WRITE and info["source"] == "probe"
