# 📈 Bitget 매매 봇

Bitget UTA WebSocket 기반 **그리드 + 마틴게일 추세 추종 자동매매** 프로그램.

> **⚠️ 중요**: 모의매매 모드는 없습니다. 실운영·데모 모두 **실제 Bitget API 로 주문**하며, 체결가·수수료·포지션은 거래소 값을 그대로 씁니다. 처음에는 **데모 인스턴스(데모 API 키)** 로 충분히 테스트한 뒤 실운영으로 가세요. 시작할 때 API 키가 **읽기 전용이면 시작하지 않고** 오류를 표시합니다(선물 주문 쓰기 권한 필요).

---

## 주요 기능

| 기능 | 설명 |
|------|------|
| ⚡ WebSocket 실시간 | Bitget ticker/kline/order 채널 (200ms 이하) |
| 📐 그리드 + 마틴게일 | 미실현 손실률 기반 추가 진입, 마틴게일 랏 배수 |
| 🧭 추세 기반 첫 진입 | 방향판단 TF 추세를 감지해 롱/숏 한 방향 먼저 진입 |
| 💰 Maker 수수료 절감 | `post_only` 지정가 주문 → 0.02% (Taker 0.06% 대비 70% 절감) |
| 📊 Streamlit UI | 실시간 대시보드, 설정, 백테스트, 통계 (브라우저) |
| 📱 텔레그램 알림 | 체결·익절·손절 푸시 알림 + 명령어 조회 |
| 🧪 데모 거래 | Bitget 데모 API 키로 실제 데모 계정에 주문 (수수료·체결내역 정확) |
| 🔬 백테스트 | 과거 OHLCV로 전략 시뮬레이션 및 성과 측정 |
| 🔑 API 키 보안 | AES-256-GCM 암호화 저장 |
| 📦 EXE 배포 | PyInstaller 단일 실행파일 (Windows) |

---

## 지원 종목

| 유형 | 예시 | 비고 |
|------|------|------|
| USDT 무기한 선물 | TQQQ, BTC, ETH | `TQQQ` → `TQQQ/USDT:USDT` 로 자동 변환 |
| CFD | (수동 지정) | `instrument_type: cfd` 일 때만 |

> settings에 `TQQQ`만 적어도 내부적으로 `TQQQ/USDT:USDT` 선물 심볼을 사용합니다.

---

## 빠른 시작

### 1. 환경 설정

```powershell
# Python 3.11+ 필요
python --version

# 의존성 설치
pip install -r requirements.txt
```

### 2. 실행 — API 설정은 자동으로 안내

```powershell
# 방법 A: GUI 런처 (권장)
python main_gui.py

# 방법 B: CLI 직접 실행 (콘솔)
python main.py

# 방법 C: UI만 실행 (엔진 없이 설정·백테스트만)
streamlit run ui/app.py
```

> **API 설정 파일(`config/api_config.enc`)이 없으면 프로그램이 자동으로 입력을 요청합니다.**
> 별도로 설정 파일을 미리 만들 필요가 없습니다.

### 3. API 초기 설정 흐름

#### 런처(GUI) 사용 시

```
프로그램 시작
    ↓
API 설정 없음 감지 → 설정 다이얼로그 자동 팝업
    ┌──────────────────────────────────────┐
    │  🔑 Bitget API 초기 설정 (필수)      │
    │  API Key       : [____________]      │
    │  Secret Key    : [●●●●●●●●●●]       │
    │  Passphrase    : [●●●●●●●●●●]       │
    │  암호화 비밀번호 : [●●●●●●●●]        │  ← 별도 비밀번호 (기억 필수)
    │  비밀번호 확인  : [●●●●●●●●]         │
    │  □ 테스트넷 사용                      │
    │  [💾 저장 및 계속]  [나중에 설정]     │
    └──────────────────────────────────────┘
    ↓ 저장 완료
    🔒 "API 설정: 저장됨" 표시 → 실운영/데모 패널의 [▶ 시작] 사용 가능
```

#### CLI(`main.py`) 사용 시

```
$ python main.py

  Bitget API 초기 설정
  API Key      : (입력)
  Secret Key   : (숨김 입력)
  Passphrase   : (숨김 입력)
  암호화 비밀번호 : (숨김 입력)
  비밀번호 확인  : (숨김 입력)
  테스트넷 사용? [y/N]: (입력)

  ✅ 저장 완료 → 엔진 시작
```

### 4. API 설정 변경

저장 이후에도 언제든지 변경할 수 있습니다. **기존 암호화 비밀번호로 본인 확인 후 새 정보를 입력합니다.**

| 방법 | 경로 |
|------|------|
| 런처 창 | 하단 **[🔑 API 설정 변경]** 버튼 클릭 |
| Streamlit UI | **설정 탭 → 🔑 API → API 설정 변경** 섹션 |

변경 절차:
```
현재 암호화 비밀번호 입력 → [비밀번호 확인]
    ↓ 검증 성공 시
현재 API Key 힌트 표시 (예: ABCD****)
    ↓
새 API Key / Secret / Passphrase / 새 비밀번호 입력 → [💾 저장]
```

**비밀번호를 잊은 경우** (복구 불가 → 초기화만 가능):
```
[비밀번호를 잊으셨나요? 설정 초기화] 클릭
    ↓ 확인
config/api_config.enc 삭제
    ↓
Bitget API Key를 다시 입력 → 새 암호화 비밀번호로 저장
```

> `config/api_config.enc` — AES-256-GCM 암호화 파일. 비밀번호 없이는 내용을 읽을 수 없으며, 분실 시 복구도 불가능합니다.

### 5. 실운영 · 데모 독립 실행 (동시 실행 가능)

실운영과 데모는 **완전히 별개 인스턴스**입니다. 런처에 두 패널이 나란히 있고, 각각 따로 시작/중지합니다.
실운영을 돌리는 중에 데모에서 다른 종목·수치를 마음껏 테스트할 수 있습니다.

| 항목 | 실운영 (`live`) | 데모 (`demo`) |
|------|----------------|---------------|
| 엔진 프로세스 | 별도 | 별도 |
| 설정 파일 | `config/settings.live.yaml` | `config/settings.demo.yaml` |
| DB | `data/trading_live.db` | `data/trading_demo.db` |
| 엔진 로그 | `logs/trading_live_YYYY-MM-DD.log` | `logs/trading_demo_YYYY-MM-DD.log` |
| Streamlit UI | http://localhost:8501 | http://localhost:8502 |
| API 키 슬롯 | 실운영 API (실계정 키) | 데모 API (Demo 키) |

- 암호화 비밀번호는 **하나**(실운영·데모 공통). 런처에서 한 번만 입력하면 두 인스턴스 모두 사용합니다.
- 각 패널의 **[⚙ 설정]** 은 그 인스턴스 전용 설정 화면입니다 (종목·그리드·리스크·텔레그램).
  한쪽을 바꿔도 다른 쪽에는 영향이 없습니다.
- 처음 실행 시 프로필 설정 파일이 없으면 `config/settings.yaml`(기본 템플릿)을 복사해 자동 생성합니다.
- **텔레그램은 인스턴스별로 따로 설정·발송**됩니다 (`settings.<profile>.yaml` 의 `telegram`).
  모든 알림·응답 앞에 `[🔴 실운영]` / `[🟡 데모]` 가 붙어 구분됩니다.
  - 봇 토큰이 **다르면**: 각자 자기 봇/채팅으로 발송, 명령어도 각자 수신
  - 봇 토큰이 **같으면**: 데모 알림이 **실운영과 같은 채팅**으로 발송.
    같은 토큰으로 두 곳이 동시에 명령어를 받을 수 없으므로 명령어(`/status` 등) 수신은 실운영이 담당하고,
    데모는 발송 전용입니다 (실운영 텔레그램이 꺼져 있으면 데모가 수신 담당)
- CLI 실행: `python main.py --profile live` / `python main.py --profile demo`
- 한 인스턴스만 중지하면 다른 쪽은 계속 실행됩니다.

### 6. 주요 설정 확인

프로필 설정 파일(`config/settings.live.yaml` / `config/settings.demo.yaml`)에서 주요 항목 확인:

```yaml
trading:
  symbol: "TQQQ"          # 거래 종목
  leverage: 10            # 레버리지
  investment_usdt: 100.0  # 투자금 (USDT)
grid:
  initial_lot: 0.01       # 최초 진입 랏
  lot_multiplier: 1.2     # 마틴게일 배수
  base_interval: 0.06     # 추가 진입 간격 (미실현 손실 6%)
  basket_tp: 0.05         # 익절 목표 (5%)
```

브라우저에서 **http://localhost:8501**(실운영) / **http://localhost:8502**(데모) 접속 후 설정 탭에서 모든 항목을 UI로 변경할 수 있습니다.

---

## 프로젝트 구조

```
trading_bitget/
├── main.py                          # CLI 엔진 엔트리포인트
├── main_gui.py                      # GUI 런처 엔트리포인트 (권장)
├── requirements.txt
├── config/
│   └── settings.yaml                # 전체 설정 파라미터
├── core/
│   ├── exchange/
│   │   ├── bitget_rest.py           # REST API 클라이언트
│   │   └── bitget_ws.py             # WebSocket 클라이언트 (ccxt.pro)
│   ├── data/
│   │   ├── database.py              # aiosqlite DB 핸들러
│   │   ├── market_data.py           # 실시간 가격 관리
│   │   └── historical.py            # 과거 OHLCV 수집
│   ├── order/
│   │   ├── position_tracker.py      # 포지션 추적
│   │   ├── order_manager.py         # 주문 실행 (실주문 + 거래소 체결값 확인)
│   │   └── virtual_grid.py          # 내부 그리드 가격 감시 (거래소 미체결 주문 없음)
│   └── risk/
│       └── risk_manager.py          # 리스크 한도 체크
├── strategies/
│   ├── base_strategy.py             # 전략 추상 인터페이스
│   ├── candle_builder.py            # 커스텀 봉 조립 (10m 등)
│   ├── strategy_manager.py          # 전략 플러그인 로더
│   └── strategy_01_grid_martingale/ # 전략 1: 그리드+마틴게일
│       ├── config_defaults.py       # CFD/선물 기본값
│       ├── trend_detector.py        # 3단계 추세 전환 감지
│       ├── basket_manager.py        # 바스켓 TP/SL 관리
│       └── grid_martingale.py       # 메인 전략 로직
├── backtest/
│   ├── engine.py                    # 백테스트 시뮬레이션 엔진
│   └── metrics.py                   # 성과 지표 계산
├── notifier/
│   ├── message_formatter.py         # 텔레그램 메시지 포맷
│   ├── telegram_notifier.py         # 비차단 푸시 알림 워커
│   └── telegram_bot.py              # 명령어 폴링 워커
├── logger/
│   └── async_logger.py              # 비차단 큐 기반 로거
├── ui/
│   ├── state.py                     # SharedState (엔진↔UI 공유)
│   ├── app.py                       # Streamlit 메인 앱
│   └── pages/
│       ├── 1_dashboard.py           # 실시간 대시보드
│       ├── 2_settings.py            # API·전략 설정
│       ├── 3_backtest.py            # 백테스트 UI
│       └── 4_statistics.py          # 거래 통계 리포트
├── utils/
│   ├── crypto.py                    # AES-256-GCM API 키 암호화
│   └── launcher.py                  # tkinter EXE 런처
├── docs/                            # 상세 문서 (architecture, strategy, DB 등)
├── data/                            # SQLite DB, 암호화 API 키
└── logs/                            # 날짜별 로그 파일 (90일 지나면 자동 삭제)
```

---

## 전략 개요 — 그리드 + 마틴게일 양매매

```
초기 진입: 매매 페이지에서 종목·레버리지·마진과 롱/숏을 정하고 시작
           ↓
     실시간 가격 감시 (WebSocket ticker)
           ↓
  미실현 손실 ≥ base_interval(6%)?
    YES → 추가 진입 (Martingale lot × 배수, post_only 지정가)
           ↓
  합산 P&L ≥ basket_tp(5%)?
    YES → 전체 청산 → 방향판단 TF 추세로 자동 재진입
           ↓
  추세 전환 감지 (3단계)?
    WARNING  → 감시 강화
    CONFIRMED → 역방향 50% 부분 청산
    FINAL     → 전체 청산 → 방향 전환 후 재진입
```

**수수료 최적화**: 추가 진입 시 `post_only` 지정가 → Maker 0.02% (Taker 0.06% 대비 **67% 절감**)

자세한 전략 설명: [`docs/strategy_01.md`](docs/strategy_01.md)

---

## 텔레그램 명령어

```
/position  — 현재 롱·숏 포지션, 미실현 P&L
/basket    — 바스켓 현황 (합산 P&L, 진입 횟수)
/balance   — 계좌 잔고 (가용 USDT, 총 자산)
/status    — 엔진 상태 (실행 중 / 일시정지, 종목, 전략)
/pnl       — 오늘 수익 통계
/stop      — 엔진 일시 정지 (신규 진입 중단)
/resume    — 엔진 재개
/close confirm — 전체 포지션 즉시 청산 (시장가)
/help      — 명령어 목록
```

> 보안: `chat_id` 화이트리스트 등록된 ID만 명령어 사용 가능

---

## EXE 배포 (Python 미설치 PC용)

상대 PC에 Python이 없어도 실행하려면, **개발 PC에서 EXE를 빌드한 뒤 폴더째 배포**합니다.

| 구분 | Python 필요 | 실행 방법 |
|------|-------------|-----------|
| 개발 / 소스 실행 | ✅ 필요 | `python main_gui.py` |
| EXE 배포 | ❌ 불필요 | `BitgetBot.exe` 더블클릭 |

### 1. 빌드 (개발 PC에서)

```powershell
# 프로젝트 폴더에서
pip install -r requirements.txt
pip install pyinstaller

pyinstaller build_exe.spec
# → dist/BitgetBot/ 폴더 생성
```

### 2. 배포 패키지

상대에게 전달할 내용:

```
BitgetBot/                    ← dist/BitgetBot/ 폴더 전체
├── BitgetBot.exe             # 실행 파일 (더블클릭)
├── _internal/                # 런타임 라이브러리 (삭제 금지)
├── config/
│   └── settings.yaml         # 기본 설정
└── ...
```

> ⚠️ `BitgetBot.exe`만 단독으로 보내지 마세요. `_internal/` 폴더가 함께 있어야 합니다.

### 3. 사용자 실행 방법

1. `BitgetBot` 폴더를 PC에 압축 해제
2. `BitgetBot.exe` 실행
3. **최초 실행 시** API 설정 창이 자동으로 열림 → Bitget API Key / Secret / Passphrase / 암호화 비밀번호 입력
4. 원하는 패널(**🔴 실운영** / **🟡 데모**)의 **[▶ 시작]** → 해당 인스턴스만 독립 기동 (둘 다 동시 실행 가능)
5. 패널의 **[🌐 UI]** → 실운영 `http://localhost:8501` / 데모 `http://localhost:8502` 대시보드

### 4. 배포 시 권장 사항

- 처음에는 **데모 인스턴스(데모 API 키)** 로 테스트하도록 안내 (모의매매 모드는 없음 — 데모도 실제 Bitget 데모 서버에 주문)
- API 키는 배포물에 포함하지 않음 (각 사용자가 첫 실행 시 직접 입력)
- Windows Defender / SmartScreen이 처음 실행을 막을 수 있음 → “추가 정보 → 실행”으로 허용
- 상세: [`docs/deployment.md`](docs/deployment.md)

---


## 주요 의존성

| 패키지 | 용도 |
|--------|------|
| `ccxt[pro]` | WebSocket + REST 거래소 연결 |
| `streamlit` | 웹 대시보드 UI |
| `plotly` | 차트 시각화 |
| `aiosqlite` | 비동기 SQLite |
| `cryptography` | AES-256-GCM API 키 암호화 |
| `python-telegram-bot` | 텔레그램 알림·명령어 |
| `pyyaml` | 설정 파일 파싱 |
| `pandas` / `numpy` | 데이터 처리·백테스트 |

---

## 상세 문서

| 문서 | 내용 |
|------|------|
| [docs/architecture.md](docs/architecture.md) | 전체 아키텍처, 컴포넌트 통신 |
| [docs/strategy_01.md](docs/strategy_01.md) | 그리드+마틴게일 로직, P&L 계산식 |
| [docs/hedge_strategy.md](docs/hedge_strategy.md) | 양매매 개념 및 흐름 |
| [docs/settings.md](docs/settings.md) | 전체 설정 파라미터 목록 |
| [docs/database.md](docs/database.md) | SQLite 스키마 |
| [docs/backtest.md](docs/backtest.md) | 백테스트 엔진 설계 |
| [docs/ui.md](docs/ui.md) | Streamlit 페이지 구성 |
| [docs/telegram.md](docs/telegram.md) | 텔레그램 알림·명령어 |
| [docs/bitget_api.md](docs/bitget_api.md) | WebSocket 채널, 주문 파라미터 |
| [docs/deployment.md](docs/deployment.md) | EXE 빌드, Docker, VPS 배포 |

---

## 라이선스

개인 사용 목적으로 작성되었습니다. 금융 투자에 따른 손실 책임은 사용자 본인에게 있습니다.
