# 시스템 아키텍처

## 전체 구조

```
Bitget Exchange
  │
  ├─ WebSocket (UTA)
  │    ├─ ticker   (200ms)   → 실시간 가격·P&L
  │    ├─ kline    (봉 완성) → 전략 신호
  │    └─ order   (즉시)    → 체결·취소 감지
  │
  └─ REST API
       ├─ 초기화: 계좌·포지션 조회
       ├─ 주문: 지정가·시장가
       └─ OHLCV: 과거 데이터 수집

Trading Engine (asyncio 단일 이벤트 루프)
  │
  ├─ DataBus      : WebSocket 데이터 수신 → 공유 큐 배포
  ├─ CandleBuilder: 비표준 interval 틱→봉 조립
  ├─ StrategyMgr  : 전략 플러그인 로더·실행
  │    └─ strategy_01_grid_martingale
  │         ├─ grid_martingale.py  (P&L 기준 그리드)
  │         ├─ basket_manager.py  (익절·손절)
  │         └─ trend_detector.py  (추세 전환 3단계)
  ├─ OrderManager : 주문 실행 (지정가/시장가)
  │    └─ virtual_grid.py (내부 그리드 가격 감시)
  └─ RiskManager  : 마진 손실 한도·강제 청산

비차단 Worker (별도 asyncio Task / Thread)
  ├─ Logger Worker   : 큐 → 파일·SQLite 기록
  └─ Telegram Worker : 큐 → 알림 발송 / 명령어 polling

UI (별도 프로세스)
  └─ Streamlit (live: localhost:8501 / demo: localhost:8502)
       ├─ 엔진 상태 스냅샷 파일 폴링 (1~2초)  ← data/state_<profile>.json
       └─ SQLite 조회 (통계·백테스트)

실운영(live) / 데모(demo) = 완전히 독립된 두 인스턴스 (동시 실행 가능)
  인스턴스마다: 엔진 프로세스 · config/settings.<profile>.yaml
               data/trading_<profile>.db · logs/trading_<profile>.log
               Streamlit 포트 · state/cmd 브릿지 파일
```

## 컴포넌트 간 통신

| 발신 | 수신 | 방식 | 비고 |
|------|------|------|------|
| WebSocket | Engine | asyncio callback | 블로킹 없음 |
| Engine → Logger | Logger Worker | `asyncio.Queue.put_nowait()` | 블로킹 없음 |
| Engine → Telegram | Telegram Worker | `asyncio.Queue.put_nowait()` | 블로킹 없음 |
| Engine → UI | SharedState → `data/state_<profile>.json` | 엔진이 1초마다 스냅샷 기록 (UI는 별도 프로세스) | 프로필별 파일 |
| UI → Engine | `data/cmd_<profile>.json` → SharedState 명령 플래그 | 엔진이 1초마다 수신 | 정지·재개·전체청산 |
| Telegram Bot → Engine | SharedState 조회 | 읽기 전용 | 명령어 응답 |

## 프로세스 / 스레드 구조

```
main.py
  ├─ [Thread 1] asyncio 이벤트 루프  ← 트레이딩 엔진 전체
  │    ├─ Task: WebSocket 수신
  │    ├─ Task: 전략 실행
  │    ├─ Task: Logger Worker
  │    └─ Task: Telegram Worker + Bot polling
  └─ [Thread 2] Streamlit 서버 (subprocess)
```

## 디렉터리 구조

```
trading_bitget/
├── main.py                        # 런처: 엔진 + Streamlit 시작
├── config/
│   ├── settings.yaml              # 전략·계정 설정
│   └── api_config.enc             # AES-256 암호화 API 키
├── core/
│   ├── exchange/
│   │   ├── bitget_ws.py           # WebSocket 시세(public)·체결 구독(private) (ccxt.pro)
│   │   ├── bitget_ws_trade.py     # 주문 전용 WebSocket (private/trade) — REST 폴백·clientOid 확정
│   │   └── bitget_rest.py         # REST API (초기화·조회·WS 불가 시 주문)
│   ├── data/
│   │   ├── market_data.py         # 실시간 데이터 SharedState 관리
│   │   ├── historical.py          # 과거 OHLCV 수집·저장
│   │   └── database.py            # aiosqlite 핸들러
│   ├── order/
│   │   ├── order_manager.py       # 주문 실행·추적
│   │   ├── virtual_grid.py        # 내부 그리드 가격 계산·실시간 감시
│   │   └── position_tracker.py    # 포지션 P&L 계산
│   └── risk/
│       └── risk_manager.py        # 손절·마진 한도 관리
├── strategies/
│   ├── base_strategy.py           # 추상 플러그인 인터페이스
│   ├── candle_builder.py          # 비표준 interval 봉 조립
│   ├── strategy_01_grid_martingale/
│   │   ├── grid_martingale.py
│   │   ├── basket_manager.py
│   │   ├── trend_detector.py
│   │   └── config_defaults.py
│   └── strategy_manager.py        # 플러그인 로더
├── backtest/
│   ├── engine.py                  # 과거 데이터 재생 엔진
│   └── metrics.py                 # 수익률·MDD·샤프비율
├── logger/
│   └── async_logger.py            # 큐 기반 비동기 로거
├── notifier/
│   ├── telegram_notifier.py       # 알림 발송
│   ├── telegram_bot.py            # 명령어 수신·응답
│   └── message_formatter.py       # 메시지 템플릿
├── ui/
│   ├── app.py                     # Streamlit 메인
│   ├── pages/
│   │   ├── 1_dashboard.py         # 실시간 P&L
│   │   ├── 2_settings.py          # 설정 메뉴
│   │   ├── 3_backtest.py          # 백테스트 UI
│   │   └── 4_statistics.py        # 통계 리포트
│   └── state.py                   # 엔진↔UI 공유 State
└── utils/
    ├── crypto.py                  # API 키 AES-256 암호화
    └── launcher.py                # PyInstaller EXE 진입점
```

## SharedState 구조 (엔진↔UI)

```python
@dataclass
class SharedState:
    # 실시간 시세
    last_price: float = 0.0
    mark_price: float = 0.0

    # 포지션
    long_qty: float = 0.0
    long_avg_price: float = 0.0
    long_liq_price: float = 0.0
    long_unrealized_pnl: float = 0.0
    short_qty: float = 0.0
    short_avg_price: float = 0.0
    short_liq_price: float = 0.0
    short_unrealized_pnl: float = 0.0

    # 바스켓
    basket_pnl: float = 0.0
    long_entries: int = 0
    short_entries: int = 0

    # 엔진 상태
    is_running: bool = False
    is_paused: bool = False
    paper_mode: bool = False

    # UI → 엔진 명령
    cmd_pause: bool = False
    cmd_resume: bool = False
    cmd_close_all: bool = False
    cmd_close_long: bool = False   # 롱만 시장가 강제 청산
    cmd_close_short: bool = False  # 숏만 시장가 강제 청산
```
