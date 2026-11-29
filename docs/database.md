# 데이터베이스 설계

> 엔진: SQLite + `aiosqlite` (비동기)  
> 파일 위치: 프로필별 분리 — `data/trading_live.db`(실운영) · `data/trading_demo.db`(데모)

## 설계 원칙

- **Logger Worker만 쓰기**: 엔진은 큐에 put_nowait()만 호출, 실제 DB 쓰기는 Worker
- **UI는 읽기 전용**: Streamlit은 SELECT만 수행
- **과거 OHLCV**: 별도 파일 `data/ohlcv_{symbol}_{interval}.db` 로 분리 (백테스트용)

## 테이블 목록

### 1. `candles` — 과거 OHLCV (백테스트용)

```sql
CREATE TABLE candles (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol      TEXT    NOT NULL,
    interval    TEXT    NOT NULL,       -- '1m', '15m', '1H' 등
    ts          INTEGER NOT NULL,       -- Unix ms (봉 시작 시각)
    open        REAL    NOT NULL,
    high        REAL    NOT NULL,
    low         REAL    NOT NULL,
    close       REAL    NOT NULL,
    volume      REAL    NOT NULL,
    turnover    REAL    NOT NULL,
    UNIQUE(symbol, interval, ts)
);
CREATE INDEX idx_candles ON candles(symbol, interval, ts);
```

### 2. `orders` — 주문 내역

```sql
CREATE TABLE orders (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id      TEXT    NOT NULL UNIQUE,  -- Bitget orderId
    client_oid    TEXT,
    symbol        TEXT    NOT NULL,
    side          TEXT    NOT NULL,         -- 'buy' / 'sell'
    hold_side     TEXT    NOT NULL,         -- 'long' / 'short'
    trade_side    TEXT    NOT NULL,         -- 'open' / 'close'
    order_type    TEXT    NOT NULL,         -- 'limit' / 'market'
    tif           TEXT,                     -- 'post_only' / 'gtc' / 'ioc'
    price         REAL,
    qty           REAL    NOT NULL,
    avg_price     REAL,
    cum_exec_qty  REAL    DEFAULT 0,
    status        TEXT    NOT NULL,         -- 'new' / 'filled' / 'cancelled'
    fee           REAL    DEFAULT 0,
    fee_coin      TEXT,
    is_maker      INTEGER DEFAULT 0,        -- 1=Maker, 0=Taker
    paper_mode    INTEGER DEFAULT 0,        -- 1=모의매매
    basket_id     INTEGER,                  -- 바스켓 FK
    created_at    INTEGER NOT NULL,         -- Unix ms
    updated_at    INTEGER NOT NULL
);
CREATE INDEX idx_orders_symbol ON orders(symbol, created_at);
CREATE INDEX idx_orders_basket ON orders(basket_id);
```

### 3. `baskets` — 바스켓 사이클

```sql
CREATE TABLE baskets (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol          TEXT    NOT NULL,
    strategy        TEXT    NOT NULL,       -- 'strategy_01'
    start_at        INTEGER NOT NULL,       -- 사이클 시작 Unix ms
    end_at          INTEGER,                -- 사이클 종료 Unix ms
    result          TEXT,                   -- 'tp' / 'sl' / 'manual' / NULL(진행중)
    long_entries    INTEGER DEFAULT 0,
    short_entries   INTEGER DEFAULT 0,
    realized_pnl    REAL    DEFAULT 0,
    total_fee       REAL    DEFAULT 0,
    maker_fee       REAL    DEFAULT 0,
    taker_fee       REAL    DEFAULT 0,
    net_pnl         REAL    DEFAULT 0,      -- realized_pnl - total_fee
    paper_mode      INTEGER DEFAULT 0
);
CREATE INDEX idx_baskets_symbol ON baskets(symbol, start_at);
```

### 4. `position_snapshots` — 포지션 스냅샷 (주기 기록)

```sql
CREATE TABLE position_snapshots (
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
CREATE INDEX idx_snapshots ON position_snapshots(symbol, ts);
```

### 5. `app_logs` — 애플리케이션 로그

```sql
CREATE TABLE app_logs (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts        INTEGER NOT NULL,
    level     TEXT    NOT NULL,   -- 'DEBUG' / 'INFO' / 'WARNING' / 'ERROR'
    module    TEXT,
    message   TEXT    NOT NULL
);
CREATE INDEX idx_logs_ts ON app_logs(ts);
CREATE INDEX idx_logs_level ON app_logs(level, ts);
```

## 주요 쿼리 예시

### 오늘 손익 요약
```sql
SELECT
    SUM(realized_pnl)  AS total_pnl,
    SUM(total_fee)     AS total_fee,
    SUM(net_pnl)       AS net_pnl,
    COUNT(*)           AS basket_count
FROM baskets
WHERE symbol = 'TQQQ'
  AND end_at IS NOT NULL
  AND end_at >= :today_start;
```

### Maker 비율 계산
```sql
SELECT
    ROUND(100.0 * SUM(is_maker) / COUNT(*), 1) AS maker_pct,
    SUM(CASE WHEN is_maker=1 THEN fee ELSE 0 END) AS maker_fee,
    SUM(CASE WHEN is_maker=0 THEN fee ELSE 0 END) AS taker_fee
FROM orders
WHERE symbol = 'TQQQ' AND status = 'filled';
```

### 백테스트용 OHLCV 조회
```sql
SELECT ts, open, high, low, close, volume
FROM candles
WHERE symbol = :symbol
  AND interval = :interval
  AND ts BETWEEN :start AND :end
ORDER BY ts ASC;
```

## 데이터 보존 정책

| 테이블 | 보존 기간 | 비고 |
|--------|-----------|------|
| `candles` | 무기한 | 백테스트 재사용 |
| `orders` | 무기한 | 감사·분석용 |
| `baskets` | 무기한 | 성과 통계용 |
| `position_snapshots` | 90일 | 주기적 정리 |
| `app_logs` | 30일 | 주기적 정리 |
