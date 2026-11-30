"""
다음 추가 진입을 거래소에 미리 걸어 두는 판단.

한 방향에 미체결 추가는 하나만 둔다.
- 역방향 그리드가 허용되고 가격이 아직 레벨 안이면 그 가격에 post_only.
- 아니면(추격만 허용될 때) 추격 가격에 post_only.
- 가격이 그 추가의 방향으로 레벨을 이미 통과했으면 지정가를 두지 않고 시장가로 따라간다.
  역방향(물타기): 롱은 last/bid 가 레벨보다 아래, 숏은 last/ask 가 레벨보다 위.
  추격: 반대다. 롱 추격가가 시장보다 위에 있으면 아직 통과가 아니므로 매수 지정가로 둔다.
  숏 추격가가 시장보다 아래에 있으면 매도 지정가로 둔다.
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
    """그 추가 방향으로 레벨을 이미 지나갔는가. 같으면 통과가 아니다 (지정가가 걸릴 자리).

    adverse: 롱은 아래로, 숏은 위로 (평균가 반대편 물타기).
    chase: 롱은 위로, 숏은 아래로 (본전 너머 한 칸). 롱 추격가가 현재가 위에 있으면
    매수 지정가로 두고, 시장가가 아니다.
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

    if not has_resting:
        return RestPlan("place", kind, level, qty, "지정가 선주문")
    if resting_kind != kind or not _near(resting_price, level) or not _near(resting_qty, qty):
        return RestPlan("replace", kind, level, qty, "가격·수량 변경 — 재주문")
    return RestPlan("keep", kind, level, qty, "선주문 유지")
