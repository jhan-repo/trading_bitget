"""본전가와 상승분 비율 스탑."""
import pytest

from strategies.strategy_01_grid_martingale.even_break import (
    avg_exit_price,
    clamp_profit_floor,
    close_pnl_margin,
    even_break_price,
    extreme_cleared_even_break,
    lock_ratio_for_move,
    net_if_close,
    net_target_price,
    price_reached_avg_exit,
    protects_even_break,
    ratchet_stop,
    slice_close_net,
)


def test_avg_exit_is_one_percent_beyond_the_average() -> None:
    """첫 진입·추가 진입 모두 그 평균에서 1% 이익이면 청산가다."""
    avg = 60706.25
    long_exit = avg_exit_price("long", avg, 0.01)
    short_exit = avg_exit_price("short", avg, 0.01)
    assert long_exit == pytest.approx(avg * 1.01)
    assert short_exit == pytest.approx(avg * 0.99)
    assert avg_exit_price("long", avg, 0.0) == 0.0

    fee_be = even_break_price("long", avg, 0.0089, open_fee=0.18, funding_cost=0.0, close_fee_rate=0.0006)
    assert fee_be < avg * 1.002
    assert long_exit > fee_be
    # 수수료 본전 아래·사이에서는 아직 아니다. 평균+1%에 되돌아오면 청산이다.
    assert not price_reached_avg_exit("long", fee_be - 10, long_exit)
    assert not price_reached_avg_exit("long", (avg + long_exit) / 2, long_exit)
    assert price_reached_avg_exit("long", long_exit, long_exit)
    assert price_reached_avg_exit("long", long_exit + 1, long_exit)
    assert price_reached_avg_exit("short", short_exit, short_exit)
    assert not price_reached_avg_exit("short", avg, short_exit)


def test_net_target_price_includes_entry_and_exit_fees() -> None:
    """1% 순익 가격은 평균+1%보다 수수료만큼 더 유리한 쪽이다."""
    avg, qty, fee, rate = 47000.0, 0.02, 0.4, 0.0006
    target = avg * qty * 0.01
    long_px = net_target_price("long", avg, qty, fee, 0.0, rate, target)
    short_px = net_target_price("short", avg, qty, fee, 0.0, rate, target)
    assert long_px > avg * 1.01
    assert short_px < avg * 0.99
    assert net_if_close("long", long_px, avg, qty, fee, 0.0, rate) == pytest.approx(target)
    assert net_if_close("short", short_px, avg, qty, fee, 0.0, rate) == pytest.approx(target)
    assert net_target_price("long", avg, qty, fee, 0.0, rate, 0.0) == pytest.approx(
        even_break_price("long", avg, qty, fee, 0.0, rate)
    )


def test_profit_floor_does_not_sit_on_the_loss_side_of_even_break() -> None:
    assert clamp_profit_floor("long", 99.0, 100.5) == 100.5
    assert clamp_profit_floor("long", 101.0, 100.5) == 101.0
    assert clamp_profit_floor("short", 101.0, 99.4) == 99.4
    assert clamp_profit_floor("short", 98.0, 99.4) == 98.0


def test_seventy_percent_trail_is_measured_back_from_the_high() -> None:
    """롱 60000, 고점 62000, 70% → 고점에서 상승분 30%를 내준 61400."""
    stop, hit = ratchet_stop("long", 60000.0, 62000.0, 61600.0, 0.0, 0.70, 0.0)
    assert stop == pytest.approx(61400.0)
    assert hit is False
    # 고점에서 600포인트 내려와 스탑에 닿으면 청산이다.
    held, closed = ratchet_stop("long", 60000.0, 62000.0, 61400.0, stop, 0.70, 0.0)
    assert held == pytest.approx(61400.0)
    assert closed is True


def test_demo_scale_close_needs_more_than_the_fill_loss() -> None:
    """2026-12-08 11:09 숏 축소. 체결 손익 -0.78 은 마진 아래라 닫지 않는다."""
    qty = 0.0046
    cut = 0.0023
    avg = (0.0021 * 46770.0 + 0.0025 * 47123.6) / qty
    fee = 0.039287 + 0.047124
    price = 47280.7
    net = slice_close_net("short", price, avg, qty, cut, fee, 0.0, 0.0006)
    margin = close_pnl_margin(price * cut)
    assert net < -0.7
    assert net < margin
    # 평균 아래, 수수료와 마진을 넘긴 가격이면 손익이 0 이상이다.
    better = avg * (1.0 - 0.006)
    paid = slice_close_net("short", better, avg, qty, cut, fee, 0.0, 0.0006)
    assert paid >= close_pnl_margin(better * cut)
    assert paid > 0


def test_close_margin_covers_a_fifteenth_of_a_percent_slip() -> None:
    notional = 47280.7 * 0.0023
    assert close_pnl_margin(notional) > notional * 0.0015


def test_long_even_break_sits_above_average_after_fees() -> None:
    price = even_break_price("long", 100.0, 1.0, open_fee=0.02, funding_cost=0.05, close_fee_rate=0.0006)
    assert price > 100.0
    net = net_if_close("long", price, 100.0, 1.0, 0.02, 0.05, 0.0006)
    assert abs(net) < 1e-9


def test_short_even_break_sits_below_average_after_fees() -> None:
    price = even_break_price("short", 100.0, 1.0, open_fee=0.02, funding_cost=0.04, close_fee_rate=0.0006)
    assert price < 100.0


def test_entry_60000_peak_62000_locks_three_quarters_at_61500() -> None:
    ratio = lock_ratio_for_move(2000 / 60000, 0.01, 0.75, 2 / 3)
    assert ratio == 0.75
    stop, hit = ratchet_stop(
        "long", avg_price=60000, peak=62000, price=62000,
        stored_stop=0, lock_ratio=ratio, even_break=60040,
    )
    assert stop == 61500
    assert hit is False


def test_drop_through_61500_closes_the_long() -> None:
    stop, hit = ratchet_stop(
        "long", avg_price=60000, peak=62000, price=61000,
        stored_stop=61500, lock_ratio=0.75, even_break=60040,
    )
    assert stop == 61500
    assert hit is True


def test_higher_peak_raises_stop_and_does_not_lower_it() -> None:
    raised, hit = ratchet_stop(
        "long", avg_price=60000, peak=64000, price=64000,
        stored_stop=61500, lock_ratio=0.75, even_break=60040,
    )
    assert raised == 63000
    assert hit is False
    kept, _ = ratchet_stop(
        "long", avg_price=60000, peak=63000, price=63500,
        stored_stop=raised, lock_ratio=0.75, even_break=60040,
    )
    assert kept == 63000


def test_small_rise_uses_two_thirds() -> None:
    move = 100 / 60000
    ratio = lock_ratio_for_move(move, 0.01, 0.75, 2 / 3)
    assert ratio == 2 / 3
    stop, hit = ratchet_stop(
        "long", avg_price=60000, peak=60100, price=60100,
        stored_stop=0, lock_ratio=ratio, even_break=60010,
    )
    assert abs(stop - (60000 + 100 * (2 / 3))) < 1e-6
    assert hit is False


def test_even_break_above_ratio_stop_is_the_floor() -> None:
    stop, hit = ratchet_stop(
        "long", avg_price=60000, peak=62000, price=62000,
        stored_stop=0, lock_ratio=0.75, even_break=61600,
    )
    assert stop == 61600
    assert hit is False


def test_short_mirrors_the_lock() -> None:
    stop, hit = ratchet_stop(
        "short", avg_price=60000, peak=58000, price=58000,
        stored_stop=0, lock_ratio=0.75, even_break=59960,
    )
    assert stop == 58500
    assert hit is False
    stopped, hit_back = ratchet_stop(
        "short", avg_price=60000, peak=58000, price=58500,
        stored_stop=stop, lock_ratio=0.75, even_break=59960,
    )
    assert stopped == 58500
    assert hit_back is True


def test_live_short_65pct_lock_is_tighter_than_fee_breakeven() -> None:
    """23:00 KST 숏 0.022 @ 59333, 저점 59111, 잠금 65%, 본전 59284.67.

    65% 잠금(59188.7)이 수수료 포함 본전보다 이익이다. 되돌림은 그 가격에서
    청산되고, 본전을 넘어 손실로 두고 기다리지 않는다.
    """
    avg, qty, fee, rate = 59333.0, 0.022, 0.28070015468, 0.0006
    eb = even_break_price("short", avg, qty, fee, 0.0, rate)
    assert eb == pytest.approx(59284.6701, abs=1e-3)
    stop, hit = ratchet_stop(
        "short", avg_price=avg, peak=59111.0, price=59111.0,
        stored_stop=0.0, lock_ratio=0.65, even_break=eb,
    )
    assert stop == pytest.approx(59188.7, abs=1e-4)
    assert hit is False
    assert stop < eb
    assert net_if_close("short", stop, avg, qty, fee, 0.0, rate) > 0
    back, hit_back = ratchet_stop(
        "short", avg_price=avg, peak=59111.0, price=stop,
        stored_stop=stop, lock_ratio=0.65, even_break=eb,
    )
    assert back == pytest.approx(stop)
    assert hit_back is True
    # 본전을 지나 평균 위로 올라와도 청산 가격은 본전 손실 쪽이 아니다.
    through, hit_through = ratchet_stop(
        "short", avg_price=avg, peak=59111.0, price=eb + 30,
        stored_stop=stop, lock_ratio=0.65, even_break=eb,
    )
    assert through <= eb
    assert hit_through is True
    assert protects_even_break("short", through, eb)


def test_live_long_mirrors_tighter_lock_and_breakeven_floor() -> None:
    avg, qty, rate = 59333.0, 0.022, 0.0006
    fee = avg * qty * 0.0002
    eb = even_break_price("long", avg, qty, fee, 0.0, rate)
    peak = avg * 1.003
    assert extreme_cleared_even_break("long", peak, eb)
    stop, hit = ratchet_stop(
        "long", avg_price=avg, peak=peak, price=peak,
        stored_stop=0.0, lock_ratio=0.65, even_break=eb,
    )
    raw = avg + (peak - avg) * 0.65
    assert stop == pytest.approx(max(raw, eb))
    assert stop >= eb
    assert hit is False
    assert net_if_close("long", stop, avg, qty, fee, 0.0, rate) > -1e-9
    back, hit_back = ratchet_stop(
        "long", avg_price=avg, peak=peak, price=eb,
        stored_stop=stop, lock_ratio=0.65, even_break=eb,
    )
    assert back >= eb
    assert hit_back is True


def test_ratio_worse_than_breakeven_closes_at_breakeven_not_a_loss() -> None:
    """잠금이 본전보다 나쁘면 본전에 둔다. 롱·숏 모두 손실 쪽 가격은 없다."""
    eb_l = 60030.0
    stop_l, hit_l = ratchet_stop(
        "long", avg_price=60000, peak=60040, price=60040,
        stored_stop=0, lock_ratio=0.1, even_break=eb_l,
    )
    assert stop_l == eb_l and hit_l is False
    touched_l, hit_touch_l = ratchet_stop(
        "long", avg_price=60000, peak=60040, price=eb_l,
        stored_stop=stop_l, lock_ratio=0.1, even_break=eb_l,
    )
    assert touched_l == eb_l and hit_touch_l is True

    eb_s = 59970.0
    stop_s, hit_s = ratchet_stop(
        "short", avg_price=60000, peak=59960, price=59960,
        stored_stop=0, lock_ratio=0.1, even_break=eb_s,
    )
    assert stop_s == eb_s and hit_s is False
    touched_s, hit_touch_s = ratchet_stop(
        "short", avg_price=60000, peak=59960, price=eb_s,
        stored_stop=stop_s, lock_ratio=0.1, even_break=eb_s,
    )
    assert touched_s == eb_s and hit_touch_s is True


def test_moved_breakeven_does_not_leave_a_loss_side_stop() -> None:
    """추가·펀딩으로 본전이 옛 스탑보다 이익 쪽으로 움직이면 그 손실 쪽 스탑을 유지하지 않는다."""
    # 숏: 옛 스탑 59217 은 새 본전 59193 보다 위(손실). 가격은 그 사이에 있다.
    stop_s, hit_s = ratchet_stop(
        "short", avg_price=59333.0, peak=59155.0, price=59205.0,
        stored_stop=59217.3006, lock_ratio=0.65, even_break=59193.8155,
    )
    assert stop_s <= 59193.8155
    assert hit_s is True
    assert protects_even_break("short", stop_s, 59193.8155)

    # 롱: 옛 스탑 60100 은 새 본전 60140 보다 아래(손실).
    stop_l, hit_l = ratchet_stop(
        "long", avg_price=60000.0, peak=60200.0, price=60120.0,
        stored_stop=60100.0, lock_ratio=0.65, even_break=60140.0,
    )
    assert stop_l >= 60140.0
    assert hit_l is True
    assert protects_even_break("long", stop_l, 60140.0)


def test_add_keeps_tighter_lock_when_it_is_still_better_than_new_breakeven() -> None:
    """추격 체결로 평균이 바뀌어도, 기존 잠금이 새 본전보다 이익이면 느슨해지지 않는다."""
    old = 59188.7
    new_eb = 59150.0
    # 새 비율 스탑이 옛 잠금보다 아래(더 이익)면 그쪽으로 당긴다.
    tighter, hit = ratchet_stop(
        "short", avg_price=59220.0, peak=59000.0, price=59000.0,
        stored_stop=old, lock_ratio=0.65, even_break=new_eb,
    )
    raw = 59220.0 - (59220.0 - 59000.0) * 0.65
    assert tighter == pytest.approx(min(raw, new_eb, old))
    assert tighter <= new_eb
    assert tighter <= old
    assert hit is False
    # 새 계산이 더 느슨하면 옛 잠금을 유지한다.
    kept, hit_kept = ratchet_stop(
        "short", avg_price=59333.0, peak=59140.0, price=59140.0,
        stored_stop=old, lock_ratio=0.65, even_break=59284.67,
    )
    assert kept == pytest.approx(old)
    assert hit_kept is False


def test_no_stop_until_price_has_cleared_fee_breakeven() -> None:
    """본전을 못 넘긴 등락(진입 직후 수수료)에는 스탑을 만들지 않는다."""
    assert ratchet_stop(
        "long", avg_price=60000, peak=60020, price=60020,
        stored_stop=0, lock_ratio=0.65, even_break=60050,
    ) == (0.0, False)
    assert ratchet_stop(
        "short", avg_price=60000, peak=59980, price=59980,
        stored_stop=0, lock_ratio=0.65, even_break=59950,
    ) == (0.0, False)
    assert not extreme_cleared_even_break("long", 60020, 60050)
    assert not extreme_cleared_even_break("short", 59980, 59950)
