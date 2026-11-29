"""
Bitget REST API 클라이언트 (ccxt 기반)
초기화·계좌 조회·주문 실행 전용. 모든 주문은 실제 Bitget(실운영/데모)으로 전송된다.

- 헤지 모드(양방향) 주문: ccxt 규약대로 hedged=True, 청산은 reduceOnly=True
  (ccxt 가 Bitget 의 side 반전 규칙을 처리한다)
- 계정 유형(UTA / 클래식)은 시작 시 자동 감지해 ccxt 옵션에 고정한다
"""
from __future__ import annotations

import asyncio
import time
from typing import Optional, Dict, Any, List

import ccxt.async_support as ccxt

from core.exchange.order_norm import BOT_CLIENT_PREFIX, normalize_order
from utils import api_permission as perm


class BitgetRest:
    def __init__(self, api_key: str, secret: str, passphrase: str,
                 demo: bool = False, margin_mode: str = "isolated"):
        """
        demo=True  → Bitget 데모(샌드박스)
        demo=False → 실운영(Live)
        margin_mode: isolated(기본) / crossed
        """
        options: Dict[str, Any] = {
            "defaultType": "swap",
            "defaultSubType": "linear",
        }
        self._exchange = ccxt.bitget({
            "apiKey": api_key,
            "secret": secret,
            "password": passphrase,
            "options": options,
        })
        from utils.bitget_env_check import apply_demo_mode
        apply_demo_mode(self._exchange, demo)
        self._demo = demo
        self._markets_loaded = False
        self.is_uta: bool = False
        # Bitget/ccxt: isolated | crossed (설정값 isolated/cross 정규화)
        mm = (margin_mode or "isolated").lower()
        self.margin_mode: str = "isolated" if mm in ("isolated", "isolate") else "crossed"

    @property
    def demo(self) -> bool:
        return self._demo

    async def load_markets(self) -> Dict[str, Any]:
        """심볼 검증·주문을 위해 마켓 목록 로드"""
        markets = await self._exchange.load_markets()
        self._markets_loaded = True
        return markets

    # ── 계정 유형 / 인증 / 권한 ───────────────────────────────────────────────

    async def detect_account_type(self) -> bool:
        """UTA 계정이면 True. 결과를 ccxt options['uta'] 에 고정한다."""
        try:
            await self._exchange.privateUtaGetV3AccountSettings()
            uta = True
        except Exception:
            uta = False
        self.is_uta = uta
        self._exchange.options["uta"] = uta
        return uta

    async def verify_credentials(self) -> None:
        """
        잔고 조회로 API 키 ↔ 환경 일치 확인.
        불일치 시 ValueError (30017 안내).
        """
        from utils.bitget_env_check import is_env_mismatch_error, mismatch_help
        try:
            await self.detect_account_type()
            await self.fetch_balance()
        except Exception as exc:
            if is_env_mismatch_error(exc):
                raise ValueError(mismatch_help(self._demo)) from exc
            raise

    async def check_permissions(self, symbol: str) -> Dict[str, Any]:
        """
        API 키가 읽기 전용인지 쓰기(주문 가능)인지 판정한다.

        1) /api/v2/spot/account/info 의 authorities 코드로 판정 (가장 정확)
        2) 위 조회가 막히면(권한·환경 문제) 존재하지 않는 주문 취소를 시도해
           권한 오류(40014)면 읽기 전용, 그 외 오류면 쓰기 권한 있음으로 본다.
           (주문이 생성·변경되지 않는 안전한 프로브)
        반환: {level, authorities, source, detail}
        """
        from utils.bitget_env_check import is_env_mismatch_error

        detail = ""
        try:
            res = await self._exchange.privateSpotGetV2SpotAccountInfo()
            data = (res or {}).get("data") or {}
            auth = perm.normalize_authorities(data.get("authorities"))
            level = perm.classify_authorities(auth)
            if level != perm.LEVEL_UNKNOWN:
                return {"level": level, "authorities": auth,
                        "source": "account_info", "detail": ""}
        except Exception as exc:
            if is_env_mismatch_error(exc):
                raise
            detail = f"account_info: {type(exc).__name__}"

        # 프로브: 존재하지 않는 주문 취소
        try:
            symbol_id = symbol
            await self._exchange.cancel_order("0", symbol_id)
            return {"level": perm.LEVEL_WRITE, "authorities": [],
                    "source": "probe", "detail": detail}
        except ccxt.PermissionDenied:
            return {"level": perm.LEVEL_READ, "authorities": [],
                    "source": "probe", "detail": detail}
        except (ccxt.AuthenticationError, ccxt.NetworkError) as exc:
            if is_env_mismatch_error(exc):
                raise
            return {"level": perm.LEVEL_UNKNOWN, "authorities": [],
                    "source": "probe", "detail": f"{detail} {type(exc).__name__}"}
        except ccxt.BaseError as exc:
            if is_env_mismatch_error(exc):
                raise
            # 주문 없음/파라미터 오류 = 권한 검사는 통과
            return {"level": perm.LEVEL_WRITE, "authorities": [],
                    "source": "probe", "detail": detail}

    @property
    def markets(self) -> Dict[str, Any]:
        return getattr(self._exchange, "markets", {}) or {}

    def amount_to_precision(self, symbol: str, qty: float) -> float:
        """주문 수량을 거래소 수량 단위로 내림(truncate)한다."""
        return float(self._exchange.amount_to_precision(symbol, qty))

    def qty_step(self, symbol: str) -> float:
        """수량 최소 단위(예: BTC 0.0001). 알 수 없으면 0."""
        market = self.markets.get(symbol) or {}
        step = float((market.get("precision") or {}).get("amount") or 0.0)
        return step if 0 < step < 1 else 0.0

    def min_amount(self, symbol: str) -> float:
        """거래소가 허용하는 최소 주문 수량 (알 수 없으면 0)."""
        market = self.markets.get(symbol) or {}
        lim = float(((market.get("limits") or {}).get("amount") or {}).get("min") or 0.0)
        # 일부 종목은 limits.min 이 비어 있고 수량 단위(precision)만 있다 — 그 단위가 사실상 최소 수량
        step = float((market.get("precision") or {}).get("amount") or 0.0)
        if 0 < step < 1:
            lim = max(lim, step)
        return lim

    # ── 계좌 ─────────────────────────────────────────────────────────────────

    async def fetch_balance(self) -> Dict[str, Any]:
        """USDT 잔고 조회"""
        bal = await self._exchange.fetch_balance({"type": "swap"})
        usdt = bal.get("USDT") or {}
        # 데모 등에서 자금이 USDT 가 아닌 다른 코인(예: SUSDT)으로 잡혀 있는지 확인할 수 있게 전체 코인도 돌려준다
        coins = []
        for code, v in bal.items():
            if code in ("info", "free", "used", "total", "debt", "timestamp", "datetime"):
                continue
            if isinstance(v, dict) and float(v.get("total") or 0) != 0:
                coins.append({"coin": code, "total": float(v.get("total") or 0),
                              "free": float(v.get("free") or 0),
                              "used": float(v.get("used") or 0)})
        return {
            "total": float(usdt.get("total") or 0.0),
            "free": float(usdt.get("free") or 0.0),
            "used": float(usdt.get("used") or 0.0),
            "coins": coins,
        }

    async def fetch_positions(self, symbol: str) -> List[Dict[str, Any]]:
        """현재 포지션 조회 (hedge mode → long/short 각각). 수량 0 은 제외."""
        raw = await self._exchange.fetch_positions([symbol])
        result = []
        for p in raw:
            qty = float(p.get("contracts") or 0)
            if qty == 0:
                continue
            side = p.get("side")
            if side not in ("long", "short"):
                continue
            result.append({
                "side": side,                           # long / short
                "qty": qty,
                "avg_price": float(p.get("entryPrice") or 0),
                "liq_price": float(p.get("liquidationPrice") or 0),
                "unrealized_pnl": float(p.get("unrealizedPnl") or 0),
                "margin": float(p.get("initialMargin") or 0),
                "leverage": float(p.get("leverage") or 1),
                "margin_mode": p.get("marginMode") or "",
            })
        return result

    # ── 주문 ─────────────────────────────────────────────────────────────────

    async def place_order(
        self,
        symbol: str,
        side: str,           # buy / sell  (청산도 자연스러운 방향: 롱 청산 = sell)
        order_type: str,     # limit / market
        qty: float,
        price: Optional[float] = None,
        tif: str = "gtc",    # post_only / gtc / ioc
        hold_side: str = "long",    # long / short  (hedge_mode)
        trade_side: str = "open",   # open / close
        reduce_only: bool = False,
        client_oid: Optional[str] = None,
    ) -> Dict[str, Any]:
        """실제 주문 전송. 반환은 정규화된 접수 결과(체결 정보는 fetch_order 로 확인)."""
        params: Dict[str, Any] = {"hedged": True}   # 헤지 모드
        if trade_side == "close" or reduce_only:
            params["reduceOnly"] = True
        if not self.is_uta:
            # 클래식: 격리/교차. ccxt 는 'isolated' 외에는 'cross' 만 교차로 인식한다 ('crossed' 는 격리가 됨)
            params["marginMode"] = "isolated" if self.margin_mode == "isolated" else "cross"
        if tif == "post_only":
            params["postOnly"] = True
        elif tif == "ioc":
            params["timeInForce"] = "IOC"
        if client_oid:
            params["clientOrderId"] = client_oid

        order = await self._exchange.create_order(
            symbol=symbol,
            type=order_type,
            side=side,
            amount=qty,
            price=price if order_type == "limit" else None,
            params=params,
        )
        return normalize_order(order, hold_side=hold_side, trade_side=trade_side)

    async def cancel_order(self, order_id: str, symbol: str) -> bool:
        try:
            await self._exchange.cancel_order(order_id, symbol)
            return True
        except Exception:
            return False

    async def cancel_all_orders(self, symbol: str) -> int:
        """미체결 주문 전부 취소. 취소된 건수 반환"""
        open_orders = await self._exchange.fetch_open_orders(symbol)
        count = 0
        for o in open_orders:
            if await self.cancel_order(o["id"], symbol):
                count += 1
        return count

    async def cancel_bot_orders(self, symbol: str) -> int:
        """이 봇이 낸(clientOid 접두사 tb_) 미체결 주문만 취소 — 수동 주문은 건드리지 않는다."""
        open_orders = await self._exchange.fetch_open_orders(symbol)
        count = 0
        for o in open_orders:
            if str(o.get("clientOrderId") or "").startswith(BOT_CLIENT_PREFIX):
                if await self.cancel_order(o["id"], symbol):
                    count += 1
        return count

    async def fetch_order(self, order_id: str, symbol: str,
                          hold_side: str = "", trade_side: str = "") -> Dict[str, Any]:
        o = await self._exchange.fetch_order(order_id, symbol)
        return normalize_order(o, hold_side=hold_side, trade_side=trade_side)

    async def fetch_order_fee(self, order_id: str, symbol: str,
                              since_ms: Optional[int] = None) -> float:
        """체결 내역(fills)에서 해당 주문의 수수료 합계(양수). 못 찾으면 0."""
        since = since_ms if since_ms else int(time.time() * 1000) - 5 * 60_000
        trades = await self._exchange.fetch_my_trades(symbol, since=since, limit=100)
        total = 0.0
        for t in trades:
            if str(t.get("order") or "") != str(order_id):
                continue
            fee = t.get("fee") or {}
            total += abs(float(fee.get("cost") or 0))
        return total

    # ── 계정 설정 ─────────────────────────────────────────────────────────────

    async def set_margin_mode(self, symbol: str,
                              margin_mode: Optional[str] = None) -> bool:
        """격리/교차 마진 설정. 기본 isolated. UTA 는 계정 단위라 건너뛴다."""
        mm = margin_mode or self.margin_mode
        mm = "isolated" if mm in ("isolated", "isolate") else "crossed"
        self.margin_mode = mm
        if self.is_uta:
            return True
        try:
            await self._exchange.set_margin_mode(mm, symbol)
            return True
        except Exception as exc:
            self._warn(f"마진 모드 설정 건너뜀({mm}): {exc}")
            return False  # 이미 동일 모드이거나 포지션 중이면 거래소가 거부

    async def set_leverage(self, symbol: str, leverage: int,
                           margin_mode: Optional[str] = None) -> bool:
        mm = margin_mode or self.margin_mode or "isolated"
        mm = "crossed" if mm in ("cross", "crossed") else "isolated"
        self.margin_mode = mm
        ok = True
        # UTA 는 별도의 '마진 모드 변경' API 가 없고, set-leverage 의 marginMode 로 심볼별 격리/교차가 정해진다.
        # marginMode 를 생략하면 교차(cross)가 기본이므로 반드시 명시해야 한다.
        # 격리 + 헤지 모드에서는 방향(posSide)별로 따로 설정한다.
        sides = ("long", "short") if (not self.is_uta or mm == "isolated") else ("long",)
        for hold_side in sides:
            try:
                if self.is_uta:
                    params = {"marginMode": mm}
                    if mm == "isolated":
                        params["posSide"] = hold_side
                else:
                    params = {"marginMode": mm, "holdSide": hold_side}
                await self._exchange.set_leverage(leverage, symbol, params)
            except Exception as exc:
                ok = False
                self._warn(f"레버리지 설정 실패({hold_side} {leverage}x): {exc}")
        return ok

    async def fetch_margin_mode(self, symbol: str) -> Optional[str]:
        """거래소에 실제로 설정된 심볼의 마진 모드('isolated'|'crossed'). UTA 만 조회, 못 구하면 None."""
        if not self.is_uta:
            return None
        try:
            res = await self._exchange.privateUtaGetV3AccountSettings()
            market_id = (self.markets.get(symbol) or {}).get("id") or ""
            for c in (res.get("data") or {}).get("symbolConfigList") or []:
                if c.get("symbol") == market_id and str(c.get("category", "")).upper() == "USDT-FUTURES":
                    mm = str(c.get("marginMode") or "").lower()
                    return "isolated" if mm.startswith("isolated") else "crossed" if mm else None
        except Exception as exc:
            self._warn(f"마진 모드 조회 실패: {exc}")
        return None

    async def set_position_mode(self, symbol: str, hedge: bool = True) -> bool:
        """hedge_mode 설정 (양매매 필수). 포지션·주문이 있으면 거래소가 거부할 수 있다."""
        try:
            await self._exchange.set_position_mode(hedge, symbol)
            return True
        except Exception as exc:
            self._warn(f"포지션 모드 설정 실패(hedge={hedge}): {exc} "
                       "— 이미 헤지 모드이면 무시해도 됩니다")
            return False

    @staticmethod
    def _warn(msg: str) -> None:
        from logger import async_logger
        async_logger.warning(msg, "BitgetRest")

    # ── OHLCV ────────────────────────────────────────────────────────────────

    async def fetch_ohlcv(self, symbol: str, timeframe: str,
                          since: Optional[int] = None,
                          limit: int = 200) -> List[List]:
        """OHLCV 조회. 반환: [[ts, open, high, low, close, volume], ...]"""
        return await self._exchange.fetch_ohlcv(
            symbol, timeframe, since=since, limit=limit
        )

    # ── Utils ─────────────────────────────────────────────────────────────────

    async def close(self) -> None:
        await self._exchange.close()
