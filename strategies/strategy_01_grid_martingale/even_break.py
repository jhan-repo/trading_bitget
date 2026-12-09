"""
수수료·펀딩비를 포함한 본전가와, 상승분 비율로 따라가는 스탑.

롱 60000, 고점 62000, 잠금 75%이면 스탑은 61500.
고점이 갱신되면 스탑만 유리한 쪽으로 다시 계산하고, 그 가격에 닿으면 청산한다.
본전을 한 번이라도 넘겼으면 스탑은 본전 또는 그보다 이익인 쪽에만 둔다.
잠금이 본전보다 이익이면 본전으로 느슨하게 내리지 않는다.
"""
from __future__ import annotations


def avg_exit_price(side: str, avg_price: float, profit_pct: float) -> float:
    """평균가에서 profit_pct 만큼 이익인 청산가.

    첫 자동진입이든 그 뒤 추가진입이든, 그 시점의 평균가를 쓴다.
    롱은 평균보다 위, 숏은 평균보다 아래. 비율이 0 이하면 이 청산은 없다.
    """
    if side not in ("long", "short") or avg_price <= 0 or profit_pct <= 0:
        return 0.0
    if side == "long":
        return avg_price * (1.0 + profit_pct)
    return avg_price * (1.0 - profit_pct)


def price_reached_avg_exit(side: str, price: float, exit_price: float) -> bool:
    """현재가가 평균 청산가에 닿았거나 그 이익 쪽인지."""
    if side not in ("long", "short") or price <= 0 or exit_price <= 0:
        return False
    if side == "long":
        return price >= exit_price
    return price <= exit_price


def net_target_price(
    side: str,
    avg_price: float,
    qty: float,
    open_fee: float,
    funding_cost: float,
    close_fee_rate: float,
    target_usdt: float,
) -> float:
    """지금 수량을 테이커로 닫았을 때 순익이 target_usdt 가 되는 가격.

    open_fee·funding_cost 는 이미 낸 비용(이 수량에 해당하는 몫).
    close_fee_rate 는 앞으로 낼 청산 수수료(테이커). target 0 이면 순 본전이다.
    """
    if qty <= 0 or avg_price <= 0 or side not in ("long", "short"):
        return 0.0
    sunk = open_fee + funding_cost
    rate = close_fee_rate if close_fee_rate > 0 else 0.0
    target = target_usdt if target_usdt > 0 else 0.0
    if side == "long":
        denom = qty * (1.0 - rate)
        if denom <= 0:
            return 0.0
        return (avg_price * qty + sunk + target) / denom
    denom = qty * (1.0 + rate)
    if denom <= 0:
        return 0.0
    return (avg_price * qty - sunk - target) / denom


def even_break_price(
    side: str,
    avg_price: float,
    qty: float,
    open_fee: float,
    funding_cost: float,
    close_fee_rate: float,
) -> float:
    """청산 수수료까지 내면 순손익이 0이 되는 가격.

    funding_cost 는 그 방향이 이미 낸 펀딩(수령이면 음수).
    """
    return net_target_price(
        side, avg_price, qty, open_fee, funding_cost, close_fee_rate, 0.0,
    )


def clamp_profit_floor(side: str, price: float, even_break: float) -> float:
    """스탑·익절 가격을 수수료 뺀 순 본전보다 손실 쪽으로 두지 않는다.

    롱은 본전 이상, 숏은 본전 이하가 이익 쪽이다.
    """
    if side not in ("long", "short"):
        return price
    if price <= 0:
        return even_break if even_break > 0 else 0.0
    if even_break <= 0:
        return price
    if side == "long":
        return max(price, even_break)
    return min(price, even_break)


def net_if_close(
    side: str,
    price: float,
    avg_price: float,
    qty: float,
    open_fee: float,
    funding_cost: float,
    close_fee_rate: float,
) -> float:
    """지금 가격에 시장가로 닫았을 때의 순손익."""
    if qty <= 0 or price <= 0 or avg_price <= 0:
        return 0.0
    close_fee = price * qty * (close_fee_rate if close_fee_rate > 0 else 0.0)
    sunk = open_fee + funding_cost
    if side == "long":
        return (price - avg_price) * qty - close_fee - sunk
    if side == "short":
        return (avg_price - price) * qty - close_fee - sunk
    return 0.0


def close_pnl_margin(notional: float) -> float:
    """시장가 청산에 남겨 두는 손익 마진(USDT).

    데모에서 조건가보다 약 0.15% 나쁘게 체결되면 장부 손익이 0 아래로 내려갔다.
    명목의 0.40% 를 미리 두면, 그 정도 미끄러져도 체결 손익은 0 이상이다.
    """
    return max(0.05, abs(float(notional)) * 0.004)


def slice_close_net(
    side: str,
    price: float,
    avg_price: float,
    full_qty: float,
    cut_qty: float,
    open_fee: float,
    funding_cost: float,
    close_fee_rate: float,
) -> float:
    """전량 수수료·펀딩을 청산 수량 비율로 나눈 순손익."""
    if full_qty <= 0 or cut_qty <= 0:
        return 0.0
    share = min(1.0, cut_qty / full_qty)
    return net_if_close(
        side, price, avg_price, cut_qty,
        open_fee * share, funding_cost * share, close_fee_rate,
    )


def trail_armed(move_pct: float, activate_pct: float, stored_stop: float) -> bool:
    """따라가는 스탑을 가동해도 되는지.

    평균가 대비 유리한 움직임이 activate_pct 이상이면 가동한다. 한 번 가동된 스탑
    (stored_stop > 0)은 움직임이 줄어도 계속 유지한다. activate_pct 가 0 이하이면
    언제나 가동(기존 동작).
    진입 직후 수수료 정도의 작은 등락에 바로 청산되는 것을 막는 장치다.
    """
    if stored_stop > 0:
        return True
    if activate_pct <= 0:
        return True
    return move_pct >= activate_pct


def lock_ratio_for_move(
    move_pct: float,
    large_profit_pct: float,
    keep_large: float = 0.75,
    keep_small: float = 2.0 / 3.0,
) -> float:
    """평균가 대비 유리한 움직임이 기준 이상이면 큰 수익 잠금 비율."""
    if move_pct >= large_profit_pct:
        return keep_large
    return keep_small


def extreme_cleared_even_break(side: str, peak: float, even_break: float) -> bool:
    """유리한 극값이 수수료 포함 본전을 넘겼는지.

    롱은 고점이 본전보다 위, 숏은 저점이 본전보다 아래일 때다.
    """
    if side not in ("long", "short") or even_break <= 0 or peak <= 0:
        return False
    if side == "long":
        return peak > even_break
    return peak < even_break


def protects_even_break(side: str, stop: float, even_break: float) -> bool:
    """스탑이 본전 또는 그 이익 쪽인지. 본전이 없으면 가격만 있으면 된다."""
    if stop <= 0 or side not in ("long", "short"):
        return False
    if even_break <= 0:
        return True
    if side == "long":
        return stop >= even_break
    return stop <= even_break


def _keep_profit_stop(
    side: str,
    stored_stop: float,
    price: float,
    even_break: float,
) -> tuple[float, bool]:
    """본전을 넘기기 전에는 새 스탑을 만들지 않는다. 이미 이익 쪽인 스탑만 유지한다."""
    if stored_stop > 0 and protects_even_break(side, stored_stop, even_break):
        if side == "long":
            return stored_stop, price <= stored_stop
        return stored_stop, price >= stored_stop
    return 0.0, False


def ratchet_stop(
    side: str,
    avg_price: float,
    peak: float,
    price: float,
    stored_stop: float,
    lock_ratio: float,
    even_break: float,
) -> tuple[float, bool]:
    """스탑을 이익 방향으로만 옮기고, 현재가가 스탑에 닿았는지 반환.

    롱: 스탑 = 평균가 + (고점-평균가) × 잠금비율. 예) 60000, 고점 62000, 75% → 61500.
    본전을 넘긴 적이 있으면 스탑은 본전과 잠금 중 더 이익인 가격이다.
    이미 더 타이트한 스탑은 본전으로 되돌리지 않는다.
    한 번 걸어 둔 스탑에 가격이 닿으면 청산이다. 손실 쪽 옛 스탑은 남기지 않는다.
    반환: (새 스탑, 청산 여부). 스탑 0 은 아직 없음.
    """
    if side not in ("long", "short") or avg_price <= 0 or price <= 0 or lock_ratio <= 0:
        return stored_stop, False
    cleared = even_break > 0 and extreme_cleared_even_break(side, peak, even_break)
    if side == "long":
        extreme = peak if peak > avg_price else avg_price
        raw = avg_price + (extreme - avg_price) * lock_ratio
        if even_break > 0 and not cleared:
            return _keep_profit_stop("long", stored_stop, price, even_break)
        proposed = max(raw, even_break) if even_break > 0 else raw
        if stored_stop > 0 and protects_even_break("long", stored_stop, even_break):
            proposed = max(proposed, stored_stop)
        if even_break > 0 and proposed < even_break:
            proposed = even_break
        return _arm_or_hold("long", proposed, price, stored_stop)
    extreme = peak if 0 < peak < avg_price else avg_price
    raw = avg_price - (avg_price - extreme) * lock_ratio
    if even_break > 0 and not cleared:
        return _keep_profit_stop("short", stored_stop, price, even_break)
    proposed = min(raw, even_break) if even_break > 0 else raw
    if stored_stop > 0 and protects_even_break("short", stored_stop, even_break):
        proposed = min(proposed, stored_stop)
    if even_break > 0 and proposed > even_break:
        proposed = even_break
    return _arm_or_hold("short", proposed, price, stored_stop)


def _arm_or_hold(
    side: str,
    proposed: float,
    price: float,
    stored_stop: float,
) -> tuple[float, bool]:
    """가격이 아직 스탑 밖이면 건다. 이미 닿았으면, 전에 걸려 있던 스탑이 있을 때만 청산한다.

    평균이 바뀌며 옛 고점이 갑자기 스탑을 현재가 너머로 만들면, 그 틱에 바로
    청산하지 않는다. 한 번 걸어 둔 뒤에는 그 가격(또는 더 이익인 가격)에 닿으면 청산한다.
    """
    if proposed <= 0:
        return 0.0, False
    through = price <= proposed if side == "long" else price >= proposed
    if not through:
        return proposed, False
    if stored_stop > 0:
        return proposed, True
    return 0.0, False
