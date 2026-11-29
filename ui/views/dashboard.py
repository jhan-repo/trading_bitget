"""
대시보드 — 실시간 포지션·P&L 모니터링
"""
import streamlit as st
import plotly.graph_objects as go

from utils import instance as inst

PROFILE = inst.env_profile() or inst.PROFILE_LIVE

st.title(f"📊 실시간 대시보드 · {inst.badge(PROFILE)}")

from ui.state import get_state, update_state

# ── 제어 버튼 ─────────────────────────────────────────────────────────────────
col_b1, col_b2, col_b3, col_b4 = st.columns([1, 1, 1, 3])
with col_b1:
    if st.button("⏸ 정지", use_container_width=True):
        update_state(cmd_pause=True)
        st.toast("정지 명령 전송")
with col_b2:
    if st.button("▶ 재개", use_container_width=True):
        update_state(cmd_resume=True)
        st.toast("재개 명령 전송")
with col_b3:
    if st.button("🚨 전체 청산", use_container_width=True, type="primary"):
        st.session_state["confirm_close"] = True

if st.session_state.get("confirm_close"):
    st.warning("⚠️ 전체 포지션을 청산합니다. 정말 실행하시겠습니까?")
    c1, c2 = st.columns(2)
    if c1.button("확인 (청산)", type="primary"):
        update_state(cmd_close_all=True, cmd_close_all_confirmed=True)
        st.session_state["confirm_close"] = False
        st.toast("전체 청산 명령 전송")
    if c2.button("취소"):
        st.session_state["confirm_close"] = False

st.divider()

# ── 자동 갱신 (fragment) — while True/st.rerun 루프는 Connection error 유발 ──
@st.fragment(run_every=2)
def render_live():
    s = get_state()

    awaiting = bool(getattr(s, "awaiting_entry", False))
    chosen = getattr(s, "initial_direction", "") or ""

    if not s.is_running:
        st.info("런처에서 이 인스턴스를 실행한 뒤, 여기서 첫 진입 방향을 고르고 시작하세요.")
    elif awaiting:
        st.subheader("첫 진입")
        st.caption("선택한 방향 한쪽만 먼저 진입합니다. 이후 바스켓 청산 뒤에는 방향판단 TF 추세로 자동 재진입합니다.")
        direction = st.radio(
            "방향",
            ["long", "short"],
            horizontal=True,
            format_func=lambda x: "롱" if x == "long" else "숏",
            key="first_entry_side",
        )
        if st.button("▶ 시작", type="primary"):
            if direction == "short":
                update_state(cmd_start_short=True)
            else:
                update_state(cmd_start_long=True)
            st.toast("첫 진입을 시작했습니다.")
    elif chosen in ("long", "short"):
        label = "롱" if chosen == "long" else "숏"
        st.caption(f"이번 사이클 첫 진입 방향: {label}")

    # 상단 메트릭
    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("현재가", f"${s.last_price:,.4f}" if s.last_price else "-")
    m2.metric("바스켓 P&L",
              f"{s.basket_pnl:+.2f}",
              f"{s.basket_pnl_pct*100:+.2f}%")
    m3.metric("마진 손실률",
              f"{s.margin_loss_pct*100:.1f}%",
              delta_color="inverse")
    m4.metric("롱 미실현", f"{s.long_unrealized_pnl:+.4f}")
    m5.metric("숏 미실현", f"{s.short_unrealized_pnl:+.4f}")

    st.divider()

    # 포지션 카드
    col_l, col_s = st.columns(2)
    with col_l:
        st.subheader("🟢 롱 포지션")
        st.markdown(f"""
| 항목 | 값 |
|------|-----|
| 수량 | {s.long_qty:.4f} |
| 평균 진입가 | ${s.long_avg_price:,.4f} |
| 청산가 | ${s.long_liq_price:,.4f} |
| 미실현 P&L | {s.long_unrealized_pnl:+.4f} USDT |
| 추가 진입 | {s.long_entries}회 |
""")
    with col_s:
        st.subheader("🔴 숏 포지션")
        st.markdown(f"""
| 항목 | 값 |
|------|-----|
| 수량 | {s.short_qty:.4f} |
| 평균 진입가 | ${s.short_avg_price:,.4f} |
| 청산가 | ${s.short_liq_price:,.4f} |
| 미실현 P&L | {s.short_unrealized_pnl:+.4f} USDT |
| 추가 진입 | {s.short_entries}회 |
""")

    # 마진 손실률 프로그레스바
    st.markdown("**마진 손실률**")
    loss_pct = s.margin_loss_pct * 100
    bar_color = "🟩" if loss_pct < 15 else "🟨" if loss_pct < 25 else "🟥"
    filled = int(min(loss_pct, 100) / 2)
    empty = 50 - filled
    st.markdown(f"{bar_color * filled}{'⬜' * empty} {loss_pct:.1f}% / 30%")

    st.divider()

    # P&L 차트
    pnl_hist = s.pnl_history
    if pnl_hist:
        import pandas as pd
        df = pd.DataFrame(pnl_hist)
        df["time"] = pd.to_datetime(df["ts"], unit="s")
        fig = go.Figure()
        fig.add_trace(go.Scatter(
            x=df["time"], y=df["pnl"],
            mode="lines", name="바스켓 P&L",
            line=dict(color="#00cc88", width=2),
            fill="tozeroy",
            fillcolor="rgba(0,204,136,0.1)",
        ))
        fig.update_layout(
            title="바스켓 P&L 추이",
            height=250,
            margin=dict(l=0, r=0, t=30, b=0),
            xaxis_title="", yaxis_title="USDT",
        )
        st.plotly_chart(fig, use_container_width=True)

    # 최근 주문
    if s.recent_orders:
        st.subheader("최근 주문")
        import pandas as pd
        orders_df = pd.DataFrame(s.recent_orders[:10])
        display_cols = ["order_id", "hold_side", "trade_side",
                        "price", "qty", "status", "fee"]
        cols_exist = [c for c in display_cols if c in orders_df.columns]
        st.dataframe(orders_df[cols_exist], use_container_width=True,
                     hide_index=True)
    else:
        st.caption("최근 주문 없음 · 엔진이 실행 중인지 확인하세요.")


render_live()
