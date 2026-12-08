"""
대시보드 — 매매 통계
"""
import asyncio
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from backtest.metrics import calc_metrics, summarize_fills
from ui.state import get_state
from utils import instance as inst
from utils.symbol import symbol_query_keys, to_display_symbol

PROFILE = inst.env_profile() or inst.PROFILE_LIVE
_SEOUL = ZoneInfo("Asia/Seoul")

st.title(f"📊 대시보드 · {inst.badge(PROFILE)}")
st.caption(
    "끝난 바스켓과 청산 체결의 통계입니다. 진입과 청산은 매매 페이지에서 합니다. "
    f"DB `{inst.db_path(PROFILE)}`"
)


def load_cfg():
    return inst.load_settings(PROFILE)


def _seoul_midnight_ms(now: datetime | None = None) -> int:
    clock = now or datetime.now(_SEOUL)
    start = clock.replace(hour=0, minute=0, second=0, microsecond=0)
    return int(start.timestamp() * 1000)


def _period_start_ms(period: str, now: datetime | None = None) -> int:
    clock = now or datetime.now(_SEOUL)
    if period == "오늘":
        return _seoul_midnight_ms(clock)
    days = {"7일": 7, "30일": 30, "전체": 3650}.get(period, 30)
    return int((clock - timedelta(days=days)).timestamp() * 1000)


def _symbol_keys(config_symbol: str, engine_symbol: str) -> list[str]:
    keys: list[str] = []
    for raw in (engine_symbol, config_symbol):
        for key in symbol_query_keys(raw):
            if key not in keys:
                keys.append(key)
    return keys


def _in_clause(keys: list[str]) -> tuple[str, list[str]]:
    if not keys:
        return "1=1", []
    marks = ",".join("?" * len(keys))
    return f"symbol IN ({marks})", list(keys)


async def _fetch(db_path: str, symbols: list[str], since_ms: int) -> tuple[list, list]:
    from core.data import database as db

    where, params = _in_clause(symbols)
    await db.init(db_path)
    try:
        conn = await db.get_conn()
        async with conn.execute(
            f"SELECT * FROM baskets WHERE {where} AND end_at IS NOT NULL AND end_at>=? "
            "ORDER BY start_at",
            (*params, since_ms),
        ) as cur:
            baskets = [dict(r) for r in await cur.fetchall()]
        async with conn.execute(
            f"SELECT * FROM orders WHERE {where} AND status IN ('filled','closed') "
            "AND created_at>=? ORDER BY created_at",
            (*params, since_ms),
        ) as cur:
            orders = [dict(r) for r in await cur.fetchall()]
        return baskets, orders
    finally:
        await db.close()


def _since(row: dict, key: str) -> int:
    try:
        return int(row.get(key) or 0)
    except (TypeError, ValueError):
        return 0


def _render_today(stats: dict, reversals: int) -> None:
    st.subheader("오늘")
    t1, t2, t3, t4, t5 = st.columns(5)
    t1.metric("실현 손익", f"{stats.get('total_pnl', 0):+.4f}")
    t2.metric("수수료", f"{stats.get('total_fee', 0):.4f}")
    t3.metric("순 손익", f"{stats.get('total_net_pnl', 0):+.4f}")
    t4.metric("체결", f"{stats.get('fill_count', 0)}")
    t5.metric("방향 전환", f"{reversals}")
    st.caption(
        f"Maker {stats.get('maker_count', 0)} · Taker {stats.get('taker_count', 0)}"
        f" · 청산 {stats.get('close_count', 0)}건"
        " · 서울 시간 0시 이후. 실현 손익은 청산 주문만 합산합니다."
    )
    unknown = int(stats.get("unknown_closes") or 0)
    if unknown:
        st.caption(f"손익이 기록되기 전의 청산 {unknown}건은 실현 손익에 포함되지 않습니다.")


def _render_fee(maker_fee: float, taker_fee: float) -> None:
    st.subheader("수수료")
    all_taker_est = (maker_fee + taker_fee) / 0.0002 * 0.0006 if (maker_fee + taker_fee) > 0 else 0
    col_fee1, col_fee2 = st.columns(2)
    with col_fee1:
        fig_fee = go.Figure(data=[go.Pie(
            labels=["Maker 수수료", "Taker 수수료"],
            values=[max(maker_fee, 0.0), max(taker_fee, 0.0)],
            hole=0.4,
            marker_colors=["#00cc88", "#ff4444"],
        )])
        fig_fee.update_layout(title="Maker / Taker", height=250, margin=dict(l=0, r=0, t=30, b=0))
        st.plotly_chart(fig_fee, use_container_width=True)
    with col_fee2:
        st.metric("실제 수수료", f"{maker_fee + taker_fee:.4f} USDT")
        st.metric("전체 Taker 가정", f"{all_taker_est:.4f} USDT")
        saved = all_taker_est - (maker_fee + taker_fee)
        st.metric("절감 금액", f"{saved:.4f} USDT")


def _render_curve(series: list, title: str, axis: str) -> None:
    if not series:
        return
    cumulative = []
    cum = 0.0
    for value in series:
        cum += float(value)
        cumulative.append(cum)
    fig = go.Figure()
    fig.add_trace(go.Scatter(
        y=cumulative, mode="lines+markers", name=title,
        line=dict(color="#00cc88", width=2),
        fill="tozeroy", fillcolor="rgba(0,204,136,0.1)",
    ))
    fig.update_layout(
        title=title, height=280,
        xaxis_title=axis, yaxis_title="USDT",
        margin=dict(l=0, r=0, t=30, b=0),
    )
    st.plotly_chart(fig, use_container_width=True)


def _render_closes(orders: list) -> None:
    closes = [o for o in orders if str(o.get("trade_side") or "") == "close"]
    closes.sort(key=lambda row: _since(row, "created_at"), reverse=True)
    if not closes:
        return
    st.subheader("청산 체결")
    frame = pd.DataFrame(closes)
    frame["시각"] = pd.to_datetime(frame["created_at"], unit="ms").dt.tz_localize("UTC").dt.tz_convert(_SEOUL).dt.strftime("%m/%d %H:%M")
    frame["방향"] = frame["hold_side"].map({"long": "롱", "short": "숏"}).fillna(frame["hold_side"])
    frame["체결가"] = frame["avg_price"].where(frame["avg_price"].fillna(0) > 0, frame.get("price"))
    frame["손익"] = frame["realized_pnl"] - frame["fee"].fillna(0)
    missing = frame["realized_pnl"].isna()
    frame.loc[missing, "손익"] = None
    show = frame[["시각", "방향", "체결가", "qty", "fee", "realized_pnl", "손익"]].rename(columns={
        "qty": "수량", "fee": "수수료", "realized_pnl": "가격손익",
    })
    st.dataframe(
        show,
        use_container_width=True,
        hide_index=True,
        column_config={
            "체결가": st.column_config.NumberColumn(format="%.4f"),
            "수량": st.column_config.NumberColumn(format="%.6f"),
            "수수료": st.column_config.NumberColumn(format="%.4f"),
            "가격손익": st.column_config.NumberColumn(format="%+.4f"),
            "손익": st.column_config.NumberColumn(format="%+.4f"),
        },
    )
    st.caption("손익은 가격 손익에서 그 청산 주문의 수수료를 뺀 값입니다. 진입 수수료는 위 수수료 합계에 포함됩니다.")


cfg = load_cfg()
config_symbol = str(cfg.get("trading", {}).get("symbol", "BTC"))
db_path = cfg.get("database", {}).get("path", inst.db_path(PROFILE))
s = get_state()
symbols = _symbol_keys(config_symbol, str(s.symbol or ""))
label = to_display_symbol(s.symbol or config_symbol) or config_symbol
investment = float(cfg.get("trading", {}).get("investment_usdt", 100.0))

period = st.radio("기간", ["오늘", "7일", "30일", "전체"], horizontal=True, index=2)
today_ms = _seoul_midnight_ms()
period_ms = _period_start_ms(period)
since_ms = min(today_ms, period_ms)

try:
    baskets, orders = asyncio.run(_fetch(db_path, symbols, since_ms))
except Exception as e:
    st.warning(f"DB 조회 실패: {e}")
    baskets, orders = [], []

today_orders = [o for o in orders if _since(o, "created_at") >= today_ms]
period_orders = [o for o in orders if _since(o, "created_at") >= period_ms]
period_baskets = [b for b in baskets if _since(b, "end_at") >= period_ms]
today_stats = summarize_fills(today_orders, investment)
_render_today(today_stats, int(getattr(s, "today_reversals", 0) or 0))
if s.symbol:
    st.caption(f"엔진 종목 {s.symbol}")

st.divider()
st.subheader(f"{label} 성과 ({period})")

if period_baskets:
    metrics = calc_metrics(period_baskets, investment)
    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("순 수익", f"{metrics.get('total_net_pnl', 0):+.4f} USDT")
    c2.metric("수익률", f"{metrics.get('roi_pct', 0):+.2f}%")
    c3.metric("MDD", f"-{metrics.get('mdd_pct', 0):.2f}%")
    c4.metric("승률", f"{metrics.get('win_rate_pct', 0):.1f}%")
    c5.metric("바스켓", f"{metrics.get('total_baskets', 0)}건")
    c6, c7, c8 = st.columns(3)
    c6.metric("Maker 비율", f"{metrics.get('maker_pct', 0):.1f}%")
    c7.metric("총 수수료", f"{metrics.get('total_fee', 0):.4f} USDT")
    c8.metric("수수료 절감 추정", f"{metrics.get('fee_saved_est', 0):.4f} USDT")
    if period_orders:
        st.caption(f"체결 {len(period_orders)}건")
    _render_curve(metrics.get("net_pnl_series", []), "누적 순 손익", "바스켓 #")
    _render_fee(float(metrics.get("maker_fee", 0) or 0), float(metrics.get("taker_fee", 0) or 0))

    st.subheader("바스켓 사이클")
    df = pd.DataFrame(period_baskets)
    df = df.sort_values("end_at", ascending=False, kind="mergesort")
    df["start_dt"] = pd.to_datetime(df["start_at"], unit="ms").dt.tz_localize("UTC").dt.tz_convert(_SEOUL).dt.strftime("%m/%d %H:%M")
    df["end_dt"] = pd.to_datetime(df["end_at"], unit="ms").dt.tz_localize("UTC").dt.tz_convert(_SEOUL).dt.strftime("%m/%d %H:%M")
    df["소요(분)"] = ((df["end_at"] - df["start_at"]) / 60_000).round(1)
    df["결과"] = df["result"].map({"tp": "익절", "sl": "손절", "manual": "수동"})
    display = df[["start_dt", "end_dt", "소요(분)", "결과",
                  "long_entries", "short_entries", "realized_pnl",
                  "total_fee", "net_pnl"]].rename(columns={
        "start_dt": "시작", "end_dt": "종료",
        "long_entries": "롱", "short_entries": "숏",
        "realized_pnl": "실현P&L", "total_fee": "수수료", "net_pnl": "순P&L",
    })
    st.dataframe(display, use_container_width=True, hide_index=True)
else:
    fill_stats = summarize_fills(period_orders, investment)
    if fill_stats.get("priced_closes"):
        st.caption("이 기간에 끝난 바스켓은 없습니다. 청산된 주문의 손익으로 집계합니다.")
        c1, c2, c3, c4, c5 = st.columns(5)
        c1.metric("순 수익", f"{fill_stats.get('total_net_pnl', 0):+.4f} USDT")
        c2.metric("수익률", f"{fill_stats.get('roi_pct', 0):+.2f}%")
        c3.metric("MDD", f"-{fill_stats.get('mdd_pct', 0):.2f}%")
        c4.metric("승률", f"{fill_stats.get('win_rate_pct', 0):.1f}%")
        c5.metric("청산", f"{fill_stats.get('priced_closes', 0)}건")
        c6, c7, c8 = st.columns(3)
        c6.metric("Maker 비율", f"{fill_stats.get('maker_pct', 0):.1f}%")
        c7.metric("총 수수료", f"{fill_stats.get('total_fee', 0):.4f} USDT")
        c8.metric("수수료 절감 추정", f"{fill_stats.get('fee_saved_est', 0):.4f} USDT")
        st.caption(f"체결 {fill_stats.get('fill_count', 0)}건")
        _render_curve(fill_stats.get("net_pnl_series", []), "누적 실현 손익", "청산 #")
        _render_fee(float(fill_stats.get("maker_fee", 0) or 0), float(fill_stats.get("taker_fee", 0) or 0))
    elif period_orders:
        st.info(
            f"{label} 체결은 {len(period_orders)}건 있지만, 손익이 기록된 청산은 없습니다. "
            "이제부터 청산되는 주문부터 손익이 쌓입니다."
        )
    else:
        st.info(f"{label} 의 끝난 바스켓과 청산 체결이 이 기간에 없습니다.")

_render_closes(period_orders)
