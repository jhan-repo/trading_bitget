"""
매매 — 종목·레버리지·마진을 정하고 진입·청산한다.
"""
import time

import streamlit as st
import plotly.graph_objects as go

from utils import instance as inst
from utils.symbol import to_ccxt_symbol

PROFILE = inst.env_profile() or inst.PROFILE_LIVE

st.title(f"💹 매매 · {inst.badge(PROFILE)}")
st.caption("종목·레버리지·마진 모드·투자금·첫 진입 금액은 여기서 정합니다. "
           "종목을 바꾸면 저장한 뒤 엔진을 다시 시작해야 반영됩니다.")

from ui.state import get_state, update_state

_ERROR_VISIBLE_SEC = 600.0
_ERROR_TOAST_FRESH_SEC = 15.0


def _defaults() -> dict:
    cfg = inst.load_settings(PROFILE)
    t = cfg.get("trading") or {}
    inst_type = t.get("instrument_type", "futures")
    if inst_type not in ("futures", "cfd"):
        inst_type = "futures"
    mm = str(t.get("margin_mode", "isolated")).lower()
    mm = "crossed" if mm in ("cross", "crossed") else "isolated"
    return {
        "symbol": str(t.get("symbol") or "BTC"),
        "instrument_type": inst_type,
        "leverage": int(t.get("leverage") or 10),
        "margin_mode": mm,
        "investment_usdt": float(t.get("investment_usdt") or 100.0),
        "first_entry_usdt": float((cfg.get("grid") or {}).get("first_entry_usdt") or 0.0),
    }


def _ccxt(symbol: str) -> str:
    try:
        return to_ccxt_symbol(symbol)
    except Exception:
        return ""


def _save_trading(symbol: str, instrument: str, leverage: int,
                  margin_mode: str, investment: float, markets: list) -> str:
    """저장에 성공하면 빈 문자열, 실패하면 사유를 반환한다."""
    from utils.exchange_env import env_label

    want = _ccxt(symbol)
    if not want:
        return "종목 심볼이 비어 있습니다."
    if markets:
        avail = {m["symbol"] for m in markets}
        if want not in avail:
            extra = " (Bitget 데모는 일부 종목만 지원)" if PROFILE == "demo" else ""
            return f"{symbol} 는 {env_label(PROFILE)} 환경에서 거래할 수 없는 종목입니다.{extra}"
    cfg = inst.load_settings(PROFILE)
    trading = dict(cfg.get("trading") or {})
    trading.update({
        "symbol": symbol.strip(),
        "instrument_type": instrument,
        "leverage": int(leverage),
        "margin_mode": "cross" if margin_mode == "crossed" else "isolated",
        "investment_usdt": float(investment),
    })
    trading.pop("initial_direction", None)
    trading.pop("paper_mode", None)
    cfg["trading"] = trading
    inst.save_settings(PROFILE, cfg)
    return ""


@st.cache_data(ttl=600, show_spinner="Bitget 종목 목록 불러오는 중...")
def _cached_markets(_demo: bool) -> list:
    from utils.markets import load_usdt_swap_markets
    return load_usdt_swap_markets(demo=_demo)


def _show_failure(s) -> None:
    """엔진이 남긴 최근 실패를 본문에 띄운다. 방금 생긴 건 토스트로도 알린다."""
    msg = str(getattr(s, "last_error", "") or "").strip()
    ts = float(getattr(s, "last_error_time", 0.0) or 0.0)
    if not msg or ts <= 0 or time.time() - ts > _ERROR_VISIBLE_SEC:
        return
    cutoff = float(st.session_state.get("trade_suppress_error_before") or 0.0)
    if ts < cutoff:
        return
    shown = msg if len(msg) <= 800 else msg[:800] + "…"
    st.error(shown)
    seen_ts = float(st.session_state.get("trade_seen_error_ts") or 0.0)
    seen_msg = str(st.session_state.get("trade_seen_error_msg") or "")
    retried = cutoff > seen_ts and ts >= cutoff
    repeating = (not retried) and msg == seen_msg and (ts - seen_ts) < 30
    if repeating or time.time() - ts > _ERROR_TOAST_FRESH_SEC:
        st.session_state["trade_seen_error_ts"] = max(seen_ts, ts)
        st.session_state["trade_seen_error_msg"] = msg
        return
    st.session_state["trade_seen_error_ts"] = ts
    st.session_state["trade_seen_error_msg"] = msg
    if "진입" in msg:
        st.toast("진입에 실패했습니다.", icon="❌")
    else:
        st.toast("처리에 실패했습니다.", icon="⚠️")


_D = _defaults()
_demo = PROFILE == "demo"
try:
    _markets = _cached_markets(_demo)
except Exception as _exc:
    _markets = []
    st.warning(f"종목 목록 로드 실패: {_exc} — 직접 입력은 가능합니다.")

from utils.exchange_env import env_badge, env_label
from utils.markets import search_markets

st.subheader("진입 설정")
st.caption(f"이 인스턴스: **{env_badge(PROFILE)}** · 검색 가능 종목 {len(_markets)}개 "
           f"(USDT swap · {env_label(PROFILE)})")

_inst = st.radio(
    "상품 유형",
    ["futures", "cfd"],
    index=0 if _D["instrument_type"] == "futures" else 1,
    horizontal=True,
    format_func=lambda x: "USDT 무기한 선물" if x == "futures" else "CFD / TradFi",
    key="trade_inst_type",
)
if "trade_symbol_final" not in st.session_state:
    st.session_state["trade_symbol_final"] = _D["symbol"]

_query = st.text_input(
    "종목 검색 (2자 이상)",
    placeholder="예: BTC, ETH, TQQQ",
    key="trade_symbol_search",
)
_hits = search_markets(
    _query, instrument_type=_inst, demo=_demo, limit=25,
    markets_cache=_markets or None,
)
if len((_query or "").strip()) >= 2:
    if _hits:
        _cols = st.columns(4)
        for _i, _m in enumerate(_hits[:12]):
            _label = _m["base"] or _m["symbol"]
            with _cols[_i % 4]:
                if st.button(_label, key=f"trade_pick_{_m['symbol']}", help=_m["symbol"],
                             use_container_width=True):
                    st.session_state["trade_symbol_final"] = _label
                    st.rerun()
    else:
        st.info("일치하는 종목이 없습니다. 아래에 직접 입력하세요.")

_symbol = st.text_input("종목", key="trade_symbol_final")
_want = _ccxt(_symbol)
if _want:
    st.caption(f"거래 심볼: `{_want}`")

_c1, _c2, _c3 = st.columns(3)
with _c1:
    if "trade_leverage" not in st.session_state:
        st.session_state["trade_leverage"] = int(_D["leverage"])
    _leverage = st.number_input(
        "레버리지", min_value=1, max_value=125, step=1, key="trade_leverage",
        help="시작을 누르면 롱·숏에 같은 배수를 적용합니다. 종목 최대 배수를 넘으면 거래소가 거부합니다.",
    )
with _c2:
    _margin = st.radio(
        "마진 모드",
        ["isolated", "crossed"],
        index=0 if _D["margin_mode"] == "isolated" else 1,
        format_func=lambda x: "격리" if x == "isolated" else "교차",
        key="trade_margin_mode",
        help="격리: 이 포지션 증거금만 위험에 노출. 교차: 계정 잔고 전체가 증거금.",
    )
with _c3:
    _investment = st.number_input(
        "투자금 (USDT)", min_value=10.0, value=float(_D["investment_usdt"]),
        step=10.0, key="trade_investment",
        help="마진 손실률을 가늠하는 기준 금액입니다. 주문 크기는 아래 첫 진입 금액입니다.",
    )

if _margin == "crossed":
    st.warning("교차는 포지션이 불리해지면 계정 잔고 전체가 증거금으로 쓰입니다.")

_direction = st.radio(
    "첫 진입 방향",
    ["long", "short"],
    horizontal=True,
    format_func=lambda x: "롱" if x == "long" else "숏",
    key="first_entry_side",
)
_default_usdt = float(_D["first_entry_usdt"] or 0.0) or 100.0
_amount = st.number_input(
    "첫 진입 금액 (cost, USDT)",
    min_value=1.0, value=_default_usdt, step=10.0, format="%.2f",
    key="first_entry_usdt_input",
    help="수량이 아니라 USDT 명목가치입니다. 필요 증거금 = 이 금액 ÷ 레버리지. "
         "추가 진입은 설정 → 그리드·마틴게일의 랏 배수만큼 커집니다.",
)

_save_col, _ = st.columns([1, 3])
with _save_col:
    if st.button("설정 저장", use_container_width=True):
        _err = _save_trading(_symbol, _inst, int(_leverage), _margin, float(_investment), _markets)
        if _err:
            st.error(_err)
        else:
            st.toast(f"저장했습니다. {_want}")
            if _want:
                st.success(f"저장 완료 — {_want}. 종목을 바꿨으면 엔진을 다시 시작하세요.")


def _saved_entry() -> dict:
    return {
        "symbol": str(st.session_state.get("trade_symbol_final") or ""),
        "instrument": str(st.session_state.get("trade_inst_type") or "futures"),
        "leverage": int(st.session_state.get("trade_leverage") or 10),
        "margin": str(st.session_state.get("trade_margin_mode") or "isolated"),
        "investment": float(st.session_state.get("trade_investment") or 100.0),
        "direction": str(st.session_state.get("first_entry_side") or "long"),
        "amount": float(st.session_state.get("first_entry_usdt_input") or 0.0),
    }


@st.fragment(run_every=2)
def render_live():
    s = get_state()
    entry = _saved_entry()
    has_long = float(s.long_qty or 0.0) > 0
    has_short = float(s.short_qty or 0.0) > 0
    in_position = has_long or has_short
    running = bool(s.is_running)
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
        st.warning("롱 포지션만 시장가로 강제 청산합니다. 정말 실행하시겠습니까?")
        c1, c2 = st.columns(2)
        if c1.button("확인 (롱 청산)", type="primary"):
            update_state(cmd_close_long=True)
            st.session_state["confirm_close_long"] = False
            st.toast("롱 강제청산 명령 전송")
        if c2.button("취소", key="cancel_close_long"):
            st.session_state["confirm_close_long"] = False

    if has_short and st.session_state.get("confirm_close_short"):
        st.warning("숏 포지션만 시장가로 강제 청산합니다. 정말 실행하시겠습니까?")
        c1, c2 = st.columns(2)
        if c1.button("확인 (숏 청산)", type="primary"):
            update_state(cmd_close_short=True)
            st.session_state["confirm_close_short"] = False
            st.toast("숏 강제청산 명령 전송")
        if c2.button("취소", key="cancel_close_short"):
            st.session_state["confirm_close_short"] = False

    if in_position and st.session_state.get("confirm_close"):
        st.warning("전체 포지션을 청산합니다. 정말 실행하시겠습니까?")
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
        key="trade_no_auto_reentry",
        help="켜면 익절·손절·따라가는 스탑으로 전량 청산된 뒤 자동으로 다시 들어가지 않고, "
             "매매 페이지에서 방향을 다시 고를 때까지 대기합니다.",
    )
    if _no_reentry != (not bool(getattr(s, "auto_reentry", True))):
        update_state(cmd_auto_reentry="off" if _no_reentry else "on")
        st.toast("청산 후 자동 재진입을 껐습니다." if _no_reentry else "청산 후 자동 재진입을 켰습니다.")

    st.divider()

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
            st.caption(f"거래소 마진: {'격리' if mm == 'isolated' else '교차'}"
                       f" · 레버리지 {getattr(s, 'leverage', 0) or '-'}x")
        if getattr(s, "balance_error", ""):
            st.warning(f"잔고 조회 실패: {s.balance_error}")
        coins = [c for c in (getattr(s, "balance_coins", None) or []) if c.get("coin") != "USDT"]
        if updated and s.total_equity <= 0:
            if coins:
                st.error("USDT 잔고는 0 이지만 다른 코인 잔고가 있습니다: "
                         + ", ".join(f"{c['coin']} {c['total']:,.2f}" for c in coins))
            else:
                st.error("이 API 키의 계좌에 잔고가 없습니다. 데모 자산 충전과 데모 API 키를 확인하세요.")

    want = _ccxt(entry["symbol"])
    running_sym = str(s.symbol or "")
    mismatch = bool(running and want and running_sym and want != running_sym)
    amount = float(entry["amount"] or 0.0)
    lev = max(1, int(entry["leverage"] or 1))
    actual_mm = getattr(s, "margin_mode", "") or ""
    if running and actual_mm and actual_mm != entry["margin"]:
        st.caption(f"거래소 마진은 {'격리' if actual_mm == 'isolated' else '교차'} → "
                   f"시작 시 {'격리' if entry['margin'] == 'isolated' else '교차'}로 바꿉니다.")
    actual_lev = int(getattr(s, "leverage", 0) or 0)
    if running and actual_lev and actual_lev != lev:
        st.caption(f"적용 중인 레버리지는 {actual_lev}x → 시작 시 {lev}x 로 바꿉니다.")
    if mismatch:
        st.error(f"엔진은 {running_sym} 로 돌아가는 중입니다. {want} 로 바꾸려면 "
                 "설정을 저장한 뒤 엔진을 다시 시작하세요.")

    mult = float(getattr(s, "lot_multiplier", 1.2) or 1.0)
    step = float(getattr(s, "qty_step", 0.0) or 0.0)
    base_coin = (s.symbol or entry["symbol"] or "BTC").split("/")[0]
    too_small = False
    if running and not in_position and not mismatch:
        if s.last_price and amount > 0:
            raw1 = amount / s.last_price
            qty1 = round(max(1, round(raw1 / step)) * step, 10) if step else raw1
            st.caption(
                f"cost {amount:,.2f} USDT = {raw1:.6f} {base_coin} (현재가 {s.last_price:,.2f}) → "
                f"주문 수량 {qty1:g} {base_coin}"
                + (f" · 수량 단위 {step:g}" if step else "")
                + f" · 랏 배수 ×{mult:g} · 증거금 ≈ {amount / lev:,.2f} USDT ({lev}x)"
            )
            min_qty = float(getattr(s, "min_order_qty", 0.0) or 0.0)
            too_small = bool(min_qty and raw1 < min_qty)
            if min_qty:
                min_cost = min_qty * s.last_price
                if too_small:
                    st.error(f"최소 주문 수량 {min_qty:g} {base_coin} ≈ {min_cost:,.2f} USDT 보다 작습니다.")
        need = amount / lev if amount else 0.0
        avail = float(s.available_usdt or 0.0)
        if need and getattr(s, "balance_updated_at", 0.0) and need > avail:
            st.warning(f"필요 증거금 ≈ {need:,.2f} USDT · 사용 가능 {avail:,.2f} USDT "
                       "→ 주문이 거절될 수 있습니다.")

    if not running:
        st.info("런처에서 이 인스턴스를 실행한 뒤 시작하세요. 위의 값은 미리 저장해 둘 수 있습니다.")
        st.button("▶ 시작", type="primary", disabled=True, key="trade_start_off",
                  help="엔진이 실행 중일 때만 시작할 수 있습니다.")
    elif in_position or mismatch or too_small:
        help_msg = ("이미 포지션이 있습니다. 청산 뒤에 다시 시작하세요." if in_position
                    else "엔진의 종목과 다릅니다. 저장 후 엔진을 다시 시작하세요." if mismatch
                    else "첫 진입 금액이 최소 주문보다 작습니다.")
        st.button("▶ 시작", type="primary", disabled=True, key="trade_start_blocked", help=help_msg)
    else:
        if st.button("▶ 시작", type="primary", key="trade_start"):
            err = _save_trading(
                entry["symbol"], entry["instrument"], lev, entry["margin"],
                entry["investment"], _markets,
            )
            if err:
                st.error(err)
            else:
                st.session_state["trade_suppress_error_before"] = time.time()
                payload = dict(
                    cmd_first_entry_usdt=amount,
                    cmd_margin_mode=entry["margin"],
                    cmd_leverage=lev,
                    cmd_investment_usdt=float(entry["investment"]),
                )
                if entry["direction"] == "short":
                    update_state(cmd_start_short=True, **payload)
                else:
                    update_state(cmd_start_long=True, **payload)
                st.toast("진입 명령을 전송했습니다.")

    _show_failure(s)

    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("현재가", f"{s.last_price:,.4f}" if s.last_price else "-")
    m2.metric("바스켓 P&L", f"{s.basket_pnl:+.2f}", f"{s.basket_pnl_pct*100:+.2f}%")
    m3.metric("마진 손실률", f"{s.margin_loss_pct*100:.1f}%", delta_color="inverse")
    m4.metric("롱 미실현", f"{s.long_unrealized_pnl:+.4f}")
    m5.metric("숏 미실현", f"{s.short_unrealized_pnl:+.4f}")

    st.divider()
    col_l, col_s = st.columns(2)
    with col_l:
        st.subheader("롱 포지션")
        st.markdown(f"""
| 항목 | 값 |
|------|-----|
| 수량 | {s.long_qty:.4f} |
| 평균 진입가 | {s.long_avg_price:,.4f} |
| 청산가 | {s.long_liq_price:,.4f} |
| 미실현 P&L | {s.long_unrealized_pnl:+.4f} USDT |
| 추가 진입 | {s.long_entries}회 |
""")
    with col_s:
        st.subheader("숏 포지션")
        st.markdown(f"""
| 항목 | 값 |
|------|-----|
| 수량 | {s.short_qty:.4f} |
| 평균 진입가 | {s.short_avg_price:,.4f} |
| 청산가 | {s.short_liq_price:,.4f} |
| 미실현 P&L | {s.short_unrealized_pnl:+.4f} USDT |
| 추가 진입 | {s.short_entries}회 |
""")

    st.markdown("**마진 손실률**")
    loss_pct = s.margin_loss_pct * 100
    bar_color = "🟩" if loss_pct < 15 else "🟨" if loss_pct < 25 else "🟥"
    filled = int(min(loss_pct, 100) / 2)
    empty = 50 - filled
    st.markdown(f"{bar_color * filled}{'⬜' * empty} {loss_pct:.1f}% / 30%")

    st.divider()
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
            fill="tozeroy", fillcolor="rgba(0,204,136,0.1)",
        ))
        fig.update_layout(
            title="이번 실행 바스켓 P&L", height=250,
            margin=dict(l=0, r=0, t=30, b=0),
            xaxis_title="", yaxis_title="USDT",
        )
        st.plotly_chart(fig, use_container_width=True)

    if s.recent_orders:
        st.subheader("최근 주문")
        import pandas as pd
        orders_df = pd.DataFrame(s.recent_orders[:10])
        display_cols = ["order_id", "hold_side", "trade_side", "price", "qty", "status", "fee"]
        cols_exist = [c for c in display_cols if c in orders_df.columns]
        st.dataframe(orders_df[cols_exist], use_container_width=True, hide_index=True)
    else:
        st.caption("최근 주문 없음")


render_live()
