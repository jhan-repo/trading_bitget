"""
Bitget UTA WebSocket 클라이언트 (ccxt.pro 기반)
ticker(200ms) / kline(봉 완성) / order(즉시) 채널 구독
"""
from __future__ import annotations

import asyncio
import time
from typing import Callable, Awaitable, Optional, List, Dict, Any

import ccxt.pro as ccxtpro

from core.exchange.order_norm import normalize_order

# 끊긴 뒤 다시 붙기까지. 1, 2, 5, 10초 다음부터는 30초.
RECONNECT_DELAYS = (1.0, 2.0, 5.0, 10.0, 30.0)


def reconnect_delay(attempt: int) -> float:
    """재연결 대기(초). attempt 0 이 첫 실패 뒤 1초, 이후 2, 5, 10, 최대 30."""
    if attempt < 0:
        attempt = 0
    if attempt >= len(RECONNECT_DELAYS):
        return RECONNECT_DELAYS[-1]
    return RECONNECT_DELAYS[attempt]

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
        # 시세(public) 메시지가 이 시간 없으면 끊긴 것으로 보고 소켓을 닫는다.
        self.stale_sec = 60.0
        self._last_market_mono = 0.0
        self._market_seen = False
        self._public_down = False
        self._stale_forced = False
        self._down: Dict[str, bool] = {}
        self._resync = False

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

    def market_needs_rest(self) -> bool:
        """시세 웹소켓이 끊겼거나 오래 조용하면 REST 로 가격·포지션을 받아야 한다."""
        if self._public_down:
            return True
        if not self._market_seen or self._last_market_mono <= 0:
            return False
        return (time.monotonic() - self._last_market_mono) >= self.stale_sec

    def take_resync(self) -> bool:
        """재연결에 성공한 채널이 있으면 True 를 한 번 돌려주고 끈다."""
        if not self._resync:
            return False
        self._resync = False
        return True

    async def start(self) -> None:
        """모든 구독 태스크를 asyncio.gather로 동시 실행"""
        self._running = True
        tasks = [self._stale_watch()]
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

    def _note_rx(self, channel: str, label: str, *, market: bool) -> None:
        """메시지를 받았다고 적고, 끊긴 뒤의 첫 메시지면 재연결 완료를 남긴다."""
        from logger import async_logger
        if market:
            self._last_market_mono = time.monotonic()
            self._market_seen = True
            self._stale_forced = False
        recovered = bool(self._down.get(channel))
        self._down[channel] = False
        if market and channel == "ticker":
            self._public_down = False
        if recovered:
            async_logger.info(f"{label} 재연결 완료", "BitgetWS")
            self._resync = True

    def _mark_down(self, channel: str, *, market: bool) -> None:
        self._down[channel] = True
        if market:
            self._public_down = True

    async def _drop_clients(self, kind: str) -> None:
        """ccxt 가 붙잡고 있는 소켓을 닫아 다음 watch 가 다시 구독하게 한다."""
        clients = getattr(self._exchange, "clients", None) or {}
        needle = "public" if kind == "public" else "private"
        for url, client in list(clients.items()):
            if needle not in str(url):
                continue
            close = getattr(client, "close", None)
            if close is None:
                continue
            try:
                await close()
            except Exception:
                pass

    async def _stale_watch(self) -> None:
        """시세가 stale_sec 동안 없으면 공개 소켓을 닫고 재연결을 유도한다."""
        from logger import async_logger
        while self._running:
            await asyncio.sleep(5)
            if not self._running or not self._market_seen or self._stale_forced:
                continue
            silent = time.monotonic() - self._last_market_mono
            if silent < self.stale_sec:
                continue
            self._stale_forced = True
            self._public_down = True
            self._down["ticker"] = True
            for tf in self._timeframes:
                self._down[f"kline:{tf}"] = True
            async_logger.warning(
                f"시세 메시지가 {self.stale_sec:.0f}초 동안 없습니다 — 강제 재연결",
                "BitgetWS",
            )
            await self._drop_clients("public")

    async def _backoff(self, channel: str, attempt: int) -> int:
        if not self._running:
            return attempt
        await asyncio.sleep(reconnect_delay(attempt))
        return attempt + 1

    async def _watch_ticker(self) -> None:
        attempt = 0
        while self._running:
            try:
                ticker = await asyncio.wait_for(
                    self._exchange.watch_ticker(self._symbol),
                    timeout=self.stale_sec + 5,
                )
                self._note_rx("ticker", "Ticker", market=True)
                attempt = 0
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
                if not self._running:
                    break
                from logger import async_logger
                self._mark_down("ticker", market=True)
                if isinstance(e, asyncio.TimeoutError):
                    async_logger.warning(
                        f"Ticker 시세가 {self.stale_sec:.0f}초 없습니다 — 강제 재연결",
                        "BitgetWS",
                    )
                    await self._drop_clients("public")
                else:
                    async_logger.error(f"Ticker WS 오류: {e}", "BitgetWS")
                    await self._drop_clients("public")
                attempt = await self._backoff("ticker", attempt)

    async def _watch_kline(self, interval: str) -> None:
        cb = self._kline_cbs.get(interval)
        channel = f"kline:{interval}"
        attempt = 0
        while self._running:
            try:
                ohlcv = await self._exchange.watch_ohlcv(self._symbol, interval)
                self._note_rx(channel, f"Kline({interval})", market=True)
                attempt = 0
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
                if not self._running:
                    break
                from logger import async_logger
                self._mark_down(channel, market=True)
                async_logger.error(f"Kline({interval}) WS 오류: {e}", "BitgetWS")
                await self._drop_clients("public")
                attempt = await self._backoff(channel, attempt)

    async def _watch_orders(self) -> None:
        from utils.bitget_env_check import is_env_mismatch_error, mismatch_help
        attempt = 0
        while self._running:
            try:
                orders = await self._exchange.watch_orders(self._symbol, params={"uta": True})
                self._note_rx("order", "Order", market=False)
                attempt = 0
                if self._order_cb and orders:
                    normalized = [self._norm_order(o) for o in orders]
                    await self._order_cb(normalized)
            except asyncio.CancelledError:
                break
            except Exception as e:
                if not self._running:
                    break
                from logger import async_logger
                if is_env_mismatch_error(e):
                    async_logger.error(mismatch_help(self._demo), "BitgetWS")
                    # 키/환경 불일치는 재시도해도 동일 → 루프 중단
                    break
                self._mark_down("order", market=False)
                async_logger.error(f"Order WS 오류: {e}", "BitgetWS")
                await self._drop_clients("private")
                attempt = await self._backoff("order", attempt)

    @staticmethod
    def _norm_order(o: Dict) -> Dict[str, Any]:
        """WS 주문 이벤트 정규화. 체결 확정값(수량·평균가·수수료)은 전략이 REST 로 재확인한다."""
        return normalize_order(o)
