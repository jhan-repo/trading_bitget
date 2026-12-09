"""
양매매 비중 이동 — 순수 판단.

한쪽만 있을 때 첫 물타기(기본 간격)가 체결되면 반대 방향을
첫 진입 금액으로 연다. 양쪽이 열린 뒤에는 손실 쪽 물타기를 멈추고,
수익 방향으로 한 칸씩 움직일 때마다 진 쪽을 줄이고 이긴 쪽을 늘려
순수량(롱−숏)이 수익 방향이 되게 한다. 이미 넘어갔으면 진 쪽 잔량만
줄이고, 수익 쪽 추가는 추격 추가가 맡는다.

basket_sl 은 그 전환이 아직 안 됐을 때의 마지막 백스톱이다.
(체결 지연, 갭, 이미 불린 진 쪽). 숫자 한도는 낮추지 않는다.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


# 역방향 마틴게일(진 쪽에 물타기)은 합산 손실이 바스켓 손절의 이 비율에
# 닿으면 멈춘다. 전량 청산 한도(basket_sl, max_loss_pct)는 그대로다.
LOSER_ADD_BRAKE = 0.5

_QTY_EPS = 1e-12
# 최소 주문 단위의 이 배수 이하로 나누면 수수료 비중이 커서 전량으로 정리한다.
# BTC 최소 0.0001 × 4 = 0.0004.
MIN_PARTIAL_STEPS = 4


def _floor_step(qty: float, step: float) -> float:
    """수량을 거래소 단위로 내림한다. 단위를 모르면 그대로 둔다."""
    if qty <= 0 or step <= 0:
        return qty
    steps = int((qty / step) + 1e-8)
    return round(steps * step, 10)


def partial_reduce_qty(qty: float, ratio: float, min_qty: float = 0.0) -> tuple[float, str]:
    """부분 축소에서 실제로 닫을 수량과 사유.

    사유:
    - partial: 비율만큼만 줄인다 (단위 내림)
    - min_order: 축소 수량이 최소 주문 미만이라 전량
    - remain: 축소 후 잔량이 최소 주문 이하라 전량
    - fee: 축소 수량이 최소 부분청산(최소 단위×4, BTC 0.0004) 이하라 전량
    - skip: 닫지 않음

    반토막이 0.0001 미만으로 거절되거나, 0.0001 잔량이 남아 다음 반대 진입을
    끌어내는 경우를 막는다.
    """
    if qty <= _QTY_EPS or ratio <= 0:
        return 0.0, "skip"
    if ratio >= 1.0 - 1e-12:
        return qty, "full"
    step = min_qty if min_qty > 0 else 0.0
    cut = _floor_step(qty * ratio, step)
    remain = qty - cut
    floor = step * MIN_PARTIAL_STEPS if step > 0 else 0.0
    if step > 0 and cut < step - 1e-12:
        return qty, "min_order"
    if step > 0 and remain <= step + 1e-12:
        return qty, "remain"
    if floor > 0 and cut <= floor + 1e-12:
        return qty, "fee"
    if cut <= _QTY_EPS:
        return qty, "min_order"
    return cut, "partial"


@dataclass(frozen=True)
class CycleView:
    """한 시점의 장부. 전략이 채우고 decide/preview 가 읽기만 한다."""

    price: float = 0.0
    long_qty: float = 0.0
    short_qty: float = 0.0
    long_entries: int = 0
    short_entries: int = 0
    long_margin: float = 0.0
    short_margin: float = 0.0
    long_net: float = 0.0          # 지금 청산하면 롱 순손익
    short_net: float = 0.0
    under_long: int = 0            # 본전 아래로 마감한 방향봉 수
    under_short: int = 0
    confirm_bars: int = 3
    stage: str = "none"            # none / warning / confirmed / final
    trend: str = "neutral"         # bullish / bearish / neutral
    partial_close_ratio: float = 0.5
    max_entries: int = 8
    chase_adds: bool = True
    adverse_martingale: bool = True
    trail_blocks_reverse: bool = False
    long_trail_hit: bool = False
    short_trail_hit: bool = False
    long_trail_consumed: bool = False   # 이 스탑으로 이미 늦은 쪽을 닫음
    short_trail_consumed: bool = False
    long_chase_hit: bool = False
    short_chase_hit: bool = False
    long_adverse_hit: bool = False
    short_adverse_hit: bool = False
    combined_pnl: float = 0.0
    investment: float = 0.0
    basket_sl: float = 0.0
    basket_tp: float = 0.0
    max_loss_pct: float = 0.0
    winner_add_margin: float = 0.0
    paused: bool = False
    use_long: bool = True
    use_short: bool = True
    scale_hit: bool = False          # 틱 가격이 미리 계산한 비중 이동 가격에 닿음
    reversal_blocked: bool = False


@dataclass(frozen=True)
class Decision:
    action: str = "wait"
    winner: str = ""
    loser: str = ""
    action_side: str = ""
    reduce_loser: bool = False
    add_winner: bool = False
    net_qty: float = 0.0
    net_side: str = "flat"
    net_with_winner: bool = False
    shift_active: bool = False
    phase: str = "flat"
    flatten_cause: str = ""
    reason: str = ""

    def label_ko(self) -> str:
        if self.action == "scale" and self.reduce_loser and not self.add_winner:
            return "진 쪽만 축소 (순수량은 이미 이긴 쪽)"
        if self.action == "scale" and self.add_winner and not self.reduce_loser:
            return "이긴 쪽 진입"
        # 보유 중인데 이번 틱에 낼 주문이 없으면 '대기'(첫 진입 대기)와 구분한다.
        if self.action == "wait" and self.phase in ("lead", "ride", "scale"):
            return "포지션 유지"
        return _ACTION_KO.get(self.action, self.action)


_ACTION_KO = {
    "wait": "대기",
    "pullback": "눌림목 — 추가·반대진입 없음",
    "chase_add": "이긴 쪽 추격 추가",
    "adverse_add": "역방향 마틴게일 추가",
    "scale": "진 쪽 축소 / 이긴 쪽 추가",
    "close_laggard": "늦은 쪽 전량 청산, 앞선 쪽 유지",
    "trail_close": "이익 잠금 청산",
    "flatten": "백스톱 전량 청산",
}


def price_distance(interval: float, leverage: int) -> float:
    """계좌 손익 간격 → 가격 거리. 0.06 / 10배 = 0.6%."""
    lev = max(1, int(leverage))
    if interval <= 0:
        return 0.0
    return float(interval) / lev


def chase_price(side: str, anchor: float, interval: float, leverage: int) -> float:
    """본전(또는 마지막 추격가)에서 가격 간격만큼 더 유리한 다음 추격 가격.

    본전을 넘는 순간에는 넣지 않는다. 한 칸 더 가야 추가한다.
    """
    dist = price_distance(interval, leverage)
    if anchor <= 0 or dist <= 0 or side not in ("long", "short"):
        return 0.0
    if side == "long":
        return anchor * (1.0 + dist)
    return anchor * (1.0 - dist)


def adverse_price(side: str, avg: float, interval: float, leverage: int) -> float:
    """불리한 방향 마틴게일 가격 (가상 그리드와 같은 식)."""
    dist = price_distance(interval, leverage)
    if avg <= 0 or dist <= 0 or side not in ("long", "short"):
        return 0.0
    if side == "long":
        return avg * (1.0 - dist)
    return avg * (1.0 + dist)


def lock_label(ratio: float) -> str:
    """잠금 비율을 2/3·3/4 로 보여 준다. 그 외는 퍼센트."""
    if ratio <= 0:
        return "-"
    if abs(ratio - 0.75) <= 0.02:
        return "3/4"
    if abs(ratio - (2.0 / 3.0)) <= 0.02:
        return "2/3"
    return f"{ratio * 100:.0f}%"


def investment_loss_pct(combined_pnl: float, investment: float) -> float:
    if investment <= 0 or combined_pnl >= 0:
        return 0.0
    return (-combined_pnl) / investment


def _loss(combined: float) -> float:
    return -combined if combined < 0 else 0.0


def _side_of(qty_diff: float) -> str:
    if qty_diff > _QTY_EPS:
        return "long"
    if qty_diff < -_QTY_EPS:
        return "short"
    return "flat"


def _with(net: float, side: str) -> bool:
    if side == "long":
        return net > _QTY_EPS
    if side == "short":
        return net < -_QTY_EPS
    return False


def _qty(view: CycleView, side: str) -> float:
    return view.long_qty if side == "long" else view.short_qty


def _entries(view: CycleView, side: str) -> int:
    return view.long_entries if side == "long" else view.short_entries


def _enabled(view: CycleView, side: str) -> bool:
    return view.use_long if side == "long" else view.use_short


def _margin_of(view: CycleView, side: str) -> float:
    reported = view.long_margin if side == "long" else view.short_margin
    if reported > 0:
        return reported
    qty = _qty(view, side)
    if qty > 0 and view.price > 0:
        return qty * view.price / 10.0  # 레버리지를 모르면 보수적으로 쓰지 않음 — 호출측이 채운다
    return 0.0


def combined_margin(view: CycleView) -> float:
    return max(0.0, view.long_margin) + max(0.0, view.short_margin)


def margin_allows(view: CycleView) -> bool:
    """신규 이긴 쪽 증거금까지 합쳐 투자금을 넘지 않는지.

    투자금은 이 사이클에 쓰기로 한 증거금 한도다 (기본 100 USDT).
    줄이는 주문은 여기서 막지 않는다.
    """
    extra = view.winner_add_margin
    if extra <= 0 or view.investment <= 0:
        return True
    return combined_margin(view) + extra <= view.investment + 1e-9


def price_winner(view: CycleView) -> str:
    """지금 가격에서 손익이 더 나은 쪽. 포지션이 하나뿐이고 손실이면 반대편."""
    long_open = view.long_qty > _QTY_EPS
    short_open = view.short_qty > _QTY_EPS
    if long_open and short_open:
        return "long" if view.long_net >= view.short_net else "short"
    if long_open:
        return "long" if view.long_net >= 0 else "short"
    if short_open:
        return "short" if view.short_net >= 0 else "long"
    return ""


def profit_side(view: CycleView) -> str:
    """양쪽이 열려 있고 실제로 이익인 쪽. 둘 다 손실이거나 한쪽뿐이면 빈 문자열.

    이익이 같으면 롱을 본다. 숏이 더 크면 숏이다.
    """
    if view.long_qty <= _QTY_EPS or view.short_qty <= _QTY_EPS:
        return ""
    if view.long_net > 0 and view.long_net >= view.short_net:
        return "long"
    if view.short_net > 0 and view.short_net > view.long_net:
        return "short"
    return ""


def first_base_adverse_fill(
    filled_side: str,
    entries_before: int,
    fill_kind: str,
    at_base_interval: bool = True,
    adverse_before: int = 0,
) -> bool:
    """이번 체결이 그 방향의 첫 손실 물타기인가.

    entries_before 는 이 체결 전의 진입 횟수다. 1 이상이어야 추가 체결이다.
    adverse_before 는 그 전까지의 역방향(손실) 체결 수다. 0 이면 첫 물타기다.
    이익 방향 추격이 먼저 체결돼 진입 횟수가 2 이상이어도, 손실 물타기가
    한 번도 없으면 첫 물타기로 본다. 간격 확대·방향봉 추세는 보지 않는다.
    at_base_interval 은 예전 호출 호환용이며 판정에 쓰지 않는다.
    """
    _ = at_base_interval
    return (
        fill_kind == "adverse"
        and filled_side in ("long", "short")
        and int(entries_before) >= 1
        and int(adverse_before) <= 0
    )


def counter_side_on_adverse_fill(
    *,
    filled_side: str,
    entries_before: int,
    other_qty: float,
    paused: bool,
    other_enabled: bool,
    fill_kind: str,
    at_base_interval: bool,
    long_margin: float,
    short_margin: float,
    extra_margin: float,
    investment: float,
    adverse_before: int = 0,
) -> str:
    """첫 손실 물타기 체결 때 함께 열 반대 방향. 조건이 아니면 빈 문자열.

    방향봉 추세·눌림(pullback)·stop_reverse_on_trend 는 여기서 보지 않는다.
    이미 반대 수량이 있거나, 일시정지·반대 방향 끄기·증거금 한도 초과면 열지 않는다.
    investment 가 0 이하면 한도 검사가 없다 (다른 신규 진입과 같다).
    extra_margin 은 첫 진입 금액으로 계산한 반대 포지션 증거금이다.
    """
    if not first_base_adverse_fill(
        filled_side, entries_before, fill_kind, at_base_interval, adverse_before,
    ):
        return ""
    if other_qty > _QTY_EPS or paused or not other_enabled:
        return ""
    if extra_margin <= 0:
        return ""
    if investment > 0 and (long_margin + short_margin + extra_margin) > investment + 1e-9:
        return ""
    return "short" if filled_side == "long" else "long"


def shift_pair(view: CycleView) -> tuple[str, str, bool]:
    """(이긴 쪽, 진 쪽, 비중 이동 중).

    한쪽만 있으면 비중을 옮기지 않는다. 반대 방향은 첫 손실 추가 체결이 연다.
    양쪽이 열려 있고 한 쪽이 실제로 이익이면 그 쪽이 이긴 쪽이다.
    아직 둘 다 손실이면 아래 확인을 쓴다.
    - 방향봉 스윙 이탈 후 confirm_bars 회복 실패 (stage=final)
    - 그 방향이 본전(수수료·펀딩) 밖으로 confirm_bars 개 마감
    trail_blocks_reverse 가 켜져 있으면 이동 자체를 하지 않는다.
    """
    if view.trail_blocks_reverse:
        return "", "", False
    if view.long_qty <= _QTY_EPS or view.short_qty <= _QTY_EPS:
        return "", "", False
    profit = profit_side(view)
    if profit:
        return profit, _other(profit), True
    bars = max(1, int(view.confirm_bars))
    long_under = view.long_qty > _QTY_EPS and view.under_long >= bars
    short_under = view.short_qty > _QTY_EPS and view.under_short >= bars
    winner = ""
    loser = ""
    if view.stage == "final" and view.trend == "bullish":
        winner, loser = "short", "long"
    elif view.stage == "final" and view.trend == "bearish":
        winner, loser = "long", "short"
    elif long_under and not short_under:
        winner, loser = "short", "long"
    elif short_under and not long_under:
        winner, loser = "long", "short"
    elif long_under and short_under:
        if view.long_net <= view.short_net:
            winner, loser = "short", "long"
        else:
            winner, loser = "long", "short"
    active = bool(winner) and (view.long_qty > _QTY_EPS or view.short_qty > _QTY_EPS)
    return winner, loser, active


def _flatten_cause(view: CycleView, both_open: bool, net_with_price: bool) -> str:
    """전량 청산 사유. 빈 문자열이면 청산하지 않는다.

    max_loss_pct 는 투자금 기준이며 항상 적용한다 (설정값을 느슨하게 보지 않음).
    basket_sl 은 양쪽이 열려 있고 순수량이 이미 이긴 쪽일 때는 적용하지 않는다.
    한쪽만 있거나, 순수량이 아직 진 쪽에 남아 있으면 적용한다.
    """
    if view.investment <= 0:
        return ""
    loss = _loss(view.combined_pnl)
    if view.max_loss_pct > 0 and loss >= view.investment * view.max_loss_pct - 1e-9:
        return "max_loss"
    if view.basket_tp > 0 and view.combined_pnl >= view.investment * view.basket_tp - 1e-9:
        return "tp"
    if view.basket_sl > 0 and loss >= view.investment * view.basket_sl - 1e-9:
        if both_open and net_with_price:
            return ""
        return "basket_sl"
    return ""


def adverse_allowed(
    view: CycleView, side: str, shift_active: bool, *, keep_first_loss: bool = False,
) -> bool:
    """진 쪽 물타기 금지·눌림·한도·손실 브레이크를 한 곳에서 본다.

    keep_first_loss 이면 눌림(warning/confirmed/final)이어도 첫 손실 물타기는 막지 않는다.
    """
    return _adverse_ok(view, side, shift_active, keep_first_loss=keep_first_loss)


def chase_allowed(
    view: CycleView, side: str, winner: str, shift_active: bool, net_with: bool,
) -> bool:
    return _chase_ok(view, side, winner, shift_active, net_with)


def _adverse_ok(
    view: CycleView, side: str, shift_active: bool, *, keep_first_loss: bool = False,
) -> bool:
    # 양쪽이 열린 뒤에는 손실 쪽 물타기를 하지 않는다. 비중은 scale·추격이 옮긴다.
    if view.long_qty > _QTY_EPS and view.short_qty > _QTY_EPS:
        return False
    if shift_active or not view.adverse_martingale or view.paused:
        return False
    # 첫 손실 물타기는 눌림 판정보다 앞선다. 그 체결이 반대 진입을 연다.
    if view.stage in ("warning", "confirmed", "final") and not keep_first_loss:
        return False
    if not _enabled(view, side):
        return False
    if _entries(view, side) >= view.max_entries:
        return False
    if view.basket_sl > 0 and view.investment > 0:
        if _loss(view.combined_pnl) >= view.investment * view.basket_sl * LOSER_ADD_BRAKE:
            return False
    return True


def _chase_ok(view: CycleView, side: str, winner: str, shift_active: bool, net_with: bool) -> bool:
    if not view.chase_adds or view.paused:
        return False
    if view.stage in ("warning", "confirmed"):
        return False
    if shift_active and not net_with:
        return False
    if shift_active and side != winner:
        return False
    if not _enabled(view, side):
        return False
    if _qty(view, side) <= _QTY_EPS:
        return False
    if _entries(view, side) >= view.max_entries:
        return False
    if not margin_allows(view):
        return False
    return True


def decide(view: CycleView) -> Decision:
    """지금 할 일 하나. 전량 청산이 출구 청산보다 앞선다."""
    net = view.long_qty - view.short_qty
    side = _side_of(net)
    winner, loser, shift = shift_pair(view)
    pw = price_winner(view)
    effective = winner or pw
    net_with = _with(net, effective) if effective else False
    both = view.long_qty > _QTY_EPS and view.short_qty > _QTY_EPS
    net_with_price = _with(net, pw) if pw else False

    base = dict(
        winner=winner,
        loser=loser,
        net_qty=net,
        net_side=side,
        net_with_winner=net_with,
        shift_active=shift,
    )

    if view.long_qty <= _QTY_EPS and view.short_qty <= _QTY_EPS:
        return Decision(action="wait", phase="flat", reason="포지션 없음", **{
            **base, "winner": "", "loser": "", "shift_active": False, "net_with_winner": False,
        })

    cause = _flatten_cause(view, both, net_with_price)
    if cause:
        return Decision(
            action="flatten", phase="flatten", flatten_cause=cause,
            reason=_flatten_reason(cause), **base,
        )

    # 2/3·3/4: 양쪽이 열려 있고 앞선 쪽 스탑에 닿으면 늦은 쪽만 전량.
    # 같은 스탑으로 앞선 쪽까지 바로 닫지 않는다 (consumed).
    # 비중 이동 승자가 없어도, 지금 손익이 더 나은 쪽을 앞선 쪽으로 본다.
    # 그 쪽(이익)을 늦은 쪽으로 닫지 않는다.
    lead_hit = _leader_trail_hit(view, winner if both else "")
    if both and lead_hit:
        lead = winner if winner in ("long", "short") else pw
        laggard = loser if loser in ("long", "short") else _other(lead)
        if _laggard_is_winner(view, laggard, lead):
            laggard = ""
        if laggard in ("long", "short") and lead in ("long", "short"):
            return Decision(
                action="close_laggard", phase="ride" if net_with else "scale",
                action_side=laggard,
                reason="스탑 잠금 — 늦은 쪽 전량, 앞선 쪽은 유지",
                **{**base, "winner": lead, "loser": laggard},
            )
    solo = _solo_trail(view)
    if solo and not both:
        return Decision(
            action="trail_close", phase="lead", action_side=solo,
            reason="한쪽만 보유 — 이익 잠금 청산",
            **base,
        )

    if shift and view.scale_hit and loser:
        reduce = _qty(view, loser) > _QTY_EPS
        # 순수량이 넘어가기 전까지만 이긴 쪽을 더한다.
        # 넘어간 뒤에는 진 쪽 잔량만 줄인다 (추격 추가는 chase 가 담당).
        add = (
            not net_with
            and not view.paused
            and not view.reversal_blocked
            and _enabled(view, winner)
            and _entries(view, winner) < view.max_entries
            and margin_allows(view)
        )
        if view.paused:
            add = False
        if reduce or add:
            phase = "scale" if not net_with else "ride"
            return Decision(
                action="scale", phase=phase, action_side=winner,
                reduce_loser=reduce, add_winner=add,
                reason="비중 이동", **base,
            )

    if view.stage in ("warning", "confirmed") and not shift:
        return Decision(
            action="pullback", phase="pullback",
            reason="눌림목 — 스윙 확정 전", **base,
        )

    for side_name, hit in (("long", view.long_chase_hit), ("short", view.short_chase_hit)):
        if hit and _chase_ok(view, side_name, winner, shift, net_with):
            return Decision(
                action="chase_add", phase="ride" if shift else "lead",
                action_side=side_name,
                reason="본전 이후 한 간격 추격", **base,
            )

    for side_name, hit in (("long", view.long_adverse_hit), ("short", view.short_adverse_hit)):
        if hit and _adverse_ok(view, side_name, shift):
            return Decision(
                action="adverse_add", phase="lead", action_side=side_name,
                reason="눌림 확정 전 역방향 마틴게일", **base,
            )

    phase = "ride" if shift and net_with else ("scale" if shift else "lead")
    return Decision(action="wait", phase=phase, reason="조건 없음", **base)


def preview(view: CycleView) -> Decision:
    """화면용. 주문은 틱에서 나가므로 판단과 같다.

    비중 이동 체제가 켜져 있어도, 미리 계산한 가격에 닿기 전에는 scale 이 아니다.
    """
    return decide(view)


def _side_net(view: CycleView, side: str) -> float:
    if side == "long":
        return view.long_net
    if side == "short":
        return view.short_net
    return 0.0


def _laggard_is_winner(view: CycleView, laggard: str, lead: str) -> bool:
    """닫으려는 쪽이 오히려 이익이면 앞선 쪽을 늦은 쪽으로 착각한 것이다."""
    if laggard not in ("long", "short") or lead not in ("long", "short"):
        return False
    lag_net = _side_net(view, laggard)
    return lag_net > 0 and lag_net > _side_net(view, lead)


def _other(side: str) -> str:
    if side == "long":
        return "short"
    if side == "short":
        return "long"
    return ""


def _leader_trail_hit(view: CycleView, winner: str) -> bool:
    """앞선 쪽의 스탑이 닿았고, 그 스탑으로 늦은 쪽을 아직 안 닫았을 때."""
    if winner == "long":
        return view.long_trail_hit and not view.long_trail_consumed
    if winner == "short":
        return view.short_trail_hit and not view.short_trail_consumed
    # 이동 승자가 없으면 이익 중인 쪽의 스탑을 쓴다
    pw = price_winner(view)
    if pw == "long" and view.long_net > 0:
        return view.long_trail_hit and not view.long_trail_consumed
    if pw == "short" and view.short_net > 0:
        return view.short_trail_hit and not view.short_trail_consumed
    return False


def _solo_trail(view: CycleView) -> str:
    if view.long_qty > _QTY_EPS and view.short_qty <= _QTY_EPS:
        if view.long_trail_hit and not view.long_trail_consumed:
            return "long"
    if view.short_qty > _QTY_EPS and view.long_qty <= _QTY_EPS:
        if view.short_trail_hit and not view.short_trail_consumed:
            return "short"
    return ""


def _flatten_reason(cause: str) -> str:
    if cause == "tp":
        return "바스켓 익절"
    if cause == "max_loss":
        return "투자금 대비 최대 손실"
    if cause == "basket_sl":
        return "순수량 전환 전 바스켓 손절"
    return cause


def parse_knobs(raw: Optional[dict]) -> dict:
    """매매 페이지·명령으로 들어온 전략 값. 타입만 맞춘다.

    한도를 코드에서 더 느슨한 기본값으로 바꾸지 않는다.
    """
    src = raw or {}
    out: dict = {}

    def _f(key: str, lo: float, hi: float) -> None:
        if key not in src or src[key] is None or src[key] == "":
            return
        try:
            v = float(src[key])
        except (TypeError, ValueError):
            return
        out[key] = min(hi, max(lo, v))

    def _i(key: str, lo: int, hi: int) -> None:
        if key not in src or src[key] is None or src[key] == "":
            return
        try:
            v = int(float(src[key]))
        except (TypeError, ValueError):
            return
        out[key] = min(hi, max(lo, v))

    def _b(key: str) -> None:
        if key not in src:
            return
        v = src[key]
        if isinstance(v, str):
            out[key] = v.strip().lower() in ("1", "true", "yes", "on")
        else:
            out[key] = bool(v)

    _f("base_interval", 0.001, 0.5)
    _f("winner_add_interval", 0.001, 0.5)
    _f("expand_ratio", 1.0, 5.0)
    _i("expand_start", 1, 99)
    _b("expand_interval")
    _f("lot_multiplier", 1.0, 10.0)
    _f("first_entry_usdt", 0.0, 1_000_000_000.0)
    if "first_entry_unit" in src and src["first_entry_unit"] not in (None, ""):
        from strategies.strategy_01_grid_martingale.entry_amount import parse_entry_unit
        parsed_unit = parse_entry_unit(src["first_entry_unit"])
        if parsed_unit:
            out["first_entry_unit"] = parsed_unit
    _i("max_entries_per_side", 1, 99)
    _f("basket_tp", 0.001, 1.0)
    _f("basket_sl", 0.0, 1.0)
    _f("partial_close_ratio", 0.05, 1.0)
    _i("confirm_bars", 1, 20)
    _i("exposure_drop_count", 1, 20)
    _i("swing_lookback", 2, 50)
    _f("trail_stop_pct", 0.01, 0.99)
    _f("trail_keep_small", 0.01, 0.99)
    _f("trail_keep_large", 0.01, 0.99)
    _f("trail_large_profit_pct", 0.0, 1.0)
    _f("trail_activate_pct", 0.0, 1.0)
    _f("avg_exit_profit_pct", 0.0, 0.2)
    _f("min_net_profit_usdt", 0.0, 1_000_000.0)
    _f("max_loss_pct", 0.01, 1.0)
    _f("investment_usdt", 1.0, 1_000_000.0)
    _b("profit_trail")
    _b("chase_adds")
    _b("adverse_martingale")
    _b("trail_blocks_reverse")
    _b("use_long")
    _b("use_short")
    _b("stop_reverse_on_trend")
    if "reentry_tf" in src and src["reentry_tf"] not in (None, ""):
        from strategies.strategy_01_grid_martingale.reentry_move import normalize_timeframe
        tf = normalize_timeframe(src["reentry_tf"])
        if tf:
            out["reentry_tf"] = tf
    if "reentry_points" in src and src["reentry_points"] not in (None, ""):
        from strategies.strategy_01_grid_martingale.reentry_move import parse_points
        pts = parse_points(src["reentry_points"])
        if pts is not None:
            out["reentry_points"] = pts
    return out
