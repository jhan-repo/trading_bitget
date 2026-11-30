# Bitget UTA API 참조

> 공식 문서: https://www.bitget.com/docs/uta/Introduction
> **UTA(Unified Trading Account) 전용** — 클래식(Classic) 계정은 지원하지 않는다.
> 시작 시 UTA 계정이 아니면 명확한 오류 메시지와 함께 엔진이 시작되지 않는다.

## 계정 설정

| 항목 | 값 | 비고 |
|------|-----|------|
| 계정 타입 | UTA | 스팟·마진·선물 통합 |
| 포지션 모드 | `hedge_mode` | 롱·숏 동시 보유 필수 |
| 마진 모드 | `isolated` | 격리 마진 (최대 손실 30% 제한) |
| instType | `usdt-futures` | Crypto 선물 및 TradFi Perps 동일 |

## WebSocket 채널

### 1. ticker 채널 (실시간 P&L, 200ms)
```json
{
  "op": "subscribe",
  "args": [{"instType": "usdt-futures", "topic": "ticker", "symbol": "TQQQ"}]
}
```
- 푸시 주기: **200ms** (거래·호가 변경 시)
- 주요 필드: `lastPrice`, `markPrice`, `bid1Price`, `ask1Price`, `fundingRate`

### 2. kline 채널 (봉 완성 시, 전략 신호용)
```json
{
  "op": "subscribe",
  "args": [{"instType": "usdt-futures", "topic": "kline", "symbol": "TQQQ", "interval": "15m"}]
}
```
- 거래 발생 시 1초 1회 푸시, 거래 없으면 해당 간격 종료 시 푸시
- 2026-11-17 이후: 구독 후 snapshot 없음, `update` 만 수신 → 초기 데이터는 REST 사용

### 3. order 채널 (체결·취소 즉시, 그리드 관리)
```json
{
  "op": "subscribe",
  "args": [{"instType": "UTA", "topic": "order"}]
}
```
- 단일 채널로 스팟·마진·선물 전체 주문 이벤트 수신
- 주요 필드: `orderId`, `orderStatus`, `holdSide`, `avgPrice`, `feeDetail`

### 4. 주문 전송 전용 연결 (private / trade) — `core/exchange/bitget_ws_trade.py`

연결을 역할별로 분리한다. 시세·체결 푸시가 주문 전송 지연에 섞이지 않게 **주문 전용 연결을 따로** 둔다.

| 연결 | 용도 | 구현 |
|------|------|------|
| public | ticker·kline 수신 | `bitget_ws.py` (ccxt.pro) |
| private (구독) | `order` 채널 체결·취소 이벤트 수신 | `bitget_ws.py` (ccxt.pro) |
| private (trade) | **주문 전송 전용** — 로그인 후 `place-order` 만 전송, 구독 없음 | `bitget_ws_trade.py` |

- URL: 실운영 `wss://ws.bitget.com/v3/ws/private`, 데모 `wss://wspap.bitget.com/v3/ws/private` (UTA 전용)
- 로그인: `op: login`, 서명 = `base64(HMAC-SHA256(secret, timestamp + "GET" + "/user/verify"))`
- 주문: `{"op":"trade","id":..,"category":"usdt-futures","topic":"place-order","args":[{symbol,orderType,qty,side,posSide,clientOid,price?,timeInForce?}]}`
  - 헤지 모드: 롱 진입 `buy+long`, 숏 진입 `sell+short`, 롱 청산 `sell+long`, 숏 청산 `buy+short`
  - ACK(`code:"0"`)는 **접수만** 의미한다. 체결·수수료는 REST `fetch_order` 로 확정 (기존과 동일)
- 연결은 미리 맺어 두고 15초마다 `ping`/`pong`, 끊기면 지수 백오프(0.5→5초)로 재연결

**안전 규칙**
| 상황 | 동작 |
|------|------|
| WS 미연결·로그인 전·응답 끊김 | 아무것도 보내지 않고 **REST 로 전송** |
| 거래소가 명확히 거절(예: 증거금 부족) | 오류로 처리 — 같은 주문을 REST 로 다시 보내지 않음 |
| ACK 시간초과·전송 중 끊김·`40010/40725/45001` (결과 불명) | `clientOid` 로 거래소 조회 → 있으면 그 주문 사용 |
| ↳ 조회해도 없음 + **진입** 주문 | 재전송하지 않음(이중 진입 방지) → 거래소 포지션 즉시 재동기화 |
| ↳ 조회해도 없음 + **청산** 주문 | 같은 `clientOid` 로 REST 재전송 (포지션 보호 우선) |

- 모든 주문 ACK 왕복 시간(ms)이 로그에 남는다: `WS 주문 ACK 23ms ...`
- 설정 `execution.ws_order: false` 로 끄면 항상 REST 로 주문한다.
- 취소(`cancel`)는 지연에 덜 민감해 REST 를 쓴다.

## 지원 타임프레임

| 구분 | Crypto 선물 | TradFi (TQQQ 등) |
|------|------------|-----------------|
| 네이티브 kline | `1m` `3m` `5m` `15m` `30m` `1H` `4H` `6H` `12H` `1D` | `1m` `5m` `15m` `1H` `4H` `1D` |
| 커스텀 (CandleBuilder) | `10m` `20m` 등 비표준 | 동일 |

> TradFi에서 `10m`은 kline 미지원 → ticker(200ms)로 CandleBuilder 조립

## 주문 파라미터 (hedge_mode)

UTA(v3) 형식. 마진 모드는 `set-leverage`의 `marginMode`로 정하고, 2026-05 이후 주문에 `marginMode`가 없으면 교차로 접수되므로 주문에도 같은 값을 싣는다.

```python
# 롱 추가 진입 (Maker 보장)
{
    "category":    "usdt-futures",
    "symbol":      "BTCUSDT",
    "side":        "buy",
    "posSide":     "long",        # 헤지 모드: 방향 명시
    "orderType":   "limit",
    "timeInForce": "post_only",   # Maker 0.02% 보장
    "price":       "72450.0",
    "qty":         "0.0144",
    "clientOid":   "tb_...",      # 이 봇의 주문 식별자 (접두사 tb_)
}

# 긴급 청산 fallback
{
    "orderType":   "market",
    "timeInForce": "ioc",         # 즉시 미체결 취소
}
```

### timeInForce 선택 기준
| 값 | 용도 | 수수료 |
|----|------|--------|
| `post_only` | 그리드 추가 진입 (Maker 보장) | 0.02% |
| `gtc` | 일반 지정가 | 0.02% |
| `ioc` | 긴급 청산, 즉시 미체결 취소 | 0.06% |
| `market` | 강제 손절, 바스켓 청산 | 0.06% |

## 수수료

| 주문 유형 | 수수료 | 비고 |
|-----------|--------|------|
| Maker (limit/post_only) | **0.02%** | 그리드 추가 진입 목표 |
| Taker (market) | **0.06%** | 긴급 청산 fallback |
| 절감 비율 | **3배** | 추가 진입 100회 기준 큰 차이 |

## TradFi Perps 주의사항

- **거래 시간**: 미국 증시 시간 기준 (24시간 아님) → 장외 시간 지정가 미체결 가능
- **유동성**: Crypto보다 낮아 슬리피지·미체결 위험 → 장외 신규 진입 자동 중단 옵션 필요
- **TQQQ**: 기초 ETF 자체 3배 레버리지 → 선물 레버리지 추가 시 변동성 극대화
- `rTokenTimeInForce`: TradFi 전용 필드 (`gtd`=당일 세션 유효, `gtc`=90일)

## ccxt.pro 사용 시 채널 매핑

```python
import ccxt.pro as ccxtpro

exchange = ccxtpro.bitget({
    "apiKey": ..., "secret": ..., "password": ...,
    "options": {"defaultType": "swap"}
})

# ticker
await exchange.watch_ticker("TQQQ/USDT:USDT")

# kline
await exchange.watch_ohlcv("TQQQ/USDT:USDT", "15m")

# orders
await exchange.watch_orders()
```
