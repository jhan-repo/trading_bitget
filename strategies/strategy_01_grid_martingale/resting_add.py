"""
다음 추가 진입을 거래소에 미리 걸어 두는 판단.

한 방향에 미체결 추가는 하나만 둔다.
- 지정가는 호가에 남을 수 있을 때만 건다.
  매수(롱)는 최우선 매도보다 아래, 매도(숏)는 최우선 매수보다 위.
  숏 추격가가 시장보다 아래면 그 가격의 매도 지정가는 바로 체결 쪽이라 post_only 가 거절된다.
- 추격은 레벨에 닿거나 조금 넘기면 시장가 대신 호가 안쪽 post_only(롱은 매수호가, 숏은 매도호가)를
  먼저 건다. 레벨을 가격의 0.3%보다 멀리 지나갔거나, 그 지정가가 거절된 뒤에만 시장가 한 번이다.
- 역방향 그리드(롱은 평균가 아래, 숏은 평균가 위)는 그 조건에 맞으면 post_only 로 미리 둔다.
- 가격이 역방향 레벨을 이미 통과했으면 시장가 한 번.
  역방향: 롱은 last/bid 가 레벨보다 아래, 숏은 last/ask 가 레벨보다 위.
  추격: 반대다. 롱은 위로, 숏은 아래로. 아직 거기 전이면 주문 없음.
- 현재가와 0.02% 넘게 떨어진 호가는 오래된 값으로 보고 통과 판단에 쓰지 않는다.
- 평균가·간격·수량이 바뀌면 취소 후 다시 건다.
- 추가가 막히면 즉시 취소한다. (눌림 경고, 일시정지, 최대 횟수, 청산, 반대 체제)
"""
from __future__ import annotations

from dataclasses import dataclass


_EPS = 1e-8
# 현재가 대비 이 비율보다 먼 호가는 통과·체결 판단에 쓰지 않는다.
_QUOTE_BAND = 0.0002
# 추격 레벨을 이보다 멀리 지나면 post_only 를 포기하고 시장가 한 번.
# 10배·간격 0.08 의 가격 거리(0.8%)보다 좁다.
CHASE_TAKER_THROUGH = 0.003
# 호가에 걸어 둔 추격 지정가가 이 비율 안에서 움직이면 취소하지 않는다.
CHASE_KEEP_BAND = 0.0005


def _aligned_quote(last: float, quote: float) -> float:
    """현재가와 너무 떨어진 호가는 0. 스프레드 안의 호가는 그대로."""
    if quote <= 0:
        return 0.0
    if last <= 0:
        return quote
    if abs(quote - last) / last > _QUOTE_BAND:
        return 0.0
    return quote


def chase_overshoot_pct(side: str, level: float, last: float) -> float:
    """추격 레벨을 이긴 방향으로 얼마나 지나갔는지. 아직 전이면 0."""
    if level <= 0 or last <= 0 or side not in ("long", "short"):
        return 0.0
    if side == "long":
        return (last - level) / level if last > level else 0.0
    return (level - last) / level if last < level else 0.0


@dataclass(frozen=True)
class RestPlan:
    """한 틱·한 방향에 할 일. market 이면 먼저 미체결을 취소한다."""

    action: str = "none"     # none / keep / place / replace / cancel / market
    kind: str = ""            # adverse / chase
    level: float = 0.0
    qty: float = 0.0
    reason: str = ""


def price_through(
    side: str,
    level: float,
    last: float,
    bid: float = 0.0,
    ask: float = 0.0,
    *,
    kind: str = "adverse",
) -> bool:
    """그 추가 방향으로 레벨을 이미 지나갔는가. 같으면 통과가 아니다.

    adverse: 롱은 아래로, 숏은 위로 (평균가 반대편 물타기).
    chase: 롱은 위로, 숏은 아래로 (본전 너머 한 칸).
    아직 통과 전이어도, 그 지정가가 호가를 가로지르면 걸지 않는다 (limit_can_rest).
    """
    if level <= 0 or side not in ("long", "short"):
        return False
    bid = _aligned_quote(last, bid)
    ask = _aligned_quote(last, ask)
    # 롱 물타기·숏 추격은 가격이 레벨 아래로 통과. 롱 추격·숏 물타기는 위로 통과.
    down = (side == "long") != (kind == "chase")
    if down:
        if last > 0 and last < level:
            return True
        return bid > 0 and bid < level
    if last > level:
        return True
    return ask > 0 and ask > level


def limit_can_rest(
    side: str,
    level: float,
    last: float,
    bid: float = 0.0,
    ask: float = 0.0,
) -> bool:
    """post_only 가 즉시 체결되지 않고 호가에 남을 수 있는가.

    매수는 최우선 매도호가(없으면 현재가)보다 아래, 매도는 최우선 매수호가보다 위.
    같으면 남을 수 없다 — 그 호가를 바로 받는 주문이다.
    """
    if level <= 0 or side not in ("long", "short"):
        return False
    bid = _aligned_quote(last, bid)
    ask = _aligned_quote(last, ask)
    if side == "long":
        cap = ask if ask > 0 else last
        return cap > 0 and level < cap
    floor_px = bid if bid > 0 else last
    return floor_px > 0 and level > floor_px


def maker_join_price(
    side: str,
    last: float,
    bid: float = 0.0,
    ask: float = 0.0,
) -> float:
    """추격을 시장가 대신 걸 post_only 가격.

    롱은 최우선 매수(없으면 현재가 바로 아래), 숏은 최우선 매도.
    그 가격이 호가에 남지 못하면 0.
    """
    bid_px = _aligned_quote(last, bid)
    ask_px = _aligned_quote(last, ask)
    if side == "long":
        px = bid_px if bid_px > 0 else (last * (1.0 - 1e-4) if last > 0 else 0.0)
    elif side == "short":
        px = ask_px if ask_px > 0 else (last * (1.0 + 1e-4) if last > 0 else 0.0)
    else:
        return 0.0
    if px > 0 and limit_can_rest(side, px, last, bid_px, ask_px):
        return px
    return 0.0


def price_arrived(
    side: str,
    level: float,
    last: float,
    bid: float = 0.0,
    ask: float = 0.0,
    *,
    kind: str = "adverse",
) -> bool:
    """추가 방향으로 레벨에 닿았는가. 같음도 포함한다 (통과는 같음을 빼 둔다)."""
    if level <= 0 or side not in ("long", "short"):
        return False
    bid = _aligned_quote(last, bid)
    ask = _aligned_quote(last, ask)
    down = (side == "long") != (kind == "chase")
    if down:
        ref = last if last > 0 else bid
        return ref > 0 and ref <= level
    ref = last if last > 0 else ask
    return ref > 0 and ref >= level


def _near(a: float, b: float) -> bool:
    if a <= 0 or b <= 0:
        return False
    return abs(a - b) <= max(abs(a), abs(b)) * 1e-6 + _EPS


def _within(a: float, b: float, rel: float) -> bool:
    if a <= 0 or b <= 0:
        return False
    return abs(a - b) <= max(abs(a), abs(b)) * rel + _EPS


def _rest_limit(
    kind: str,
    level: float,
    qty: float,
    *,
    has_resting: bool,
    resting_kind: str,
    resting_price: float,
    resting_qty: float,
    place_reason: str,
    keep_rel: float = 1e-6,
) -> RestPlan:
    """같은 종류·비슷한 가격의 선주문은 유지하고, 없으면 건다."""
    if not has_resting:
        return RestPlan("place", kind, level, qty, place_reason)
    same_px = _within(resting_price, level, keep_rel) if keep_rel > 1e-6 else _near(resting_price, level)
    if resting_kind == kind and same_px and _near(resting_qty, qty):
        kept = resting_price if keep_rel > 1e-6 else level
        return RestPlan("keep", kind, kept, qty, "선주문 유지")
    return RestPlan("replace", kind, level, qty, "가격·수량 변경 — 재주문")


def plan_resting_add(
    *,
    adverse_allowed: bool,
    adverse_level: float,
    adverse_qty: float,
    adverse_through: bool,
    chase_allowed: bool,
    chase_level: float,
    chase_qty: float,
    chase_through: bool,
    has_resting: bool,
    resting_kind: str,
    resting_price: float,
    resting_qty: float,
    side: str = "",
    last: float = 0.0,
    bid: float = 0.0,
    ask: float = 0.0,
) -> RestPlan:
    """미체결 추가 주문을 어떻게 맞출지.

    역방향이 레벨을 통과하면 시장가가 지정가보다 앞선다.
    추격은 레벨에 닿거나 조금 넘긴 동안 post_only 를 우선하고, 멀리 지나갔을 때만 시장가다.
    역방향과 추격이 같은 틱에 둘 다 통과하는 일은 없다 (평균가 기준 반대편).
    """
    if adverse_allowed and adverse_through and adverse_level > 0 and adverse_qty > 0:
        return RestPlan("market", "adverse", adverse_level, adverse_qty, "그리드 통과 — 시장가")
    chase_touched = False
    if chase_allowed and chase_level > 0 and chase_qty > 0 and side in ("long", "short"):
        chase_touched = chase_through or price_arrived(
            side, chase_level, last, bid, ask, kind="chase",
        )
    if chase_touched:
        overshoot = chase_overshoot_pct(side, chase_level, last)
        join = maker_join_price(side, last, bid, ask)
        # 목표가 호가에 남고, 현재 호가보다 뒤에 처지지 않으면 그 가격에 건다.
        # 롱 목표가 매수호가보다 아래(숏은 매도호가보다 위)면 체결이 밀리므로 호가에 붙인다.
        at_target = limit_can_rest(side, chase_level, last, bid, ask) and overshoot <= CHASE_TAKER_THROUGH
        if at_target and join > 0:
            if side == "long" and chase_level < join - _EPS:
                at_target = False
            elif side == "short" and chase_level > join + _EPS:
                at_target = False
        if at_target:
            return _rest_limit(
                "chase", chase_level, chase_qty,
                has_resting=has_resting, resting_kind=resting_kind,
                resting_price=resting_price, resting_qty=resting_qty,
                place_reason="추격 선주문 post_only",
                keep_rel=CHASE_KEEP_BAND,
            )
        if overshoot <= CHASE_TAKER_THROUGH and join > 0:
            return _rest_limit(
                "chase", join, chase_qty,
                has_resting=has_resting, resting_kind=resting_kind,
                resting_price=resting_price, resting_qty=resting_qty,
                place_reason="추격 선주문 post_only",
                keep_rel=CHASE_KEEP_BAND,
            )
        return RestPlan("market", "chase", chase_level, chase_qty, "추격가 통과 — 시장가")
    if chase_allowed and chase_through and chase_level > 0 and chase_qty > 0:
        return RestPlan("market", "chase", chase_level, chase_qty, "추격가 통과 — 시장가")

    kind = ""
    level = 0.0
    qty = 0.0
    if adverse_allowed and not adverse_through and adverse_level > 0 and adverse_qty > 0:
        kind, level, qty = "adverse", adverse_level, adverse_qty
    elif chase_allowed and not chase_through and chase_level > 0 and chase_qty > 0:
        kind, level, qty = "chase", chase_level, chase_qty

    if not kind:
        if has_resting:
            return RestPlan("cancel", reason="추가 중단 — 미체결 취소")
        return RestPlan("none", reason="추가 없음")

    # 호가를 가로지르는 post_only 는 거래소가 바로 취소하고, 다음 틱이 다시 건다.
    # 역방향 레벨에 닿았으면 시장가 한 번. 추격은 위에서 post_only 를 먼저 본다.
    # 아직 전이면 주문 없이 기다린다.
    if side in ("long", "short") and not limit_can_rest(side, level, last, bid, ask):
        if kind != "chase" and price_arrived(side, level, last, bid, ask, kind=kind):
            return RestPlan(
                "market", kind, level, qty,
                "레벨 도달 — 지정가는 호가를 가로지르므로 시장가 한 번",
            )
        if kind == "chase" and price_arrived(side, level, last, bid, ask, kind="chase"):
            join = maker_join_price(side, last, bid, ask)
            if join > 0 and chase_overshoot_pct(side, level, last) <= CHASE_TAKER_THROUGH:
                return _rest_limit(
                    "chase", join, qty,
                    has_resting=has_resting, resting_kind=resting_kind,
                    resting_price=resting_price, resting_qty=resting_qty,
                    place_reason="추격 선주문 post_only",
                    keep_rel=CHASE_KEEP_BAND,
                )
            return RestPlan(
                "market", kind, level, qty,
                "추격가 통과 — 시장가",
            )
        if has_resting:
            return RestPlan(
                "cancel", kind, level, qty,
                "지정가가 호가에 남지 않음 — 취소하고 대기",
            )
        return RestPlan("none", kind, level, qty, "아직 레벨 전 — 호가에 두지 않음")

    if not has_resting:
        return RestPlan("place", kind, level, qty, "지정가 선주문")
    if resting_kind != kind or not _near(resting_price, level) or not _near(resting_qty, qty):
        return RestPlan("replace", kind, level, qty, "가격·수량 변경 — 재주문")
    return RestPlan("keep", kind, level, qty, "선주문 유지")
