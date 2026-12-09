"""시세·주문 웹소켓의 재연결 대기와 무응답 판단."""
from __future__ import annotations

import time

from core.exchange.bitget_ws import BitgetWS, reconnect_delay


def test_reconnect_delay_steps_then_caps_at_thirty_seconds() -> None:
    assert [reconnect_delay(i) for i in range(6)] == [1.0, 2.0, 5.0, 10.0, 30.0, 30.0]


def test_stale_market_asks_for_rest_and_resync_is_one_shot() -> None:
    ws = BitgetWS("k", "s", "p", demo=True)
    ws.stale_sec = 60.0
    assert ws.market_needs_rest() is False
    ws._market_seen = True
    ws._last_market_mono = time.monotonic() - 61.0
    assert ws.market_needs_rest() is True
    ws._public_down = True
    ws._last_market_mono = time.monotonic()
    assert ws.market_needs_rest() is True
    assert ws.take_resync() is False
    ws._resync = True
    assert ws.take_resync() is True
    assert ws.take_resync() is False


def test_recovered_channel_marks_resync_once() -> None:
    ws = BitgetWS("k", "s", "p", demo=True)
    ws._note_rx("ticker", "Ticker", market=True)
    assert ws._resync is False
    ws._down["ticker"] = True
    ws._public_down = True
    ws._note_rx("ticker", "Ticker", market=True)
    assert ws._public_down is False
    assert ws._resync is True
    assert ws._down["ticker"] is False
