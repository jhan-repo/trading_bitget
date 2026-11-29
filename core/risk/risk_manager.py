"""
리스크 관리자
격리 마진 손실 한도·강제 청산·일일 방향전환 제한
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Callable, Awaitable

from logger import async_logger


class RiskManager:
    def __init__(
        self,
        max_loss_pct: float = 0.30,
        max_reversal_per_day: int = 3,
        volatility_pause: bool = False,
        volatility_threshold: float = 0.05,
    ):
        self.max_loss_pct = max_loss_pct
        self.max_reversal_per_day = max_reversal_per_day
        self.volatility_pause = volatility_pause
        self.volatility_threshold = volatility_threshold

        self._today_reversals: int = 0
        self._today_date: str = ""
        self._last_prices: list = []   # 변동성 계산용 최근 가격 버퍼
        self._is_paused_by_risk: bool = False

    # ── 체크 ─────────────────────────────────────────────────────────────────

    def check_max_loss(self, margin_loss_pct: float) -> bool:
        """격리 마진 손실률이 한도 초과 여부"""
        return margin_loss_pct >= self.max_loss_pct

    def check_reversal_limit(self) -> bool:
        """오늘 방향전환 횟수가 한도 초과 여부"""
        self._refresh_day()
        return self._today_reversals >= self.max_reversal_per_day

    def check_volatility(self, current_price: float) -> bool:
        """급등락 감지 (최근 N개 가격 대비 변동률)"""
        if not self.volatility_pause:
            return False
        self._last_prices.append(current_price)
        if len(self._last_prices) > 20:
            self._last_prices.pop(0)
        if len(self._last_prices) < 5:
            return False
        oldest = self._last_prices[0]
        if oldest == 0:
            return False
        change = abs(current_price - oldest) / oldest
        return change >= self.volatility_threshold

    def should_warn_loss(self, margin_loss_pct: float,
                         warn_pct: float = 0.25) -> bool:
        """경고 임계값 도달 여부 (기본 25%)"""
        return margin_loss_pct >= warn_pct

    # ── 카운터 ────────────────────────────────────────────────────────────────

    def record_reversal(self) -> None:
        self._refresh_day()
        self._today_reversals += 1

    def get_today_reversals(self) -> int:
        self._refresh_day()
        return self._today_reversals

    def _refresh_day(self) -> None:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if today != self._today_date:
            self._today_date = today
            self._today_reversals = 0

    # ── 상태 ─────────────────────────────────────────────────────────────────

    @property
    def is_paused(self) -> bool:
        return self._is_paused_by_risk

    def pause(self, reason: str = "") -> None:
        self._is_paused_by_risk = True
        async_logger.warning(f"리스크 관리자: 봇 일시 정지 ({reason})", "RiskManager")

    def resume(self) -> None:
        self._is_paused_by_risk = False
        async_logger.info("리스크 관리자: 봇 재개", "RiskManager")
