"""
다음 추가 진입을 거래소에 미리 걸어 두는 판단.

한 방향에 미체결 추가는 하나만 둔다.
- 지정가는 호가에 남을 수 있을 때만 건다.
  매수(롱)는 최우선 매도보다 아래, 매도(숏)는 최우선 매수보다 위.
  숏 추격가가 시장보다 아래면 매도 지정가는 바로 체결 쪽이라 post_only 가 거절된다.
  그 가격은 내부에만 두고, 가격이 닿으면 시장가 한 번이다. 거절될 때마다 다시 걸지 않는다.
- 역방향 그리드(롱은 평균가 아래, 숏은 평균가 위)는 그 조건에 맞으면 post_only 로 미리 둔다.
- 가격이 그 추가의 방향으로 레벨을 이미 통과했으면 시장가 한 번.
  역방향: 롱은 last/bid 가 레벨보다 아래, 숏은 last/ask 가 레벨보다 위.
  추격: 반대다. 롱은 위로, 숏은 아래로. 아직 거기 전이면 주문 없음.
- 평균가·간격·수량이 바뀌면 취소 후 다시 건다.
- 추가가 막히면 즉시 취소한다. (눌림 경고, 일시정지, 최대 횟수, 청산, 반대 체제)
"""
from __future__ import annotations

from dataclasses import dataclass


_EPS = 1e-8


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
    if side == "long":
        cap = ask if ask > 0 else last
        return cap > 0 and level < cap
    floor_px = bid if bid > 0 else last
    return floor_px > 0 and level > floor_px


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

    통과한 쪽을 시장가로 내는 것이 지정가를 유지하는 것보다 앞선다.
    역방향과 추격이 같은 틱에 둘 다 통과하는 일은 없다 (평균가 기준 반대편).
    """
    if adverse_allowed and adverse_through and adverse_level > 0 and adverse_qty > 0:
        return RestPlan("market", "adverse", adverse_level, adverse_qty, "그리드 통과 — 시장가")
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
    # 레벨에 닿았으면 시장가 한 번. 아직 전이면 주문 없이 기다린다.
    if side in ("long", "short") and not limit_can_rest(side, level, last, bid, ask):
        if price_arrived(side, level, last, bid, ask, kind=kind):
            return RestPlan(
                "market", kind, level, qty,
                "레벨 도달 — 지정가는 호가를 가로지르므로 시장가 한 번",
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
