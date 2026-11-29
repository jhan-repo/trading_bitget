"""
대시보드 — 실시간 포지션·P&L 모니터링
"""
import time

import streamlit as st
import plotly.graph_objects as go

from utils import instance as inst

PROFILE = inst.env_profile() or inst.PROFILE_LIVE

st.title(f"📊 실시간 대시보드 · {inst.badge(PROFILE)}")

from ui.state import get_state, update_state

# ── 자동 갱신 (fragment) — while True/st.rerun 루프는 Connection error 유발 ──
@st.fragment(run_every=2)
def render_live():
    s = get_state()

    has_long = float(s.long_qty or 0.0) > 0
    has_short = float(s.short_qty or 0.0) > 0
    in_position = has_long or has_short
    running = bool(s.is_running)
    # 포지션이 없으면 사이클 제어(정지·청산)를 막는다. 있으면 시작을 막는다.
    cycle_off = not running or not in_position
    idle_help = "포지션이 없을 때는 사용할 수 없습니다."

    col_b1, col_b2, col_b3, col_b4, col_b5 = st.columns([1, 1, 1, 1, 1])
    with col_b1:
        if st.button("⏸ 정지", use_container_width=True, disabled=cycle_off,
                     help=idle_help if cycle_off else None):
            update_state(cmd_pause=True)
            st.toast("정지 명령 전송")
    with col_b2:
        if st.button("▶ 재개", use_container_width=True, disabled=cycle_off,
                     help=idle_help if cycle_off else None):
            update_state(cmd_resume=True)
            st.toast("재개 명령 전송")
    with col_b3:
        long_off = not running or not has_long
        if st.button("🟢 롱 강제청산", use_container_width=True, disabled=long_off,
                     help=idle_help if long_off else None):
            st.session_state["confirm_close_long"] = True
            st.session_state.pop("confirm_close", None)
            st.session_state.pop("confirm_close_short", None)
    with col_b4:
        short_off = not running or not has_short
        if st.button("🔴 숏 강제청산", use_container_width=True, disabled=short_off,
                     help=idle_help if short_off else None):
            st.session_state["confirm_close_short"] = True
            st.session_state.pop("confirm_close", None)
            st.session_state.pop("confirm_close_long", None)
    with col_b5:
        if st.button("🚨 전체 청산", use_container_width=True, type="primary",
                     disabled=cycle_off, help=idle_help if cycle_off else None):
            st.session_state["confirm_close"] = True
            st.session_state.pop("confirm_close_long", None)
            st.session_state.pop("confirm_close_short", None)

    if not has_long:
        st.session_state["confirm_close_long"] = False
    if not has_short:
        st.session_state["confirm_close_short"] = False
    if not in_position:
        st.session_state["confirm_close"] = False

    if has_long and st.session_state.get("confirm_close_long"):
        st.warning("⚠️ 롱 포지션만 시장가로 강제 청산합니다. 정말 실행하시겠습니까?")
        c1, c2 = st.columns(2)
        if c1.button("확인 (롱 청산)", type="primary"):
            update_state(cmd_close_long=True)
            st.session_state["confirm_close_long"] = False
            st.toast("롱 강제청산 명령 전송")
        if c2.button("취소", key="cancel_close_long"):
            st.session_state["confirm_close_long"] = False

    if has_short and st.session_state.get("confirm_close_short"):
        st.warning("⚠️ 숏 포지션만 시장가로 강제 청산합니다. 정말 실행하시겠습니까?")
        c1, c2 = st.columns(2)
        if c1.button("확인 (숏 청산)", type="primary"):
            update_state(cmd_close_short=True)
            st.session_state["confirm_close_short"] = False
            st.toast("숏 강제청산 명령 전송")
        if c2.button("취소", key="cancel_close_short"):
            st.session_state["confirm_close_short"] = False

    if in_position and st.session_state.get("confirm_close"):
        st.warning("⚠️ 전체 포지션을 청산합니다. 정말 실행하시겠습니까?")
        c1, c2 = st.columns(2)
        if c1.button("확인 (청산)", type="primary"):
            update_state(cmd_close_all=True, cmd_close_all_confirmed=True)
            st.session_state["confirm_close"] = False
            st.toast("전체 청산 명령 전송")
        if c2.button("취소", key="cancel_close_all"):
            st.session_state["confirm_close"] = False

    _no_reentry = st.checkbox(
        "모두 청산되면 자동 재진입하지 않음",
        value=not bool(getattr(s, "auto_reentry", True)),
        key="dash_no_auto_reentry",
        help="켜면 익절·손절·따라가는 스탑으로 전량 청산된 뒤 자동으로 다시 들어가지 않고, "
             "대시보드에서 방향을 다시 고를 때까지 대기합니다. "
             "(전체 청산 버튼은 원래부터 재진입하지 않습니다.)",
    )
    if _no_reentry != (not bool(getattr(s, "auto_reentry", True))):
        update_state(cmd_auto_reentry="off" if _no_reentry else "on")
        st.toast("청산 후 자동 재진입을 껐습니다." if _no_reentry else "청산 후 자동 재진입을 켰습니다.")

    st.divider()

    chosen = getattr(s, "initial_direction", "") or ""

    # ── 계좌 잔고 (엔진이 5초마다 거래소에서 조회) ──
    if s.is_running:
        updated = float(getattr(s, "balance_updated_at", 0.0) or 0.0)
        b1, b2, b3 = st.columns(3)
        if updated:
            b1.metric("사용 가능 USDT", f"{s.available_usdt:,.2f}")
            b2.metric("총 자산 (USDT)", f"{s.total_equity:,.2f}")
            b3.metric("사용 중 (증거금·주문)", f"{s.total_margin_used:,.2f}")
            age = int(time.time() - updated)
            st.caption(f"거래소 조회 기준 · {age}초 전" + (" (조회 지연 중)" if age > 30 else ""))
        else:
            b1.metric("사용 가능 USDT", "조회 중…")
        mm = getattr(s, "margin_mode", "") or ""
        if mm:
            st.caption(f"마진 모드(거래소 실제): {'격리 (isolated)' if mm == 'isolated' else '교차 (cross)'}"
                       f" · 레버리지 {getattr(s, 'leverage', 0) or '-'}x")
        if getattr(s, "balance_error", ""):
            st.warning(f"잔고 조회 실패: {s.balance_error}")
        coins = [c for c in (getattr(s, "balance_coins", None) or []) if c.get("coin") != "USDT"]
        if updated and s.total_equity <= 0:
            if coins:
                st.error("USDT 잔고는 0 이지만 다른 코인 잔고가 있습니다: "
                         + ", ".join(f"{c['coin']} {c['total']:,.2f}" for c in coins)
                         + " — 주문은 USDT 선물 증거금을 쓰므로 데모 자산 충전/이체를 확인하세요.")
            else:
                st.error("이 API 키의 계좌에 잔고가 없습니다. Bitget 데모 모드에서 자산(데모 자금) 충전을 확인하고, "
                         "데모 모드 API 키로 로그인한 계정이 맞는지 확인하세요.")

    if not s.is_running:
        st.info("런처에서 이 인스턴스를 실행한 뒤, 여기서 첫 진입 방향을 고르고 시작하세요.")
        st.button("▶ 시작", type="primary", disabled=True, help="엔진이 실행 중일 때만 시작할 수 있습니다.")
    elif not in_position:
        st.subheader("첫 진입")
        if getattr(s, "auto_reentry", True):
            st.caption("선택한 방향 한쪽만 먼저 진입합니다. 바스켓 청산 뒤에는 방향판단 TF 추세로 자동 재진입합니다. "
                       "(위 체크박스로 끌 수 있습니다.)")
        else:
            st.caption("선택한 방향 한쪽만 먼저 진입합니다. 청산 후 자동 재진입은 꺼져 있어, "
                       "모두 청산되면 여기서 다시 시작해야 합니다.")
        direction = st.radio(
            "방향",
            ["long", "short"],
            horizontal=True,
            format_func=lambda x: "롱" if x == "long" else "숏",
            key="first_entry_side",
        )
        default_usdt = float(getattr(s, "first_entry_usdt", 0.0) or 0.0) or 100.0
        amount = st.number_input(
            "첫 진입 금액 (cost, USDT 기준)",
            min_value=1.0, value=default_usdt, step=10.0, format="%.2f",
            key="first_entry_usdt_input",
            help="BTC 수량이 아니라 USDT 금액(cost = 수량 × 가격, 포지션 명목가치)입니다. "
                 "필요 증거금 = cost ÷ 레버리지. "
                 "이 cost 를 1회차로 보고, 추가 진입은 ⚙ 설정 → 그리드·마틴게일의 랏 배수만큼 곱해 커집니다.",
        )
        st.caption("※ 단위는 BTC 가 아니라 **USDT(cost)** 입니다. 수량(BTC)은 아래처럼 현재가로 자동 환산됩니다.")
        margin_choice = st.radio(
            "마진 모드",
            ["isolated", "crossed"],
            index=0,                                   # 기본값: 격리
            horizontal=True,
            format_func=lambda x: "격리 (isolated)" if x == "isolated" else "교차 (cross)",
            key="first_entry_margin_mode",
            help="시작을 누르면 이 모드로 거래소에 설정한 뒤 진입합니다. "
                 "격리: 포지션별 증거금만 위험에 노출 · 교차: 계정 전체 잔고가 증거금 (청산 위험이 큼). "
                 "이미 포지션·미체결 주문이 있으면 거래소가 모드 변경을 거부할 수 있습니다.",
        )
        actual_mm = getattr(s, "margin_mode", "") or ""
        if actual_mm and actual_mm != margin_choice:
            st.caption(f"현재 거래소 설정은 {'격리' if actual_mm == 'isolated' else '교차'} → 시작 시 "
                       f"{'격리' if margin_choice == 'isolated' else '교차'}로 변경합니다.")
        if margin_choice == "crossed":
            st.warning("교차(cross)는 포지션이 불리해지면 계정 전체 잔고가 증거금으로 쓰여 청산 위험이 커집니다.")
        mult = float(getattr(s, "lot_multiplier", 1.2) or 1.0)
        step = float(getattr(s, "qty_step", 0.0) or 0.0)
        base_coin = (s.symbol or "BTC").split("/")[0]
        if s.last_price:
            raw1 = amount / s.last_price
            qty1 = round(max(1, round(raw1 / step)) * step, 10) if step else raw1
            st.caption(
                f"입력 cost {amount:,.2f} USDT = {raw1:.6f} {base_coin} (현재가 ${s.last_price:,.2f}) → "
                f"주문 수량 {qty1:g} {base_coin} ≈ 실제 cost {qty1 * s.last_price:,.2f} USDT"
                + (f" · 수량 단위 {step:g} {base_coin}(≈ {step * s.last_price:,.2f} USDT)에 가장 가깝게 반올림"
                   if step else "")
                + f" · 랏 배수 ×{mult:g}"
            )
            ladder = []
            cum = 0.0
            for n in range(1, 6):
                raw = raw1 * mult ** (n - 1)
                q = round(max(1, round(raw / step)) * step, 10) if step else raw
                cum += q * s.last_price
                ladder.append({"회차": n, f"수량({base_coin})": round(q, 8),
                               "실제 cost(USDT)": round(q * s.last_price, 2),
                               "누적 cost(USDT)": round(cum, 2)})
        else:
            ladder = [{"회차": n, "cost(USDT)": round(amount * mult ** (n - 1), 2)} for n in range(1, 6)]
        with st.expander("마틴게일 진입 미리보기 (현재가 고정, 수량 단위 반올림 반영, 처음 5회차)"):
            st.dataframe(ladder, hide_index=True, use_container_width=True)
        min_qty = float(getattr(s, "min_order_qty", 0.0) or 0.0)
        too_small = bool(min_qty and s.last_price and amount / s.last_price < min_qty)
        if min_qty and s.last_price:
            base = (s.symbol or "BTC").split("/")[0]
            min_cost = min_qty * s.last_price
            if too_small:
                st.error(f"최소 주문 수량 {min_qty:g} {base} ≈ {min_cost:,.2f} USDT 보다 작습니다. "
                         f"금액을 {min_cost:,.2f} USDT 이상으로 올려 주세요.")
            else:
                st.caption(f"최소 주문 cost ≈ {min_cost:,.2f} USDT ({min_qty:g} {base})")
        lev = int(getattr(s, "leverage", 0) or 0)
        if lev > 0:
            need = amount / lev
            avail = float(s.available_usdt or 0.0)
            line = f"필요 증거금 ≈ {need:,.2f} USDT (cost {amount:,.2f} ÷ 레버리지 {lev}x) · 사용 가능 {avail:,.2f} USDT"
            if getattr(s, "balance_updated_at", 0.0) and need > avail:
                st.warning(line + " → 증거금이 부족해 주문이 거절될 수 있습니다 (25203).")
            else:
                st.caption(line)
        if st.button("▶ 시작", type="primary", disabled=too_small):
            if direction == "short":
                update_state(cmd_start_short=True, cmd_first_entry_usdt=amount,
                             cmd_margin_mode=margin_choice)
            else:
                update_state(cmd_start_long=True, cmd_first_entry_usdt=amount,
                             cmd_margin_mode=margin_choice)
            st.toast("첫 진입을 시작했습니다.")
    else:
        if chosen in ("long", "short"):
            label = "롱" if chosen == "long" else "숏"
            st.caption(f"이번 사이클 첫 진입 방향: {label}")
        st.button(
            "▶ 시작", type="primary", disabled=True,
            help="이미 포지션이 있어 시작할 수 없습니다. 청산 뒤에 다시 시작할 수 있습니다.",
        )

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
