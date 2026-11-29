"""
ccxt 주문 구조 → 봇 내부 주문 dict 정규화 (REST·WebSocket 공통)

체결 수량·평균가·수수료는 모두 거래소가 알려준 값만 사용한다.
(추정·가상 계산 없음 — 값이 없으면 0 으로 두고 호출 측이 REST 로 재조회한다)
"""
from __future__ import annotations

import time
from typing import Any, Dict, Optional, Tuple

# 봇 내부 주문 상태: new(대기) / partially_filled / filled(전량 체결) / cancelled / rejected / expired
# (ccxt 는 전량 체결을 'closed' 라고 부르는데, 포지션 청산으로 오해돼 'filled' 로 바꿔 쓴다)
TERMINAL_STATUSES = ("filled", "cancelled", "rejected", "expired",
                     "closed", "canceled")      # 뒤 둘은 변환 전 ccxt 값/예전 DB 호환
BOT_CLIENT_PREFIX = "tb_"


def normalize_status(raw: Any, filled: float = 0.0, amount: float = 0.0) -> str:
    """ccxt 주문 상태 → 봇 상태."""
    s = str(raw or "").lower()
    if s == "closed":
        return "filled"
    if s in ("canceled", "cancelled"):
        return "cancelled"
    if s == "open":
        return "partially_filled" if filled > 0 and (amount <= 0 or filled < amount) else "new"
    return s


def _num(v: Any) -> float:
    try:
        return float(v) if v not in (None, "") else 0.0
    except (TypeError, ValueError):
        return 0.0


def extract_fee(o: Dict[str, Any]) -> Tuple[float, str]:
    """주문에 실린 수수료(양수)와 통화. 없으면 (0.0, 'USDT')."""
    fee = o.get("fee")
    if isinstance(fee, dict) and fee.get("cost") not in (None, ""):
        return abs(_num(fee.get("cost"))), str(fee.get("currency") or "USDT")
    fees = o.get("fees")
    if isinstance(fees, list) and fees:
        total = sum(abs(_num(f.get("cost"))) for f in fees if isinstance(f, dict))
        if total:
            cur = next((f.get("currency") for f in fees if isinstance(f, dict) and f.get("currency")), "USDT")
            return total, str(cur)
    info = o.get("info") or {}
    detail = info.get("feeDetail")
    if isinstance(detail, list):
        total = sum(abs(_num(d.get("fee"))) for d in detail if isinstance(d, dict))
        if total:
            return total, "USDT"
    raw = info.get("fee")
    if raw not in (None, ""):
        return abs(_num(raw)), "USDT"
    return 0.0, "USDT"


def derive_sides(o: Dict[str, Any], hold_side: str = "", trade_side: str = "") -> Tuple[str, str]:
    """헤지 모드 포지션 방향(long/short)과 open/close."""
    info = o.get("info") or {}
    hold = hold_side or str(info.get("posSide") or info.get("holdSide") or "").lower()
    if hold not in ("long", "short"):
        hold = ""
    if trade_side in ("open", "close"):
        trade = trade_side
    else:
        raw_trade = str(info.get("tradeSide") or "").lower()
        if raw_trade in ("open", "close"):
            trade = raw_trade
        else:
            trade = "close" if o.get("reduceOnly") else "open"
    return hold, trade


def normalize_order(o: Dict[str, Any], hold_side: str = "", trade_side: str = "") -> Dict[str, Any]:
    """ccxt order → 내부 dict. hold_side/trade_side 를 알고 있으면 넘겨서 우선 사용."""
    hold, trade = derive_sides(o, hold_side, trade_side)
    fee, fee_coin = extract_fee(o)
    tif = str(o.get("timeInForce") or "").lower()
    order_type = str(o.get("type") or "")
    post_only = bool(o.get("postOnly")) or tif in ("po", "post_only")
    now = int(time.time() * 1000)
    return {
        "order_id": str(o.get("id") or ""),
        "client_oid": str(o.get("clientOrderId") or ""),
        "symbol": str(o.get("symbol") or ""),
        "side": str(o.get("side") or ""),
        "hold_side": hold,
        "trade_side": trade,
        "order_type": order_type,
        "tif": "post_only" if post_only else (tif or "gtc"),
        "is_maker": bool(post_only and order_type == "limit"),
        "price": _num(o.get("price")),
        "qty": _num(o.get("amount")),
        "avg_price": _num(o.get("average")),
        "cum_exec_qty": _num(o.get("filled")),
        "status": normalize_status(o.get("status"), _num(o.get("filled")), _num(o.get("amount"))),
        "fee": fee,
        "fee_coin": fee_coin,
        "paper_mode": False,
        "created_at": int(o.get("timestamp") or now),
        "updated_at": int(o.get("lastUpdateTimestamp") or o.get("timestamp") or now),
    }


def is_terminal(order: Dict[str, Any]) -> bool:
    return str(order.get("status") or "").lower() in TERMINAL_STATUSES


def has_fill(order: Dict[str, Any]) -> bool:
    return _num(order.get("cum_exec_qty")) > 0


def is_bot_order(order: Dict[str, Any], known_ids: Optional[set] = None) -> bool:
    """이 봇이 낸 주문인지 (clientOid 접두사 또는 보유 중인 order_id)."""
    if known_ids and str(order.get("order_id") or "") in known_ids:
        return True
    return str(order.get("client_oid") or "").startswith(BOT_CLIENT_PREFIX)
