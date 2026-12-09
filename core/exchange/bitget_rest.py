"""
Bitget REST API 클라이언트 (ccxt 기반)
초기화·계좌 조회·주문 실행 전용. 모든 주문은 실제 Bitget(실운영/데모)으로 전송된다.

- 헤지 모드(양방향) 주문: ccxt 규약대로 hedged=True, 청산은 reduceOnly=True
  (ccxt 가 Bitget 의 side 반전 규칙을 처리한다)
- UTA(통합 계정) 전용. 클래식 계정은 지원하지 않는다 (시작 시 `ensure_uta` 가 확인)
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Optional, Dict, Any, List

import ccxt.async_support as ccxt

from core.exchange.bitget_ws_trade import (
    BitgetWsTrade, OrderOutcomeUnknown, WsOrderRejected, WsTradeUncertain, WsTradeUnavailable,
)
from core.exchange.order_norm import BOT_CLIENT_PREFIX, normalize_order
from utils import api_permission as perm

# WS 주문 결과가 불확실할 때 clientOid 로 주문을 찾아보는 횟수·간격(초)
_RECOVER_TRIES = 4
_RECOVER_DELAY = 0.25
# 이 값(ms) 이상 어긋나면 시작 로그에 남긴다. Bitget 허용 범위는 약 30초.
_SKEW_WARN_MS = 5_000

_log = logging.getLogger("bitget")


class StrategyOrderMissing(Exception):
    """취소할 포지션 스탑 번호가 이미 없다 (25575). 경고는 호출 측이 포지션을 보고 결정한다."""


def _strategy_order_missing(exc: BaseException) -> bool:
    text = str(exc)
    return "25575" in text or "strategy ID could not be found" in text


def _stop_order_unchanged(exc: BaseException) -> bool:
    """Bitget 25600. 제출한 발동가가 이미 걸려 있는 스탑과 같다."""
    text = str(exc)
    return "25600" in text or "No changes made" in text


class BitgetRest:
    def __init__(self, api_key: str, secret: str, passphrase: str,
                 demo: bool = False, margin_mode: str = "isolated"):
        """
        demo=True  → Bitget 데모(샌드박스)
        demo=False → 실운영(Live)
        margin_mode: isolated(기본) / crossed
        """
        options: Dict[str, Any] = {
            "defaultType": "swap",
            "defaultSubType": "linear",
            "uta": True,                 # UTA(v3) API 로 고정
            # 서명 시각 = 로컬 시계 - timeDifference. load_markets 때도 다시 맞춘다.
            "adjustForTimeDifference": True,
        }
        self._exchange = ccxt.bitget({
            "apiKey": api_key,
            "secret": secret,
            "password": passphrase,
            "options": options,
        })
        from utils.bitget_env_check import apply_demo_mode
        apply_demo_mode(self._exchange, demo)
        self._demo = demo
        self._markets_loaded = False
        self._ws_trade: Optional[BitgetWsTrade] = None
        self._announced_skew: Optional[int] = None
        # Bitget/ccxt: isolated | crossed (설정값 isolated/cross 정규화)
        mm = (margin_mode or "isolated").lower()
        self.margin_mode: str = "isolated" if mm in ("isolated", "isolate") else "crossed"

    @property
    def demo(self) -> bool:
        return self._demo

    def attach_ws_trade(self, trader: Optional[BitgetWsTrade]) -> None:
        """주문 전용 WS 연결을 붙인다. 준비돼 있을 때만 쓰이고, 아니면 REST 로 보낸다."""
        self._ws_trade = trader

    async def load_markets(self) -> Dict[str, Any]:
        """심볼 검증·주문을 위해 마켓 목록 로드"""
        markets = await self._exchange.load_markets()
        self._markets_loaded = True
        return markets

    # ── 계정 유형 / 인증 / 권한 ───────────────────────────────────────────────

    @property
    def time_difference_ms(self) -> int:
        """로컬 시계 − Bitget 서버 시각(ms). 양수면 PC 가 빠르다."""
        options = getattr(self._exchange, "options", None) or {}
        try:
            return int(options.get("timeDifference") or 0)
        except (TypeError, ValueError):
            return 0

    async def sync_time(self) -> int:
        """공개 서버 시각으로 서명 타임스탬프를 맞춘다. 실패해도 예외를 올리지 않는다."""
        load = getattr(self._exchange, "load_time_difference", None)
        if load is None:
            return self.time_difference_ms
        try:
            diff = int(await load())
        except Exception as exc:
            _log.warning("Bitget 서버 시각을 조회하지 못했습니다. PC 시계를 그대로 사용합니다. (%s)", exc)
            return self.time_difference_ms
        if abs(diff) >= _SKEW_WARN_MS and diff != self._announced_skew:
            self._announced_skew = diff
            direction = "빠릅니다" if diff > 0 else "느립니다"
            _log.warning(
                "PC 시계가 Bitget 서버보다 %.1f초 %s. 요청 시각을 서버에 맞춰 보정합니다. "
                "Windows 시간 동기화를 권장합니다.",
                abs(diff) / 1000.0, direction,
            )
        return diff

    async def ensure_uta(self) -> None:
        """UTA 계정인지 확인한다.

        환경 불일치(30017)와 시각 오류(40008)는 계정 유형이 아니므로 따로 알린다.
        그 외 실패는 UTA 아님으로 본다.
        """
        from utils.bitget_env_check import is_env_mismatch_error, is_timestamp_error, timestamp_help
        await self.sync_time()
        last: Exception | None = None
        for attempt in range(2):
            try:
                await self._exchange.privateUtaGetV3AccountSettings()
                return
            except Exception as exc:
                if is_env_mismatch_error(exc):
                    raise
                last = exc
                if is_timestamp_error(exc) and attempt == 0:
                    await self.sync_time()
                    continue
                break
        assert last is not None
        if is_timestamp_error(last):
            raise ValueError(timestamp_help(self.time_difference_ms, last)) from last
        raise ValueError(
            "UTA(통합 계정)가 필요합니다. 이 프로그램은 클래식 계정을 지원하지 않습니다. "
            "Bitget 에서 UTA 로 업그레이드했는지, API 키가 해당 계정의 키인지 확인하세요. "
            f"(조회 오류: {last})"
        ) from last

    async def verify_credentials(self) -> None:
        """
        UTA 계정 확인 + 잔고 조회로 API 키 ↔ 환경 일치 확인.
        불일치 시 ValueError (30017 안내).
        """
        from utils.bitget_env_check import is_env_mismatch_error, mismatch_help
        try:
            await self.ensure_uta()
            await self.fetch_balance()
        except Exception as exc:
            if is_env_mismatch_error(exc):
                raise ValueError(mismatch_help(self._demo)) from exc
            raise

    async def check_permissions(self, symbol: str) -> Dict[str, Any]:
        """
        API 키가 읽기 전용인지 쓰기(주문 가능)인지 판정한다.

        1) /api/v2/spot/account/info 의 authorities 코드로 판정 (가장 정확)
        2) 위 조회가 막히면(권한·환경 문제) 존재하지 않는 주문 취소를 시도해
           권한 오류(40014)면 읽기 전용, 그 외 오류면 쓰기 권한 있음으로 본다.
           (주문이 생성·변경되지 않는 안전한 프로브)
        반환: {level, authorities, source, detail}
        """
        from utils.bitget_env_check import is_env_mismatch_error

        detail = ""
        try:
            res = await self._exchange.privateSpotGetV2SpotAccountInfo()
            data = (res or {}).get("data") or {}
            auth = perm.normalize_authorities(data.get("authorities"))
            level = perm.classify_authorities(auth)
            if level != perm.LEVEL_UNKNOWN:
                return {"level": level, "authorities": auth,
                        "source": "account_info", "detail": ""}
        except Exception as exc:
            if is_env_mismatch_error(exc):
                raise
            detail = f"account_info: {type(exc).__name__}"

        # 프로브: 존재하지 않는 주문 취소
        try:
            symbol_id = symbol
            await self._exchange.cancel_order("0", symbol_id)
            return {"level": perm.LEVEL_WRITE, "authorities": [],
                    "source": "probe", "detail": detail}
        except ccxt.PermissionDenied:
            return {"level": perm.LEVEL_READ, "authorities": [],
                    "source": "probe", "detail": detail}
        except (ccxt.AuthenticationError, ccxt.NetworkError) as exc:
            if is_env_mismatch_error(exc):
                raise
            return {"level": perm.LEVEL_UNKNOWN, "authorities": [],
                    "source": "probe", "detail": f"{detail} {type(exc).__name__}"}
        except ccxt.BaseError as exc:
            if is_env_mismatch_error(exc):
                raise
            # 주문 없음/파라미터 오류 = 권한 검사는 통과
            return {"level": perm.LEVEL_WRITE, "authorities": [],
                    "source": "probe", "detail": detail}

    @property
    def markets(self) -> Dict[str, Any]:
        return getattr(self._exchange, "markets", {}) or {}

    def amount_to_precision(self, symbol: str, qty: float) -> float:
        """주문 수량을 거래소 수량 단위로 내림(truncate)한다."""
        return float(self._exchange.amount_to_precision(symbol, qty))

    def qty_step(self, symbol: str) -> float:
        """수량 최소 단위(예: BTC 0.0001). 알 수 없으면 0."""
        market = self.markets.get(symbol) or {}
        step = float((market.get("precision") or {}).get("amount") or 0.0)
        return step if 0 < step < 1 else 0.0

    def min_amount(self, symbol: str) -> float:
        """거래소가 허용하는 최소 주문 수량 (알 수 없으면 0)."""
        market = self.markets.get(symbol) or {}
        lim = float(((market.get("limits") or {}).get("amount") or {}).get("min") or 0.0)
        # 일부 종목은 limits.min 이 비어 있고 수량 단위(precision)만 있다 — 그 단위가 사실상 최소 수량
        step = float((market.get("precision") or {}).get("amount") or 0.0)
        if 0 < step < 1:
            lim = max(lim, step)
        return lim

    # ── 계좌 ─────────────────────────────────────────────────────────────────

    async def fetch_ticker(self, symbol: str) -> Dict[str, Any]:
        """REST 시세. 웹소켓이 끊긴 동안 전략 틱을 대신한다."""
        t = await self._exchange.fetch_ticker(symbol)
        info = t.get("info") if isinstance(t.get("info"), dict) else {}
        last = float(t.get("last") or 0)
        return {
            "last_price": last,
            "mark_price": float(info.get("markPrice") or last or 0),
            "bid": float(t.get("bid") or 0),
            "ask": float(t.get("ask") or 0),
            "funding_rate": float(info.get("fundingRate") or 0),
            "ts": int(t.get("timestamp") or 0),
        }

    async def fetch_balance(self) -> Dict[str, Any]:
        """USDT 잔고 조회"""
        bal = await self._exchange.fetch_balance({"type": "swap"})
        usdt = bal.get("USDT") or {}
        # 데모 등에서 자금이 USDT 가 아닌 다른 코인(예: SUSDT)으로 잡혀 있는지 확인할 수 있게 전체 코인도 돌려준다
        coins = []
        for code, v in bal.items():
            if code in ("info", "free", "used", "total", "debt", "timestamp", "datetime"):
                continue
            if isinstance(v, dict) and float(v.get("total") or 0) != 0:
                coins.append({"coin": code, "total": float(v.get("total") or 0),
                              "free": float(v.get("free") or 0),
                              "used": float(v.get("used") or 0)})
        return {
            "total": float(usdt.get("total") or 0.0),
            "free": float(usdt.get("free") or 0.0),
            "used": float(usdt.get("used") or 0.0),
            "coins": coins,
        }

    async def fetch_positions(self, symbol: str) -> List[Dict[str, Any]]:
        """현재 포지션 조회 (hedge mode → long/short 각각). 수량 0 은 제외."""
        raw = await self._exchange.fetch_positions([symbol])
        result = []
        for p in raw:
            qty = float(p.get("contracts") or 0)
            if qty == 0:
                continue
            side = p.get("side")
            if side not in ("long", "short"):
                continue
            result.append({
                "side": side,                           # long / short
                "qty": qty,
                "avg_price": float(p.get("entryPrice") or 0),
                "liq_price": float(p.get("liquidationPrice") or 0),
                "unrealized_pnl": float(p.get("unrealizedPnl") or 0),
                "margin": float(p.get("initialMargin") or 0),
                "leverage": float(p.get("leverage") or 1),
                "margin_mode": p.get("marginMode") or "",
            })
        return result

    # ── 주문 ─────────────────────────────────────────────────────────────────

    async def place_order(
        self,
        symbol: str,
        side: str,           # buy / sell  (청산도 자연스러운 방향: 롱 청산 = sell)
        order_type: str,     # limit / market
        qty: float,
        price: Optional[float] = None,
        tif: str = "gtc",    # post_only / gtc / ioc
        hold_side: str = "long",    # long / short  (hedge_mode)
        trade_side: str = "open",   # open / close
        reduce_only: bool = False,
        client_oid: Optional[str] = None,
    ) -> Dict[str, Any]:
        """실제 주문 전송. 반환은 정규화된 접수 결과(체결 정보는 fetch_order 로 확인).

        주문 전용 WS(`attach_ws_trade`)가 준비돼 있으면 WS 로 보내고, 그렇지 않으면 REST 로 보낸다. WS 결과가 불확실하면 같은 주문을 무작정 다시 보내지 않고
        clientOid 로 거래소에 조회해 확정한다 (이중 체결 방지).
        """
        client_oid = client_oid or f"{BOT_CLIENT_PREFIX}{uuid.uuid4().hex[:12]}"
        ws = self._ws_trade
        if ws is not None and ws.ready:
            try:
                return await self._place_order_ws(
                    ws, symbol, side, order_type, qty, price, tif,
                    hold_side, trade_side, client_oid,
                )
            except WsTradeUnavailable as exc:
                self._warn(f"WS 주문을 쓸 수 없어 REST 로 전송합니다: {exc}")
            except WsOrderRejected as exc:
                raise ccxt.ExchangeError(f"bitget {exc.code} {exc.msg}") from exc
            except WsTradeUncertain as exc:
                found = await self._recover_order(symbol, client_oid, hold_side, trade_side)
                if found is not None:
                    self._warn(f"WS 주문 결과가 불확실했지만 거래소에서 주문을 확인했습니다: {exc}")
                    return found
                if trade_side != "close":
                    # 진입은 이중 체결(마틴게일 2배 노출)이 더 위험하다 — 다시 보내지 않고 호출 측이 포지션을 재확인한다
                    raise OrderOutcomeUnknown(
                        f"WS 주문 결과를 확인하지 못했습니다({exc}). 이중 진입을 막으려고 재전송하지 않았습니다 "
                        f"(clientOid={client_oid})"
                    ) from exc
                # 청산은 포지션 보호가 우선 — 같은 clientOid 로 REST 재전송
                self._warn(f"WS 청산 주문 결과 불명({exc}) — 같은 clientOid 로 REST 재전송합니다")
        return await self._place_order_rest(
            symbol, side, order_type, qty, price, tif,
            hold_side, trade_side, reduce_only, client_oid,
        )

    @staticmethod
    def _ws_category(market: Dict[str, Any]) -> str:
        if market.get("inverse"):
            return "coin-futures"
        return "usdc-futures" if str(market.get("quote") or "").upper() == "USDC" else "usdt-futures"

    async def _place_order_ws(
        self, ws: BitgetWsTrade, symbol: str, side: str, order_type: str, qty: float,
        price: Optional[float], tif: str, hold_side: str, trade_side: str, client_oid: str,
    ) -> Dict[str, Any]:
        """주문 전용 WS 로 전송. 요청을 만들지 못하면 WsTradeUnavailable(→ REST 가 같은 오류를 보고한다)."""
        try:
            market = self._exchange.market(symbol)
            qty_s = self._exchange.amount_to_precision(symbol, qty)
            args: Dict[str, str] = {
                "symbol": market["id"],
                "orderType": order_type,
                "qty": str(qty_s),
                "side": side,
                "posSide": hold_side,          # 헤지 모드: 방향을 명시 (청산 = 반대 side + 같은 posSide)
                "marginMode": self.margin_mode,  # 생략하면 UTA 는 교차로 접수한다
                "clientOid": client_oid,
            }
            price_s: Optional[str] = None
            if order_type == "limit":
                price_s = str(self._exchange.price_to_precision(symbol, price))
                args["price"] = price_s
                if tif == "post_only":
                    args["timeInForce"] = "post_only"
                elif tif == "ioc":
                    args["timeInForce"] = "ioc"
            category = self._ws_category(market)
        except Exception as exc:
            raise WsTradeUnavailable(f"요청 구성 실패: {exc}") from exc

        ack = await ws.place_order(category, args)
        from logger import async_logger
        async_logger.info(
            f"[{symbol}] WS 주문 ACK {ack['rtt_ms']:.0f}ms {hold_side} {trade_side} "
            f"{order_type} qty={qty_s} id={ack['order_id']}", "BitgetRest",
        )
        accepted = {
            "id": ack["order_id"],
            "clientOrderId": client_oid,
            "symbol": symbol,
            "type": order_type,
            "side": side,
            "amount": float(qty_s),
            "price": float(price_s) if price_s is not None else None,
            "status": "open",
            "filled": 0,
            "timestamp": ack["ctime"],
            "postOnly": tif == "post_only",
            "timeInForce": "po" if tif == "post_only" else (tif or "gtc"),
        }
        return normalize_order(accepted, hold_side=hold_side, trade_side=trade_side)

    async def _recover_order(self, symbol: str, client_oid: str,
                             hold_side: str, trade_side: str) -> Optional[Dict[str, Any]]:
        """clientOid 로 주문이 거래소에 있는지 확인한다. 없으면 None."""
        for i in range(_RECOVER_TRIES):
            try:
                o = await self._exchange.fetch_order(client_oid, symbol, {"clientOrderId": client_oid})
                if o and o.get("id"):
                    return normalize_order(o, hold_side=hold_side, trade_side=trade_side)
            except Exception:
                pass                            # 아직 반영 전이거나 없는 주문
            if i < _RECOVER_TRIES - 1:
                await asyncio.sleep(_RECOVER_DELAY)
        return None

    async def _place_order_rest(
        self, symbol: str, side: str, order_type: str, qty: float, price: Optional[float],
        tif: str, hold_side: str, trade_side: str, reduce_only: bool, client_oid: Optional[str],
    ) -> Dict[str, Any]:
        params: Dict[str, Any] = {
            "hedged": True,                  # 헤지 모드
            "marginMode": self.margin_mode,  # 생략하면 UTA 는 교차로 접수한다
        }
        if trade_side == "close" or reduce_only:
            params["reduceOnly"] = True
        if tif == "post_only":
            params["postOnly"] = True
        elif tif == "ioc":
            params["timeInForce"] = "IOC"
        if client_oid:
            params["clientOrderId"] = client_oid

        order = await self._exchange.create_order(
            symbol=symbol,
            type=order_type,
            side=side,
            amount=qty,
            price=price if order_type == "limit" else None,
            params=params,
        )
        return normalize_order(order, hold_side=hold_side, trade_side=trade_side)

    async def cancel_order(self, order_id: str, symbol: str) -> bool:
        try:
            await self._exchange.cancel_order(order_id, symbol)
            return True
        except Exception:
            return False

    async def cancel_bot_orders(self, symbol: str) -> int:
        """이 봇이 낸(clientOid 접두사 tb_) 미체결 주문만 취소 — 수동 주문은 건드리지 않는다."""
        open_orders = await self._exchange.fetch_open_orders(symbol)
        count = 0
        for o in open_orders:
            if str(o.get("clientOrderId") or "").startswith(BOT_CLIENT_PREFIX):
                if await self.cancel_order(o["id"], symbol):
                    count += 1
        return count

    async def fetch_order(self, order_id: str, symbol: str,
                          hold_side: str = "", trade_side: str = "") -> Dict[str, Any]:
        o = await self._exchange.fetch_order(order_id, symbol)
        return normalize_order(o, hold_side=hold_side, trade_side=trade_side)

    async def fetch_order_fee(self, order_id: str, symbol: str,
                              since_ms: Optional[int] = None) -> float:
        """체결 내역(fills)에서 해당 주문의 수수료 합계(양수). 못 찾으면 0."""
        since = since_ms if since_ms else int(time.time() * 1000) - 5 * 60_000
        trades = await self._exchange.fetch_my_trades(symbol, since=since, limit=100)
        total = 0.0
        for t in trades:
            if str(t.get("order") or "") != str(order_id):
                continue
            fee = t.get("fee") or {}
            total += abs(float(fee.get("cost") or 0))
        return total

    # ── 계정 설정 ─────────────────────────────────────────────────────────────

    @staticmethod
    def _normalize_margin_mode(margin_mode: Optional[str]) -> str:
        mm = (margin_mode or "isolated").lower()
        return "crossed" if mm in ("cross", "crossed") else "isolated"

    def _futures_symbol_id(self, symbol: str) -> str:
        markets = getattr(self._exchange, "markets", None) or {}
        found = markets.get(symbol) or {}
        if found.get("id"):
            return str(found["id"])
        market_fn = getattr(self._exchange, "market", None)
        if market_fn is not None:
            try:
                return str(market_fn(symbol)["id"])
            except Exception:
                pass
        return symbol.split(":")[0].replace("/", "")

    async def set_margin_mode(self, symbol: str,
                              margin_mode: Optional[str] = None) -> bool:
        """격리/교차 마진 모드를 기억한다. UTA 는 별도의 마진 모드 변경 API 가 없어
        실제 적용은 `set_leverage` 의 marginMode 로 한다."""
        self.margin_mode = self._normalize_margin_mode(margin_mode or self.margin_mode)
        return True

    async def set_leverage(self, symbol: str, leverage: int,
                           margin_mode: Optional[str] = None) -> bool:
        mm = self._normalize_margin_mode(margin_mode or self.margin_mode)
        self.margin_mode = mm
        # ccxt set_leverage 는 coin=USDT 를 같이 넣는다. 그러면 선물 심볼 마진 모드가
        # 바뀌지 않고 성공만 돌아온다. 헤지에서 posSide 만 나누면
        # 25200 afterLong/afterShort none 이다.
        # 같은 배수면 leverage + marginMode 한 요청이 맞고, 거래소가 양쪽 레버리지를
        # 요구할 때만 long/short 를 다시 보낸다.
        lev = str(int(leverage))
        symbol_id = self._futures_symbol_id(symbol)
        base = {
            "category": "USDT-FUTURES",
            "symbol": symbol_id,
            "marginMode": mm,
            "leverage": lev,
        }
        bodies = [base]
        if mm == "isolated":
            bodies.append({**base, "longLeverage": lev, "shortLeverage": lev})
        post = getattr(self._exchange, "privateUtaPostV3AccountSetLeverage", None)
        if post is None:
            self._warn(f"레버리지 설정 실패({lev}x, {mm}): UTA set-leverage 를 호출할 수 없습니다")
            return False
        accepted = False
        last = ""
        for body in bodies:
            try:
                res = await post(body)
            except Exception as exc:
                last = str(exc)
                self._warn(f"레버리지 설정 실패({lev}x, {mm}): {exc}")
                if accepted:
                    return True
                if "25200" in last or "afterLong" in last or "afterShort" in last:
                    continue
                return False
            code = str((res or {}).get("code") or "00000")
            if code not in ("00000", "0"):
                last = str(res)
                self._warn(f"레버리지 설정 실패({lev}x, {mm}): {res}")
                if accepted:
                    return True
                if code == "25200":
                    continue
                return False
            accepted = True
            actual = await self.fetch_margin_mode(symbol)
            if actual == mm or actual is None:
                return True
        # 계정 심볼 설정이 그대로여도 주문 marginMode 는 요청값으로 접수한다.
        if accepted:
            actual = await self.fetch_margin_mode(symbol)
            if actual and actual != mm:
                self._warn(
                    f"계정 마진 설정은 {actual} 입니다. 주문은 요청한 {mm} 로 접수합니다."
                )
            return True
        return False

    async def fetch_margin_mode(self, symbol: str) -> Optional[str]:
        """거래소에 실제로 설정된 심볼의 마진 모드('isolated'|'crossed'). 못 구하면 None."""
        try:
            res = await self._exchange.privateUtaGetV3AccountSettings()
            market_id = (self.markets.get(symbol) or {}).get("id") or ""
            for c in (res.get("data") or {}).get("symbolConfigList") or []:
                if c.get("symbol") == market_id and str(c.get("category", "")).upper() == "USDT-FUTURES":
                    mm = str(c.get("marginMode") or "").lower()
                    return "isolated" if mm.startswith("isolated") else "crossed" if mm else None
        except Exception as exc:
            self._warn(f"마진 모드 조회 실패: {exc}")
        return None

    async def fetch_position_mode(self) -> Optional[str]:
        """계좌 holdMode. 'hedge_mode' | 'one_way_mode' | None(조회 실패)."""
        try:
            res = await self._exchange.privateUtaGetV3AccountSettings()
            mode = str((res.get("data") or {}).get("holdMode") or "").strip().lower()
        except Exception as exc:
            self._warn(f"포지션 모드 조회 실패: {exc}")
            return None
        if mode in ("hedge_mode", "one_way_mode"):
            return mode
        return None

    async def set_position_mode(self, symbol: str, hedge: bool = True) -> bool:
        """UTA hedge_mode 설정. 롱·숏을 동시에 두려면 필수.

        클래식 mix setPositionMode 는 UTA 에서 포지션 모드를 바꾸지 못하므로 호출하지 않는다.
        holdMode 는 계정 단위다. 포지션·미체결이 있으면 거래소가 거절한다.
        """
        _ = symbol
        want = "hedge_mode" if hedge else "one_way_mode"
        current = await self.fetch_position_mode()
        if current == want:
            return True
        post = getattr(self._exchange, "privateUtaPostV3AccountSetHoldMode", None)
        if post is None:
            self._warn("UTA set-hold-mode 를 호출할 수 없습니다")
            return False
        res: Any = None
        try:
            res = await post({"holdMode": want})
        except Exception as exc:
            self._warn(f"포지션 모드 설정 실패({want}): {exc}")
        code = str((res or {}).get("code") or "")
        actual = await self.fetch_position_mode()
        if actual == want:
            return True
        if code in ("00000", "0") and actual is None:
            self._warn("포지션 모드 요청은 성공 코드이나 재조회가 비었습니다")
            return True
        self._warn(f"헤지 모드 확인 실패: 요청={want} 조회={actual or '없음'} 응답={res}")
        return False

    @staticmethod
    def _warn(msg: str) -> None:
        from logger import async_logger
        async_logger.warning(msg, "BitgetRest")

    # ── 포지션 스탑 (UTA strategy tpsl) ──────────────────────────────────────

    _STOP_CLIENT_MARK = "tb_sl"

    def _format_price(self, symbol: str, price: float) -> str:
        fn = getattr(self._exchange, "price_to_precision", None)
        if fn is not None:
            try:
                return str(fn(symbol, price))
            except Exception:
                pass
        text = f"{float(price):.10f}".rstrip("0").rstrip(".")
        return text or "0"

    def _trigger_text(self, symbol: str, hold_side: str, price: float,
                      even_break: float = 0.0) -> str:
        """호가 단위로 맞추되, 반올림이 본전 손실 쪽으로 넘어가면 한 칸 당긴다.

        숏 스탑은 본전 이하, 롱 스탑은 본전 이상이어야 한다.
        """
        text = self._format_price(symbol, price)
        if even_break <= 0 or hold_side not in ("long", "short"):
            return text
        try:
            got = float(text)
        except ValueError:
            return text
        loss = (hold_side == "short" and got > even_break) or (
            hold_side == "long" and got < even_break
        )
        if not loss:
            return text
        # 호가 단위가 본전을 넘어가면, 본전에서 이익 쪽으로 벌려 다시 맞춘다.
        span = max(abs(even_break) * 1e-4, 1e-4)
        for _ in range(16):
            cursor = even_break - span if hold_side == "short" else even_break + span
            if cursor <= 0:
                break
            text = self._format_price(symbol, cursor)
            try:
                got = float(text)
            except ValueError:
                return text
            if hold_side == "short" and got <= even_break:
                return text
            if hold_side == "long" and got >= even_break:
                return text
            span *= 2
        return text

    def stop_trigger_price(self, symbol: str, hold_side: str, price: float,
                           even_break: float = 0.0) -> float:
        """거래소에 실리는 스탑 발동가. 호가 단위로 맞춘 숫자."""
        if price <= 0:
            return 0.0
        try:
            return float(self._trigger_text(symbol, hold_side, price, even_break))
        except (TypeError, ValueError):
            return float(price)

    @staticmethod
    def _strategy_rows(payload: Any) -> List[Dict[str, Any]]:
        if isinstance(payload, list):
            return [row for row in payload if isinstance(row, dict)]
        if isinstance(payload, dict):
            rows = payload.get("list") or payload.get("data") or []
            if isinstance(rows, list):
                return [row for row in rows if isinstance(row, dict)]
        return []

    def _check_strategy(self, res: Any, what: str) -> Dict[str, Any]:
        if not isinstance(res, dict):
            raise RuntimeError(f"{what} 응답이 없습니다")
        code = str(res.get("code") or "00000")
        if code not in ("00000", "0"):
            raise RuntimeError(str(res.get("msg") or res))
        data = res.get("data")
        return data if isinstance(data, dict) else {}

    async def place_position_stop(
        self,
        symbol: str,
        hold_side: str,
        trigger_price: float,
        client_oid: str,
        even_break: float = 0.0,
    ) -> Dict[str, Any]:
        """헤지 격리 포지션의 한쪽만 닫는 reduce-only 스탑.

        UTA `POST /api/v3/trade/place-strategy-order` type=tpsl, tpslMode=full.
        익절은 넣지 않는다. 숏은 buy+posSide=short, 롱은 sell+posSide=long.
        """
        if hold_side not in ("long", "short") or trigger_price <= 0:
            raise ValueError("포지션 스탑 방향 또는 가격이 없습니다")
        post = getattr(self._exchange, "privateUtaPostV3TradePlaceStrategyOrder", None)
        if post is None:
            raise RuntimeError("UTA place-strategy-order 를 호출할 수 없습니다")
        symbol_id = self._futures_symbol_id(symbol)
        trigger = self._trigger_text(symbol, hold_side, trigger_price, even_break)
        body = {
            "category": "USDT-FUTURES",
            "symbol": symbol_id,
            "type": "tpsl",
            "tpslMode": "full",
            "marginMode": self.margin_mode,
            "posSide": hold_side,
            "side": "sell" if hold_side == "long" else "buy",
            "reduceOnly": "yes",
            "stopLoss": trigger,
            "slTriggerBy": "market",
            "slOrderType": "market",
            "clientOid": client_oid,
        }
        res = await post(body)
        data = self._check_strategy(res, "포지션 스탑")
        return {
            "order_id": str(data.get("orderId") or ""),
            "client_oid": str(data.get("clientOid") or client_oid),
            "trigger_price": float(trigger),
            "body": body,
        }

    async def modify_position_stop(
        self,
        symbol: str,
        order_id: str,
        trigger_price: float,
        client_oid: str = "",
        hold_side: str = "",
        even_break: float = 0.0,
    ) -> bool:
        """걸려 있는 스탑의 발동가만 바꾼다. 수량은 전량 모드라 다시 넣지 않는다."""
        post = getattr(self._exchange, "privateUtaPostV3TradeModifyStrategyOrder", None)
        if post is None or trigger_price <= 0 or not (order_id or client_oid):
            return False
        trigger = self._trigger_text(symbol, hold_side or "short", trigger_price, even_break)
        body: Dict[str, Any] = {
            "stopLoss": trigger,
            "slTriggerBy": "market",
            "slOrderType": "market",
        }
        if order_id:
            body["orderId"] = order_id
        if client_oid:
            body["clientOid"] = client_oid
        try:
            res = await post(body)
        except Exception as exc:
            # 25600: 호가로 맞춘 발동가가 이미 걸려 있다. 실패가 아니다.
            if _stop_order_unchanged(exc):
                return True
            raise
        if isinstance(res, dict) and str(res.get("code") or "") == "25600":
            return True
        self._check_strategy(res, "포지션 스탑 수정")
        return True

    async def cancel_position_stop(self, order_id: str = "", client_oid: str = "") -> bool:
        post = getattr(self._exchange, "privateUtaPostV3TradeCancelStrategyOrder", None)
        if post is None or not (order_id or client_oid):
            return False
        body: Dict[str, Any] = {}
        if order_id:
            body["orderId"] = order_id
        if client_oid:
            body["clientOid"] = client_oid
        try:
            res = await post(body)
            if isinstance(res, dict) and str(res.get("code") or "") == "25575":
                raise StrategyOrderMissing(str(res))
            self._check_strategy(res, "포지션 스탑 취소")
            return True
        except StrategyOrderMissing:
            raise
        except Exception as exc:
            if _strategy_order_missing(exc):
                raise StrategyOrderMissing(str(exc)) from exc
            self._warn(f"포지션 스탑 취소 실패: {exc}")
            return False

    async def _strategy_orders(self, kind: str, symbol: str) -> List[Dict[str, Any]]:
        name = (
            "privateUtaGetV3TradeUnfilledStrategyOrders"
            if kind == "unfilled"
            else "privateUtaGetV3TradeHistoryStrategyOrders"
        )
        get = getattr(self._exchange, name, None)
        if get is None:
            return []
        res = await get({
            "category": "USDT-FUTURES",
            "symbol": self._futures_symbol_id(symbol),
            "type": "tpsl",
        })
        if not isinstance(res, dict):
            return []
        code = str(res.get("code") or "00000")
        if code not in ("00000", "0"):
            return []
        return self._strategy_rows(res.get("data"))

    async def find_position_stop(self, symbol: str, hold_side: str) -> Optional[Dict[str, Any]]:
        """이 봇이 걸어 둔 미체결 스탑. 재시작 뒤 같은 주문을 또 넣지 않기 위해 찾는다."""
        want = self._futures_symbol_id(symbol)
        for row in await self._strategy_orders("unfilled", symbol):
            if str(row.get("posSide") or "") != hold_side:
                continue
            if str(row.get("symbol") or want) not in ("", want):
                continue
            coid = str(row.get("clientOid") or "")
            if not coid.startswith(self._STOP_CLIENT_MARK):
                continue
            try:
                price = float(row.get("stopLoss") or 0)
            except (TypeError, ValueError):
                price = 0.0
            if price <= 0:
                continue
            return {
                "order_id": str(row.get("orderId") or ""),
                "client_oid": coid,
                "trigger_price": price,
                "pos_side": hold_side,
            }
        return None

    async def position_stop_status(self, order_id: str, symbol: str = "") -> str:
        """pending | filled | cancelled | unknown.

        체결된 스탑은 히스토리 status=success 다. 자식 시장가 주문의 clientOid 는
        우리 접두사가 아닐 수 있어, 포지션이 비면 이 상태로 청산을 구분한다.
        """
        if not order_id:
            return "unknown"
        try:
            for row in await self._strategy_orders("unfilled", symbol):
                if str(row.get("orderId") or "") == order_id:
                    return "pending"
            for row in await self._strategy_orders("history", symbol):
                if str(row.get("orderId") or "") != order_id:
                    continue
                status = str(row.get("status") or "").lower()
                if status == "success":
                    return "filled"
                if status in ("cancelled", "canceled", "failed"):
                    return "cancelled"
        except Exception as exc:
            self._warn(f"포지션 스탑 상태 조회 실패: {exc}")
            return "unknown"
        return "unknown"

    # ── OHLCV ────────────────────────────────────────────────────────────────

    async def fetch_ohlcv(self, symbol: str, timeframe: str,
                          since: Optional[int] = None,
                          limit: int = 200) -> List[List]:
        """OHLCV 조회. 반환: [[ts, open, high, low, close, volume], ...]"""
        return await self._exchange.fetch_ohlcv(
            symbol, timeframe, since=since, limit=limit
        )

    # ── Utils ─────────────────────────────────────────────────────────────────

    async def close(self) -> None:
        await self._exchange.close()
