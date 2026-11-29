"""
텔레그램 명령어 수신·응답 (Pull)
별도 asyncio Task로 polling — 주문 루프와 완전 분리
보안: 화이트리스트 chat_id 에서만 명령어 수락
"""
from __future__ import annotations

import asyncio
from typing import List

from notifier import message_formatter as fmt
from ui import state as shared
from logger import async_logger

_bot_token: str = ""
_allowed_chat_ids: List[str] = []
_rest = None          # BitgetRest 인스턴스 (balance 조회용)
_tag: str = ""        # 인스턴스 태그 (예: "🔴 실운영") — 응답 구분용


def configure(bot_token: str, allowed_chat_ids: List[str], rest=None,
              tag: str = "") -> None:
    global _bot_token, _allowed_chat_ids, _rest, _tag
    _bot_token = bot_token
    _allowed_chat_ids = [str(c) for c in allowed_chat_ids]
    _rest = rest
    _tag = tag


async def _reply(update, text: str) -> None:
    """응답 앞에 인스턴스 태그를 붙여 전송"""
    if _tag:
        text = f"[{_tag}]\n{text}"
    await update.message.reply_text(text)


async def polling_worker() -> None:
    """30초 long-polling으로 명령어 수신"""
    if not _bot_token:
        return

    try:
        from telegram import Update
        from telegram.ext import Application, CommandHandler, ContextTypes
    except ImportError:
        async_logger.warning("python-telegram-bot 미설치", "TelegramBot")
        return

    app = Application.builder().token(_bot_token).build()

    # ── 명령어 핸들러 ─────────────────────────────────────────────────────────

    def _check_auth(update: Update) -> bool:
        chat_id = str(update.effective_chat.id)
        return chat_id in _allowed_chat_ids

    async def cmd_position(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        if not _check_auth(update):
            return
        st = shared.get_state()
        await _reply(update, fmt.fmt_position(st))

    async def cmd_basket(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        if not _check_auth(update):
            return
        st = shared.get_state()
        entries = st.long_entries + st.short_entries
        tp_pct = st.basket_tp_pct * 100
        pnl_pct = st.basket_pnl_pct * 100
        remaining = tp_pct - pnl_pct
        text = (
            f"🧺 [{st.symbol}] 바스켓 현황\n"
            f"{'━'*22}\n"
            f"롱 진입: {st.long_entries}회 / 숏 진입: {st.short_entries}회\n"
            f"합산 P&L: {st.basket_pnl:+.4f} USDT ({pnl_pct:+.2f}%)\n"
            f"익절 목표까지: +{remaining:.2f}% 남음"
        )
        await _reply(update, text)

    async def cmd_balance(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        if not _check_auth(update):
            return
        if _rest:
            try:
                bal = await _rest.fetch_balance()
                text = fmt.fmt_balance(bal["free"], bal["total"], 0.0)
            except Exception as e:
                text = f"잔고 조회 실패: {e}"
        else:
            st = shared.get_state()
            text = fmt.fmt_balance(st.available_usdt, st.total_equity,
                                   st.total_margin_used)
        await _reply(update, text)

    async def cmd_status(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        if not _check_auth(update):
            return
        st = shared.get_state()
        await _reply(update, fmt.fmt_status(st))

    async def cmd_pnl(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        if not _check_auth(update):
            return
        st = shared.get_state()
        await _reply(update, fmt.fmt_pnl(st))

    async def cmd_stop(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        if not _check_auth(update):
            return
        await _reply(update, 
            "⚠️ 봇을 일시 정지하려면 /stop confirm 을 입력하세요.\n"
            "기존 포지션은 유지됩니다."
        )
        # 다음 메시지로 confirm 처리
        ctx.user_data["pending_stop"] = True

    async def cmd_stop_confirm(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        if not _check_auth(update):
            return
        shared.update_state(cmd_pause=True)
        await _reply(update, "🟡 봇 일시 정지 명령 전송됨. /resume 으로 재개.")

    async def cmd_resume(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        if not _check_auth(update):
            return
        shared.update_state(cmd_resume=True)
        await _reply(update, "🟢 봇 재개 명령 전송됨.")

    async def cmd_close(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        if not _check_auth(update):
            return
        args = ctx.args or []
        if "confirm" in args:
            shared.update_state(cmd_close_all=True, cmd_close_all_confirmed=True)
            await _reply(update, "🚨 전체 포지션 청산 명령 전송됨.")
        else:
            await _reply(update, 
                "⚠️ 전체 포지션을 청산합니다.\n"
                "확인하려면: /close confirm"
            )

    async def cmd_help(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        if not _check_auth(update):
            return
        text = (
            "📋 명령어 목록\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "/position — 포지션 상세\n"
            "/basket   — 바스켓 현황\n"
            "/balance  — 계좌 잔고\n"
            "/status   — 봇 운영 상태\n"
            "/pnl      — 오늘 손익\n"
            "/stop     — 봇 일시 정지\n"
            "/resume   — 봇 재개\n"
            "/close    — 전체 포지션 청산\n"
            "/help     — 이 메시지"
        )
        await _reply(update, text)

    # ── 등록 ──────────────────────────────────────────────────────────────────
    app.add_handler(CommandHandler("position", cmd_position))
    app.add_handler(CommandHandler("basket", cmd_basket))
    app.add_handler(CommandHandler("balance", cmd_balance))
    app.add_handler(CommandHandler("status", cmd_status))
    app.add_handler(CommandHandler("pnl", cmd_pnl))
    app.add_handler(CommandHandler("stop", cmd_stop))
    app.add_handler(CommandHandler("resume", cmd_resume))
    app.add_handler(CommandHandler("close", cmd_close))
    app.add_handler(CommandHandler("help", cmd_help))

    async_logger.info("텔레그램 봇 polling 시작", "TelegramBot")
    await app.initialize()
    await app.start()
    await app.updater.start_polling(timeout=30)

    try:
        while True:
            await asyncio.sleep(1)
    finally:
        await app.updater.stop()
        await app.stop()
        await app.shutdown()
