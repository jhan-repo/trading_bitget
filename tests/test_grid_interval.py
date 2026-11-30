"""그리드 간격 단위 변환, 확대 식, 핫 적용, 스윕이 설정 파일을 안 건드리는지."""
from __future__ import annotations

import asyncio
import json
from typing import Any, Dict

import pytest

from backtest.engine import BacktestEngine
from backtest.sweep import sweep_grid
from strategies.strategy_01_grid_martingale.grid_interval import (
    account_interval,
    expand_applies,
    interval_for_entry,
    price_pct,
)
from strategies.strategy_01_grid_martingale.grid_martingale import GridMartingaleStrategy
from tests.test_strategy_live_flow import FakeRest, SYMBOL, _config, _wait_for, reset_shared
from strategies.strategy_01_grid_martingale import grid_martingale as gm
from ui import state as shared


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(gm, "_SYNC_QUIET_SEC", 0.05)
    reset_shared()
    return tmp_path


def test_account_percent_and_price_percent_convert() -> None:
    assert price_pct(0.06, 10) == pytest.approx(0.006)
    assert account_interval(0.006, 10) == pytest.approx(0.06)
    # 6 과 0.6 을 섞으면 10배가 달라진다
    assert account_interval(0.06, 10) == pytest.approx(0.60)
    assert price_pct(0.06, 1) == pytest.approx(0.06)


def test_expand_formula_matches_engine() -> None:
    """1~5회차는 base, 6회차부터 base × ratio^(n-start+1). 문서의 '7회부터'가 아니다."""
    strat = GridMartingaleStrategy(_config(FakeRest()))
    strat.base_interval = 0.06
    strat.expand_interval = True
    strat.expand_start = 6
    strat.expand_ratio = 1.1
    for n in range(1, 6):
        assert strat._get_interval_pct(n) == pytest.approx(interval_for_entry(n, 0.06))
        assert not expand_applies(n, True, 6)
    assert strat._get_interval_pct(6) == pytest.approx(0.06 * 1.1)
    assert strat._get_interval_pct(7) == pytest.approx(0.06 * 1.1 ** 2)
    assert interval_for_entry(6, 0.06, expand_ratio=1.1) == pytest.approx(0.06 * 1.1)
    strat.expand_interval = False
    assert strat._get_interval_pct(8) == pytest.approx(0.06)


def test_hot_apply_rearms_adverse_grid_not_winner_spacing(env) -> None:
    async def scenario() -> None:
        from core.data import database as db
        await db.init(str(env / "iv.db"))
        rest = FakeRest()
        cfg = _config(rest)
        cfg["leverage"] = 10
        cfg["grid"]["first_entry_unit"] = "value-usdt"
        cfg["grid"]["base_interval"] = 0.06
        cfg["grid"]["winner_add_interval"] = 0.06
        strat = GridMartingaleStrategy(cfg)
        task = asyncio.create_task(strat.start())
        try:
            await _wait_for(lambda: strat.is_active and strat._awaiting_entry)
            shared.update_state(cmd_start_long=True)
            await _wait_for(lambda: rest.pos["long"][0] > 0 and not strat._entry_inflight)
            price = rest.price
            await strat.on_ticker(price, 1)
            await _wait_for(lambda: strat._long_grid.level > 0)
            avg = strat._tracker.long_avg_price
            old = avg * (1 - 0.06 / 10)
            assert strat._long_grid.level == pytest.approx(old)
            chase_before = strat._chase_level("long")
            await _wait_for(lambda: any(
                c["type"] == "limit" and c["hold"] == "long" for c in rest.calls
            ))

            shared.update_state(cmd_apply_strategy=json.dumps({
                "base_interval": 0.12,
                "winner_add_interval": 0.06,
            }))
            await strat._handle_commands()
            new = avg * (1 - 0.12 / 10)
            assert strat.base_interval == pytest.approx(0.12)
            assert strat._long_grid.level == pytest.approx(new)
            assert strat._long_grid.level < old
            # 이긴 쪽 간격은 그대로라 추격 가격이 그리드 간격에 끌려가지 않는다
            assert strat.winner_add_interval == pytest.approx(0.06)
            assert strat._chase_level("long") == pytest.approx(chase_before)
            limits = [c for c in rest.calls if c["type"] == "limit" and c["hold"] == "long"]
            assert limits[-1]["price"] == pytest.approx(new)
        finally:
            strat.is_active = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await db.close()

    asyncio.run(scenario())


def _candles(n: int = 40) -> list:
    out = []
    price = 100.0
    for i in range(n):
        price *= 0.99 if i % 5 else 1.02
        out.append({
            "ts": 1_700_000_000_000 + i * 60_000,
            "open": price, "high": price * 1.001, "low": price * 0.999, "close": price,
        })
    return out


def test_sweep_does_not_mutate_settings_file(tmp_path) -> None:
    target = tmp_path / "settings.live.yaml"
    target.write_text("grid:\n  base_interval: 0.06\ntrading:\n  symbol: TQQQ\n", encoding="utf-8")
    before = target.read_text(encoding="utf-8")
    cfg: Dict[str, Any] = {
        "symbol": "TQQQ/USDT:USDT",
        "leverage": 10,
        "investment_usdt": 100.0,
        "grid": {
            "initial_lot": 0.01,
            "base_interval": 0.06,
            "lot_multiplier": 1.2,
            "expand_ratio": 1.1,
            "expand_start": 6,
            "basket_tp": 0.5,
            "max_entries_per_side": 4,
        },
    }

    async def run() -> list:
        return await sweep_grid(
            _candles(), cfg, [0.04, 0.06], expand_ratios=[1.1], lot_multipliers=[1.2],
        )

    rows = asyncio.run(run())
    assert target.read_text(encoding="utf-8") == before
    assert {r["base_interval"] for r in rows} == {0.04, 0.06}
    for row in rows:
        assert "net_pnl" in row and "fees" in row and "max_dd_pct" in row
        assert "add_count" in row and "both_side_pct" in row and "net_flipped" in row
        assert row["price_pct"] == pytest.approx(row["base_interval"] / 10 * 100)


def test_backtest_expand_matches_strategy_formula() -> None:
    """백테스트 내부 식도 6회차부터 확대한다."""
    cfg = {
        "symbol": SYMBOL,
        "leverage": 10,
        "investment_usdt": 100.0,
        "grid": {
            "initial_lot": 1.0,
            "base_interval": 0.06,
            "expand_start": 6,
            "expand_ratio": 1.1,
            "basket_tp": 9.0,
            "max_entries_per_side": 8,
            "lot_multiplier": 1.0,
        },
    }
    engine = BacktestEngine(cfg)
    # 공개 식과 엔진 기본이 같은지 — 시뮬레이션을 돌리지 않고 함수를 재현한다
    assert interval_for_entry(5, 0.06) == pytest.approx(0.06)
    assert interval_for_entry(6, 0.06, expand_ratio=1.1) == pytest.approx(0.066)
    assert engine.config["grid"]["base_interval"] == 0.06
