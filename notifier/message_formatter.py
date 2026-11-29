"""
텔레그램 메시지 포맷 템플릿
"""
from __future__ import annotations

from typing import Dict, Any, Optional


def fmt_entry(order: Dict, state: Any) -> str:
    side = order.get("hold_side", "?").upper()
    icon = "📈" if side == "LONG" else "📉"
    entries = state.long_entries if side == "LONG" else state.short_entries
    max_e = 99
    avg = state.long_avg_price if side == "LONG" else state.short_avg_price
    upnl = state.long_unrealized_pnl if side == "LONG" else state.short_unrealized_pnl
    upnl_pct = (upnl / (state.long_margin or 1)) * 100 if side == "LONG" else \
               (upnl / (state.short_margin or 1)) * 100
    paper_tag = " [모의]" if state.paper_mode else ""

    return (
        f"{icon} [{state.symbol}] {side} 추가 진입 #{entries}{paper_tag}\n"
        f"{'━'*20}\n"
        f"진입가: ${order.get('avg_price', order.get('price', 0)):.4f}\n"
        f"랏: {order.get('qty', 0):.4f}\n"
        f"{'━'*20}\n"
        f"{side} 바스켓: {entries}회 / {max_e}회\n"
        f"평균 진입가: ${avg:.4f}\n"
        f"미실현 P&L: {upnl:+.2f} USDT ({upnl_pct:+.1f}%)\n"
        f"{'━'*20}\n"
        f"바스켓 합산: {state.basket_pnl:+.2f} USDT ({state.basket_pnl_pct*100:+.2f}%)\n"
        f"마진 손실률: {state.margin_loss_pct*100:.1f}% / "
        f"{getattr(state, '_max_loss_pct', 30):.0f}%"
    )


def fmt_basket_close(result: str, state: Any, basket: Any) -> str:
    icon = "✅" if result == "tp" else "🚨" if result == "sl" else "🔄"
    label = {"tp": "익절", "sl": "손절", "manual": "수동 청산"}.get(result, result)
    paper_tag = " [모의]" if state.paper_mode else ""

    net_pnl = basket.net_pnl if basket else 0.0
    fee = basket.total_fee if basket else 0.0
    maker_r = basket.maker_ratio * 100 if basket else 0.0
    l_e = basket.long_entries if basket else 0
    s_e = basket.short_entries if basket else 0

    return (
        f"{icon} [{state.symbol}] 바스켓 {label} 완료{paper_tag}\n"
        f"{'━'*20}\n"
        f"순 손익: {net_pnl:+.4f} USDT\n"
        f"총 수수료: {fee:.4f} USDT (Maker {maker_r:.0f}%)\n"
        f"체결: 롱 {l_e}회 / 숏 {s_e}회"
    )


def fmt_position(state: Any) -> str:
    paper_tag = " [모의]" if state.paper_mode else ""
    return (
        f"📌 [{state.symbol}] 포지션 현황{paper_tag}\n"
        f"{'━'*22}\n"
        f"🟢 롱  수량: {state.long_qty:.4f}\n"
        f"   평균가: ${state.long_avg_price:.4f}\n"
        f"   청산가: ${state.long_liq_price:.4f}\n"
        f"   미실현: {state.long_unrealized_pnl:+.2f} USDT\n"
        f"\n"
        f"🔴 숏  수량: {state.short_qty:.4f}\n"
        f"   평균가: ${state.short_avg_price:.4f}\n"
        f"   청산가: ${state.short_liq_price:.4f}\n"
        f"   미실현: {state.short_unrealized_pnl:+.2f} USDT\n"
        f"{'━'*22}\n"
        f"바스켓 합산: {state.basket_pnl:+.2f} ({state.basket_pnl_pct*100:+.2f}%)\n"
        f"마진 손실률: {state.margin_loss_pct*100:.1f}%"
    )


def fmt_status(state: Any) -> str:
    status = "🟢 실행 중" if state.is_running and not state.is_paused else \
             "🟡 일시 정지" if state.is_paused else "🔴 중지"
    paper_tag = " [모의매매]" if state.paper_mode else " [실거래]"
    return (
        f"🤖 봇 상태{paper_tag}\n"
        f"{'━'*22}\n"
        f"상태: {status}\n"
        f"종목: {state.symbol}\n"
        f"현재가: ${state.last_price:.4f}\n"
        f"오늘 체결: {state.today_trades}회\n"
        f"오늘 방향전환: {state.today_reversals}회\n"
        f"Maker 비율: {state.today_maker_count}/"
        f"{state.today_maker_count+state.today_taker_count}"
    )


def fmt_pnl(state: Any) -> str:
    net = state.today_net_pnl
    return (
        f"📊 오늘 손익\n"
        f"{'━'*22}\n"
        f"실현 손익: {state.today_realized_pnl:+.4f} USDT\n"
        f"수수료: -{state.today_fee:.4f} USDT\n"
        f"순 손익: {net:+.4f} USDT\n"
        f"미실현: {state.basket_pnl:+.4f} USDT"
    )


def fmt_balance(available: float, total: float, margin_used: float) -> str:
    return (
        f"💰 계좌 잔고\n"
        f"{'━'*22}\n"
        f"가용: {available:.2f} USDT\n"
        f"총 자산: {total:.2f} USDT\n"
        f"마진 사용: {margin_used:.2f} USDT"
    )


def fmt_warning(message: str) -> str:
    return f"⚠️ 경고\n{'━'*22}\n{message}"


def fmt_error(message: str) -> str:
    return f"🚨 오류\n{'━'*22}\n{message}"
