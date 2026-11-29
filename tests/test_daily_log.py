"""날짜별 로그 파일 + 보관기간 초과 자동 삭제 테스트"""
from __future__ import annotations

import logging
import os
import time
from datetime import date, timedelta
from pathlib import Path

from logger import daily_file
from logger.daily_file import (
    DailyFileHandler,
    cleanup_old_logs,
    dated_path,
    prepare_dated_file,
)


def _touch(p: Path) -> Path:
    p.write_text("x", encoding="utf-8")
    return p


def test_dated_path():
    p = dated_path("logs/trading_demo.log", date(2026, 11, 29))
    assert p == Path("logs/trading_demo_2026-11-29.log")


def test_cleanup_removes_only_older_than_retention(tmp_path: Path):
    base = tmp_path / "trading_demo.log"
    today = date(2026, 11, 29)
    old = _touch(dated_path(base, today - timedelta(days=91)))
    edge = _touch(dated_path(base, today - timedelta(days=90)))   # 정확히 90일 → 보관
    new = _touch(dated_path(base, today))
    other = _touch(tmp_path / "streamlit_demo_2020-01-01.log")    # 다른 로그는 건드리지 않음
    note = _touch(tmp_path / "notes.txt")

    removed = cleanup_old_logs(base, 90, today)

    assert removed == [old]
    assert not old.exists()
    assert edge.exists() and new.exists() and other.exists() and note.exists()


def test_cleanup_legacy_undated_file_by_mtime(tmp_path: Path):
    base = tmp_path / "trading_demo.log"
    legacy = _touch(base)
    old_ts = time.time() - 100 * 86400
    os.utime(legacy, (old_ts, old_ts))

    cleanup_old_logs(base, 90)
    assert not legacy.exists()


def test_cleanup_disabled_when_retention_zero(tmp_path: Path):
    base = tmp_path / "trading_demo.log"
    old = _touch(dated_path(base, date(2000, 1, 1)))
    assert cleanup_old_logs(base, 0) == []
    assert old.exists()


def test_prepare_dated_file_cleans_and_returns_today(tmp_path: Path):
    base = tmp_path / "streamlit_demo.log"
    old = _touch(dated_path(base, date.today() - timedelta(days=200)))
    path = prepare_dated_file(base, 90)
    assert path == dated_path(base)
    assert not old.exists()


def test_handler_writes_dated_file_and_rolls_over(tmp_path: Path, monkeypatch):
    base = tmp_path / "logs" / "trading_demo.log"
    day1 = date(2026, 11, 29)
    day2 = date(2026, 11, 30)

    class _FakeDate(date):
        current = day1

        @classmethod
        def today(cls):
            return cls.current

    monkeypatch.setattr(daily_file, "date", _FakeDate)

    handler = DailyFileHandler(base, retention_days=90)
    lg = logging.getLogger("test_daily_log")
    lg.setLevel(logging.INFO)
    lg.propagate = False
    lg.addHandler(handler)
    try:
        lg.info("first day")
        _FakeDate.current = day2
        lg.info("second day")
    finally:
        lg.removeHandler(handler)
        handler.close()

    f1 = tmp_path / "logs" / "trading_demo_2026-11-29.log"
    f2 = tmp_path / "logs" / "trading_demo_2026-11-30.log"
    assert "first day" in f1.read_text(encoding="utf-8")
    assert "second day" not in f1.read_text(encoding="utf-8")
    assert "second day" in f2.read_text(encoding="utf-8")
