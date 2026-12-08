"""부분 청산 최소 수량과 평균+1% 절반 익절.

데모 로그: 0.0001 롱을 0.00005 로 줄이다가 최소 수량 오류.
0.0004 안팎의 반복 축소, 그리고 평균+1% 전량 시장가 청산.
"""
from __future__ import annotations

import asyncio

from strategies.strategy_01_grid_martingale.hedge_cycle import Decision, partial_reduce_qty
from tests.test_scale_entry_bar import _booked_long


STEP = 0.0001


def test_sub_min_partial_closes_the_whole_side() -> None:
    """0.0001 의 절반은 0.00005. 최소 미만이면 0.0001 을 전량으로 닫는다."""
    qty, why = partial_reduce_qty(0.0001, 0.5, STEP)
    assert why == "min_order"
    assert qty == 0.0001


def test_remainder_at_or_below_min_closes_the_whole_side() -> None:
    qty, why = partial_reduce_qty(0.0010, 0.95, STEP)
    assert why == "remain"
    assert qty == 0.0010


def test_slice_at_or_below_four_steps_closes_the_whole_side() -> None:
    """0.0009 의 절반은 0.00045 → 단위 내림 0.0004. 그 이하는 한 번에 정리한다."""
    qty, why = partial_reduce_qty(0.0009, 0.5, STEP)
    assert why == "fee"
    assert qty == 0.0009
    dust, dust_why = partial_reduce_qty(0.0004, 0.5, STEP)
    assert dust_why == "fee"
    assert dust == 0.0004


def test_large_half_stays_a_partial_on_the_step() -> None:
    qty, why = partial_reduce_qty(0.0017, 0.5, STEP)
    assert why == "partial"
    assert qty == 0.0008
    bigger, bigger_why = partial_reduce_qty(0.0049, 0.5, STEP)
    assert bigger_why == "partial"
    assert bigger == 0.0024


def test_unknown_step_does_not_invent_a_fee_floor() -> None:
    qty, why = partial_reduce_qty(0.0017, 0.5, 0.0)
    assert why == "partial"
    assert qty == 0.0017 * 0.5


def test_scale_closes_the_dust_long_instead_of_half() -> None:
    async def run() -> None:
        strat = _booked_long()

        class _Rest:
            def min_amount(self, symbol: str) -> float:
                return STEP

            def qty_step(self, symbol: str) -> float:
                return STEP

        strat._rest = _Rest()
        assert strat._tracker is not None
        strat._tracker.long_qty = 0.0001
        closed: list[tuple[str, float]] = []

        async def _close(side: str, qty: float, price: float) -> None:
            closed.append((side, qty))
            strat._tracker.long_qty = 0.0  # type: ignore[union-attr]

        strat._close_side = _close  # type: ignore[method-assign]
        # 손실 가격(59000)에서는 마진이 부족해 닫지 않는다.
        await strat._execute_scale(
            Decision(
                action="scale", loser="long", winner="short",
                reduce_loser=True, add_winner=False,
            ),
            59000.0,
        )
        assert closed == []
        # 수수료를 덮고도 마진이 남는 가격에서만 최소 수량을 전량으로 닫는다.
        await strat._execute_scale(
            Decision(
                action="scale", loser="long", winner="short",
                reduce_loser=True, add_winner=False,
            ),
            61000.0,
        )
        assert closed == [("long", 0.0001)]

    asyncio.run(run())


def test_avg_plus_one_banks_half_and_trails_the_rest() -> None:
    async def run() -> None:
        strat = _booked_long()
        strat.avg_exit_profit_pct = 0.01
        strat.profit_trail = True
        strat.trail_stop_pct = 0.70
        strat.trail_activate_pct = 0.003
        strat._long_open_fee = 0.0

        class _Rest:
            def min_amount(self, symbol: str) -> float:
                return STEP

            def qty_step(self, symbol: str) -> float:
                return STEP

        strat._rest = _Rest()
        assert strat._tracker is not None
        strat._tracker.long_qty = 0.0049
        strat._tracker.long_avg_price = 60000.0
        closed: list[float] = []

        async def _close(side: str, qty: float, price: float) -> None:
            closed.append(qty)
            strat._tracker.long_qty = round(strat._tracker.long_qty - qty, 10)  # type: ignore[union-attr]

        strat._close_side = _close  # type: ignore[method-assign]
        price = 60000.0 * 1.01
        assert await strat._close_avg_exit(price) is True
        assert closed == [0.0024]
        assert strat._tracker.long_qty == 0.0025
        assert strat._avg_exit_banked["long"] is True
        assert strat._long_stop > 60000.0
        assert strat._long_stop < price

        assert await strat._close_avg_exit(price) is False
        assert closed == [0.0024]
        assert strat._tracker.long_qty == 0.0025

    asyncio.run(run())


def test_avg_plus_one_full_closes_a_min_size_position() -> None:
    async def run() -> None:
        strat = _booked_long()
        strat.avg_exit_profit_pct = 0.01

        class _Rest:
            def min_amount(self, symbol: str) -> float:
                return STEP

            def qty_step(self, symbol: str) -> float:
                return STEP

        strat._rest = _Rest()
        assert strat._tracker is not None
        strat._tracker.long_qty = 0.0001
        strat._tracker.long_avg_price = 60000.0
        closed: list[float] = []

        async def _close(side: str, qty: float, price: float) -> None:
            closed.append(qty)
            strat._tracker.long_qty = 0.0  # type: ignore[union-attr]

        strat._close_side = _close  # type: ignore[method-assign]
        assert await strat._close_avg_exit(60000.0 * 1.01) is True
        assert closed == [0.0001]
        assert strat._avg_exit_banked["long"] is False

    asyncio.run(run())
