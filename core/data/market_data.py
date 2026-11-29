"""
실시간 시장 데이터 관리자
WebSocket ticker/kline 데이터를 받아 SharedState 갱신
"""
from __future__ import annotations

import time
from collections import deque
from typing import Dict, Any, List, Deque

from ui import state as shared


# 최근 봉 데이터 보관 (interval → deque)
_candle_store: Dict[str, Deque[Dict]] = {}
_MAX_CANDLES = 200


def on_ticker(data: Dict[str, Any]) -> None:
    """ticker 콜백 — 200ms마다 호출 (동기 래퍼, asyncio 콜백에서 호출)"""
    shared.update_state(
        last_price=data.get("last_price", 0.0),
        mark_price=data.get("mark_price", 0.0),
        bid_price=data.get("bid", 0.0),
        ask_price=data.get("ask", 0.0),
        funding_rate=data.get("funding_rate", 0.0),
    )


def on_kline(interval: str, candles: List[Dict]) -> None:
    """kline 콜백 — 봉 완성 시 호출"""
    if interval not in _candle_store:
        _candle_store[interval] = deque(maxlen=_MAX_CANDLES)

    for c in candles:
        store = _candle_store[interval]
        # 이미 같은 ts가 있으면 업데이트 (진행 중인 봉 갱신)
        if store and store[-1]["ts"] == c["ts"]:
            store[-1] = c
        else:
            store.append(c)


def get_candles(interval: str, limit: int = 100) -> List[Dict]:
    """최근 N개 봉 반환"""
    store = _candle_store.get(interval, deque())
    result = list(store)
    return result[-limit:] if len(result) > limit else result


def get_latest_candle(interval: str) -> Dict | None:
    store = _candle_store.get(interval)
    if not store:
        return None
    return store[-1]


def get_last_price() -> float:
    return shared.get_state().last_price
