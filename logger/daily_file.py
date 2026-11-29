"""
날짜별 로그 파일 + 보관기간 초과 자동 삭제

  logs/trading_demo.log  →  logs/trading_demo_2026-11-29.log
                            logs/trading_demo_2026-11-30.log  (자정에 자동 전환)

- 자정이 지나면 새 날짜 파일로 자동 전환 (프로세스 재시작 불필요)
- 시작 시 + 날짜 전환 시 `retention_days` 일이 지난 파일을 삭제
- 삭제 대상은 같은 이름 규칙(<stem>_YYYY-MM-DD<suffix>)의 파일만 — 다른 파일은 건드리지 않음
"""
from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

DEFAULT_RETENTION_DAYS = 90


def dated_path(base: str | Path, day: Optional[date] = None) -> Path:
    """logs/trading_demo.log → logs/trading_demo_2026-11-29.log"""
    p = Path(base)
    d = (day or date.today()).isoformat()
    return p.with_name(f"{p.stem}_{d}{p.suffix}")


def cleanup_old_logs(
    base: str | Path,
    retention_days: int = DEFAULT_RETENTION_DAYS,
    today: Optional[date] = None,
) -> list[Path]:
    """
    보관기간(retention_days)이 지난 날짜별 로그 삭제. 삭제한 파일 목록 반환.
    retention_days <= 0 이면 삭제하지 않음(무기한 보관).

    - `<stem>_YYYY-MM-DD<suffix>` : 파일명의 날짜 기준
    - `<stem><suffix>` (날짜 도입 이전 단일 파일) : 수정 시각 기준
    """
    if retention_days <= 0:
        return []

    p = Path(base)
    if not p.parent.is_dir():
        return []

    cutoff = (today or date.today()) - timedelta(days=retention_days)
    pattern = re.compile(
        rf"^{re.escape(p.stem)}_(\d{{4}}-\d{{2}}-\d{{2}}){re.escape(p.suffix)}$"
    )
    removed: list[Path] = []

    for f in p.parent.iterdir():
        if not f.is_file():
            continue
        try:
            m = pattern.match(f.name)
            if m:
                file_day = datetime.strptime(m.group(1), "%Y-%m-%d").date()
            elif f.name == p.name:
                file_day = date.fromtimestamp(f.stat().st_mtime)
            else:
                continue
            if file_day < cutoff:
                f.unlink()
                removed.append(f)
        except (ValueError, OSError):
            continue  # 사용 중이거나 잘못된 파일명 — 건너뜀
    return removed


class DailyFileHandler(logging.FileHandler):
    """날짜가 바뀌면 자동으로 새 날짜 파일로 전환하는 FileHandler"""

    def __init__(
        self,
        base_file: str | Path,
        retention_days: int = DEFAULT_RETENTION_DAYS,
        encoding: str = "utf-8",
    ) -> None:
        self._base_file = Path(base_file)
        self._retention_days = int(retention_days)
        self._day = date.today()
        self._base_file.parent.mkdir(parents=True, exist_ok=True)
        cleanup_old_logs(self._base_file, self._retention_days, self._day)
        super().__init__(dated_path(self._base_file, self._day), encoding=encoding)

    def _rollover_if_needed(self) -> None:
        today = date.today()
        if today == self._day:
            return
        self._day = today
        if self.stream:
            self.stream.close()
            self.stream = None  # type: ignore[assignment]
        self.baseFilename = str(dated_path(self._base_file, today).resolve())
        self.stream = self._open()
        cleanup_old_logs(self._base_file, self._retention_days, today)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self._rollover_if_needed()
        except Exception:
            self.handleError(record)
        super().emit(record)


def prepare_dated_file(
    base: str | Path,
    retention_days: int = DEFAULT_RETENTION_DAYS,
) -> Path:
    """
    외부 프로세스(Streamlit 등)가 stdout 을 직접 쓰는 로그용 —
    오늘 날짜 파일 경로를 돌려주고 오래된 파일을 정리한다 (append 로 열 것).
    """
    Path(base).parent.mkdir(parents=True, exist_ok=True)
    cleanup_old_logs(base, retention_days)
    return dated_path(base)


__all__ = [
    "DEFAULT_RETENTION_DAYS",
    "DailyFileHandler",
    "cleanup_old_logs",
    "dated_path",
    "prepare_dated_file",
]
