"""청산 후 자동 재진입 방향.

기준 타임프레임에서 지금 진행 중인 봉의 시가가 창의 시작이다.
현재가가 그 시가보다 설정 포인트 이상 높으면 롱, 낮으면 숏이다.
1포인트는 가격 1 USDT다. 봉이 닫히기를 기다리지 않고, 몸통(시가-종가)은 보지 않는다.
범위 안이면 빈 문자열 — 진입하지 않는다.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

DEFAULT_REENTRY_TF = "5m"
DEFAULT_REENTRY_POINTS = 250.0
REENTRY_TF_OPTIONS = (
    "1m", "3m", "5m", "10m", "15m", "30m", "1H", "4H", "6H", "12H", "1D",
)

_TF_RE = re.compile(r"^(\d+)([mhd])$", re.IGNORECASE)


def normalize_timeframe(value: Any) -> str:
    """1m·5m·1H·1D 형태만 인정한다. 모르면 빈 문자열."""
    match = _TF_RE.match(str(value or "").strip())
    if not match:
        return ""
    num = int(match.group(1))
    if num <= 0:
        return ""
    unit = match.group(2).lower()
    if unit == "m":
        return f"{num}m"
    if unit == "h":
        return f"{num}H"
    return f"{num}D"


def parse_points(value: Any) -> Optional[float]:
    """1 이상인 포인트만. 그 외는 None."""
    try:
        points = float(value)
    except (TypeError, ValueError):
        return None
    if points != points or points < 1.0:
        return None
    return points


def normalize_points(value: Any, default: float = DEFAULT_REENTRY_POINTS) -> float:
    parsed = parse_points(value)
    return float(default) if parsed is None else parsed


def timeframe_ms(interval: str) -> int:
    text = (interval or "").strip()
    if len(text) < 2:
        return 0
    unit = text[-1].upper()
    try:
        val = int(text[:-1])
    except ValueError:
        return 0
    if val <= 0:
        return 0
    return val * {"M": 60_000, "H": 3_600_000, "D": 86_400_000}.get(unit, 0)


def current_window_open(
    candles: Optional[List[Dict[str, Any]]],
    interval: str,
    now_ms: int,
) -> Optional[float]:
    """지금 구간의 시가. 진행 중인 봉만 보고, 이전 봉이나 몸통은 쓰지 않는다.

    해당 시각의 봉이 아직 없으면 None — 이전 봉의 움직임으로 진입하지 않는다.
    """
    dur = timeframe_ms(interval)
    if dur <= 0 or now_ms <= 0:
        return None
    period = (int(now_ms) // dur) * dur
    for candle in reversed(list(candles or [])):
        if not isinstance(candle, dict):
            continue
        try:
            ts = int(candle.get("ts") or 0)
        except (TypeError, ValueError):
            continue
        if ts != period:
            continue
        try:
            opened = float(candle.get("open") or 0.0)
        except (TypeError, ValueError):
            return None
        return opened if opened > 0 else None
    return None


def reentry_side(price: float, window_open: float, points: float) -> str:
    """시가 대비 현재가. 위로는 롱, 아래로는 숏. 범위 안이거나 양쪽이면 빈 문자열."""
    try:
        px = float(price)
        opened = float(window_open)
        need = float(points)
    except (TypeError, ValueError):
        return ""
    if px <= 0 or opened <= 0 or need != need or need < 1.0:
        return ""
    delta = px - opened
    up = delta >= need
    down = delta <= -need
    if up and down:
        return ""
    if up:
        return "long"
    if down:
        return "short"
    return ""


def wait_text(interval: str, points: float) -> str:
    shown = normalize_points(points)
    text = f"{shown:g}"
    tf = normalize_timeframe(interval) or DEFAULT_REENTRY_TF
    return (
        f"{tf} 시가 대비 가격이 {text}포인트(USDT) 이상 "
        "위로 움직이면 롱, 아래로 움직이면 숏으로 재진입하기를 기다리는 중"
    )
