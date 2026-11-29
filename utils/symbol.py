"""
종목 심볼 정규화
사용자 입력(TQQQ, BTC) → ccxt 통일 심볼(TQQQ/USDT:USDT, BTC/USDT:USDT)
"""
from __future__ import annotations


def to_ccxt_symbol(symbol: str) -> str:
    """
    Bitget USDT 무기한(ccxt) 심볼로 변환.

    예:
      TQQQ          → TQQQ/USDT:USDT
      TQQQUSDT      → TQQQ/USDT:USDT
      TQQQ/USDT     → TQQQ/USDT:USDT
      TQQQ/USDT:USDT→ TQQQ/USDT:USDT (그대로)
      BTC/USDT:USDT → BTC/USDT:USDT
    """
    s = (symbol or "").strip().upper().replace(" ", "")
    if not s:
        raise ValueError("종목 심볼이 비어 있습니다.")

    # 이미 ccxt swap 형식
    if ":USDT" in s or ":USD" in s:
        return s

    # BASE/USDT → BASE/USDT:USDT
    if "/" in s:
        base, quote = s.split("/", 1)
        quote = quote.split(":")[0]
        return f"{base}/{quote}:{quote}"

    # BASEUSDT → BASE/USDT:USDT
    for quote in ("USDT", "USDC", "USD"):
        if s.endswith(quote) and len(s) > len(quote):
            base = s[: -len(quote)]
            return f"{base}/{quote}:{quote}"

    # BASE only → BASE/USDT:USDT
    return f"{s}/USDT:USDT"


def to_display_symbol(symbol: str) -> str:
    """UI/로그용 짧은 종목명 (TQQQ/USDT:USDT → TQQQ)"""
    s = (symbol or "").strip().upper()
    if not s:
        return s
    if "/" in s:
        return s.split("/", 1)[0]
    for quote in ("USDT", "USDC", "USD"):
        if s.endswith(quote) and len(s) > len(quote):
            return s[: -len(quote)]
    return s
