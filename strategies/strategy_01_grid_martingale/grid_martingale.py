"""
그리드 + 마틴게일 양매매 핵심 로직
P&L 기준 그리드 — docs/strategy_01.md 참조

모든 주문은 실제 Bitget(실운영/데모)으로 전송되며, 체결 수량·평균가·수수료는
거래소(REST fetch_order / fetch_positions)가 알려준 값만 사용한다.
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
from strategies.strategy_01_grid_martingale.even_break import (
    even_break_price,
    lock_ratio_for_move,
    ratchet_stop,
    trail_armed,
)
from core.exchange.bitget_ws_trade import OrderOutcomeUnknown
from core.exchange.order_norm import has_fill, is_bot_order, is_terminal
from core.order.order_manager import OrderManager
from core.order.virtual_grid import VirtualGrid
from core.order.position_tracker import PositionTracker
from core.risk.risk_manager import RiskManager
from core.data.market_data import get_candles
from logger import async_logger
from ui import state as shared

# 체결 직후 거래소 포지션 조회는 반영이 늦을 수 있어, 이 시간 안에는 동기화하지 않는다.
_SYNC_QUIET_SEC = 1.5
# 거래소 포지션을 주기적으로 맞추는 간격(초). 봉 마감 때 하던 동기화를 대신한다
# (수동 주문·청산·부분 체결로 로컬 평균가/수량이 어긋나도 그리드 가격이 곧 바로잡힌다).
_SYNC_INTERVAL_SEC = 5.0
# 그리드 추가 진입: 한 번 시도한 뒤 다시 시도하기까지 최소 간격(초). 주문 거절 시 틱마다 REST 를 두드리지 않게 한다.
_GRID_RETRY_SEC = 0.5
# post_only 지정가가 이 시간 안에 체결되지 않으면 취소하고, 아직 가격이 그리드 밖이면 새로 낸다.
_GRID_MAKER_TIMEOUT_SEC = 2.0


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
        self.initial_direction: str = ""
        self._awaiting_entry: bool = True
        self.direction_tf: str = config.get("direction_tf", "15m")
        self.entry_tf: str = config.get("entry_tf", "1m")

        # 그리드 파라미터
        self.initial_lot: float = g.get("initial_lot") or defaults["initial_lot"]
        self.lot_multiplier: float = g.get("lot_multiplier", defaults["lot_multiplier"])
        # 첫 진입 금액(USDT, 명목가치). >0 이면 진입 시점 가격으로 수량을 계산해 initial_lot 을 대체한다.
        self.first_entry_usdt: float = float(g.get("first_entry_usdt") or 0.0)
        self._lot_base: float = 0.0     # 첫 진입 cost ÷ 현재가 (단위 반올림 전 수량)
        self.base_interval: float = g.get("base_interval", defaults["base_interval"])
        self.basket_tp: float = g.get("basket_tp", defaults["basket_tp"])
        self.max_entries: int = g.get("max_entries_per_side", defaults["max_entries_per_side"])
        self.expand_interval: bool = g.get("expand_interval", defaults["expand_interval"])
        self.expand_start: int = g.get("expand_start", defaults["expand_start"])
        self.expand_ratio: float = g.get("expand_ratio", defaults["expand_ratio"])
        self.basket_sl: float = g.get("basket_sl", defaults["basket_sl"])
        self.use_long: bool = bool(g.get("use_long", defaults["use_long"]))
        self.use_short: bool = bool(g.get("use_short", defaults["use_short"]))
        self.stop_reverse_on_trend: bool = bool(
            g.get("stop_reverse_on_trend", defaults["stop_reverse_on_trend"])
        )
        self.profit_trail: bool = bool(g.get("profit_trail", defaults["profit_trail"]))
        self.trail_keep_large: float = float(
            g.get("trail_keep_large", defaults["trail_keep_large"])
        )
        self.trail_keep_small: float = float(
            g.get("trail_keep_small", defaults["trail_keep_small"])
        )
        self.trail_large_profit_pct: float = float(
            g.get("trail_large_profit_pct", defaults["trail_large_profit_pct"])
        )
        self.trail_activate_pct: float = float(
            g.get("trail_activate_pct", defaults["trail_activate_pct"])
        )
        self.taker_fee_rate: float = float(
            g.get("taker_fee_rate", defaults["taker_fee_rate"])
        )
        self.funding_interval_ms: float = (
            float(g.get("funding_interval_hours", defaults["funding_interval_hours"]))
            * 3_600_000
        )
        self._entry_bar_ts: int = 0
        self._bar_close: float = 0.0
        self._prev_bar_close: float = 0.0
        self._funding_ts: int = 0
        self._seen_order_ids: set[str] = set()
        self._reset_trail_book()

        # 추세 판단 파라미터
        trend_cfg = config.get("trend", {})
        self.swing_lookback: int = trend_cfg.get("swing_lookback", 5)
        self.confirm_bars: int = trend_cfg.get("confirm_bars", 3)
        self.exposure_drop_count: int = trend_cfg.get("exposure_drop_count", 2)
        self.partial_close_ratio: float = trend_cfg.get("partial_close_ratio", 0.5)

        # 컴포넌트 (start() 에서 주입)
        self._rest: Any = None
        self._order_mgr: Optional[OrderManager] = None
        self._long_grid: Optional[VirtualGrid] = None
        self._short_grid: Optional[VirtualGrid] = None
        self._tracker: Optional[PositionTracker] = None
        self._risk: Optional[RiskManager] = None
        self._basket: Optional[BasketManager] = None
        self._trend_detector: Optional[TrendDetector] = None

        self._last_ticker_price: float = 0.0
        self._warn_sent: bool = False       # 25% 경고 한번만

        # 실주문 추적
        self._pending: Dict[str, str] = {"long": "", "short": ""}  # 미체결 추가진입 주문
        self._pending_at: Dict[str, float] = {"long": 0.0, "short": 0.0}   # 미체결 주문을 낸 시각
        self._grid_busy: Dict[str, bool] = {"long": False, "short": False}  # 추가 진입 처리 중
        self._grid_next_try: Dict[str, float] = {"long": 0.0, "short": 0.0}  # 다음 시도 가능 시각
        self._next_sync_at: float = 0.0      # 다음 주기적 포지션 동기화 시각
        self._sync_busy: bool = False
        self._basket_open: bool = False
        self._cycling: bool = False          # 바스켓 청산/재시작 진행 중 (재진입 방지)
        self._closing_side: bool = False     # 우리 청산 주문이 거래소에 먼저 반영되는 동안
        self._commit_depth: int = 0          # 체결 반영 중에는 틱이 청산·재진입을 끼워 넣지 않는다
        self._entry_inflight: bool = False   # 첫 진입 주문 진행 중 (수량 반영 전 재시작 방지)
        self._suppress_auto_cycle: bool = False  # 수동 강제청산 시 자동 재진입 억제
        self._last_fill_ts: float = 0.0
        self._bg_tasks: set = set()

    def _reset_trail_book(self) -> None:
        self._long_open_fee = 0.0
        self._short_open_fee = 0.0
        self._long_funding = 0.0
        self._short_funding = 0.0
        self._long_peak = 0.0
        self._short_peak = 0.0
        self._long_stop = 0.0
        self._short_stop = 0.0

    def _reset_side_book(self, side: str) -> None:
        if side == "long":
            self._long_open_fee = 0.0
            self._long_funding = 0.0
            self._long_peak = 0.0
            self._long_stop = 0.0
        else:
            self._short_open_fee = 0.0
            self._short_funding = 0.0
            self._short_peak = 0.0
            self._short_stop = 0.0

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    async def start(self) -> None:
        self._rest = self.config["_rest"]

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
        )
        self._trend_detector = TrendDetector(
            swing_lookback=self.swing_lookback,
            confirm_bars=self.confirm_bars,
            exposure_drop_count=self.exposure_drop_count,
        )

        # 초기 basket 열기
        basket_id = await self._basket.open(self.investment)
        self._basket_open = True
        self._tracker.basket_id = basket_id

        self._order_mgr = OrderManager(
            rest=self._rest,
            symbol=self.symbol,
            basket_id=basket_id,
        )
        self._long_grid = VirtualGrid(side="long", leverage=self.leverage)
        self._short_grid = VirtualGrid(side="short", leverage=self.leverage)

        self.is_active = True

        # 이전 실행에서 남은 이 봇의 미체결 주문 정리 + Bitget 포지션 기준으로 장부 맞춤
        await self._cleanup_stale_orders()
        await self._reconcile_exchange_positions(force=True, reason="start")
        adopted = bool(self._tracker and not self._tracker.is_flat)

        shared.update_state(
            is_running=True, paper_mode=False,
            symbol=self.symbol, awaiting_entry=self._awaiting_entry,
            initial_direction=self.initial_direction,
            first_entry_usdt=self.first_entry_usdt,
            lot_multiplier=float(self.lot_multiplier),
            min_order_qty=self._min_order_qty(),
            qty_step=self._qty_step(),
            auto_reentry=True,
        )
        first = (f"first={self.first_entry_usdt}USDT" if self.first_entry_usdt > 0
                 else f"lot={self.initial_lot}")
        async_logger.info(
            f"[{self.symbol}] 전략 준비 (실주문) leverage={self.leverage}x "
            f"{first} x{self.lot_multiplier} interval={self.base_interval*100:.1f}% "
            + ("— Bitget 기존 포지션을 인수했습니다" if adopted
               else "— Bitget 포지션 없음, 매매 페이지에서 첫 진입 방향을 고르면 진입합니다"),
            "Strategy01"
        )
        await self._supervisor()

    async def stop(self) -> None:
        self.is_active = False
        try:
            if self._order_mgr:
                for side, oid in self._pending.items():
                    if oid:
                        await self._order_mgr.cancel(oid)
        except Exception as exc:
            async_logger.warning(f"중지 중 주문 취소 오류: {exc}", "Strategy01")
        for grid in (self._long_grid, self._short_grid):
            if grid:
                grid.disarm()
        shared.update_state(long_grid_price=0.0, short_grid_price=0.0)
        shared.update_state(is_running=False)
        async_logger.info(f"[{self.symbol}] 전략 중지 (열린 포지션은 그대로 유지됩니다)", "Strategy01")

    async def _cleanup_stale_orders(self) -> None:
        try:
            n = await self._rest.cancel_bot_orders(self.symbol)
            if n:
                async_logger.info(f"[{self.symbol}] 이전 실행의 미체결 주문 {n}건 취소", "Strategy01")
        except Exception as exc:
            async_logger.warning(f"미체결 주문 정리 실패: {exc}", "Strategy01")

    async def _reconcile_exchange_positions(
        self, *, force: bool = False, reason: str = "",
    ) -> bool:
        """Bitget 포지션을 기준으로 로컬 장부·SharedState·대기/진입 상태를 맞춘다.

        Returns:
            거래소 조회·반영에 성공하면 True (포지션 유무와 무관).
        """
        if not self._tracker or not self._rest:
            return False
        if not force and time.time() - self._last_fill_ts < _SYNC_QUIET_SEC:
            return True
        try:
            positions = await self._rest.fetch_positions(self.symbol)
        except Exception as exc:
            async_logger.warning(f"포지션 동기화 실패 ({reason or 'sync'}): {exc}", "Strategy01")
            if reason == "start":
                shared.set_error(f"포지션 조회 실패: {exc}")
            return False

        had_long = self._tracker.long_qty > 0
        had_short = self._tracker.short_qty > 0
        was_awaiting = self._awaiting_entry
        self._tracker.update_from_exchange(positions)
        if had_long and self._tracker.long_qty <= 0:
            self._reset_side_book("long")
        if had_short and self._tracker.short_qty <= 0:
            self._reset_side_book("short")

        price = self._last_ticker_price
        if price > 0:
            self._tracker.calculate_pnl(price)
        else:
            self._tracker.publish_state()

        has_pos = not self._tracker.is_flat
        became_flat = (had_long or had_short) and not has_pos

        # 시작 시·대기 중 Bitget 에 포지션이 있으면 인수
        if has_pos and (was_awaiting or reason == "start") and not self._cycling:
            await self._adopt_tracker_positions(positions, reason=reason or "reconcile")
        elif not has_pos and (was_awaiting or reason == "start") and not self._cycling:
            # 거래소에 없으면 대시보드도 비어 있는 대기 상태로 맞춘다
            self._awaiting_entry = True
            self.initial_direction = ""
            shared.update_state(
                awaiting_entry=True, initial_direction="",
                long_grid_price=0.0, short_grid_price=0.0,
            )
            if reason == "start":
                async_logger.info(
                    f"[{self.symbol}] Bitget 포지션 없음 — 첫 진입 대기", "Strategy01",
                )

        # 운영 중 Bitget 에서 외부 청산되면 사이클을 끝내고 대기로 전환
        if (became_flat and not self._awaiting_entry and not self._cycling
                and not self._closing_side and reason != "start"):
            async_logger.warning(
                f"[{self.symbol}] Bitget 포지션이 사라짐 ({reason or 'sync'}) "
                f"— 외부 청산으로 간주, 대시보드 대기로 전환",
                "Strategy01",
            )
            await self._execute_basket_close("manual", restart=False)

        return True

    async def _adopt_tracker_positions(
        self, positions: list, *, reason: str = "",
    ) -> None:
        """거래소 조회 결과를 이미 트래커에 반영한 뒤, 전략을 진입 중 상태로 연결한다."""
        if not self._tracker or self._tracker.is_flat:
            return
        sides = [p["side"] for p in positions if p.get("side") in ("long", "short")]
        self.initial_direction = "long" if "long" in sides else "short"
        primary_qty = (
            self._tracker.long_qty if self.initial_direction == "long"
            else self._tracker.short_qty
        )
        if primary_qty > 0:
            self._lot_base = primary_qty
            if float(self.initial_lot or 0) <= 0:
                self.initial_lot = primary_qty
        self._awaiting_entry = False
        await self._ensure_basket()
        shared.update_state(
            awaiting_entry=False,
            initial_direction=self.initial_direction,
        )
        for p in positions:
            if p.get("side") not in ("long", "short"):
                continue
            async_logger.info(
                f"[{self.symbol}] Bitget 포지션 연결({reason}) {p['side']} "
                f"qty={p['qty']} avg={p['avg_price']} liq={p['liq_price']}",
                "Strategy01",
            )

    # ── 메인 루프: UI 명령 처리 + 최초 진입 대기 ─────────────────────────────────

    async def _supervisor(self) -> None:
        while self.is_active:
            try:
                await self._handle_commands()
                # 대기 중에도 Bitget 포지션을 주기적으로 맞춘다 (외부 청산·수동 진입 반영)
                now = time.time()
                if now >= self._next_sync_at and not self._sync_busy:
                    self._next_sync_at = now + _SYNC_INTERVAL_SEC
                    self._sync_busy = True
                    self._spawn(self._periodic_sync())
            except Exception as exc:
                async_logger.error(f"명령 처리 오류: {exc}", "Strategy01")
                shared.set_error(f"명령 처리 오류: {exc}")
            await asyncio.sleep(0.3)

    async def _handle_commands(self) -> None:
        st = shared.get_state()

        if st.cmd_pause:
            shared.update_state(cmd_pause=False, is_paused=True)
            async_logger.info(f"[{self.symbol}] 일시 정지 — 신규 진입 중단", "Strategy01")
        if st.cmd_resume:
            shared.update_state(cmd_resume=False, is_paused=False)
            if self._risk:
                self._risk.resume()

        reentry_cmd = shared.normalize_on_off(getattr(st, "cmd_auto_reentry", ""))
        if reentry_cmd:
            enabled = reentry_cmd == "on"
            shared.update_state(cmd_auto_reentry="", auto_reentry=enabled)
            async_logger.info(
                f"[{self.symbol}] 청산 후 자동 재진입 {'ON' if enabled else 'OFF'}",
                "Strategy01",
            )

        if st.cmd_close_all:
            shared.update_state(cmd_close_all=False, cmd_close_all_confirmed=False)
            async_logger.warning(f"[{self.symbol}] 전체 포지션 시장가 청산 요청", "Strategy01")
            await self._execute_basket_close("manual", restart=False)
            return

        if st.cmd_close_long:
            shared.update_state(cmd_close_long=False)
            await self._force_close_side("long")
            return
        if st.cmd_close_short:
            shared.update_state(cmd_close_short=False)
            await self._force_close_side("short")
            return

        # 거래소 수량이 없으면 첫 진입으로 본다 (플래그가 어긋나도 시작 버튼을 받는다)
        exchange_flat = bool(self._tracker and self._tracker.is_flat)
        if ((self._awaiting_entry or exchange_flat) and not self._cycling
                and not self._entry_inflight):
            if st.cmd_start_long:
                direction = "long"
            elif st.cmd_start_short:
                direction = "short"
            else:
                return
            amount = float(getattr(st, "cmd_first_entry_usdt", 0.0) or 0.0)
            req_mm = shared.normalize_margin_mode(getattr(st, "cmd_margin_mode", ""))
            req_lev = int(getattr(st, "cmd_leverage", 0) or 0)
            req_inv = float(getattr(st, "cmd_investment_usdt", 0.0) or 0.0)
            shared.update_state(
                cmd_first_entry_usdt=0.0, cmd_margin_mode="",
                cmd_leverage=0, cmd_investment_usdt=0.0,
            )
            if req_lev > 0:
                self._use_leverage(req_lev)
            if req_inv > 0:
                self.investment = req_inv
                if self._tracker is not None:
                    self._tracker.investment_usdt = req_inv
            if req_mm and not await self._apply_margin_mode(req_mm):
                # 마진 모드를 바꾸지 못하면 의도와 다른 모드로 진입하지 않는다 (명령은 소진하고 다시 대기)
                shared.update_state(cmd_start_long=False, cmd_start_short=False)
                return
            if amount > 0:
                self.first_entry_usdt = amount
                shared.update_state(first_entry_usdt=amount)
            await self._begin_entry(direction)

    def _use_leverage(self, leverage: int) -> None:
        """진입 직전에 고른 레버리지를 그리드·손실률 계산에 반영한다."""
        self.leverage = max(1, int(leverage))
        if self._tracker is not None:
            self._tracker.leverage = self.leverage
        if self._long_grid is not None:
            self._long_grid.leverage = self.leverage
        if self._short_grid is not None:
            self._short_grid.leverage = self.leverage

    async def _apply_margin_mode(self, mm: str) -> bool:
        """매매 페이지에서 고른 마진 모드와 레버리지를 거래소에 적용하고 실제 값으로 확인한다."""
        rest = self._rest
        fetch = getattr(rest, "fetch_margin_mode", None)
        label = "격리(isolated)" if mm == "isolated" else "교차(cross)"
        lev_ok = True
        try:
            if hasattr(rest, "set_margin_mode"):
                await rest.set_margin_mode(self.symbol, mm)
            if hasattr(rest, "set_leverage"):
                lev_ok = await rest.set_leverage(self.symbol, self.leverage, mm)
                lev_ok = lev_ok is not False
            after = await fetch(self.symbol) if fetch else None
        except Exception as exc:
            msg = f"[{self.symbol}] 마진 모드 {label} 설정 실패: {exc}"
            async_logger.error(msg, "Strategy01")
            shared.set_error(msg)
            return False
        if not lev_ok:
            msg = (f"[{self.symbol}] 레버리지 {self.leverage}x · {label} 설정을 거래소가 거부했습니다. "
                   "로그의 Bitget 응답을 확인하세요. 포지션이 없어도 요청 형식이 맞지 않으면 거절됩니다.")
            async_logger.error(msg, "Strategy01")
            shared.set_error(msg)
            if after:
                shared.update_state(margin_mode=after)
            return False
        if after and after != mm:
            async_logger.warning(
                f"[{self.symbol}] 레버리지 요청은 성공했지만 심볼 설정은 아직 {after} 입니다. "
                f"주문에는 {label} 를 실어 진입합니다.",
                "Strategy01",
            )
        shared.update_state(margin_mode=after or mm, leverage=self.leverage)
        async_logger.info(f"[{self.symbol}] 마진 모드 {label} 적용 (레버리지 {self.leverage}x)", "Strategy01")
        return True

    async def _begin_entry(self, direction: str) -> None:
        self._entry_inflight = True
        self.initial_direction = direction
        self._awaiting_entry = False
        shared.update_state(
            cmd_start_long=False,
            cmd_start_short=False,
            awaiting_entry=False,
            initial_direction=direction,
        )
        try:
            await self._ensure_basket()
            if not await self._initial_entry():
                self._awaiting_entry = True
                shared.update_state(awaiting_entry=True, initial_direction="")
        finally:
            self._entry_inflight = False

    async def _ensure_basket(self) -> None:
        """청산으로 닫힌 바스켓이면 새로 연다."""
        if self._basket_open or not self._basket:
            return
        basket_id = await self._basket.open(self.investment)
        self._basket_open = True
        if self._tracker:
            self._tracker.basket_id = basket_id
        if self._order_mgr:
            self._order_mgr.basket_id = basket_id

    # ── 최초 진입 ─────────────────────────────────────────────────────────────

    def _auto_entry_direction(self) -> str:
        """방향판단 TF의 현재 추세를 기준으로 새 사이클 진입 방향을 고른다."""
        trend = self._trend_detector.trend if self._trend_detector else TrendState.NEUTRAL
        if trend == TrendState.BULLISH:
            side = "long"
        elif trend == TrendState.BEARISH:
            side = "short"
        else:
            candles = get_candles(self.direction_tf, limit=max(self.swing_lookback, 2))
            if len(candles) >= 2:
                closes = [float(c.get("close") or 0) for c in candles[-self.swing_lookback:]]
                last_close = closes[-1]
                avg_close = sum(closes) / len(closes) if closes else 0.0
                side = "long" if last_close >= avg_close else "short"
                if self._trend_detector:
                    self._trend_detector.set_trend(
                        TrendState.BULLISH if side == "long" else TrendState.BEARISH
                    )
            elif self._last_ticker_price > 0 and self._prev_bar_close > 0:
                side = "long" if self._last_ticker_price >= self._prev_bar_close else "short"
            else:
                side = self.initial_direction if self.initial_direction in ("long", "short") else "long"

        if side == "long" and not self.use_long and self.use_short:
            return "short"
        if side == "short" and not self.use_short and self.use_long:
            return "long"
        return side

    def _min_order_qty(self) -> float:
        fn = getattr(self._rest, "min_amount", None)
        try:
            return float(fn(self.symbol)) if fn else 0.0
        except Exception:
            return 0.0

    def _qty_step(self) -> float:
        fn = getattr(self._rest, "qty_step", None)
        try:
            return float(fn(self.symbol)) if fn else 0.0
        except Exception:
            return 0.0

    def _lot_from_usdt(self, usdt: float) -> float:
        """첫 진입 금액(USDT 명목가치) → 현재가 기준 주문 수량. 실패하면 0 을 돌려주고 오류를 남긴다."""
        price = self._last_ticker_price or shared.get_state().last_price or 0.0
        if price <= 0:
            msg = f"[{self.symbol}] 현재가를 아직 받지 못해 첫 진입 수량을 계산할 수 없습니다"
            async_logger.error(msg, "Strategy01")
            shared.set_error(msg)
            return 0.0
        raw = usdt / price
        min_fn = getattr(self._rest, "min_amount", None)
        min_qty = float(min_fn(self.symbol)) if min_fn else 0.0

        def _too_small(qty: float) -> float:
            base = self.symbol.split("/")[0]
            msg = (f"[{self.symbol}] 첫 진입 금액 {usdt:g} USDT 는 너무 작습니다 "
                   f"(현재가 {price:,.2f} 기준 {raw:.6f} {base} < 최소 주문 수량 {min_qty:g} {base} "
                   f"≈ {min_qty * price:,.2f} USDT). 금액을 늘려 주세요.")
            async_logger.error(msg, "Strategy01")
            shared.set_error(msg)
            return 0.0

        if min_qty > 0 and raw < min_qty:
            return _too_small(raw)
        self._lot_base = raw     # 마틴게일은 단위 반올림 전 수량을 기준으로 키운다 (반올림 손실이 누적되지 않게)
        step = self._qty_step()
        if step > 0:
            # 내림 대신 가장 가까운 수량 단위로 반올림 (10 USDT → 0.0001 이 아니라 0.0002 BTC)
            qty = round(max(1, round(raw / step)) * step, 10)
            if qty < min_qty:
                return _too_small(raw)
            async_logger.info(
                f"[{self.symbol}] 첫 진입 cost {usdt:g} USDT ÷ {price:,.2f} = {raw:.6f} → "
                f"수량 {qty:g} (단위 {step:g}, 실제 cost ≈ {qty * price:,.2f} USDT, 이후 마틴게일 ×{self.lot_multiplier})",
                "Strategy01",
            )
            return qty
        to_prec = getattr(self._rest, "amount_to_precision", None)
        try:
            qty = float(to_prec(self.symbol, raw)) if to_prec else float(int(raw * 1e6) / 1e6)
        except Exception as exc:
            # ccxt 는 내림 결과가 0 이면 예외를 던진다 (최소 수량 미만)
            if "minimum amount" in str(exc).lower() or "greater than" in str(exc).lower():
                return _too_small(raw)
            msg = f"[{self.symbol}] 첫 진입 수량 정밀도 변환 실패: {exc}"
            async_logger.error(msg, "Strategy01")
            shared.set_error(msg)
            return 0.0
        if qty <= 0 or qty < min_qty:
            return _too_small(qty)
        async_logger.info(
            f"[{self.symbol}] 첫 진입 금액 {usdt:g} USDT ÷ {price:,.2f} → 수량 {qty:g} "
            f"(이후 마틴게일 ×{self.lot_multiplier})", "Strategy01",
        )
        return qty

    async def _initial_entry(self) -> bool:
        """선택되었거나 감지된 한 방향만 먼저 시장가로 진입한다. 성공 여부 반환."""
        side = (
            self.initial_direction
            if self.initial_direction in ("long", "short")
            else self._auto_entry_direction()
        )
        if side == "long" and not self.use_long and self.use_short:
            side = "short"
        elif side == "short" and not self.use_short and self.use_long:
            side = "long"
        self.initial_direction = side

        if (side == "long" and not self.use_long) or (side == "short" and not self.use_short):
            msg = f"[{self.symbol}] 사용 가능한 진입 방향이 없어 진입하지 않습니다"
            async_logger.warning(msg, "Strategy01")
            shared.set_error(msg)
            return False
        if self.first_entry_usdt > 0:
            lot = self._lot_from_usdt(self.first_entry_usdt)
            if lot <= 0:
                return False
            self.initial_lot = lot
        if not self.initial_lot or float(self.initial_lot) <= 0:
            msg = f"[{self.symbol}] 최초 진입 랏(initial_lot)이 설정되지 않아 진입하지 못했습니다"
            async_logger.error(msg, "Strategy01")
            shared.set_error(msg)
            return False

        order = await self._safe_open(side, float(self.initial_lot), None, False)
        if order is None:
            return False
        await self._commit(order)

        held = (self._tracker.long_qty if side == "long" else self._tracker.short_qty) if self._tracker else 0.0
        if held <= 0:
            msg = (f"[{self.symbol}] 최초 진입 주문이 체결되지 않았습니다 "
                   f"(status={order.get('status')})")
            async_logger.error(msg, "Strategy01")
            shared.set_error(msg)
            return False
        async_logger.info(
            f"[{self.symbol}] 최초 진입 방향={side} lot={self.initial_lot} "
            f"체결가={order.get('avg_price')} 수수료={order.get('fee')}",
            "Strategy01",
        )
        return True

    async def _safe_open(self, side: str, lot: float, price: Optional[float],
                         maker: bool) -> Optional[Dict[str, Any]]:
        """진입 주문. 거래소 오류는 로그/상태로 남기고 엔진은 계속 돈다."""
        if not self._order_mgr:
            shared.set_error(f"{side} 진입 주문 실패: 주문 모듈이 준비되지 않았습니다")
            return None
        try:
            if side == "long":
                return await self._order_mgr.open_long(lot, price, use_maker=maker)
            return await self._order_mgr.open_short(lot, price, use_maker=maker)
        except OrderOutcomeUnknown as exc:
            # 체결됐는지 모른다 — 거래소 포지션으로 확정한다 (재전송하지 않음)
            async_logger.error(f"[{self.symbol}] {side} 진입 결과 불명: {exc}", "Strategy01")
            shared.set_error(f"{side} 진입 결과 불명 — 포지션을 재확인합니다")
            self._last_fill_ts = 0.0
            self._spawn(self._sync_positions(force=True))
            return None
        except Exception as exc:
            shared.set_error(f"{side} 진입 주문 실패: {exc}")
            return None

    # ── 체결 처리 ─────────────────────────────────────────────────────────────

    async def on_order_filled(self, order: Dict[str, Any]) -> None:
        """WebSocket 주문 이벤트. 종료 상태(체결/취소)만 REST 로 확정값을 받아 처리한다."""
        if not self.is_active or not self._order_mgr:
            return
        order_id = str(order.get("order_id") or "")
        if not order_id or order_id in self._seen_order_ids:
            return
        if not is_bot_order(order, self._order_mgr.known_ids):
            return  # 수동 주문 등은 무시 (포지션은 거래소 동기화가 반영)
        if not is_terminal(order):
            return
        try:
            confirmed = await self._order_mgr.confirm(order_id)
        except Exception as exc:
            async_logger.error(f"주문 {order_id} 확인 실패: {exc}", "Strategy01")
            return
        await self._commit(confirmed)

    async def _commit(self, order: Optional[Dict[str, Any]]) -> None:
        """거래소가 확정한 주문 결과를 반영한다."""
        if not order:
            return
        oid = str(order.get("order_id") or "")
        if is_terminal(order):
            if has_fill(order):
                await self._process_fill(order)
            else:
                self._on_unfilled_terminal(order)
        elif order.get("trade_side") == "open" and order.get("hold_side") in ("long", "short"):
            self._pending[order["hold_side"]] = oid  # 지정가 미체결 — 타임아웃 시 틱에서 재확인
            self._pending_at[order["hold_side"]] = time.time()

    def _on_unfilled_terminal(self, order: Dict[str, Any]) -> None:
        oid = str(order.get("order_id") or "")
        for side, pid in self._pending.items():
            if pid and pid == oid:
                self._pending[side] = ""
        async_logger.warning(
            f"[{self.symbol}] 주문 {oid} 미체결 종료 status={order.get('status')} "
            f"{order.get('hold_side')} {order.get('trade_side')}",
            "Strategy01",
        )

    async def _process_fill(self, order: Dict[str, Any]) -> None:
        order_id = str(order.get("order_id") or "")
        if order_id:
            if order_id in self._seen_order_ids:
                return
            self._seen_order_ids.add(order_id)
        self._commit_depth += 1
        try:
            await self._apply_fill(order)
        finally:
            self._commit_depth -= 1

    async def _apply_fill(self, order: Dict[str, Any]) -> None:
        order_id = str(order.get("order_id") or "")
        if not self._tracker or not self._order_mgr:
            return

        trade_side = order.get("trade_side", "")
        hold_side = order.get("hold_side", "")
        is_maker = bool(order.get("is_maker", False))
        fee = float(order.get("fee", 0) or 0)
        qty = float(order.get("cum_exec_qty") or 0)
        price = float(order.get("avg_price") or order.get("price") or 0)
        if qty <= 0:
            return

        self._last_fill_ts = time.time()
        for side, pid in self._pending.items():
            if pid and pid == order_id:
                self._pending[side] = ""

        if trade_side == "close":
            self._book_close(hold_side, qty, price, fee, is_maker)

        self._tracker.on_order_filled(order)
        # 체결 직후 대시보드에 반영 (다음 ticker / Bitget sync 를 기다리지 않음)
        if self._last_ticker_price > 0:
            self._tracker.calculate_pnl(self._last_ticker_price)
        else:
            self._tracker.publish_state()

        if trade_side == "open" and fee > 0:
            if hold_side == "long":
                self._long_open_fee += fee
            elif hold_side == "short":
                self._short_open_fee += fee

        if self._basket and trade_side == "open":
            self._basket.record_fill(hold_side, 0.0, fee, is_maker)

        await self._order_mgr.record(order)

        async_logger.info(
            f"[{self.symbol}] 체결 {hold_side.upper()} {trade_side} qty={qty} "
            f"avg={price} fee={fee:.6f} {'maker' if is_maker else 'taker'} id={order_id}",
            "Strategy01",
        )

        # SharedState 업데이트
        from ui.state import append_order
        append_order(order)

        # 텔레그램 알림. 진입이 체결되면 직전 진입 실패 안내는 지운다.
        if trade_side == "open":
            err = shared.get_state().last_error or ""
            if "진입" in err:
                shared.update_state(last_error="", last_error_time=0.0)
            from notifier import telegram_notifier
            telegram_notifier.notify_entry(order, shared.get_state())

        # 거래소 포지션 확인은 반영 지연을 피해 잠시 뒤에 한다
        self._spawn(self._delayed_sync())

        # 포지션이 모두 정리됐다면 새 사이클 (수동 강제청산은 자동 재진입하지 않음)
        if trade_side == "close" and not self._suppress_auto_cycle:
            await self._maybe_start_new_cycle()

    def _spawn(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    async def _delayed_sync(self) -> None:
        await asyncio.sleep(_SYNC_QUIET_SEC + 0.1)
        if self.is_active:
            await self._sync_positions()

    async def _sync_positions(self, force: bool = False) -> bool:
        """거래소 포지션으로 트래커·SharedState 를 맞춘다 (라이프사이클 전환 포함)."""
        return await self._reconcile_exchange_positions(
            force=force, reason="sync",
        )

    # ── 이벤트 핸들러 ────────────────────────────────────────────────────────

    async def on_ticker(self, price: float, ts: int) -> None:
        if not self.is_active or not self._tracker:
            if price > 0:
                self._last_ticker_price = price
            return

        if price > 0:
            self._last_ticker_price = price
            # 대기 중에도 Bitget 동기화 결과를 대시보드에 계속 반영
            self._tracker.calculate_pnl(price)

        # 체결 기록(DB)이 끝나기 전에 같은 포지션을 청산하면 재진입이 원주문과 겹친다.
        while self._commit_depth > 0:
            await asyncio.sleep(0)

        if self._awaiting_entry:
            return

        self._accrue_funding(price, ts)
        pnl_data = self._tracker.calculate_pnl(price) if price > 0 else {"basket_pnl": 0.0, "margin_loss_pct": 0.0}
        basket_pnl = pnl_data["basket_pnl"]
        margin_loss = pnl_data["margin_loss_pct"]

        if self._cycling:
            return

        # 변동성 중지 체크
        if self._risk and self._risk.check_volatility(price):
            self._risk.pause("급등락 감지")
            shared.update_state(is_paused=True)
            return

        # 익절 체크
        if self._basket and self._basket.should_take_profit(basket_pnl):
            await self._execute_basket_close("tp", restart=True)
            return

        # 바스켓 손절 (0이면 비활성). 격리 마진 한도와 별개로 합산 손실을 자른다.
        if self._basket and self._basket.should_stop_loss(basket_pnl):
            await self._execute_basket_close("sl")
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

        await self._advance_trail_stops(price)

        # 추가 진입: 내부에 지정한 그리드 가격을 매 틱(200ms) 감시한다. (봉 마감을 기다리지 않음)
        self._watch_grid(price)

    async def on_kline(self, interval: str, candles: List[Dict]) -> None:
        if not self.is_active or not candles or self._awaiting_entry:
            return

        last = candles[-1]
        if interval == self.entry_tf:
            ts = int(last.get("ts") or 0)
            close = float(last.get("close") or 0)
            if ts and ts != self._entry_bar_ts:
                if self._bar_close > 0:
                    self._prev_bar_close = self._bar_close
                self._entry_bar_ts = ts
            if close > 0:
                self._bar_close = close

        if interval != self.direction_tf:
            return
        if self._trend_detector:
            self._trend_detector.add_candle(last)

        # 순노출 업데이트 (롱 마진 - 숏 마진)
        st = shared.get_state()
        net_exposure = st.long_margin - st.short_margin
        if self._trend_detector:
            self._trend_detector.update_exposure(net_exposure)
            stage = self._trend_detector.detect()
            await self._handle_trend_stage(stage)

    def _accrue_funding(self, price: float, ts: int) -> None:
        if not self._tracker or price <= 0 or self.funding_interval_ms <= 0:
            return
        if self._funding_ts and ts > self._funding_ts:
            frac = (ts - self._funding_ts) / self.funding_interval_ms
            rate = shared.get_state().funding_rate
            if self._tracker.long_qty > 0:
                self._long_funding += self._tracker.long_qty * price * rate * frac
            if self._tracker.short_qty > 0:
                self._short_funding -= self._tracker.short_qty * price * rate * frac
        if ts > 0:
            self._funding_ts = ts

    def _book_close(self, side: str, qty: float, price: float,
                    fee: float, is_maker: bool) -> None:
        if not self._tracker or side not in ("long", "short") or qty <= 0:
            return
        if side == "long":
            before = self._tracker.long_qty
            avg = self._tracker.long_avg_price
            gross = (price - avg) * qty if avg > 0 and price > 0 else 0.0
        else:
            before = self._tracker.short_qty
            avg = self._tracker.short_avg_price
            gross = (avg - price) * qty if avg > 0 and price > 0 else 0.0
        if before <= 0:
            return
        share = min(1.0, qty / before)
        if side == "long":
            funding_share = self._long_funding * share
            self._long_funding *= (1.0 - share)
            self._long_open_fee *= (1.0 - share)
        else:
            funding_share = self._short_funding * share
            self._short_funding *= (1.0 - share)
            self._short_open_fee *= (1.0 - share)
        if share >= 1.0 or before - qty <= 1e-8:
            self._reset_side_book(side)
        if self._basket:
            self._basket.record_realized(gross - funding_share, fee, is_maker)

    # ── 따라가는 스탑 ─────────────────────────────────────────────────────────

    async def _advance_trail_stops(self, price: float) -> None:
        """고점(저점)이 움직일 때마다 스탑을 올리고, 닿으면 그 방향을 청산한다."""
        if not self.profit_trail or not self._tracker or not self._order_mgr or price <= 0:
            return
        if self._tracker.long_qty > 0:
            await self._advance_side_stop("long", price)
        if self._tracker and self._tracker.short_qty > 0 and not self._cycling:
            await self._advance_side_stop("short", price)

    async def _advance_side_stop(self, side: str, price: float) -> None:
        assert self._tracker is not None
        if side == "long":
            qty = self._tracker.long_qty
            avg = self._tracker.long_avg_price
            if price > self._long_peak:
                self._long_peak = price
            peak = self._long_peak
            stored = self._long_stop
            open_fee = self._long_open_fee
            funding = self._long_funding
        else:
            qty = self._tracker.short_qty
            avg = self._tracker.short_avg_price
            if self._short_peak <= 0 or price < self._short_peak:
                self._short_peak = price
            peak = self._short_peak
            stored = self._short_stop
            open_fee = self._short_open_fee
            funding = self._short_funding
        if qty <= 0 or avg <= 0 or peak <= 0:
            return
        move_pct = abs(peak - avg) / avg
        # 진입 직후 수수료 수준의 작은 등락으로 바로 청산되지 않도록, 충분히 움직인 뒤에만 가동
        if not trail_armed(move_pct, self.trail_activate_pct, stored):
            return
        ratio = lock_ratio_for_move(
            move_pct, self.trail_large_profit_pct,
            self.trail_keep_large, self.trail_keep_small,
        )
        eb = even_break_price(
            side, avg, qty, open_fee, funding, self.taker_fee_rate,
        )
        stop, hit = ratchet_stop(side, avg, peak, price, stored, ratio, eb)
        if side == "long":
            self._long_stop = stop
        else:
            self._short_stop = stop
        if stop > 0 and abs(stop - stored) > max(avg * 1e-8, 1e-8):
            async_logger.info(
                f"[{self.symbol}] {side} 스탑 {stop:.4f} "
                f"(평균 {avg:.4f}, 고점 {peak:.4f}, 잠금 {ratio*100:.2f}%, 본전 {eb:.4f})",
                "Strategy01",
            )
        if hit:
            async_logger.info(
                f"[{self.symbol}] {side} 스탑 체결 가격={price:.4f} 스탑={stop:.4f}",
                "Strategy01",
            )
            await self._close_side(side, qty, price)

    async def _force_close_side(self, side: str) -> None:
        """대시보드 강제청산 — 해당 방향 미체결 취소 후 전량 시장가 청산.

        반대 방향이 남아 있으면 그 포지션만 유지하고, 양쪽이 모두 비면
        전체 수동 청산과 같이 대기 상태로 돌아가며 자동 재진입하지 않는다.
        """
        if side not in ("long", "short") or not self._tracker or not self._order_mgr:
            return
        if self._cycling or self._awaiting_entry:
            async_logger.info(
                f"[{self.symbol}] {side} 강제청산 무시 (cycling={self._cycling} awaiting={self._awaiting_entry})",
                "Strategy01",
            )
            return
        qty = self._tracker.long_qty if side == "long" else self._tracker.short_qty
        if qty <= 0:
            async_logger.info(f"[{self.symbol}] {side} 강제청산 요청이지만 포지션 없음", "Strategy01")
            return
        oid = self._pending.get(side, "")
        if oid:
            try:
                await self._order_mgr.cancel(oid)
            except Exception as exc:
                async_logger.warning(f"[{self.symbol}] {side} 미체결 취소 실패: {exc}", "Strategy01")
            self._pending[side] = ""
        price = self._last_ticker_price or (
            self._tracker.long_avg_price if side == "long" else self._tracker.short_avg_price
        )
        async_logger.warning(
            f"[{self.symbol}] {side} 강제 청산 요청 qty={qty}", "Strategy01",
        )
        self._suppress_auto_cycle = True
        try:
            await self._close_side(side, qty, price)
            if self._tracker.is_flat:
                await self._execute_basket_close("manual", restart=False)
        finally:
            self._suppress_auto_cycle = False

    async def _close_side(self, side: str, qty: float, price: float) -> None:
        """한 방향을 시장가로 청산한다 (거래소 체결값으로 정산)."""
        if not self._tracker or not self._order_mgr:
            return
        held = self._tracker.long_qty if side == "long" else self._tracker.short_qty
        if held <= 0 or qty <= 0:
            return
        close_qty = min(held, qty)
        if held - close_qty <= max(held * 1e-6, 1e-8):
            close_qty = held
        close_qty = round(close_qty, 8)
        if close_qty <= 0:
            return
        # 체결 응답 전에 거래소 포지션이 먼저 0 이 된다. 그 사이 동기화가
        # 우리 청산을 외부 청산으로 보면 자동 재진입이 끊긴다.
        self._closing_side = True
        try:
            try:
                if side == "long":
                    order = await self._order_mgr.close_long(close_qty, None, use_maker=False)
                else:
                    order = await self._order_mgr.close_short(close_qty, None, use_maker=False)
            except Exception as exc:
                shared.set_error(f"{side} 청산 주문 실패: {exc}")
                # 같은 틱에서 계속 재시도하지 않도록 스탑 상태를 유지한 채 다음 봉에 재확인
                await self._sync_positions(force=True)
                return
            await self._commit(order)
        finally:
            self._closing_side = False

    # ── 그리드 로직 ───────────────────────────────────────────────────────────

    def _adds_blocked(self, side: str) -> bool:
        """추세가 꺾이면 불리한 방향의 추가 진입을 멈춘다."""
        if not self.stop_reverse_on_trend or not self._trend_detector:
            return False
        if self._trend_detector.stage == ReverseStage.NONE:
            return False
        trend = self._trend_detector.trend
        if trend == TrendState.BULLISH and side == "long":
            return True
        return trend == TrendState.BEARISH and side == "short"

    def _get_interval_pct(self, entry_no: int) -> float:
        """N회차 추가 진입 간격 계산"""
        if not self.expand_interval or entry_no < self.expand_start:
            return self.base_interval
        excess = entry_no - self.expand_start + 1
        return self.base_interval * (self.expand_ratio ** excess)

    def _get_lot(self, entry_no: int, price: float = 0.0) -> float:
        """N회차 마틴게일 랏 계산.

        첫 진입 금액(cost, USDT)을 지정했으면 N회차 cost = 첫 금액 × 배수^(N-1) 로 보고,
        그 회차의 진입 가격으로 수량을 환산한다 (가격 정보가 없으면 첫 진입 수량 기준).
        """
        if self.first_entry_usdt > 0 and (price > 0 or self._lot_base > 0):
            mult_n = self.lot_multiplier ** (entry_no - 1)
            raw = (self.first_entry_usdt * mult_n / price) if price > 0 else self._lot_base * mult_n
            step = self._qty_step()
            return round(max(1, round(raw / step)) * step, 10) if step > 0 else raw
        return self.initial_lot * (self.lot_multiplier ** (entry_no - 1))

    def _maker_price(self, side: str, price: float, grid_price: Optional[float]) -> Optional[float]:
        """post_only 가 거절되지 않는 지정가. 호가를 가로지르지 않도록 최우선 호가 안쪽으로 둔다."""
        st = shared.get_state()
        if side == "long":
            bid = st.bid_price or 0.0
            if bid <= 0:
                return None
            return min(grid_price, bid) if grid_price else bid
        ask = st.ask_price or 0.0
        if ask <= 0:
            return None
        return max(grid_price, ask) if grid_price else ask

    async def _reconcile_pending(self, only: Optional[str] = None) -> None:
        """미체결 추가진입 주문을 확인한다. 체결됐으면 반영, 아직 대기 중이면 취소한다.

        취소된 뒤에도 가격이 그리드 밖이면 다음 틱 감시(`_watch_grid`)가 새로 낸다.
        """
        if not self._order_mgr:
            return
        for side in ("long", "short"):
            if only and side != only:
                continue
            oid = self._pending.get(side)
            if not oid:
                continue
            try:
                o = await self._order_mgr.confirm(oid)
                if not is_terminal(o):
                    await self._order_mgr.cancel(oid)
                    o = await self._order_mgr.confirm(oid)
            except Exception as exc:
                async_logger.warning(f"미체결 주문 확인 실패({oid}): {exc}", "Strategy01")
                continue
            if is_terminal(o):
                if has_fill(o):
                    await self._process_fill(o)
                self._pending[side] = ""

    def _side_book(self, side: str) -> tuple:
        """(사용 여부, 수량, 평균가, 진입 횟수, 가상 그리드)"""
        tr = self._tracker
        if side == "long":
            return self.use_long, tr.long_qty, tr.long_avg_price, tr.long_entries, self._long_grid
        return self.use_short, tr.short_qty, tr.short_avg_price, tr.short_entries, self._short_grid

    def _publish_grid_price(self, side: str, level: float) -> None:
        """감시 중인 그리드 가격이 바뀔 때만 대시보드용 상태에 반영한다."""
        key = "long_grid_price" if side == "long" else "short_grid_price"
        if abs(getattr(shared.get_state(), key, 0.0) - level) > 1e-9:
            shared.update_state(**{key: level})

    def _watch_grid(self, price: float) -> None:
        """내부에 지정한 추가 진입 가격을 틱마다 감시한다. 거래소에는 미체결 주문을 올려 두지 않는다.

        가격이 불리한 방향으로 그리드 가격에 닿는 순간 백그라운드로 진입 주문을 낸다.
        틱 처리(스탑·익절 감시)는 주문 응답을 기다리지 않는다.
        """
        if not self._tracker:
            return
        if self._cycling or self._awaiting_entry:
            for side in ("long", "short"):
                grid = self._long_grid if side == "long" else self._short_grid
                if grid:
                    grid.disarm()
                    self._publish_grid_price(side, 0.0)
            return

        now = time.time()
        paused = shared.get_state().is_paused
        for side in ("long", "short"):
            enabled, qty, avg, entries, grid = self._side_book(side)
            if not grid:
                continue
            if enabled and qty > 0 and avg > 0 and entries < self.max_entries:
                level = grid.arm(avg, self._get_interval_pct(entries + 1))
            else:
                grid.disarm()
                level = 0.0
            self._publish_grid_price(side, level)

            if self._grid_busy[side]:
                continue
            # 지정가(post_only)가 오래 안 잡히면 취소한다. 가격이 아직 그리드 밖이면 다음 틱에 다시 낸다.
            if self._pending.get(side):
                if now - self._pending_at[side] >= _GRID_MAKER_TIMEOUT_SEC:
                    self._grid_busy[side] = True
                    self._spawn(self._grid_reconcile(side))
                continue
            if level <= 0 or paused or now < self._grid_next_try[side]:
                continue
            if self._adds_blocked(side) or not grid.is_hit(price):
                continue
            self._grid_busy[side] = True
            self._spawn(self._grid_entry(side, price))

    async def _grid_entry(self, side: str, price: float) -> None:
        """그리드 가격 도달 → 추가 진입 주문 (post_only 지정가, 호가를 모르면 시장가)."""
        try:
            if (not self._tracker or not self._order_mgr or not self.is_active
                    or self._cycling or self._awaiting_entry or self._pending.get(side)):
                return
            _, _, avg, entries, grid = self._side_book(side)
            if not grid or avg <= 0 or entries >= self.max_entries:
                return
            level = grid.calc_grid_price(avg, self._get_interval_pct(entries + 1))
            if not grid.is_hit(price, level):
                return
            limit = self._maker_price(side, price, level)
            lot = self._get_lot(entries + 1, limit or price)
            async_logger.info(
                f"[{self.symbol}] 그리드 {side} #{entries + 1} 도달 level={level:.4f} "
                f"price={price} → 추가 진입 lot={lot}",
                "Strategy01",
            )
            order = await self._safe_open(side, lot, limit, limit is not None)
            await self._commit(order)
        except Exception as exc:
            msg = f"[{self.symbol}] 그리드 {side} 진입 오류: {exc}"
            async_logger.error(msg, "Strategy01")
            shared.set_error(msg)
        finally:
            self._grid_busy[side] = False
            self._grid_next_try[side] = time.time() + _GRID_RETRY_SEC

    async def _periodic_sync(self) -> None:
        """Bitget 포지션과 로컬 장부를 주기적으로 맞춘다 (진행 중인 추가 진입이 없을 때만)."""
        try:
            if not any(self._grid_busy.values()) and not self._cycling:
                await self._reconcile_exchange_positions(force=False, reason="periodic")
        except Exception as exc:
            async_logger.warning(f"[{self.symbol}] 주기 동기화 오류: {exc}", "Strategy01")
        finally:
            self._sync_busy = False

    async def _grid_reconcile(self, side: str) -> None:
        try:
            await self._reconcile_pending(side)
        except Exception as exc:
            async_logger.error(f"[{self.symbol}] 그리드 {side} 미체결 확인 오류: {exc}", "Strategy01")
        finally:
            self._grid_busy[side] = False
            self._grid_next_try[side] = time.time() + _GRID_RETRY_SEC

    # ── 추세 전환 대응 ────────────────────────────────────────────────────────

    async def _handle_trend_stage(self, stage: ReverseStage) -> None:
        st = shared.get_state()

        if stage == ReverseStage.WARNING and self.stop_reverse_on_trend:
            # 1단계: 불리한 방향 추가 진입 중지 (`_adds_blocked` 가 틱 감시를 막고, 대기 중인 지정가는 취소)
            async_logger.info("추세 전환 1단계(경고): 추가 진입 중지", "Strategy01")
            await self._reconcile_pending()

        elif self.profit_trail and stage in (ReverseStage.CONFIRMED, ReverseStage.FINAL):
            return

        elif stage == ReverseStage.CONFIRMED:
            # 2단계: 불리한 방향 50% 정리
            ratio = self.partial_close_ratio
            async_logger.info(
                f"추세 전환 2단계(확인): {ratio*100:.0f}% 정리", "Strategy01"
            )
            trend = self._trend_detector.trend if self._trend_detector else TrendState.NEUTRAL
            price = self._last_ticker_price
            if trend == TrendState.BULLISH and st.long_qty > 0:
                await self._close_side("long", round(st.long_qty * ratio, 4), price)
            elif trend == TrendState.BEARISH and st.short_qty > 0:
                await self._close_side("short", round(st.short_qty * ratio, 4), price)

        elif stage == ReverseStage.FINAL:
            # 3단계: 나머지 전부 정리 → 방향 전환
            async_logger.info("추세 전환 3단계(확정): 전체 정리 후 방향 전환", "Strategy01")
            restart = True
            # 리버스 카운터 증가
            if self._risk:
                self._risk.record_reversal()
                if self._risk.check_reversal_limit():
                    async_logger.warning("일일 최대 방향전환 횟수 초과. 신규 진입 중단.", "Strategy01")
                    restart = False
            await self._execute_basket_close("manual", restart=restart)

    # ── 바스켓 청산 / 새 사이클 ───────────────────────────────────────────────

    async def _maybe_start_new_cycle(self) -> None:
        """롱·숏이 모두 정리됐다면 바스켓을 마감하고 새 사이클로 재진입한다."""
        if self._cycling or self._awaiting_entry or self._entry_inflight or not self._tracker:
            return
        if not self._tracker.is_flat:
            return
        net = self._basket.net_pnl if self._basket else 0.0
        result = "tp" if net >= 0 else "sl"
        async_logger.info(
            f"[{self.symbol}] 포지션 전부 정리됨 — 바스켓 마감({result}) 후 재진입", "Strategy01"
        )
        await self._execute_basket_close(result, restart=True)

    async def _execute_basket_close(self, result: str, restart: bool = False) -> None:
        """바스켓 전체 청산 (시장가). 거래소에 포지션이 남지 않은 것을 확인한 뒤 마감한다."""
        if self._cycling or not self._order_mgr or not self._tracker:
            return
        self._cycling = True
        try:
            for side, oid in list(self._pending.items()):
                if oid:
                    await self._order_mgr.cancel(oid)
                    self._pending[side] = ""

            st = shared.get_state()
            long_qty, short_qty = self._tracker.long_qty, self._tracker.short_qty
            if long_qty > 0 or short_qty > 0:
                closed = await self._order_mgr.close_all_market(long_qty, short_qty)
                for order in closed.values():
                    await self._commit(order)

            # 거래소 기준으로 실제로 비었는지 확인 (반영 지연을 고려해 한 번 더 재시도)
            flat = False
            for _ in range(3):
                await asyncio.sleep(_SYNC_QUIET_SEC)
                if await self._sync_positions(force=True) and self._tracker.is_flat:
                    flat = True
                    break
            if not flat:
                msg = f"[{self.symbol}] 전체 청산 후에도 거래소에 포지션이 남아 있습니다 — 바스켓을 유지합니다"
                async_logger.error(msg, "Strategy01")
                shared.set_error(msg)
                return

            if self._basket:
                await self._basket.close(result)
                self._basket_open = False

            from notifier import telegram_notifier
            telegram_notifier.notify_basket_close(result, st, self._basket)

            self._warn_sent = False
            async_logger.info(f"[{self.symbol}] 바스켓 청산 result={result}", "Strategy01")

            cur = shared.get_state()
            if restart and (cur.is_paused or not getattr(cur, "auto_reentry", True)):
                if not getattr(cur, "auto_reentry", True):
                    async_logger.info(
                        f"[{self.symbol}] 청산 후 자동 재진입 OFF — 매매 페이지에서 방향을 고를 때까지 대기",
                        "Strategy01",
                    )
                restart = False
            if restart:
                if self._trend_detector and result != "manual":
                    self._trend_detector.reset()
                await self._start_new_cycle()
            else:
                self._awaiting_entry = True
                shared.update_state(awaiting_entry=True, initial_direction="")
        except Exception as exc:
            async_logger.error(f"바스켓 청산 오류: {exc}", "Strategy01")
            shared.set_error(f"바스켓 청산 오류: {exc}")
        finally:
            self._cycling = False

    async def _start_new_cycle(self) -> None:
        """새 바스켓 사이클 시작"""
        if self._tracker:
            self._tracker.reset()
        if self._long_grid:
            self._long_grid.reset()
        if self._short_grid:
            self._short_grid.reset()

        self._reset_trail_book()
        self._prev_bar_close = 0.0
        self._bar_close = 0.0
        self._pending = {"long": "", "short": ""}
        await self._ensure_basket()

        self._entry_inflight = True
        self._awaiting_entry = False
        self.initial_direction = self._auto_entry_direction()
        shared.update_state(
            awaiting_entry=False,
            initial_direction=self.initial_direction,
            cmd_start_long=False,
            cmd_start_short=False,
        )
        try:
            if not await self._initial_entry():
                # 자동 재진입 실패 → 대시보드에서 방향을 다시 고를 수 있게 대기 상태로
                self._awaiting_entry = True
                shared.update_state(awaiting_entry=True, initial_direction="")
        finally:
            self._entry_inflight = False
