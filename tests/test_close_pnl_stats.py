"""청산 체결 손익이 주문·오늘 집계·대시보드 통계로 이어지는지."""
from __future__ import annotations

import asyncio
import sqlite3

import pytest

from backtest.metrics import summarize_fills
from ui import state as shared
from ui.state import note_fill_stats
from utils.symbol import symbol_query_keys


def test_symbol_query_covers_display_and_ccxt() -> None:
    short = symbol_query_keys("BTC")
    full = symbol_query_keys("BTC/USDT:USDT")
    assert "BTC" in short and "BTC/USDT:USDT" in short
    assert "BTC" in full and "BTC/USDT:USDT" in full


def test_summarize_fills_nets_close_pnl_against_every_fee() -> None:
    orders = [
        {"trade_side": "open", "fee": 1.0, "is_maker": 1, "realized_pnl": None},
        {"trade_side": "close", "fee": 0.5, "is_maker": 0, "realized_pnl": 10.0},
        {"trade_side": "close", "fee": 0.5, "is_maker": 0, "realized_pnl": -4.0},
        {"trade_side": "close", "fee": 0.2, "is_maker": 0, "realized_pnl": None},
    ]
    stats = summarize_fills(orders, investment=100.0)
    assert stats["fill_count"] == 4
    assert stats["close_count"] == 3
    assert stats["priced_closes"] == 2
    assert stats["unknown_closes"] == 1
    assert stats["total_pnl"] == pytest.approx(6.0)
    assert stats["total_fee"] == pytest.approx(2.2)
    assert stats["total_net_pnl"] == pytest.approx(3.8)
    assert stats["win_count"] == 1
    assert stats["loss_count"] == 1
    assert stats["win_rate_pct"] == pytest.approx(50.0)
    assert stats["roi_pct"] == pytest.approx(3.8)


def test_note_fill_stats_resets_on_a_new_seoul_day() -> None:
    shared._state = shared.SharedState(
        stats_day="2000-01-01",
        today_realized_pnl=9.0,
        today_fee=1.0,
        today_trades=4,
        today_maker_count=3,
        today_taker_count=1,
    )
    note_fill_stats("close", 2.0, 0.1, False)
    state = shared.get_state()
    assert state.stats_day != "2000-01-01"
    assert state.today_realized_pnl == pytest.approx(2.0)
    assert state.today_fee == pytest.approx(0.1)
    assert state.today_net_pnl == pytest.approx(1.9)
    assert state.today_trades == 1
    assert state.today_taker_count == 1
    note_fill_stats("open", None, 0.2, True)
    state = shared.get_state()
    assert state.today_realized_pnl == pytest.approx(2.0)
    assert state.today_fee == pytest.approx(0.3)
    assert state.today_net_pnl == pytest.approx(1.7)
    assert state.today_maker_count == 1
    assert state.today_trades == 2


def test_existing_orders_table_gains_realized_pnl(tmp_path) -> None:
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as raw:
        raw.execute(
            """
            CREATE TABLE orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id TEXT NOT NULL UNIQUE,
                client_oid TEXT,
                symbol TEXT NOT NULL,
                side TEXT NOT NULL,
                hold_side TEXT NOT NULL,
                trade_side TEXT NOT NULL,
                order_type TEXT NOT NULL,
                tif TEXT,
                price REAL,
                qty REAL NOT NULL,
                avg_price REAL,
                cum_exec_qty REAL DEFAULT 0,
                status TEXT NOT NULL,
                fee REAL DEFAULT 0,
                fee_coin TEXT,
                is_maker INTEGER DEFAULT 0,
                paper_mode INTEGER DEFAULT 0,
                basket_id INTEGER,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            )
            """
        )
        raw.commit()

    async def scenario() -> None:
        import core.data.database as db

        db._conn = None
        await db.init(str(path))
        await db.insert_order({
            "order_id": "c1",
            "symbol": "BTC/USDT:USDT",
            "side": "sell",
            "hold_side": "long",
            "trade_side": "close",
            "order_type": "market",
            "qty": 0.01,
            "avg_price": 100.0,
            "status": "filled",
            "fee": 0.02,
            "realized_pnl": 1.25,
            "created_at": 1,
            "updated_at": 1,
        })
        conn = await db.get_conn()
        async with conn.execute(
            "SELECT symbol, realized_pnl FROM orders WHERE trade_side='close'"
        ) as cur:
            row = await cur.fetchone()
        await db.close()
        assert row["symbol"] == "BTC/USDT:USDT"
        assert row["realized_pnl"] == pytest.approx(1.25)

    asyncio.run(scenario())
