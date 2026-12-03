"""2026-11-30 21:15 데모 로그의 체결가 버그, 그리고 추격 주문.

롱 추격가 59718.6096 은 현재가 59295.9 보다 위다. 아직 위로 통과한 것이 아니므로
시장가로 미리 사지 않는다. 그 매수 지정가는 호가 위에 있어 post_only 가
거절되므로, 호가에 남을 수 있을 때만 건다. 체결 avg_price 0 을 평단에 섞으면
평균이 29659 로 끌리고, 그 가짜 평균으로 스탑·역방향 그리드가 걸린다.
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict

import ccxt
import pytest

from core.exchange.order_norm import normalize_order
from core.order.order_manager import OrderManager
from core.order.position_tracker import PositionTracker
from core.order.virtual_grid import VirtualGrid
from strategies.strategy_01_grid_martingale.basket_manager import BasketManager
from strategies.strategy_01_grid_martingale.grid_martingale import GridMartingaleStrategy
from strategies.strategy_01_grid_martingale.resting_add import plan_resting_add, price_through
from ui import state as shared

# 로그 21:16:10 — long chase 59718.6096, 현재 59295.9000
CHASE_LEVEL = 59718.6096
LAST = 59295.9
BID = 59295.8
ASK = 59296.0
# 첫 체결 직후 동기화로 잡힌 평균에 가까운 값. 0 을 섞으면 29659.1 이 된다.
FIRST_AVG = 59318.2
FIRST_QTY = 0.0002
POISON_AVG = (FIRST_AVG * FIRST_QTY) / (FIRST_QTY * 2)  # 29659.1
EXCHANGE_AVG = 59301.4963
CLOSE_QTY = 0.0027
CLOSE_AVG = 59366.7


def test_long_chase_above_the_market_is_not_through() -> None:
    assert price_through("long", CHASE_LEVEL, LAST, BID, ASK, kind="chase") is False
    # 같으면 아직 지정가가 걸릴 자리다
    assert price_through("long", CHASE_LEVEL, CHASE_LEVEL, CHASE_LEVEL, CHASE_LEVEL, kind="chase") is False
    # 이긴 방향으로 지나갔을 때만 시장가
    assert price_through("long", CHASE_LEVEL, 59740.0, 59739.0, 59741.0, kind="chase") is True


def test_short_chase_below_the_market_is_not_through() -> None:
    short_level = 58880.0
    assert price_through("short", short_level, LAST, BID, ASK, kind="chase") is False
    assert price_through("short", short_level, short_level, short_level, short_level, kind="chase") is False
    assert price_through("short", short_level, 58800.0, 58799.0, 58801.0, kind="chase") is True


def test_adverse_through_stays_the_grid_direction() -> None:
    level = FIRST_AVG * (1 - 0.06 / 10)
    assert price_through("long", level, LAST, BID, ASK, kind="adverse") is False
    assert price_through("long", level, level - 10, kind="adverse") is True
    assert price_through("short", FIRST_AVG * (1 + 0.06 / 10), LAST + 500, kind="adverse") is True


def test_chase_above_market_is_not_a_marketable_post_only() -> None:
    """매수 지정가가 현재가보다 위면 post_only 가 거절된다. 통과 전엔 주문 없음."""
    through = price_through("long", CHASE_LEVEL, LAST, BID, ASK, kind="chase")
    assert through is False
    plan = plan_resting_add(
        adverse_allowed=False,
        adverse_level=0.0,
        adverse_qty=0.0,
        adverse_through=False,
        chase_allowed=True,
        chase_level=CHASE_LEVEL,
        chase_qty=FIRST_QTY,
        chase_through=through,
        has_resting=False,
        resting_kind="",
        resting_price=0.0,
        resting_qty=0.0,
        side="long",
        last=LAST,
        bid=BID,
        ask=ASK,
    )
    assert plan.action == "none" and plan.kind == "chase"
    assert plan.level == pytest.approx(CHASE_LEVEL)

    # 조금 위로 통과한 추격은 매수호가 post_only. 멀리 지나면 시장가 한 번.
    hit = plan_resting_add(
        adverse_allowed=False,
        adverse_level=0.0,
        adverse_qty=0.0,
        adverse_through=False,
        chase_allowed=True,
        chase_level=CHASE_LEVEL,
        chase_qty=FIRST_QTY,
        chase_through=True,
        has_resting=False,
        resting_kind="",
        resting_price=0.0,
        resting_qty=0.0,
        side="long",
        last=59740.0,
        bid=59739.0,
        ask=59741.0,
    )
    assert hit.action == "place" and hit.kind == "chase"
    assert hit.level == pytest.approx(59739.0)
    deep_last = CHASE_LEVEL * 1.004
    deep = plan_resting_add(
        adverse_allowed=False,
        adverse_level=0.0,
        adverse_qty=0.0,
        adverse_through=False,
        chase_allowed=True,
        chase_level=CHASE_LEVEL,
        chase_qty=FIRST_QTY,
        chase_through=True,
        has_resting=False,
        resting_kind="",
        resting_price=0.0,
        resting_qty=0.0,
        side="long",
        last=deep_last,
        bid=deep_last - 0.1,
        ask=deep_last + 0.1,
    )
    assert deep.action == "market" and deep.kind == "chase"


def test_stale_ask_does_not_market_a_chase_still_below_the_level() -> None:
    """현재가 59576, 추격 59602. 멀리 남은 매도호가로 통과했다고 시장가 사지 않는다."""
    last = 59576.8
    level = 59602.8042
    through = price_through("long", level, last, last - 0.1, 59620.0, kind="chase")
    assert through is False
    plan = plan_resting_add(
        adverse_allowed=False,
        adverse_level=0.0,
        adverse_qty=0.0,
        adverse_through=False,
        chase_allowed=True,
        chase_level=level,
        chase_qty=FIRST_QTY,
        chase_through=through,
        has_resting=False,
        resting_kind="",
        resting_price=0.0,
        resting_qty=0.0,
        side="long",
        last=last,
        bid=last - 0.1,
        ask=59620.0,
    )
    assert plan.action == "none"
    assert plan.kind == "chase"


def test_uta_fill_reads_avg_price_and_close_side() -> None:
    """ccxt REST parseOrder 는 UTA avgPrice 를 average 에 안 담고, tradeSide 도 없다."""
    opened = normalize_order({
        "id": "1511270790500601856",
        "clientOrderId": "tb_open",
        "symbol": "BTC/USDT:USDT",
        "type": "market",
        "side": "buy",
        "price": 0,
        "amount": FIRST_QTY,
        "average": None,
        "filled": FIRST_QTY,
        "status": "closed",
        "reduceOnly": False,
        "fee": {"cost": -0.00474545, "currency": "USDT"},
        "info": {
            "posSide": "long",
            "side": "buy",
            "price": "0",
            "avgPrice": "59318.2",
            "cumExecQty": "0.0002",
            "cumExecValue": "11.86364",
            "reduceOnly": "NO",
        },
    })
    assert opened["hold_side"] == "long" and opened["trade_side"] == "open"
    assert opened["avg_price"] == pytest.approx(FIRST_AVG)
    assert opened["cum_exec_qty"] == pytest.approx(FIRST_QTY)
    assert opened["fee"] == pytest.approx(0.00474545)

    # avgPrice 가 0 이면 체결대금 / 수량
    from_value = normalize_order({
        "id": "2",
        "clientOrderId": "tb_2",
        "symbol": "BTC/USDT:USDT",
        "type": "market",
        "side": "buy",
        "price": 0,
        "average": 0,
        "filled": FIRST_QTY,
        "status": "closed",
        "info": {"posSide": "long", "avgPrice": "0", "cumExecQty": "0.0002", "cumExecValue": "11.86364"},
    })
    assert from_value["avg_price"] == pytest.approx(11.86364 / FIRST_QTY)

    closed = normalize_order({
        "id": "1511273374909091840",
        "clientOrderId": "tb_close",
        "symbol": "BTC/USDT:USDT",
        "type": "market",
        "side": "sell",
        "price": 0,
        "amount": CLOSE_QTY,
        "average": 0,
        "filled": CLOSE_QTY,
        "status": "closed",
        "reduceOnly": False,
        "fee": {"cost": 0.064116, "currency": "USDT"},
        "info": {
            "posSide": "long",
            "side": "sell",
            "price": "0",
            "avgPrice": str(CLOSE_AVG),
            "reduceOnly": "NO",
        },
    })
    assert closed["hold_side"] == "long" and closed["trade_side"] == "close"
    assert closed["avg_price"] == pytest.approx(CLOSE_AVG)

    short_close = normalize_order({
        "id": "3", "clientOrderId": "tb_3", "symbol": "BTC/USDT:USDT",
        "type": "market", "side": "buy", "price": 0, "average": None,
        "filled": FIRST_QTY, "status": "closed", "reduceOnly": False,
        "info": {"posSide": "short", "side": "buy", "avgPrice": "59000"},
    })
    assert short_close["hold_side"] == "short" and short_close["trade_side"] == "close"


def test_ccxt_uta_parse_order_needs_avg_price_and_hedge_side() -> None:
    """설치된 ccxt 는 UTA avgPrice 를 average 에 안 넣고 tradeSide 도 비운다."""
    ex = ccxt.bitget()
    raw = {
        "orderId": "1511273374909091840",
        "clientOid": "tb_close",
        "category": "USDT-FUTURES",
        "symbol": "BTCUSDT",
        "orderType": "market",
        "side": "sell",
        "price": "0",
        "qty": "0.0027",
        "cumExecQty": "0.0027",
        "cumExecValue": "160.29009",
        "avgPrice": "59366.7",
        "orderStatus": "filled",
        "posSide": "long",
        "holdMode": "hedge_mode",
        "reduceOnly": "NO",
        "feeDetail": [{"feeCoin": "USDT", "fee": "-0.064116"}],
        "createdTime": "1796041570623",
        "updatedTime": "1796041570778",
    }
    parsed = ex.parse_order(raw)
    assert not parsed.get("average")
    assert not (parsed.get("info") or {}).get("tradeSide")
    norm = normalize_order(parsed)
    assert norm["hold_side"] == "long" and norm["trade_side"] == "close"
    assert norm["avg_price"] == pytest.approx(CLOSE_AVG)
    assert norm["cum_exec_qty"] == pytest.approx(CLOSE_QTY)
    assert norm["fee"] == pytest.approx(0.064116)


def test_zero_avg_does_not_pull_an_existing_average() -> None:
    t = PositionTracker(leverage=10)
    t.on_order_filled({
        "hold_side": "long", "trade_side": "open",
        "avg_price": FIRST_AVG, "cum_exec_qty": FIRST_QTY,
    })
    t.on_order_filled({
        "hold_side": "long", "trade_side": "open",
        "avg_price": 0.0, "price": 0.0, "cum_exec_qty": FIRST_QTY,
    })
    assert t.long_qty == pytest.approx(FIRST_QTY)
    assert t.long_avg_price == pytest.approx(FIRST_AVG)
    assert t.long_avg_price != pytest.approx(POISON_AVG)


def test_sync_replaces_provisional_avg_and_ignores_exchange_zero() -> None:
    t = PositionTracker(leverage=10)
    t.long_qty = FIRST_QTY
    t.long_avg_price = LAST
    t.long_entries = 1
    t.update_from_exchange([{
        "side": "long", "qty": FIRST_QTY, "avg_price": 0.0,
        "liq_price": 1.0, "margin": 1.0, "unrealized_pnl": 0.0,
    }])
    assert t.long_avg_price == pytest.approx(LAST)
    t.update_from_exchange([{
        "side": "long", "qty": FIRST_QTY, "avg_price": EXCHANGE_AVG,
        "liq_price": 1.0, "margin": 1.0, "unrealized_pnl": 0.0,
    }])
    assert t.long_avg_price == pytest.approx(EXCHANGE_AVG)


class _RecordOnly:
    def __init__(self) -> None:
        self._meta: Dict[str, Any] = {}
        self._by_client: Dict[str, Any] = {}
        self.rows: list = []

    async def record(self, order: Dict[str, Any]) -> None:
        self.rows.append(order)


def _strategy() -> GridMartingaleStrategy:
    strat = GridMartingaleStrategy({
        "symbol": "BTC/USDT:USDT",
        "leverage": 10,
        "investment_usdt": 100.0,
        "grid": {
            "first_entry_usdt": 10.0,
            "first_entry_unit": "value-usdt",
            "lot_multiplier": 1.2,
            "base_interval": 0.06,
            "winner_add_interval": 0.06,
            "max_entries_per_side": 8,
            "taker_fee_rate": 0.0006,
            "profit_trail": True,
            "trail_activate_pct": 0.003,
        },
    })
    strat._tracker = PositionTracker(leverage=10, investment_usdt=100.0)
    strat._order_mgr = _RecordOnly()  # type: ignore[assignment]
    strat._basket = BasketManager("BTC/USDT:USDT")
    strat._long_grid = VirtualGrid("long", 10)
    strat._short_grid = VirtualGrid("short", 10)
    strat._awaiting_entry = False
    strat.is_active = False
    strat._leader = "long"
    return strat


def _zero_fill(order_id: str, qty: float = FIRST_QTY) -> Dict[str, Any]:
    return {
        "order_id": order_id,
        "hold_side": "long",
        "trade_side": "open",
        "side": "buy",
        "order_type": "market",
        "avg_price": 0.0,
        "price": 0.0,
        "cum_exec_qty": qty,
        "fee": 0.00474545,
        "is_maker": False,
        "info": {"posSide": "long", "price": "0", "avgPrice": "0"},
    }


def test_zero_fill_uses_last_then_sync_and_does_not_market_chase() -> None:
    async def scenario() -> None:
        shared._state = shared.SharedState()
        strat = _strategy()
        strat._last_ticker_price = FIRST_AVG
        shared.update_state(last_price=FIRST_AVG, mark_price=FIRST_AVG, bid_price=BID, ask_price=ASK)
        strat._pending_kind["long"] = "chase"

        await strat._apply_fill(_zero_fill("f1"))
        assert strat._tracker is not None
        assert strat._tracker.long_qty == pytest.approx(FIRST_QTY)
        assert strat._tracker.long_avg_price == pytest.approx(FIRST_AVG)
        # 거래소 체결가가 없으면 추격 기준을 현재가로 고정하지 않는다
        assert strat._chase_anchor["long"] == 0.0

        strat._last_ticker_price = LAST
        await strat._apply_fill(_zero_fill("f2"))
        assert strat._tracker.long_qty == pytest.approx(FIRST_QTY * 2)
        assert strat._tracker.long_avg_price == pytest.approx((FIRST_AVG + LAST) / 2)
        assert strat._tracker.long_avg_price > 50_000
        assert strat._tracker.long_avg_price != pytest.approx(POISON_AVG)

        strat._tracker.update_from_exchange([{
            "side": "long", "qty": FIRST_QTY * 2, "avg_price": EXCHANGE_AVG,
            "liq_price": 1.0, "margin": 16.0, "unrealized_pnl": 0.0,
        }])
        assert strat._tracker.long_avg_price == pytest.approx(EXCHANGE_AVG)

        strat._long_peak = 59318.2
        await strat._advance_side_stop("long", LAST)
        assert strat._long_stop == 0.0
        assert strat._long_stop != pytest.approx(51903.425)
        assert strat._long_stop != pytest.approx(56019.8074)

        strat._arm_grids(LAST)
        assert strat._long_grid is not None
        assert strat._long_grid.level == pytest.approx(EXCHANGE_AVG * (1 - 0.06 / 10))
        assert strat._long_grid.level > 50_000

        view = strat._view(LAST, 0.0, False)
        plan = strat._resting_plan("long", LAST, view, False, "", False)
        assert not (plan.action == "market" and plan.kind == "chase")
        assert strat._chase_level("long") > LAST
        assert plan.action == "place" and plan.kind == "adverse"
        assert plan.level == pytest.approx(strat._long_grid.level)

        for task in list(strat._bg_tasks):
            task.cancel()
        if strat._bg_tasks:
            await asyncio.gather(*list(strat._bg_tasks), return_exceptions=True)

    asyncio.run(scenario())


def test_close_logged_as_open_still_reduces_and_books_pnl() -> None:
    """ACK 는 long close 인데 조회가 tradeSide 없이 open·avg 0 으로 온 경우."""
    async def scenario() -> None:
        shared._state = shared.SharedState()
        strat = _strategy()
        assert strat._tracker is not None and strat._basket is not None
        strat._tracker.long_qty = CLOSE_QTY
        strat._tracker.long_avg_price = EXCHANGE_AVG
        strat._tracker.long_entries = 8
        strat._last_ticker_price = LAST
        strat._awaiting_entry = True
        order = {
            "order_id": "1511273374909091840",
            "client_oid": "tb_close",
            "hold_side": "long",
            "trade_side": "open",
            "side": "sell",
            "order_type": "market",
            "avg_price": 0.0,
            "price": 0.0,
            "cum_exec_qty": CLOSE_QTY,
            "fee": 0.064116,
            "is_maker": False,
            "info": {
                "posSide": "long",
                "side": "sell",
                "price": "0",
                "avgPrice": str(CLOSE_AVG),
                "reduceOnly": "NO",
            },
        }
        await strat._apply_fill(order)
        assert strat._tracker.long_qty == 0.0
        assert strat._tracker.is_flat
        gross = (CLOSE_AVG - EXCHANGE_AVG) * CLOSE_QTY
        assert strat._basket.realized_pnl == pytest.approx(gross)
        assert strat._basket.realized_pnl != 0.0
        assert strat._basket.total_fee == pytest.approx(0.064116)
        recorded = strat._order_mgr.rows[0]
        assert recorded["trade_side"] == "close"
        assert recorded["realized_pnl"] == pytest.approx(gross)
        shown = shared.get_state().recent_orders[0]
        assert shown["realized_pnl"] == pytest.approx(gross)
        assert shared.get_state().today_realized_pnl == pytest.approx(gross)
        assert shared.get_state().today_net_pnl == pytest.approx(gross - 0.064116)
        for task in list(strat._bg_tasks):
            task.cancel()
        if strat._bg_tasks:
            await asyncio.gather(*list(strat._bg_tasks), return_exceptions=True)

    asyncio.run(scenario())


def test_close_intent_is_known_before_ack_returns() -> None:
    class RaceRest:
        def __init__(self) -> None:
            self.mgr: OrderManager | None = None
            self.raced: Dict[str, Any] = {}

        async def place_order(self, **kw: Any) -> Dict[str, Any]:
            assert self.mgr is not None
            client_oid = str(kw.get("client_oid") or "")
            assert self.mgr._by_client.get(client_oid) == ("long", "close")
            self.raced = await self.mgr.confirm("1511273374909091840", client_oid=client_oid)
            return {
                "order_id": "1511273374909091840",
                "client_oid": client_oid,
                "status": "new",
                "cum_exec_qty": 0,
                "avg_price": 0,
                "fee": 0,
                "hold_side": kw.get("hold_side"),
                "trade_side": kw.get("trade_side"),
            }

        async def fetch_order(self, order_id: str, symbol: str, hold_side: str = "",
                              trade_side: str = "") -> Dict[str, Any]:
            return {
                "order_id": order_id, "status": "filled", "cum_exec_qty": CLOSE_QTY,
                "avg_price": CLOSE_AVG, "fee": 0.064116,
                "hold_side": hold_side, "trade_side": trade_side,
            }

    rest = RaceRest()
    mgr = OrderManager(rest=rest, symbol="BTC/USDT:USDT")  # type: ignore[arg-type]
    rest.mgr = mgr
    order = asyncio.run(mgr.close_long(CLOSE_QTY))
    assert rest.raced["hold_side"] == "long" and rest.raced["trade_side"] == "close"
    assert order["trade_side"] == "close"
    assert order["avg_price"] == pytest.approx(CLOSE_AVG)
