"""
과거 OHLCV 데이터 수집 및 저장
Bitget REST API → SQLite candles 테이블
"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone
from typing import List, Dict, Optional

from core.exchange.bitget_rest import BitgetRest
from core.data import database as db
from logger import async_logger

# Bitget 네이티브 지원 타임프레임 (REST)
NATIVE_INTERVALS = {
    "1m", "3m", "5m", "15m", "30m", "1H", "4H", "6H", "12H", "1D"
}
# TradFi(rtoken)에서 지원하는 타임프레임
TRADFI_INTERVALS = {"1m", "5m", "15m", "1H", "4H", "1D"}


def _tf_to_ms(interval: str) -> int:
    """타임프레임 문자열 → 밀리초"""
    unit = interval[-1].upper()
    val = int(interval[:-1])
    multipliers = {"M": 60_000, "H": 3_600_000, "D": 86_400_000}
    return val * multipliers.get(unit, 60_000)


async def fetch_and_save(
    rest: BitgetRest,
    symbol: str,
    interval: str,
    start_dt: datetime,
    end_dt: Optional[datetime] = None,
    batch_size: int = 200,
) -> int:
    """
    과거 OHLCV 수집 → DB 저장
    start_dt, end_dt: timezone-aware datetime (UTC)
    반환: 저장된 봉 수
    """
    if interval not in NATIVE_INTERVALS:
        async_logger.warning(
            f"{interval}은 Bitget REST 미지원. 소단위 봉에서 재집계가 필요합니다.",
            "historical"
        )
        return 0

    end_dt = end_dt or datetime.now(timezone.utc)
    since_ms = int(start_dt.timestamp() * 1000)
    end_ms = int(end_dt.timestamp() * 1000)
    tf_ms = _tf_to_ms(interval)

    total_saved = 0
    current_since = since_ms

    async_logger.info(
        f"과거 데이터 수집 시작: {symbol} {interval} "
        f"{start_dt.strftime('%Y-%m-%d')} ~ {end_dt.strftime('%Y-%m-%d')}",
        "historical"
    )

    while current_since < end_ms:
        try:
            raw = await rest.fetch_ohlcv(symbol, interval, since=current_since,
                                         limit=batch_size)
            if not raw:
                break

            rows = [
                {
                    "ts": int(r[0]),
                    "open": float(r[1]),
                    "high": float(r[2]),
                    "low": float(r[3]),
                    "close": float(r[4]),
                    "volume": float(r[5]),
                    "turnover": 0.0,
                }
                for r in raw
                if int(r[0]) <= end_ms
            ]

            if not rows:
                break

            saved = await db.insert_candles(symbol, interval, rows)
            total_saved += saved

            last_ts = rows[-1]["ts"]
            if last_ts >= end_ms:
                break
            current_since = last_ts + tf_ms

            # API 레이트 제한 방지
            await asyncio.sleep(0.3)

        except Exception as e:
            async_logger.error(f"OHLCV 수집 오류: {e}", "historical")
            await asyncio.sleep(2)
            break

    async_logger.info(f"수집 완료: {total_saved}개 저장", "historical")
    return total_saved


async def resample_candles(
    symbol: str,
    source_interval: str,
    target_interval: str,
    start_ts: int,
    end_ts: int,
) -> List[Dict]:
    """
    소단위 봉에서 커스텀 interval 재집계
    예: 1m → 10m (10개씩 묶기)
    """
    source_ms = _tf_to_ms(source_interval)
    target_ms = _tf_to_ms(target_interval)
    n = max(1, target_ms // source_ms)

    rows = await db.fetch_candles(symbol, source_interval, start_ts, end_ts)
    if not rows:
        return []

    result = []
    for i in range(0, len(rows), n):
        chunk = rows[i:i + n]
        if not chunk:
            continue
        result.append({
            "ts": chunk[0]["ts"],
            "open": chunk[0]["open"],
            "high": max(c["high"] for c in chunk),
            "low": min(c["low"] for c in chunk),
            "close": chunk[-1]["close"],
            "volume": sum(c["volume"] for c in chunk),
        })
    return result


def get_available_range(symbol: str, interval: str) -> Dict:
    """DB에서 해당 종목/interval의 데이터 범위 확인 (동기용 wrapper)"""
    return {"symbol": symbol, "interval": interval}
