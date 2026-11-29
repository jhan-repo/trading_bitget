"""
큐 기반 비동기 로거 — 엔진 주문 루프에 영향을 주지 않음
Queue.put_nowait() 호출만 수행, 실제 I/O는 Worker Task에서 처리
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Optional

from logger.daily_file import DEFAULT_RETENTION_DAYS, DailyFileHandler

_queue: asyncio.Queue = asyncio.Queue(maxsize=500)
_logger = logging.getLogger("trading")


def _setup_file_logger(log_file: str, level: str,
                       retention_days: int = DEFAULT_RETENTION_DAYS) -> None:
    # 날짜별 파일(<stem>_YYYY-MM-DD.log) + 보관기간 초과 파일 자동 삭제
    handler = DailyFileHandler(log_file, retention_days=retention_days)
    handler.setFormatter(
        logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    )
    _logger.addHandler(handler)
    _logger.addHandler(logging.StreamHandler())
    _logger.setLevel(getattr(logging, level.upper(), logging.INFO))


def log(level: str, message: str, module: str = "") -> None:
    """엔진에서 호출 — 큐에만 넣고 즉시 반환 (블로킹 없음)"""
    record = {
        "ts": time.time(),
        "level": level.upper(),
        "module": module,
        "message": message,
    }
    try:
        _queue.put_nowait(record)
    except asyncio.QueueFull:
        pass  # 큐 가득 차도 주문 로직 영향 없음


def debug(msg: str, module: str = "") -> None:
    log("DEBUG", msg, module)


def info(msg: str, module: str = "") -> None:
    log("INFO", msg, module)


def warning(msg: str, module: str = "") -> None:
    log("WARNING", msg, module)


def error(msg: str, module: str = "") -> None:
    log("ERROR", msg, module)


async def worker(log_file: str = "logs/trading.log", level: str = "INFO",
                 db_conn=None,
                 retention_days: int = DEFAULT_RETENTION_DAYS) -> None:
    """
    별도 asyncio Task로 실행되는 로그 Worker
    log_file: 기준 경로 — 실제 파일은 날짜가 붙어 <stem>_YYYY-MM-DD.log 로 저장
    db_conn: aiosqlite connection (None이면 DB 저장 생략)
    retention_days: 이 일수가 지난 날짜별 로그 자동 삭제 (0 이하 = 무기한)
    """
    _setup_file_logger(log_file, level, retention_days)
    _logger.info("Logger worker started")

    while True:
        try:
            record = await asyncio.wait_for(_queue.get(), timeout=1.0)
        except asyncio.TimeoutError:
            continue

        level_val = record["level"]
        msg = record["message"]
        mod = record.get("module", "")
        ts = record["ts"]

        # 파일 로그
        log_method = getattr(_logger, level_val.lower(), _logger.info)
        log_method(f"[{mod}] {msg}" if mod else msg)

        # DB 로그 (선택)
        if db_conn is not None:
            try:
                await db_conn.execute(
                    "INSERT INTO app_logs (ts, level, module, message) VALUES (?,?,?,?)",
                    (int(ts * 1000), level_val, mod, msg),
                )
                await db_conn.commit()
            except Exception:
                pass

        _queue.task_done()
