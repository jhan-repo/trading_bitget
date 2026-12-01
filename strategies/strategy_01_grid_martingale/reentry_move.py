"""청산 후 자동 재진입 방향.

기준은 청산한 그 가격이다. 분봉 시가·몸통·시작점은 보지 않는다.
현재가가 청산가보다 설정 포인트 이상 높으면 롱, 낮으면 숏이다.
1포인트는 가격 1 USDT다. 범위 안이면 빈 문자열 — 진입하지 않는다.
"""
from __future__ import annotations

import re
from typing import Any, Optional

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


def reentry_side(price: float, anchor: float, points: float) -> str:
    """청산가 대비 현재가. 위로는 롱, 아래로는 숏. 범위 안이면 빈 문자열."""
    try:
        px = float(price)
        opened = float(anchor)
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


def wait_text(points: float, anchor: float = 0.0) -> str:
    """대시보드용 한 줄. 청산가를 알고 있으면 그 가격을 적는다."""
    shown = f"{normalize_points(points):g}"
    try:
        px = float(anchor)
    except (TypeError, ValueError):
        px = 0.0
    if px == px and px > 0:
        head = f"청산가 {px:,.4f}에서 "
    else:
        head = "청산한 가격에서 "
    return (
        f"{head}{shown}포인트(USDT) 이상 "
        "오르면 롱, 내리면 숏으로 재진입하기를 기다리는 중"
    )
