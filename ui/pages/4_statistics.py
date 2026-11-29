"""
통계 — 거래 성과 리포트
"""
import asyncio
from datetime import datetime, timezone, timedelta

import streamlit as st
import plotly.graph_objects as go
import plotly.express as px
import pandas as pd
import yaml
from pathlib import Path

from utils import instance as inst

PROFILE = inst.env_profile() or inst.PROFILE_LIVE

st.set_page_config(page_title="통계", page_icon="📈", layout="wide")
st.title("📈 거래 통계")
st.caption(f"{inst.badge(PROFILE)} 인스턴스 전용 DB (`{inst.db_path(PROFILE)}`)")


def load_cfg():
    return inst.load_settings(PROFILE)


cfg = load_cfg()
symbol = cfg.get("trading", {}).get("symbol", "TQQQ")
db_path = cfg.get("database", {}).get("path", inst.db_path(PROFILE))


async def _fetch_baskets(days: int) -> list:
    from core.data import database as db
    await db.init(db_path)
    conn = await db.get_conn()
    since_ms = int((datetime.now(timezone.utc) - timedelta(days=days)).timestamp() * 1000)
    async with conn.execute(
        "SELECT * FROM baskets WHERE symbol=? AND end_at IS NOT NULL AND end_at>=? ORDER BY start_at",
        (symbol, since_ms),
    ) as cur:
        rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def _fetch_orders(days: int) -> list:
    from core.data import database as db
    await db.init(db_path)
    conn = await db.get_conn()
    since_ms = int((datetime.now(timezone.utc) - timedelta(days=days)).timestamp() * 1000)
    async with conn.execute(
        "SELECT * FROM orders WHERE symbol=? AND status='filled' AND created_at>=? ORDER BY created_at",
        (symbol, since_ms),
    ) as cur:
        rows = await cur.fetchall()
    return [dict(r) for r in rows]


# ── 기간 선택 ─────────────────────────────────────────────────────────────────
period = st.radio("기간", ["오늘", "7일", "30일", "전체"],
                  horizontal=True, index=2)
days_map = {"오늘": 1, "7일": 7, "30일": 30, "전체": 3650}
days = days_map[period]

try:
    baskets = asyncio.run(_fetch_baskets(days))
    orders = asyncio.run(_fetch_orders(days))
except Exception as e:
    st.warning(f"DB 조회 실패: {e}")
    baskets, orders = [], []

if not baskets:
    st.info("데이터가 없습니다. 거래를 시작하거나 백테스트를 먼저 실행하세요.")
    st.stop()

from backtest.metrics import calc_metrics
investment = float(cfg.get("trading", {}).get("investment_usdt", 100.0))
metrics = calc_metrics(baskets, investment)

# ── 요약 메트릭 ───────────────────────────────────────────────────────────────
st.subheader(f"📊 {symbol} 성과 요약 ({period})")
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

st.divider()

# ── 누적 손익 차트 ────────────────────────────────────────────────────────────
pnl_series = metrics.get("net_pnl_series", [])
if pnl_series:
    cumulative = []
    cum = 0.0
    for p in pnl_series:
        cum += p
        cumulative.append(cum)

    fig = go.Figure()
    fig.add_trace(go.Scatter(
        y=cumulative, mode="lines+markers", name="누적 순 P&L",
        line=dict(color="#00cc88", width=2),
        fill="tozeroy", fillcolor="rgba(0,204,136,0.1)",
    ))
    fig.update_layout(title="누적 순 손익", height=280,
                       xaxis_title="바스켓 #", yaxis_title="USDT",
                       margin=dict(l=0, r=0, t=30, b=0))
    st.plotly_chart(fig, use_container_width=True)

# ── 수수료 비교 ───────────────────────────────────────────────────────────────
st.subheader("수수료 분석")
maker_fee = metrics.get("maker_fee", 0)
taker_fee = metrics.get("taker_fee", 0)
all_taker_est = (maker_fee + taker_fee) / 0.0002 * 0.0006 if (maker_fee + taker_fee) > 0 else 0

col_fee1, col_fee2 = st.columns(2)
with col_fee1:
    fig_fee = go.Figure(data=[go.Pie(
        labels=["Maker 수수료", "Taker 수수료"],
        values=[maker_fee, taker_fee],
        hole=0.4,
        marker_colors=["#00cc88", "#ff4444"],
    )])
    fig_fee.update_layout(title="Maker / Taker 비율", height=250,
                           margin=dict(l=0, r=0, t=30, b=0))
    st.plotly_chart(fig_fee, use_container_width=True)
with col_fee2:
    st.metric("실제 수수료", f"{maker_fee + taker_fee:.4f} USDT")
    st.metric("전체 Taker 가정 수수료", f"{all_taker_est:.4f} USDT")
    saved = all_taker_est - (maker_fee + taker_fee)
    st.metric("절감 금액", f"{saved:.4f} USDT",
              delta=f"{saved/(maker_fee+taker_fee)*100:.1f}% 절감" if (maker_fee+taker_fee) > 0 else None)

# ── 바스켓 사이클 목록 ────────────────────────────────────────────────────────
st.subheader("바스켓 사이클 목록")
if baskets:
    df = pd.DataFrame(baskets)
    df["start_dt"] = pd.to_datetime(df["start_at"], unit="ms").dt.strftime("%m/%d %H:%M")
    df["end_dt"] = pd.to_datetime(df["end_at"], unit="ms").dt.strftime("%m/%d %H:%M")
    df["소요(분)"] = ((df["end_at"] - df["start_at"]) / 60_000).round(1)
    df["결과"] = df["result"].map({"tp": "✅익절", "sl": "🚨손절", "manual": "🔄수동"})
    display = df[["start_dt", "end_dt", "소요(분)", "결과",
                  "long_entries", "short_entries", "realized_pnl",
                  "total_fee", "net_pnl"]].rename(columns={
        "start_dt": "시작", "end_dt": "종료",
        "long_entries": "롱", "short_entries": "숏",
        "realized_pnl": "실현P&L", "total_fee": "수수료", "net_pnl": "순P&L",
    })
    st.dataframe(display, use_container_width=True, hide_index=True)
