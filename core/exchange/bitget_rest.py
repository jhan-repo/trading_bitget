"""
Bitget UTA REST API 클라이언트 (ccxt 기반)
초기화·계좌 조회·주문 실행 전용
"""
from __future__ import annotations

import asyncio
import time
from typing import Optional, Dict, Any, List

import ccxt.async_support as ccxt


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
        # Bitget/ccxt: isolated | crossed (설정값 isolated/cross 정규화)
        mm = (margin_mode or "isolated").lower()
        self.margin_mode: str = "isolated" if mm in ("isolated", "isolate") else "crossed"

    async def load_markets(self) -> Dict[str, Any]:
        """심볼 검증·주문을 위해 마켓 목록 로드"""
        markets = await self._exchange.load_markets()
        self._markets_loaded = True
        return markets

    async def verify_credentials(self) -> None:
        """
        잔고 조회로 API 키 ↔ 환경 일치 확인.
        불일치 시 ValueError (30017 안내).
        """
        from utils.bitget_env_check import is_env_mismatch_error, mismatch_help
        try:
            await self.fetch_balance()
        except Exception as exc:
            if is_env_mismatch_error(exc):
                raise ValueError(mismatch_help(self._demo)) from exc
            raise

    @property
    def markets(self) -> Dict[str, Any]:
        return getattr(self._exchange, "markets", {}) or {}

    # ── 계좌 ─────────────────────────────────────────────────────────────────

    async def fetch_balance(self) -> Dict[str, Any]:
        """USDT 잔고 조회"""
        bal = await self._exchange.fetch_balance({"type": "swap"})
        return {
            "total": bal.get("USDT", {}).get("total", 0.0),
            "free": bal.get("USDT", {}).get("free", 0.0),
            "used": bal.get("USDT", {}).get("used", 0.0),
        }

    async def fetch_positions(self, symbol: str) -> List[Dict[str, Any]]:
        """현재 포지션 조회 (hedge mode → long/short 각각)"""
        raw = await self._exchange.fetch_positions([symbol])
        result = []
        for p in raw:
            if p.get("contracts", 0) == 0:
                continue
            result.append({
                "side": p.get("side"),                  # long / short
                "qty": float(p.get("contracts", 0)),
                "avg_price": float(p.get("entryPrice", 0) or 0),
                "liq_price": float(p.get("liquidationPrice", 0) or 0),
                "unrealized_pnl": float(p.get("unrealizedPnl", 0) or 0),
                "margin": float(p.get("initialMargin", 0) or 0),
                "leverage": float(p.get("leverage", 1) or 1),
                "margin_mode": p.get("marginMode", "isolated"),
            })
        return result

    # ── 주문 ─────────────────────────────────────────────────────────────────

    async def place_order(
        self,
        symbol: str,
        side: str,           # buy / sell
        order_type: str,     # limit / market
        qty: float,
        price: Optional[float] = None,
        tif: str = "gtc",    # post_only / gtc / ioc
        hold_side: str = "long",    # long / short  (hedge_mode 필수)
        trade_side: str = "open",   # open / close
        reduce_only: bool = False,
        client_oid: Optional[str] = None,
    ) -> Dict[str, Any]:
        params: Dict[str, Any] = {
            "holdSide": hold_side,
            "tradeSide": trade_side,
            "marginMode": self.margin_mode,  # 기본 isolated
        }
        if tif == "post_only":
            params["timeInForce"] = "post_only"
        elif tif == "ioc":
            params["timeInForce"] = "ioc"
        if reduce_only:
            params["reduceOnly"] = True
        if client_oid:
            params["clientOid"] = client_oid

        order = await self._exchange.create_order(
            symbol=symbol,
            type=order_type,
            side=side,
            amount=qty,
            price=price,
            params=params,
        )
        return self._normalize_order(order)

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

    async def fetch_order(self, order_id: str, symbol: str) -> Dict[str, Any]:
        o = await self._exchange.fetch_order(order_id, symbol)
        return self._normalize_order(o)

    async def set_margin_mode(self, symbol: str,
                              margin_mode: Optional[str] = None) -> None:
        """격리/교차 마진 설정. 기본 isolated."""
        mm = margin_mode or self.margin_mode
        if mm in ("isolated", "isolate"):
            mm = "isolated"
        else:
            mm = "crossed"
        self.margin_mode = mm
        try:
            await self._exchange.set_margin_mode(mm, symbol)
        except Exception:
            pass  # 이미 동일 모드이거나 포지션 중이면 무시

    async def set_leverage(self, symbol: str, leverage: int,
                           margin_mode: Optional[str] = None) -> None:
        mm = margin_mode or self.margin_mode or "isolated"
        if mm in ("cross", "crossed"):
            mm = "crossed"
        else:
            mm = "isolated"
        self.margin_mode = mm
        # hedge_mode: long/short 각각 레버리지 설정
        for hold_side in ("long", "short"):
            try:
                await self._exchange.set_leverage(leverage, symbol, {
                    "marginMode": mm,
                    "holdSide": hold_side,
                })
            except Exception:
                pass

    async def set_position_mode(self, symbol: str, hedge: bool = True) -> None:
        """hedge_mode 설정 (양매매 필수)"""
        try:
            await self._exchange.set_position_mode(hedge, symbol)
        except Exception:
            pass  # 이미 설정된 경우 무시

    # ── OHLCV ────────────────────────────────────────────────────────────────

    async def fetch_ohlcv(self, symbol: str, timeframe: str,
                          since: Optional[int] = None,
                          limit: int = 200) -> List[List]:
        """OHLCV 조회. 반환: [[ts, open, high, low, close, volume], ...]"""
        return await self._exchange.fetch_ohlcv(
            symbol, timeframe, since=since, limit=limit
        )

    # ── Utils ─────────────────────────────────────────────────────────────────

    @staticmethod
    def _normalize_order(o: Dict) -> Dict[str, Any]:
        return {
            "order_id": o.get("id", ""),
            "client_oid": o.get("clientOrderId", ""),
            "symbol": o.get("symbol", ""),
            "side": o.get("side", ""),
            "order_type": o.get("type", ""),
            "price": float(o.get("price") or 0),
            "qty": float(o.get("amount") or 0),
            "avg_price": float(o.get("average") or 0),
            "status": o.get("status", ""),
            "fee": float((o.get("fee") or {}).get("cost", 0) or 0),
            "fee_coin": (o.get("fee") or {}).get("currency", "USDT"),
            "created_at": int(o.get("timestamp") or time.time() * 1000),
            "updated_at": int(o.get("lastUpdateTimestamp") or time.time() * 1000),
        }

    async def close(self) -> None:
        await self._exchange.close()
