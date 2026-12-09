"""
종목 유형별 기본값 정의
- futures: USDT 무기한 선물 (TQQQUSDT, BTCUSDT 등 포함)
- cfd: 별도 TradFi/CFD 상품 (필요 시 instrument_type 수동 지정)
"""
from __future__ import annotations

from typing import Dict, Any


# 기본 CFD 파라미터 (instrument_type=cfd 수동 지정 시)
CFD_DEFAULTS: Dict[str, Any] = {
    "initial_lot": 0.01,
    "lot_multiplier": 1.2,
    "base_interval": 0.06,
    "basket_tp": 0.05,
    "max_entries_per_side": 8,
    "expand_interval": True,
    "expand_start": 6,
    "expand_ratio": 1.1,
    "use_long": True,
    "use_short": True,
    "stop_reverse_on_trend": True,
    "basket_sl": 0.15,
    "profit_trail": True,
    "trail_keep_large": 0.70,
    "trail_keep_small": 0.70,
    "trail_large_profit_pct": 0.01,
    # 매매 페이지의 트레일링 스탑. 고점(저점)에서 평균가까지 움직임의 이 비율을 잠근다.
    "trail_stop_pct": 0.70,
    "trail_activate_pct": 0.003,
    # 평균가 대비 청산. 0.01 = 1%. 0 이면 끄고 따라가는 스탑만 쓴다.
    "avg_exit_profit_pct": 0.01,
    # 절반 익절의 최소 순익(USDT). 0 이면 비율 목표(수수료 반영)만 충족하면 닫는다.
    "min_net_profit_usdt": 0.0,
    "taker_fee_rate": 0.0006,
    "funding_interval_hours": 8,
    "chase_adds": True,
    "adverse_martingale": True,
    "trail_blocks_reverse": False,
    # 이긴 쪽 추격·비중 이동 반복 간격. base_interval(불리한 쪽)과 별개.
    # 0.08 은 횡보 상단을 너무 바짝 따라가지 않도록 0.06 보다 넓힌 값.
    "winner_add_interval": 0.08,
}

# 기본 선물 파라미터 (TQQQ, BTC 등 USDT 무기한)
FUTURES_DEFAULTS: Dict[str, Any] = {
    "initial_lot": None,          # 투자금 기준 계산
    "lot_multiplier": 1.2,
    "base_interval": 0.06,
    "basket_tp": 0.05,
    "max_entries_per_side": 8,
    "expand_interval": True,
    "expand_start": 6,
    "expand_ratio": 1.1,
    "use_long": True,
    "use_short": True,
    "stop_reverse_on_trend": True,
    "basket_sl": 0.15,
    "profit_trail": True,
    "trail_keep_large": 0.70,
    "trail_keep_small": 0.70,
    "trail_large_profit_pct": 0.01,
    # 매매 페이지의 트레일링 스탑. 고점(저점)에서 평균가까지 움직임의 이 비율을 잠근다.
    "trail_stop_pct": 0.70,
    "trail_activate_pct": 0.003,
    "avg_exit_profit_pct": 0.01,
    # 절반 익절의 최소 순익(USDT). 0 이면 비율 목표(수수료 반영)만 충족하면 닫는다.
    "min_net_profit_usdt": 0.0,
    "taker_fee_rate": 0.0006,
    "funding_interval_hours": 8,
    "chase_adds": True,
    "adverse_martingale": True,
    "trail_blocks_reverse": False,
    "winner_add_interval": 0.08,
}


def detect_instrument_type(symbol: str) -> str:
    """
    종목 유형 자동 감지.
    Bitget TQQQUSDT 등은 USDT 무기한 선물이므로 기본값 'futures'.
    CFD가 필요하면 settings에서 instrument_type: cfd 로 지정.
    """
    _ = symbol  # 현재는 심볼과 무관하게 futures (USDT perp)
    return "futures"


def get_defaults(symbol: str, instrument_type: str = "auto") -> Dict[str, Any]:
    if instrument_type == "auto":
        instrument_type = detect_instrument_type(symbol)
    return CFD_DEFAULTS.copy() if instrument_type == "cfd" else FUTURES_DEFAULTS.copy()
