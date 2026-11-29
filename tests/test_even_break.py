"""본전가와 상승분 비율 스탑."""
from strategies.strategy_01_grid_martingale.even_break import (
    even_break_price,
    lock_ratio_for_move,
    net_if_close,
    ratchet_stop,
)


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
