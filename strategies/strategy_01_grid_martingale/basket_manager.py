"""
바스켓 익절/손절 관리자
바스켓 = 한 사이클의 롱·숏 그리드 묶음
"""
from __future__ import annotations

import time
from typing import Optional

from core.data import database as db
from logger import async_logger


class BasketManager:
    def __init__(self, symbol: str, basket_tp: float = 0.05,
                 basket_sl: float = 0.0):
        self.symbol = symbol
        self.basket_tp = basket_tp    # 익절 목표 (합산 수익률)
        self.basket_sl = basket_sl    # 바스켓 손절 (0=비활성)

        self.basket_id: int = 0
        self.start_at: int = 0
        self.long_entries: int = 0
        self.short_entries: int = 0
        self.realized_pnl: float = 0.0
        self.total_fee: float = 0.0
        self.maker_fee: float = 0.0
        self.taker_fee: float = 0.0
        self._investment: float = 0.0  # 익절 기준 참조 금액

    async def open(self, investment: float = 100.0) -> int:
        self.start_at = int(time.time() * 1000)
        self._investment = investment
        self.long_entries = 0
        self.short_entries = 0
        self.realized_pnl = 0.0
        self.total_fee = 0.0
        self.maker_fee = 0.0
        self.taker_fee = 0.0

        self.basket_id = await db.open_basket(self.symbol, self.start_at)
        async_logger.info(
            f"[{self.symbol}] 바스켓 #{self.basket_id} 시작", "BasketManager"
        )
        return self.basket_id

    async def close(self, result: str) -> None:
        """result: 'tp' / 'sl' / 'manual'"""
        end_at = int(time.time() * 1000)
        await db.close_basket(
            basket_id=self.basket_id,
            result=result,
            end_at=end_at,
            realized_pnl=self.realized_pnl,
            total_fee=self.total_fee,
            maker_fee=self.maker_fee,
            taker_fee=self.taker_fee,
            long_entries=self.long_entries,
            short_entries=self.short_entries,
        )
        duration_min = (end_at - self.start_at) / 60_000
        async_logger.info(
            f"[{self.symbol}] 바스켓 #{self.basket_id} 종료 "
            f"result={result} gross_pnl={self.realized_pnl:.4f} "
            f"fee={self.total_fee:.4f} net_pnl={self.net_pnl:.4f} "
            f"duration={duration_min:.1f}min",
            "BasketManager"
        )

    def record_fill(self, hold_side: str, pnl: float,
                    fee: float, is_maker: bool) -> None:
        self.realized_pnl += pnl
        self.total_fee += fee
        if is_maker:
            self.maker_fee += fee
        else:
            self.taker_fee += fee
        if hold_side == "long":
            self.long_entries += 1
        else:
            self.short_entries += 1

    def record_realized(self, pnl: float, fee: float, is_maker: bool) -> None:
        """부분·전량 청산의 가격 손익과 청산 수수료. 진입 횟수는 올리지 않는다."""
        self.realized_pnl += pnl
        self.total_fee += fee
        if is_maker:
            self.maker_fee += fee
        else:
            self.taker_fee += fee

    def should_take_profit(self, basket_pnl: float) -> bool:
        if self._investment <= 0:
            return False
        return basket_pnl / self._investment >= self.basket_tp

    def should_stop_loss(self, basket_pnl: float) -> bool:
        if self.basket_sl <= 0:
            return False
        if self._investment <= 0:
            return False
        return basket_pnl / self._investment <= -self.basket_sl

    @property
    def net_pnl(self) -> float:
        return self.realized_pnl - self.total_fee

    @property
    def maker_ratio(self) -> float:
        total = self.long_entries + self.short_entries
        return self.maker_fee / self.total_fee if self.total_fee > 0 else 0.0
