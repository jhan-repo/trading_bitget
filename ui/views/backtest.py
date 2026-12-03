"""
백테스트 — 과거 데이터 전략 시뮬레이션
"""
import asyncio
from datetime import datetime, timezone, timedelta

import streamlit as st
import plotly.graph_objects as go
import pandas as pd
import yaml
from pathlib import Path

from utils import instance as inst

PROFILE = inst.env_profile() or inst.PROFILE_LIVE

st.title("🔬 백테스트")
st.caption(f"{inst.badge(PROFILE)} 인스턴스 설정(`{inst.settings_path(PROFILE).name}`) 기준 기본값")


def load_cfg():
    return inst.load_settings(PROFILE)


cfg = load_cfg()


def _fmt_ms(ts_ms: int) -> str:
    return datetime.fromtimestamp(int(ts_ms) / 1000, tz=timezone.utc).strftime("%Y-%m-%d")


def load_spans() -> list:
    from core.data import database as db

    async def _query():
        await db.init(cfg.get("database", {}).get("path", inst.db_path(PROFILE)))
        return await db.candle_coverage()

    return asyncio.run(_query())


spans = load_spans()

st.subheader("저장된 과거 봉")
if not spans:
    st.warning("저장된 과거 봉이 없습니다. 백테스트를 실행해도 결과가 나오지 않습니다.")
else:
    st.caption("아래 구간에만 백테스트할 수 있습니다. 시각은 UTC입니다.")
    st.dataframe(
        pd.DataFrame([
            {
                "종목": s["symbol"],
                "타임프레임": s["interval"],
                "시작": _fmt_ms(s["min_ts"]),
                "종료": _fmt_ms(s["max_ts"]),
                "봉 수": int(s["count"]),
            }
            for s in spans
        ]),
        hide_index=True,
        use_container_width=True,
    )

# ── 입력 패널 ─────────────────────────────────────────────────────────────────
with st.form("backtest_form"):
    col1, col2, col3 = st.columns(3)
    with col1:
        symbol = st.text_input("종목", value=cfg.get("trading", {}).get("symbol", "TQQQ"))
        leverage = st.number_input("레버리지", value=int(cfg.get("trading", {}).get("leverage", 10)),
                                    min_value=1, max_value=100)
    with col2:
        tf_opts = ["1m","5m","15m","30m","1H","4H","1D"]
        _saved_tf = str((cfg.get("timeframe") or {}).get("direction_tf") or "5m")
        _tf_idx = tf_opts.index(_saved_tf) if _saved_tf in tf_opts else 1
        direction_tf = st.selectbox("방향판단 TF", tf_opts, index=_tf_idx)
        investment = st.number_input("투자금 (USDT)",
                                      value=float(cfg.get("trading", {}).get("investment_usdt", 100.0)),
                                      min_value=10.0)
    with col3:
        end_date = datetime.now(timezone.utc).date()
        start_date = end_date - timedelta(days=90)
        start_dt = st.date_input("시작일", value=start_date)
        end_dt = st.date_input("종료일", value=end_date)

    # 그리드 파라미터
    st.markdown("**그리드 파라미터** (기본값은 settings.yaml 사용)")
    g = cfg.get("grid", {})
    gc1, gc2, gc3, gc4 = st.columns(4)
    base_int = gc1.number_input(
        "그리드 간격 (계좌 손실 %)",
        value=float(g.get("base_interval", 0.06)) * 100,
        step=0.5,
        help="6 = 0.06. 10배면 가격 0.6%. 불리한 쪽 추가에만 사용. "
             "테이커 왕복 0.12%는 그 한 칸(0.6%)의 상당 부분입니다.",
    ) / 100
    basket_tp = gc2.number_input("익절 목표 (%)", value=float(g.get("basket_tp", 0.05)) * 100,
                                  step=0.5) / 100
    lot_mult = gc3.number_input("랏 배수", value=float(g.get("lot_multiplier", 1.2)), step=0.1)
    expand_ratio = gc4.number_input("간격 확대 배수", value=float(g.get("expand_ratio", 1.1)), step=0.05)
    do_sweep = st.checkbox(
        "실행 후 간격 스윕 (설정 파일은 바꾸지 않음)",
        value=False,
        help="같은 봉으로 간격·확대 배수·랏 배수를 몇 개만 비교합니다. 인샘플이며 실전 기본값을 덮어쓰지 않습니다.",
    )

    submitted = st.form_submit_button("🚀 백테스트 실행", type="primary")

# ── 실행 ─────────────────────────────────────────────────────────────────────
if submitted:
    bt_cfg = {
        **cfg,
        "symbol": symbol,
        "leverage": leverage,
        "direction_tf": direction_tf,
        "investment_usdt": investment,
        "grid": {
            **g,
            "base_interval": base_int,
            "basket_tp": basket_tp,
            "lot_multiplier": lot_mult,
            "expand_ratio": expand_ratio,
        },
    }

    start_utc = datetime(start_dt.year, start_dt.month, start_dt.day, tzinfo=timezone.utc)
    end_utc = datetime(end_dt.year, end_dt.month, end_dt.day, 23, 59, 59, tzinfo=timezone.utc)
    start_ms = int(start_utc.timestamp() * 1000)
    end_ms = int(end_utc.timestamp() * 1000)

    from backtest.engine import assess_coverage

    notice = assess_coverage(symbol, direction_tf, start_ms, end_ms, spans)
    if notice["message"]:
        getattr(st, notice["level"])(notice["message"])
    if not notice["can_run"]:
        st.stop()

    progress_bar = st.progress(0, text="데이터 로드 중...")

    def on_progress(cur, total):
        pct = int(cur / total * 100) if total > 0 else 0
        progress_bar.progress(pct, text=f"시뮬레이션 중... {pct}%")

    with st.spinner("백테스트 실행 중..."):
        try:
            from backtest.engine import BacktestEngine
            from core.data import database as db

            async def run_bt():
                await db.init(cfg.get("database", {}).get("path", inst.db_path(PROFILE)))
                engine = BacktestEngine(bt_cfg)
                engine.on_progress(on_progress)
                out = await engine.run(start_utc, end_utc)
                candles = getattr(engine, "_candles_used", None) or []
                if do_sweep and candles:
                    from backtest.sweep import sweep_grid
                    ratio = float(bt_cfg["grid"]["expand_ratio"])
                    lot = float(bt_cfg["grid"]["lot_multiplier"])
                    ratios = [1.0] if abs(ratio - 1.0) < 1e-9 else [1.0, ratio]
                    lots = [1.2] if abs(lot - 1.2) < 1e-9 else [1.2, lot]
                    out["sweep"] = await sweep_grid(
                        candles, bt_cfg,
                        [0.03, 0.04, 0.06, 0.08, 0.10],
                        expand_ratios=ratios,
                        lot_multipliers=lots,
                    )
                return out

            result = asyncio.run(run_bt())
        except Exception as e:
            st.error(f"백테스트 오류: {e}")
            result = None

    if result and result.get("status") == "no_data":
        progress_bar.progress(100, text="데이터 없음")
        st.warning("요청한 기간에 봉이 없습니다. 위의 저장된 구간을 확인해 주세요.")
    elif result and result.get("status") == "no_baskets":
        progress_bar.progress(100, text="청산된 바스켓 없음")
        st.warning(
            f"봉 {result.get('candle_count', 0)}개 "
            f"({_fmt_ms(result['data_start'])} ~ {_fmt_ms(result['data_end'])})를 사용했지만, "
            "익절로 닫힌 바스켓이 없어 성과를 계산하지 못했습니다."
        )
    elif result and result.get("status") == "ok":
        progress_bar.progress(100, text="완료")
        st.divider()
        # ── 요약 메트릭 ────────────────────────────────────────────────────────
        st.subheader("📊 성과 요약")
        m1, m2, m3, m4, m5, m6 = st.columns(6)
        m1.metric("순 수익", f"{result.get('total_net_pnl', 0):+.2f} USDT")
        m2.metric("수익률", f"{result.get('roi_pct', 0):+.2f}%")
        m3.metric("MDD", f"-{result.get('mdd_pct', 0):.2f}%")
        m4.metric("샤프 비율", f"{result.get('sharpe_ratio', 0):.3f}")
        m5.metric("승률", f"{result.get('win_rate_pct', 0):.1f}%")
        m6.metric("바스켓 수", str(result.get("total_baskets", 0)))

        m7, m8, m9 = st.columns(3)
        m7.metric("Maker 비율", f"{result.get('maker_pct', 0):.1f}%")
        m8.metric("총 수수료", f"{result.get('total_fee', 0):.4f} USDT")
        m9.metric("수수료 절감 추정", f"{result.get('fee_saved_est', 0):.4f} USDT")

        # ── 누적 P&L 차트 ──────────────────────────────────────────────────────
        pnl_series = result.get("net_pnl_series", [])
        if pnl_series:
            cumulative = []
            cum = 0
            for p in pnl_series:
                cum += p
                cumulative.append(cum)

            fig = go.Figure()
            fig.add_trace(go.Scatter(
                y=cumulative, mode="lines", name="누적 순 P&L",
                line=dict(color="#00cc88", width=2),
                fill="tozeroy", fillcolor="rgba(0,204,136,0.1)",
            ))
            fig.update_layout(title="누적 순 손익 (USDT)", height=300,
                               xaxis_title="바스켓 #", yaxis_title="USDT")
            st.plotly_chart(fig, use_container_width=True)

        sweep_rows = result.get("sweep") or []
        if sweep_rows:
            st.subheader("간격 스윕 (인샘플)")
            st.caption(
                "같은 봉으로 비교한 결과입니다. 실전 설정(base_interval 0.06)을 덮어쓰지 않습니다. "
                "표에서 좋아 보이는 값을 자동으로 적용하지 않습니다."
            )
            st.dataframe(
                pd.DataFrame(sweep_rows).rename(columns={
                    "account_loss_pct": "계좌 %",
                    "price_pct": "가격 %",
                    "expand_ratio": "확대 배수",
                    "lot_multiplier": "랏 배수",
                    "net_pnl": "순손익",
                    "fees": "수수료",
                    "max_dd_pct": "MDD %",
                    "add_count": "추가 횟수",
                    "both_side_pct": "양쪽 보유 %",
                    "net_flipped": "순수량 전환",
                }),
                hide_index=True,
                use_container_width=True,
            )
