"""저장된 봉 구간 안내"""
from backtest.engine import assess_coverage

DAY = 86_400_000


def _span(symbol="TQQQ", interval="15m", start=10 * DAY, end=20 * DAY, count=100):
    return {
        "symbol": symbol,
        "interval": interval,
        "min_ts": start,
        "max_ts": end,
        "count": count,
    }


def test_no_stored_candles():
    notice = assess_coverage("TQQQ", "15m", 0, DAY, [])
    assert notice["can_run"] is False
    assert "없습니다" in notice["message"]


def test_symbol_missing_lists_what_exists():
    notice = assess_coverage("TQQQ", "15m", 0, DAY, [_span(symbol="BTC", interval="1H")])
    assert notice["can_run"] is False
    assert "TQQQ 15m" in notice["message"]
    assert "BTC 1H" in notice["message"]


def test_requested_range_outside_stored_span():
    notice = assess_coverage("TQQQ", "15m", 30 * DAY, 40 * DAY, [_span()])
    assert notice["can_run"] is False
    assert "봉이 없습니다" in notice["message"]


def test_partial_overlap_still_runs():
    notice = assess_coverage("TQQQ", "15m", 0, 15 * DAY, [_span()])
    assert notice["can_run"] is True
    assert "겹치는 봉만" in notice["message"]


def test_full_cover_has_no_extra_message():
    notice = assess_coverage("TQQQ", "15m", 12 * DAY, 18 * DAY, [_span()])
    assert notice["can_run"] is True
    assert notice["message"] == ""
