# Bitget 매매 봇 — 개발 규칙

## 프로젝트 개요
Bitget UTA WebSocket 기반 그리드+마틴게일 양매매 자동매매 프로그램.
asyncio 트레이딩 엔진 + Streamlit UI 구조. CFD(TradFi)·Crypto 선물 공통 지원.

## 핵심 아키텍처 원칙
- **엔진/UI 완전 분리**: 트레이딩 엔진(asyncio)과 Streamlit UI는 공유 State 객체로만 통신
- **로깅 비차단**: 모든 로그·알림은 `Queue.put_nowait()` → 별도 Worker. 절대 주문 루프에서 I/O 블로킹 금지
- **전략 격리**: 전략은 `strategies/strategy_01_*/` 패키지 단위로 완전 독립. 전략 간 직접 import 금지
- **WebSocket 우선**: 가격·체결 데이터는 WebSocket(ticker/kline/order 채널). REST는 초기화·주문에만 사용
- **실운영/데모 완전 분리**: `live`·`demo`는 별개 인스턴스(엔진 프로세스·`config/settings.<profile>.yaml`·`data/trading_<profile>.db`·로그·Streamlit 포트 8501/8502). 프로필 로직은 `utils/instance.py`, 엔진↔UI 상태·명령은 `ui/state.py`의 프로필별 파일 브릿지(`data/state_<profile>.json`, `data/cmd_<profile>.json`)

## 코딩 규칙
- Python 3.11+, 타입 힌트 필수 (`def foo(x: float) -> str`)
- 모든 exchange I/O는 `async def` + `await`
- 설정값은 하드코딩 금지 → 프로필별 `config/settings.<live|demo>.yaml` 참조 (`config/settings.yaml`은 기본 템플릿)
- API 키는 평문 저장 금지 → `utils/crypto.py` AES-256 암호화 필수
- 예외 처리: exchange 오류는 로거 큐로 전달, 주문 루프는 계속 실행
- 단위 테스트: 전략 로직(`strategies/`)과 계산 함수(`backtest/`)는 pytest 필수

## 계정 / 주문 설정 (Bitget UTA)
- **UTA(통합 계정) 전용** — 클래식 계정 코드·분기는 두지 않는다. 시작 시 UTA 가 아니면 엔진이 시작되지 않는다
- `holdMode: hedge_mode` 필수 (롱·숏 동시 보유)
- `marginMode: isolated`, `instType: usdt-futures`
- 그리드 추가 진입: `orderType=limit, timeInForce=post_only` (Maker 0.02% 보장)
- 긴급 청산 fallback: `orderType=market`

## 프로젝트 구조 (요약)
```
trading_bitget/
├── main.py / config/ / core/ / strategies/ / backtest/
├── logger/ / notifier/ / ui/ / utils/
└── docs/          ← 상세 문서 (아래 참조)
```

## 상세 문서 참조 (`/docs`)
| 파일 | 내용 |
|------|------|
| [docs/architecture.md](docs/architecture.md) | 전체 아키텍처, 컴포넌트 통신, SharedState 구조 |
| [docs/hedge_strategy.md](docs/hedge_strategy.md) | 양매매(2-Way) 전략 개념, 흐름, 리스크 관리 |
| [docs/strategy_01.md](docs/strategy_01.md) | 그리드+마틴게일 로직, P&L 계산식, 추세 전환 3단계 |
| [docs/database.md](docs/database.md) | SQLite 스키마, 테이블 설계, 주요 쿼리 |
| [docs/backtest.md](docs/backtest.md) | 백테스트 엔진, 성과 지표, 커스텀 interval 처리 |
| [docs/ui.md](docs/ui.md) | Streamlit 페이지 구성, 레이아웃, 대시보드 |
| [docs/bitget_api.md](docs/bitget_api.md) | WebSocket 채널, 주문 파라미터, 타임프레임 지원표 |
| [docs/settings.md](docs/settings.md) | 전체 설정 파라미터 목록 및 기본값 |
| [docs/telegram.md](docs/telegram.md) | 텔레그램 알림·명령어 목록, 보안 처리 |
| [docs/deployment.md](docs/deployment.md) | EXE 빌드, Docker, VPS 배포 가이드 |

## 개발 순서
1. `core/exchange/` — WebSocket·REST 연결
2. `core/data/` — 과거 OHLCV 수집·SQLite 저장
3. `backtest/` — 전략 시뮬레이션·성능 지표
4. `strategies/strategy_01_*/` — 자동매매 엔진
5. 데모 인스턴스(데모 API 키)로 실주문 검증 — 모의매매 모드 없음, 항상 실제 Bitget 요청 (시작 시 API 키 읽기/쓰기 권한 확인)
6. `ui/` + `notifier/` — Streamlit 대시보드·텔레그램
