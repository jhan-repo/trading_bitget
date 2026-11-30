"""
Bitget UTA WebSocket 클라이언트 (ccxt.pro 기반)
ticker(200ms) / kline(봉 완성) / order(즉시) 채널 구독
"""
from __future__ import annotations

import asyncio
from typing import Callable, Awaitable, Optional, List, Dict, Any

import ccxt.pro as ccxtpro

from core.exchange.order_norm import normalize_order

# 콜백 타입 정의
TickerCallback = Callable[[Dict[str, Any]], Awaitable[None]]
KlineCallback = Callable[[str, List[Dict]], Awaitable[None]]  # interval, candles
OrderCallback = Callable[[List[Dict]], Awaitable[None]]


class BitgetWS:
    def __init__(self, api_key: str, secret: str, passphrase: str,
                 demo: bool = False):
        """
        demo=True  → Bitget 데모(샌드박스)
        demo=False → 실운영(Live)
        """
        self._exchange = ccxtpro.bitget({
            "apiKey": api_key,
            "secret": secret,
            "password": passphrase,
            "options": {
                "defaultType": "swap",
                "defaultSubType": "linear",
                # 프라이빗 채널 로그인 시각을 서버와 맞춘다 (40008 방지)
                "adjustForTimeDifference": True,
            },
        })
        from utils.bitget_env_check import apply_demo_mode
        apply_demo_mode(self._exchange, demo)
        self._demo = demo

        self._symbol: str = ""
        self._timeframes: List[str] = []
        self._ticker_cb: Optional[TickerCallback] = None
        self._kline_cbs: Dict[str, KlineCallback] = {}   # interval → callback
        self._order_cb: Optional[OrderCallback] = None
        self._running = False
        self._kline_started: set[str] = set()

    async def load_markets(self) -> Dict[str, Any]:
        """ccxt 심볼 해석을 위해 마켓 로드 (TQQQ/USDT:USDT 등)"""
        return await self._exchange.load_markets()

    def set_symbol(self, symbol: str) -> None:
        self._symbol = symbol

    def on_ticker(self, cb: TickerCallback) -> None:
        self._ticker_cb = cb

    def on_kline(self, interval: str, cb: KlineCallback) -> None:
        self._kline_cbs[interval] = cb
        if interval not in self._timeframes:
            self._timeframes.append(interval)

    def on_order(self, cb: OrderCallback) -> None:
        self._order_cb = cb

    def ensure_kline(self, interval: str) -> None:
        """이미 돌고 있으면 그 타임프레임 구독을 추가한다. 시작 전이면 목록만 늘린다."""
        if not interval:
            return
        if interval not in self._timeframes:
            self._timeframes.append(interval)
        if self._running and interval not in self._kline_started:
            self._kline_started.add(interval)
            asyncio.create_task(self._watch_kline(interval))

    async def start(self) -> None:
        """모든 구독 태스크를 asyncio.gather로 동시 실행"""
        self._running = True
        tasks = []
        if self._ticker_cb:
            tasks.append(self._watch_ticker())
        for tf in list(self._timeframes):
            if tf in self._kline_started:
                continue
            self._kline_started.add(tf)
            tasks.append(self._watch_kline(tf))
        if self._order_cb:
            tasks.append(self._watch_orders())
        await asyncio.gather(*tasks)

    async def stop(self) -> None:
        self._running = False
        await self._exchange.close()

    # ── Internal watchers ────────────────────────────────────────────────────

    async def _watch_ticker(self) -> None:
        while self._running:
            try:
                ticker = await self._exchange.watch_ticker(self._symbol)
                if self._ticker_cb and ticker:
                    await self._ticker_cb({
                        "last_price": float(ticker.get("last") or 0),
                        "mark_price": float(ticker.get("info", {}).get("markPrice") or
                                           ticker.get("last") or 0),
                        "bid": float(ticker.get("bid") or 0),
                        "ask": float(ticker.get("ask") or 0),
                        "funding_rate": float(
                            ticker.get("info", {}).get("fundingRate") or 0
                        ),
                        "ts": ticker.get("timestamp", 0),
                    })
            except asyncio.CancelledError:
                break
            except Exception as e:
                from logger import async_logger
                async_logger.error(f"Ticker WS 오류: {e}", "BitgetWS")
                await asyncio.sleep(1)

    async def _watch_kline(self, interval: str) -> None:
        cb = self._kline_cbs.get(interval)
        while self._running:
            try:
                ohlcv = await self._exchange.watch_ohlcv(self._symbol, interval)
                if cb and ohlcv:
                    candles = [
                        {
                            "ts": int(c[0]),
                            "open": float(c[1]),
                            "high": float(c[2]),
                            "low": float(c[3]),
                            "close": float(c[4]),
                            "volume": float(c[5]),
                        }
                        for c in ohlcv
                    ]
                    await cb(interval, candles)
            except asyncio.CancelledError:
                break
            except Exception as e:
                from logger import async_logger
                async_logger.error(f"Kline({interval}) WS 오류: {e}", "BitgetWS")
                await asyncio.sleep(1)

    async def _watch_orders(self) -> None:
        from utils.bitget_env_check import is_env_mismatch_error, mismatch_help
        while self._running:
            try:
                orders = await self._exchange.watch_orders(self._symbol, params={"uta": True})
                if self._order_cb and orders:
                    normalized = [self._norm_order(o) for o in orders]
                    await self._order_cb(normalized)
            except asyncio.CancelledError:
                break
            except Exception as e:
                from logger import async_logger
                if is_env_mismatch_error(e):
                    async_logger.error(mismatch_help(self._demo), "BitgetWS")
                    # 키/환경 불일치는 재시도해도 동일 → 루프 중단
                    break
                async_logger.error(f"Order WS 오류: {e}", "BitgetWS")
                await asyncio.sleep(1)

    @staticmethod
    def _norm_order(o: Dict) -> Dict[str, Any]:
        """WS 주문 이벤트 정규화. 체결 확정값(수량·평균가·수수료)은 전략이 REST 로 재확인한다."""
        return normalize_order(o)
