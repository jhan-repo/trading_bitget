"""
전략 플러그인 로더 및 실행 관리자
strategy_01, strategy_02 … 격리 실행
"""
from __future__ import annotations

import importlib
from typing import Dict, Any, Optional, List

from strategies.base_strategy import BaseStrategy
from logger import async_logger


class StrategyManager:
    def __init__(self):
        self._strategy: Optional[BaseStrategy] = None
        self._strategy_name: str = ""

    def load(self, strategy_name: str, config: Dict[str, Any]) -> BaseStrategy:
        """
        전략 이름으로 동적 로드
        strategy_name: 'strategy_01' → strategies/strategy_01_grid_martingale/
        """
        module_map = {
            "strategy_01": "strategies.strategy_01_grid_martingale",
        }
        module_path = module_map.get(strategy_name)
        if not module_path:
            raise ValueError(f"알 수 없는 전략: {strategy_name}")

        module = importlib.import_module(module_path)
        strategy_cls = getattr(module, "GridMartingaleStrategy")
        self._strategy = strategy_cls(config)
        self._strategy_name = strategy_name
        async_logger.info(f"전략 로드: {strategy_name}", "StrategyManager")
        return self._strategy

    @property
    def strategy(self) -> Optional[BaseStrategy]:
        return self._strategy

    @property
    def strategy_name(self) -> str:
        return self._strategy_name

    async def start(self) -> None:
        if self._strategy:
            await self._strategy.start()

    async def stop(self) -> None:
        if self._strategy:
            await self._strategy.stop()

    async def on_ticker(self, price: float, ts: int) -> None:
        if self._strategy and self._strategy.is_active:
            await self._strategy.on_ticker(price, ts)

    async def on_kline(self, interval: str, candles: list) -> None:
        if self._strategy and self._strategy.is_active:
            await self._strategy.on_kline(interval, candles)

    async def on_order_filled(self, order: Dict[str, Any]) -> None:
        if self._strategy and self._strategy.is_active:
            await self._strategy.on_order_filled(order)
