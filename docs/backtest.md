# 백테스트 엔진

> 파일 위치: `backtest/engine.py`, `backtest/metrics.py`

## 개요

과거 OHLCV 데이터를 시간순으로 재생하여 전략 로직을 동일하게 실행하고 성과를 측정.  
실거래 엔진과 **동일한 전략 클래스**를 사용하되 `paper_mode=True` + 과거 데이터 피드로 대체.

## 데이터 수집 (`core/data/historical.py`)

### 수집 흐름

```
Bitget REST API (OHLCV)
  → 최대 200봉 단위 페이지네이션
  → SQLite candles 테이블 저장
  → 중복 ts 무시 (UNIQUE 제약)
```

### 지원 interval별 최대 수집 기간

| interval | Bitget 제공 기간 | 비고 |
|----------|---------------|------|
| 1m | 최근 30일 내외 | 용량 주의 |
| 5m | 최근 90일 내외 | |
| 15m | 최근 180일 내외 | |
| 1H | 최근 1년 | 권장 |
| 4H | 최근 2년 | |
| 1D | 최근 5년+ | |

### 커스텀 interval 처리

Bitget에서 미지원 interval(예: 10m)은 소단위 봉에서 재집계:
```python
# 10m = 1m 봉 10개 집계
def resample_candles(df, source_interval, target_interval):
    return df.resample(target_interval).agg({
        'open':  'first',
        'high':  'max',
        'low':   'min',
        'close': 'last',
        'volume':'sum'
    })
```

## 백테스트 엔진 (`backtest/engine.py`)

### 실행 흐름

```
1. DB에서 OHLCV 로드 (시작~종료 기간, interval)
2. 설정 로드 (settings.yaml 또는 UI 입력값)
3. 전략 인스턴스 생성 (paper_mode=True)
4. 봉 단위 순서대로 피드:
   ├─ ticker 시뮬: 봉 내 고·저·종가를 200ms 간격 tick으로 분해 (옵션)
   ├─ kline 완성 이벤트 발생
   └─ 전략 로직 실행 → 가상 주문 처리
5. 결과 수집 → metrics 계산 → DB 저장
```

### 가상 주문 처리 규칙

| 주문 유형 | 체결 조건 |
|-----------|----------|
| 지정가 (limit) | 해당 봉의 고·저 범위 내 가격 → 체결 |
| 시장가 (market) | 다음 봉 시가로 즉시 체결 |
| post_only | 지정가와 동일 처리 (슬리피지 없음 가정) |

**수수료 적용**:
- Maker(limit): 0.02%
- Taker(market): 0.06%

## 성과 지표 (`backtest/metrics.py`)

| 지표 | 설명 |
|------|------|
| 총 수익 (USDT) | 실현 손익 합계 |
| 총 수수료 | Maker+Taker 수수료 합계 |
| 순 수익 | 총 수익 - 수수료 |
| 수익률 (%) | 순 수익 / 초기 투자금 |
| MDD (Max Drawdown) | 최고점 대비 최대 낙폭 |
| 샤프 비율 | 수익률 / 변동성 (연간화) |
| 승률 | 익절 바스켓 / 전체 바스켓 |
| 평균 바스켓 소요 시간 | 익절·손절 평균 사이클 시간 |
| Maker 비율 | Maker 체결 / 전체 체결 |
| 절감 수수료 | (Taker 기준 수수료) - (실제 수수료) |
| 하루 최대 방향전환 | 일별 최대 리버스 횟수 |

## UI 연동 (`ui/pages/3_backtest.py`)

### 입력 항목
- 종목, 기간 (시작~종료), interval
- 전략 파라미터 (settings 기본값 or 직접 입력)
- 수수료 최적화 여부 (Maker/Taker 비교)

### 결과 화면
- 누적 손익 곡선 (Plotly 라인 차트)
- 월별·주별 손익 히트맵
- 바스켓 사이클 목록 (익절/손절 구분)
- 수수료 절감 효과 비교 (Maker vs All-Taker)
- 파라미터별 민감도 분석 (간격%, 익절 목표% 변화)

## 백테스트 한계 및 주의사항

- **슬리피지 미반영**: 실거래에서는 지정가 미체결·가격 갭 발생 가능
- **펀딩비 미반영**: 장기 보유 시 실제 비용에 차이 발생
- **TradFi 거래시간**: 장외 시간 거래 없음 → 백테스트에서 해당 시간 봉 건너뜀
- **과최적화 주의**: 특정 기간에만 맞춰진 파라미터는 실거래에서 성능 저하 가능
