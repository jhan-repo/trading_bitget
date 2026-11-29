"""
내부(가상) 그리드 — 거래소에 미체결 주문을 올려 두지 않는다.

추가 진입 가격은 엔진 내부에서만 계산·보관하고, WebSocket ticker 로 실시간 감시하다가
가격이 닿는 순간에만 주문을 낸다. (추세가 바뀌어도 거래소에 남는 주문이 없다)
P&L% → 가격 환산: docs/strategy_01.md
"""
from __future__ import annotations

from typing import Optional


class VirtualGrid:
    """한 사이드(long or short)의 추가 진입 가격 계산·도달 판정."""

    def __init__(self, side: str, leverage: int):
        self.side = side              # long / short
        self.leverage = max(1, int(leverage))
        self.level: float = 0.0       # 현재 감시 중인 추가 진입 가격 (0 = 감시 안 함)

    # ── 가격 계산 ─────────────────────────────────────────────────────────────

    def calc_grid_price(self, avg_price: float, interval_pct: float) -> float:
        """평균 진입가와 간격%(계좌 P&L 기준) → 추가 진입 가격."""
        if self.side == "long":
            return avg_price * (1 - interval_pct / self.leverage)
        return avg_price * (1 + interval_pct / self.leverage)

    def arm(self, avg_price: float, interval_pct: float) -> float:
        """다음 추가 진입 가격을 내부에 지정한다. 포지션이 없으면 감시를 끈다."""
        if avg_price <= 0 or interval_pct <= 0:
            self.level = 0.0
        else:
            self.level = self.calc_grid_price(avg_price, interval_pct)
        return self.level

    def disarm(self) -> None:
        self.level = 0.0

    # ── 도달 판정 ─────────────────────────────────────────────────────────────

    def is_hit(self, price: float, level: Optional[float] = None) -> bool:
        """현재가가 불리한 방향으로 추가 진입 가격에 닿았는가 (롱: 이하, 숏: 이상)."""
        lv = self.level if level is None else level
        if lv <= 0 or price <= 0:
            return False
        return price <= lv if self.side == "long" else price >= lv

    def reset(self) -> None:
        self.level = 0.0
