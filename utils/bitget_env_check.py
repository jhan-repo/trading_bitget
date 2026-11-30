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


def is_timestamp_error(exc: BaseException | str) -> bool:
    """요청 시각이 거래소 허용 범위(약 30초) 밖일 때. 계정 유형과 무관하다."""
    msg = str(exc)
    low = msg.lower()
    return (
        "40008" in msg
        or "40004" in msg
        or "40005" in msg
        or "timestamp expired" in low
        or "invalid access_timestamp" in low
    )


def timestamp_help(diff_ms: int, exc: BaseException | str) -> str:
    seconds = abs(diff_ms) / 1000.0
    if diff_ms > 0:
        skew = f"PC 시계가 거래소보다 약 {seconds:.1f}초 빠릅니다."
    elif diff_ms < 0:
        skew = f"PC 시계가 거래소보다 약 {seconds:.1f}초 느립니다."
    else:
        skew = "PC 시계와 거래소 시각 차이를 확인하지 못했습니다."
    return (
        "Bitget 이 요청 시각을 거절했습니다(40008 Request timestamp expired). "
        f"{skew} Windows 설정 → 시간 및 언어 → 날짜 및 시간에서 '지금 동기화'를 실행한 뒤 "
        "엔진을 다시 시작하세요. "
        f"(조회 오류: {exc})"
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
