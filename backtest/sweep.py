"""
그리드 간격 스윕. 실전 설정 파일을 바꾸지 않는다.

base_interval 만 불리한 쪽 추가 간격이다. 각 조합의 결과는 인샘플 비교용이며
기본값(0.06)을 여기서 고르지 않는다.
"""
from __future__ import annotations

import copy
from typing import Any, Dict, List, Optional, Sequence

from backtest.engine import BacktestEngine
from strategies.strategy_01_grid_martingale.grid_interval import price_pct


async def sweep_grid(
    candles: List[Dict],
    config: Dict[str, Any],
    intervals: Sequence[float],
    expand_ratios: Optional[Sequence[float]] = None,
    lot_multipliers: Optional[Sequence[float]] = None,
) -> List[Dict[str, Any]]:
    """간격·확대배수·랏 배수를 바꿔 같은 봉을 반복한다. 파일을 쓰지 않는다."""
    ratios = list(expand_ratios) if expand_ratios else [None]
    lots = list(lot_multipliers) if lot_multipliers else [None]
    leverage = int(config.get("leverage", 10))
    rows: List[Dict[str, Any]] = []
    for interval in intervals:
        for ratio in ratios:
            for lot in lots:
                cfg = copy.deepcopy(config)
                grid = dict(cfg.get("grid") or {})
                grid["base_interval"] = float(interval)
                if ratio is not None:
                    grid["expand_ratio"] = float(ratio)
                if lot is not None:
                    grid["lot_multiplier"] = float(lot)
                cfg["grid"] = grid
                engine = BacktestEngine(cfg)
                result = await engine.run_candles(candles)
                rows.append({
                    "base_interval": float(interval),
                    "account_loss_pct": float(interval) * 100.0,
                    "price_pct": price_pct(float(interval), leverage) * 100.0,
                    "expand_ratio": float(grid.get("expand_ratio", 1.1)),
                    "lot_multiplier": float(grid.get("lot_multiplier", 1.2)),
                    "net_pnl": float(result.get("total_net_pnl") or 0.0),
                    "fees": float(result.get("total_fee") or 0.0),
                    "max_dd_pct": float(result.get("mdd_pct") or 0.0),
                    "add_count": int(result.get("add_count") or 0),
                    "trade_count": int(result.get("total_entries") or result.get("add_count") or 0),
                    "both_side_pct": float(result.get("both_side_pct") or 0.0),
                    "net_flipped": bool(result.get("net_flipped")),
                    "status": result.get("status") or "",
                })
    return rows
