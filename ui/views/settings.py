"""
설정 — API 키·전략 파라미터 설정
"""
import streamlit as st
import yaml
from pathlib import Path

from utils import instance as inst

PROFILE = inst.env_profile() or inst.PROFILE_LIVE

st.title("⚙️ 설정")
st.caption(
    f"**{inst.badge(PROFILE)} 인스턴스** 전용 설정입니다 — "
    f"`{inst.settings_path(PROFILE).name}` · 다른 모드 설정과 서로 영향이 없습니다. "
    "저장 후 해당 모드를 **중지 → 시작**해야 반영됩니다."
)


def load_config():
    return inst.load_settings(PROFILE)


def save_config(cfg: dict):
    inst.save_settings(PROFILE, cfg)


cfg = load_config()

tab1, tab2, tab3, tab4, tab5, tab6 = st.tabs(
    ["🔑 API", "📌 종목·계정", "⏱ 타임프레임", "📐 그리드·마틴게일", "🛡 리스크", "📱 텔레그램"]
)

# ── 탭1: API ─────────────────────────────────────────────────────────────────
with tab1:
    from utils.crypto import (
        api_config_exists, verify_password, load_api_config,
        save_api_config, reset_api_config, list_profiles, get_key_hint,
    )
    from utils.exchange_env import env_label, env_badge

    st.subheader("Bitget API 설정")
    st.caption(
        "실운영·데모는 **완전히 별개 인스턴스**로 동시에 실행할 수 있습니다. "
        "이 화면은 "
        f"**{inst.badge(PROFILE)}** 인스턴스이며, 이 인스턴스는 "
        f"**{inst.label(PROFILE)} API 슬롯**의 키만 사용합니다. "
        "암호화 비밀번호는 실운영·데모 공통 1개입니다. "
        "데모는 Bitget 데모 화면에서 발급한 Demo API Key만 사용하세요. "
        "(키·모드 불일치 시 오류 30017)"
    )

    st.divider()
    st.markdown("**API 키 등록 / 수정** (실운영 · 데모 각각)")

    profile_tab = st.radio(
        "편집할 API 프로필",
        ["live", "demo"],
        index=0 if PROFILE == "live" else 1,
        horizontal=True,
        format_func=lambda x: "실운영 API" if x == "live" else "데모 API",
        key="edit_profile",
    )
    if profile_tab != PROFILE:
        st.info(
            f"지금 보는 인스턴스는 **{inst.label(PROFILE)}** 입니다. "
            f"{inst.label(profile_tab)} 슬롯 키는 저장만 되고, "
            f"{inst.label(profile_tab)} 인스턴스를 (재)시작할 때 적용됩니다."
        )

    enc_pw_gate = st.text_input(
        "암호화 비밀번호 (실운영·데모 공통)",
        type="password",
        key="api_enc_gate",
        help="실운영·데모 API가 같은 파일·같은 비밀번호로 암호화됩니다.",
    )
    if api_config_exists():
        st.caption("이미 저장된 파일이 있으면, 처음 등록할 때 쓴 비밀번호와 같아야 합니다.")
    else:
        st.caption("처음 등록 시 비밀번호를 정하면, 이후 실운영·데모 키 모두 이 비밀번호로 저장됩니다.")

    # 등록 여부 (모드는 인스턴스로 고정 — 선택 없음)
    if api_config_exists() and enc_pw_gate and verify_password(enc_pw_gate):
        try:
            profiles = list_profiles(enc_pw_gate)
            has_live = profiles.get("live", False)
            has_demo = profiles.get("demo", False)
            c1, c2 = st.columns(2)
            c1.metric("실운영 API", "등록됨" if has_live else "미등록")
            c2.metric("데모 API", "등록됨" if has_demo else "미등록")

            if PROFILE == "live":
                st.error(f"### {env_badge(PROFILE)} 인스턴스 — 실제 자금이 사용됩니다")
            else:
                st.info(f"### {env_badge(PROFILE)} 인스턴스 — Bitget Demo")
            if not profiles.get(PROFILE, False):
                st.warning(
                    f"이 인스턴스({inst.label(PROFILE)})용 API가 아직 없습니다. "
                    f"아래에서 **{inst.label(PROFILE)} API** 를 등록하세요."
                )
        except Exception:
            pass
    elif not api_config_exists():
        st.warning("등록된 API가 없습니다. 아래에서 실운영 또는 데모 API를 등록하세요.")

    # 기존 값 불러오기 (프로필별)
    defaults = {"key": "", "secret": "", "passphrase": ""}
    if api_config_exists() and enc_pw_gate and verify_password(enc_pw_gate):
        try:
            defaults = load_api_config(enc_pw_gate, profile=profile_tab)
        except FileNotFoundError:
            defaults = {"key": "", "secret": "", "passphrase": ""}
        except Exception:
            pass

    file_exists = api_config_exists()
    pw_verified = bool(
        file_exists and enc_pw_gate and verify_password(enc_pw_gate)
    )

    # 프로필 전환 시 해당 슬롯 저장값을 입력란에 반영
    # (Streamlit은 동일 key 위젯이면 value= 를 무시하므로 프로필별 key + 동기화)
    _fld_key = f"api_fld_key_{profile_tab}"
    _fld_sec = f"api_fld_sec_{profile_tab}"
    _fld_pass = f"api_fld_pass_{profile_tab}"
    _sync_token = f"{profile_tab}|{defaults.get('key', '')}|{defaults.get('secret', '')}|{defaults.get('passphrase', '')}"
    if st.session_state.get("_api_fields_sync") != _sync_token:
        st.session_state[_fld_key] = defaults.get("key", "")
        st.session_state[_fld_sec] = defaults.get("secret", "")
        st.session_state[_fld_pass] = defaults.get("passphrase", "")
        st.session_state["_api_fields_sync"] = _sync_token

    with st.form(f"api_profile_form_{profile_tab}"):
        st.markdown(
            f"**{'🔴 실운영' if profile_tab == 'live' else '🟡 데모'} API 입력**"
        )
        if pw_verified and not defaults.get("key"):
            st.info(
                f"{'실운영' if profile_tab == 'live' else '데모'} 슬롯은 아직 비어 있습니다. "
                "아래에서 새로 입력하세요."
            )
        elif pw_verified and defaults.get("key"):
            hint = defaults["key"][:4] + "****"
            st.caption(f"저장된 키 불러옴: `{hint}`")

        api_key = st.text_input("API Key", key=_fld_key)
        api_secret = st.text_input("Secret Key", key=_fld_sec)
        api_pass = st.text_input("Passphrase", key=_fld_pass)
        if pw_verified:
            st.caption(
                "암호화 비밀번호는 위 **공통 비밀번호**를 그대로 사용합니다 "
                "(실운영·데모 동일, 다시 입력하지 않음)."
            )
        elif file_exists:
            st.caption("위에서 기존과 **같은** 암호화 비밀번호를 입력하세요.")
        else:
            st.caption("최초 등록: 위에서 정한 공통 비밀번호를 한 번 더 확인합니다.")
            st.text_input(
                "비밀번호 확인 (최초 등록)",
                type="password",
                key="api_enc_confirm_form",
            )
        submitted = st.form_submit_button(
            f"💾 {'실운영' if profile_tab == 'live' else '데모'} API 저장",
            type="primary",
        )

    if submitted:
        errs = []
        if not api_key: errs.append("API Key")
        if not api_secret: errs.append("Secret Key")
        if not api_pass: errs.append("Passphrase")
        if not enc_pw_gate: errs.append("암호화 비밀번호")
        if errs:
            st.error(f"필수 항목 누락: {', '.join(errs)}")
        elif len(enc_pw_gate) < 6:
            st.error("암호화 비밀번호는 6자 이상이어야 합니다.")
        elif file_exists and not verify_password(enc_pw_gate):
            st.error("기존 파일과 암호화 비밀번호가 다릅니다. (실운영·데모 공통)")
        elif (
            not file_exists
            and enc_pw_gate != st.session_state.get("api_enc_confirm_form", "")
        ):
            st.error("비밀번호 확인이 일치하지 않습니다.")
        else:
            try:
                save_api_config(
                    api_key, api_secret, api_pass, enc_pw_gate, profile=profile_tab,
                )
                st.success(
                    f"✅ {inst.label(profile_tab)} API 저장 완료 "
                    f"(암호화 비밀번호는 실운영·데모 공통). "
                    f"해당 모드 인스턴스를 재시작하면 적용됩니다."
                )
            except Exception as e:
                st.error(f"저장 실패: {e}")

    st.divider()
    with st.expander("❓ 비밀번호를 잊으셨나요? (전체 API 초기화)", expanded=False):
        st.warning("실운영·데모 API가 모두 삭제됩니다.")
        confirm_reset = st.checkbox("삭제에 동의합니다.", key="confirm_api_reset")
        if st.button("🗑 전체 API 초기화", disabled=not confirm_reset, key="btn_api_reset"):
            reset_api_config()
            st.success("삭제 완료")
            st.rerun()

# ── 탭2: 종목·계정 ────────────────────────────────────────────────────────────
with tab2:
    st.subheader("종목 및 계정 설정")
    t = cfg.get("trading", {})
    environment = PROFILE            # 이 인스턴스의 모드 (live | demo)
    demo = PROFILE == "demo"

    # ① 유형 먼저 선택
    st.markdown("**① 상품 유형**")
    _inst = t.get("instrument_type", "futures")
    if _inst not in ("futures", "cfd"):
        _inst = "futures"
    inst_type = st.radio(
        "유형 선택",
        ["futures", "cfd"],
        index=0 if _inst == "futures" else 1,
        horizontal=True,
        format_func=lambda x: "📈 USDT 무기한 선물" if x == "futures" else "📉 CFD / TradFi",
        help="종목을 고르기 전에 유형을 먼저 선택하세요.",
    )
    if inst_type == "cfd":
        st.caption("CFD도 Bitget에서는 대부분 USDT perp 형태로 상장됩니다. 검색 목록은 선물과 동일 소스입니다.")

    from utils.exchange_env import env_badge, env_label
    st.caption(
        f"이 인스턴스: **{env_badge(environment)}** — "
        f"여기서 바꾼 종목·수치는 이 모드에만 적용됩니다 "
        f"(다른 모드는 영향 없음)."
    )

    # 마켓 캐시 (환경 demo/live 변경 시 재로드)
    @st.cache_data(ttl=600, show_spinner="Bitget 종목 목록 불러오는 중...")
    def _cached_markets(_demo: bool) -> list:
        from utils.markets import load_usdt_swap_markets
        return load_usdt_swap_markets(demo=_demo)

    try:
        market_list = _cached_markets(demo)
        st.caption(f"검색 가능 종목: {len(market_list)}개 (USDT swap · {env_label(environment)})")
    except Exception as e:
        market_list = []
        st.warning(f"종목 목록 로드 실패: {e} — 직접 입력은 가능합니다.")

    # ② 종목 검색 (2자 이상)
    st.markdown("**② 종목 검색·선택**")
    if "selected_symbol" not in st.session_state:
        st.session_state["selected_symbol"] = t.get("symbol", "TQQQ")

    query = st.text_input(
        "검색어 (2자 이상)",
        value="",
        placeholder="예: TQ, BTC, ETH, NVDA ...",
        key="symbol_search_q",
    )

    from utils.markets import search_markets
    from utils.symbol import to_ccxt_symbol, to_display_symbol

    hits = search_markets(
        query,
        instrument_type=inst_type,
        demo=demo,
        limit=25,
        markets_cache=market_list or None,
    )

    if len((query or "").strip()) >= 2:
        if hits:
            st.markdown("검색 결과 — 클릭하여 선택:")
            # 최대 8개씩 버튼 그리드
            cols = st.columns(4)
            for i, m in enumerate(hits[:20]):
                label = m["base"] or to_display_symbol(m["symbol"])
                with cols[i % 4]:
                    if st.button(
                        f"{label}",
                        key=f"pick_{m['symbol']}",
                        help=m["symbol"],
                        use_container_width=True,
                    ):
                        st.session_state["selected_symbol"] = label
                        st.rerun()
            with st.expander("상세 심볼 보기"):
                for m in hits[:20]:
                    st.text(f"{m['base']:8}  {m['symbol']}")
        else:
            st.info("일치하는 종목이 없습니다. 다른 검색어를 입력하거나 아래에 직접 입력하세요.")

    symbol = st.text_input(
        "선택된 종목",
        value=st.session_state.get("selected_symbol", t.get("symbol", "TQQQ")),
        key="symbol_final",
        help="검색에서 고르거나 직접 입력 (예: TQQQ, BTC)",
    )
    st.session_state["selected_symbol"] = symbol

    if symbol:
        try:
            st.success(f"거래 심볼: **{to_ccxt_symbol(symbol)}**  ·  유형: **{inst_type}**")
        except Exception as e:
            st.error(str(e))

    st.divider()
    leverage = st.slider("레버리지", 1, 100, int(t.get("leverage", 10)))
    _mm_raw = str(t.get("margin_mode", "isolated")).lower()
    _mm_idx = 0 if _mm_raw in ("isolated", "isolate", "") else 1
    margin_mode = st.radio(
        "마진 모드",
        ["isolated", "cross"],
        index=_mm_idx,
        horizontal=True,
        format_func=lambda x: "격리 (isolated)" if x == "isolated" else "교차 (cross)",
        help="기본값: 격리 마진. 엔진 시작 시 거래소에 적용됩니다.",
    )
    investment = st.number_input("투자금 (USDT)", min_value=10.0,
                                  value=float(t.get("investment_usdt", 100.0)), step=10.0)
    st.caption("첫 진입 방향은 여기에 저장하지 않습니다. 대시보드에서 시작할 때 롱/숏을 고르고, 이후 자동 재진입은 방향판단 TF 추세를 따릅니다.")
    st.info(
        f"주문은 항상 실제 Bitget **{env_label(environment)}** 계정으로 전송됩니다 "
        "(수수료·체결내역은 거래소 기준). 선물 주문 쓰기 권한이 있는 API 키가 필요합니다."
    )

    if st.button("종목·계정 저장", type="primary"):
        _sym_ok = True
        if market_list and symbol.strip():
            try:
                _avail = {m["symbol"] for m in market_list}
                if to_ccxt_symbol(symbol) not in _avail:
                    _sym_ok = False
            except Exception:
                _sym_ok = False
        if not _sym_ok:
            st.error(
                f"**{symbol}** 는 {env_label(environment)} 환경에서 거래할 수 없는 종목입니다. "
                "위 검색에서 지원되는 종목을 선택하세요."
                + (" (Bitget 데모는 일부 종목만 지원)" if demo else "")
            )
        else:
            trading_cfg = {
                **t,
                "symbol": symbol.strip(),
                "instrument_type": inst_type,
                "leverage": leverage,
                "margin_mode": margin_mode,
                "investment_usdt": investment,
            }
            trading_cfg.pop("initial_direction", None)
            trading_cfg.pop("paper_mode", None)
            cfg["trading"] = trading_cfg
            save_config(cfg)
            st.success(f"✅ 저장 완료 — {symbol} ({inst_type}) → {to_ccxt_symbol(symbol)}")

# ── 탭3: 타임프레임 ───────────────────────────────────────────────────────────
with tab3:
    st.subheader("타임프레임 설정")
    tf_opts = ["1m","3m","5m","10m","15m","30m","1H","4H","6H","12H","1D","custom"]
    tf_cfg = cfg.get("timeframe", {})

    dtf = tf_cfg.get("direction_tf", "15m")
    etf = tf_cfg.get("entry_tf", "1m")

    d_idx = tf_opts.index(dtf) if dtf in tf_opts else 4
    e_idx = tf_opts.index(etf) if etf in tf_opts else 0

    direction_tf = st.selectbox("방향판단 TF (추세 전환 감지)", tf_opts, index=d_idx)
    if direction_tf == "custom":
        direction_tf = st.text_input("커스텀 방향판단 TF (예: 20m)", "20m")

    entry_tf = st.selectbox("진입 TF (재진입 방향 보조, 추가 진입은 실시간 감시)", tf_opts, index=e_idx)
    if entry_tf == "custom":
        entry_tf = st.text_input("커스텀 진입 TF (예: 3m)", "3m")

    st.caption("USDT 선물 kline: 1m, 3m, 5m, 15m, 30m, 1H, 4H, 1D (커스텀은 CandleBuilder)")
    st.caption("10m 등 비표준은 ticker에서 자동 조립")

    if st.button("타임프레임 저장"):
        cfg["timeframe"] = {"direction_tf": direction_tf, "entry_tf": entry_tf}
        save_config(cfg)
        st.success("✅ 저장 완료")

# ── 탭4: 그리드·마틴게일 ──────────────────────────────────────────────────────
with tab4:
    st.subheader("그리드 / 마틴게일 파라미터")

    # CFD/선물 프리셋 버튼
    c1, c2 = st.columns(2)
    if c1.button("CFD 기본값 적용"):
        from strategies.strategy_01_grid_martingale.config_defaults import CFD_DEFAULTS
        st.session_state["grid_preset"] = CFD_DEFAULTS
    if c2.button("선물 기본값 적용"):
        from strategies.strategy_01_grid_martingale.config_defaults import FUTURES_DEFAULTS
        st.session_state["grid_preset"] = FUTURES_DEFAULTS

    preset = st.session_state.get("grid_preset", {})
    g = {**cfg.get("grid", {}), **preset}

    col1, col2 = st.columns(2)
    with col1:
        first_entry_usdt = st.number_input(
            "첫 진입 금액 기본값 (cost, USDT 기준 · 0=아래 랏 사용)",
            value=float(g.get("first_entry_usdt", 0.0) or 0.0),
            step=10.0, min_value=0.0,
            help="BTC 수량이 아니라 USDT 금액(cost = 수량 × 가격)입니다. 대시보드 '첫 진입'의 기본 금액이며, "
                 "0보다 크면 '최초 진입 랏' 대신 cost ÷ 현재가로 수량을 계산하고, "
                 "추가 진입은 이 수량 × 랏 배수로 커집니다.",
        )
        initial_lot = st.number_input("최초 진입 랏 (수량, 코인 단위 — 위 cost 가 0일 때만 사용)",
                                       value=float(g.get("initial_lot", 0.01)),
                                       step=0.001, format="%.4f")
        lot_mult = st.number_input("랏 배수 (마틴게일)",
                                    value=float(g.get("lot_multiplier", 1.2)),
                                    step=0.1, min_value=1.0)
        base_int = st.number_input("추가 진입 간격 (%)",
                                    value=float(g.get("base_interval", 0.06)) * 100,
                                    step=0.5, min_value=0.1) / 100
        basket_tp = st.number_input("바스켓 익절 목표 (%)",
                                     value=float(g.get("basket_tp", 0.05)) * 100,
                                     step=0.5, min_value=0.1) / 100
        basket_sl = st.number_input("바스켓 손절 (%, 0=비활성)",
                                     value=float(g.get("basket_sl", 0.0)) * 100,
                                     step=0.5, min_value=0.0) / 100
    with col2:
        max_entries = st.number_input("한 방향 최대 추가 진입",
                                       value=int(g.get("max_entries_per_side", 99)),
                                       step=1, min_value=1)
        expand = st.checkbox("간격 확대", value=bool(g.get("expand_interval", True)))
        expand_start = st.number_input("간격 확대 시작 회차",
                                        value=int(g.get("expand_start", 6)),
                                        step=1, min_value=1)
        expand_ratio = st.number_input("간격 확대 배수",
                                        value=float(g.get("expand_ratio", 1.1)),
                                        step=0.05, min_value=1.0)

    use_long = st.checkbox("롱 방향 활성화", value=bool(g.get("use_long", True)))
    use_short = st.checkbox("숏 방향 활성화", value=bool(g.get("use_short", True)))
    stop_reverse = st.checkbox("추세 감지 시 역방향 중단",
                                value=bool(g.get("stop_reverse_on_trend", False)))

    st.markdown("**따라가는 스탑**")
    st.caption(
        "수익이 난 방향으로 고점(저점)이 움직이면 스탑도 그 비율만큼 따라 올라갑니다. "
        "스탑은 불리한 쪽으로는 내려가지 않고, 가격이 스탑에 닿으면 그 방향을 청산합니다. "
        "예: 롱 60000, 고점 62000, 잠금 75% → 스탑 61500. "
        "수수료와 펀딩을 넣은 본전가가 더 유리하면 스탑은 본전가 아래로 두지 않습니다."
    )
    profit_trail = st.checkbox(
        "따라가는 스탑 사용",
        value=bool(g.get("profit_trail", True)),
    )
    t1, t2, t3 = st.columns(3)
    trail_keep_large = t1.number_input(
        "큰 수익일 때 잠그는 비율 (%)",
        value=float(g.get("trail_keep_large", 0.75)) * 100,
        step=1.0, min_value=1.0, max_value=99.0,
        help="75면 상승분의 3/4를 지킵니다. 60000→62000이면 스탑 61500.",
    ) / 100
    trail_keep_small = t2.number_input(
        "작은 수익일 때 잠그는 비율 (%)",
        value=float(g.get("trail_keep_small", 2.0 / 3.0)) * 100,
        step=1.0, min_value=1.0, max_value=99.0,
        help="상승폭이 아래 기준보다 작을 때 씁니다. 66.67은 상승분의 2/3.",
    ) / 100
    trail_large_pct = t3.number_input(
        "큰 수익 기준 (평균가 대비 %)",
        value=float(g.get("trail_large_profit_pct", 0.01)) * 100,
        step=0.1, min_value=0.0,
        help="고점이 평균가보다 이 비율 이상 유리하면 큰 수익 잠금 비율을 씁니다. 0이면 항상 큰 수익 비율.",
    ) / 100
    trail_activate_pct = st.number_input(
        "스탑 가동 최소 수익 (평균가 대비 %)",
        value=float(g.get("trail_activate_pct", 0.003)) * 100,
        step=0.05, min_value=0.0, format="%.3f",
        help="고점이 평균가보다 이 비율 이상 유리해질 때부터 스탑을 가동합니다. "
             "진입 직후 수수료 수준의 등락으로 바로 청산되는 것을 막습니다. 0이면 즉시 가동.",
    ) / 100

    if st.button("그리드 파라미터 저장"):
        cfg["grid"] = {
            "initial_lot": initial_lot, "lot_multiplier": lot_mult,
            "first_entry_usdt": first_entry_usdt,
            "base_interval": base_int, "basket_tp": basket_tp,
            "basket_sl": basket_sl, "max_entries_per_side": max_entries,
            "expand_interval": expand, "expand_start": expand_start,
            "expand_ratio": expand_ratio, "use_long": use_long,
            "use_short": use_short, "stop_reverse_on_trend": stop_reverse,
            "profit_trail": profit_trail,
            "trail_keep_large": trail_keep_large,
            "trail_keep_small": trail_keep_small,
            "trail_large_profit_pct": trail_large_pct,
            "trail_activate_pct": trail_activate_pct,
        }
        cfg["grid"].pop("spread_stop_threshold", None)
        save_config(cfg)
        st.success("✅ 저장 완료")

# ── 탭5: 리스크 ───────────────────────────────────────────────────────────────
with tab5:
    st.subheader("리스크 제한")
    r = cfg.get("risk", {})

    max_loss = st.slider("격리 마진 최대 손실 (%)",
                          1, 100, int(float(r.get("max_loss_pct", 0.30)) * 100))
    max_rev = st.number_input("하루 최대 방향전환 횟수",
                               value=int(r.get("max_reversal_per_day", 3)),
                               step=1, min_value=0)
    vol_pause = st.checkbox("급등락 구간 자동 중지",
                             value=bool(r.get("volatility_pause", False)))
    vol_thresh = st.slider("중지 기준 변동률 (%)", 1, 20,
                            int(float(r.get("volatility_threshold", 0.05)) * 100))

    if st.button("리스크 저장"):
        cfg["risk"] = {
            "max_loss_pct": max_loss / 100,
            "max_reversal_per_day": max_rev,
            "volatility_pause": vol_pause,
            "volatility_threshold": vol_thresh / 100,
        }
        save_config(cfg)
        st.success("✅ 저장 완료")

# ── 탭6: 텔레그램 ─────────────────────────────────────────────────────────────
with tab6:
    st.subheader("텔레그램 알림 설정")
    st.caption(
        f"**{inst.badge(PROFILE)} 인스턴스 전용** 텔레그램 설정입니다 (실운영·데모 각각 따로 저장). "
        "모든 알림 앞에 `[🔴 실운영]` / `[🟡 데모]` 표시가 붙습니다."
    )
    tg = cfg.get("telegram", {})

    tg_enabled = st.checkbox("텔레그램 활성화", value=bool(tg.get("enabled", False)))
    tg_token = st.text_input("Bot Token", value=tg.get("bot_token", ""), type="password")
    tg_chat = st.text_input("Chat ID (쉼표로 복수 등록)",
                             value=str(tg.get("chat_id", "")))
    tg_level = st.selectbox("알림 레벨", ["all", "major", "error"],
                             index=["all","major","error"].index(tg.get("notify_level","all")))

    # 같은 봇 토큰 안내 (저장된 값 기준)
    if PROFILE == "demo":
        _eff = inst.telegram_effective("demo")
        if _eff["shared_with"]:
            st.info(
                "🔗 **실운영과 같은 봇 토큰**입니다 → 데모 알림도 **실운영과 같은 채팅"
                f"({', '.join(_eff['chat_ids']) or '실운영 chat_id 미설정'})** 으로 발송됩니다. "
                + ("명령어(/status 등) 수신은 실운영 인스턴스가 담당합니다."
                   if not _eff["poll"] else
                   "실운영 텔레그램이 꺼져 있어 명령어 수신은 데모가 담당합니다.")
            )
        else:
            st.caption("실운영과 **다른 봇 토큰**이면 데모 전용 봇/채팅으로 따로 발송됩니다.")
    else:
        st.caption(
            "데모에서 이 봇 토큰과 **같은 토큰**을 쓰면, 데모 알림도 이 채팅으로 함께 오고 "
            "명령어 수신은 실운영(이 인스턴스)이 담당합니다."
        )

    if st.button("텔레그램 설정 저장"):
        cfg["telegram"] = {
            "enabled": tg_enabled, "bot_token": tg_token,
            "chat_id": tg_chat, "notify_level": tg_level,
        }
        cfg["telegram"].pop("report_interval_min", None)
        save_config(cfg)
        st.success("✅ 저장 완료 — 해당 인스턴스를 재시작하면 적용됩니다")
