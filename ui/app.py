"""
Streamlit 메인 앱
"""
import streamlit as st

from utils import instance as inst

PROFILE = inst.env_profile() or inst.PROFILE_LIVE

st.set_page_config(
    page_title=f"Bitget 매매 봇 · {inst.label(PROFILE)}",
    page_icon="📈" if PROFILE == "live" else "🧪",
    layout="wide",
    initial_sidebar_state="expanded",
)

# 사이드바 네비게이션
st.sidebar.title("📈 Bitget 매매 봇")
if PROFILE == "live":
    st.sidebar.error(f"{inst.badge(PROFILE)} 인스턴스 · 포트 {inst.ui_port(PROFILE)}")
else:
    st.sidebar.warning(f"{inst.badge(PROFILE)} 인스턴스 · 포트 {inst.ui_port(PROFILE)}")
st.sidebar.markdown("---")

# 엔진 상태 표시 (사이드바)
try:
    from ui.state import get_state
    s = get_state()
    if s.is_running and not s.is_paused:
        st.sidebar.success("🟢 실행 중")
    elif s.is_paused:
        st.sidebar.warning("🟡 일시 정지")
    else:
        st.sidebar.error("🔴 중지")

    if s.paper_mode:
        st.sidebar.info("🧪 모의매매 모드")
    if s.symbol:
        st.sidebar.caption(f"종목: {s.symbol}")

    st.sidebar.metric("현재가", f"${s.last_price:,.4f}" if s.last_price else "-")
    st.sidebar.metric("바스켓 P&L",
                      f"{s.basket_pnl:+.2f} USDT" if s.last_price else "-")
except Exception:
    st.sidebar.error("엔진 연결 안됨")

st.sidebar.markdown("---")
st.sidebar.markdown("**v1.0** | [docs](../docs/)")

# 메인 페이지 — 대시보드로 리다이렉트
st.title("📈 Bitget 매매 봇")
st.markdown("""
왼쪽 사이드바 또는 아래 메뉴에서 페이지를 선택하세요.

| 페이지 | 설명 |
|--------|------|
| 📊 대시보드 | 실시간 포지션·P&L 모니터링 |
| ⚙️ 설정 | API 키·전략 파라미터 설정 |
| 🔬 백테스트 | 과거 데이터 전략 시뮬레이션 |
| 📈 통계 | 거래 성과 리포트 |
""")
