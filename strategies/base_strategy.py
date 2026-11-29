"""
전략 플러그인 추상 기반 클래스
모든 전략은 이 클래스를 상속해야 함
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Dict, Any, List


class BaseStrategy(ABC):
    """
    전략 인터페이스
    - on_ticker: 200ms 가격 업데이트마다 호출
    - on_kline: 봉 완성마다 호출
    - on_order_filled: 주문 체결마다 호출
    """

    def __init__(self, config: Dict[str, Any]):
        self.config = config
        self.name: str = "base"
        self.is_active: bool = False

    @abstractmethod
    async def start(self) -> None:
        """전략 초기화 및 최초 진입"""
        ...

    @abstractmethod
    async def stop(self) -> None:
        """전략 중지 및 정리"""
        ...

    @abstractmethod
    async def on_ticker(self, price: float, ts: int) -> None:
        """실시간 가격 업데이트 (200ms)"""
        ...

    @abstractmethod
    async def on_kline(self, interval: str, candles: List[Dict]) -> None:
        """봉 완성 이벤트"""
        ...

    @abstractmethod
    async def on_order_filled(self, order: Dict[str, Any]) -> None:
        """주문 체결 이벤트"""
        ...

    async def on_pause(self) -> None:
        """일시 정지 처리 (선택 구현)"""
        pass

    async def on_resume(self) -> None:
        """재개 처리 (선택 구현)"""
        pass
