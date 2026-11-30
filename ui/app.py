"""
Streamlit 메인 앱
모든 페이지에서 공통으로 실행되고, 사이드바 메뉴 이름을 여기서 정한다.
"""
from pathlib import Path

import streamlit as st

from utils import instance as inst

PROFILE = inst.env_profile() or inst.PROFILE_LIVE

st.set_page_config(
    page_title=f"Bitget 매매 봇 · {inst.label(PROFILE)}",
    page_icon="📈" if PROFILE == "live" else "🧪",
    layout="wide",
    initial_sidebar_state="expanded",
)

from ui.connection_notice import install_disconnect_notice

install_disconnect_notice()

@st.fragment(run_every=1)
def render_sidebar_status() -> None:
    """엔진 스냅샷을 1초마다 다시 읽어 현재가·상태를 갱신한다."""
    try:
        from ui.state import get_state
        s = get_state()
        holding = float(s.long_qty or 0) > 0 or float(s.short_qty or 0) > 0
        if s.is_running and not s.is_paused and holding:
            st.success("🟢 실행 중 · Bitget 포지션 진행 중")
        elif s.is_running and not s.is_paused and s.awaiting_entry:
            status = str(getattr(s, "cycle_status_ko", "") or "")
            if "포인트" in status:
                st.success(f"🟢 실행 중 · {status}")
            else:
                st.success("🟢 실행 중 · 첫 진입 대기")
        elif s.is_running and not s.is_paused:
            st.success("🟢 실행 중")
        elif s.is_paused and holding:
            st.warning("🟡 일시 정지 · Bitget 포지션 유지")
        elif s.is_paused:
            st.warning("🟡 일시 정지")
        else:
            st.error("🔴 중지")

        if s.api_permission == "write":
            st.success("🔑 API 키: 쓰기(주문 가능)")
        elif s.api_permission == "read":
            st.error("🔑 API 키: 읽기 전용 — 주문 불가")
        elif s.api_permission == "unknown":
            st.warning("🔑 API 키 권한 확인 불가")
        if s.account_type:
            st.caption(f"계정 유형: {s.account_type}")
        import time as _time
        if s.last_error and _time.time() - s.last_error_time < 600:
            st.warning(f"최근 오류: {s.last_error[:160]}")
        if s.symbol:
            st.caption(f"종목: {s.symbol}")

        st.metric("현재가", f"{s.last_price:,.4f}" if s.last_price else "-")
        st.metric(
            "바스켓 P&L",
            f"{s.basket_pnl:+.2f} USDT" if s.last_price else "-",
        )
    except Exception:
        st.error("엔진 연결 안됨")


# 사이드바 네비게이션
with st.sidebar:
    st.title("📈 Bitget 매매 봇")
    if PROFILE == "live":
        st.error(f"{inst.badge(PROFILE)} 인스턴스 · 포트 {inst.ui_port(PROFILE)}")
    else:
        st.warning(f"{inst.badge(PROFILE)} 인스턴스 · 포트 {inst.ui_port(PROFILE)}")
    st.markdown("---")
    render_sidebar_status()
    st.markdown("---")
    st.markdown("**v1.0** | [docs](../docs/)")

_ui = Path(__file__).parent
pg = st.navigation(
    [
        st.Page(_ui / "home.py", title="홈", icon="📈", default=True),
        st.Page(_ui / "views" / "trade.py", title="매매", icon="💹"),
        st.Page(_ui / "views" / "dashboard.py", title="대시보드", icon="📊"),
        st.Page(_ui / "views" / "settings.py", title="설정", icon="⚙️"),
        st.Page(_ui / "views" / "backtest.py", title="백테스트", icon="🔬"),
    ]
)
pg.run()
