"""
백테스트 엔진
과거 OHLCV 데이터를 시간순으로 재생 → 전략 로직 실행 → 성과 측정
"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone
from typing import Dict, Any, List, Optional, Callable

from core.data import database as db
from core.data.historical import fetch_and_save, resample_candles, NATIVE_INTERVALS
from backtest.metrics import calc_metrics
from logger import async_logger


class BacktestEngine:
    def __init__(self, config: Dict[str, Any]):
        self.config = config
        self.symbol: str = config["symbol"]
        self.direction_tf: str = config.get("direction_tf", "15m")
        self.investment: float = float(config.get("investment_usdt", 100.0))

        # 결과 저장
        self._baskets: List[Dict] = []
        self._orders: List[Dict] = []
        self._progress_cb: Optional[Callable[[int, int], None]] = None

    def on_progress(self, cb: Callable[[int, int], None]) -> None:
        """진행률 콜백 등록 (current, total)"""
        self._progress_cb = cb

    async def run(
        self,
        start_dt: datetime,
        end_dt: datetime,
        rest=None,
    ) -> Dict[str, Any]:
        """
        백테스트 실행
        start_dt, end_dt: timezone-aware UTC datetime
        """
        async_logger.info(
            f"백테스트 시작: {self.symbol} {self.direction_tf} "
            f"{start_dt.date()} ~ {end_dt.date()}",
            "Backtest"
        )

        # 과거 데이터 로드
        candles = await self._load_candles(start_dt, end_dt, rest)
        if not candles:
            async_logger.warning("백테스트 데이터 없음", "Backtest")
            return {}

        # 전략 시뮬레이션
        await self._simulate(candles)

        # 성과 지표 계산
        result = calc_metrics(self._baskets, self.investment)
        async_logger.info(
            f"백테스트 완료: 바스켓={result.get('total_baskets',0)} "
            f"순수익={result.get('total_net_pnl',0):.2f} USDT "
            f"ROI={result.get('roi_pct',0):.2f}%",
            "Backtest"
        )
        return result

    async def _load_candles(self, start_dt: datetime, end_dt: datetime,
                            rest=None) -> List[Dict]:
        interval = self.direction_tf
        start_ms = int(start_dt.timestamp() * 1000)
        end_ms = int(end_dt.timestamp() * 1000)

        if interval in NATIVE_INTERVALS:
            # DB에서 직접 조회
            candles = await db.fetch_candles(self.symbol, interval, start_ms, end_ms)
            if not candles and rest:
                # DB에 없으면 수집
                await fetch_and_save(rest, self.symbol, interval, start_dt, end_dt)
                candles = await db.fetch_candles(self.symbol, interval, start_ms, end_ms)
        else:
            # 커스텀 interval: 1m 봉에서 재집계
            candles = await resample_candles(self.symbol, "1m", interval,
                                             start_ms, end_ms)
        return candles

    async def _simulate(self, candles: List[Dict]) -> None:
        """봉 단위 시뮬레이션"""
        total = len(candles)

        # 모의 포지션 상태
        long_qty = 0.0
        long_avg = 0.0
        short_qty = 0.0
        short_avg = 0.0
        long_entries = 0
        short_entries = 0

        # 현재 바스켓
        basket_start = int(time.time() * 1000)
        basket_id = 0
        basket_pnl = 0.0
        basket_fee = 0.0
        basket_maker_fee = 0.0
        basket_taker_fee = 0.0
        b_long_entries = 0
        b_short_entries = 0

        grid_cfg = self.config.get("grid", {})
        initial_lot = float(grid_cfg.get("initial_lot", 0.01))
        lot_mult = float(grid_cfg.get("lot_multiplier", 1.2))
        interval_pct = float(grid_cfg.get("base_interval", 0.06))
        basket_tp = float(grid_cfg.get("basket_tp", 0.05))
        leverage = int(self.config.get("leverage", 10))
        maker_rate = 0.0002
        taker_rate = 0.0006

        def get_lot(n: int) -> float:
            return initial_lot * (lot_mult ** (n - 1))

        def get_interval(n: int) -> float:
            expand_start = int(grid_cfg.get("expand_start", 6))
            expand_ratio = float(grid_cfg.get("expand_ratio", 1.1))
            if n < expand_start:
                return interval_pct
            return interval_pct * (expand_ratio ** (n - expand_start + 1))

        def unrealized_loss_pct(side: str, price: float) -> float:
            if side == "long" and long_qty > 0 and long_avg > 0:
                margin = long_qty * long_avg / leverage
                pnl = (price - long_avg) * long_qty
                return max(0.0, -pnl / margin) if margin > 0 else 0.0
            elif side == "short" and short_qty > 0 and short_avg > 0:
                margin = short_qty * short_avg / leverage
                pnl = (short_avg - price) * short_qty
                return max(0.0, -pnl / margin) if margin > 0 else 0.0
            return 0.0

        def calc_basket_pnl(price: float) -> float:
            lp = (price - long_avg) * long_qty if long_qty > 0 else 0.0
            sp = (short_avg - price) * short_qty if short_qty > 0 else 0.0
            return lp + sp

        def open_position(side: str, qty: float, price: float, is_maker: bool):
            nonlocal long_qty, long_avg, short_qty, short_avg
            nonlocal long_entries, short_entries
            nonlocal basket_fee, basket_maker_fee, basket_taker_fee
            nonlocal b_long_entries, b_short_entries

            fee = qty * price * (maker_rate if is_maker else taker_rate)
            basket_fee += fee
            if is_maker:
                basket_maker_fee += fee
            else:
                basket_taker_fee += fee

            if side == "long":
                total_val = long_avg * long_qty + price * qty
                long_qty += qty
                long_avg = total_val / long_qty if long_qty > 0 else 0
                long_entries += 1
                b_long_entries += 1
            else:
                total_val = short_avg * short_qty + price * qty
                short_qty += qty
                short_avg = total_val / short_qty if short_qty > 0 else 0
                short_entries += 1
                b_short_entries += 1

        def close_all(close_price: float):
            nonlocal long_qty, long_avg, short_qty, short_avg
            nonlocal long_entries, short_entries, basket_fee
            nonlocal basket_pnl, basket_maker_fee, basket_taker_fee

            lp = (close_price - long_avg) * long_qty if long_qty > 0 else 0.0
            sp = (short_avg - close_price) * short_qty if short_qty > 0 else 0.0
            realized = lp + sp

            fee = (long_qty * close_price + short_qty * close_price) * taker_rate
            basket_fee += fee
            basket_taker_fee += fee
            basket_pnl = realized
            long_qty = long_avg = short_qty = short_avg = 0.0
            long_entries = short_entries = 0
            return realized

        # 최초 진입
        first_price = candles[0]["close"]
        open_position("long", initial_lot, first_price, True)
        open_position("short", initial_lot, first_price, True)
        basket_start = candles[0]["ts"]

        for i, candle in enumerate(candles):
            if self._progress_cb:
                self._progress_cb(i, total)

            price = candle["close"]
            ts = candle["ts"]

            # 추가 진입 체크
            max_entries = int(grid_cfg.get("max_entries_per_side", 99))
            if long_entries < max_entries:
                threshold = get_interval(long_entries + 1)
                if unrealized_loss_pct("long", price) >= threshold:
                    lot = get_lot(long_entries + 1)
                    open_position("long", lot, price, True)

            if short_entries < max_entries:
                threshold = get_interval(short_entries + 1)
                if unrealized_loss_pct("short", price) >= threshold:
                    lot = get_lot(short_entries + 1)
                    open_position("short", lot, price, True)

            # 익절 체크
            bp = calc_basket_pnl(price)
            ref = self.investment
            if ref > 0 and bp / ref >= basket_tp:
                realized = close_all(price)
                self._baskets.append({
                    "result": "tp",
                    "start_at": basket_start,
                    "end_at": ts,
                    "realized_pnl": realized,
                    "total_fee": basket_fee,
                    "maker_fee": basket_maker_fee,
                    "taker_fee": basket_taker_fee,
                    "net_pnl": realized - basket_fee,
                    "long_entries": b_long_entries,
                    "short_entries": b_short_entries,
                })
                # 새 사이클
                basket_start = ts
                basket_fee = basket_maker_fee = basket_taker_fee = 0.0
                b_long_entries = b_short_entries = 0
                next_price = candle["close"]
                open_position("long", initial_lot, next_price, True)
                open_position("short", initial_lot, next_price, True)

            await asyncio.sleep(0)  # 이벤트 루프 양보
