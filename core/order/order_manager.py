"""
주문 실행·추적 매니저 — 모든 주문은 실제 Bitget(실운영/데모)으로 전송된다.

체결 수량·평균가·수수료는 주문 접수 후 REST(fetch_order)로 확인한 거래소 값만 쓴다.
(모의 체결·추정 수수료 없음)
"""
from __future__ import annotations

import asyncio
import uuid
from typing import Optional, Dict, Any, Tuple

from ccxt.base.errors import OrderNotFound

from core.exchange.bitget_rest import BitgetRest
from core.exchange.order_norm import BOT_CLIENT_PREFIX, has_fill, is_terminal
from core.data import database as db
from logger import async_logger

_MARKET_POLL_TRIES = 14      # 시장가 체결 확인 최대 횟수
_POLL_DELAY = 0.25           # 초 (상한)
_FEE_RETRY_TRIES = 3         # 체결됐는데 수수료가 비어 있을 때 재조회 횟수
_NOT_FOUND_RETRIES = 5       # 접수 직후 주문 조회가 '없음'으로 나올 때(WS 주문 ACK 직후) 재조회 횟수


def _poll_delay(i: int) -> float:
    """체결 확인 대기: 초반엔 짧게(50ms→…), 이후 0.25초. 체결이 빠른 시장가의 반영 지연을 줄인다."""
    return min(_POLL_DELAY, 0.05 * (i + 1))


def _is_insufficient_margin(exc: BaseException) -> bool:
    msg = str(exc)
    return "25203" in msg or "insufficient margin" in msg.lower()


class NoPositionToClose(Exception):
    """청산 주문이 22002 로 거절됨. 포지션이 이미 없는 경우라 여기서는 오류로 남기지 않는다."""


def _is_no_position(exc: BaseException) -> bool:
    code = str(getattr(exc, "code", "") or "")
    text = str(exc)
    return code == "22002" or "22002" in text or "No position to close" in text


def _is_order_not_found(exc: BaseException) -> bool:
    if isinstance(exc, OrderNotFound):
        return True
    msg = str(exc).lower()
    return "43001" in msg or "order does not exist" in msg or "order not found" in msg


class OrderManager:
    def __init__(self, rest: BitgetRest, symbol: str, basket_id: int = 0):
        self._rest = rest
        self.symbol = symbol
        self.basket_id = basket_id

        # 이 봇이 낸 주문 → (hold_side, trade_side). WS 이벤트 필터·방향 복원용
        self._meta: Dict[str, Tuple[str, str]] = {}
        # 접수 ACK 전에 체결 푸시가 올 수 있어, 보내기 전에 clientOid 로 방향을 기억한다.
        self._by_client: Dict[str, Tuple[str, str]] = {}

        # 수수료 집계 (거래소가 알려준 값의 합)
        self.total_fee: float = 0.0
        self.maker_fee: float = 0.0
        self.taker_fee: float = 0.0

    # ── 공개 API ─────────────────────────────────────────────────────────────

    @property
    def known_ids(self) -> set:
        return set(self._meta.keys())

    async def open_long(self, qty: float, price: Optional[float] = None,
                        use_maker: bool = True) -> Dict[str, Any]:
        """롱 진입. price 가 있고 use_maker 면 post_only 지정가, 아니면 시장가."""
        return await self._place("buy", "long", "open", qty, price, use_maker)

    async def open_short(self, qty: float, price: Optional[float] = None,
                         use_maker: bool = True) -> Dict[str, Any]:
        return await self._place("sell", "short", "open", qty, price, use_maker)

    async def close_long(self, qty: float, price: Optional[float] = None,
                         use_maker: bool = False) -> Dict[str, Any]:
        """롱 청산 (기본 시장가)"""
        return await self._place("sell", "long", "close", qty, price, use_maker)

    async def close_short(self, qty: float, price: Optional[float] = None,
                          use_maker: bool = False) -> Dict[str, Any]:
        return await self._place("buy", "short", "close", qty, price, use_maker)

    async def close_all_market(self, long_qty: float,
                               short_qty: float) -> Dict[str, Any]:
        """전체 포지션 시장가 긴급 청산. 한쪽이 실패해도 다른 쪽은 계속 시도한다."""
        results: Dict[str, Any] = {}
        for key, qty, fn in (("long", long_qty, self.close_long),
                             ("short", short_qty, self.close_short)):
            if qty <= 0:
                continue
            try:
                results[key] = await fn(qty, use_maker=False)
            except NoPositionToClose:
                results[key] = None
            except Exception as exc:
                async_logger.error(f"[{self.symbol}] {key} 시장가 청산 실패: {exc}", "OrderManager")
                results[key] = None
        return results

    async def confirm(self, order_id: str, hold_side: str = "", trade_side: str = "",
                      client_oid: str = "") -> Dict[str, Any]:
        """주문 최종 상태·체결·수수료를 REST 로 확인 (WS 이벤트 처리용).

        order_id 가 장부에 없어도, 보내기 전에 적어 둔 clientOid 의 open/close 를 유지한다.
        """
        known = self._meta.get(order_id)
        if not known and client_oid:
            known = self._by_client.get(str(client_oid))
        if known and known[0] in ("long", "short") and known[1] in ("open", "close"):
            self._meta[order_id] = known
        elif hold_side in ("long", "short") and trade_side in ("open", "close"):
            self._meta[order_id] = (hold_side, trade_side)
        return await self._settle(order_id, wait_terminal=False)

    async def cancel(self, order_id: str) -> bool:
        return await self._rest.cancel_order(order_id, self.symbol)

    async def record(self, order: Dict[str, Any]) -> None:
        """확정된 체결 주문을 DB 에 기록하고 수수료를 집계한다 (주문당 1회 호출).

        수수료 집계는 DB I/O 보다 먼저 해서, await 양보 중에도 메모리 집계가 비지 않게 한다.
        """
        order = {**order, "basket_id": self.basket_id}
        fee = float(order.get("fee") or 0)
        self.total_fee += fee
        if order.get("is_maker"):
            self.maker_fee += fee
        else:
            self.taker_fee += fee
        try:
            await db.insert_order(order)
        except Exception as exc:
            async_logger.error(f"주문 DB 기록 실패: {exc}", "OrderManager")

    # ── Internal ─────────────────────────────────────────────────────────────

    async def _place(self, side: str, hold_side: str, trade_side: str,
                     qty: float, price: Optional[float],
                     use_maker: bool) -> Dict[str, Any]:
        client_oid = f"{BOT_CLIENT_PREFIX}{uuid.uuid4().hex[:12]}"
        # ACK 를 기다리는 동안 체결 푸시가 먼저 올 수 있다. 방향을 먼저 적는다.
        self._by_client[client_oid] = (hold_side, trade_side)
        order_type = "limit" if (use_maker and price is not None) else "market"
        tif = "post_only" if order_type == "limit" else "gtc"

        try:
            accepted = await self._rest.place_order(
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
        except NoPositionToClose:
            raise
        except Exception as exc:
            if trade_side == "close" and _is_no_position(exc):
                raise NoPositionToClose(str(exc)) from exc
            async_logger.error(
                f"[{self.symbol}] 주문 거부/오류 {hold_side} {trade_side} "
                f"{order_type} qty={qty} price={price}: {exc}", "OrderManager",
            )
            if trade_side == "open" and _is_insufficient_margin(exc):
                await self._explain_insufficient_margin(qty)
            raise

        order_id = str(accepted.get("order_id") or "")
        if not order_id:
            raise RuntimeError("거래소 응답에 order_id 가 없습니다")
        self._meta[order_id] = (hold_side, trade_side)
        async_logger.info(
            f"[{self.symbol}] 주문 접수 {hold_side.upper()} {trade_side} "
            f"{order_type} qty={qty} price={price or 'market'} id={order_id}",
            "OrderManager",
        )

        order = await self._settle(order_id, wait_terminal=(order_type == "market"))
        order["client_oid"] = order.get("client_oid") or client_oid
        return order

    async def _explain_insufficient_margin(self, qty: float) -> None:
        """증거금 부족(25203) 시 계좌 잔고를 조회해 원인 파악용 로그를 남긴다."""
        try:
            bal = await self._rest.fetch_balance()
            where = "데모" if getattr(self._rest, "demo", False) else "실운영"
            others = [c for c in (bal.get("coins") or []) if c.get("coin") != "USDT"]
            if others:
                async_logger.error(
                    f"[{self.symbol}] USDT 외 잔고 보유 코인: "
                    + ", ".join(f"{c['coin']} {c['total']:.2f}" for c in others),
                    "OrderManager",
                )
            async_logger.error(
                f"[{self.symbol}] 증거금 부족 — {where} 계좌 USDT 총액={float(bal.get('total') or 0):.2f} "
                f"가용={float(bal.get('free') or 0):.2f} 사용중={float(bal.get('used') or 0):.2f}. "
                f"필요 증거금 ≈ 수량({qty}) × 가격 ÷ 레버리지. "
                "가용이 0 이면 데모 자산 충전(Bitget 데모 모드 → 자산 → 충전) 또는 "
                "자금 계정을 선물/UTA 계정으로 이체하세요. 가용이 충분하면 레버리지를 올리거나 "
                "최초 진입 랏을 줄이세요.",
                "OrderManager",
            )
        except Exception as exc:
            async_logger.warning(f"증거금 부족 원인 조회 실패(잔고 조회 오류): {exc}", "OrderManager")

    async def _settle(self, order_id: str, wait_terminal: bool) -> Dict[str, Any]:
        """거래소에서 주문을 조회해 확정 값을 만든다."""
        hold_side, trade_side = self._meta.get(order_id, ("", ""))
        tries = _MARKET_POLL_TRIES if wait_terminal else 1
        missing_left = _NOT_FOUND_RETRIES
        order: Dict[str, Any] = {}
        i = 0
        while True:
            try:
                order = await self._rest.fetch_order(
                    order_id, self.symbol, hold_side=hold_side, trade_side=trade_side
                )
            except Exception as exc:
                # WS 로 막 접수한 주문은 조회 API 에 반영되기 전일 수 있다 — 잠시 뒤 다시 본다
                if missing_left > 0 and _is_order_not_found(exc):
                    missing_left -= 1
                    await asyncio.sleep(_poll_delay(_NOT_FOUND_RETRIES - missing_left))
                    continue
                raise
            if is_terminal(order) or i >= tries - 1:
                break
            await asyncio.sleep(_poll_delay(i))
            i += 1

        if is_terminal(order) and has_fill(order) and float(order.get("fee") or 0) <= 0:
            for _ in range(_FEE_RETRY_TRIES):
                await asyncio.sleep(_POLL_DELAY * 2)
                again = await self._rest.fetch_order(
                    order_id, self.symbol, hold_side=hold_side, trade_side=trade_side
                )
                if float(again.get("fee") or 0) > 0:
                    order = again
                    break
            if float(order.get("fee") or 0) <= 0:
                try:
                    fee = await self._rest.fetch_order_fee(
                        order_id, self.symbol, int(order.get("created_at") or 0) - 60_000
                    )
                    if fee > 0:
                        order["fee"] = fee
                except Exception as exc:
                    async_logger.warning(f"체결 내역 수수료 조회 실패: {exc}", "OrderManager")
            if float(order.get("fee") or 0) <= 0:
                async_logger.warning(
                    f"[{self.symbol}] 주문 {order_id} 수수료를 거래소에서 확인하지 못했습니다 (0 으로 기록)",
                    "OrderManager",
                )
        order["basket_id"] = self.basket_id
        return order
