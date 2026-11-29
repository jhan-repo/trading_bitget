"""거래소 포지션 동기화 / 체결 반영."""
from core.order.position_tracker import PositionTracker
from strategies.strategy_01_grid_martingale.even_break import trail_armed
from ui import state as shared


def _pos(side: str, qty: float, avg: float):
    return {"side": side, "qty": qty, "avg_price": avg, "liq_price": 1.0,
            "margin": 10.0, "unrealized_pnl": 0.0}


def test_publish_state_syncs_qty_without_price() -> None:
    """가격이 없어도 Bitget 동기화 결과(qty=0)를 대시보드 상태에 올려야 한다."""
    shared._state = shared.SharedState(
        long_qty=1.5, long_entries=3, initial_direction="long", awaiting_entry=False,
    )
    t = PositionTracker()
    t.publish_state()
    st = shared.get_state()
    assert st.long_qty == 0.0 and st.long_entries == 0
    assert st.short_qty == 0.0


def test_sync_replaces_both_sides_and_zeroes_missing() -> None:
    t = PositionTracker()
    t.on_order_filled({"hold_side": "long", "trade_side": "open", "avg_price": 100, "cum_exec_qty": 1})
    t.on_order_filled({"hold_side": "short", "trade_side": "open", "avg_price": 100, "cum_exec_qty": 2})
    assert t.long_entries == 1 and t.short_entries == 1
    t.update_from_exchange([_pos("short", 2.0, 101.0)])   # 롱은 거래소에서 사라짐
    assert t.long_qty == 0 and t.long_entries == 0
    assert t.short_qty == 2.0 and t.short_avg_price == 101.0
    assert not t.is_flat
    t.update_from_exchange([])
    assert t.is_flat


def test_adopting_existing_position_sets_entry_count() -> None:
    t = PositionTracker()
    t.update_from_exchange([_pos("long", 0.5, 60000.0)])
    assert t.long_entries == 1 and t.long_margin == 10.0


def test_unfilled_order_does_not_move_position() -> None:
    t = PositionTracker()
    t.on_order_filled({"hold_side": "long", "trade_side": "open",
                       "avg_price": 100, "cum_exec_qty": 0, "qty": 5})
    assert t.long_qty == 0


def test_close_reduces_and_resets_entries() -> None:
    t = PositionTracker()
    t.on_order_filled({"hold_side": "long", "trade_side": "open", "avg_price": 100, "cum_exec_qty": 1})
    t.on_order_filled({"hold_side": "long", "trade_side": "close", "avg_price": 101, "cum_exec_qty": 1})
    assert t.long_qty == 0 and t.long_entries == 0 and t.is_flat


def test_trail_not_armed_for_tiny_move_but_stays_armed_once_set() -> None:
    # 로그의 상황: 평균 59676.9, 고점 59742.9 → +0.11%
    move = (59742.9 - 59676.9) / 59676.9
    assert not trail_armed(move, 0.003, 0.0)
    assert trail_armed(0.0035, 0.003, 0.0)
    assert trail_armed(0.0001, 0.003, 59700.0)   # 이미 가동된 스탑은 유지
    assert trail_armed(0.0, 0.0, 0.0)            # 0 이면 즉시 가동(기존 동작)
