"""
Bitget 마켓 목록 조회·검색
공개 API(load_markets) — API 키 없이 가능
"""
from __future__ import annotations

from typing import Dict, Any, List, Optional


def _sync_load_markets(demo: bool = False) -> Dict[str, Any]:
    import ccxt
    ex = ccxt.bitget({
        "options": {
            "defaultType": "swap",
            "defaultSubType": "linear",
        },
    })
    from utils.bitget_env_check import apply_demo_mode
    apply_demo_mode(ex, demo)
    try:
        return ex.load_markets()
    finally:
        try:
            ex.close()
        except Exception:
            pass


def load_usdt_swap_markets(demo: bool = False) -> List[Dict[str, str]]:
    """
    USDT 무기한 선물 목록 반환.
    demo=True 이면 데모 환경 마켓, False 이면 실운영 마켓.
    """
    markets = _sync_load_markets(demo)
    rows: List[Dict[str, str]] = []
    for sym, m in markets.items():
        if not m.get("active", True):
            continue
        if m.get("swap") or m.get("type") == "swap":
            if (m.get("quote") or "").upper() != "USDT" and ":USDT" not in sym:
                continue
            rows.append({
                "symbol": sym,
                "base": str(m.get("base") or ""),
                "quote": str(m.get("quote") or "USDT"),
                "id": str(m.get("id") or ""),
                "type": "futures",
            })
    rows.sort(key=lambda r: r["base"])
    return rows


def search_markets(
    query: str,
    instrument_type: str = "futures",
    demo: bool = False,
    limit: int = 30,
    markets_cache: Optional[List[Dict[str, str]]] = None,
) -> List[Dict[str, str]]:
    """검색어 2자 이상일 때 관련 심볼 리스트."""
    q = (query or "").strip().upper()
    if len(q) < 2:
        return []

    if markets_cache is None:
        markets_cache = load_usdt_swap_markets(demo)

    hits: List[Dict[str, str]] = []
    for m in markets_cache:
        blob = f"{m['symbol']} {m['base']} {m['id']}".upper()
        if q in blob:
            hits.append(m)
        if len(hits) >= limit:
            break
    return hits
