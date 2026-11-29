"""
Bitget API 키 ↔ 환경(실운영/데모) 일치 검사
오류 30017: Current environment does not match the API Key
"""
from __future__ import annotations


def is_env_mismatch_error(exc: BaseException | str) -> bool:
    msg = str(exc)
    return (
        "30017" in msg
        or "environment does not match" in msg.lower()
        or "exchange environment is incorrect" in msg.lower()
        or "40099" in msg
    )


def mismatch_help(demo: bool) -> str:
    mode = "데모" if demo else "실운영"
    if demo:
        return (
            f"[오류 30017] [{mode} 모드] API 키가 데모용이 아닙니다.\n"
            "Bitget 앱/웹에서 데모 모드로 전환 → API 관리 → "
            "Demo API Key 를 발급해 '데모 API' 슬롯에 등록하세요.\n"
            "(실운영 키 + 데모 모드 = 환경 불일치)"
        )
    return (
        f"[오류 30017] [{mode} 모드] API 키가 실운영용이 아닙니다.\n"
        "Bitget 실계정(데모 아님)에서 발급한 API Key 를 "
        "'실운영 API' 슬롯에 등록하세요.\n"
        "(데모 키 + 실운영 모드 = 환경 불일치)"
    )


def apply_demo_mode(exchange, demo: bool) -> None:
    """ccxt bitget 에 데모/실운영 헤더 적용"""
    if demo:
        exchange.set_sandbox_mode(True)
        # 일부 ccxt 버전 별칭
        if hasattr(exchange, "enable_demo_trading"):
            try:
                exchange.enable_demo_trading(True)
            except Exception:
                pass
    else:
        exchange.set_sandbox_mode(False)
        if hasattr(exchange, "enable_demo_trading"):
            try:
                exchange.enable_demo_trading(False)
            except Exception:
                pass
