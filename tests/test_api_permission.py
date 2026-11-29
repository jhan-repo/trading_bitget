"""API 키 권한(읽기/쓰기) 판정."""
from utils.api_permission import (
    LEVEL_READ,
    LEVEL_UNKNOWN,
    LEVEL_WRITE,
    classify_authorities,
    normalize_authorities,
)


def test_contract_order_write_is_write() -> None:
    assert classify_authorities(["cpow", "coow"]) == LEVEL_WRITE


def test_contract_read_only_is_read() -> None:
    assert classify_authorities(["cpor", "coor"]) == LEVEL_READ


def test_legacy_words() -> None:
    assert classify_authorities(["trade", "readonly"]) == LEVEL_WRITE
    assert classify_authorities(["readonly"]) == LEVEL_READ


def test_spot_only_write_cannot_trade_futures() -> None:
    assert classify_authorities(["stow", "stor"]) == LEVEL_READ


def test_empty_is_unknown() -> None:
    assert classify_authorities([]) == LEVEL_UNKNOWN
    assert classify_authorities(None) == LEVEL_UNKNOWN


def test_normalize_is_case_insensitive_and_sorted() -> None:
    assert normalize_authorities(["COOW", " cpor ", "coow", ""]) == ["coow", "cpor"]
