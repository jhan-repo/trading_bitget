"""
그리드 지정가 주문 사전 등록 관리자
P&L% → 가격 환산 → post_only 지정가 일괄 등록
체결 시 다음 레벨 자동 등록
"""
from __future__ import annotations

import asyncio
from typing import Dict, List, Optional, Tuple

from core.exchange.bitget_rest import BitgetRest
from logger import async_logger


class LimitOrderGrid:
    """
    한 사이드(long or short)의 그리드 지정가 주문 풀 관리
    """

    def __init__(self, rest: BitgetRest, symbol: str,
                 side: str,          # long / short
                 leverage: int,
                 paper_mode: bool = True):
        self._rest = rest
        self.symbol = symbol
        self.side = side              # long / short
        self.leverage = leverage
        self.paper_mode = paper_mode

        # orderId → grid_level 매핑
        self._open_orders: Dict[str, int] = {}   # order_id → entry_no
        self._next_level: int = 1                # 다음 등록할 그리드 레벨 번호

    # ── 가격 계산 ─────────────────────────────────────────────────────────────

    def calc_grid_price(self, avg_price: float, interval_pct: float) -> float:
        """
        P&L% → 추가 진입 가격 환산
        docs/strategy_01.md 계산식 참조
        """
        if self.side == "long":
            return avg_price * (1 - interval_pct / self.leverage)
        else:  # short
            return avg_price * (1 + interval_pct / self.leverage)

    # ── 등록·취소 ─────────────────────────────────────────────────────────────

    async def register_next(self, avg_price: float, qty: float,
                            interval_pct: float) -> Optional[str]:
        """다음 그리드 레벨 지정가 주문 등록"""
        grid_price = self.calc_grid_price(avg_price, interval_pct)
        level = self._next_level

        if self.paper_mode:
            order_id = f"grid_paper_{self.side}_{level}"
            self._open_orders[order_id] = level
            self._next_level += 1
            async_logger.info(
                f"[paper] Grid {self.side} #{level} @ {grid_price:.4f}", "Grid"
            )
            return order_id

        try:
            order_side = "buy" if self.side == "long" else "sell"
            order = await self._rest.place_order(
                symbol=self.symbol,
                side=order_side,
                order_type="limit",
                qty=qty,
                price=round(grid_price, 6),
                tif="post_only",
                hold_side=self.side,
                trade_side="open",
            )
            order_id = order["order_id"]
            self._open_orders[order_id] = level
            self._next_level += 1
            async_logger.info(
                f"Grid {self.side} #{level} 등록: {order_id} @ {grid_price:.4f}",
                "Grid"
            )
            return order_id
        except Exception as e:
            async_logger.error(f"Grid 주문 등록 실패: {e}", "Grid")
            return None

    async def on_filled(self, order_id: str) -> Optional[int]:
        """체결 콜백 — 체결된 레벨 번호 반환"""
        level = self._open_orders.pop(order_id, None)
        if level is not None:
            async_logger.info(
                f"Grid {self.side} #{level} 체결: {order_id}", "Grid"
            )
        return level

    async def cancel_all(self) -> int:
        """미체결 그리드 주문 전부 취소"""
        if self.paper_mode:
            count = len(self._open_orders)
            self._open_orders.clear()
            return count

        count = 0
        for order_id in list(self._open_orders.keys()):
            if await self._rest.cancel_order(order_id, self.symbol):
                self._open_orders.pop(order_id, None)
                count += 1
        return count

    def reset(self) -> None:
        """바스켓 리셋 시 초기화"""
        self._open_orders.clear()
        self._next_level = 1

    @property
    def open_order_count(self) -> int:
        return len(self._open_orders)

    def is_grid_order(self, order_id: str) -> bool:
        return order_id in self._open_orders
