"""
백테스트 성과 지표 계산
"""
from __future__ import annotations

import math
from typing import Any, Dict, List


def calc_metrics(baskets: List[Dict[str, Any]],
                 investment: float = 100.0) -> Dict[str, Any]:
    """
    바스켓 사이클 목록으로 성과 지표 계산
    baskets: [{"realized_pnl", "total_fee", "net_pnl", "result",
               "start_at", "end_at", "long_entries", "short_entries",
               "maker_fee", "taker_fee"}, ...]
    """
    if not baskets:
        return {}

    closed = [b for b in baskets if b.get("end_at")]
    if not closed:
        return {}

    net_pnls = [b["net_pnl"] for b in closed]
    total_net = sum(net_pnls)
    total_pnl = sum(b["realized_pnl"] for b in closed)
    total_fee = sum(b["total_fee"] for b in closed)
    total_maker_fee = sum(b["maker_fee"] for b in closed)
    total_taker_fee = sum(b["taker_fee"] for b in closed)
    total_entries = sum(b["long_entries"] + b["short_entries"] for b in closed)

    wins = [b for b in closed if b["result"] == "tp"]
    losses = [b for b in closed if b["result"] == "sl"]

    # 수익률
    roi_pct = (total_net / investment) * 100 if investment > 0 else 0.0

    # MDD (최대 낙폭)
    cumulative = 0.0
    peak = 0.0
    mdd = 0.0
    for pnl in net_pnls:
        cumulative += pnl
        peak = max(peak, cumulative)
        dd = peak - cumulative
        mdd = max(mdd, dd)
    mdd_pct = (mdd / investment) * 100 if investment > 0 else 0.0

    # 샤프 비율 (단순화: 평균/표준편차)
    if len(net_pnls) > 1:
        mean = total_net / len(net_pnls)
        variance = sum((p - mean) ** 2 for p in net_pnls) / len(net_pnls)
        std = math.sqrt(variance) if variance > 0 else 1e-9
        sharpe = (mean / std) * math.sqrt(252)  # 연간화 (일 단위 가정)
    else:
        sharpe = 0.0

    # 평균 사이클 시간 (분)
    durations = [
        (b["end_at"] - b["start_at"]) / 60_000
        for b in closed if b.get("end_at") and b.get("start_at")
    ]
    avg_duration_min = sum(durations) / len(durations) if durations else 0.0

    # Maker 비율
    maker_pct = (total_maker_fee / total_fee * 100) if total_fee > 0 else 0.0

    # 수수료 절감 (Taker 기준 대비)
    taker_rate = 0.0006
    maker_rate = 0.0002
    # entry 1개당 평균 주문 금액 가정 불가 → 비율로만 계산
    fee_saved = total_maker_fee * (taker_rate - maker_rate) / maker_rate if total_maker_fee > 0 else 0.0

    return {
        "total_baskets": len(closed),
        "win_count": len(wins),
        "loss_count": len(losses),
        "win_rate_pct": len(wins) / len(closed) * 100 if closed else 0.0,
        "total_pnl": round(total_pnl, 4),
        "total_fee": round(total_fee, 4),
        "total_net_pnl": round(total_net, 4),
        "roi_pct": round(roi_pct, 2),
        "mdd_pct": round(mdd_pct, 2),
        "sharpe_ratio": round(sharpe, 3),
        "avg_duration_min": round(avg_duration_min, 1),
        "total_entries": total_entries,
        "maker_pct": round(maker_pct, 1),
        "maker_fee": round(total_maker_fee, 4),
        "taker_fee": round(total_taker_fee, 4),
        "fee_saved_est": round(fee_saved, 4),
        "net_pnl_series": net_pnls,          # 차트용
    }


def _as_float(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _is_maker(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes")
    return bool(value)


def close_realized(order: Dict[str, Any]) -> float | None:
    """청산 체결에 기록된 가격 손익. 진입이거나 기록이 없으면 None."""
    if str(order.get("trade_side") or "").lower() != "close":
        return None
    raw = order.get("realized_pnl")
    if raw is None or raw == "":
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def summarize_fills(orders: List[Dict[str, Any]],
                    investment: float = 0.0) -> Dict[str, Any]:
    """청산 체결의 가격 손익과, 같은 목록에 있는 모든 주문의 수수료.

    순 손익은 가격 손익에서 진입·청산 수수료를 모두 뺀 값이다.
    realized_pnl 이 없는 예전 청산은 건수만 세고 합계에는 넣지 않는다.
    """
    realized_values: List[float] = []
    close_count = 0
    unknown_closes = 0
    maker_count = 0
    taker_count = 0
    maker_fee = 0.0
    taker_fee = 0.0
    for order in orders:
        fee = _as_float(order.get("fee"))
        if _is_maker(order.get("is_maker")):
            maker_fee += fee
            maker_count += 1
        else:
            taker_fee += fee
            taker_count += 1
        if str(order.get("trade_side") or "").lower() != "close":
            continue
        close_count += 1
        pnl = close_realized(order)
        if pnl is None:
            unknown_closes += 1
        else:
            realized_values.append(pnl)

    total_pnl = sum(realized_values)
    total_fee = maker_fee + taker_fee
    total_net = total_pnl - total_fee
    wins = [p for p in realized_values if p > 1e-12]
    losses = [p for p in realized_values if p < -1e-12]
    cumulative = 0.0
    peak = 0.0
    mdd = 0.0
    for pnl in realized_values:
        cumulative += pnl
        peak = max(peak, cumulative)
        mdd = max(mdd, peak - cumulative)
    roi_pct = (total_net / investment) * 100 if investment > 0 else 0.0
    mdd_pct = (mdd / investment) * 100 if investment > 0 else 0.0
    maker_pct = (maker_count / len(orders) * 100) if orders else 0.0
    taker_rate = 0.0006
    maker_rate = 0.0002
    fee_saved = (
        maker_fee * (taker_rate - maker_rate) / maker_rate if maker_fee > 0 else 0.0
    )
    return {
        "fill_count": len(orders),
        "close_count": close_count,
        "priced_closes": len(realized_values),
        "unknown_closes": unknown_closes,
        "win_count": len(wins),
        "loss_count": len(losses),
        "win_rate_pct": (len(wins) / len(realized_values) * 100) if realized_values else 0.0,
        "total_pnl": round(total_pnl, 4),
        "total_fee": round(total_fee, 4),
        "total_net_pnl": round(total_net, 4),
        "roi_pct": round(roi_pct, 2),
        "mdd_pct": round(mdd_pct, 2),
        "maker_count": maker_count,
        "taker_count": taker_count,
        "maker_pct": round(maker_pct, 1),
        "maker_fee": round(maker_fee, 4),
        "taker_fee": round(taker_fee, 4),
        "fee_saved_est": round(fee_saved, 4),
        "net_pnl_series": realized_values,
    }
