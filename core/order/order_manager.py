"""
주문 실행·추적 매니저
실거래 / 모의매매 모드 통합 처리
"""
from __future__ import annotations

import time
import uuid
from typing import Optional, Dict, Any

from core.exchange.bitget_rest import BitgetRest
from core.data import database as db
from logger import async_logger


class OrderManager:
    def __init__(self, rest: BitgetRest, symbol: str,
                 paper_mode: bool = True, basket_id: int = 0):
        self._rest = rest
        self.symbol = symbol
        self.paper_mode = paper_mode
        self.basket_id = basket_id

        # 수수료 집계
        self.total_fee: float = 0.0
        self.maker_fee: float = 0.0
        self.taker_fee: float = 0.0

    async def open_long(self, qty: float, price: Optional[float] = None,
                        use_maker: bool = True) -> Dict[str, Any]:
        """롱 진입 주문"""
        return await self._place(
            side="buy", hold_side="long", trade_side="open",
            qty=qty, price=price, use_maker=use_maker
        )

    async def open_short(self, qty: float, price: Optional[float] = None,
                         use_maker: bool = True) -> Dict[str, Any]:
        """숏 진입 주문"""
        return await self._place(
            side="sell", hold_side="short", trade_side="open",
            qty=qty, price=price, use_maker=use_maker
        )

    async def close_long(self, qty: float, price: Optional[float] = None,
                         use_maker: bool = False) -> Dict[str, Any]:
        """롱 청산 주문 (기본 market)"""
        return await self._place(
            side="sell", hold_side="long", trade_side="close",
            qty=qty, price=price, use_maker=use_maker
        )

    async def close_short(self, qty: float, price: Optional[float] = None,
                          use_maker: bool = False) -> Dict[str, Any]:
        """숏 청산 주문"""
        return await self._place(
            side="buy", hold_side="short", trade_side="close",
            qty=qty, price=price, use_maker=use_maker
        )

    async def close_all_market(self, long_qty: float,
                               short_qty: float) -> Dict[str, Any]:
        """전체 포지션 시장가 긴급 청산"""
        results = {}
        if long_qty > 0:
            results["long"] = await self.close_long(long_qty, use_maker=False)
        if short_qty > 0:
            results["short"] = await self.close_short(short_qty, use_maker=False)
        return results

    # ── Internal ─────────────────────────────────────────────────────────────

    async def _place(self, side: str, hold_side: str, trade_side: str,
                     qty: float, price: Optional[float],
                     use_maker: bool) -> Dict[str, Any]:
        client_oid = f"tb_{uuid.uuid4().hex[:12]}"
        now_ms = int(time.time() * 1000)

        order_type = "limit" if (use_maker and price is not None) else "market"
        tif = "post_only" if (use_maker and order_type == "limit") else "gtc"

        if self.paper_mode:
            # 모의매매: 가상 체결 (현재가 or 지정가로 즉시 체결 가정)
            order = {
                "order_id": f"paper_{client_oid}",
                "client_oid": client_oid,
                "symbol": self.symbol,
                "side": side,
                "hold_side": hold_side,
                "trade_side": trade_side,
                "order_type": order_type,
                "tif": tif,
                "is_maker": use_maker,
                "price": price or 0.0,
                "qty": qty,
                "avg_price": price or 0.0,
                "cum_exec_qty": qty,
                "status": "filled",
                "fee": qty * (price or 0) * (0.0002 if use_maker else 0.0006),
                "fee_coin": "USDT",
                "paper_mode": True,
                "basket_id": self.basket_id,
                "created_at": now_ms,
                "updated_at": now_ms,
            }
        else:
            # 실거래
            try:
                raw = await self._rest.place_order(
                    symbol=self.symbol,
                    side=side,
                    order_type=order_type,
                    qty=qty,
                    price=price,
                    tif=tif,
                    hold_side=hold_side,
                    trade_side=trade_side,
                    client_oid=client_oid,
                )
                order = {**raw,
                         "hold_side": hold_side,
                         "trade_side": trade_side,
                         "tif": tif,
                         "is_maker": use_maker,
                         "paper_mode": False,
                         "basket_id": self.basket_id}
            except Exception as e:
                async_logger.error(f"주문 오류: {e}", "OrderManager")
                raise

        # DB 저장 (비차단)
        await db.insert_order(order)

        # 수수료 집계
        fee = float(order.get("fee", 0))
        self.total_fee += fee
        if order.get("is_maker"):
            self.maker_fee += fee
        else:
            self.taker_fee += fee

        action = "open" if trade_side == "open" else "close"
        async_logger.info(
            f"[{self.symbol}] {hold_side.upper()} {action} "
            f"qty={qty} price={price or 'market'} "
            f"{'[paper]' if self.paper_mode else ''}",
            "OrderManager"
        )
        return order
