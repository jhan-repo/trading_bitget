"""cost-usdt / value-usdt 환산."""
from strategies.strategy_01_grid_martingale.entry_amount import (
    entry_margin,
    entry_notional,
    normalize_entry_unit,
    parse_entry_unit,
)


def test_missing_unit_is_cost_usdt() -> None:
    assert normalize_entry_unit(None) == "cost-usdt"
    assert normalize_entry_unit("") == "cost-usdt"
    assert normalize_entry_unit("cost") == "cost-usdt"
    assert parse_entry_unit("nope") is None
    assert normalize_entry_unit("nope") == "cost-usdt"


def test_cost_is_margin_and_value_is_notional() -> None:
    assert entry_notional(10.0, 10, "cost-usdt") == 100.0
    assert entry_margin(10.0, 10, "cost-usdt") == 10.0
    assert entry_notional(10.0, 10, "value-usdt") == 10.0
    assert entry_margin(10.0, 10, "value-usdt") == 1.0
    assert entry_notional(10.0, 1, "cost-usdt") == 10.0
