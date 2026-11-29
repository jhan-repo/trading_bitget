"""
그리드 + 마틴게일 양매매 핵심 로직
P&L 기준 그리드 — docs/strategy_01.md 참조
"""
from __future__ import annotations

import asyncio
import time
from typing import Dict, Any, List, Optional

from strategies.base_strategy import BaseStrategy
from strategies.strategy_01_grid_martingale.basket_manager import BasketManager
from strategies.strategy_01_grid_martingale.trend_detector import (
    TrendDetector, TrendState, ReverseStage
)
from strategies.strategy_01_grid_martingale.config_defaults import get_defaults
from core.order.order_manager import OrderManager
from core.order.limit_order_grid import LimitOrderGrid
from core.order.position_tracker import PositionTracker
from core.risk.risk_manager import RiskManager
from core.data.market_data import get_candles
from logger import async_logger
from ui import state as shared


class GridMartingaleStrategy(BaseStrategy):
    name = "strategy_01"

    def __init__(self, config: Dict[str, Any]):
        super().__init__(config)

        # 설정 로드
        defaults = get_defaults(
            config.get("symbol", ""),
            config.get("instrument_type", "auto")
        )
        g = config.get("grid", {})

        self.symbol: str = config["symbol"]
        self.leverage: int = int(config.get("leverage", 10))
        self.investment: float = float(config.get("investment_usdt", 100.0))
        self.initial_direction: str = config.get("initial_direction", "long")
        self.paper_mode: bool = config.get("paper_mode", True)
        self.direction_tf: str = config.get("direction_tf", "15m")
        self.entry_tf: str = config.get("entry_tf", "1m")

        # 그리드 파라미터
        self.initial_lot: float = g.get("initial_lot") or defaults["initial_lot"]
        self.lot_multiplier: float = g.get("lot_multiplier", defaults["lot_multiplier"])
        self.base_interval: float = g.get("base_interval", defaults["base_interval"])
        self.basket_tp: float = g.get("basket_tp", defaults["basket_tp"])
        self.max_entries: int = g.get("max_entries_per_side", defaults["max_entries_per_side"])
        self.expand_interval: bool = g.get("expand_interval", defaults["expand_interval"])
        self.expand_start: int = g.get("expand_start", defaults["expand_start"])
        self.expand_ratio: float = g.get("expand_ratio", defaults["expand_ratio"])
        self.basket_sl: float = g.get("basket_sl", defaults["basket_sl"])

        # 추세 판단 파라미터
        trend_cfg = config.get("trend", {})
        self.swing_lookback: int = trend_cfg.get("swing_lookback", 5)
        self.confirm_bars: int = trend_cfg.get("confirm_bars", 3)
        self.exposure_drop_count: int = trend_cfg.get("exposure_drop_count", 2)
        self.partial_close_ratio: float = trend_cfg.get("partial_close_ratio", 0.5)

        # 컴포넌트 (start() 에서 주입)
        self._order_mgr: Optional[OrderManager] = None
        self._long_grid: Optional[LimitOrderGrid] = None
        self._short_grid: Optional[LimitOrderGrid] = None
        self._tracker: Optional[PositionTracker] = None
        self._risk: Optional[RiskManager] = None
        self._basket: Optional[BasketManager] = None
        self._trend_detector: Optional[TrendDetector] = None

        self._last_ticker_price: float = 0.0
        self._warn_sent: bool = False       # 25% 경고 한번만

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    async def start(self) -> None:
        from core.exchange.bitget_rest import BitgetRest
        from core.risk.risk_manager import RiskManager

        rest: BitgetRest = self.config["_rest"]

        self._tracker = PositionTracker(
            leverage=self.leverage,
            investment_usdt=self.investment,
            max_loss_pct=self.config.get("risk", {}).get("max_loss_pct", 0.30),
        )
        self._risk = RiskManager(
            max_loss_pct=self.config.get("risk", {}).get("max_loss_pct", 0.30),
            max_reversal_per_day=self.config.get("risk", {}).get("max_reversal_per_day", 3),
            volatility_pause=self.config.get("risk", {}).get("volatility_pause", False),
            volatility_threshold=self.config.get("risk", {}).get("volatility_threshold", 0.05),
        )
        self._basket = BasketManager(
            symbol=self.symbol,
            basket_tp=self.basket_tp,
            basket_sl=self.basket_sl,
            paper_mode=self.paper_mode,
        )
        self._trend_detector = TrendDetector(
            swing_lookback=self.swing_lookback,
            confirm_bars=self.confirm_bars,
            exposure_drop_count=self.exposure_drop_count,
        )

        # 초기 basket 열기
        basket_id = await self._basket.open(self.investment)
        self._tracker.basket_id = basket_id

        self._order_mgr = OrderManager(
            rest=rest,
            symbol=self.symbol,
            paper_mode=self.paper_mode,
            basket_id=basket_id,
        )
        self._long_grid = LimitOrderGrid(
            rest=rest, symbol=self.symbol, side="long",
            leverage=self.leverage, paper_mode=self.paper_mode
        )
        self._short_grid = LimitOrderGrid(
            rest=rest, symbol=self.symbol, side="short",
            leverage=self.leverage, paper_mode=self.paper_mode
        )

        self.is_active = True
        shared.update_state(is_running=True, paper_mode=self.paper_mode,
                            symbol=self.symbol)
        async_logger.info(
            f"[{self.symbol}] 전략 시작 "
            f"paper={self.paper_mode} leverage={self.leverage}x "
            f"lot={self.initial_lot} interval={self.base_interval*100:.1f}%",
            "Strategy01"
        )

        # 최초 양방향 진입
        await self._initial_entry()

    async def stop(self) -> None:
        self.is_active = False
        if self._long_grid:
            await self._long_grid.cancel_all()
        if self._short_grid:
            await self._short_grid.cancel_all()
        shared.update_state(is_running=False)
        async_logger.info(f"[{self.symbol}] 전략 중지", "Strategy01")

    # ── 최초 진입 ─────────────────────────────────────────────────────────────

    async def _initial_entry(self) -> None:
        """롱·숏 동시 최초 진입"""
        price = self._last_ticker_price
        lot = self.initial_lot

        await self._order_mgr.open_long(lot, price if price > 0 else None,
                                        use_maker=True)
        await self._order_mgr.open_short(lot, price if price > 0 else None,
                                         use_maker=True)
        async_logger.info(
            f"[{self.symbol}] 최초 양방향 진입 lot={lot}", "Strategy01"
        )

    # ── 이벤트 핸들러 ────────────────────────────────────────────────────────

    async def on_ticker(self, price: float, ts: int) -> None:
        if not self.is_active or not self._tracker:
            return

        self._last_ticker_price = price
        pnl_data = self._tracker.calculate_pnl(price)
        basket_pnl = pnl_data["basket_pnl"]
        margin_loss = pnl_data["margin_loss_pct"]

        # 변동성 중지 체크
        if self._risk and self._risk.check_volatility(price):
            self._risk.pause("급등락 감지")
            shared.update_state(is_paused=True)
            return

        # 익절 체크
        if self._basket and self._basket.should_take_profit(basket_pnl):
            await self._execute_basket_close("tp")
            return

        # 격리 마진 손실 한도 체크
        if self._risk and self._risk.check_max_loss(margin_loss):
            await self._execute_basket_close("sl")
            return

        # 25% 경고
        if self._risk and self._risk.should_warn_loss(margin_loss) and not self._warn_sent:
            self._warn_sent = True
            from notifier import telegram_notifier
            telegram_notifier.notify_warning(
                f"[{self.symbol}] ⚠️ 마진 손실률 {margin_loss*100:.1f}% 도달 (한도 "
                f"{self._risk.max_loss_pct*100:.0f}%)"
            )

        # 그리드 추가 진입 체크 (P&L 기준)
        await self._check_grid_entry(price)

    async def on_kline(self, interval: str, candles: List[Dict]) -> None:
        if not self.is_active or not candles:
            return

        # 방향판단 TF에서만 추세 전환 감지
        if interval != self.direction_tf:
            return

        last = candles[-1]
        if self._trend_detector:
            self._trend_detector.add_candle(last)

        # 순노출 업데이트 (롱 마진 - 숏 마진)
        st = shared.get_state()
        net_exposure = st.long_margin - st.short_margin
        if self._trend_detector:
            self._trend_detector.update_exposure(net_exposure)
            stage = self._trend_detector.detect()
            await self._handle_trend_stage(stage)

    async def on_order_filled(self, order: Dict[str, Any]) -> None:
        if not self.is_active:
            return

        trade_side = order.get("trade_side", "")
        hold_side = order.get("hold_side", "")
        is_maker = order.get("is_maker", False)

        # 포지션 추적 업데이트
        if self._tracker:
            self._tracker.on_order_filled(order)

        # 바스켓 기록
        if self._basket and trade_side == "open":
            fee = float(order.get("fee", 0))
            self._basket.record_fill(hold_side, 0.0, fee, is_maker)

        # 그리드 체결 처리 → 다음 레벨 등록
        order_id = order.get("order_id", "")
        price = float(order.get("avg_price") or order.get("price") or 0)

        if self._long_grid and self._long_grid.is_grid_order(order_id):
            await self._long_grid.on_filled(order_id)
            # 다음 레벨 그리드 등록
            await self._register_next_grid("long", price)

        if self._short_grid and self._short_grid.is_grid_order(order_id):
            await self._short_grid.on_filled(order_id)
            await self._register_next_grid("short", price)

        # SharedState 업데이트
        from ui.state import append_order
        append_order(order)

        # 텔레그램 알림
        if trade_side == "open":
            from notifier import telegram_notifier
            telegram_notifier.notify_entry(order, shared.get_state())

    # ── 그리드 로직 ───────────────────────────────────────────────────────────

    def _get_interval_pct(self, entry_no: int) -> float:
        """N회차 추가 진입 간격 계산"""
        if not self.expand_interval or entry_no < self.expand_start:
            return self.base_interval
        excess = entry_no - self.expand_start + 1
        return self.base_interval * (self.expand_ratio ** excess)

    def _get_lot(self, entry_no: int) -> float:
        """N회차 마틴게일 랏 계산"""
        return self.initial_lot * (self.lot_multiplier ** (entry_no - 1))

    async def _check_grid_entry(self, price: float) -> None:
        """P&L 기준 추가 진입 여부 체크"""
        if not self._tracker:
            return
        st = shared.get_state()

        # 롱 추가 진입 체크
        if st.long_entries < self.max_entries:
            loss_pct = self._tracker.get_unrealized_loss_pct("long", price)
            threshold = self._get_interval_pct(st.long_entries + 1)
            if loss_pct >= threshold:
                entry_no = st.long_entries + 1
                lot = self._get_lot(entry_no)
                next_price = self._long_grid.calc_grid_price(
                    st.long_avg_price, threshold
                ) if self._long_grid and st.long_avg_price > 0 else None
                await self._order_mgr.open_long(lot, next_price, use_maker=True)

        # 숏 추가 진입 체크
        if st.short_entries < self.max_entries:
            loss_pct = self._tracker.get_unrealized_loss_pct("short", price)
            threshold = self._get_interval_pct(st.short_entries + 1)
            if loss_pct >= threshold:
                entry_no = st.short_entries + 1
                lot = self._get_lot(entry_no)
                next_price = self._short_grid.calc_grid_price(
                    st.short_avg_price, threshold
                ) if self._short_grid and st.short_avg_price > 0 else None
                await self._order_mgr.open_short(lot, next_price, use_maker=True)

    async def _register_next_grid(self, side: str, avg_price: float) -> None:
        """체결 후 다음 그리드 레벨 지정가 사전 등록"""
        st = shared.get_state()
        if side == "long":
            entry_no = st.long_entries + 1
            grid = self._long_grid
        else:
            entry_no = st.short_entries + 1
            grid = self._short_grid

        if grid and entry_no <= self.max_entries:
            interval = self._get_interval_pct(entry_no)
            lot = self._get_lot(entry_no)
            await grid.register_next(avg_price, lot, interval)

    # ── 추세 전환 대응 ────────────────────────────────────────────────────────

    async def _handle_trend_stage(self, stage: ReverseStage) -> None:
        st = shared.get_state()

        if stage == ReverseStage.WARNING:
            # 1단계: 불리한 방향 추가 진입 중지 (그리드 취소)
            async_logger.info("추세 전환 1단계(경고): 추가 진입 그리드 취소", "Strategy01")
            if self._trend_detector and self._trend_detector.trend == TrendState.BULLISH:
                if self._long_grid:
                    await self._long_grid.cancel_all()
            else:
                if self._short_grid:
                    await self._short_grid.cancel_all()

        elif stage == ReverseStage.CONFIRMED:
            # 2단계: 불리한 방향 50% 정리
            ratio = self.partial_close_ratio
            async_logger.info(
                f"추세 전환 2단계(확인): {ratio*100:.0f}% 정리", "Strategy01"
            )
            trend = self._trend_detector.trend if self._trend_detector else TrendState.NEUTRAL
            if trend == TrendState.BULLISH and st.long_qty > 0:
                close_qty = round(st.long_qty * ratio, 4)
                await self._order_mgr.close_long(close_qty, use_maker=False)
            elif trend == TrendState.BEARISH and st.short_qty > 0:
                close_qty = round(st.short_qty * ratio, 4)
                await self._order_mgr.close_short(close_qty, use_maker=False)

        elif stage == ReverseStage.FINAL:
            # 3단계: 나머지 전부 정리 → 방향 전환
            async_logger.info("추세 전환 3단계(확정): 전체 정리 후 방향 전환", "Strategy01")
            await self._execute_basket_close("manual")
            # 리버스 카운터 증가
            if self._risk:
                self._risk.record_reversal()
                if self._risk.check_reversal_limit():
                    async_logger.warning("일일 최대 방향전환 횟수 초과. 신규 진입 중단.", "Strategy01")
                    return
            # 새 사이클 시작
            if self._trend_detector:
                self._trend_detector.reset()
            await asyncio.sleep(1)
            await self._start_new_cycle()

    async def _execute_basket_close(self, result: str) -> None:
        """바스켓 전체 청산"""
        st = shared.get_state()
        if self._long_grid:
            await self._long_grid.cancel_all()
        if self._short_grid:
            await self._short_grid.cancel_all()

        close_result = await self._order_mgr.close_all_market(
            st.long_qty, st.short_qty
        )

        if self._basket:
            await self._basket.close(result)

        # 텔레그램 알림
        from notifier import telegram_notifier
        telegram_notifier.notify_basket_close(result, st, self._basket)

        self._warn_sent = False
        async_logger.info(
            f"[{self.symbol}] 바스켓 청산 result={result}", "Strategy01"
        )

    async def _start_new_cycle(self) -> None:
        """새 바스켓 사이클 시작"""
        if self._tracker:
            self._tracker.reset()
        if self._long_grid:
            self._long_grid.reset()
        if self._short_grid:
            self._short_grid.reset()

        basket_id = await self._basket.open(self.investment)
        if self._tracker:
            self._tracker.basket_id = basket_id
        if self._order_mgr:
            self._order_mgr.basket_id = basket_id

        await self._initial_entry()
