"""주문 전용 WebSocket 클라이언트 — 로컬 가짜 Bitget 서버로 로그인·ACK·오류·재연결을 검증한다."""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Awaitable, Callable, Dict, List

import pytest
from aiohttp import WSMsgType, web

from core.exchange.bitget_ws_trade import (
    BitgetWsTrade, WsOrderRejected, WsTradeUncertain, WsTradeUnavailable, sign_login,
)

ORDER = {"symbol": "BTCUSDT", "orderType": "market", "qty": "0.0100", "side": "buy",
         "posSide": "long", "clientOid": "tb_abc123"}


class FakeBitgetServer:
    """로그인·ping 에 응답하고, 주문(trade)은 `trade_mode` 에 따라 응답한다."""

    def __init__(self) -> None:
        self.received: List[Dict[str, Any]] = []
        self.logins: List[Dict[str, Any]] = []
        self.pings = 0
        self.login_ok = True
        self.trade_mode = "ok"      # ok | reject | uncertain | silent | drop | trade_event_reject

    async def handler(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            if msg.data == "ping":
                self.pings += 1
                await ws.send_str("pong")
                continue
            m = json.loads(msg.data)
            self.received.append(m)
            if m["op"] == "login":
                self.logins.append(m)
                if self.login_ok:
                    await ws.send_json({"event": "login", "code": 0})
                else:
                    await ws.send_json({"event": "error", "code": 30015, "msg": "Invalid sign"})
            elif m["op"] == "trade":
                await self._on_trade(ws, m)
        return ws

    async def _on_trade(self, ws: web.WebSocketResponse, m: Dict[str, Any]) -> None:
        mode = self.trade_mode
        if mode == "ok":
            await ws.send_json({
                "event": "trade", "id": m["id"], "category": m["category"], "topic": "place-order",
                "args": [{"symbol": m["args"][0]["symbol"], "orderId": "9001",
                          "clientOid": m["args"][0].get("clientOid", ""), "cTime": "1750034397008"}],
                "code": "0", "msg": "success", "ts": "1750034397076",
            })
        elif mode == "reject":
            await ws.send_json({"event": "error", "id": m["id"], "code": "40762",
                                "msg": "The order size is greater than the max open size"})
        elif mode == "trade_event_reject":
            await ws.send_json({"event": "trade", "id": m["id"], "code": "43012", "msg": "Insufficient balance"})
        elif mode == "uncertain":
            # 문서 예시처럼 id 가 숫자로 오는 경우도 매칭돼야 한다
            await ws.send_json({"event": "error", "id": int(m["id"]), "code": "40010",
                                "msg": "Request timed out"})
        elif mode == "drop":
            await ws.close()
        # silent: 응답하지 않는다


def _run_with_server(server: FakeBitgetServer,
                     scenario: Callable[[str], Awaitable[None]]) -> None:
    async def main() -> None:
        app = web.Application()
        app.router.add_get("/ws", server.handler)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = runner.addresses[0][1]
        try:
            await scenario(f"ws://127.0.0.1:{port}/ws")
        finally:
            await runner.cleanup()

    asyncio.run(main())


async def _start(url: str, **kw: Any) -> tuple[BitgetWsTrade, "asyncio.Task[None]"]:
    kw.setdefault("reconnect_min", 0.05)
    kw.setdefault("reconnect_max", 0.2)
    client = BitgetWsTrade("KEY", "SECRET", "PASS", url=url, **kw)
    task = asyncio.create_task(client.run())
    return client, task


async def _stop(client: BitgetWsTrade, task: "asyncio.Task[None]") -> None:
    await client.stop()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


def test_login_timestamp_subtracts_server_offset() -> None:
    client = BitgetWsTrade("KEY", "SECRET", "PASS", time_diff_ms=43_000)
    ts = int(client._login_timestamp())
    assert abs(ts - (time.time() - 43)) < 2


def test_login_signature_and_order_ack() -> None:
    server = FakeBitgetServer()

    async def scenario(url: str) -> None:
        client, task = await _start(url)
        try:
            assert await client.wait_ready(3.0)
            ack = await client.place_order("usdt-futures", dict(ORDER))
            assert ack["order_id"] == "9001" and ack["client_oid"] == "tb_abc123"
            assert ack["ctime"] == 1750034397008 and ack["rtt_ms"] >= 0
            assert client.stats()["sent"] == 1 and len(client.latencies_ms) == 1
        finally:
            await _stop(client, task)

        login = server.logins[0]["args"][0]
        assert login["apiKey"] == "KEY" and login["passphrase"] == "PASS"
        assert login["sign"] == sign_login("SECRET", login["timestamp"])     # 서명 규칙 (비밀키는 전송되지 않음)
        assert "SECRET" not in json.dumps(server.received)

        trade = next(m for m in server.received if m["op"] == "trade")
        assert trade["topic"] == "place-order" and trade["category"] == "usdt-futures"
        assert trade["args"] == [ORDER]

    _run_with_server(server, scenario)


def test_exchange_rejection_is_not_retryable() -> None:
    for mode in ("reject", "trade_event_reject"):
        server = FakeBitgetServer()
        server.trade_mode = mode

        async def scenario(url: str) -> None:
            client, task = await _start(url)
            try:
                assert await client.wait_ready(3.0)
                with pytest.raises(WsOrderRejected) as ei:
                    await client.place_order("usdt-futures", dict(ORDER))
                assert ei.value.code in ("40762", "43012")
            finally:
                await _stop(client, task)

        _run_with_server(server, scenario)


def test_uncertain_error_code_matches_numeric_id() -> None:
    """40010(요청 시간초과)은 실패가 아니라 '결과 불명' — clientOid 로 확인해야 한다."""
    server = FakeBitgetServer()
    server.trade_mode = "uncertain"

    async def scenario(url: str) -> None:
        client, task = await _start(url)
        try:
            assert await client.wait_ready(3.0)
            with pytest.raises(WsTradeUncertain):
                await client.place_order("usdt-futures", dict(ORDER))
        finally:
            await _stop(client, task)

    _run_with_server(server, scenario)


def test_ack_timeout_is_uncertain_and_cleans_up() -> None:
    server = FakeBitgetServer()
    server.trade_mode = "silent"

    async def scenario(url: str) -> None:
        client, task = await _start(url, ack_timeout=0.2)
        try:
            assert await client.wait_ready(3.0)
            with pytest.raises(WsTradeUncertain):
                await client.place_order("usdt-futures", dict(ORDER))
            assert client._pending == {}
            assert client.ready                     # 한 번 늦었다고 연결을 버리지는 않는다
        finally:
            await _stop(client, task)

    _run_with_server(server, scenario)


def test_not_ready_before_connect_sends_nothing() -> None:
    async def scenario() -> None:
        client = BitgetWsTrade("KEY", "SECRET", "PASS", url="ws://127.0.0.1:1/ws")
        assert not client.ready
        with pytest.raises(WsTradeUnavailable):
            await client.place_order("usdt-futures", dict(ORDER))
        assert client.stats()["sent"] == 0

    asyncio.run(scenario())


def test_login_failure_keeps_client_unavailable() -> None:
    server = FakeBitgetServer()
    server.login_ok = False

    async def scenario(url: str) -> None:
        client, task = await _start(url, login_timeout=1.0)
        try:
            assert not await client.wait_ready(0.5)
            assert not client.ready
            with pytest.raises(WsTradeUnavailable):
                await client.place_order("usdt-futures", dict(ORDER))
            assert not task.done()                  # 엔진을 죽이지 않고 계속 재시도한다
        finally:
            await _stop(client, task)

    _run_with_server(server, scenario)


def test_disconnect_mid_order_is_uncertain_then_reconnects() -> None:
    server = FakeBitgetServer()
    server.trade_mode = "drop"

    async def scenario(url: str) -> None:
        client, task = await _start(url)
        try:
            assert await client.wait_ready(3.0)
            with pytest.raises(WsTradeUncertain):
                await client.place_order("usdt-futures", dict(ORDER))

            server.trade_mode = "ok"
            for _ in range(100):                    # 재연결 + 재로그인
                if client.ready and len(server.logins) >= 2:
                    break
                await asyncio.sleep(0.05)
            assert client.ready and len(server.logins) >= 2
            ack = await client.place_order("usdt-futures", dict(ORDER))
            assert ack["order_id"] == "9001"
        finally:
            await _stop(client, task)

    _run_with_server(server, scenario)


def test_ping_keeps_connection_alive() -> None:
    server = FakeBitgetServer()

    async def scenario(url: str) -> None:
        client, task = await _start(url, ping_interval=0.1, pong_timeout=0.3)
        try:
            assert await client.wait_ready(3.0)
            await asyncio.sleep(0.6)
            assert server.pings >= 3
            assert client.ready and len(server.logins) == 1     # 끊김 없이 유지
        finally:
            await _stop(client, task)

    _run_with_server(server, scenario)
