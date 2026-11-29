"""
Bitget API 키 권한(읽기 전용 / 쓰기) 판정

`GET /api/v2/spot/account/info` 의 `authorities` 코드 규칙
  - 4글자 코드, 마지막 글자 r = 읽기(read), w = 읽기/쓰기(read/write)
  - coor / coow : 선물 주문(contract order) 읽기 / 읽기·쓰기
  - cpor / cpow : 선물 포지션(contract position) 읽기 / 읽기·쓰기
  - stor / stow : 현물 주문, wtor / wtow : 지갑 이체 ...
  - 구버전 응답은 "readonly", "trade" 같은 단어를 쓴다

이 봇이 선물 주문을 내려면 선물 주문 쓰기(coow) 권한이 필요하다.
"""
from __future__ import annotations

from typing import Iterable, List

LEVEL_WRITE = "write"        # 주문 가능
LEVEL_READ = "read"          # 조회만 가능 (주문 불가)
LEVEL_UNKNOWN = "unknown"    # 판정 불가

_WRITE_CODES = {"coow", "trade", "contract_trade"}
_READ_CODES = {"coor", "cpor", "cpow", "readonly"}

LEVEL_LABEL = {
    LEVEL_WRITE: "쓰기(주문 가능)",
    LEVEL_READ: "읽기 전용(주문 불가)",
    LEVEL_UNKNOWN: "확인 불가",
}


def normalize_authorities(authorities: Iterable[object] | None) -> List[str]:
    return sorted({str(a).strip().lower() for a in (authorities or []) if str(a).strip()})


def classify_authorities(authorities: Iterable[object] | None) -> str:
    """authorities 코드 목록 → write / read / unknown"""
    codes = set(normalize_authorities(authorities))
    if not codes:
        return LEVEL_UNKNOWN
    if codes & _WRITE_CODES:
        return LEVEL_WRITE
    # 선물 주문 쓰기 권한이 없으면(읽기만 있거나 현물 권한만 있는 키) 주문 불가
    return LEVEL_READ


def permission_help(level: str, demo: bool) -> str:
    slot = "데모 API" if demo else "실운영 API"
    if level == LEVEL_READ:
        return (
            f"[{slot}] 이 API 키는 읽기 전용(또는 선물 주문 쓰기 권한 없음)입니다.\n"
            "Bitget → API 관리에서 '선물(Contract) 주문: 읽기/쓰기' 권한을 켠 키를 새로 발급해 "
            f"'{slot}' 슬롯에 다시 등록하세요."
        )
    if level == LEVEL_UNKNOWN:
        return (
            f"[{slot}] API 키 권한을 확인하지 못했습니다. "
            "주문 시 권한 오류(40014)가 나면 선물 주문 쓰기 권한을 확인하세요."
        )
    return f"[{slot}] 선물 주문 쓰기 권한 확인됨"
