"""ccxt 주문 → 내부 주문 dict 정규화 (거래소 값만 사용)."""
from core.exchange.order_norm import (
    extract_fee,
    has_fill,
    is_bot_order,
    is_terminal,
    normalize_order,
)


def _ccxt_order(**kw):
    base = {
        "id": "111",
        "clientOrderId": "tb_abc",
        "symbol": "BTC/USDT:USDT",
        "type": "market",
        "side": "buy",
        "price": None,
        "amount": 0.01,
        "average": 59676.9,
        "filled": 0.01,
        "status": "closed",
        "fee": {"cost": 0.358, "currency": "USDT"},
        "reduceOnly": False,
        "info": {"posSide": "long", "tradeSide": "open"},
    }
    base.update(kw)
    return base


def test_filled_market_open_long() -> None:
    o = normalize_order(_ccxt_order())
    assert o["hold_side"] == "long" and o["trade_side"] == "open"
    assert o["cum_exec_qty"] == 0.01 and o["avg_price"] == 59676.9
    assert o["fee"] == 0.358 and o["is_maker"] is False
    assert is_terminal(o) and has_fill(o)


def test_close_detected_from_reduce_only_and_pos_side() -> None:
    o = normalize_order(_ccxt_order(side="sell", reduceOnly=True, info={"posSide": "long"}))
    assert o["hold_side"] == "long" and o["trade_side"] == "close"


def test_caller_supplied_sides_win() -> None:
    o = normalize_order(_ccxt_order(info={}), hold_side="short", trade_side="close")
    assert o["hold_side"] == "short" and o["trade_side"] == "close"


def test_unfilled_open_limit_is_not_a_fill() -> None:
    o = normalize_order(_ccxt_order(
        type="limit", status="open", filled=0, average=None, fee=None,
        postOnly=True, timeInForce="PO",
    ))
    assert not is_terminal(o) and not has_fill(o)
    assert o["is_maker"] is True and o["tif"] == "post_only"
    assert o["cum_exec_qty"] == 0.0   # 주문 수량으로 대체하지 않는다


def test_fee_is_positive_and_falls_back_to_info() -> None:
    assert extract_fee({"fee": {"cost": -0.5, "currency": "USDT"}}) == (0.5, "USDT")
    detail_fee = extract_fee({"info": {"feeDetail": [{"fee": "-0.2"}, {"fee": "-0.1"}]}})[0]
    assert abs(detail_fee - 0.3) < 1e-12
    assert extract_fee({"info": {"fee": "-0.07"}})[0] == 0.07
    assert extract_fee({})[0] == 0.0


def test_bot_order_filter() -> None:
    mine = normalize_order(_ccxt_order())
    manual = normalize_order(_ccxt_order(id="999", clientOrderId="manual1"))
    assert is_bot_order(mine)
    assert not is_bot_order(manual)
    assert is_bot_order(manual, known_ids={"999"})


def test_status_is_normalized_to_bot_terms() -> None:
    """ccxt 'closed'(전량 체결)는 포지션 청산으로 오해되므로 'filled' 로 바꾼다."""
    from core.exchange.order_norm import is_terminal, normalize_status
    assert normalize_status("closed", 0.01, 0.01) == "filled"
    assert normalize_status("open", 0.0, 0.01) == "new"
    assert normalize_status("open", 0.004, 0.01) == "partially_filled"
    assert normalize_status("canceled", 0.0, 0.01) == "cancelled"
    assert normalize_status("rejected") == "rejected"
    for st in ("filled", "cancelled", "rejected", "expired", "closed", "canceled"):
        assert is_terminal({"status": st})
    assert not is_terminal({"status": "new"}) and not is_terminal({"status": "partially_filled"})
