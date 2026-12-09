"""
그리드 + 마틴게일 양매매 핵심 로직
P&L 기준 그리드 — docs/strategy_01.md 참조

모든 주문은 실제 Bitget(실운영/데모)으로 전송되며, 체결 수량·평균가·수수료는
거래소(REST fetch_order / fetch_positions)가 알려준 값만 사용한다.
"""
from __future__ import annotations

import asyncio
import time
import uuid
from typing import Dict, Any, List, Optional

from core.exchange.bitget_rest import StrategyOrderMissing
from core.order.order_manager import NoPositionToClose
from strategies.base_strategy import BaseStrategy
from strategies.strategy_01_grid_martingale.basket_manager import BasketManager
from strategies.strategy_01_grid_martingale.trend_detector import (
    TrendDetector, TrendState, ReverseStage
)
from strategies.strategy_01_grid_martingale.config_defaults import get_defaults
from strategies.strategy_01_grid_martingale.entry_amount import (
    entry_notional,
    normalize_entry_unit,
)
from strategies.strategy_01_grid_martingale.reentry_move import (
    DEFAULT_REENTRY_TF,
    normalize_points,
    normalize_timeframe,
    reentry_side,
    wait_text,
)
from strategies.strategy_01_grid_martingale.even_break import (
    clamp_profit_floor,
    close_pnl_margin,
    even_break_price,
    extreme_cleared_even_break,
    lock_ratio_for_move,
    net_if_close,
    net_target_price,
    price_reached_avg_exit,
    ratchet_stop,
    slice_close_net,
    trail_armed,
)
from strategies.strategy_01_grid_martingale.position_stop import (
    WorkingStop,
    plan_exchange_stop,
)
from strategies.strategy_01_grid_martingale.hedge_cycle import (
    CycleView,
    Decision,
    adverse_allowed,
    chase_allowed,
    chase_price,
    counter_side_on_adverse_fill,
    decide,
    investment_loss_pct,
    lock_label,
    parse_knobs,
    partial_reduce_qty,
    price_distance,
)
from strategies.strategy_01_grid_martingale.resting_add import (
    RestPlan,
    plan_resting_add,
    price_through,
)
from core.exchange.bitget_ws_trade import OrderOutcomeUnknown
from core.exchange.order_norm import (
    derive_sides,
    execution_price,
    has_fill,
    is_bot_order,
    is_terminal,
)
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
# 거래소 스탑 수정이 거절되면 틱마다 다시 두드리지 않는다.
_STOP_RETRY_SEC = 1.0
# 거래소 마진 모드를 설정과 맞추는 주기(초).
_MARGIN_CHECK_SEC = 60.0


def _exchange_stop_unchanged(exc: BaseException) -> bool:
    """Bitget 25600. 호가로 맞춘 발동가가 이미 걸려 있는 스탑과 같다."""
    text = str(exc)
    return "25600" in text or "No changes made" in text
# 평균+설정%에 닿으면 이 비율만 먼저 익절하고, 잔량은 본전·트레일링으로 남긴다.
_AVG_EXIT_PARTIAL = 0.5
_REDUCE_REASON_KO = {
    "min_order": "축소 수량이 최소 주문 미만",
    "remain": "축소 후 잔량이 최소 주문 이하",
    "fee": "축소 수량이 최소 부분청산 이하",
    "full": "전량",
}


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
        self.margin_mode: str = shared.normalize_margin_mode(
            config.get("margin_mode", "isolated")
        ) or "isolated"
        self.investment: float = float(config.get("investment_usdt", 100.0))
        self.initial_direction: str = ""
        self._awaiting_entry: bool = True
        self.direction_tf: str = config.get("direction_tf", "5m")
        self.entry_tf: str = config.get("entry_tf", "1m")
        # 설정에 남은 값. 재진입 방향은 분봉이 아니라 청산가 대비 포인트로 정한다.
        self.reentry_tf: str = normalize_timeframe(config.get("reentry_tf")) or DEFAULT_REENTRY_TF
        self.reentry_points: float = normalize_points(config.get("reentry_points"))

        # 그리드 파라미터
        self.initial_lot: float = g.get("initial_lot") or defaults["initial_lot"]
        self.lot_multiplier: float = g.get("lot_multiplier", defaults["lot_multiplier"])
        # 첫 진입 금액(USDT). 단위는 cost-usdt(증거금, 기본) 또는 value-usdt(명목가치).
        # 0 이하면 주문하지 않는다 (initial_lot 으로 대체하지 않음).
        self.first_entry_usdt: float = float(g.get("first_entry_usdt") or 0.0)
        self.first_entry_unit: str = normalize_entry_unit(g.get("first_entry_unit"))
        self._lot_base: float = 0.0     # 1회차 명목가치 ÷ 가격 (단위 반올림 전 수량)
        self.base_interval: float = g.get("base_interval", defaults["base_interval"])
        # 이긴 쪽 추격·비중 이동 반복. 그리드(불리한 쪽) 간격과 따로 저장한다.
        self.winner_add_interval: float = float(
            g.get("winner_add_interval", defaults.get("winner_add_interval", 0.08)) or 0.08
        )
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
        # 트레일링 스탑 하나. 롱은 고점에서 평균가 쪽으로 되밀린 비율, 숏은 저점에서.
        self.trail_stop_pct: float = float(
            g.get("trail_stop_pct", defaults.get("trail_stop_pct", 0.70)) or 0.70
        )
        self.trail_activate_pct: float = float(
            g.get("trail_activate_pct", defaults["trail_activate_pct"])
        )
        # 평균 명목 대비 순익 비율. 0.01 이면 절반을 닫을 때 수수료를 뺀 순익이
        # 그 수량의 1% 이상이 되는 가격이다. 0 이면 끄고 따라가는 스탑만 쓴다.
        self.avg_exit_profit_pct: float = float(
            g.get("avg_exit_profit_pct", defaults["avg_exit_profit_pct"])
        )
        # 절반 익절은 이 금액(USDT) 이상의 순익일 때만. 0 이면 비율 목표만 본다.
        self.min_net_profit_usdt: float = float(
            g.get("min_net_profit_usdt", defaults.get("min_net_profit_usdt", 0.0)) or 0.0
        )
        self.chase_adds: bool = bool(g.get("chase_adds", defaults["chase_adds"]))
        self.adverse_martingale: bool = bool(
            g.get("adverse_martingale", defaults["adverse_martingale"])
        )
        # True 이면 예전처럼 따라가는 스탑이 반대 진입·비중 이동을 막는다. 기본은 끄다.
        self.trail_blocks_reverse: bool = bool(
            g.get("trail_blocks_reverse", defaults["trail_blocks_reverse"])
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
        self._leader: str = ""
        self._under_bars = {"long": 0, "short": 0}
        # 방향별 첫 체결 시각(ms). 이 시각이 들어 있는 방향봉은 본전 이탈로 세지 않는다.
        self._opened_ms = {"long": 0, "short": 0}
        # 거래소가 거절·취소한 post_only 가격. 같은 가격을 틱마다 다시 걸지 않는다.
        self._rejected_limit = {"long": 0.0, "short": 0.0}
        # 스탑 도달 로그를 같은 스탑에서 한 번만 남긴다.
        self._stop_logged = {"long": 0.0, "short": 0.0}
        self._scale_level: float = 0.0
        self._scale_winner: str = ""
        # 이 수량에서 이미 손익 마진을 넘긴 축소를 냈다. 잔량을 바로 또 자르지 않는다.
        self._paid_close_qty = {"long": 0.0, "short": 0.0}
        self._scale_defer_level: float = 0.0
        self._scale_defer_side: str = ""
        self._trail_hit = {"long": False, "short": False}
        self._trail_consumed = {"long": 0.0, "short": 0.0}
        self._lock_ratio = {"long": 0.0, "short": 0.0}
        self._chase_anchor = {"long": 0.0, "short": 0.0}
        # 평균+설정%에서 절반을 이미 익절한 방향. 잔량은 같은 가격에 다시 전량으로 닫지 않는다.
        self._avg_exit_banked = {"long": False, "short": False}
        self._resting = {
            "long": {"price": 0.0, "qty": 0.0, "kind": "", "status": ""},
            "short": {"price": 0.0, "qty": 0.0, "kind": "", "status": ""},
        }
        self._pending_kind = {"long": "", "short": ""}
        # 방향별 손실 물타기 체결 수. 추격(이익) 체결은 세지 않는다.
        self._adverse_fills = {"long": 0, "short": 0}
        # 첫 물타기 직후 반대 진입을 넣는 중. 그 체결이 다시 반대를 열지 않게 한다.
        self._counter_busy: bool = False
        self._next_margin_check = time.time() + _MARGIN_CHECK_SEC
        self._avg_exit_wait_logged = {"long": 0.0, "short": 0.0}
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
        self._block_adds: bool = False       # 청산이 끝나는 동안 늦게 도착한 추가 진입을 막는다
        self._commit_depth: int = 0          # 체결 반영 중에는 틱이 청산·재진입을 끼워 넣지 않는다
        self._entry_inflight: bool = False   # 첫 진입 주문 진행 중 (수량 반영 전 재시작 방지)
        self._suppress_auto_cycle: bool = False  # 수동 강제청산 시 자동 재진입 억제
        self._pending_reentry: bool = False      # 청산가 대비 포인트 이동을 기다리는 중
        self._reentry_anchor: float = 0.0        # 재진입을 재는 청산 가격
        self._ensure_kline: Any = None
        self._last_fill_ts: float = 0.0
        self._bg_tasks: set = set()

    @staticmethod
    def _blank_ex_stop() -> Dict[str, Any]:
        return {
            "order_id": "", "client_oid": "", "price": 0.0,
            "qty": 0.0, "avg": 0.0, "even_break": 0.0,
        }

    def _reset_trail_book(self) -> None:
        self._long_open_fee = 0.0
        self._short_open_fee = 0.0
        self._long_funding = 0.0
        self._short_funding = 0.0
        self._long_peak = 0.0
        self._short_peak = 0.0
        self._long_stop = 0.0
        self._short_stop = 0.0
        self._ex_stop = {
            "long": self._blank_ex_stop(),
            "short": self._blank_ex_stop(),
        }
        self._stop_busy = {"long": False, "short": False}
        self._stop_next_try = {"long": 0.0, "short": 0.0}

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
        self._trail_hit[side] = False
        self._trail_consumed[side] = 0.0
        self._lock_ratio[side] = 0.0
        self._chase_anchor[side] = 0.0
        self._avg_exit_banked[side] = False
        self._under_bars[side] = 0
        self._opened_ms[side] = 0
        self._rejected_limit[side] = 0.0
        self._stop_logged[side] = 0.0
        self._paid_close_qty[side] = 0.0
        self._pending_kind[side] = ""
        self._adverse_fills[side] = 0
        self._avg_exit_wait_logged[side] = 0.0
        self._resting[side] = {"price": 0.0, "qty": 0.0, "kind": "", "status": ""}
        # 전량이 비면 거래소 스탑도 남기지 않는다. 아이디를 지우기 전에 취소를 건다.
        if self._ex_stop.get(side, {}).get("order_id"):
            self._schedule_exchange_stop(side, 0.0, 0.0, 0.0, 0.0, 0.0)

    def _clear_shift(self) -> None:
        self._under_bars = {"long": 0, "short": 0}
        self._scale_level = 0.0
        self._scale_winner = ""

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
            cycle_status_ko=self._cycle_status_text(),
            initial_direction=self.initial_direction,
            first_entry_usdt=self.first_entry_usdt,
            first_entry_unit=self.first_entry_unit,
            lot_multiplier=float(self.lot_multiplier),
            min_order_qty=self._min_order_qty(),
            qty_step=self._qty_step(),
            auto_reentry=True,
            reentry_tf=self.reentry_tf,
            reentry_points=self.reentry_points,
        )
        self._request_kline(self.reentry_tf)
        first = (f"first={self.first_entry_usdt:g} {self.first_entry_unit}"
                 if self.first_entry_usdt > 0
                 else "첫 진입 금액 없음 — 진입하지 않음")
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
        shared.update_state(
            long_grid_price=0.0, short_grid_price=0.0,
            counter_side="", counter_price=0.0, counter_qty=0.0,
        )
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
        stop_filled = {"long": False, "short": False}
        for side, had in (("long", had_long), ("short", had_short)):
            if not had or self._qty(side) > 0:
                continue
            # 스탑 체결인지 먼저 본다. 그 다음에 장부를 지워야 주문 번호를 잃지 않는다.
            stop_filled[side] = await self._exchange_stop_was_filled(side)
            await self._cancel_resting(side)
            if stop_filled[side]:
                self._forget_exchange_stop(side)
            elif await self._cancel_exchange_stop(side) == "missing":
                self._forget_exchange_stop(side)
            self._reset_side_book(side)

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
                cycle_status_ko=self._cycle_status_text(),
                long_grid_price=0.0, short_grid_price=0.0,
                counter_side="", counter_price=0.0, counter_qty=0.0,
            )
            if reason == "start":
                async_logger.info(
                    f"[{self.symbol}] Bitget 포지션 없음 — 첫 진입 대기", "Strategy01",
                )

        # 운영 중 Bitget 에서 외부 청산되면 사이클을 끝내고 대기로 전환
        if (became_flat and not self._awaiting_entry and not self._cycling
                and not self._closing_side and reason != "start"):
            ours = stop_filled["long"] or stop_filled["short"]
            if ours:
                net = self._basket.net_pnl if self._basket else 0.0
                result = "tp" if net >= 0 else "sl"
                async_logger.info(
                    f"[{self.symbol}] 거래소 스탑 체결로 포지션이 비었습니다 — "
                    f"바스켓 마감({result}) 후 재진입 규칙을 따릅니다",
                    "Strategy01",
                )
                await self._execute_basket_close(result, restart=True)
            else:
                async_logger.warning(
                    f"[{self.symbol}] Bitget 포지션이 사라짐 ({reason or 'sync'}) "
                    f"— 외부 청산으로 간주, 대시보드 대기로 전환",
                    "Strategy01",
                )
                await self._execute_basket_close("manual", restart=False)

        return True

    def _cycle_status_text(self) -> str:
        """대시보드에 올릴 한 줄. Bitget 수량이 있으면 진행 중, 없으면 첫 진입 대기."""
        if self._pending_reentry:
            return self._reentry_wait_text()
        if self._tracker and not self._tracker.is_flat and not self._awaiting_entry:
            return "Bitget 기준으로 포지션 진행 중"
        if self._awaiting_entry:
            return "첫 진입 대기"
        return ""

    def _reentry_wait_text(self) -> str:
        return wait_text(self.reentry_points, self._reentry_anchor)

    def _exit_anchor_price(self) -> float:
        """청산 시점의 가격. 마지막 체결 틱이 있으면 그 값, 없으면 대시보드 현재가."""
        px = float(self._last_ticker_price or 0.0)
        if px <= 0:
            px = float(shared.get_state().last_price or 0.0)
        return px if px > 0 else 0.0

    def bind_kline_feed(self, ensure: Any) -> None:
        """매매 페이지에서 기준 타임프레임을 바꾸면 그 캔들을 구독한다."""
        self._ensure_kline = ensure

    def _request_kline(self, interval: str) -> None:
        fn = self._ensure_kline
        if not fn or not interval:
            return
        try:
            fn(interval)
        except Exception as exc:
            async_logger.warning(
                f"[{self.symbol}] {interval} 캔들 구독 실패: {exc}", "Strategy01",
            )

    async def _adopt_tracker_positions(
        self, positions: list, *, reason: str = "",
    ) -> None:
        """거래소 조회 결과를 이미 트래커에 반영한 뒤, 전략을 진입 중 상태로 연결한다."""
        if not self._tracker or self._tracker.is_flat:
            return
        # 방향은 조회 리스트가 아니라 이미 반영된 Bitget 수량으로 정한다.
        self.initial_direction = "long" if self._tracker.long_qty > 0 else "short"
        self._leader = self.initial_direction
        # 인수 시점의 방향봉은 진입 봉이다. 그 종가를 본전 이탈로 세지 않는다.
        now_ms = int(time.time() * 1000)
        if self._tracker.long_qty > 0 and self._opened_ms.get("long", 0) <= 0:
            self._opened_ms["long"] = now_ms
        if self._tracker.short_qty > 0 and self._opened_ms.get("short", 0) <= 0:
            self._opened_ms["short"] = now_ms
        primary_qty = (
            self._tracker.long_qty if self.initial_direction == "long"
            else self._tracker.short_qty
        )
        if primary_qty > 0 and self.first_entry_usdt > 0:
            # 남은 수량을 다음 랏의 기준으로 삼지 않는다. 금액의 명목가치를 유지한다.
            px = self._entry_price()
            if px > 0:
                self._lot_base = self._notional_usdt(self.first_entry_usdt) / px
        elif primary_qty > 0 and float(self.initial_lot or 0) <= 0:
            self.initial_lot = primary_qty
        self._awaiting_entry = False
        await self._ensure_basket()
        shared.update_state(
            awaiting_entry=False,
            initial_direction=self.initial_direction,
            leader_side=self._leader,
            cycle_status_ko=self._cycle_status_text(),
            hedge_phase="lead",
            next_action="wait",
            next_action_ko="포지션 유지",
        )
        ex_sides = [
            str(p.get("side")) for p in (positions or [])
            if p.get("side") in ("long", "short")
        ]
        for side, qty, avg, liq in (
            ("long", self._tracker.long_qty, self._tracker.long_avg_price, self._tracker.long_liq_price),
            ("short", self._tracker.short_qty, self._tracker.short_avg_price, self._tracker.short_liq_price),
        ):
            if qty <= 0:
                continue
            async_logger.info(
                f"[{self.symbol}] Bitget 포지션 연결({reason}) {side} "
                f"qty={qty} avg={avg} liq={liq} "
                f"조회={','.join(ex_sides) or side} — 전략을 이어서 진행",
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
                if now >= self._next_margin_check:
                    self._next_margin_check = now + _MARGIN_CHECK_SEC
                    await self._reconcile_margin_mode()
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

        knobs = str(getattr(st, "cmd_apply_strategy", "") or "")
        if knobs:
            shared.update_state(cmd_apply_strategy="")
            if self._apply_knobs(knobs):
                await self._rearm_adds()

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
                self._remember_entry_cost(amount)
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

    async def _reconcile_margin_mode(self) -> None:
        """계정 조회값과 관계없이 주문에 실을 마진 모드를 요청값으로 유지한다."""
        rest = self._rest
        if rest is None or not self.margin_mode:
            return
        set_mm = getattr(rest, "set_margin_mode", None)
        if set_mm is None:
            return
        try:
            await set_mm(self.symbol, self.margin_mode)
        except Exception as exc:
            async_logger.warning(
                f"[{self.symbol}] 주문 마진 모드 유지 실패: {exc}", "Strategy01",
            )
            return
        shared.update_state(margin_mode=self.margin_mode)

    async def _apply_margin_mode(self, mm: str) -> bool:
        """주문 marginMode 를 요청값으로 고정하고 진입을 진행한다.

        계정 심볼 설정이 다른 값으로 남아 있어도 진입을 막지 않는다.
        레버리지 요청이 거절된 경우에만 진입을 멈춘다.
        """
        self.margin_mode = mm
        rest = self._rest
        label = "격리(isolated)" if mm == "isolated" else "교차(cross)"
        lev_ok = True
        after = None
        try:
            if hasattr(rest, "margin_mode"):
                rest.margin_mode = mm
            if hasattr(rest, "set_margin_mode"):
                await rest.set_margin_mode(self.symbol, mm)
            if hasattr(rest, "set_leverage"):
                lev_ok = await rest.set_leverage(self.symbol, self.leverage, mm)
                lev_ok = lev_ok is not False
            fetch = getattr(rest, "fetch_margin_mode", None)
            if fetch is not None:
                after = await fetch(self.symbol)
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
            return False
        shared.update_state(margin_mode=mm, leverage=self.leverage)
        if after and after != mm:
            async_logger.warning(
                f"[{self.symbol}] 계정 마진 설정은 {after} 입니다. 주문은 요청한 {label}로 접수합니다.",
                "Strategy01",
            )
        else:
            async_logger.info(
                f"[{self.symbol}] 마진 모드 {label} 적용 (레버리지 {self.leverage}x)",
                "Strategy01",
            )
        return True

    async def _begin_entry(self, direction: str) -> None:
        self._pending_reentry = False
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
                shared.update_state(
                    awaiting_entry=True, initial_direction="",
                    cycle_status_ko=self._cycle_status_text(),
                )
            else:
                shared.update_state(cycle_status_ko=self._cycle_status_text())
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

    def _arm_reentry_wait(self) -> None:
        """자동 재진입이 허용된 청산 직후. 바로 시장가에 들어가지 않고 움직임을 기다린다."""
        self._entry_inflight = False
        self._pending_reentry = True
        self._awaiting_entry = True
        self.initial_direction = ""
        self._reentry_anchor = self._exit_anchor_price()
        text = self._reentry_wait_text()
        shared.update_state(
            awaiting_entry=True,
            initial_direction="",
            cycle_status_ko=text,
            next_action="wait",
            next_action_ko=text,
            hedge_phase="flat",
            reentry_tf=self.reentry_tf,
            reentry_points=self.reentry_points,
        )
        async_logger.info(f"[{self.symbol}] {text}", "Strategy01")

    async def _maybe_reenter_from_price(self, price: float) -> None:
        """청산가 대비 현재가가 설정 포인트 이상이면 그 방향으로 첫 진입한다."""
        if (not self._pending_reentry or self._entry_inflight or self._cycling
                or self._suppress_auto_cycle):
            return
        if not self._tracker or not self._tracker.is_flat:
            return
        st = shared.get_state()
        if st.is_paused or not getattr(st, "auto_reentry", True):
            return
        if price <= 0:
            return
        anchor = float(self._reentry_anchor or 0.0)
        if anchor <= 0:
            self._reentry_anchor = float(price)
            text = self._reentry_wait_text()
            shared.update_state(cycle_status_ko=text, next_action_ko=text)
            return
        side = reentry_side(price, anchor, self.reentry_points)
        if side not in ("long", "short"):
            return
        if (side == "long" and not self.use_long) or (side == "short" and not self.use_short):
            return
        delta = float(price) - anchor
        async_logger.info(
            f"[{self.symbol}] 청산가 {anchor:.4f} 대비 {delta:+.4f}포인트 "
            f"(기준 {self.reentry_points:g}) → {side} 재진입",
            "Strategy01",
        )
        await self._begin_entry(side)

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

    def _order_qty_unit(self) -> float:
        """부분 청산을 자를 최소 수량. 수량 단위와 최소 주문 중 큰 값."""
        step = self._qty_step()
        minimum = self._min_order_qty()
        if step > 0 and minimum > 0:
            return max(step, minimum)
        return step or minimum or 0.0

    def _entry_price(self) -> float:
        """진입 수량을 나눌 가격. 마지막 틱이 있으면 그 값, 없으면 공유 상태의 현재가."""
        return float(self._last_ticker_price or 0.0) or float(shared.get_state().last_price or 0.0)

    def _notional_usdt(self, usdt: float) -> float:
        """입력 금액을 지금 단위·레버리지의 명목가치(USDT)로 바꾼다."""
        return entry_notional(usdt, self.leverage, self.first_entry_unit)

    def _remember_entry_cost(self, amount: float) -> None:
        """지금 매매 페이지에 있는 USDT 금액을 다음 진입·추가의 기준으로 둔다.

        이전에 체결된 코인 수량은 기억하지 않는다. 가격이 있으면 명목가치 ÷ 가격으로
        마틴게일 기준 수량만 다시 잡는다.
        """
        try:
            self.first_entry_usdt = float(amount or 0.0)
        except (TypeError, ValueError):
            self.first_entry_usdt = 0.0
        if self.first_entry_usdt < 0:
            self.first_entry_usdt = 0.0
        shared.update_state(
            first_entry_usdt=self.first_entry_usdt,
            first_entry_unit=self.first_entry_unit,
        )
        px = self._entry_price()
        notional = self._notional_usdt(self.first_entry_usdt)
        if notional > 0 and px > 0:
            self._lot_base = notional / px
        else:
            self._lot_base = 0.0

    def _lot_from_usdt(self, usdt: float) -> float:
        """첫 진입 금액(USDT) → 현재가 기준 주문 수량. 실패하면 0 을 돌려주고 오류를 남긴다.

        cost-usdt 는 증거금이라 명목가치 = 금액 × 레버리지.
        value-usdt 는 명목가치라 수량 = 금액 ÷ 가격.
        """
        price = self._entry_price()
        if price <= 0:
            msg = f"[{self.symbol}] 현재가를 아직 받지 못해 첫 진입 수량을 계산할 수 없습니다"
            async_logger.error(msg, "Strategy01")
            shared.set_error(msg)
            return 0.0
        notional = self._notional_usdt(usdt)
        raw = notional / price
        min_fn = getattr(self._rest, "min_amount", None)
        min_qty = float(min_fn(self.symbol)) if min_fn else 0.0
        unit = self.first_entry_unit

        def _too_small(qty: float) -> float:
            base = self.symbol.split("/")[0]
            msg = (f"[{self.symbol}] 첫 진입 {unit} {usdt:g} USDT 는 너무 작습니다 "
                   f"(레버리지 {self.leverage}x, 명목 {notional:,.2f} USDT, "
                   f"현재가 {price:,.2f} 기준 {raw:.6f} {base} < 최소 주문 수량 {min_qty:g} {base} "
                   f"≈ 명목 {min_qty * price:,.2f} USDT). 금액을 늘려 주세요.")
            async_logger.error(msg, "Strategy01")
            shared.set_error(msg)
            return 0.0

        if min_qty > 0 and raw < min_qty:
            return _too_small(raw)
        self._lot_base = raw     # 마틴게일은 단위 반올림 전 수량을 기준으로 키운다 (반올림 손실이 누적되지 않게)
        step = self._qty_step()
        if step > 0:
            # 내림 대신 가장 가까운 수량 단위로 반올림
            qty = round(max(1, round(raw / step)) * step, 10)
            if qty < min_qty:
                return _too_small(raw)
            async_logger.info(
                f"[{self.symbol}] 첫 진입 {unit} {usdt:g} USDT "
                f"(레버리지 {self.leverage}x, 명목 {notional:,.2f}) ÷ {price:,.2f} = {raw:.6f} → "
                f"수량 {qty:g} (단위 {step:g}, 실제 명목 ≈ {qty * price:,.2f} USDT, "
                f"이후 마틴게일 ×{self.lot_multiplier})",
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
            f"[{self.symbol}] 첫 진입 {unit} {usdt:g} USDT "
            f"(레버리지 {self.leverage}x, 명목 {notional:,.2f}) ÷ {price:,.2f} → 수량 {qty:g} "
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
        amount = float(self.first_entry_usdt or 0.0)
        if amount <= 0:
            msg = (
                f"[{self.symbol}] 첫 진입 금액(USDT)이 없어 진입하지 않았습니다. "
                "매매 페이지의 첫 진입 금액을 1 USDT 이상으로 저장하면 "
                "cost-usdt 는 금액 × 레버리지, value-usdt 는 금액 그대로를 "
                "진입 시점 가격으로 나눠 수량을 넣습니다. "
                "코인 수량(initial_lot)으로 대신 주문하지 않습니다."
            )
            async_logger.error(msg, "Strategy01")
            shared.set_error(msg)
            return False
        lot = self._lot_from_usdt(amount)
        if lot <= 0:
            return False
        self.initial_lot = lot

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
        self._leader = side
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
        info = order.get("info") if isinstance(order.get("info"), dict) else {}
        raw_trade = str(info.get("tradeSide") or "").lower()
        if raw_trade not in ("open", "close"):
            raw_trade = ""
        raw_hold = str(info.get("posSide") or info.get("holdSide") or order.get("hold_side") or "").lower()
        if raw_hold not in ("long", "short"):
            raw_hold = ""
        try:
            # 기본값으로 박힌 open 을 힌트로 넘기면 헤지 청산(sell+long)이 덮인다.
            # tradeSide 가 원문에 있을 때만 힌트로 쓰고, 나머지는 clientOid 장부가 정한다.
            confirmed = await self._order_mgr.confirm(
                order_id,
                hold_side=raw_hold,
                trade_side=raw_trade,
                client_oid=str(order.get("client_oid") or ""),
            )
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
                px = float(self._resting[side].get("price") or 0)
                if px > 0:
                    self._rejected_limit[side] = px
                self._pending[side] = ""
                self._pending_kind[side] = ""
                self._resting[side] = {"price": 0.0, "qty": 0.0, "kind": "", "status": ""}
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

    def _sides_for_fill(self, order: Dict[str, Any]) -> tuple[str, str]:
        """보낸 주문의 open/close 가 조회 결과의 기본값(open)보다 우선한다.

        UTA 주문 조회에는 tradeSide 가 없고 reduceOnly 도 NO 라, 롱 청산(sell+long)이
        open 으로 들어오는 경우가 있다.
        """
        oid = str(order.get("order_id") or "")
        coid = str(order.get("client_oid") or "")
        mgr = self._order_mgr
        known = None
        if mgr is not None:
            known = getattr(mgr, "_meta", {}).get(oid)
            if not known and coid:
                known = getattr(mgr, "_by_client", {}).get(coid)
        if known and known[0] in ("long", "short") and known[1] in ("open", "close"):
            return known[0], known[1]
        info = order.get("info") if isinstance(order.get("info"), dict) else {}
        raw = str(info.get("tradeSide") or "").lower()
        trade = str(order.get("trade_side") or "")
        if raw in ("open", "close"):
            hinted = raw
        elif trade == "close":
            hinted = "close"
        else:
            hinted = ""
        hold = str(order.get("hold_side") or "")
        if hold not in ("long", "short"):
            hold = ""
        return derive_sides(order, hold, hinted)

    def _resolve_fill_price(self, order: Dict[str, Any]) -> tuple[float, bool]:
        """(체결가, 현재가로 임시 반영했는지).

        거래소 평균가가 있으면 그걸 쓴다. 없으면 마지막 체결가·마크를 임시로 쓰고,
        이후 포지션 동기화가 거래소 평균으로 고친다. 0 은 평단에 넣지 않는다.
        """
        price = execution_price(order)
        if price > 0:
            return price, False
        limit_px = float(order.get("price") or 0)
        if limit_px > 0 and str(order.get("order_type") or "").lower() == "limit":
            return limit_px, False
        st = shared.get_state()
        ref = self._last_ticker_price or float(st.mark_price or 0) or float(st.last_price or 0)
        if ref > 0:
            return ref, True
        return 0.0, True

    async def _apply_fill(self, order: Dict[str, Any]) -> None:
        order_id = str(order.get("order_id") or "")
        if not self._tracker or not self._order_mgr:
            return

        hold_side, trade_side = self._sides_for_fill(order)
        entries_before = self._entries(hold_side) if hold_side in ("long", "short") else 0
        add_kind = ""
        if hold_side in ("long", "short"):
            add_kind = str(order.get("_add_kind") or self._pending_kind.get(hold_side) or "")
        is_maker = bool(order.get("is_maker", False))
        fee = float(order.get("fee", 0) or 0)
        qty = float(order.get("cum_exec_qty") or 0)
        price, provisional = self._resolve_fill_price(order)
        if qty <= 0:
            return
        order = {
            **order,
            "hold_side": hold_side,
            "trade_side": trade_side,
            "avg_price": price,
        }

        self._last_fill_ts = time.time()
        for side, pid in self._pending.items():
            if pid and pid == order_id:
                self._pending[side] = ""

        if price <= 0 and trade_side != "close":
            async_logger.warning(
                f"[{self.symbol}] 체결 {hold_side.upper()} {trade_side} qty={qty} "
                f"체결가·현재가가 없어 평단에 넣지 않습니다. 포지션 조회로 맞춥니다. id={order_id}",
                "Strategy01",
            )
            self._spawn(self._delayed_sync())
            return

        booked: Optional[float] = None
        if trade_side == "close":
            booked = self._book_close(hold_side, qty, price, fee, is_maker)
            if booked is not None:
                order["realized_pnl"] = booked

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
        if trade_side == "open" and hold_side in ("long", "short"):
            # 첫 체결이 들어 있는 방향봉은 본전 이탈로 세지 않는다.
            if self._opened_ms.get(hold_side, 0) <= 0:
                self._opened_ms[hold_side] = int(time.time() * 1000)
            # 거래소 체결가가 있을 때만 추격 기준을 올린다. 현재가로 임시 반영한 값은
            # 포지션 동기화 뒤 본전(even-break)으로 다시 잡는다.
            if price > 0 and not provisional and self._pending_kind.get(hold_side) == "chase":
                self._chase_anchor[hold_side] = price
            # 추가 진입으로 평균이 바뀌면 새 평균의 +설정%에서 다시 절반을 익절할 수 있다.
            self._avg_exit_banked[hold_side] = False
            self._pending_kind[hold_side] = ""
            self._resting[hold_side] = {"price": 0.0, "qty": 0.0, "kind": "", "status": "filled"}
            self._rejected_limit[hold_side] = 0.0

        if self._basket and trade_side == "open":
            self._basket.record_fill(hold_side, 0.0, fee, is_maker)

        await self._order_mgr.record(order)

        price_note = " (거래소 체결가 없음 — 현재가로 임시 반영, 동기화 때 교정)" if provisional else ""
        pnl_note = ""
        if trade_side == "close" and booked is not None:
            pnl_note = f" pnl={booked - fee:+.4f}"
        async_logger.info(
            f"[{self.symbol}] 체결 {hold_side.upper()} {trade_side} qty={qty} "
            f"avg={price} fee={fee:.6f} {'maker' if is_maker else 'taker'}{pnl_note}{price_note} id={order_id}",
            "Strategy01",
        )

        # SharedState 업데이트
        from ui.state import append_order, note_fill_stats
        append_order(order)
        note_fill_stats(trade_side, booked, fee, is_maker)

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
        elif trade_side == "open" and hold_side in ("long", "short") and price > 0:
            await self._maybe_open_counter(hold_side, entries_before, add_kind, price)
            if add_kind == "adverse":
                self._adverse_fills[hold_side] = int(self._adverse_fills.get(hold_side, 0)) + 1

    def _first_loss_add_due(self, side: str) -> bool:
        """한쪽만 있고, 그 방향의 손실 물타기가 아직 없으면 첫 물타기를 남겨 둔다.

        방향봉 추세·눌림·stop_reverse_on_trend 와 상관없이 그 체결이 반대를 연다.
        """
        if side not in ("long", "short"):
            return False
        other = "short" if side == "long" else "long"
        if self._qty(side) <= 0 or self._qty(other) > 1e-12:
            return False
        if int(self._adverse_fills.get(side, 0)) > 0:
            return False
        if shared.get_state().is_paused:
            return False
        return self.use_short if other == "short" else self.use_long

    async def _maybe_open_counter(
        self, filled_side: str, entries_before: int, fill_kind: str, price: float,
    ) -> None:
        """첫 손실 물타기가 체결되면 반대 방향을 첫 진입 금액으로 연다.

        추격이 먼저 체결돼 진입 횟수가 늘어도, 손실 물타기가 처음이면 연다.
        방향봉 추세·눌림·stop_reverse_on_trend 는 보지 않는다.
        이미 양쪽이 있거나, 일시정지·반대 방향 끄기·투자금 한도면 넣지 않는다.
        """
        if self._counter_busy or not self.is_active or not self._tracker or price <= 0:
            return
        other = "short" if filled_side == "long" else "long"
        other_enabled = self.use_short if other == "short" else self.use_long
        lot = self._get_lot(1, price)
        extra = (lot * price / max(self.leverage, 1)) if lot > 0 else 0.0
        side = counter_side_on_adverse_fill(
            filled_side=filled_side,
            entries_before=entries_before,
            other_qty=self._qty(other),
            paused=bool(shared.get_state().is_paused),
            other_enabled=other_enabled,
            fill_kind=fill_kind,
            at_base_interval=True,
            long_margin=self._est_margin("long", price),
            short_margin=self._est_margin("short", price),
            extra_margin=extra,
            investment=float(self.investment or 0.0),
            adverse_before=int(self._adverse_fills.get(filled_side, 0)),
        )
        if not side:
            return
        self._counter_busy = True
        try:
            async_logger.info(
                f"[{self.symbol}] 첫 물타기 체결 — 반대 {side} 를 첫 진입 금액으로 "
                f"시장가 진입 lot={lot:g} ({self.first_entry_unit} {self.first_entry_usdt:g})",
                "Strategy01",
            )
            order = await self._safe_open(side, lot, None, False)
            if order is None:
                return
            await self._commit(order)
        finally:
            self._counter_busy = False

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

        if self._awaiting_entry and self._tracker and not self._tracker.is_flat:
            # 시작 동기화를 놓쳐도, Bitget 에 수량이 있으면 첫 진입 대기로 두지 않는다.
            self._pending_reentry = False
            await self._adopt_tracker_positions([], reason="ticker")
        if self._pending_reentry and self._tracker and self._tracker.is_flat:
            await self._maybe_reenter_from_price(price)
            return
        if self._awaiting_entry:
            return

        self._accrue_funding(price, ts)
        pnl_data = self._tracker.calculate_pnl(price) if price > 0 else {"basket_pnl": 0.0, "margin_loss_pct": 0.0}
        basket_pnl = pnl_data["basket_pnl"]

        if self._cycling:
            return

        # 변동성 중지는 신규 진입만 막는다. 손절·스탑은 틱에서 계속 본다.
        if self._risk and self._risk.check_volatility(price):
            self._risk.pause("급등락 감지")
            shared.update_state(is_paused=True)

        await self._advance_trail_stops(price)
        await self._on_price(price, basket_pnl)

    async def on_kline(self, interval: str, candles: List[Dict]) -> None:
        if not self.is_active or not candles:
            return
        if self._awaiting_entry:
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

        if interval != self.direction_tf or not self._trend_detector:
            return
        # 방향봉은 체제(눌림 vs 전환)만 갱신한다. 주문은 틱에서 미리 계산한 가격에 닿을 때 나간다.
        if not self._trend_detector.add_candle(last):
            return
        close = float(last.get("close") or 0)
        if close > 0:
            self._update_under_bars(close, int(last.get("ts") or 0))
        st = shared.get_state()
        self._trend_detector.update_exposure(st.long_margin - st.short_margin)
        stage = self._trend_detector.detect()
        async_logger.info(
            f"[{self.symbol}] 방향봉 {interval} stage={stage.name} "
            f"trend={self._trend_detector.trend.value} close={close}",
            "Strategy01",
        )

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
                    fee: float, is_maker: bool) -> Optional[float]:
        """청산 수량의 가격 손익(펀딩 배분 후, 수수료 전). 장부에 없으면 None."""
        if not self._tracker or side not in ("long", "short") or qty <= 0:
            return None
        if side == "long":
            before = self._tracker.long_qty
            avg = self._tracker.long_avg_price
            gross = (price - avg) * qty if avg > 0 and price > 0 else 0.0
        else:
            before = self._tracker.short_qty
            avg = self._tracker.short_avg_price
            gross = (avg - price) * qty if avg > 0 and price > 0 else 0.0
        if before <= 0:
            return None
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
        realized = gross - funding_share
        if self._basket:
            self._basket.record_realized(realized, fee, is_maker)
        return realized

    # ── 따라가는 스탑 ─────────────────────────────────────────────────────────

    async def _advance_trail_stops(self, price: float) -> None:
        """고점(저점)이 움직일 때마다 스탑을 올리고, 닿으면 그 방향을 청산한다."""
        if not self._tracker or not self._order_mgr or price <= 0:
            return
        if not self.profit_trail:
            for side in ("long", "short"):
                self._schedule_exchange_stop(side, 0.0, 0.0, 0.0, 0.0, price)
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
            self._trail_hit[side] = False
            self._schedule_exchange_stop(side, 0.0, 0.0, 0.0, 0.0, price)
            return
        move_pct = abs(peak - avg) / avg
        eb = even_break_price(
            side, avg, qty, open_fee, funding, self.taker_fee_rate,
        )
        # 평균+설정% 절반 익절 전에는 그 가격이 스탑의 바닥이다.
        # 수수료 본전만 넘긴 되돌림에는 미리 끊지 않고, 닿으면 _close_avg_exit 가 절반을 닫는다.
        # 절반을 남긴 뒤에는 바닥을 본전으로 내려 잔량을 트레일링으로 가져간다.
        exit_px = self._avg_exit_of(side)
        banked = bool(self._avg_exit_banked.get(side))
        if exit_px > 0 and price_reached_avg_exit(side, price, exit_px) and not banked:
            self._trail_hit[side] = False
            return
        raw_floor = eb if banked else (exit_px if exit_px > 0 else eb)
        floor = clamp_profit_floor(side, raw_floor, eb)
        cleared = extreme_cleared_even_break(side, peak, floor)
        if not trail_armed(move_pct, self.trail_activate_pct, stored) and not cleared:
            self._trail_hit[side] = False
            return
        # 매매 페이지 값 하나. 롱 60000·고점 62000·70% → 고점에서 상승분 30%를 내준 61400.
        if self.trail_stop_pct > 0:
            ratio = self.trail_stop_pct
        else:
            ratio = lock_ratio_for_move(
                move_pct, self.trail_large_profit_pct,
                self.trail_keep_large, self.trail_keep_small,
            )
        stop, hit = ratchet_stop(side, avg, peak, price, stored, ratio, floor)
        if side == "long":
            self._long_stop = stop
        else:
            self._short_stop = stop
        self._lock_ratio[side] = ratio
        consumed = self._trail_consumed.get(side, 0.0)
        # 같은 스탑으로 늦은 쪽을 이미 닫았으면, 고점이 더 가기 전에는 앞선 쪽을 닫지 않는다.
        self._trail_hit[side] = bool(hit) and not (consumed > 0 and abs(stop - consumed) <= max(avg * 1e-8, 1e-8))
        if stop > 0 and abs(stop - stored) > max(avg * 1e-8, 1e-8):
            async_logger.info(
                f"[{self.symbol}] {side} 스탑 {stop:.4f} "
                f"(평균 {avg:.4f}, 고점 {peak:.4f}, 잠금 {ratio*100:.2f}%, "
                f"바닥 {floor:.4f}, 수수료본전 {eb:.4f})",
                "Strategy01",
            )
        if hit and self._trail_hit[side]:
            # 같은 스탑에 머무는 동안은 한 줄만. 틱마다 같은 도달을 찍지 않는다.
            logged = self._stop_logged.get(side, 0.0)
            if logged <= 0 or abs(logged - stop) > max(abs(stop) * 1e-8, 1e-8):
                self._stop_logged[side] = stop
                async_logger.info(
                    f"[{self.symbol}] {side} 스탑 도달 가격={price:.4f} 스탑={stop:.4f} "
                    f"(청산은 이 틱의 비중 판단에서)",
                    "Strategy01",
                )
        elif not self._trail_hit[side]:
            self._stop_logged[side] = 0.0
        # 엔진 스탑과 같은 가격을 거래소에 둔다. 틱의 주문 루프에서는 기다리지 않는다.
        self._schedule_exchange_stop(side, stop, qty, avg, floor, price)

    def _schedule_exchange_stop(
        self,
        side: str,
        desired: float,
        qty: float,
        avg: float,
        even_break: float,
        market: float,
    ) -> None:
        """거래소 스탑을 걸거나 더 이익인 가격으로만 고친다. 같은 호가면 아무것도 안 한다."""
        if side not in ("long", "short"):
            return
        rest = getattr(self, "_rest", None)
        if rest is None or not hasattr(rest, "place_position_stop"):
            return
        desired = self._exchange_stop_price(side, desired, even_break)
        info = self._ex_stop.get(side) or self._blank_ex_stop()
        working: Optional[WorkingStop] = None
        if info.get("order_id") and float(info.get("price") or 0) > 0:
            working = WorkingStop(
                order_id=str(info.get("order_id") or ""),
                price=float(info.get("price") or 0),
                qty=float(info.get("qty") or 0),
                avg=float(info.get("avg") or 0),
                even_break=float(info.get("even_break") or 0),
            )
        eps = max(abs(avg or market or desired) * 1e-8, 1e-6)
        creep = max(abs(desired or market or avg) * 0.0001, eps)
        action = plan_exchange_stop(
            side, desired, market, qty, avg, even_break, working,
            eps=eps, creep=creep,
        )
        if action == "keep":
            return
        if self._stop_busy.get(side) or time.time() < self._stop_next_try.get(side, 0.0):
            return
        self._stop_busy[side] = True
        self._spawn(self._apply_exchange_stop(
            side, action, desired, qty, avg, even_break,
        ))

    async def _apply_exchange_stop(
        self,
        side: str,
        action: str,
        desired: float,
        qty: float,
        avg: float,
        even_break: float,
    ) -> None:
        try:
            rest = getattr(self, "_rest", None)
            if rest is None:
                return
            if action == "cancel":
                if await self._cancel_exchange_stop(side) == "missing":
                    self._forget_exchange_stop(side)
                return
            if action == "place":
                finder = getattr(rest, "find_position_stop", None)
                found = await finder(self.symbol, side) if finder else None
                if isinstance(found, dict) and found.get("order_id"):
                    self._remember_exchange_stop(
                        side, str(found.get("order_id") or ""),
                        str(found.get("client_oid") or ""),
                        float(found.get("trigger_price") or desired),
                        qty, avg, even_break,
                    )
                    return
                client_oid = f"tb_sl{uuid.uuid4().hex[:12]}"
                if self._order_mgr is not None:
                    self._order_mgr._by_client[client_oid] = (side, "close")
                placed = await rest.place_position_stop(
                    self.symbol, side, desired, client_oid, even_break=even_break,
                )
                order_id = str((placed or {}).get("order_id") or "")
                if not order_id:
                    raise RuntimeError("포지션 스탑 응답에 order_id 가 없습니다")
                trigger = float((placed or {}).get("trigger_price") or desired)
                if self._order_mgr is not None:
                    self._order_mgr._meta[order_id] = (side, "close")
                self._remember_exchange_stop(
                    side, order_id, str((placed or {}).get("client_oid") or client_oid),
                    trigger, qty, avg, even_break,
                )
                async_logger.info(
                    f"[{self.symbol}] {side} 거래소 스탑 {trigger:.4f} "
                    f"(본전 {even_break:.4f}, 수량 {qty})",
                    "Strategy01",
                )
                if self._qty(side) <= 0:
                    if await self._cancel_exchange_stop(side) == "missing":
                        self._forget_exchange_stop(side)
                return
            if action == "modify":
                info = self._ex_stop.get(side) or {}
                ok = await rest.modify_position_stop(
                    self.symbol,
                    str(info.get("order_id") or ""),
                    desired,
                    str(info.get("client_oid") or ""),
                    hold_side=side,
                    even_break=even_break,
                )
                if not ok:
                    self._forget_exchange_stop(side)
                    self._stop_next_try[side] = time.time() + _STOP_RETRY_SEC
                    return
                self._remember_exchange_stop(
                    side, str(info.get("order_id") or ""),
                    str(info.get("client_oid") or ""),
                    desired, qty, avg, even_break,
                )
                async_logger.info(
                    f"[{self.symbol}] {side} 거래소 스탑 수정 {desired:.4f} "
                    f"(본전 {even_break:.4f})",
                    "Strategy01",
                )
        except Exception as exc:
            if action == "modify" and _exchange_stop_unchanged(exc):
                info = self._ex_stop.get(side) or {}
                self._remember_exchange_stop(
                    side, str(info.get("order_id") or ""),
                    str(info.get("client_oid") or ""),
                    desired, qty, avg, even_break,
                )
                return
            async_logger.warning(
                f"[{self.symbol}] {side} 거래소 스탑 {action} 실패: {exc}",
                "Strategy01",
            )
            self._stop_next_try[side] = time.time() + _STOP_RETRY_SEC
        finally:
            self._stop_busy[side] = False

    def _exchange_stop_price(self, side: str, price: float, even_break: float) -> float:
        """Bitget 호가 단위로 맞춘 스탑 발동가. 맞출 수 없으면 계산값 그대로."""
        rest = getattr(self, "_rest", None)
        snap = getattr(rest, "stop_trigger_price", None)
        if snap is None or price <= 0:
            return price
        try:
            snapped = float(snap(self.symbol, side, price, even_break))
        except (TypeError, ValueError):
            return price
        return snapped if snapped > 0 else price

    def _remember_exchange_stop(
        self,
        side: str,
        order_id: str,
        client_oid: str,
        price: float,
        qty: float,
        avg: float,
        even_break: float,
    ) -> None:
        self._ex_stop[side] = {
            "order_id": order_id,
            "client_oid": client_oid,
            "price": price,
            "qty": qty,
            "avg": avg,
            "even_break": even_break,
        }

    def _forget_exchange_stop(self, side: str) -> None:
        if side in ("long", "short"):
            self._ex_stop[side] = self._blank_ex_stop()

    async def _cancel_exchange_stop(self, side: str) -> str:
        """cancelled | missing | failed | none.

        25575(이미 없는 스탑)는 여기서 경고하지 않는다. 포지션이 남아 있을 때만 호출 측이 경고한다.
        """
        info = dict(self._ex_stop.get(side) or {})
        oid = str(info.get("order_id") or "")
        coid = str(info.get("client_oid") or "")
        if not oid and not coid:
            self._forget_exchange_stop(side)
            return "none"
        rest = getattr(self, "_rest", None)
        cancel = getattr(rest, "cancel_position_stop", None) if rest is not None else None
        if cancel is None:
            self._forget_exchange_stop(side)
            return "none"
        try:
            ok = bool(await cancel(order_id=oid, client_oid=coid))
        except StrategyOrderMissing:
            return "missing"
        if ok:
            self._forget_exchange_stop(side)
            return "cancelled"
        self._stop_next_try[side] = time.time() + _STOP_RETRY_SEC
        return "failed"

    async def _cancel_exchange_stops(self) -> None:
        for side in ("long", "short"):
            if await self._cancel_exchange_stop(side) == "missing":
                self._forget_exchange_stop(side)

    async def _exchange_side_qty(self, side: str) -> Optional[float]:
        """거래소에 남은 해당 방향 수량. 조회 실패는 None."""
        rest = getattr(self, "_rest", None)
        fetch = getattr(rest, "fetch_positions", None) if rest is not None else None
        if fetch is None:
            return None
        try:
            positions = await fetch(self.symbol)
        except Exception:
            return None
        qty = 0.0
        for row in positions or []:
            if str(row.get("side") or "") == side:
                qty += float(row.get("qty") or 0)
        return qty

    async def _finish_stop_already_closed(self, side: str) -> None:
        """거래소 스탑이 이미 포지션을 닫았다. 실패로 남기지 않고 바스켓을 마감한다.

        자동 재진입이 켜져 있으면 바로 시장가에 들어가지 않고, 청산가 대비
        포인트 대기로 넘긴다.
        """
        async_logger.info(
            f"[{self.symbol}] {side} 거래소 스탑이 이미 청산함",
            "Strategy01",
        )
        self._forget_exchange_stop(side)
        self._closing_side = True
        try:
            await self._sync_positions(force=True)
        finally:
            self._closing_side = False
        if (
            self._tracker is not None
            and self._tracker.is_flat
            and not self._suppress_auto_cycle
            and not self._cycling
            and not self._awaiting_entry
        ):
            net = self._basket.net_pnl if self._basket else 0.0
            result = "tp" if net >= 0 else "sl"
            await self._execute_basket_close(result, restart=True)

    async def _exchange_stop_status(self, side: str) -> str:
        """filled | cancelled | pending | unknown | '' (주문 번호 없음·조회 실패)."""
        info = self._ex_stop.get(side) or {}
        oid = str(info.get("order_id") or "")
        if not oid:
            return ""
        rest = getattr(self, "_rest", None)
        fn = getattr(rest, "position_stop_status", None) if rest is not None else None
        if fn is None:
            return ""
        try:
            return str(await fn(oid, self.symbol) or "")
        except TypeError:
            try:
                return str(await fn(oid) or "")
            except Exception as exc:
                async_logger.warning(
                    f"[{self.symbol}] {side} 거래소 스탑 상태 조회 실패: {exc}",
                    "Strategy01",
                )
                return ""
        except Exception as exc:
            async_logger.warning(
                f"[{self.symbol}] {side} 거래소 스탑 상태 조회 실패: {exc}",
                "Strategy01",
            )
            return ""

    async def _exchange_stop_was_filled(self, side: str) -> bool:
        return await self._exchange_stop_status(side) == "filled"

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

    def _adds_hold(self) -> bool:
        """청산·재진입 대기·무포지션이면 그리드 추가를 내지 않는다."""
        if (self._block_adds or self._cycling or self._closing_side
                or self._awaiting_entry or self._pending_reentry):
            return True
        return not self._tracker or self._tracker.is_flat

    def _avg_exit_of(self, side: str) -> float:
        """절반을 닫았을 때 순익이 목표에 닿는 가격.

        목표는 그 수량 명목의 avg_exit_profit_pct 와 min_net_profit_usdt 중 큰 값이다.
        이미 낸 진입 수수료·펀딩과 앞으로 낼 테이커 청산 수수료를 뺀다.
        그 가격은 순 본전보다 손실 쪽에 두지 않는다.
        """
        qty = self._qty(side)
        avg = self._avg(side)
        if side not in ("long", "short") or qty <= 0 or avg <= 0 or self.avg_exit_profit_pct <= 0:
            return 0.0
        if side == "long":
            fee, funding = self._long_open_fee, self._long_funding
        else:
            fee, funding = self._short_open_fee, self._short_funding
        cut = qty * _AVG_EXIT_PARTIAL
        if cut <= 0:
            cut = qty
        share = min(1.0, cut / qty)
        target = max(avg * cut * self.avg_exit_profit_pct, self.min_net_profit_usdt)
        price = net_target_price(
            side, avg, cut, fee * share, funding * share, self.taker_fee_rate, target,
        )
        eb = even_break_price(side, avg, qty, fee, funding, self.taker_fee_rate)
        return clamp_profit_floor(side, price, eb)

    async def _close_avg_exit(self, price: float) -> bool:
        """평균가에서 설정 비율만큼 이익인 가격에 닿으면 그 방향의 절반을 먼저 익절한다.

        잔량은 본전을 바닥으로 한 트레일링으로 남긴다. 같은 평균에서 절반을 이미
        익절한 방향은 그 가격에 다시 전량으로 닫지 않는다.
        절반이 최소 주문 미만이거나, 남길 잔량이 최소 이하이거나, 절반이 최소
        부분청산 이하면 그 방향은 전량으로 정리한다.
        """
        if self.avg_exit_profit_pct <= 0 or not self._tracker or self._closing_side:
            return False
        for side in ("long", "short"):
            if self._avg_exit_banked.get(side):
                continue
            qty = self._qty(side)
            avg = self._avg(side)
            exit_px = self._avg_exit_of(side)
            if qty <= 0 or not price_reached_avg_exit(side, price, exit_px):
                continue
            cut, why = partial_reduce_qty(qty, _AVG_EXIT_PARTIAL, self._order_qty_unit())
            if cut <= 0:
                continue
            net = self._slice_net(side, price, cut)
            if net + 1e-9 < self.min_net_profit_usdt:
                logged = self._avg_exit_wait_logged.get(side, 0.0)
                if logged <= 0 or abs(logged - price) > max(abs(price) * 1e-4, 1e-6):
                    self._avg_exit_wait_logged[side] = price
                    async_logger.info(
                        f"[{self.symbol}] {side} 평균+{self.avg_exit_profit_pct * 100:.2f}% "
                        f"절반 익절 보류. 순익 {net:+.4f} 가 최소 "
                        f"{self.min_net_profit_usdt:.4f} USDT 미만 "
                        f"(가격 {price:.4f})",
                        "Strategy01",
                    )
                continue
            self._avg_exit_wait_logged[side] = 0.0
            if why == "partial":
                async_logger.info(
                    f"[{self.symbol}] {side} 평균+{self.avg_exit_profit_pct * 100:.2f}% "
                    f"절반 익절 {cut:.6f}/{qty:.6f} "
                    f"가격={price:.4f} 평균={avg:.4f} 청산가={exit_px:.4f} "
                    f"순익={net:+.4f} — 잔량은 본전·트레일링",
                    "Strategy01",
                )
            else:
                async_logger.info(
                    f"[{self.symbol}] {side} 평균+{self.avg_exit_profit_pct * 100:.2f}% 전량 청산 "
                    f"{cut:.6f} ({_REDUCE_REASON_KO.get(why, why)}) "
                    f"가격={price:.4f} 평균={avg:.4f} 청산가={exit_px:.4f} 순익={net:+.4f}",
                    "Strategy01",
                )
            await self._close_side(side, cut, price)
            left = self._qty(side)
            # 청산이 실제로 수량을 줄였을 때만 잔량을 본전·트레일링으로 넘긴다.
            # 주문이 거절되면 다음 틱에 절반 익절을 다시 시도한다.
            if why == "partial" and 0 < left < qty - 1e-12:
                self._avg_exit_banked[side] = True
                if self.profit_trail:
                    await self._advance_side_stop(side, price)
            return True
        return False

    async def _close_side(self, side: str, qty: float, price: float) -> None:
        """한 방향을 시장가로 청산한다 (거래소 체결값으로 정산)."""
        if not self._tracker or not self._order_mgr:
            return
        # 청산 도중 이미 떠 있던 추가 진입 태스크가 주문을 넣지 못하게 먼저 막는다.
        self._closing_side = True
        self._block_adds = True
        try:
            await self._close_side_body(side, qty, price)
        finally:
            self._block_adds = False
            self._closing_side = False

    async def _close_side_body(self, side: str, qty: float, price: float) -> None:
        before = self._tracker.long_qty if side == "long" else self._tracker.short_qty
        # 청산 중에 걸려 있던 추가 지정가가 체결되면 수량이 다시 늘어난다.
        await self._cancel_resting(side)
        held = self._tracker.long_qty if side == "long" else self._tracker.short_qty
        if held <= 0 or qty <= 0:
            return
        if before > 0 and qty >= before * 0.99:
            qty = held
        close_qty = min(held, qty)
        if held - close_qty <= max(held * 1e-6, 1e-8):
            close_qty = held
        close_qty = round(close_qty, 8)
        if close_qty <= 0:
            return
        # 스탑이 이미 체결됐으면 시장가를 또 넣지 않는다.
        if await self._exchange_stop_was_filled(side):
            await self._finish_stop_already_closed(side)
            return
        # 우리 시장가 청산과 거래소 스탑이 다음 진입에 남지 않게 먼저 걷는다.
        # 25575 로 스탑 번호가 없으면, 포지션이 이미 없을 때만 '이미 청산함'으로 마감한다.
        stop_state = await self._cancel_exchange_stop(side)
        if stop_state == "missing":
            ex_qty = await self._exchange_side_qty(side)
            if ex_qty is not None and ex_qty <= 0:
                await self._finish_stop_already_closed(side)
                return
            if ex_qty is not None and ex_qty > 0:
                async_logger.warning(
                    f"[{self.symbol}] {side} 포지션 스탑 취소 실패: "
                    "주문 번호가 없는데 포지션이 남아 있습니다",
                    "Strategy01",
                )
            self._forget_exchange_stop(side)
        # 체결 응답 전에 거래소 포지션이 먼저 0 이 된다. 그 사이 동기화가
        # 우리 청산을 외부 청산으로 보면 자동 재진입이 끊긴다.
        follow_stop = False
        self._closing_side = True
        try:
            try:
                if side == "long":
                    order = await self._order_mgr.close_long(close_qty, None, use_maker=False)
                else:
                    order = await self._order_mgr.close_short(close_qty, None, use_maker=False)
            except NoPositionToClose:
                ex_qty = await self._exchange_side_qty(side)
                if ex_qty is not None and ex_qty > 0:
                    msg = f"{side} 청산 주문 실패: 포지션이 남아 있는데 청산이 거절되었습니다"
                    async_logger.error(f"[{self.symbol}] {msg}", "Strategy01")
                    shared.set_error(msg)
                    await self._sync_positions(force=True)
                else:
                    follow_stop = True
            except Exception as exc:
                shared.set_error(f"{side} 청산 주문 실패: {exc}")
                # 같은 틱에서 계속 재시도하지 않도록 스탑 상태를 유지한 채 다음 봉에 재확인
                await self._sync_positions(force=True)
            else:
                await self._commit(order)
        finally:
            self._closing_side = False
        if follow_stop:
            await self._finish_stop_already_closed(side)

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
        """N회차 마틴게일 랏.

        N회차 명목가치 = 첫 진입 금액의 명목가치 × 배수^(N-1).
        cost-usdt 면 명목가치는 금액 × 레버리지, value-usdt 면 금액 그대로다.
        가격이 없으면 1회차 수량(반올림 전)을 기준으로 키운다.
        금액이 없으면 0 을 반환하고 initial_lot 으로 대체하지 않는다.
        """
        if float(self.first_entry_usdt or 0.0) <= 0:
            return 0.0
        mult_n = self.lot_multiplier ** (entry_no - 1)
        px = float(price or 0.0)
        if px > 0:
            raw = self._notional_usdt(self.first_entry_usdt) * mult_n / px
        elif self._lot_base > 0:
            raw = self._lot_base * mult_n
        else:
            return 0.0
        step = self._qty_step()
        if step > 0:
            return round(max(1, round(raw / step)) * step, 10)
        return raw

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

    def _qty(self, side: str) -> float:
        if not self._tracker:
            return 0.0
        return self._tracker.long_qty if side == "long" else self._tracker.short_qty

    def _avg(self, side: str) -> float:
        if not self._tracker:
            return 0.0
        return self._tracker.long_avg_price if side == "long" else self._tracker.short_avg_price

    def _entries(self, side: str) -> int:
        if not self._tracker:
            return 0
        return self._tracker.long_entries if side == "long" else self._tracker.short_entries

    def _stop_of(self, side: str) -> float:
        if side == "long":
            return self._long_stop
        if side == "short":
            return self._short_stop
        return 0.0

    def _even_break_of(self, side: str) -> float:
        if not self._tracker or side not in ("long", "short"):
            return 0.0
        qty = self._qty(side)
        avg = self._avg(side)
        if side == "long":
            fee, funding = self._long_open_fee, self._long_funding
        else:
            fee, funding = self._short_open_fee, self._short_funding
        return even_break_price(side, avg, qty, fee, funding, self.taker_fee_rate)

    def _net_of(self, side: str, price: float) -> float:
        if side == "long":
            fee, funding = self._long_open_fee, self._long_funding
        else:
            fee, funding = self._short_open_fee, self._short_funding
        return net_if_close(
            side, price, self._avg(side), self._qty(side), fee, funding, self.taker_fee_rate,
        )

    def _slice_net(self, side: str, price: float, cut: float) -> float:
        if side == "long":
            fee, funding = self._long_open_fee, self._long_funding
        else:
            fee, funding = self._short_open_fee, self._short_funding
        return slice_close_net(
            side, price, self._avg(side), self._qty(side), cut,
            fee, funding, self.taker_fee_rate,
        )

    def _scale_cut(self, side: str) -> tuple[float, float, str]:
        qty = self._qty(side)
        cut, why = partial_reduce_qty(qty, self.partial_close_ratio, self._order_qty_unit())
        return qty, cut, why

    async def _try_reduce_loser(self, loser: str, price: float) -> str:
        """진 쪽 축소. 반환: closed / wait / held.

        지금 가격의 순손익이 마진(명목의 0.40%) 미만이면 시장가로 닫지 않는다.
        그 아래로 체결되면 손익이 -0.7~-0.9 로 남는다.
        """
        if loser not in ("long", "short") or price <= 0:
            return "held"
        qty, cut, why = self._scale_cut(loser)
        if cut <= 0 or qty <= 0:
            return "held"
        if qty <= float(self._paid_close_qty.get(loser, 0.0)) + 1e-12:
            return "held"
        net = self._slice_net(loser, price, cut)
        margin = close_pnl_margin(price * cut)
        if net < margin:
            return "wait"
        if why == "partial":
            async_logger.info(
                f"[{self.symbol}] 비중 이동 — {loser} {cut:.6f} 축소 "
                f"(비율 {self.partial_close_ratio:.2f}, 보유 {qty:.6f}, "
                f"예상손익 {net:+.4f}, 마진 {margin:.4f})",
                "Strategy01",
            )
        else:
            async_logger.info(
                f"[{self.symbol}] 비중 이동 — {loser} 전량 {cut:.6f} 청산 "
                f"({_REDUCE_REASON_KO.get(why, why)}, "
                f"비율 {self.partial_close_ratio:.2f} 로는 {qty * self.partial_close_ratio:.6f}, "
                f"예상손익 {net:+.4f}, 마진 {margin:.4f})",
                "Strategy01",
            )
        self._paid_close_qty[loser] = qty
        await self._close_side(loser, cut, price)
        if self._qty(loser) >= qty - 1e-12:
            self._paid_close_qty[loser] = 0.0
        return "closed"

    def _log_scale_defer(self, loser: str, price: float) -> None:
        level = self._scale_level
        if (
            self._scale_defer_side == loser
            and abs(self._scale_defer_level - level) <= max(abs(level) * 1e-8, 1e-6)
        ):
            return
        self._scale_defer_side = loser
        self._scale_defer_level = level
        _qty, cut, _why = self._scale_cut(loser)
        if cut <= 0:
            return
        net = self._slice_net(loser, price, cut)
        margin = close_pnl_margin(price * cut)
        async_logger.info(
            f"[{self.symbol}] 비중 이동 — {loser} 축소 보류. "
            f"지금 닫으면 손익 {net:+.4f}, 마진 {margin:.4f} 이상일 때 닫습니다 "
            f"(가격 {price:.4f})",
            "Strategy01",
        )

    def _est_margin(self, side: str, price: float) -> float:
        qty = self._qty(side)
        px = price if price > 0 else self._avg(side)
        if qty <= 0 or px <= 0:
            return 0.0
        return qty * px / max(self.leverage, 1)

    def _combined_pnl(self, unrealized: float, price: float) -> float:
        """실현(수수료 차감) + 미실현 − 남은 청산 수수료 − 아직 안 정산한 펀딩."""
        realized = self._basket.net_pnl if self._basket else 0.0
        funding = self._long_funding + self._short_funding
        close_fee = 0.0
        if price > 0 and self.taker_fee_rate > 0:
            close_fee = (self._qty("long") + self._qty("short")) * price * self.taker_fee_rate
        return realized + unrealized - funding - close_fee

    def _next_add_margin(self, price: float) -> float:
        side = self._scale_winner or self._leader or "long"
        n = self._entries(side) + 1
        if n < 1:
            n = 1
        lot = self._get_lot(n, price)
        if lot <= 0 or price <= 0:
            return 0.0
        return lot * price / max(self.leverage, 1)

    def _view(self, price: float, combined: float, scale_hit: bool) -> CycleView:
        st = shared.get_state()
        det = self._trend_detector
        return CycleView(
            price=price,
            long_qty=self._qty("long"),
            short_qty=self._qty("short"),
            long_entries=self._entries("long"),
            short_entries=self._entries("short"),
            long_margin=self._est_margin("long", price),
            short_margin=self._est_margin("short", price),
            long_net=self._net_of("long", price),
            short_net=self._net_of("short", price),
            under_long=self._under_bars["long"],
            under_short=self._under_bars["short"],
            confirm_bars=self.confirm_bars,
            stage=det.stage_name if det else "none",
            trend=det.trend.value if det else "neutral",
            partial_close_ratio=self.partial_close_ratio,
            max_entries=self.max_entries,
            chase_adds=self.chase_adds,
            adverse_martingale=self.adverse_martingale,
            trail_blocks_reverse=self.trail_blocks_reverse,
            long_trail_hit=self._trail_hit["long"],
            short_trail_hit=self._trail_hit["short"],
            long_trail_consumed=False,
            short_trail_consumed=False,
            long_chase_hit=False,
            short_chase_hit=False,
            long_adverse_hit=False,
            short_adverse_hit=False,
            combined_pnl=combined,
            investment=self.investment,
            basket_sl=self.basket_sl,
            basket_tp=self.basket_tp,
            max_loss_pct=self._risk.max_loss_pct if self._risk else 0.30,
            winner_add_margin=self._next_add_margin(price),
            paused=bool(st.is_paused),
            use_long=self.use_long,
            use_short=self.use_short,
            scale_hit=scale_hit,
            reversal_blocked=bool(self._risk and self._risk.check_reversal_limit()),
        )

    def _scale_price_hit(self, price: float) -> bool:
        level = self._scale_level
        winner = self._scale_winner
        if level <= 0 or winner not in ("long", "short") or price <= 0:
            return False
        if winner == "long":
            return price >= level
        return price <= level

    def _advance_scale_arm(self, winner: str, price: float) -> None:
        """한 틱에 한 스텝만. 다음은 이긴 방향으로 그리드 한 칸."""
        if winner not in ("long", "short") or price <= 0:
            return
        dist = price_distance(self.winner_add_interval, self.leverage)
        self._scale_winner = winner
        if dist <= 0:
            self._scale_level = 0.0
            return
        self._scale_level = price * (1.0 + dist) if winner == "long" else price * (1.0 - dist)

    def _arm_initial_scale(self, winner: str, loser: str, price: float) -> None:
        """비중 이동의 첫 가격. 본전 밖 종가만으로 바로 옮기지 않는다.

        진 쪽 본전(수수료 포함)에서 이긴 쪽 간격 한 칸 더 불리해져야 한다.
        롱이 진 쪽이면 본전 아래 한 칸, 숏이 진 쪽이면 본전 위 한 칸.
        """
        if winner not in ("long", "short") or price <= 0:
            return
        dist = price_distance(self.winner_add_interval, self.leverage)
        anchor = self._even_break_of(loser) if loser in ("long", "short") else 0.0
        if anchor <= 0:
            anchor = price
        self._scale_winner = winner
        if dist <= 0:
            self._scale_level = 0.0
            return
        if winner == "long":
            self._scale_level = anchor * (1.0 + dist)
        else:
            self._scale_level = anchor * (1.0 - dist)

    @staticmethod
    def _tf_ms(interval: str) -> int:
        text = (interval or "").strip()
        if len(text) < 2:
            return 0
        unit = text[-1].upper()
        try:
            val = int(text[:-1])
        except ValueError:
            return 0
        if val <= 0:
            return 0
        return val * {"M": 60_000, "H": 3_600_000, "D": 86_400_000}.get(unit, 0)

    def _bar_is_entry_bar(self, side: str, bar_open_ms: int) -> bool:
        """진입 시각이 들어 있는 봉, 그리고 진입 전에 이미 닫힌 봉."""
        opened = int(self._opened_ms.get(side, 0) or 0)
        if opened <= 0 or bar_open_ms <= 0:
            return False
        dur = self._tf_ms(self.direction_tf)
        if dur <= 0:
            return bar_open_ms <= opened
        bar_end = bar_open_ms + dur
        if bar_end <= opened:
            return True
        return bar_open_ms <= opened < bar_end

    def _update_under_bars(self, close: float, bar_open_ms: int = 0) -> None:
        """방향봉 종가가 본전 밖이면 카운트. 안으로 돌아오면 0. 틱으로는 세지 않는다.

        진입이 들어 있는 봉(체결 직후 같은 종가)은 세지 않는다.
        """
        for side in ("long", "short"):
            if self._qty(side) <= 0 or close <= 0:
                self._under_bars[side] = 0
                continue
            if self._bar_is_entry_bar(side, bar_open_ms):
                continue
            eb = self._even_break_of(side)
            if eb <= 0:
                self._under_bars[side] = 0
                continue
            under = close < eb if side == "long" else close > eb
            self._under_bars[side] = self._under_bars[side] + 1 if under else 0

    def _arm_grids(self, price: float) -> None:
        if not self._tracker:
            return
        if self._cycling or self._awaiting_entry:
            for side in ("long", "short"):
                grid = self._long_grid if side == "long" else self._short_grid
                if grid:
                    grid.disarm()
                self._publish_grid_price(side, 0.0)
            return
        both_open = self._qty("long") > 0 and self._qty("short") > 0
        for side in ("long", "short"):
            enabled, qty, avg, entries, grid = self._side_book(side)
            if not grid:
                continue
            # 양쪽이 열린 뒤에는 손실 쪽 물타기 가격을 두지 않는다.
            if (
                enabled and qty > 0 and avg > 0 and entries < self.max_entries
                and not both_open
            ):
                level = grid.arm(avg, self._get_interval_pct(entries + 1))
            else:
                grid.disarm()
                level = 0.0
            self._publish_grid_price(side, level)

    def _planned_counter(self, price: float, view: CycleView, shift: bool) -> tuple[str, float, float]:
        """한쪽만 있을 때, 다음 첫 손실 추가가 체결되면 열 반대 방향.

        가격은 그 손실 추가 가격이다. 반대는 지정가로 미리 두지 않고 체결 뒤 시장가다.
        """
        long_open = self._qty("long") > 0
        short_open = self._qty("short") > 0
        if long_open == short_open:
            return "", 0.0, 0.0
        held = "long" if long_open else "short"
        other = "short" if held == "long" else "long"
        if not adverse_allowed(view, held, shift):
            return "", 0.0, 0.0
        grid = self._long_grid if held == "long" else self._short_grid
        level = float(grid.level if grid else 0.0)
        if level <= 0:
            return "", 0.0, 0.0
        entries = self._entries(held)
        lot = self._get_lot(1, price if price > 0 else level)
        px = price if price > 0 else level
        extra = (lot * px / max(self.leverage, 1)) if lot > 0 and px > 0 else 0.0
        side = counter_side_on_adverse_fill(
            filled_side=held,
            entries_before=entries,
            other_qty=self._qty(other),
            paused=bool(view.paused),
            other_enabled=self.use_short if other == "short" else self.use_long,
            fill_kind="adverse",
            at_base_interval=True,
            long_margin=self._est_margin("long", price),
            short_margin=self._est_margin("short", price),
            extra_margin=extra,
            investment=float(self.investment or 0.0),
            adverse_before=int(self._adverse_fills.get(held, 0)),
        )
        if not side:
            return "", 0.0, 0.0
        return side, level, lot

    def _chase_level(self, side: str) -> float:
        anchor = self._chase_anchor.get(side, 0.0)
        if anchor <= 0:
            anchor = self._even_break_of(side)
        if anchor <= 0:
            return 0.0
        return chase_price(side, anchor, self.winner_add_interval, self.leverage)

    def _resting_plan(self, side: str, price: float, view: CycleView, shift: bool, winner: str, net_with: bool) -> RestPlan:
        st = shared.get_state()
        grid = self._long_grid if side == "long" else self._short_grid
        level = grid.level if grid else 0.0
        entries = self._entries(side)
        next_n = entries + 1 if entries > 0 else (2 if self._qty(side) > 0 else 1)
        qty = self._get_lot(next_n, price) if level > 0 else 0.0
        adv_ok = adverse_allowed(
            view, side, shift, keep_first_loss=self._first_loss_add_due(side),
        ) and level > 0 and qty > 0
        ch_level = self._chase_level(side)
        ch_qty = self._get_lot(max(1, entries + 1), price) if ch_level > 0 else 0.0
        ch_ok = chase_allowed(view, side, winner, shift, net_with) and ch_level > 0 and ch_qty > 0
        resting = self._resting[side]
        has = bool(self._pending.get(side))
        return plan_resting_add(
            adverse_allowed=adv_ok,
            adverse_level=level,
            adverse_qty=qty,
            adverse_through=price_through(
                side, level, price, st.bid_price, st.ask_price, kind="adverse",
            ),
            chase_allowed=ch_ok,
            chase_level=ch_level,
            chase_qty=ch_qty,
            chase_through=price_through(
                side, ch_level, price, st.bid_price, st.ask_price, kind="chase",
            ),
            has_resting=has,
            resting_kind=str(resting.get("kind") or ""),
            resting_price=float(resting.get("price") or 0.0),
            resting_qty=float(resting.get("qty") or 0.0),
            side=side,
            last=price,
            bid=float(st.bid_price or 0.0),
            ask=float(st.ask_price or 0.0),
        )

    async def _on_price(self, price: float, unrealized: float) -> None:
        """스탑·익절·손절·비중 이동·추가 주문을 이 틱에서 처리한다. 봉 마감을 기다리지 않는다."""
        if not self._tracker or price <= 0 or self._cycling:
            return
        if await self._close_avg_exit(price):
            return
        combined = self._combined_pnl(unrealized, price)
        self._arm_grids(price)
        pre = self._view(price, combined, scale_hit=False)
        pre_d = decide(pre)
        if pre_d.shift_active and pre_d.winner:
            if self._scale_winner != pre_d.winner or self._scale_level <= 0:
                self._arm_initial_scale(pre_d.winner, pre_d.loser, price)
        else:
            self._scale_level = 0.0
            self._scale_winner = ""
        if pre_d.shift_active and pre_d.loser in ("long", "short"):
            if await self._try_reduce_loser(pre_d.loser, price) == "closed":
                return
        decision = decide(self._view(price, combined, scale_hit=self._scale_price_hit(price)))
        self._publish_cycle(price, combined, decision)

        loss_pct = investment_loss_pct(combined, self.investment)
        if self._risk and self._risk.should_warn_loss(loss_pct) and not self._warn_sent:
            self._warn_sent = True
            from notifier import telegram_notifier
            telegram_notifier.notify_warning(
                f"[{self.symbol}] ⚠️ 투자금 대비 손실 {loss_pct*100:.1f}% "
                f"(최대 {self._risk.max_loss_pct*100:.0f}%, "
                f"전환 전 손절 {self.basket_sl*100:.0f}%)"
            )

        if decision.action == "flatten":
            restart = decision.flatten_cause == "tp"
            await self._execute_basket_close("tp" if restart else "sl", restart=restart)
            return
        if decision.action == "close_laggard" and decision.loser in ("long", "short"):
            leader = decision.winner if decision.winner in ("long", "short") else ""
            lag_net = self._net_of(decision.loser, price)
            lead_net = self._net_of(leader, price) if leader else 0.0
            # 이익이 더 큰 쪽은 늦은 쪽이 아니다. 스탑이 닿아도 그 쪽은 닫지 않는다.
            if leader and lag_net > 0 and lag_net > lead_net:
                return
            if leader:
                self._trail_consumed[leader] = self._stop_of(leader)
                self._trail_hit[leader] = False
                self._leader = leader
            await self._close_side(decision.loser, self._qty(decision.loser), price)
            return
        if decision.action == "trail_close" and decision.action_side in ("long", "short"):
            side = decision.action_side
            await self._close_side(side, self._qty(side), price)
            return
        if decision.action == "scale":
            await self._execute_scale(decision, price)
            self._advance_scale_arm(decision.winner, price)
            self._publish_cycle(price, self._combined_pnl(unrealized, price), decision)
            return
        self._sync_resting_from(price, decision)

    async def _execute_scale(self, decision: Decision, price: float) -> None:
        """진 쪽을 줄이고, 순수량이 넘어가기 전이면 이긴 쪽을 시장가로 늘린다."""
        self._suppress_auto_cycle = True
        try:
            if decision.reduce_loser and decision.loser in ("long", "short"):
                loser = decision.loser
                if await self._try_reduce_loser(loser, price) == "wait":
                    self._log_scale_defer(loser, price)
            add = decision.add_winner
            winner = decision.winner
            if add and winner in ("long", "short") and self._leader and winner != self._leader and self._risk:
                self._risk.record_reversal()
                shared.update_state(today_reversals=self._risk.get_today_reversals())
                if self._risk.check_reversal_limit():
                    async_logger.warning(
                        f"[{self.symbol}] 하루 방향전환 한도 — 이긴 쪽 추가는 멈추고 진 쪽만 줄입니다",
                        "Strategy01",
                    )
                    add = False
            if add and winner in ("long", "short"):
                enabled = self.use_long if winner == "long" else self.use_short
                n = max(1, self._entries(winner) + 1)
                if enabled and self._entries(winner) < self.max_entries:
                    lot = self._get_lot(n, price)
                    if lot <= 0:
                        async_logger.error(
                            f"[{self.symbol}] 첫 진입 금액이 없어 {winner} 추가를 건너뜁니다",
                            "Strategy01",
                        )
                    else:
                        async_logger.info(
                            f"[{self.symbol}] 비중 이동 — {winner} 시장가 추가 lot={lot} "
                            f"(조건가 {self._scale_level:.4f}, 현재 {price:.4f}, 테이커·슬리피지)",
                            "Strategy01",
                        )
                        order = await self._safe_open(winner, lot, None, False)
                        await self._commit(order)
            if winner in ("long", "short"):
                self._leader = winner
            if decision.loser in ("long", "short") and self._qty(decision.loser) <= 1e-12:
                if self._trend_detector:
                    self._trend_detector.reset()
                    self._trend_detector.set_trend(
                        TrendState.BULLISH if winner == "long" else TrendState.BEARISH
                    )
                self._under_bars = {"long": 0, "short": 0}
        finally:
            self._suppress_auto_cycle = False

    def _limit_blocked(self, side: str, level: float) -> bool:
        blocked = float(self._rejected_limit.get(side, 0.0) or 0.0)
        if blocked <= 0 or level <= 0:
            return False
        return abs(blocked - level) <= max(abs(level), abs(blocked)) * 1e-6 + 1e-8

    def _sync_resting_from(self, price: float, decision: Decision) -> None:
        if not self._tracker or self._cycling or self._awaiting_entry:
            return
        unreal = 0.0
        if self._qty("long") > 0 and self._avg("long") > 0:
            unreal += (price - self._avg("long")) * self._qty("long")
        if self._qty("short") > 0 and self._avg("short") > 0:
            unreal += (self._avg("short") - price) * self._qty("short")
        view = self._view(price, self._combined_pnl(unreal, price), False)
        for side in ("long", "short"):
            plan = self._resting_plan(
                side, price, view, decision.shift_active, decision.winner, decision.net_with_winner,
            )
            self._note_resting_status(side, plan)
            if plan.action in ("none", "keep"):
                continue
            if plan.action == "market":
                self._rejected_limit[side] = 0.0
            elif plan.action in ("place", "replace") and self._limit_blocked(side, plan.level):
                # 같은 post_only 가 이미 거절됐다. 취소 루프로 다시 걸지 않는다.
                # 추격이 이미 레벨을 지난 뒤에 거절됐으면 시장가 한 번으로 넘긴다.
                ran = False
                if plan.kind == "chase":
                    ran = price_through(
                        side, self._chase_level(side), price,
                        float(shared.get_state().bid_price or 0.0),
                        float(shared.get_state().ask_price or 0.0),
                        kind="chase",
                    )
                if not ran:
                    continue
                plan = RestPlan(
                    "market", "chase", self._chase_level(side) or plan.level, plan.qty,
                    "추격 지정가 거절 — 시장가 한 번",
                )
                self._rejected_limit[side] = 0.0
            if self._grid_busy[side]:
                continue
            # 실패한 직후만 짧게 쉰다. 처음 통과한 틱은 기다리지 않는다.
            if time.time() < self._grid_next_try[side]:
                continue
            self._grid_busy[side] = True
            self._spawn(self._apply_add_plan(side, plan, price))

    def _note_resting_status(self, side: str, plan: RestPlan) -> None:
        cur = self._resting[side]
        if plan.action == "market":
            cur["status"] = "시장가 추격"
        elif plan.action == "cancel":
            cur["status"] = "취소"
        elif plan.action == "keep" and self._pending.get(side):
            cur["status"] = "미체결 지정가"
        elif plan.action in ("place", "replace"):
            cur["status"] = "지정가 접수"
        elif not self._pending.get(side):
            cur["status"] = ""

    def _sync_resting(self, price: float) -> None:
        """그리드만 다시 맞출 때. 판단이 없으면 추가 계획만 세운다."""
        if price <= 0 or not self._tracker:
            return
        unreal = 0.0
        if self._qty("long") > 0 and self._avg("long") > 0:
            unreal += (price - self._avg("long")) * self._qty("long")
        if self._qty("short") > 0 and self._avg("short") > 0:
            unreal += (self._avg("short") - price) * self._qty("short")
        combined = self._combined_pnl(unreal, price)
        decision = decide(self._view(price, combined, self._scale_price_hit(price)))
        self._sync_resting_from(price, decision)

    async def _apply_add_plan(self, side: str, plan: RestPlan, price: float) -> None:
        """선주문 유지·교체, 또는 레벨을 통과했으면 시장가. 같은 방향 미체결은 하나."""
        try:
            if not self.is_active or not self._order_mgr or self._adds_hold():
                return
            if plan.action in ("place", "replace", "market") and float(plan.qty or 0.0) <= 0:
                async_logger.error(
                    f"[{self.symbol}] 첫 진입 금액이 없어 {side} 추가 주문을 넣지 않습니다",
                    "Strategy01",
                )
                return
            filled = False
            if plan.action in ("cancel", "replace", "market") and self._pending.get(side):
                filled = await self._cancel_resting(side)
            if plan.action == "cancel" or filled:
                return
            if plan.action == "market":
                if self._adds_hold():
                    return
                async_logger.warning(
                    f"[{self.symbol}] {side} {plan.kind} 가격 {plan.level:.4f} 을 "
                    f"현재 {price:.4f} 가 통과 — 지정가를 취소하고 시장가로 체결합니다. "
                    f"그리드 대비 슬리피지와 테이커 수수료(약 {self.taker_fee_rate*100:.2f}%)가 납니다. "
                    f"틱 사이에만 닿았다가 사라진 심지는 이 틱의 가격으로만 봅니다.",
                    "Strategy01",
                )
                self._pending_kind[side] = plan.kind
                order = await self._safe_open(side, plan.qty, None, False)
                await self._commit(order)
                return
            if plan.action in ("place", "replace"):
                if self._adds_hold():
                    return
                await self._cancel_extra_resting(side)
                if self._adds_hold():
                    return
                if self._pending.get(side):
                    return
                self._pending_kind[side] = plan.kind
                async_logger.info(
                    f"[{self.symbol}] {side} {plan.kind} 선주문 post_only "
                    f"price={plan.level:.4f} qty={plan.qty}",
                    "Strategy01",
                )
                order = await self._safe_open(side, plan.qty, plan.level, True)
                await self._commit(order)
                if self._pending.get(side):
                    self._resting[side] = {
                        "price": plan.level, "qty": plan.qty,
                        "kind": plan.kind, "status": "미체결 지정가",
                    }
                    self._rejected_limit[side] = 0.0
                else:
                    # 접수 직후 취소·거절. 이 가격은 다시 지정가로 넣지 않는다.
                    self._rejected_limit[side] = plan.level
        except Exception as exc:
            msg = f"[{self.symbol}] {side} 추가 주문 오류: {exc}"
            async_logger.error(msg, "Strategy01")
            shared.set_error(msg)
            self._grid_next_try[side] = time.time() + _GRID_RETRY_SEC
        finally:
            self._grid_busy[side] = False

    async def _cancel_resting(self, side: str) -> bool:
        """미체결 추가를 취소한다. 이미 체결됐으면 True (시장가를 또 내지 않는다)."""
        oid = self._pending.get(side) or ""
        kind = str(self._pending_kind.get(side) or "")
        self._pending[side] = ""
        self._pending_kind[side] = ""
        self._resting[side] = {"price": 0.0, "qty": 0.0, "kind": "", "status": ""}
        if not oid or not self._order_mgr:
            return False
        try:
            await self._order_mgr.cancel(oid)
        except Exception as exc:
            async_logger.warning(f"[{self.symbol}] {side} 선주문 취소 실패: {exc}", "Strategy01")
        try:
            order = await self._order_mgr.confirm(oid)
        except Exception as exc:
            async_logger.warning(f"[{self.symbol}] {side} 선주문 확인 실패: {exc}", "Strategy01")
            return False
        if is_terminal(order) and has_fill(order):
            if kind and not order.get("_add_kind"):
                order = {**order, "_add_kind": kind}
            await self._process_fill(order)
            return True
        return False

    async def _cancel_extra_resting(self, side: str) -> None:
        """같은 방향에 tb_ 미체결이 더 있으면 취소해서 추가가 두 번 나가지 않게 한다."""
        fn = getattr(self._rest, "fetch_open_orders", None)
        if not fn or not self._order_mgr:
            return
        try:
            raw = await fn(self.symbol)
        except Exception as exc:
            async_logger.warning(f"[{self.symbol}] 미체결 조회 실패: {exc}", "Strategy01")
            return
        keep = self._pending.get(side) or ""
        for order in raw or []:
            oid = str(order.get("id") or order.get("order_id") or "")
            coid = str(order.get("clientOrderId") or order.get("client_oid") or "")
            if coid and not coid.startswith("tb_"):
                continue
            if not coid and not oid:
                continue
            meta = self._order_mgr._meta.get(oid, ("", ""))
            hold = meta[0] or str((order.get("info") or {}).get("posSide") or order.get("hold_side") or "")
            if hold != side or not oid or oid == keep:
                continue
            try:
                await self._order_mgr.cancel(oid)
            except Exception:
                pass

    async def _confirm_resting_fills(self) -> None:
        """WS 를 놓친 선주문 체결을 주기적으로 확정한다."""
        if not self._order_mgr:
            return
        for side in ("long", "short"):
            oid = self._pending.get(side) or ""
            if not oid or self._grid_busy[side]:
                continue
            try:
                order = await self._order_mgr.confirm(oid)
            except Exception:
                continue
            if is_terminal(order):
                if has_fill(order):
                    await self._process_fill(order)
                self._pending[side] = ""
                self._resting[side] = {"price": 0.0, "qty": 0.0, "kind": "", "status": ""}

    def _publish_cycle(self, price: float, combined: float, decision: Decision) -> None:
        dist = price_distance(self.base_interval, self.leverage)
        loss_pct = investment_loss_pct(combined, self.investment)
        counter_side, counter_price, counter_qty = self._planned_counter(
            price, self._view(price, combined, False), decision.shift_active,
        )
        long_r = self._resting["long"]
        short_r = self._resting["short"]
        shared.update_state(
            long_even_break=self._even_break_of("long"),
            short_even_break=self._even_break_of("short"),
            long_avg_exit=self._avg_exit_of("long"),
            short_avg_exit=self._avg_exit_of("short"),
            long_trail_stop=self._long_stop,
            short_trail_stop=self._short_stop,
            long_lock_ratio=self._lock_ratio["long"],
            short_lock_ratio=self._lock_ratio["short"],
            long_chase_price=self._chase_level("long"),
            short_chase_price=self._chase_level("short"),
            long_resting_price=float(long_r.get("price") or 0.0) if self._pending.get("long") else 0.0,
            long_resting_qty=float(long_r.get("qty") or 0.0) if self._pending.get("long") else 0.0,
            long_resting_status=str(long_r.get("status") or ""),
            short_resting_price=float(short_r.get("price") or 0.0) if self._pending.get("short") else 0.0,
            short_resting_qty=float(short_r.get("qty") or 0.0) if self._pending.get("short") else 0.0,
            short_resting_status=str(short_r.get("status") or ""),
            net_qty=decision.net_qty,
            net_side=decision.net_side,
            winner_side=decision.winner,
            loser_side=decision.loser,
            net_with_winner=decision.net_with_winner,
            hedge_phase=decision.phase,
            next_action=decision.action,
            next_action_ko=decision.label_ko(),
            cycle_status_ko=self._cycle_status_text(),
            scale_price=self._scale_level,
            leader_side=self._leader,
            base_interval=self.base_interval,
            price_distance_pct=dist,
            winner_add_interval=self.winner_add_interval,
            long_next_entry=self._entries("long") + 1 if self._qty("long") > 0 else 0,
            short_next_entry=self._entries("short") + 1 if self._qty("short") > 0 else 0,
            long_next_interval=self._get_interval_pct(self._entries("long") + 1) if self._qty("long") > 0 else self.base_interval,
            short_next_interval=self._get_interval_pct(self._entries("short") + 1) if self._qty("short") > 0 else self.base_interval,
            counter_side=counter_side,
            counter_price=counter_price,
            counter_qty=counter_qty,
            grid_expand_on=bool(self.expand_interval),
            expand_start_n=int(self.expand_start),
            expand_ratio_live=float(self.expand_ratio),
            lot_multiplier=float(self.lot_multiplier),
            max_entries=self.max_entries,
            partial_close_ratio=self.partial_close_ratio,
            confirm_bars=self.confirm_bars,
            max_loss_pct=self._risk.max_loss_pct if self._risk else 0.30,
            basket_sl_pct=self.basket_sl,
            basket_tp_pct=self.basket_tp,
            investment_loss_pct=loss_pct,
            combined_margin=self._est_margin("long", price) + self._est_margin("short", price),
            lock_label_long=lock_label(self._lock_ratio["long"]),
            lock_label_short=lock_label(self._lock_ratio["short"]),
        )

    def _apply_knobs(self, raw: str) -> None:
        import json
        try:
            data = json.loads(raw) if isinstance(raw, str) else dict(raw)
        except Exception as exc:
            async_logger.warning(f"전략 값 반영 실패: {exc}", "Strategy01")
            return False
        knobs = parse_knobs(data)
        if not knobs:
            return False
        grid_changed = False
        if "base_interval" in knobs:
            self.base_interval = knobs["base_interval"]
            grid_changed = True
        if "winner_add_interval" in knobs:
            self.winner_add_interval = knobs["winner_add_interval"]
            grid_changed = True
        if "expand_ratio" in knobs:
            self.expand_ratio = knobs["expand_ratio"]
            grid_changed = True
        if "expand_start" in knobs:
            self.expand_start = int(knobs["expand_start"])
            grid_changed = True
        if "expand_interval" in knobs:
            self.expand_interval = bool(knobs["expand_interval"])
            grid_changed = True
        if "lot_multiplier" in knobs:
            self.lot_multiplier = knobs["lot_multiplier"]
            grid_changed = True
        size_changed = False
        unit_changed = False
        if "first_entry_unit" in knobs and knobs["first_entry_unit"] != self.first_entry_unit:
            self.first_entry_unit = knobs["first_entry_unit"]
            unit_changed = True
        if "first_entry_usdt" in knobs:
            new_amt = float(knobs["first_entry_usdt"])
            if unit_changed or abs(new_amt - float(self.first_entry_usdt or 0.0)) > 1e-9:
                self._remember_entry_cost(new_amt)
                size_changed = True
        elif unit_changed:
            self._remember_entry_cost(self.first_entry_usdt)
            size_changed = True
        if "max_entries_per_side" in knobs:
            self.max_entries = int(knobs["max_entries_per_side"])
            grid_changed = True
        if "basket_tp" in knobs:
            self.basket_tp = knobs["basket_tp"]
            if self._basket:
                self._basket.basket_tp = knobs["basket_tp"]
        if "basket_sl" in knobs:
            self.basket_sl = knobs["basket_sl"]
            if self._basket:
                self._basket.basket_sl = knobs["basket_sl"]
        if "partial_close_ratio" in knobs:
            self.partial_close_ratio = knobs["partial_close_ratio"]
        if "confirm_bars" in knobs:
            self.confirm_bars = int(knobs["confirm_bars"])
            if self._trend_detector:
                self._trend_detector.confirm_bars = self.confirm_bars
        if "exposure_drop_count" in knobs and self._trend_detector:
            self._trend_detector.exposure_drop_count = int(knobs["exposure_drop_count"])
        if "swing_lookback" in knobs and self._trend_detector:
            self._trend_detector.swing_lookback = int(knobs["swing_lookback"])
        reentry_changed = False
        if "reentry_tf" in knobs and knobs["reentry_tf"] != self.reentry_tf:
            self.reentry_tf = knobs["reentry_tf"]
            self._request_kline(self.reentry_tf)
            reentry_changed = True
        if "reentry_points" in knobs:
            new_pts = float(knobs["reentry_points"])
            if abs(new_pts - float(self.reentry_points)) > 1e-9:
                self.reentry_points = new_pts
                reentry_changed = True
        if reentry_changed:
            fields: Dict[str, Any] = {
                "reentry_tf": self.reentry_tf,
                "reentry_points": self.reentry_points,
            }
            if self._pending_reentry:
                text = self._reentry_wait_text()
                fields["cycle_status_ko"] = text
                fields["next_action_ko"] = text
            shared.update_state(**fields)
        if "trail_stop_pct" in knobs:
            self.trail_stop_pct = knobs["trail_stop_pct"]
        if "trail_keep_small" in knobs:
            self.trail_keep_small = knobs["trail_keep_small"]
        if "trail_keep_large" in knobs:
            self.trail_keep_large = knobs["trail_keep_large"]
        if "trail_large_profit_pct" in knobs:
            self.trail_large_profit_pct = knobs["trail_large_profit_pct"]
        if "trail_activate_pct" in knobs:
            self.trail_activate_pct = knobs["trail_activate_pct"]
        if "avg_exit_profit_pct" in knobs:
            self.avg_exit_profit_pct = knobs["avg_exit_profit_pct"]
        if "min_net_profit_usdt" in knobs:
            self.min_net_profit_usdt = knobs["min_net_profit_usdt"]
        if "max_loss_pct" in knobs:
            if self._risk:
                self._risk.max_loss_pct = knobs["max_loss_pct"]
            if self._tracker:
                self._tracker.max_loss_pct = knobs["max_loss_pct"]
        if "investment_usdt" in knobs:
            self.investment = knobs["investment_usdt"]
            if self._tracker:
                self._tracker.investment_usdt = self.investment
            if self._basket:
                self._basket._investment = self.investment
        for key in (
            "profit_trail", "chase_adds", "adverse_martingale", "trail_blocks_reverse",
            "use_long", "use_short", "stop_reverse_on_trend",
        ):
            if key in knobs:
                setattr(self, key, bool(knobs[key]))
        async_logger.info(f"[{self.symbol}] 매매 페이지 전략 값 반영 — 다음 틱부터", "Strategy01")
        return bool(grid_changed or size_changed)

    async def _rearm_adds(self) -> None:
        """간격을 바꾼 뒤 평균가로 그리드를 다시 걸고, 걸려 있던 추가 지정가를 새 가격으로 바꾼다."""
        price = self._last_ticker_price
        if price <= 0 or not self._tracker or self._cycling or self._awaiting_entry:
            return
        self._arm_grids(price)
        for side in ("long", "short"):
            if self._grid_busy.get(side):
                continue
            if self._pending.get(side):
                await self._cancel_resting(side)
            self._grid_next_try[side] = 0.0
        unreal = 0.0
        if self._qty("long") > 0 and self._avg("long") > 0:
            unreal += (price - self._avg("long")) * self._qty("long")
        if self._qty("short") > 0 and self._avg("short") > 0:
            unreal += (self._avg("short") - price) * self._qty("short")
        decision = decide(self._view(price, self._combined_pnl(unreal, price), False))
        self._publish_cycle(price, self._combined_pnl(unreal, price), decision)
        for side in ("long", "short"):
            if self._grid_busy.get(side):
                continue
            plan = self._resting_plan(
                side, price,
                self._view(price, self._combined_pnl(unreal, price), False),
                decision.shift_active, decision.winner, decision.net_with_winner,
            )
            if plan.action not in ("place", "replace", "market"):
                continue
            self._grid_busy[side] = True
            await self._apply_add_plan(side, plan, price)

    def _watch_grid(self, price: float) -> None:
        """틱마다 다음 추가 가격을 맞춘다. 레벨에 미체결 지정가를 미리 걸어 둔다."""
        self._arm_grids(price)
        self._sync_resting(price)

    async def _grid_entry(self, side: str, price: float) -> None:
        """호환용. 새 경로는 _sync_resting 이다."""
        self._sync_resting(price)

    async def sync_after_ws_reconnect(self) -> None:
        """시세·주문 웹소켓이 다시 붙은 뒤 포지션과 미체결을 한 번 맞춘다."""
        if not self.is_active:
            return
        await self._sync_positions(force=True)
        await self._confirm_resting_fills()
        fn = getattr(self._rest, "fetch_open_orders", None)
        n = 0
        if fn is not None:
            try:
                raw = await fn(self.symbol)
                n = len(raw or [])
            except Exception as exc:
                async_logger.warning(
                    f"[{self.symbol}] 재연결 후 미체결 조회 실패: {exc}", "Strategy01",
                )
        async_logger.info(
            f"[{self.symbol}] 재연결 직후 포지션·미체결 주문을 동기화했습니다 (미체결 {n}건)",
            "Strategy01",
        )

    async def _periodic_sync(self) -> None:
        """Bitget 포지션과 로컬 장부를 주기적으로 맞춘다 (진행 중인 추가 진입이 없을 때만)."""
        try:
            if not any(self._grid_busy.values()) and not self._cycling:
                await self._confirm_resting_fills()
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
        """방향봉은 체제만 바꾼다. 청산·반대 진입은 틱의 `_on_price` 가 한다.

        profit_trail 이 켜져 있어도 여기서 반대 진입을 막지 않는다.
        막으려면 grid.trail_blocks_reverse 를 켠다.
        """
        if stage == ReverseStage.WARNING and self.stop_reverse_on_trend:
            async_logger.info(
                "추세 전환 1단계(경고): 눌림목 — 추가 선주문을 취소하고 전환 확정 전까지 기다립니다",
                "Strategy01",
            )
            for side in ("long", "short"):
                kind = str(
                    self._resting[side].get("kind") or self._pending_kind.get(side) or ""
                )
                # 첫 손실 물타기 지정가는 눌림이어도 남겨, 체결되면 반대를 연다.
                if self._first_loss_add_due(side) and kind == "adverse":
                    continue
                if self._pending.get(side):
                    await self._cancel_resting(side)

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
            await self._cancel_exchange_stops()
            for side, oid in list(self._pending.items()):
                if oid:
                    await self._order_mgr.cancel(oid)
                    self._pending[side] = ""
                self._resting[side] = {"price": 0.0, "qty": 0.0, "kind": "", "status": ""}
            self._clear_shift()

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
                shared.update_state(
                    awaiting_entry=True, initial_direction="",
                    cycle_status_ko=self._cycle_status_text(),
                    next_action="wait", next_action_ko="대기", hedge_phase="flat",
                    counter_side="", counter_price=0.0, counter_qty=0.0,
                )
        except Exception as exc:
            async_logger.error(f"바스켓 청산 오류: {exc}", "Strategy01")
            shared.set_error(f"바스켓 청산 오류: {exc}")
        finally:
            self._cycling = False

    async def _start_new_cycle(self) -> None:
        """새 바스켓 사이클 시작"""
        await self._cancel_exchange_stops()
        if self._tracker:
            self._tracker.reset()
        if self._long_grid:
            self._long_grid.reset()
        if self._short_grid:
            self._short_grid.reset()

        self._reset_trail_book()
        self._clear_shift()
        self._prev_bar_close = 0.0
        self._bar_close = 0.0
        self._pending = {"long": "", "short": ""}
        await self._ensure_basket()
        # 직전 추세로 바로 시장가 진입하지 않는다. 청산가에서 포인트가 움직이면 들어간다.
        self._arm_reentry_wait()
