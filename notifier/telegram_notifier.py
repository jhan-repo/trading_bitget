"""
텔레그램 알림 발송 (Push)
Queue.put_nowait() — 주문 로직에 영향 없음
"""
from __future__ import annotations

import asyncio
from typing import Any, Optional, Dict

from notifier import message_formatter as fmt

_queue: Optional[asyncio.Queue] = None
_bot_token: str = ""
_chat_ids: list = []
_enabled: bool = False
_notify_level: str = "all"   # all / major / error
_tag: str = ""               # 인스턴스 태그 (예: "🔴 실운영") — 같은 채팅으로 올 때 구분용

_LEVEL_RANK = {"all": 0, "major": 1, "error": 2}
_MSG_LEVELS: Dict[str, str] = {
    "entry": "all",
    "basket_close": "major",
    "warning": "error",
    "error": "error",
    "status": "all",
}


def configure(bot_token: str, chat_ids: list,
              enabled: bool = True, notify_level: str = "all",
              tag: str = "") -> None:
    global _bot_token, _chat_ids, _enabled, _notify_level, _queue, _tag
    _bot_token = bot_token
    _chat_ids = chat_ids if isinstance(chat_ids, list) else [str(chat_ids)]
    _enabled = enabled
    _notify_level = notify_level
    _tag = tag
    if _queue is None:
        _queue = asyncio.Queue(maxsize=100)


def _should_send(msg_type: str) -> bool:
    if not _enabled or not _bot_token:
        return False
    msg_rank = _LEVEL_RANK.get(_MSG_LEVELS.get(msg_type, "all"), 0)
    cfg_rank = _LEVEL_RANK.get(_notify_level, 0)
    return msg_rank >= cfg_rank


def _enqueue(text: str) -> None:
    if _queue is None:
        return
    if _tag:
        text = f"<b>[{_tag}]</b>\n{text}"
    try:
        _queue.put_nowait(text)
    except asyncio.QueueFull:
        pass  # 큐 가득 차도 주문에 영향 없음


def notify_entry(order: Dict, state: Any) -> None:
    if _should_send("entry"):
        _enqueue(fmt.fmt_entry(order, state))


def notify_basket_close(result: str, state: Any, basket: Any) -> None:
    if _should_send("basket_close"):
        _enqueue(fmt.fmt_basket_close(result, state, basket))


def notify_warning(message: str) -> None:
    if _should_send("warning"):
        _enqueue(fmt.fmt_warning(message))


def notify_error(message: str) -> None:
    if _should_send("error"):
        _enqueue(fmt.fmt_error(message))


async def worker() -> None:
    """별도 asyncio Task로 실행 — 주문 루프와 완전 분리"""
    if not _bot_token:
        return

    try:
        from telegram import Bot
        from telegram.error import TelegramError
    except ImportError:
        return

    bot = Bot(token=_bot_token)
    MAX_RETRY = 3

    while True:
        if _queue is None:
            await asyncio.sleep(1)
            continue
        try:
            text = await asyncio.wait_for(_queue.get(), timeout=1.0)
        except asyncio.TimeoutError:
            continue

        for chat_id in _chat_ids:
            for attempt in range(MAX_RETRY):
                try:
                    await bot.send_message(
                        chat_id=chat_id, text=text,
                        parse_mode="HTML"
                    )
                    break
                except Exception:
                    if attempt == MAX_RETRY - 1:
                        from logger import async_logger
                        async_logger.error(
                            f"텔레그램 발송 실패 (chat={chat_id})", "Telegram"
                        )
                    await asyncio.sleep(2 ** attempt)

        _queue.task_done()
