"""
수수료·펀딩비를 포함한 본전가와, 상승분 비율로 따라가는 스탑.

롱 60000, 고점 62000, 잠금 75%이면 스탑은 61500.
고점이 갱신되면 스탑만 유리한 쪽으로 다시 계산하고, 그 가격에 닿으면 청산한다.
"""
from __future__ import annotations


def even_break_price(
    side: str,
    avg_price: float,
    qty: float,
    open_fee: float,
    funding_cost: float,
    close_fee_rate: float,
) -> float:
    """청산 수수료까지 내면 손익이 0이 되는 가격.

    funding_cost 는 그 방향이 이미 낸 펀딩(수령이면 음수).
    """
    if qty <= 0 or avg_price <= 0:
        return 0.0
    sunk = open_fee + funding_cost
    rate = close_fee_rate if close_fee_rate > 0 else 0.0
    if side == "long":
        denom = qty * (1.0 - rate)
        if denom <= 0:
            return 0.0
        return (avg_price * qty + sunk) / denom
    if side == "short":
        denom = qty * (1.0 + rate)
        if denom <= 0:
            return 0.0
        return (avg_price * qty - sunk) / denom
    return 0.0


def net_if_close(
    side: str,
    price: float,
    avg_price: float,
    qty: float,
    open_fee: float,
    funding_cost: float,
    close_fee_rate: float,
) -> float:
    """지금 가격에 시장가로 닫았을 때의 순손익."""
    if qty <= 0 or price <= 0 or avg_price <= 0:
        return 0.0
    close_fee = price * qty * (close_fee_rate if close_fee_rate > 0 else 0.0)
    sunk = open_fee + funding_cost
    if side == "long":
        return (price - avg_price) * qty - close_fee - sunk
    if side == "short":
        return (avg_price - price) * qty - close_fee - sunk
    return 0.0


def trail_armed(move_pct: float, activate_pct: float, stored_stop: float) -> bool:
    """따라가는 스탑을 가동해도 되는지.

    평균가 대비 유리한 움직임이 activate_pct 이상이면 가동한다. 한 번 가동된 스탑
    (stored_stop > 0)은 움직임이 줄어도 계속 유지한다. activate_pct 가 0 이하이면
    언제나 가동(기존 동작).
    진입 직후 수수료 정도의 작은 등락에 바로 청산되는 것을 막는 장치다.
    """
    if stored_stop > 0:
        return True
    if activate_pct <= 0:
        return True
    return move_pct >= activate_pct


def lock_ratio_for_move(
    move_pct: float,
    large_profit_pct: float,
    keep_large: float = 0.75,
    keep_small: float = 2.0 / 3.0,
) -> float:
    """평균가 대비 유리한 움직임이 기준 이상이면 큰 수익 잠금 비율."""
    if move_pct >= large_profit_pct:
        return keep_large
    return keep_small


def ratchet_stop(
    side: str,
    avg_price: float,
    peak: float,
    price: float,
    stored_stop: float,
    lock_ratio: float,
    even_break: float,
) -> tuple[float, bool]:
    """스탑을 유리한 방향으로만 옮기고, 현재가가 스탑에 닿았는지 반환.

    롱: 스탑 = 평균가 + (고점-평균가) × 잠금비율. 예) 60000, 고점 62000, 75% → 61500.
    본전가가 그 스탑보다 유리하면 본전가까지 끌어올린다.
    반환: (새 스탑, 청산 여부). 스탑 0 은 아직 없음.
    """
    if side not in ("long", "short") or avg_price <= 0 or price <= 0 or lock_ratio <= 0:
        return stored_stop, False
    if side == "long":
        extreme = peak if peak > avg_price else avg_price
        raw = avg_price + (extreme - avg_price) * lock_ratio
        proposed = max(raw, even_break) if even_break > 0 else raw
        if stored_stop > 0:
            proposed = max(proposed, stored_stop)
        armed = proposed if proposed < price else stored_stop
        return armed, armed > 0 and price <= armed
    extreme = peak if 0 < peak < avg_price else avg_price
    raw = avg_price - (avg_price - extreme) * lock_ratio
    proposed = min(raw, even_break) if even_break > 0 else raw
    if stored_stop > 0:
        proposed = min(proposed, stored_stop)
    armed = proposed if proposed > price else stored_stop
    return armed, armed > 0 and price >= armed
