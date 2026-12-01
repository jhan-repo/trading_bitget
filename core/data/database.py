"""
aiosqlite 기반 데이터베이스 핸들러
스키마: docs/database.md 참조
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Optional, List, Dict, Any

import aiosqlite


_conn: Optional[aiosqlite.Connection] = None
_lock = asyncio.Lock()


async def init(db_path: str = "data/trading.db") -> aiosqlite.Connection:
    """DB 초기화 및 테이블 생성"""
    global _conn
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    _conn = await aiosqlite.connect(db_path)
    _conn.row_factory = aiosqlite.Row
    await _create_tables(_conn)
    return _conn


async def get_conn() -> aiosqlite.Connection:
    if _conn is None:
        raise RuntimeError("DB가 초기화되지 않았습니다. init()을 먼저 호출하세요.")
    return _conn


async def _create_tables(conn: aiosqlite.Connection) -> None:
    await conn.executescript("""
    PRAGMA journal_mode=WAL;
    PRAGMA synchronous=NORMAL;

    CREATE TABLE IF NOT EXISTS candles (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        symbol      TEXT    NOT NULL,
        interval    TEXT    NOT NULL,
        ts          INTEGER NOT NULL,
        open        REAL    NOT NULL,
        high        REAL    NOT NULL,
        low         REAL    NOT NULL,
        close       REAL    NOT NULL,
        volume      REAL    NOT NULL,
        turnover    REAL    NOT NULL DEFAULT 0,
        UNIQUE(symbol, interval, ts)
    );
    CREATE INDEX IF NOT EXISTS idx_candles ON candles(symbol, interval, ts);

    CREATE TABLE IF NOT EXISTS orders (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        order_id      TEXT    NOT NULL UNIQUE,
        client_oid    TEXT,
        symbol        TEXT    NOT NULL,
        side          TEXT    NOT NULL,
        hold_side     TEXT    NOT NULL,
        trade_side    TEXT    NOT NULL,
        order_type    TEXT    NOT NULL,
        tif           TEXT,
        price         REAL,
        qty           REAL    NOT NULL,
        avg_price     REAL,
        cum_exec_qty  REAL    DEFAULT 0,
        status        TEXT    NOT NULL,
        fee           REAL    DEFAULT 0,
        fee_coin      TEXT,
        realized_pnl  REAL,                 -- 청산 체결의 가격 손익. 진입은 NULL
        is_maker      INTEGER DEFAULT 0,
        paper_mode    INTEGER DEFAULT 0,
        basket_id     INTEGER,
        created_at    INTEGER NOT NULL,
        updated_at    INTEGER NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_orders_symbol ON orders(symbol, created_at);
    CREATE INDEX IF NOT EXISTS idx_orders_basket ON orders(basket_id);

    CREATE TABLE IF NOT EXISTS baskets (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        symbol          TEXT    NOT NULL,
        strategy        TEXT    NOT NULL DEFAULT 'strategy_01',
        start_at        INTEGER NOT NULL,
        end_at          INTEGER,
        result          TEXT,
        long_entries    INTEGER DEFAULT 0,
        short_entries   INTEGER DEFAULT 0,
        realized_pnl    REAL    DEFAULT 0,
        total_fee       REAL    DEFAULT 0,
        maker_fee       REAL    DEFAULT 0,
        taker_fee       REAL    DEFAULT 0,
        net_pnl         REAL    DEFAULT 0,
        paper_mode      INTEGER DEFAULT 0
    );
    CREATE INDEX IF NOT EXISTS idx_baskets_symbol ON baskets(symbol, start_at);

    CREATE TABLE IF NOT EXISTS position_snapshots (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        symbol          TEXT    NOT NULL,
        ts              INTEGER NOT NULL,
        last_price      REAL,
        long_qty        REAL    DEFAULT 0,
        long_avg_price  REAL    DEFAULT 0,
        long_liq_price  REAL    DEFAULT 0,
        long_upnl       REAL    DEFAULT 0,
        short_qty       REAL    DEFAULT 0,
        short_avg_price REAL    DEFAULT 0,
        short_liq_price REAL    DEFAULT 0,
        short_upnl      REAL    DEFAULT 0,
        basket_pnl      REAL    DEFAULT 0,
        margin_used     REAL    DEFAULT 0,
        margin_loss_pct REAL    DEFAULT 0
    );
    CREATE INDEX IF NOT EXISTS idx_snapshots ON position_snapshots(symbol, ts);

    CREATE TABLE IF NOT EXISTS app_logs (
        id        INTEGER PRIMARY KEY AUTOINCREMENT,
        ts        INTEGER NOT NULL,
        level     TEXT    NOT NULL,
        module    TEXT,
        message   TEXT    NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_logs_ts ON app_logs(ts);
    CREATE INDEX IF NOT EXISTS idx_logs_level ON app_logs(level, ts);
    """)
    await _ensure_order_columns(conn)
    await conn.commit()


async def _ensure_order_columns(conn: aiosqlite.Connection) -> None:
    """이미 만들어진 DB에도 청산 손익 칸을 붙인다."""
    async with conn.execute("PRAGMA table_info(orders)") as cur:
        rows = await cur.fetchall()
    names = {str(r[1]) for r in rows}
    if "realized_pnl" not in names:
        await conn.execute("ALTER TABLE orders ADD COLUMN realized_pnl REAL")


# ── OHLCV ────────────────────────────────────────────────────────────────────

async def insert_candles(symbol: str, interval: str,
                         rows: List[Dict[str, Any]]) -> int:
    """OHLCV 봉 대량 삽입 (중복 무시). rows: [{ts,open,high,low,close,volume,turnover}]"""
    conn = await get_conn()
    inserted = 0
    async with _lock:
        for r in rows:
            try:
                await conn.execute(
                    "INSERT OR IGNORE INTO candles "
                    "(symbol,interval,ts,open,high,low,close,volume,turnover) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (symbol, interval, r["ts"], r["open"], r["high"],
                     r["low"], r["close"], r["volume"], r.get("turnover", 0)),
                )
                inserted += 1
            except Exception:
                pass
        await conn.commit()
    return inserted


async def fetch_candles(symbol: str, interval: str,
                        start_ts: int, end_ts: int) -> List[Dict]:
    conn = await get_conn()
    async with conn.execute(
        "SELECT ts,open,high,low,close,volume,turnover FROM candles "
        "WHERE symbol=? AND interval=? AND ts BETWEEN ? AND ? ORDER BY ts",
        (symbol, interval, start_ts, end_ts),
    ) as cur:
        rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def candle_coverage(
    symbol: Optional[str] = None,
    interval: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """종목·타임프레임별 저장된 봉 구간. {symbol, interval, count, min_ts, max_ts}"""
    conn = await get_conn()
    sql = (
        "SELECT symbol, interval, COUNT(*) AS count, "
        "MIN(ts) AS min_ts, MAX(ts) AS max_ts FROM candles"
    )
    where: List[str] = []
    params: List[Any] = []
    if symbol:
        where.append("symbol=?")
        params.append(symbol)
    if interval:
        where.append("interval=?")
        params.append(interval)
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " GROUP BY symbol, interval ORDER BY symbol, interval"
    async with conn.execute(sql, params) as cur:
        rows = await cur.fetchall()
    return [dict(r) for r in rows]


# ── Orders ───────────────────────────────────────────────────────────────────

async def insert_order(o: Dict[str, Any]) -> None:
    conn = await get_conn()
    async with _lock:
        await conn.execute(
            "INSERT OR IGNORE INTO orders "
            "(order_id,client_oid,symbol,side,hold_side,trade_side,"
            "order_type,tif,price,qty,avg_price,cum_exec_qty,status,"
            "fee,fee_coin,is_maker,paper_mode,basket_id,realized_pnl,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (o.get("order_id",""), o.get("client_oid"), o.get("symbol",""),
             o.get("side",""), o.get("hold_side",""), o.get("trade_side",""),
             o.get("order_type",""), o.get("tif"), o.get("price"),
             o.get("qty",0), o.get("avg_price"), o.get("cum_exec_qty",0),
             o.get("status",""), o.get("fee",0), o.get("fee_coin"),
             int(o.get("is_maker",0)), int(o.get("paper_mode",0)),
             o.get("basket_id"), o.get("realized_pnl"),
             o.get("created_at",0), o.get("updated_at",0)),
        )
        await conn.commit()


async def update_order_status(order_id: str, status: str,
                              avg_price: float = 0.0, cum_exec_qty: float = 0.0,
                              fee: float = 0.0, is_maker: int = 0,
                              updated_at: int = 0) -> None:
    conn = await get_conn()
    async with _lock:
        await conn.execute(
            "UPDATE orders SET status=?,avg_price=?,cum_exec_qty=?,"
            "fee=?,is_maker=?,updated_at=? WHERE order_id=?",
            (status, avg_price, cum_exec_qty, fee, is_maker, updated_at, order_id),
        )
        await conn.commit()


# ── Baskets ──────────────────────────────────────────────────────────────────

async def open_basket(symbol: str, start_at: int, paper_mode: bool = False) -> int:
    """바스켓 시작 기록. paper_mode 컬럼은 과거 DB 호환용(항상 0)."""
    conn = await get_conn()
    async with _lock:
        cur = await conn.execute(
            "INSERT INTO baskets (symbol,start_at,paper_mode) VALUES (?,?,?)",
            (symbol, start_at, int(paper_mode)),
        )
        await conn.commit()
        return cur.lastrowid  # type: ignore


async def close_basket(basket_id: int, result: str, end_at: int,
                       realized_pnl: float, total_fee: float,
                       maker_fee: float, taker_fee: float,
                       long_entries: int, short_entries: int) -> None:
    net_pnl = realized_pnl - total_fee
    conn = await get_conn()
    async with _lock:
        await conn.execute(
            "UPDATE baskets SET end_at=?,result=?,realized_pnl=?,total_fee=?,"
            "maker_fee=?,taker_fee=?,net_pnl=?,long_entries=?,short_entries=? "
            "WHERE id=?",
            (end_at, result, realized_pnl, total_fee, maker_fee, taker_fee,
             net_pnl, long_entries, short_entries, basket_id),
        )
        await conn.commit()


# ── Statistics ───────────────────────────────────────────────────────────────

async def get_today_stats(symbol: str, today_start_ms: int) -> Dict:
    conn = await get_conn()
    async with conn.execute(
        "SELECT COALESCE(SUM(realized_pnl),0) AS pnl, "
        "COALESCE(SUM(total_fee),0) AS fee, "
        "COALESCE(SUM(net_pnl),0) AS net, COUNT(*) AS cnt "
        "FROM baskets WHERE symbol=? AND end_at IS NOT NULL AND end_at>=?",
        (symbol, today_start_ms),
    ) as cur:
        row = await cur.fetchone()
    return dict(row) if row else {}


async def close() -> None:
    global _conn
    if _conn:
        await _conn.close()
        _conn = None
