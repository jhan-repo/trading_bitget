"""
Bitget UTA 주문 전용 WebSocket (private / trade)

연결을 역할별로 분리한다 — 서로의 지연이 섞이지 않게:
  1) public  : 시세(ticker·kline)                      → core/exchange/bitget_ws.py (ccxt.pro)
  2) private : 체결·주문 이벤트 구독(order 채널)          → core/exchange/bitget_ws.py (ccxt.pro)
  3) trade   : 주문 전송 전용 (이 모듈) — 로그인 후 place-order 만 보낸다. 구독 트래픽이 없다.

REST 는 요청마다 TLS/HTTP 오버헤드와 서명이 붙지만, 이 연결은 미리 맺어 로그인해 두므로
주문 시 JSON 한 줄을 보내고 ACK 만 기다리면 된다.

안전 원칙
- 주문 결과가 불확실하면(ACK 시간초과·연결 끊김·40010/40725/45001) 같은 주문을 무작정 다시 보내지 않는다.
  호출 측이 clientOid 로 거래소에 조회해 확정한다 (Bitget 공식 권고).
- 연결이 없거나 로그인 전·응답이 끊긴 연결이면 `ready` 가 False → 호출 측이 REST 로 보낸다.
- 이 클래스는 예외로 엔진을 죽이지 않는다 (run() 은 취소 외에는 끝나지 않고 계속 재연결한다).
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import itertools
import json
import time
from collections import deque
from typing import Any, Deque, Dict, Optional

import aiohttp

LIVE_URL = "wss://ws.bitget.com/v3/ws/private"
DEMO_URL = "wss://wspap.bitget.com/v3/ws/private"

# 공식 문서: 이 코드들은 '실패'가 아니라 '결과 미확정' — clientOid 로 주문 상태를 확인해야 한다.
UNCERTAIN_CODES = frozenset({"40010", "40725", "45001"})


class WsTradeError(Exception):
    """WS 주문 공통 예외."""


class WsTradeUnavailable(WsTradeError):
    """연결·로그인이 안 돼 아무것도 보내지 않았다 — REST 로 바로 보내도 안전하다."""


class WsTradeUncertain(WsTradeError):
    """보냈지만 결과를 모른다(시간초과·끊김 등). 주문이 거래소에 들어갔을 수 있다."""


class WsOrderRejected(WsTradeError):
    """거래소가 명확히 거절했다. 같은 주문을 REST 로 다시 보내도 의미가 없다."""

    def __init__(self, code: str, msg: str):
        super().__init__(f"{code} {msg}")
        self.code = code
        self.msg = msg


class OrderOutcomeUnknown(RuntimeError):
    """주문이 체결됐는지 확인하지 못했다. 이중 진입을 피하려고 자동 재전송하지 않았다."""


def sign_login(secret: str, timestamp: str) -> str:
    """로그인 서명: base64(HMAC-SHA256(secret, timestamp + 'GET' + '/user/verify'))."""
    digest = hmac.new(secret.encode(), f"{timestamp}GET/user/verify".encode(), hashlib.sha256).digest()
    return base64.b64encode(digest).decode()


def _log(level: str, msg: str) -> None:
    from logger import async_logger
    getattr(async_logger, level)(msg, "BitgetWsTrade")


class BitgetWsTrade:
    def __init__(
        self,
        api_key: str,
        secret: str,
        passphrase: str,
        demo: bool = False,
        url: Optional[str] = None,
        ack_timeout: float = 2.0,
        ping_interval: float = 15.0,
        pong_timeout: float = 10.0,
        connect_timeout: float = 10.0,
        login_timeout: float = 5.0,
        reconnect_min: float = 0.5,
        reconnect_max: float = 5.0,
        time_diff_ms: int = 0,
    ):
        self._api_key = api_key
        self._secret = secret
        self._passphrase = passphrase
        self.demo = demo
        self.url = url or (DEMO_URL if demo else LIVE_URL)
        self.ack_timeout = ack_timeout
        self.ping_interval = ping_interval
        self.pong_timeout = pong_timeout
        self.connect_timeout = connect_timeout
        self.login_timeout = login_timeout
        self.reconnect_min = reconnect_min
        self.reconnect_max = reconnect_max
        # 로컬 시계 − 서버 시각(ms). 로그인 timestamp(초)에서 뺀다.
        self._time_diff_ms = int(time_diff_ms)

        self._session: Optional[aiohttp.ClientSession] = None
        self._ws: Optional[aiohttp.ClientWebSocketResponse] = None
        self._logged_in = False
        self._running = False
        self._last_rx = 0.0                       # 마지막 수신(monotonic) — 죽은 연결 감지
        self._pending: Dict[str, "asyncio.Future[Dict[str, Any]]"] = {}
        self._login_future: Optional["asyncio.Future[None]"] = None
        self._ready_evt = asyncio.Event()
        self._ids = itertools.count(int(time.time() * 1000))
        self.latencies_ms: Deque[float] = deque(maxlen=200)   # 최근 주문 ACK 왕복 시간
        self.orders_sent = 0

    # ── 상태 ─────────────────────────────────────────────────────────────────

    @property
    def ready(self) -> bool:
        """지금 주문을 보낼 수 있는 상태인가 (연결·로그인·최근 수신이 모두 정상)."""
        if not self._logged_in or self._ws is None or self._ws.closed:
            return False
        return (time.monotonic() - self._last_rx) < (self.ping_interval + self.pong_timeout)

    async def wait_ready(self, timeout: float = 5.0) -> bool:
        try:
            await asyncio.wait_for(self._ready_evt.wait(), timeout)
        except asyncio.TimeoutError:
            return False
        return self.ready

    def stats(self) -> Dict[str, float]:
        lat = list(self.latencies_ms)
        return {
            "sent": float(self.orders_sent),
            "last_ms": lat[-1] if lat else 0.0,
            "avg_ms": sum(lat) / len(lat) if lat else 0.0,
            "max_ms": max(lat) if lat else 0.0,
        }

    # ── 주문 ─────────────────────────────────────────────────────────────────

    async def place_order(self, category: str, order: Dict[str, str]) -> Dict[str, Any]:
        """주문 1건 전송 후 ACK 를 기다린다.

        category: usdt-futures 등 (소문자). order: place-order args 항목 (문자열 값).
        반환: {order_id, client_oid, ctime, rtt_ms}
        예외: WsTradeUnavailable(보내지 않음) / WsTradeUncertain(결과 불명) / WsOrderRejected(거절)
        """
        if not self.ready:
            raise WsTradeUnavailable("주문 WS 가 준비되지 않았습니다")
        ws = self._ws
        assert ws is not None
        rid = str(next(self._ids))
        msg = {
            "op": "trade",
            "id": rid,
            "category": category,
            "topic": "place-order",
            "args": [order],
        }
        fut: "asyncio.Future[Dict[str, Any]]" = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        t0 = time.perf_counter()
        try:
            await ws.send_str(json.dumps(msg, separators=(",", ":")))
            self.orders_sent += 1
            resp = await asyncio.wait_for(fut, self.ack_timeout)
        except asyncio.TimeoutError:
            raise WsTradeUncertain(f"ACK 가 {self.ack_timeout:.1f}초 안에 오지 않았습니다") from None
        except WsTradeError:
            raise
        except asyncio.CancelledError:
            raise
        except Exception as exc:           # 전송 중 끊김 등 — 이미 나갔을 수 있으니 '불확실'로 취급
            raise WsTradeUncertain(f"전송/수신 오류: {exc}") from exc
        finally:
            self._pending.pop(rid, None)

        rtt_ms = (time.perf_counter() - t0) * 1000
        self.latencies_ms.append(rtt_ms)
        return self._parse_ack(resp, rtt_ms)

    @staticmethod
    def _parse_ack(resp: Dict[str, Any], rtt_ms: float) -> Dict[str, Any]:
        code = str(resp.get("code", ""))
        text = str(resp.get("msg", ""))
        if code == "0":
            args = resp.get("args") or [{}]
            first = args[0] if isinstance(args, list) and args else {}
            order_id = str((first or {}).get("orderId") or "")
            if not order_id:
                raise WsTradeUncertain("ACK 에 orderId 가 없습니다")
            return {
                "order_id": order_id,
                "client_oid": str(first.get("clientOid") or ""),
                "ctime": int(first.get("cTime") or 0) or int(time.time() * 1000),
                "rtt_ms": rtt_ms,
            }
        if not code or code in UNCERTAIN_CODES:
            raise WsTradeUncertain(f"{code or '?'} {text}")
        raise WsOrderRejected(code, text)

    # ── 연결 루프 ────────────────────────────────────────────────────────────

    async def run(self) -> None:
        """연결 유지 루프. 끊기면 지수 백오프로 재연결한다. 취소 외에는 끝나지 않는다."""
        self._running = True
        delay = self.reconnect_min
        while self._running:
            healthy = False
            try:
                healthy = await self._session_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                _log("warning", f"주문 WS 연결 오류: {exc}")
            finally:
                self._on_disconnect()
            if not self._running:
                break
            delay = self.reconnect_min if healthy else min(delay * 2, self.reconnect_max)
            await asyncio.sleep(delay)

    async def stop(self) -> None:
        self._running = False
        ws, self._ws = self._ws, None
        if ws is not None and not ws.closed:
            try:
                await ws.close()
            except Exception:
                pass
        sess, self._session = self._session, None
        if sess is not None and not sess.closed:
            try:
                await sess.close()
            except Exception:
                pass
        self._on_disconnect()

    async def _session_once(self) -> bool:
        """연결 → 로그인 → 수신/핑 루프. 세션이 정상 로그인까지 갔으면 True."""
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        ws = await asyncio.wait_for(self._session.ws_connect(self.url, heartbeat=None),
                                    self.connect_timeout)
        self._ws = ws
        self._last_rx = time.monotonic()
        reader = asyncio.create_task(self._read_loop(ws))
        pinger: Optional[asyncio.Task] = None
        logged_in = False
        try:
            await self._login(ws)
            logged_in = True
            self._logged_in = True
            self._last_rx = time.monotonic()
            self._ready_evt.set()
            _log("info", f"주문 WS 로그인 완료 ({'데모' if self.demo else '실운영'}) — 주문은 이 연결로 전송됩니다")
            pinger = asyncio.create_task(self._ping_loop(ws))
            await asyncio.wait({reader, pinger}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for t in (reader, pinger):
                if t is not None and not t.done():
                    t.cancel()
            await asyncio.gather(*(t for t in (reader, pinger) if t is not None),
                                 return_exceptions=True)
            if not ws.closed:
                try:
                    await ws.close()
                except Exception:
                    pass
        return logged_in

    def _login_timestamp(self) -> str:
        """로그인 시각(초). Bitget 허용 범위는 서버 시각 ±약 30초."""
        ms = int(time.time() * 1000) - self._time_diff_ms
        return str(ms // 1000)

    async def _login(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        loop = asyncio.get_running_loop()
        self._login_future = loop.create_future()
        ts = self._login_timestamp()
        await ws.send_str(json.dumps({
            "op": "login",
            "args": [{
                "apiKey": self._api_key,
                "passphrase": self._passphrase,
                "timestamp": ts,
                "sign": sign_login(self._secret, ts),
            }],
        }, separators=(",", ":")))
        await asyncio.wait_for(self._login_future, self.login_timeout)

    async def _ping_loop(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        while True:
            await asyncio.sleep(self.ping_interval)
            if time.monotonic() - self._last_rx > self.ping_interval + self.pong_timeout:
                _log("warning", "주문 WS 응답이 없어 재연결합니다")
                return
            await ws.send_str("ping")

    async def _read_loop(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        async for msg in ws:
            if msg.type == aiohttp.WSMsgType.TEXT:
                self._last_rx = time.monotonic()
                self._handle_text(msg.data)
            elif msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING,
                              aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                break

    def _handle_text(self, data: str) -> None:
        if data == "pong":
            return
        try:
            msg = json.loads(data)
        except ValueError:
            return
        if not isinstance(msg, dict):
            return
        event = msg.get("event")
        if event == "login":
            fut = self._login_future
            if fut is not None and not fut.done():
                if str(msg.get("code", "0")) in ("0", ""):
                    fut.set_result(None)
                else:
                    fut.set_exception(WsTradeUnavailable(
                        f"로그인 실패 {msg.get('code')} {msg.get('msg')}"))
            return
        if event in ("trade", "error"):
            rid = str(msg.get("id")) if msg.get("id") is not None else ""
            fut = self._pending.get(rid) if rid else None
            if fut is not None and not fut.done():
                fut.set_result(msg)
                return
            if event == "error" and not rid:
                # 세션 수준 오류(서명 오류 등). 로그인 대기 중이면 실패로 알린다.
                lf = self._login_future
                if lf is not None and not lf.done():
                    lf.set_exception(WsTradeUnavailable(
                        f"로그인 오류 {msg.get('code')} {msg.get('msg')}"))
                else:
                    _log("warning", f"주문 WS 오류 메시지: {msg.get('code')} {msg.get('msg')}")

    def _on_disconnect(self) -> None:
        """연결이 끝났을 때 상태 정리. 대기 중인 주문은 '결과 불명'으로 깨운다."""
        was_ready = self._logged_in
        self._logged_in = False
        self._ready_evt.clear()
        self._ws = None
        lf, self._login_future = self._login_future, None
        if lf is not None and not lf.done():
            lf.set_exception(WsTradeUnavailable("로그인 전에 연결이 끊겼습니다"))
        pending, self._pending = self._pending, {}
        for fut in pending.values():
            if not fut.done():
                fut.set_exception(WsTradeUncertain("ACK 를 받기 전에 연결이 끊겼습니다"))
        if was_ready and self._running:
            _log("warning", "주문 WS 연결이 끊겼습니다 — 재연결하는 동안 주문은 REST 로 전송됩니다")
