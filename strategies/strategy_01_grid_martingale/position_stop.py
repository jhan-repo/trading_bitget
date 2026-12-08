"""
거래소에 걸어 두는 본전 보호 스탑의 다음 동작.

엔진 트레일과 같은 가격을 Bitget 포지션 스탑(전량, reduce-only)으로 둔다.
비율 잠금이 본전보다 이익이면 그 가격을 쓰고, 한 번 건 스탑은 손실 쪽으로
되돌리지 않는다. 고점이 조금 움직일 때마다 취소·재주문을 반복하지 않는다.
평균가·본전·수량이 바뀌어 기존 스탑이 본전 손실 쪽이면 바로 당긴다.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class WorkingStop:
    """이미 거래소에 걸려 있는 스탑."""

    order_id: str
    price: float
    qty: float = 0.0
    avg: float = 0.0
    even_break: float = 0.0


def _tighter(side: str, desired: float, current: float, eps: float) -> bool:
    if side == "long":
        return desired > current + eps
    if side == "short":
        return desired < current - eps
    return False


def _on_loss_side(side: str, stop: float, even_break: float, eps: float) -> bool:
    if even_break <= 0 or stop <= 0:
        return False
    if side == "long":
        return stop < even_break - eps
    if side == "short":
        return stop > even_break + eps
    return False


def _reached(side: str, market: float, stop: float) -> bool:
    if market <= 0 or stop <= 0:
        return False
    if side == "long":
        return market <= stop
    if side == "short":
        return market >= stop
    return False


def plan_exchange_stop(
    side: str,
    desired: float,
    market: float,
    qty: float,
    avg: float,
    even_break: float,
    working: Optional[WorkingStop],
    *,
    eps: float,
    creep: float,
) -> str:
    """다음에 할 일. 'place' | 'modify' | 'cancel' | 'keep'.

    creep 보다 작은 고점 갱신으로는 주문을 고치지 않는다.
    평균가·본전·수량이 바뀌었거나, 걸려 있는 가격이 이미 본전 손실 쪽이면
    creep 을 기다리지 않고 더 이익인 가격으로 당긴다.
    desired 는 거래소 호가로 맞춘 값이다. 시장이 이미 그 가격에 닿았으면
    수정하지 않는다. 롱 발동가는 현재가보다 낮고, 숏 발동가는 높아야 한다.
    """
    if side not in ("long", "short"):
        return "keep"
    has = working is not None and bool(working.order_id) and working.price > 0
    if qty <= 0 or desired <= 0:
        return "cancel" if has else "keep"
    if _on_loss_side(side, desired, even_break, eps):
        if has and _on_loss_side(side, working.price, even_break, eps):
            return "cancel"
        return "keep"
    # 이미 닿은 발동가로 걸거나 고치면 Bitget 이 25586 으로 거절하고, 그 요청이 반복된다.
    if _reached(side, market, desired):
        return "keep"
    if not has:
        return "place"
    if not _tighter(side, desired, working.price, eps):
        return "keep"
    urgent = _on_loss_side(side, working.price, even_break, eps)
    identity = (
        abs(working.avg - avg) > eps
        or abs(working.qty - qty) > max(abs(qty) * 1e-6, 1e-8)
        or abs(working.even_break - even_break) > eps
    )
    gap = abs(desired - working.price)
    if urgent or (identity and gap > eps) or gap >= max(creep, eps):
        return "modify"
    return "keep"
