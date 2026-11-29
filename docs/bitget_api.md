# Bitget UTA API 참조

> 공식 문서: https://www.bitget.com/docs/uta/Introduction
> **UTA(Unified Trading Account) 사용 권장** — Classic Account는 유지보수 모드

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

## 지원 타임프레임

| 구분 | Crypto 선물 | TradFi (TQQQ 등) |
|------|------------|-----------------|
| 네이티브 kline | `1m` `3m` `5m` `15m` `30m` `1H` `4H` `6H` `12H` `1D` | `1m` `5m` `15m` `1H` `4H` `1D` |
| 커스텀 (CandleBuilder) | `10m` `20m` 등 비표준 | 동일 |

> TradFi에서 `10m`은 kline 미지원 → ticker(200ms)로 CandleBuilder 조립

## 주문 파라미터 (hedge_mode)

```python
# 롱 추가 진입 (Maker 보장)
{
    "symbol":      "TQQQ",
    "side":        "buy",
    "tradeSide":   "open",
    "holdSide":    "long",
    "orderType":   "limit",
    "timeInForce": "post_only",   # Maker 0.02% 보장
    "price":       "72.45",
    "size":        "0.0144",
    "marginMode":  "isolated",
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
