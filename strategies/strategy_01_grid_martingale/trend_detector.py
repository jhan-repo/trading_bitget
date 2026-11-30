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
        self._break_price: float = 0.0        # 눌림 시작 때 찍어 둔 스윙
        self._warn_extreme: float = 0.0       # 이걸 종가가 넘으면 눌림이 끝남
        self._post_break_high: float = 0.0
        self._post_break_low: float = float("inf")

    def add_candle(self, candle: Dict) -> bool:
        """새 봉이면 True. 같은 ts 갱신은 False — 확인 봉을 틱마다 세지 않는다."""
        ts = int(candle.get("ts") or 0)
        if ts and self._candles and int(self._candles[-1].get("ts") or 0) == ts:
            self._candles[-1] = candle
            return False
        self._candles.append(candle)
        return True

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

        # 눌림이 원추세를 다시 넘으면 경고를 거둔다 (1틱이 아니라 종가가 극값을 갱신).
        if self._reverse_stage in (ReverseStage.WARNING, ReverseStage.CONFIRMED):
            if self._resumed(candles[-1]):
                self._clear_stage()

        # 1단계: 순노출 연속 감소 또는 방향봉 K개 연속 역행. 1틱·1봉은 눌림이 아니다.
        if self._reverse_stage == ReverseStage.NONE:
            if self._check_exposure_drop() or self._check_price_pullback(candles):
                self._arm_warning(candles)

        # 2단계: 눌림이 시작될 때 찍어 둔 스윙을 종가가 이탈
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
        self._clear_stage()
        self._exposure_history.clear()

    def _clear_stage(self) -> None:
        self._reverse_stage = ReverseStage.NONE
        self._post_break_candles = 0
        self._break_price = 0.0
        self._warn_extreme = 0.0
        self._post_break_high = 0.0
        self._post_break_low = float("inf")

    @property
    def stage_name(self) -> str:
        return {
            ReverseStage.NONE: "none",
            ReverseStage.WARNING: "warning",
            ReverseStage.CONFIRMED: "confirmed",
            ReverseStage.FINAL: "final",
        }[self._reverse_stage]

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

    def _arm_warning(self, candles: List[Dict]) -> None:
        """눌림 시작. 스윙은 지금 봉을 빼서, 하락 다리 자체가 저점이 되지 않게 한다."""
        self._reverse_stage = ReverseStage.WARNING
        prior = list(candles[-self.swing_lookback:-1]) or list(candles[:-1]) or list(candles)
        if self._trend == TrendState.BULLISH:
            self._break_price = min(float(c["low"]) for c in prior)
            self._warn_extreme = max(float(c["high"]) for c in prior)
        elif self._trend == TrendState.BEARISH:
            self._break_price = max(float(c["high"]) for c in prior)
            self._warn_extreme = min(float(c["low"]) for c in prior)

    def _resumed(self, candle: Dict) -> bool:
        if self._warn_extreme <= 0:
            return False
        close = float(candle.get("close") or 0)
        if self._trend == TrendState.BULLISH:
            return close > self._warn_extreme
        if self._trend == TrendState.BEARISH:
            return close < self._warn_extreme
        return False

    def _check_price_pullback(self, candles: List[Dict]) -> bool:
        """방향봉 K개(exposure_drop_count) 연속 역행 종가. 1봉은 눌림이 아니다."""
        n = self.exposure_drop_count
        if self._trend not in (TrendState.BULLISH, TrendState.BEARISH) or len(candles) < n + 1:
            return False
        closes = [float(c["close"]) for c in candles[-(n + 1):]]
        if self._trend == TrendState.BULLISH:
            return all(closes[i] < closes[i - 1] for i in range(1, len(closes)))
        return all(closes[i] > closes[i - 1] for i in range(1, len(closes)))

    def _check_level_break(self, candles: List[Dict]) -> bool:
        """눌림 시작 때 찍어 둔 스윙을 종가가 이탈했는지."""
        if not candles:
            return False
        last_close = float(candles[-1]["close"])
        level = self._break_price
        if level <= 0:
            recent = candles[-self.swing_lookback:]
            if len(recent) < 2:
                return False
            if self._trend == TrendState.BULLISH:
                level = min(float(c["low"]) for c in recent[:-1])
            elif self._trend == TrendState.BEARISH:
                level = max(float(c["high"]) for c in recent[:-1])
            else:
                return False
            self._break_price = level
        if self._trend == TrendState.BULLISH and last_close < level:
            return True
        if self._trend == TrendState.BEARISH and last_close > level:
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
