"""첫 진입 금액의 USDT 단위.

Bitget 주문 창의 금액 단위와 같다.
- cost-usdt: 이 주문에 넣는 증거금. 명목가치 = 금액 × 레버리지.
- value-usdt: 포지션 명목가치. 수량 = 금액 ÷ 가격, 증거금 = 금액 ÷ 레버리지.
"""
from __future__ import annotations

from typing import Any, Optional

ENTRY_UNIT_COST = "cost-usdt"
ENTRY_UNIT_VALUE = "value-usdt"
ENTRY_UNITS = (ENTRY_UNIT_COST, ENTRY_UNIT_VALUE)
DEFAULT_ENTRY_UNIT = ENTRY_UNIT_COST

_ALIASES = {
    "cost": ENTRY_UNIT_COST,
    "cost-usdt": ENTRY_UNIT_COST,
    "costusdt": ENTRY_UNIT_COST,
    "margin": ENTRY_UNIT_COST,
    "value": ENTRY_UNIT_VALUE,
    "value-usdt": ENTRY_UNIT_VALUE,
    "valueusdt": ENTRY_UNIT_VALUE,
    "notional": ENTRY_UNIT_VALUE,
}


def parse_entry_unit(value: Any) -> Optional[str]:
    """알 수 있는 단위만 돌려준다. 비었거나 모르는 값이면 None."""
    v = str(value or "").strip().lower().replace("_", "-").replace(" ", "")
    if not v:
        return None
    return _ALIASES.get(v)


def normalize_entry_unit(value: Any) -> str:
    """설정에 단위가 없으면 cost-usdt."""
    return parse_entry_unit(value) or DEFAULT_ENTRY_UNIT


def entry_notional(amount: float, leverage: float, unit: Any) -> float:
    """주문 명목가치(수량 × 가격) USDT."""
    try:
        amt = float(amount or 0.0)
    except (TypeError, ValueError):
        return 0.0
    if amt <= 0:
        return 0.0
    try:
        lev = max(1.0, float(leverage or 1.0))
    except (TypeError, ValueError):
        lev = 1.0
    if normalize_entry_unit(unit) == ENTRY_UNIT_COST:
        return amt * lev
    return amt


def entry_margin(amount: float, leverage: float, unit: Any) -> float:
    """이 주문에 잠기는 증거금 USDT."""
    try:
        amt = float(amount or 0.0)
    except (TypeError, ValueError):
        return 0.0
    if amt <= 0:
        return 0.0
    try:
        lev = max(1.0, float(leverage or 1.0))
    except (TypeError, ValueError):
        lev = 1.0
    if normalize_entry_unit(unit) == ENTRY_UNIT_VALUE:
        return amt / lev
    return amt
