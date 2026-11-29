"""
백테스트 성과 지표 계산
"""
from __future__ import annotations

import math
from typing import List, Dict, Any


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
