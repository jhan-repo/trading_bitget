# 전체 설정 파라미터

> 설정 파일은 **프로필별로 완전히 분리**됩니다.
> `config/settings.live.yaml`(실운영) · `config/settings.demo.yaml`(데모).
> `config/settings.yaml` 은 프로필 파일이 없을 때 복사되는 **기본 템플릿**입니다.
> `api.environment` · `database.path` · `logging.file` · `ui.port` 는 프로필이 자동으로 고정합니다
> (live: `data/trading_live.db`, `logs/trading_live.log`, 8501 / demo: `..._demo...`, 8502).

## API 설정

| 키 | 타입 | 설명 |
|----|------|------|
| `api.key` | str | Bitget API Key (암호화 저장) |
| `api.secret` | str | Bitget Secret (암호화 저장) |
| `api.passphrase` | str | Bitget Passphrase (암호화 저장) |
| `api.environment` | `live` / `demo` | 거래소 환경 — 실운영(Live) / 데모(Demo) |
| `api.testnet` | bool | 구버전 호환 (`true`=`demo`). `environment`와 동기화 |

## 종목 / 계정 설정

| 키 | 기본값 | 설명 |
|----|--------|------|
| `trading.symbol` | `TQQQ` | 거래 종목 |
| `trading.instrument_type` | `auto` | `auto` / `cfd` / `futures` |
| `trading.leverage` | `10` | 레버리지 배수 |
| `trading.margin_mode` | `isolated` | `isolated` / `cross` |
| `trading.initial_direction` | `long` | 첫 진입 방향 `long` / `short` |
| ~~`trading.paper_mode`~~ | — | 폐지됨. 항상 실제 Bitget(실운영/데모)으로 주문 |
| `grid.trail_activate_pct` | `0.003` | 따라가는 스탑 가동 최소 수익(평균가 대비). 0이면 즉시 가동 |
| `grid.avg_exit_profit_pct` | `0.01` | 절반 익절의 순익 목표. 1%면 그 수량을 테이커로 닫았을 때, 이미 낸 진입 수수료와 청산 수수료를 뺀 순익이 명목의 1%가 되는 가격. 0이면 끄고 따라가는 스탑만 사용 |
| `grid.min_net_profit_usdt` | `0` | 절반 익절의 최소 순익(USDT). 이 금액보다 순익이 작으면 익절하지 않는다. 0이면 비율 목표만 본다 |

## 주문 경로 설정

| 키 | 기본값 | 설명 |
|----|--------|------|
| `execution.ws_order` | `true` | 주문을 전용 WebSocket 으로 전송 (끊기면 자동 REST). `false` 면 항상 REST |
| `execution.ws_ack_timeout_sec` | `2.0` | WS 주문 ACK 대기 시간(초). 넘기면 `clientOid` 로 거래소에 조회해 확정 |

상세: [bitget_api.md](bitget_api.md#4-주문-전송-전용-연결-private--trade--coreexchangebitget_ws_tradepy)

## 타임프레임 설정

| 키 | 기본값 | 설명 |
|----|--------|------|
| `timeframe.direction_tf` | `5m` | 추세 판단 타임프레임 |
| `timeframe.entry_tf` | `1m` | 재진입 방향 보조 판단용 (추가 진입은 ticker 실시간 감시라 봉 마감과 무관) |

지원값: `1m` `3m` `5m` `10m` `15m` `30m` `1H` `4H` `6H` `12H` `1D` 또는 커스텀 `Xm`

## 그리드 / 마틴게일 파라미터

| 키 | CFD 기본값 | 선물 기본값 | 설명 |
|----|-----------|------------|------|
| `grid.initial_lot` | `0.01` | 계산값 | 최초 진입 랏 |
| `grid.lot_multiplier` | `1.2` | `1.2` | 마틴게일 랏 배수 |
| `grid.base_interval` | `0.06` | 사용자 조정 | 불리한 쪽 추가 간격 (계좌 미실현 손실%). 가격% = 값/레버리지. 10배면 0.6% |
| `grid.winner_add_interval` | `0.08` | `0.08` | 이긴 쪽 추격·비중 이동 반복 간격. base_interval 과 별개. 횡보 상단 추격을 줄이려고 0.06보다 넓다 |
| `grid.expand_start` | `6` | `6` | 이 회차부터 간격 확대 (1~5회차는 base, 6회차부터) |
| `grid.basket_tp` | `0.05` | 사용자 조정 | 바스켓 익절 목표 (합산 수익%) |
| `grid.max_entries_per_side` | `99` | `99` | 한 방향 최대 추가 진입 횟수 |
| `grid.expand_interval` | `true` | `true` | 간격 확대 여부 |
| `grid.expand_ratio` | `1.1` | `1.1` | 간격 확대 배수. 6회차 = base × ratio^1 |
| `grid.use_long` | `true` | `true` | 롱 방향 활성화 |
| `grid.use_short` | `true` | `true` | 숏 방향 활성화 |
| `grid.stop_reverse_on_trend` | `false` | `false` | 추세 감지 시 역방향 중단 |
| `grid.basket_sl` | `0.15` | `0.15` | 순수량이 이긴 쪽으로 넘어가기 전 합산 손절 (투자금 대비). 0이면 비활성. 기본을 더 느슨하게 두지 않는다 |
| `grid.spread_stop_threshold` | `80` | 사용자 조정 | 스프레드 초과 시 신규 진입 중단 |

## 리스크 제한

| 키 | 기본값 | 설명 |
|----|--------|------|
| `risk.max_loss_pct` | `0.30` | 격리 마진 최대 손실 비율 (30%) |
| `risk.max_reversal_per_day` | `3` | 하루 최대 방향 전환 횟수 |
| `risk.min_price_gap_ticks` | `1` | 수수료·펀딩비 감안 최소 가격 간격 |
| `risk.volatility_pause` | `false` | 급등락 구간 자동 중지 여부 |
| `risk.volatility_threshold` | `0.05` | 중지 기준 변동률 (5%) |

## 추세 전환 판단 파라미터

| 키 | 기본값 | 설명 |
|----|--------|------|
| `trend.swing_lookback` | `5` | 고점·저점 계산 기준 봉 수 (N봉) |
| `trend.confirm_bars` | `3` | 이탈 후 재확인 봉 수 (M봉) |
| `trend.exposure_drop_count` | `2` | 순노출 연속 감소 횟수 경고 (K회) |
| `trend.partial_close_ratio` | `0.50` | 2단계 확인 시 정리 비율 (50%) |

## 텔레그램 설정

| 키 | 기본값 | 설명 |
|----|--------|------|
| `telegram.enabled` | `false` | 텔레그램 활성화 |
| `telegram.bot_token` | `""` | Bot Token |
| `telegram.chat_id` | `""` | Chat ID (화이트리스트) |
| `telegram.notify_level` | `all` | `all` / `major` / `error` |
| `telegram.report_interval_min` | `60` | 주기 보고 간격 (분) |

## 로그 설정

| 키 | 기본값 | 설명 |
|----|--------|------|
| `logging.level` | `INFO` | 로그 레벨 |
| `logging.db_log` | `true` | DB(`app_logs`)에도 저장 |
| `logging.retention_days` | `90` | 날짜별 로그 보관 일수. 초과분은 자동 삭제 (0 이하 = 무기한) |

- 로그는 **매일 날짜별 파일**로 저장됩니다: `logs/trading_<profile>_YYYY-MM-DD.log` (자정에 자동 전환)
- Streamlit 로그도 동일: `logs/streamlit_<profile>_YYYY-MM-DD.log`
- 엔진 시작 시와 날짜 전환 시 `retention_days` 가 지난 파일을 자동 삭제합니다 (파일명의 날짜 기준).
- `logging.file` 은 기준 경로일 뿐이며 프로필이 고정합니다 (날짜는 자동으로 붙음).
