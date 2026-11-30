"""
추가 진입 간격 — 저장 단위는 계좌 미실현 손실 비율(base_interval).

가격 거리 = base_interval / 레버리지.
예) 0.06, 10배 → 가격 0.6%.

이 간격은 불리한 방향(물린 쪽) 마틴게일 추가에만 쓴다.
이긴 쪽 추격·비중 이동 반복은 winner_add_interval 이다.

확대 식은 엔진 `_get_interval_pct` 와 같다. expand_start 기본 6이면
1~5회차는 base, 6회차부터 base × ratio^(회차-start+1).
"""
from __future__ import annotations


def price_pct(account_interval: float, leverage: int) -> float:
    """계좌 손실 비율 → 가격 비율. 0.06, 10배 → 0.006."""
    lev = max(1, int(leverage))
    if account_interval <= 0:
        return 0.0
    return float(account_interval) / lev


def account_interval(price_fraction: float, leverage: int) -> float:
    """가격 비율 → 저장용 계좌 손실 비율. 0.006, 10배 → 0.06."""
    lev = max(1, int(leverage))
    if price_fraction <= 0:
        return 0.0
    return float(price_fraction) * lev


def interval_for_entry(
    entry_no: int,
    base_interval: float,
    *,
    expand_interval: bool = True,
    expand_start: int = 6,
    expand_ratio: float = 1.1,
) -> float:
    """N회차 추가의 계좌 손실 간격. entry_no 는 1부터 (1 = 첫 진입이 아니라 그 회차 추가).

    `_get_interval_pct` 와 동일: entry_no < expand_start 이면 base.
    entry_no >= expand_start 이면 base × ratio^(entry_no - start + 1).
    """
    if entry_no < 1 or base_interval <= 0:
        return 0.0
    if not expand_interval or entry_no < int(expand_start):
        return float(base_interval)
    excess = entry_no - int(expand_start) + 1
    return float(base_interval) * (float(expand_ratio) ** excess)


def expand_applies(entry_no: int, expand_interval: bool, expand_start: int) -> bool:
    return bool(expand_interval) and entry_no >= int(expand_start)


def adverse_level(side: str, avg: float, account_interval: float, leverage: int) -> float:
    """평균가에서 불리한 방향으로 한 칸. 롱은 아래, 숏은 위."""
    dist = price_pct(account_interval, leverage)
    if avg <= 0 or dist <= 0 or side not in ("long", "short"):
        return 0.0
    if side == "long":
        return avg * (1.0 - dist)
    return avg * (1.0 + dist)


def distance_from(price: float, ref: float) -> float:
    """ref 대비 price 의 가격 비율. ref 가 0이면 0."""
    if ref <= 0 or price <= 0:
        return 0.0
    return (price - ref) / ref
