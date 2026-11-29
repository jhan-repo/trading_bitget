"""
추세 전환 3단계 판단 로직
docs/strategy_01.md 참조
"""
from __future__ import annotations

from collections import deque
from enum import Enum
from typing import List, Dict, Optional


class TrendState(Enum):
    NEUTRAL = "neutral"
    BULLISH = "bullish"
    BEARISH = "bearish"


class ReverseStage(Enum):
    NONE = 0
    WARNING = 1    # 1단계: 순노출 연속 감소
    CONFIRMED = 2  # 2단계: 저점/고점 이탈
    FINAL = 3      # 3단계: 반등 실패 확정


class TrendDetector:
    """
    방향판단 TF 봉 기준으로 추세 전환 3단계 감지
    """

    def __init__(
        self,
        swing_lookback: int = 5,
        confirm_bars: int = 3,
        exposure_drop_count: int = 2,
    ):
        self.swing_lookback = swing_lookback
        self.confirm_bars = confirm_bars
        self.exposure_drop_count = exposure_drop_count

        self._trend = TrendState.NEUTRAL
        self._reverse_stage = ReverseStage.NONE

        # 봉 버퍼
        self._candles: deque = deque(maxlen=max(swing_lookback * 3, 30))

        # 순노출 추적 (최근 K개)
        self._exposure_history: deque = deque(maxlen=exposure_drop_count + 1)

        # 2단계 이후 반등 추적
        self._post_break_candles: int = 0
        self._break_price: float = 0.0        # 이탈된 저점/고점
        self._post_break_high: float = 0.0
        self._post_break_low: float = float("inf")

    def add_candle(self, candle: Dict) -> None:
        self._candles.append(candle)

    def update_exposure(self, net_exposure: float) -> None:
        """순 노출(롱 - 숏 포지션 가치) 업데이트"""
        self._exposure_history.append(net_exposure)

    def detect(self) -> ReverseStage:
        """현재 역전 단계 반환"""
        candles = list(self._candles)
        if len(candles) < self.swing_lookback:
            return ReverseStage.NONE

        if self._reverse_stage == ReverseStage.NONE:
            recent = [float(c["close"]) for c in candles[-self.swing_lookback:]]
            mid = sum(recent) / len(recent)
            self._trend = (
                TrendState.BULLISH if recent[-1] >= mid else TrendState.BEARISH
            )

        # 1단계: 순노출 연속 감소 경고
        if self._reverse_stage == ReverseStage.NONE:
            if self._check_exposure_drop():
                self._reverse_stage = ReverseStage.WARNING

        # 2단계: 저점/고점 종가 이탈 확인
        if self._reverse_stage == ReverseStage.WARNING:
            if self._check_level_break(candles):
                self._reverse_stage = ReverseStage.CONFIRMED
                self._post_break_candles = 0
                self._post_break_high = candles[-1]["close"]
                self._post_break_low = candles[-1]["close"]

        # 3단계: 반등 실패 확정
        if self._reverse_stage == ReverseStage.CONFIRMED:
            self._post_break_candles += 1
            if candles:
                self._post_break_high = max(self._post_break_high, candles[-1]["high"])
                self._post_break_low = min(self._post_break_low, candles[-1]["low"])

            if self._post_break_candles >= self.confirm_bars:
                if self._check_failed_recovery(candles):
                    self._reverse_stage = ReverseStage.FINAL

        return self._reverse_stage

    def reset(self) -> None:
        """바스켓 리셋 또는 추세 전환 완료 후 초기화"""
        self._reverse_stage = ReverseStage.NONE
        self._post_break_candles = 0
        self._break_price = 0.0
        self._post_break_high = 0.0
        self._post_break_low = float("inf")
        self._exposure_history.clear()

    @property
    def stage(self) -> ReverseStage:
        return self._reverse_stage

    @property
    def trend(self) -> TrendState:
        return self._trend

    def set_trend(self, trend: TrendState) -> None:
        self._trend = trend

    # ── Private ──────────────────────────────────────────────────────────────

    def _check_exposure_drop(self) -> bool:
        """순노출 K회 연속 감소 여부"""
        hist = list(self._exposure_history)
        if len(hist) < self.exposure_drop_count + 1:
            return False
        for i in range(1, self.exposure_drop_count + 1):
            if hist[-i] >= hist[-(i + 1)]:
                return False
        return True

    def _check_level_break(self, candles: List[Dict]) -> bool:
        """최근 N봉 저점/고점 종가 이탈 여부"""
        recent = candles[-self.swing_lookback:]
        if not recent:
            return False

        last_close = candles[-1]["close"]

        if self._trend == TrendState.BULLISH:
            # 상승 추세 → 저점 이탈 감지
            swing_low = min(c["low"] for c in recent[:-1])
            if last_close < swing_low:
                self._break_price = swing_low
                return True
        elif self._trend == TrendState.BEARISH:
            # 하락 추세 → 고점 돌파 감지
            swing_high = max(c["high"] for c in recent[:-1])
            if last_close > swing_high:
                self._break_price = swing_high
                return True
        return False

    def _check_failed_recovery(self, candles: List[Dict]) -> bool:
        """반등/눌림 후 회복 실패 여부"""
        if not candles:
            return False
        last_close = candles[-1]["close"]

        if self._trend == TrendState.BULLISH:
            # 상승→하락: 반등했지만 이탈된 저점 위로 회복 못함 + 낮은 고점
            return last_close < self._break_price
        elif self._trend == TrendState.BEARISH:
            # 하락→상승: 눌렸지만 돌파된 고점 아래로 되돌아옴 + 높은 저점
            return last_close > self._break_price
        return False
