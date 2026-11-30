"""
포지션 P&L 계산 및 SharedState 갱신
WebSocket ticker(200ms) 수신마다 호출
"""
from __future__ import annotations

import time
from typing import Dict, Any, Optional

from ui import state as shared


class PositionTracker:
    """
    롱·숏 포지션 정보를 보관하고
    실시간 가격 기준 미실현 P&L·마진 손실률 계산
    """

    def __init__(self, leverage: int = 10, investment_usdt: float = 100.0,
                 max_loss_pct: float = 0.30):
        self.leverage = leverage
        self.investment_usdt = investment_usdt
        self.max_loss_pct = max_loss_pct

        # 포지션 데이터
        self.long_qty: float = 0.0
        self.long_avg_price: float = 0.0
        self.long_liq_price: float = 0.0
        self.long_entries: int = 0
        self.long_margin: float = 0.0

        self.short_qty: float = 0.0
        self.short_avg_price: float = 0.0
        self.short_liq_price: float = 0.0
        self.short_entries: int = 0
        self.short_margin: float = 0.0

        self.basket_id: int = 0

    def update_from_exchange(self, positions: list) -> None:
        """REST 포지션 조회 결과(거래소가 기준)로 양쪽 포지션을 통째로 맞춘다.

        조회 결과에 없는 방향은 청산된 것이므로 0 으로 되돌린다.
        추가 진입 횟수(entries)는 거래소가 모르는 값이라 로컬 값을 유지하되,
        포지션이 있는데 0 이면 1 로 보정한다 (재시작 후 기존 포지션 인수).
        """
        by_side = {p["side"]: p for p in positions if p.get("side") in ("long", "short")}

        lp = by_side.get("long")
        if lp:
            self.long_qty = lp["qty"]
            ex_avg = float(lp.get("avg_price") or 0)
            if ex_avg > 0:
                self.long_avg_price = ex_avg
            elif self.long_qty <= 0:
                self.long_avg_price = 0.0
            self.long_liq_price = lp["liq_price"]
            self.long_margin = lp["margin"]
            if self.long_entries == 0:
                self.long_entries = 1
        else:
            self.long_qty = 0.0
            self.long_avg_price = 0.0
            self.long_liq_price = 0.0
            self.long_margin = 0.0
            self.long_entries = 0

        sp = by_side.get("short")
        if sp:
            self.short_qty = sp["qty"]
            ex_avg = float(sp.get("avg_price") or 0)
            if ex_avg > 0:
                self.short_avg_price = ex_avg
            elif self.short_qty <= 0:
                self.short_avg_price = 0.0
            self.short_liq_price = sp["liq_price"]
            self.short_margin = sp["margin"]
            if self.short_entries == 0:
                self.short_entries = 1
        else:
            self.short_qty = 0.0
            self.short_avg_price = 0.0
            self.short_liq_price = 0.0
            self.short_margin = 0.0
            self.short_entries = 0

    @property
    def is_flat(self) -> bool:
        return self.long_qty <= 0 and self.short_qty <= 0

    def on_order_filled(self, order: Dict[str, Any]) -> None:
        """주문 체결 시 포지션 평균가 업데이트 (체결된 수량만 반영)"""
        side = order.get("hold_side", "")
        trade_side = order.get("trade_side", "open")
        # 시장가 주문의 price 는 0 인 경우가 많다. 0 을 평균에 섞으면 평단이 0 쪽으로 끌린다.
        price = float(order.get("avg_price") or 0)
        qty = float(order.get("cum_exec_qty") or 0)
        if qty <= 0:
            return
        if price <= 0 and trade_side != "close":
            return

        if side == "long":
            if trade_side == "open":
                total_val = self.long_avg_price * self.long_qty + price * qty
                self.long_qty += qty
                self.long_avg_price = total_val / self.long_qty if self.long_qty else 0
                self.long_entries += 1
            else:  # close
                self.long_qty = max(0.0, self.long_qty - qty)
                if self.long_qty == 0:
                    self.long_avg_price = 0.0
                    self.long_entries = 0
        elif side == "short":
            if trade_side == "open":
                total_val = self.short_avg_price * self.short_qty + price * qty
                self.short_qty += qty
                self.short_avg_price = total_val / self.short_qty if self.short_qty else 0
                self.short_entries += 1
            else:
                self.short_qty = max(0.0, self.short_qty - qty)
                if self.short_qty == 0:
                    self.short_avg_price = 0.0
                    self.short_entries = 0

    def publish_state(self, long_pnl: float = 0.0, short_pnl: float = 0.0,
                      basket_pnl: float = 0.0, margin_loss_pct: float = 0.0,
                      basket_pnl_pct: float = 0.0) -> None:
        """트래커 포지션을 SharedState 에 반영한다 (가격 없이도 qty·평균가 동기화)."""
        shared.update_state(
            long_qty=self.long_qty,
            long_avg_price=self.long_avg_price,
            long_liq_price=self.long_liq_price,
            long_unrealized_pnl=long_pnl,
            long_margin=self.long_margin,
            long_entries=self.long_entries,
            short_qty=self.short_qty,
            short_avg_price=self.short_avg_price,
            short_liq_price=self.short_liq_price,
            short_unrealized_pnl=short_pnl,
            short_margin=self.short_margin,
            short_entries=self.short_entries,
            basket_pnl=basket_pnl,
            basket_pnl_pct=basket_pnl_pct,
            margin_loss_pct=margin_loss_pct,
            basket_id=self.basket_id,
        )

    def calculate_pnl(self, current_price: float) -> Dict[str, float]:
        """현재가 기준 P&L 계산 + SharedState 갱신.

        current_price 가 없어도 포지션 qty/평균가는 거래소 동기화 결과를 그대로 올린다.
        """
        if current_price <= 0:
            self.publish_state()
            return self._zero_pnl()

        # 미실현 P&L
        long_pnl = (current_price - self.long_avg_price) * self.long_qty \
            if self.long_qty > 0 and self.long_avg_price > 0 else 0.0
        short_pnl = (self.short_avg_price - current_price) * self.short_qty \
            if self.short_qty > 0 and self.short_avg_price > 0 else 0.0

        basket_pnl = long_pnl + short_pnl
        total_margin = self.long_margin + self.short_margin

        # 격리 마진 손실률 (투자금 기준)
        ref = total_margin if total_margin > 0 else self.investment_usdt
        margin_loss_pct = max(0.0, -basket_pnl / ref) if ref > 0 else 0.0
        basket_pnl_pct = basket_pnl / ref if ref > 0 else 0.0

        self.publish_state(
            long_pnl=long_pnl,
            short_pnl=short_pnl,
            basket_pnl=basket_pnl,
            margin_loss_pct=margin_loss_pct,
            basket_pnl_pct=basket_pnl_pct,
        )

        return {
            "long_pnl": long_pnl,
            "short_pnl": short_pnl,
            "basket_pnl": basket_pnl,
            "margin_loss_pct": margin_loss_pct,
        }

    def reset(self) -> None:
        """바스켓 청산 후 포지션 초기화"""
        self.long_qty = 0.0
        self.long_avg_price = 0.0
        self.long_liq_price = 0.0
        self.long_entries = 0
        self.long_margin = 0.0
        self.short_qty = 0.0
        self.short_avg_price = 0.0
        self.short_liq_price = 0.0
        self.short_entries = 0
        self.short_margin = 0.0

    def get_unrealized_loss_pct(self, side: str, current_price: float) -> float:
        """특정 사이드의 미실현 손실률 반환 (추가 진입 간격 판단용)"""
        if side == "long" and self.long_qty > 0 and self.long_avg_price > 0:
            margin = self.long_margin or (self.long_qty * self.long_avg_price / self.leverage)
            pnl = (current_price - self.long_avg_price) * self.long_qty
            return max(0.0, -pnl / margin) if margin > 0 else 0.0
        elif side == "short" and self.short_qty > 0 and self.short_avg_price > 0:
            margin = self.short_margin or (self.short_qty * self.short_avg_price / self.leverage)
            pnl = (self.short_avg_price - current_price) * self.short_qty
            return max(0.0, -pnl / margin) if margin > 0 else 0.0
        return 0.0

    @staticmethod
    def _zero_pnl() -> Dict[str, float]:
        return {"long_pnl": 0.0, "short_pnl": 0.0,
                "basket_pnl": 0.0, "margin_loss_pct": 0.0}
