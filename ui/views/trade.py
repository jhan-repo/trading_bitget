"""
매매 — 종목·레버리지·마진을 정하고 진입·청산한다.
"""
import html
import time
from collections.abc import Callable, Sequence

import streamlit as st
import plotly.graph_objects as go

from strategies.strategy_01_grid_martingale.entry_amount import (
    ENTRY_UNIT_COST,
    ENTRY_UNITS,
    entry_margin,
    entry_notional,
    normalize_entry_unit,
)
from strategies.strategy_01_grid_martingale.reentry_move import (
    DEFAULT_REENTRY_POINTS,
    DEFAULT_REENTRY_TF,
    REENTRY_TF_OPTIONS,
    normalize_points,
    normalize_timeframe,
)
from utils import instance as inst
from utils.symbol import to_ccxt_symbol

PROFILE = inst.env_profile() or inst.PROFILE_LIVE

st.title(f"💹 매매 · {inst.badge(PROFILE)}")
st.caption(
    "왼쪽에서 값을 정하고 오른쪽에서 시작합니다. "
    "종목을 바꾸면 저장한 뒤 엔진을 다시 시작해야 반영됩니다."
)
st.markdown(
    """
    <style>
    [data-testid="stMainBlockContainer"] { padding-top: 1.1rem; padding-bottom: 1rem; }
    [data-testid="stVerticalBlock"] { gap: 0.55rem; }
    [data-testid="stMetric"] { padding-top: 0; padding-bottom: 0; }
    .trade-balance-metric .lbl {
      font-size: 0.78rem;
      opacity: 0.65;
      line-height: 1.2;
    }
    .trade-balance-metric .val {
      margin-top: 0.1rem;
      font-size: 1.05rem;
      font-weight: 600;
      line-height: 1.25;
      overflow-wrap: anywhere;
    }
    .trade-board {
      border: 1px solid rgba(128,128,128,0.28);
      border-radius: 0.65rem;
      padding: 0.7rem 0.85rem 0.6rem;
    }
    .trade-live, .trade-facts {
      display: grid;
      gap: 0.4rem 0.75rem;
    }
    .trade-live { grid-template-columns: repeat(5, minmax(0, 1fr)); }
    .trade-facts { grid-template-columns: repeat(4, minmax(0, 1fr)); margin-top: 0.55rem; }
    .trade-live .lbl, .trade-facts .lbl {
      font-size: 0.8rem;
      opacity: 0.62;
      line-height: 1.2;
    }
    .trade-live .val {
      font-size: 1.32rem;
      font-weight: 650;
      line-height: 1.25;
      font-variant-numeric: tabular-nums;
    }
    .trade-live .sub { font-size: 0.84rem; line-height: 1.2; }
    .trade-facts .val {
      font-size: 0.94rem;
      font-weight: 600;
      line-height: 1.3;
      font-variant-numeric: tabular-nums;
    }
    .trade-board .up { color: #3dd68c; }
    .trade-board .down { color: #ff6b6b; }
    .trade-rule {
      margin-top: 0.55rem;
      padding-top: 0.45rem;
      border-top: 1px solid rgba(128,128,128,0.22);
      display: flex;
      justify-content: space-between;
      gap: 1rem;
      font-size: 0.95rem;
      line-height: 1.35;
    }
    .trade-rule .k { opacity: 0.62; margin-right: 0.35rem; }
    .trade-sides {
      margin-top: 0.4rem;
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 0.5rem;
    }
    .trade-side {
      border-radius: 0.45rem;
      padding: 0.4rem 0.6rem 0.45rem;
      background: rgba(128,128,128,0.08);
    }
    .trade-side.long { box-shadow: inset 3px 0 0 #3dd68c; }
    .trade-side.short { box-shadow: inset 3px 0 0 #ff6b6b; }
    .trade-side .hd { font-size: 0.84rem; font-weight: 650; line-height: 1.35; }
    .trade-sides .trade-side .hd { font-size: 0.95rem; }
    .trade-side .meta { margin-top: 0.1rem; font-size: 0.88rem; opacity: 0.84; line-height: 1.35; }
    .trade-note { margin-top: 0.4rem; font-size: 0.75rem; opacity: 0.7; line-height: 1.35; }
    .trade-holds {
      margin-top: 0.55rem;
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 0.5rem;
    }
    .hold-grid {
      margin-top: 0.35rem;
      display: grid;
      grid-template-columns: repeat(3, minmax(0, 1fr));
      gap: 0.35rem 0.55rem;
    }
    .hold-grid .lbl { font-size: 0.72rem; opacity: 0.62; line-height: 1.2; }
    .hold-grid .val {
      font-size: 0.9rem;
      font-weight: 650;
      line-height: 1.25;
      font-variant-numeric: tabular-nums;
    }
    .trade-loss { margin-top: 0.65rem; }
    .loss-head {
      display: flex;
      justify-content: space-between;
      align-items: baseline;
      gap: 1rem;
      margin-bottom: 0.35rem;
      font-size: 0.82rem;
    }
    .loss-head .k { opacity: 0.62; }
    .loss-head .val { font-weight: 650; font-variant-numeric: tabular-nums; }
    .loss-track {
      height: 0.42rem;
      border-radius: 999px;
      background: rgba(128,128,128,0.22);
      overflow: hidden;
    }
    .loss-fill { height: 100%; border-radius: 999px; }
    .loss-fill.ok { background: #3dd68c; }
    .loss-fill.warn { background: #e6b325; }
    .loss-fill.bad { background: #ff6b6b; }
    .loss-head .ok { color: #3dd68c; }
    .loss-head .warn { color: #e6b325; }
    .loss-head .bad { color: #ff6b6b; }
    div[data-testid="stMarkdown"] p.trade-balance-age {
      margin-top: 1.15rem;
      margin-bottom: 0;
      color: inherit;
      opacity: 0.65;
      font-size: 0.875rem;
      line-height: 1.4;
    }
    </style>
    """,
    unsafe_allow_html=True,
)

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
        "first_entry_unit": normalize_entry_unit((cfg.get("grid") or {}).get("first_entry_unit")),
        "base_interval": float((cfg.get("grid") or {}).get("base_interval") or 0.06),
        "winner_add_interval": float((cfg.get("grid") or {}).get("winner_add_interval") or 0.08),
        "expand_interval": bool((cfg.get("grid") or {}).get("expand_interval", True)),
        "expand_start": int((cfg.get("grid") or {}).get("expand_start") or 6),
        "expand_ratio": float((cfg.get("grid") or {}).get("expand_ratio") or 1.1),
        "lot_multiplier": float((cfg.get("grid") or {}).get("lot_multiplier") or 1.2),
        "max_entries": int((cfg.get("grid") or {}).get("max_entries_per_side") or 8),
        "basket_tp": float((cfg.get("grid") or {}).get("basket_tp") or 0.05),
        "basket_sl": float((cfg.get("grid") or {}).get("basket_sl") or 0.15),
        "trail_stop_pct": float((cfg.get("grid") or {}).get("trail_stop_pct") or 0.70),
        "confirm_bars": int((cfg.get("trend") or {}).get("confirm_bars") or 3),
        "partial_close_ratio": float((cfg.get("trend") or {}).get("partial_close_ratio") or 0.5),
        "max_loss_pct": float((cfg.get("risk") or {}).get("max_loss_pct") or 0.30),
        "reentry_tf": normalize_timeframe((cfg.get("timeframe") or {}).get("reentry_tf"))
        or DEFAULT_REENTRY_TF,
        "reentry_points": normalize_points((cfg.get("timeframe") or {}).get("reentry_points")),
    }


def _ccxt(symbol: str) -> str:
    try:
        return to_ccxt_symbol(symbol)
    except Exception:
        return ""


def _save_trading(symbol: str, instrument: str, leverage: int,
                  margin_mode: str, investment: float, markets: list,
                  strategy: dict | None = None) -> str:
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
    if strategy:
        grid = dict(cfg.get("grid") or {})
        trend = dict(cfg.get("trend") or {})
        risk = dict(cfg.get("risk") or {})
        for key in (
            "base_interval", "winner_add_interval", "lot_multiplier", "trail_stop_pct",
            "max_entries_per_side", "expand_interval", "expand_start", "expand_ratio",
            "basket_tp", "basket_sl", "first_entry_usdt", "first_entry_unit",
        ):
            if key in strategy:
                grid[key] = strategy[key]
        for key in ("confirm_bars", "partial_close_ratio"):
            if key in strategy:
                trend[key] = strategy[key]
        if "max_loss_pct" in strategy:
            risk["max_loss_pct"] = strategy["max_loss_pct"]
        cfg["grid"] = grid
        cfg["trend"] = trend
        cfg["risk"] = risk
        if "reentry_tf" in strategy or "reentry_points" in strategy:
            tf_cfg = dict(cfg.get("timeframe") or {})
            if strategy.get("reentry_tf"):
                tf_cfg["reentry_tf"] = strategy["reentry_tf"]
            if strategy.get("reentry_points"):
                tf_cfg["reentry_points"] = strategy["reentry_points"]
            cfg["timeframe"] = tf_cfg
    inst.save_settings(PROFILE, cfg)
    return ""


def _strategy_from_state() -> dict:
    """화면 값 → 엔진이 읽는 소수 비율. 가격 % 로 입력해도 base_interval 로 저장한다."""
    from strategies.strategy_01_grid_martingale.grid_interval import account_interval

    lev = max(1, int(st.session_state.get("trade_leverage") or 10))
    unit = str(st.session_state.get("trade_interval_unit") or "account")
    if unit == "price":
        typed = float(st.session_state.get("trade_interval_price_pct") or 0.6)
        base = account_interval(typed / 100.0, lev)
    else:
        base = float(st.session_state.get("trade_interval_account_pct") or 6.0) / 100.0
    return {
        "base_interval": base,
        "winner_add_interval": float(st.session_state.get("trade_winner_interval_pct") or 8.0) / 100.0,
        "trail_stop_pct": float(st.session_state.get("trade_trail_stop_pct") or 70.0) / 100.0,
        "lot_multiplier": float(st.session_state.get("trade_lot_mult") or 1.2),
        "max_entries_per_side": int(st.session_state.get("trade_max_entries") or 8),
        "expand_interval": bool(st.session_state.get("trade_expand_on", True)),
        "expand_start": int(st.session_state.get("trade_expand_start") or 6),
        "expand_ratio": float(st.session_state.get("trade_expand_ratio") or 1.1),
        "basket_tp": float(st.session_state.get("trade_basket_tp_pct") or 5.0) / 100.0,
        "basket_sl": float(st.session_state.get("trade_basket_sl_pct") or 15.0) / 100.0,
        "confirm_bars": int(st.session_state.get("trade_confirm_bars") or 3),
        "partial_close_ratio": float(st.session_state.get("trade_partial_pct") or 50.0) / 100.0,
        "max_loss_pct": float(st.session_state.get("trade_max_loss_pct") or 30.0) / 100.0,
        "first_entry_usdt": float(st.session_state.get("first_entry_usdt_input") or 0.0),
        "first_entry_unit": normalize_entry_unit(st.session_state.get("first_entry_unit")),
        "reentry_tf": normalize_timeframe(st.session_state.get("reentry_tf")) or DEFAULT_REENTRY_TF,
        "reentry_points": normalize_points(st.session_state.get("reentry_points_input")),
    }


def _sync_first_entry_amount(amount: float, unit: str) -> None:
    """칸에 있는 USDT 와 단위를 프로필 설정과, 돌고 있으면 엔진에도 남긴다.

    시작 버튼을 다시 누르지 않아도 재시작·다음 재진입이 이 금액과 단위를 쓴다.
    """
    import json

    amount = float(amount or 0.0)
    unit = normalize_entry_unit(unit)
    if amount <= 0:
        return
    cfg = inst.load_settings(PROFILE)
    grid = cfg.get("grid") or {}
    saved = float(grid.get("first_entry_usdt") or 0.0)
    if abs(saved - amount) >= 0.001 or grid.get("first_entry_unit") != unit:
        inst.persist_first_entry_usdt(amount, PROFILE, unit)
    s = get_state()
    if not bool(getattr(s, "is_running", False)):
        return
    engine_amt = float(getattr(s, "first_entry_usdt", 0.0) or 0.0)
    engine_unit = normalize_entry_unit(getattr(s, "first_entry_unit", ""))
    if abs(engine_amt - amount) < 0.001 and engine_unit == unit:
        return
    update_state(cmd_apply_strategy=json.dumps({
        "first_entry_usdt": amount,
        "first_entry_unit": unit,
    }))


def _sync_reentry_rule(timeframe: str, points: float) -> None:
    """기준 타임프레임과 포인트 거리를 프로필 설정과, 돌고 있으면 엔진에도 남긴다."""
    import json

    tf = normalize_timeframe(timeframe) or DEFAULT_REENTRY_TF
    pts = normalize_points(points)
    inst.persist_reentry_rule(tf, pts, PROFILE)
    s = get_state()
    if not bool(getattr(s, "is_running", False)):
        return
    engine_tf = normalize_timeframe(getattr(s, "reentry_tf", "")) or DEFAULT_REENTRY_TF
    try:
        engine_pts = float(getattr(s, "reentry_points", 0.0) or 0.0)
    except (TypeError, ValueError):
        engine_pts = 0.0
    if engine_tf == tf and abs(engine_pts - pts) < 1e-9:
        return
    update_state(cmd_apply_strategy=json.dumps({
        "reentry_tf": tf,
        "reentry_points": pts,
    }))


def _push_strategy(strategy: dict) -> None:
    import json
    from ui.state import update_state
    update_state(cmd_apply_strategy=json.dumps(strategy, ensure_ascii=False))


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

from utils.exchange_env import env_badge
from utils.markets import search_markets

def _seed(key: str, value: object) -> None:
    if key not in st.session_state:
        st.session_state[key] = value


def _choice(
    label: str,
    options: Sequence[str],
    key: str,
    fmt: Callable[[str], str],
    help_text: str,
) -> str:
    """한 줄 토글. 이미 고른 값이 있으면 그 값을 유지한다."""
    picked = st.segmented_control(
        label,
        options,
        format_func=fmt,
        key=key,
        help=help_text,
        required=True,
        width="stretch",
    )
    if picked is None:
        picked = st.session_state.get(key, options[0])
    return str(picked)


_seed("trade_symbol_final", _D["symbol"])
_seed("trade_inst_type", _D["instrument_type"] if _D["instrument_type"] in ("futures", "cfd") else "futures")
_seed("trade_leverage", int(_D["leverage"]))
_seed("trade_margin_mode", _D["margin_mode"] if _D["margin_mode"] in ("isolated", "crossed") else "isolated")
_seed("first_entry_side", "long")
_seed("first_entry_unit", _D["first_entry_unit"])
_seed("trade_interval_unit", "account")

_form_col, _action_col = st.columns([1.45, 1], gap="medium")

with _form_col:
    with st.container(border=True):
        st.markdown(
            f"**진입 설정** · {env_badge(PROFILE)} · {len(_markets)}개"
        )

        _s1, _s2, _s3 = st.columns([1.05, 1.15, 1])
        with _s1:
            _inst = _choice(
                "상품",
                ["futures", "cfd"],
                "trade_inst_type",
                lambda x: "USDT 선물" if x == "futures" else "CFD",
                "USDT 무기한 선물 또는 CFD / TradFi.",
            )
        with _s2:
            _query = st.text_input(
                "종목 검색",
                placeholder="BTC, ETH, TQQQ",
                key="trade_symbol_search",
                help="2자 이상 입력하면 아래에서 고릅니다.",
            )
        with _s3:
            _symbol = st.text_input("종목", key="trade_symbol_final")

        _hits = search_markets(
            _query, instrument_type=_inst, demo=_demo, limit=25,
            markets_cache=_markets or None,
        )
        if len((_query or "").strip()) >= 2:
            if _hits:
                _cols = st.columns(4)
                for _i, _m in enumerate(_hits[:8]):
                    _label = _m["base"] or _m["symbol"]
                    with _cols[_i % 4]:
                        if st.button(
                            _label, key=f"trade_pick_{_m['symbol']}", help=_m["symbol"],
                            use_container_width=True,
                        ):
                            st.session_state["trade_symbol_final"] = _label
                            st.rerun()
            else:
                st.caption("일치하는 종목이 없습니다. 종목 칸에 직접 입력하세요.")
        _want = _ccxt(_symbol)
        if _want:
            st.caption(f"거래 심볼 `{_want}`")

        _c1, _c2, _c3 = st.columns(3)
        with _c1:
            _leverage = st.number_input(
                "레버리지", min_value=1, max_value=125, step=1, key="trade_leverage",
                help="시작을 누르면 롱·숏에 같은 배수를 적용합니다. 종목 최대 배수를 넘으면 거래소가 거부합니다.",
            )
        with _c2:
            _margin = _choice(
                "마진",
                ["isolated", "crossed"],
                "trade_margin_mode",
                lambda x: "격리" if x == "isolated" else "교차",
                "격리: 이 포지션 증거금만 위험에 노출. 교차: 계정 잔고 전체가 증거금.",
            )
        with _c3:
            _investment = st.number_input(
                "투자금", min_value=10.0, value=float(_D["investment_usdt"]),
                step=10.0, key="trade_investment",
                help="마진 손실률을 가늠하는 기준 금액(USDT)입니다. 주문 크기는 진입 금액입니다.",
            )
        if _margin == "crossed":
            st.caption("교차는 포지션이 불리해지면 계정 잔고 전체가 증거금으로 쓰입니다.")

        _e1, _e2, _e3 = st.columns(3)
        with _e1:
            _direction = _choice(
                "방향",
                ["long", "short"],
                "first_entry_side",
                lambda x: "롱" if x == "long" else "숏",
                "첫 진입 방향입니다. 시작을 누를 때 이 방향으로 들어갑니다.",
            )
        with _e2:
            _unit = _choice(
                "금액 단위",
                list(ENTRY_UNITS),
                "first_entry_unit",
                lambda u: "COST" if u == ENTRY_UNIT_COST else "VALUE",
                "Bitget 주문 창과 같습니다. 증거금(cost-usdt)은 이 주문에 넣는 금액이고 "
                "포지션 명목가치는 금액 × 레버리지입니다. 명목(value-usdt)은 포지션 가치이고 "
                "증거금은 금액 ÷ 레버리지입니다.",
            )
        with _e3:
            _default_usdt = float(_D["first_entry_usdt"] or 0.0) or 100.0
            _amount = st.number_input(
                "진입 금액",
                min_value=1.0, value=_default_usdt, step=10.0, format="%.2f",
                key="first_entry_usdt_input",
                help="수량이 아닙니다. USDT 금액입니다. cost-usdt 면 수량 = 금액 × 레버리지 ÷ 그 시점 가격, "
                     "value-usdt 면 수량 = 금액 ÷ 그 시점 가격입니다. "
                     "첫 진입과 청산 후 자동 재진입, 추가 진입(금액 × 랏 배수)이 같은 단위를 씁니다. "
                     "프로필 설정에 저장되어 엔진을 다시 시작해도 유지됩니다.",
            )
        _sync_first_entry_amount(float(_amount), str(_unit))

        if "reentry_tf" not in st.session_state or st.session_state.get("reentry_tf") not in REENTRY_TF_OPTIONS:
            st.session_state["reentry_tf"] = (
                _D["reentry_tf"] if _D["reentry_tf"] in REENTRY_TF_OPTIONS else DEFAULT_REENTRY_TF
            )
        _seed("reentry_points_input", float(_D["reentry_points"] or DEFAULT_REENTRY_POINTS))
        _seed("trade_trail_stop_pct", float(_D["trail_stop_pct"] or 0.70) * 100.0)
        _reentry_tf = str(st.session_state.get("reentry_tf") or DEFAULT_REENTRY_TF)

        _t1, _t2 = st.columns(2)
        with _t1:
            _reentry_points = st.number_input(
                "재진입 포인트",
                min_value=1.0,
                step=1.0,
                key="reentry_points_input",
                help="1포인트는 가격 1 USDT입니다. 청산한 그 가격보다 이 값 이상 높으면 롱, "
                     "낮으면 숏으로 들어갑니다. 분봉이 시작된 시가는 기준이 아닙니다. "
                     "그 안에서는 기다립니다. 기본 250포인트. "
                     "방금 닫힌 포지션과 같은 방향도 이 규칙이 그렇게 말하면 허용합니다.",
            )
        with _t2:
            st.number_input(
                "트레일링 %",
                min_value=1.0,
                max_value=99.0,
                step=1.0,
                key="trade_trail_stop_pct",
                help="롱은 진입 뒤 고점에서 내려올 때, 그 고점과 평균가 사이 상승분을 고점부터 되돌린 거리로 계산합니다. "
                     "70이면 상승분의 70%를 잠급니다. 평균 60000, 고점 62000이면 스탑은 61400입니다. "
                     "고점 62000에서 600포인트(상승분 2000의 30%)를 내주면 청산합니다. "
                     "고점이 올라가면 스탑만 따라 올라가고 내려가진 않습니다. 숏은 저점에서 반대로 계산합니다.",
            )
        _sync_reentry_rule(_reentry_tf, float(_reentry_points))
        st.caption(
            f"재진입 ±{float(_reentry_points):g}pt · "
            f"트레일링 {float(st.session_state.get('trade_trail_stop_pct') or 70):.0f}% "
            "(고점에서 평균가까지 잠금)"
        )

        st.markdown("**추가 간격** · 물린 쪽만")
        _seed("trade_interval_account_pct", float(_D["base_interval"]) * 100.0)
        _seed(
            "trade_interval_price_pct",
            float(_D["base_interval"]) / max(1, int(_leverage)) * 100.0,
        )
        _i1, _i2 = st.columns(2)
        with _i1:
            _interval_unit = _choice(
                "간격 단위",
                ["account", "price"],
                "trade_interval_unit",
                lambda x: "계좌 %" if x == "account" else "가격 %",
                "계좌 손실 %로 저장합니다. 가격 %를 고르면 레버리지를 곱해 계좌 %로 넣습니다.",
            ) or "account"
        with _i2:
            if _interval_unit == "price":
                st.number_input(
                    "간격",
                    min_value=0.01, max_value=20.0, step=0.05, format="%.3f",
                    key="trade_interval_price_pct",
                    help="가격이 평균가에서 이만큼 불리해지면 추가합니다. 저장할 때는 레버리지를 곱해 계좌 %로 넣습니다.",
                )
            else:
                st.number_input(
                    "간격",
                    min_value=0.1, max_value=50.0, step=0.5, format="%.2f",
                    key="trade_interval_account_pct",
                    help="6 을 넣으면 base_interval 0.06 입니다. 0.6 을 넣으면 가격 간격이 10배 더 좁아집니다. "
                         "Bitget 테이커 기본 0.06%/편이라 시장가 왕복 0.12%는, "
                         "10배·가격 간격 0.6% 한 칸의 상당 부분입니다.",
                )
        _preview = _strategy_from_state()
        _px = _preview["base_interval"] / max(1, int(_leverage)) * 100.0
        st.caption(
            f"{int(_leverage)}배 기준 계좌 {_preview['base_interval'] * 100:.2f}% "
            f"= 가격 {_px:.3f}%. 이긴 쪽·손절은 상세 설정."
        )

        with st.expander("상세 설정", expanded=False):
            if "trade_expand_on" not in st.session_state:
                st.session_state["trade_expand_on"] = bool(_D["expand_interval"])
            if "trade_expand_start" not in st.session_state:
                st.session_state["trade_expand_start"] = int(_D["expand_start"])
            if "trade_expand_ratio" not in st.session_state:
                st.session_state["trade_expand_ratio"] = float(_D["expand_ratio"])
            if "trade_winner_interval_pct" not in st.session_state:
                st.session_state["trade_winner_interval_pct"] = float(_D["winner_add_interval"]) * 100.0
            if "trade_lot_mult" not in st.session_state:
                st.session_state["trade_lot_mult"] = float(_D["lot_multiplier"])
            if "trade_max_entries" not in st.session_state:
                st.session_state["trade_max_entries"] = int(_D["max_entries"])
            if "trade_basket_tp_pct" not in st.session_state:
                st.session_state["trade_basket_tp_pct"] = float(_D["basket_tp"]) * 100.0
            if "trade_basket_sl_pct" not in st.session_state:
                st.session_state["trade_basket_sl_pct"] = float(_D["basket_sl"]) * 100.0
            if "trade_confirm_bars" not in st.session_state:
                st.session_state["trade_confirm_bars"] = int(_D["confirm_bars"])
            if "trade_partial_pct" not in st.session_state:
                st.session_state["trade_partial_pct"] = float(_D["partial_close_ratio"]) * 100.0
            if "trade_max_loss_pct" not in st.session_state:
                st.session_state["trade_max_loss_pct"] = float(_D["max_loss_pct"]) * 100.0
            _g1, _g2, _g3 = st.columns(3)
            _g1.checkbox("간격 확대", key="trade_expand_on")
            _g2.number_input(
                "확대 시작 회차", min_value=2, max_value=30, step=1, key="trade_expand_start",
                help="이 회차부터 간격이 커집니다. 6이면 1~5회는 기본 간격, 6회차부터 확대입니다.",
            )
            _g3.number_input("확대 배수", min_value=1.0, max_value=3.0, step=0.05, key="trade_expand_ratio")
            _w1, _w2, _w3 = st.columns(3)
            _w1.number_input(
                "이긴 쪽 간격 (계좌 %)", min_value=0.1, step=0.5, key="trade_winner_interval_pct",
                help="추격 추가와 비중 이동을 반복할 때의 간격. 그리드 간격과 따로 저장됩니다.",
            )
            _w2.number_input("랏 배수", min_value=1.0, step=0.1, key="trade_lot_mult")
            _w3.number_input("방향별 최대 진입", min_value=1, max_value=99, step=1, key="trade_max_entries")
            _r1, _r2, _r3 = st.columns(3)
            _r1.number_input("바스켓 익절 %", min_value=0.1, step=0.5, key="trade_basket_tp_pct")
            _r2.number_input(
                "바스켓 손절 %", min_value=0.0, step=0.5, key="trade_basket_sl_pct",
                help="순수량이 이긴 쪽으로 넘어가기 전의 마지막 한도. 100 USDT·15% = 15 USDT. 값을 느슨하게 바꾸지 마세요.",
            )
            _r3.number_input("최대 손실 %", min_value=1.0, max_value=100.0, step=1.0, key="trade_max_loss_pct",
                             help="투자금 대비 최대 손실입니다.")
            _k1, _k2 = st.columns(2)
            _k1.number_input("확인 봉 수", min_value=1, max_value=20, step=1, key="trade_confirm_bars")
            _k2.number_input("진 쪽 축소 %", min_value=5.0, max_value=100.0, step=5.0, key="trade_partial_pct")

        if st.button("설정 저장", use_container_width=True):
            _strat = _strategy_from_state()
            _err = _save_trading(
                _symbol, _inst, int(_leverage), _margin, float(_investment), _markets, _strat,
            )
            if _err:
                st.error(_err)
            else:
                _running_now = bool(get_state().is_running)
                if _running_now:
                    _push_strategy(_strat)
                    st.success(
                        "저장했고 실행 중인 엔진에 전달했습니다. "
                        "다음 틱에 평균가 기준으로 그리드를 다시 걸고, 걸려 있던 추가 지정가는 새 가격으로 바꿉니다. "
                        "종목을 바꿨으면 엔진을 다시 시작해야 합니다."
                    )
                else:
                    st.success(
                        "설정 파일에 저장했습니다. 엔진이 꺼져 있어 지금은 적용되지 않습니다. "
                        "엔진을 시작하면 이 값을 읽습니다. 종목 변경도 재시작이 필요합니다."
                    )
                st.toast("저장했습니다.")


def _fmt_px(v: float) -> str:
    return f"{v:,.4f}" if v else "-"


def _close_net_pnl(row: object) -> float | None:
    """청산 주문의 손익. 가격 손익에서 그 주문 수수료를 뺀다. 진입은 빈 값."""
    import pandas as pd

    getter = getattr(row, "get", None)
    if getter is None:
        return None
    if str(getter("trade_side") or "") != "close":
        return None
    raw = getter("realized_pnl")
    if raw is None or pd.isna(raw):
        return None
    try:
        return float(raw) - float(getter("fee") or 0)
    except (TypeError, ValueError):
        return None


def _fill_price(row: object) -> float | None:
    try:
        avg = float(row.get("avg_price") or 0)  # type: ignore[attr-defined]
    except (TypeError, ValueError):
        avg = 0.0
    if avg > 0:
        return avg
    try:
        px = float(row.get("price") or 0)  # type: ignore[attr-defined]
    except (TypeError, ValueError):
        return None
    return px if px > 0 else None


def _format_order_time(ts: object) -> str:
    """주문 시각을 Asia/Seoul 기준 YYYY-MM-DD HH:mm 로 표시한다. created_at 은 Unix ms."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    try:
        value = float(ts or 0)
    except (TypeError, ValueError):
        return ""
    if value <= 0:
        return ""
    if value < 1e11:
        value *= 1000.0
    return datetime.fromtimestamp(
        value / 1000.0, tz=ZoneInfo("Asia/Seoul"),
    ).strftime("%Y-%m-%d %H:%M")


def _dist_txt(level: float, ref: float) -> str:
    if level <= 0 or ref <= 0:
        return "-"
    return f"{(level - ref) / ref * 100:+.3f}%"


def _tone(value: float, bad_when_positive: bool = False) -> str:
    if value > 0:
        return "down" if bad_when_positive else "up"
    if value < 0:
        return "up" if bad_when_positive else "down"
    return ""


def _fig(label: str, value: str, tone: str = "", sub: str = "") -> str:
    sub_html = f'<div class="sub {tone}">{html.escape(sub)}</div>' if sub else ""
    return (
        f'<div class="fig">'
        f'<div class="lbl">{html.escape(label)}</div>'
        f'<div class="val {tone}">{html.escape(value)}</div>'
        f"{sub_html}</div>"
    )


def _render_market_board(s, entry: dict) -> None:
    """현재가·손익과 그리드 간격을 한 보드에 붙인다."""
    from strategies.strategy_01_grid_martingale.grid_interval import expand_applies, price_pct

    strat = _strategy_from_state()
    lev = max(1, int(entry.get("leverage") or 1))
    live_base = float(getattr(s, "base_interval", 0.0) or 0.0)
    base = live_base or float(strat["base_interval"])
    px = price_pct(base, lev) * 100.0
    held = float(s.long_qty or 0) > 0 or float(s.short_qty or 0) > 0
    action = str(getattr(s, "next_action_ko", "") or "")
    if not action:
        action = "포지션 유지" if held else "대기"
    price = f"{s.last_price:,.4f}" if s.last_price else "-"
    facts_top = (
        _fig("현재가", price)
        + _fig("바스켓 P&L", f"{s.basket_pnl:+.2f}", _tone(float(s.basket_pnl or 0)),
               f"{s.basket_pnl_pct * 100:+.2f}%")
        + _fig("마진 손실률", f"{s.margin_loss_pct * 100:.1f}%",
               _tone(float(s.margin_loss_pct or 0), bad_when_positive=True))
        + _fig("롱 미실현", f"{s.long_unrealized_pnl:+.4f}", _tone(float(s.long_unrealized_pnl or 0)))
        + _fig("숏 미실현", f"{s.short_unrealized_pnl:+.4f}", _tone(float(s.short_unrealized_pnl or 0)))
    )

    def _side(side: str, avg: float, last: float, level: float, entry_no: int, iv: float,
              rest_px: float, rest_qty: float, rest_st: str) -> str:
        label = "롱" if side == "long" else "숏"
        other = "short" if side == "long" else "long"
        other_label = "숏" if other == "short" else "롱"
        counter_side = str(getattr(s, "counter_side", "") or "")
        counter_px = float(getattr(s, "counter_price", 0) or 0)
        counter_qty = float(getattr(s, "counter_qty", 0) or 0)
        if counter_side == side and counter_px > 0 and level <= 0:
            title = f"{label} · 다음 1회차 · {other_label} 물타기와 함께 반대 첫 진입"
            meta = (
                f"진입 {_fmt_px(counter_px)} · 체결되면 첫 진입 금액 시장가 · "
                f"수량 {counter_qty:g} · 선주문 없음"
            )
        else:
            use_iv = iv or base
            expands = expand_applies(
                entry_no,
                bool(getattr(s, "grid_expand_on", strat["expand_interval"])),
                int(getattr(s, "expand_start_n", strat["expand_start"]) or 6),
            )
            gap = f"계좌 {use_iv * 100:.2f}% = 가격 {price_pct(use_iv, lev) * 100:.3f}%"
            title = (
                f"{label} · {entry_no or '-'}회차 · "
                f"{'간격 확대' if expands else '기본 간격'} · {gap}"
            )
            meta = (
                f"진입 {_fmt_px(level)} · 평균 {_dist_txt(level, avg)} · "
                f"현재 {_dist_txt(level, last)} · "
                f"선주문 {_fmt_px(rest_px)} × {rest_qty:g} {rest_st or '없음'}"
            )
            if counter_side == other and counter_px > 0 and level > 0:
                meta += f" · 체결되면 {other_label} 첫 진입도 시장가"
            if (
                str(getattr(s, "hedge_phase", "") or "") == "scale"
                and str(getattr(s, "loser_side", "") or "") == side
                and level > 0
            ):
                meta += " · 비중 이동 중이라 이 손실 추가는 걸지 않음"
        return (
            f'<div class="trade-side {side}">'
            f'<div class="hd">{html.escape(title)}</div>'
            f'<div class="meta">{html.escape(meta)}</div></div>'
        )

    last = float(s.last_price or 0.0)
    sides = _side(
        "long", float(s.long_avg_price or 0), last, float(s.long_grid_price or 0),
        int(getattr(s, "long_next_entry", 0) or 0),
        float(getattr(s, "long_next_interval", 0) or 0),
        float(getattr(s, "long_resting_price", 0) or 0),
        float(getattr(s, "long_resting_qty", 0) or 0),
        str(getattr(s, "long_resting_status", "") or ""),
    ) + _side(
        "short", float(s.short_avg_price or 0), last, float(s.short_grid_price or 0),
        int(getattr(s, "short_next_entry", 0) or 0),
        float(getattr(s, "short_next_interval", 0) or 0),
        float(getattr(s, "short_resting_price", 0) or 0),
        float(getattr(s, "short_resting_qty", 0) or 0),
        str(getattr(s, "short_resting_status", "") or ""),
    )
    net = float(getattr(s, "net_qty", 0) or 0)
    bigger = "롱" if net > 0 else ("숏" if net < 0 else "같음")
    with_w = "예" if getattr(s, "net_with_winner", False) else "아니오"
    phase = str(getattr(s, "hedge_phase", "") or "") or "-"
    stop_l = (
        f"{_fmt_px(float(getattr(s, 'long_trail_stop', 0) or 0))} "
        f"({getattr(s, 'lock_label_long', '') or '-'})"
    )
    stop_s = (
        f"{_fmt_px(float(getattr(s, 'short_trail_stop', 0) or 0))} "
        f"({getattr(s, 'lock_label_short', '') or '-'})"
    )
    facts = (
        _fig("순수량", f"{net:+.4f}")
        + _fig("더 큰 쪽", f"{bigger} · 이긴 쪽 {with_w}")
        + _fig("단계", phase)
        + _fig("합산 증거금", f"{float(getattr(s, 'combined_margin', 0) or 0):,.2f}")
        + _fig("본전", f"롱 {_fmt_px(float(getattr(s, 'long_even_break', 0) or 0))} · "
                      f"숏 {_fmt_px(float(getattr(s, 'short_even_break', 0) or 0))}")
        + _fig("평균청산", f"롱 {_fmt_px(float(getattr(s, 'long_avg_exit', 0) or 0))} · "
                        f"숏 {_fmt_px(float(getattr(s, 'short_avg_exit', 0) or 0))}")
        + _fig("스탑", f"롱 {stop_l} · 숏 {stop_s}")
    )
    notes: list[str] = []
    status = str(getattr(s, "cycle_status_ko", "") or "")
    if status:
        notes.append(status)
    if live_base and abs(live_base - float(strat["base_interval"])) > 1e-6:
        notes.append("화면의 저장 전 값과 엔진 간격이 다릅니다. 설정 저장을 누르면 다시 겁니다.")
    elif not bool(s.is_running):
        notes.append("엔진이 꺼져 있습니다. 다음 추가 가격은 포지션이 생긴 뒤에 계산되고, 저장은 파일에만 남습니다.")
    note_html = "".join(f'<div class="trade-note">{html.escape(line)}</div>' for line in notes)
    safe_action = html.escape(action, quote=True)
    st.markdown(
        (
            '<div class="trade-board">'
            f'<div class="trade-live">{facts_top}</div>'
            '<div class="trade-rule">'
            f'<div><span class="k">그리드</span>계좌 {base * 100:.2f}% · 가격 {px:.3f}% ({lev}x)</div>'
            f'<div title="{safe_action}"><span class="k">다음</span>{safe_action}</div>'
            "</div>"
            f'<div class="trade-sides">{sides}</div>'
            f'<div class="trade-facts">{facts}</div>'
            f"{note_html}</div>"
        ),
        unsafe_allow_html=True,
    )
def _saved_entry() -> dict:
    return {
        "symbol": str(st.session_state.get("trade_symbol_final") or ""),
        "instrument": str(st.session_state.get("trade_inst_type") or "futures"),
        "leverage": int(st.session_state.get("trade_leverage") or 10),
        "margin": str(st.session_state.get("trade_margin_mode") or "isolated"),
        "investment": float(st.session_state.get("trade_investment") or 100.0),
        "direction": str(st.session_state.get("first_entry_side") or "long"),
        "amount": float(st.session_state.get("first_entry_usdt_input") or 0.0),
        "unit": normalize_entry_unit(st.session_state.get("first_entry_unit")),
    }


@st.fragment(run_every=2)
def _compact_figure(col, label: str, value: str) -> None:
    """좁은 칸용 숫자. 메트릭 기본 글자보다 작게 그려 값이 잘리지 않게 한다."""
    import html

    col.markdown(
        (
            '<div class="trade-balance-metric">'
            f'<div class="lbl">{html.escape(label)}</div>'
            f'<div class="val">{html.escape(value)}</div>'
            "</div>"
        ),
        unsafe_allow_html=True,
    )


def render_action() -> None:
    """오른쪽 카드. 시작과 청산이 설정 옆에 바로 보이게 둔다."""
    s = get_state()
    entry = _saved_entry()
    has_long = float(s.long_qty or 0.0) > 0
    has_short = float(s.short_qty or 0.0) > 0
    in_position = has_long or has_short
    running = bool(s.is_running)
    cycle_off = not running or not in_position
    idle_help = "포지션이 없을 때는 사용할 수 없습니다."

    want = _ccxt(entry["symbol"])
    running_sym = str(s.symbol or "")
    mismatch = bool(running and want and running_sym and want != running_sym)
    amount = float(entry["amount"] or 0.0)
    unit = normalize_entry_unit(entry.get("unit"))
    lev = max(1, int(entry["leverage"] or 1))
    actual_mm = getattr(s, "margin_mode", "") or ""
    actual_lev = int(getattr(s, "leverage", 0) or 0)
    mult = float(getattr(s, "lot_multiplier", 1.2) or 1.0)
    step = float(getattr(s, "qty_step", 0.0) or 0.0)
    base_coin = (s.symbol or entry["symbol"] or "BTC").split("/")[0]
    too_small = False
    size_line = ""
    margin_warn = ""
    if running and not in_position and not mismatch and s.last_price and amount > 0:
        notional = entry_notional(amount, lev, unit)
        margin = entry_margin(amount, lev, unit)
        raw1 = notional / s.last_price
        qty1 = round(max(1, round(raw1 / step)) * step, 10) if step else raw1
        head = (
            f"증거금 {amount:,.2f} × {lev}배 = 명목 {notional:,.2f} USDT"
            if unit == ENTRY_UNIT_COST else
            f"명목 {amount:,.2f} USDT"
        )
        size_line = (
            f"{head} · 수량 {qty1:g} {base_coin}"
            + (f" · 단위 {step:g}" if step else "")
            + f" · 랏 ×{mult:g} · 증거금 {margin:,.2f}"
        )
        min_qty = float(getattr(s, "min_order_qty", 0.0) or 0.0)
        too_small = bool(min_qty and raw1 < min_qty)
        if too_small:
            min_notional = min_qty * s.last_price
            if unit == ENTRY_UNIT_COST:
                floor = min_notional / lev
                size_line = (
                    f"최소 주문 수량 {min_qty:g} {base_coin} 은 명목 {min_notional:,.2f} USDT, "
                    f"cost-usdt 약 {floor:,.2f} USDT 보다 작습니다."
                )
            else:
                size_line = (
                    f"최소 주문 수량 {min_qty:g} {base_coin} 은 "
                    f"value-usdt 약 {min_notional:,.2f} USDT 보다 작습니다."
                )
        need = margin if amount else 0.0
        avail = float(s.available_usdt or 0.0)
        if need and getattr(s, "balance_updated_at", 0.0) and need > avail:
            margin_warn = (
                f"필요 증거금 ≈ {need:,.2f} USDT · 사용 가능 {avail:,.2f} USDT "
                "→ 주문이 거절될 수 있습니다."
            )

    with st.container(border=True):
        st.markdown("**실행**")
        side = "롱" if entry["direction"] == "long" else "숏"
        mm_label = "격리" if entry["margin"] == "isolated" else "교차"
        unit_name = "COST" if unit == ENTRY_UNIT_COST else "VALUE"
        px = f"{s.last_price:,.4f}" if s.last_price else "-"
        summary = (
            f"{entry['symbol'] or '-'} · {side} · {unit_name} {amount:,.2f} USDT · "
            f"{lev}x {mm_label} · 현재가 {px}"
        )
        if s.last_price:
            summary += (
                f" · 바스켓 {s.basket_pnl:+.2f} ({s.basket_pnl_pct * 100:+.2f}%)"
            )
        st.caption(summary)

        if running and in_position:
            held_bits = []
            if has_long:
                held_bits.append(f"롱 {s.long_qty:.4f} @ {s.long_avg_price:,.4f}")
            if has_short:
                held_bits.append(f"숏 {s.short_qty:.4f} @ {s.short_avg_price:,.4f}")
            st.success("포지션 진행 중 · " + " · ".join(held_bits))
        elif not running:
            st.caption("엔진이 꺼져 있습니다. 런처에서 켠 뒤 시작하세요. 왼쪽 값은 미리 저장할 수 있습니다.")
            st.button(
                "▶ 시작", type="primary", disabled=True, key="trade_start_off",
                use_container_width=True,
                help="엔진이 실행 중일 때만 시작할 수 있습니다.",
            )
        elif mismatch or too_small:
            if mismatch:
                st.error(
                    f"엔진은 {running_sym} 로 돌아가는 중입니다. {want} 로 바꾸려면 "
                    "설정을 저장한 뒤 엔진을 다시 시작하세요."
                )
            elif size_line:
                st.error(size_line)
            help_msg = (
                "엔진의 종목과 다릅니다. 저장 후 엔진을 다시 시작하세요." if mismatch
                else "첫 진입 금액이 최소 주문보다 작습니다."
            )
            st.button(
                "▶ 시작", type="primary", disabled=True, key="trade_start_blocked",
                use_container_width=True, help=help_msg,
            )
        else:
            if st.button("▶ 시작", type="primary", key="trade_start", use_container_width=True):
                err = _save_trading(
                    entry["symbol"], entry["instrument"], lev, entry["margin"],
                    entry["investment"], _markets, _strategy_from_state(),
                )
                if err:
                    st.error(err)
                else:
                    _push_strategy(_strategy_from_state())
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

        if running and actual_mm and actual_mm != entry["margin"]:
            st.caption(
                f"거래소 마진은 {'격리' if actual_mm == 'isolated' else '교차'} → "
                f"시작 시 {'격리' if entry['margin'] == 'isolated' else '교차'}로 바꿉니다."
            )
        if running and actual_lev and actual_lev != lev:
            st.caption(f"적용 중인 레버리지는 {actual_lev}x → 시작 시 {lev}x 로 바꿉니다.")
        if size_line and not too_small:
            st.caption(size_line)
        if margin_warn:
            st.warning(margin_warn)

        b1, b2 = st.columns(2)
        with b1:
            if st.button("⏸ 정지", use_container_width=True, disabled=cycle_off,
                         help=idle_help if cycle_off else None):
                update_state(cmd_pause=True)
                st.toast("정지 명령 전송")
        with b2:
            if st.button("▶ 재개", use_container_width=True, disabled=cycle_off,
                         help=idle_help if cycle_off else None):
                update_state(cmd_resume=True)
                st.toast("재개 명령 전송")
        b3, b4 = st.columns(2)
        with b3:
            long_off = not running or not has_long
            if st.button("🟢 롱 강제청산", use_container_width=True, disabled=long_off,
                         help=idle_help if long_off else "롱 포지션만 시장가로 청산합니다."):
                st.session_state["confirm_close_long"] = True
                st.session_state.pop("confirm_close", None)
                st.session_state.pop("confirm_close_short", None)
        with b4:
            short_off = not running or not has_short
            if st.button("🔴 숏 강제청산", use_container_width=True, disabled=short_off,
                         help=idle_help if short_off else "숏 포지션만 시장가로 청산합니다."):
                st.session_state["confirm_close_short"] = True
                st.session_state.pop("confirm_close", None)
                st.session_state.pop("confirm_close_long", None)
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

        if s.is_running:
            updated = float(getattr(s, "balance_updated_at", 0.0) or 0.0)
            bal1, bal2, bal3 = st.columns(3)
            if updated:
                _compact_figure(bal1, "사용 가능", f"{s.available_usdt:,.2f}")
                _compact_figure(bal2, "총 자산", f"{s.total_equity:,.2f}")
                _compact_figure(bal3, "사용 중", f"{s.total_margin_used:,.2f}")
                age = int(time.time() - updated)
                _age = f"거래소 조회 · {age}초 전" + (" · 지연" if age > 30 else "")
                st.markdown(
                    f'<p class="trade-balance-age">{html.escape(_age)}</p>',
                    unsafe_allow_html=True,
                )
            else:
                _compact_figure(bal1, "사용 가능", "조회 중…")
            if getattr(s, "balance_error", ""):
                st.warning(f"잔고 조회 실패: {s.balance_error}")
            coins = [c for c in (getattr(s, "balance_coins", None) or []) if c.get("coin") != "USDT"]
            if updated and s.total_equity <= 0:
                if coins:
                    st.error(
                        "USDT 잔고는 0 이지만 다른 코인 잔고가 있습니다: "
                        + ", ".join(f"{c['coin']} {c['total']:,.2f}" for c in coins)
                    )
                else:
                    st.error("이 API 키의 계좌에 잔고가 없습니다. 데모 자산 충전과 데모 API 키를 확인하세요.")

        _show_failure(s)


def _hold_card(side: str, title: str, qty: float, avg: float, liq: float, pnl: float, entries: int) -> str:
    cells = (
        _fig("수량", f"{qty:.4f}")
        + _fig("평균가", f"{avg:,.4f}")
        + _fig("청산가", f"{liq:,.4f}")
        + _fig("미실현", f"{pnl:+.4f}", _tone(pnl))
        + _fig("추가 진입", f"{entries}회")
    )
    return (
        f'<div class="trade-side {side}">'
        f'<div class="hd">{html.escape(title)}</div>'
        f'<div class="hold-grid">{cells}</div></div>'
    )


def _render_positions(s) -> None:
    """롱·숏 포지션과 투자금 대비 손실을 보드 안에 붙인다."""
    cap = float(getattr(s, "max_loss_pct", 0.0) or 0.30) * 100.0
    loss_pct = float(getattr(s, "investment_loss_pct", 0.0) or 0.0) * 100.0
    if loss_pct <= 0 and float(s.margin_loss_pct or 0) > 0 and not getattr(s, "max_loss_pct", 0):
        loss_pct = float(s.margin_loss_pct) * 100.0
    sl_cap = float(getattr(s, "basket_sl_pct", 0.0) or 0.0) * 100.0
    span = cap if cap > 0 else 100.0
    width = min(max(loss_pct, 0.0) / span, 1.0) * 100.0
    if loss_pct < sl_cap * 0.5:
        level = "ok"
    elif loss_pct < cap:
        level = "warn"
    else:
        level = "bad"
    note = ""
    if sl_cap > 0:
        note = (
            '<div class="trade-note">'
            f"순수량이 이긴 쪽으로 넘어가기 전 바스켓 손절 {sl_cap:.0f}% (투자금 기준). "
            "한 방향 추세라고 양쪽을 바로 청산하지 않습니다."
            "</div>"
        )
    holds = _hold_card(
        "long", "롱 포지션",
        float(s.long_qty or 0), float(s.long_avg_price or 0), float(s.long_liq_price or 0),
        float(s.long_unrealized_pnl or 0), int(s.long_entries or 0),
    ) + _hold_card(
        "short", "숏 포지션",
        float(s.short_qty or 0), float(s.short_avg_price or 0), float(s.short_liq_price or 0),
        float(s.short_unrealized_pnl or 0), int(s.short_entries or 0),
    )
    st.markdown(
        (
            '<div class="trade-board">'
            f'<div class="trade-holds">{holds}</div>'
            '<div class="trade-loss">'
            '<div class="loss-head">'
            '<span class="k">투자금 대비 손실</span>'
            f'<span class="val {level}">{loss_pct:.1f}% / {cap:.0f}%</span>'
            "</div>"
            '<div class="loss-track">'
            f'<div class="loss-fill {level}" style="width:{width:.1f}%"></div>'
            "</div>"
            f"{note}</div></div>"
        ),
        unsafe_allow_html=True,
    )


@st.fragment(run_every=2)
def render_live():
    s = get_state()
    entry = _saved_entry()
    st.divider()
    _render_market_board(s, entry)
    _render_positions(s)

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
        if "created_at" in orders_df.columns:
            orders_df["주문시각"] = orders_df["created_at"].map(_format_order_time)
        else:
            orders_df["주문시각"] = ""
        orders_df["체결가"] = orders_df.apply(_fill_price, axis=1)
        orders_df["손익"] = orders_df.apply(_close_net_pnl, axis=1)
        display_cols = [
            "주문시각", "order_id", "hold_side", "trade_side",
            "체결가", "qty", "status", "fee", "손익",
        ]
        cols_exist = [c for c in display_cols if c in orders_df.columns]
        st.dataframe(
            orders_df[cols_exist],
            use_container_width=True,
            hide_index=True,
            column_config={
                "체결가": st.column_config.NumberColumn(format="%.4f"),
                "fee": st.column_config.NumberColumn("수수료", format="%.4f"),
                "손익": st.column_config.NumberColumn(format="%+.4f"),
            },
        )
        st.caption("손익은 청산(close) 주문만 표시합니다. 가격 차이에서 이 주문의 수수료를 뺀 값이고, 진입 수수료는 수수료 칸에 있습니다.")
    else:
        st.caption("최근 주문 없음")


with _action_col:
    render_action()

render_live()
