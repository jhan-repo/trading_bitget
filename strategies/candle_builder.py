"""
비표준 타임프레임 봉 조립기
ticker(200ms) 데이터에서 커스텀 interval 봉을 실시간으로 조립
예: 10m (Bitget kline 미지원) → ticker에서 10분마다 OHLCV 조립
"""
from __future__ import annotations

import time
from typing import Dict, Optional, Callable, Awaitable

# 콜백: 봉 완성 시 호출
KlineCallback = Callable[[str, list], Awaitable[None]]


def _parse_interval_ms(interval: str) -> int:
    """'10m', '2H', '1D' → 밀리초"""
    unit = interval[-1].upper()
    val = int(interval[:-1])
    table = {"M": 60_000, "H": 3_600_000, "D": 86_400_000}
    return val * table.get(unit, 60_000)


class CandleBuilder:
    """단일 커스텀 interval 봉 조립기"""

    def __init__(self, interval: str, callback: KlineCallback):
        self.interval = interval
        self.interval_ms = _parse_interval_ms(interval)
        self._callback = callback
        self._current: Optional[Dict] = None   # 현재 진행 중인 봉

    async def on_tick(self, price: float, ts_ms: int) -> None:
        """ticker 콜백에서 호출"""
        bar_start = (ts_ms // self.interval_ms) * self.interval_ms

        if self._current is None or self._current["ts"] != bar_start:
            # 봉 완성 처리
            if self._current is not None:
                finished = self._current.copy()
                await self._callback(self.interval, [finished])
            # 새 봉 시작
            self._current = {
                "ts": bar_start,
                "open": price,
                "high": price,
                "low": price,
                "close": price,
                "volume": 0.0,
            }
        else:
            # 현재 봉 업데이트
            self._current["high"] = max(self._current["high"], price)
            self._current["low"] = min(self._current["low"], price)
            self._current["close"] = price


class CandleBuilderManager:
    """여러 커스텀 interval을 동시에 관리"""

    def __init__(self):
        self._builders: Dict[str, CandleBuilder] = {}

    def register(self, interval: str, callback: KlineCallback) -> None:
        self._builders[interval] = CandleBuilder(interval, callback)

    async def on_tick(self, price: float, ts_ms: Optional[int] = None) -> None:
        ts = ts_ms or int(time.time() * 1000)
        for builder in self._builders.values():
            await builder.on_tick(price, ts)
