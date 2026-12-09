"""
main.py — 거래 엔진 메인 엔트리포인트
  - 엔진 루프(asyncio) 실행
  - Streamlit 서버 서브프로세스 기동
  - Ctrl+C / 오류 시 정상 종료
"""
from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

import yaml

# ── 프로필 (live / demo) — 프로필마다 완전히 독립된 인스턴스 ───────────────────
# 실행:  python main.py --profile live   |   python main.py --profile demo
# (GUI 런처는 프로필마다 별도 프로세스로 이 파일을 실행한다)
ROOT = Path(__file__).parent.resolve()
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from utils import instance as inst  # noqa: E402
from logger.daily_file import DEFAULT_RETENTION_DAYS, prepare_dated_file  # noqa: E402

PROFILE: str = inst.resolve_profile(sys.argv[1:])
os.environ["TRADING_PROFILE"] = PROFILE          # 자식(Streamlit)·하위 모듈이 참조
os.environ.setdefault("TRADING_ROLE", "engine")

# ── 설정 로드 (프로필 전용 파일: config/settings.<profile>.yaml) ──────────────
CONFIG_PATH = inst.ensure_settings(PROFILE)


def _load_cfg() -> dict:
    return inst.load_settings(PROFILE)


cfg = _load_cfg()
UI_PORT: int = inst.ui_port(PROFILE)
LOG_LEVEL: str = cfg.get("logging", {}).get("level", "INFO")
LOG_FILE: str = cfg.get("logging", {}).get("file", inst.log_path(PROFILE))
LOG_RETENTION_DAYS: int = int(
    cfg.get("logging", {}).get("retention_days", DEFAULT_RETENTION_DAYS)
)

# Windows 파이프/로그 한글 깨짐 방지
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

logging.basicConfig(
    level=getattr(logging, LOG_LEVEL, logging.INFO),
    format=f"%(asctime)s [%(levelname)s] [{PROFILE.upper()}] %(name)s: %(message)s",
    stream=sys.stdout,
    force=True,
)
logger = logging.getLogger("main")


# ── Streamlit 서버 기동 ───────────────────────────────────────────────────────
def _port_open(port: int) -> bool:
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def start_streamlit() -> Optional[subprocess.Popen]:
    if _port_open(UI_PORT):
        logger.info("Streamlit 이미 실행 중 (port %d)", UI_PORT)
        return None

    Path("logs").mkdir(parents=True, exist_ok=True)
    # 날짜별 파일(streamlit_<profile>_YYYY-MM-DD.log, append) + 보관기간 초과 파일 삭제
    log_path = prepare_dated_file(inst.streamlit_log_path(PROFILE), LOG_RETENTION_DAYS)
    log_file = open(log_path, "a", encoding="utf-8")

    # Streamlit 은 이 프로필 전용 인스턴스 — 설정/DB/상태 파일을 프로필 기준으로 읽는다
    child_env = os.environ.copy()
    child_env["TRADING_PROFILE"] = PROFILE
    child_env["TRADING_ROLE"] = "ui"
    child_env["PYTHONUTF8"] = "1"

    cmd = [
        sys.executable, "-m", "streamlit", "run",
        str((ROOT / "ui" / "app.py").resolve()),
        "--server.port", str(UI_PORT),
        "--server.headless", "true",
        "--server.address", "localhost",
        "--browser.gatherUsageStats", "false",
        "--theme.base", "dark",
    ]
    logger.info("Streamlit 서버 기동: %s", " ".join(cmd))
    creationflags = 0
    if sys.platform == "win32":
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(
        cmd,
        stdout=log_file,
        stderr=subprocess.STDOUT,
        cwd=str(ROOT),
        env=child_env,
        creationflags=creationflags,
    )

    for i in range(40):
        if proc.poll() is not None:
            logger.error(
                "Streamlit 기동 실패 (exit=%s). %s 확인",
                proc.returncode, log_path,
            )
            break
        if _port_open(UI_PORT):
            logger.info("Streamlit 준비 완료 (%.1fs)", (i + 1) * 0.5)
            break
        time.sleep(0.5)
    else:
        logger.warning("Streamlit 포트 %d 대기 시간 초과", UI_PORT)

    return proc


# ── API 자격증명 로드 ─────────────────────────────────────────────────────────
def _load_credentials(profile: str = "live") -> Dict[str, str]:
    """암호화된 API 키 복호화 (profile: live | demo)."""
    from utils.crypto import api_config_exists, load_api_config
    import getpass

    if not api_config_exists():
        raise FileNotFoundError("API 설정 파일이 없습니다.")

    pw = os.environ.get("TRADING_BITGET_PASSWORD", "").strip()
    if not pw:
        pw = getpass.getpass("암호화 비밀번호: ").strip()
    if not pw:
        raise ValueError("암호화 비밀번호가 필요합니다.")

    return load_api_config(pw, profile=profile)


def _build_engine_config(cfg_: dict, rest: Any, symbol: str) -> dict:
    """settings.yaml + trading/timeframe 평탄화 + rest 주입"""
    trading = cfg_.get("trading", {})
    timeframe = cfg_.get("timeframe", {})
    return {
        **cfg_,
        **trading,
        **timeframe,
        "symbol": symbol,  # ccxt 정규화 심볼 (예: TQQQ/USDT:USDT)
        "leverage": trading.get("leverage", 10),
        "margin_mode": trading.get("margin_mode", "isolated"),
        "investment_usdt": trading.get("investment_usdt", 100.0),
        "instrument_type": trading.get("instrument_type", "futures"),
        "direction_tf": timeframe.get("direction_tf", "5m"),
        "entry_tf": timeframe.get("entry_tf", "1m"),
        "reentry_tf": timeframe.get("reentry_tf", "5m"),
        "reentry_points": timeframe.get("reentry_points", 250),
        "_rest": rest,
    }


async def _ws_rest_fallback(ws: Any, rest: Any, strategy: Any, symbol: str) -> None:
    """시세 웹소켓이 끊긴 동안 REST 로 가격·포지션을 받고, 재연결 직후 한 번 동기화한다."""
    from core.data import market_data
    from logger.async_logger import warning
    last_pos = 0.0
    while True:
        try:
            await asyncio.sleep(2.0)
            if ws.market_needs_rest():
                try:
                    data = await rest.fetch_ticker(symbol)
                    price = float(data.get("last_price") or 0)
                    if price > 0:
                        market_data.on_ticker(data)
                        await strategy.on_ticker(price, int(time.time() * 1000))
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    warning(f"시세 REST 폴백 실패: {exc}", "main")
                now = time.monotonic()
                if now - last_pos >= 5.0:
                    last_pos = now
                    try:
                        await strategy._sync_positions(force=True)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        warning(f"포지션 REST 폴백 실패: {exc}", "main")
            if ws.take_resync():
                sync = getattr(strategy, "sync_after_ws_reconnect", None)
                if sync is not None:
                    await sync()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            warning(f"웹소켓 폴백 루프 오류: {exc}", "main")


async def _balance_poller(rest: Any, interval: float = 5.0) -> None:
    """계좌 잔고를 주기적으로 조회해 공유 상태(대시보드 표시용)에 반영한다. 실패해도 계속 돈다."""
    from ui.state import update_state
    while True:
        try:
            bal = await rest.fetch_balance()
            update_state(
                available_usdt=float(bal.get("free") or 0.0),
                total_equity=float(bal.get("total") or 0.0),
                total_margin_used=float(bal.get("used") or 0.0),
                balance_coins=list(bal.get("coins") or []),
                balance_updated_at=time.time(),
                balance_error="",
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            update_state(balance_error=str(exc)[:300])
        await asyncio.sleep(interval)


# ── 엔진 메인 루프 ─────────────────────────────────────────────────────────────
async def engine_main() -> None:
    from core.data import database as db
    from core.data import market_data
    from core.exchange.bitget_rest import BitgetRest
    from core.exchange.bitget_ws import BitgetWS
    from strategies.strategy_manager import StrategyManager
    from notifier.telegram_notifier import configure as tg_notify_cfg, worker as tg_notify_wk
    from notifier.telegram_bot import configure as tg_bot_cfg, polling_worker
    from logger.async_logger import worker as log_worker, info, error
    from ui.state import update_state

    from utils.symbol import to_ccxt_symbol, to_display_symbol

    cfg_ = _load_cfg()
    trading = cfg_.get("trading", {})
    raw_symbol: str = trading.get("symbol", "TQQQ")
    symbol: str = to_ccxt_symbol(raw_symbol)  # TQQQ → TQQQ/USDT:USDT
    display = to_display_symbol(symbol)
    db_path: str = cfg_.get("database", {}).get("path", "data/trading.db")
    strategy_name: str = cfg_.get("strategy", {}).get("name", "strategy_01")
    from strategies.strategy_01_grid_martingale.reentry_move import (
        DEFAULT_REENTRY_POINTS,
        DEFAULT_REENTRY_TF,
        normalize_points,
        normalize_timeframe,
    )

    direction_tf = cfg_.get("timeframe", {}).get("direction_tf", "5m")
    entry_tf = cfg_.get("timeframe", {}).get("entry_tf", "1m")
    reentry_tf = (
        normalize_timeframe(cfg_.get("timeframe", {}).get("reentry_tf"))
        or DEFAULT_REENTRY_TF
    )
    reentry_points = normalize_points(
        cfg_.get("timeframe", {}).get("reentry_points", DEFAULT_REENTRY_POINTS)
    )

    from utils.exchange_env import env_label, env_badge
    from utils.crypto import list_profiles, verify_password
    from ui.state import start_bridge
    import getpass

    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    Path("logs").mkdir(parents=True, exist_ok=True)

    # 암호화 비밀번호 (실운영·데모 공통 1개)
    pw = os.environ.get("TRADING_BITGET_PASSWORD", "").strip()
    if not pw:
        pw = getpass.getpass("암호화 비밀번호: ").strip()
    if not pw or not verify_password(pw):
        raise ValueError("암호화 비밀번호가 필요합니다.")
    os.environ["TRADING_BITGET_PASSWORD"] = pw

    # 이 프로세스의 모드는 프로필로 고정 (다른 프로세스와 완전히 독립)
    environment = PROFILE
    profiles = list_profiles(pw)
    if not profiles.get(environment, False):
        raise ValueError(
            f"{inst.label(environment)} API 키가 등록되어 있지 않습니다.\n"
            f"[API 설정]에서 '{inst.label(environment)} API' 슬롯에 키를 저장하세요."
        )

    demo = environment == "demo"
    if environment == "live":
        logger.warning("★★★ %s — 실제 자금이 사용됩니다 ★★★", env_badge(environment))
    else:
        logger.info("%s 인스턴스 — Bitget Demo 환경", env_badge(environment))
    logger.info("설정=%s · DB=%s · UI=:%d", CONFIG_PATH.name, db_path, UI_PORT)

    creds = _load_credentials(profile=environment)
    logger.info("API 자격증명 로드 완료 [%s]", env_label(environment))

    await db.init(db_path)

    logger.info("종목: %s → %s (USDT 무기한 선물)", display, symbol)

    logger.info(
        "연결 프로필=%s, sandbox/demo=%s, key=%s****",
        environment,
        demo,
        (creds.get("key") or "")[:4],
    )

    margin_mode: str = str(trading.get("margin_mode", "isolated")).lower()
    if margin_mode not in ("isolated", "cross", "crossed"):
        margin_mode = "isolated"
    leverage: int = int(trading.get("leverage", 10))

    rest = BitgetRest(
        api_key=creds["key"],
        secret=creds["secret"],
        passphrase=creds["passphrase"],
        demo=demo,
        margin_mode=margin_mode,
    )
    # UTA 계정 확인 + API 키 ↔ 환경 일치 확인 (30017 조기 감지). 클래식 계정은 지원하지 않는다.
    await rest.verify_credentials()
    await rest.load_markets()
    account_type = "UTA"
    logger.info("계정 유형: %s", account_type)

    # API 키 권한(읽기 전용 / 쓰기) 확인 — 주문 가능한 키가 아니면 시작하지 않는다
    from utils import api_permission as perm
    perm_info = await rest.check_permissions(symbol if symbol in rest.markets else "BTC/USDT:USDT")
    level = perm_info["level"]
    logger.info(
        "API 키 권한: %s (출처=%s, 코드=%s)",
        perm.LEVEL_LABEL.get(level, level), perm_info["source"],
        ",".join(perm_info["authorities"]) or "-",
    )
    update_state(
        api_permission=level,
        api_permission_source=perm_info["source"],
        account_type=account_type,
    )
    if level == perm.LEVEL_READ:
        raise ValueError(perm.permission_help(level, demo))
    if level == perm.LEVEL_UNKNOWN:
        logger.warning("%s", perm.permission_help(level, demo))

    if symbol not in rest.markets:
        swaps = sorted(
            m["base"] for m in rest.markets.values()
            if m.get("swap") and m.get("quote") == "USDT" and m.get("active", True)
        )
        hint = ""
        if demo:
            hint = (
                f"\nBitget 데모는 일부 종목만 지원합니다 ({len(swaps)}개).\n"
                f"지원 종목: {', '.join(swaps)}"
            )
        raise ValueError(
            f"{inst.label(environment)} 환경에 심볼이 없습니다: {symbol}\n"
            f"[매매] 페이지에서 종목을 저장한 뒤 엔진을 다시 시작하세요 ({CONFIG_PATH.name}).{hint}"
        )
    # 헤지 모드(롱·숏 동시)를 UTA set-hold-mode 로 확인하고, 아니면 시작하지 않는다.
    # 원웨이면 반대 주문이 기존 포지션을 청산한다.
    hedge_ok = await rest.set_position_mode(symbol, hedge=True)
    actual_mode = await rest.fetch_position_mode()
    update_state(position_mode=actual_mode or "")
    logger.info("포지션 모드: 요청=hedge_mode · 거래소=%s", actual_mode or "확인 불가")
    if actual_mode == "one_way_mode" or not hedge_ok:
        raise ValueError(
            "헤지 모드(hedge_mode)가 아닙니다. 롱과 숏을 동시에 둘 수 없어 "
            "반대 진입이 기존 포지션을 없앨 수 있습니다. "
            "포지션과 미체결 주문을 모두 정리한 뒤 다시 시작하세요. "
            f"(조회값={actual_mode or '확인 불가'})"
        )
    await rest.set_margin_mode(symbol, margin_mode)
    lev_ok = await rest.set_leverage(symbol, leverage, margin_mode)
    actual_mm = await rest.fetch_margin_mode(symbol)
    logger.info(
        "계정 모드: hedge · 주문 마진=%s · 계정 설정=%s · leverage=%dx",
        rest.margin_mode, actual_mm or "확인 불가", leverage,
    )
    from ui.state import set_error
    if actual_mm and actual_mm != rest.margin_mode:
        logger.warning(
            "계정 마진 설정은 %s 입니다. 주문은 요청한 %s 로 접수합니다.",
            actual_mm, rest.margin_mode,
        )
    if not lev_ok:
        warn = (f"레버리지 {leverage}x · 마진 모드 {rest.margin_mode} 설정을 거래소가 거부했습니다. "
                "로그의 Bitget 응답을 확인하세요.")
        logger.warning("%s", warn)
        set_error(warn)
    update_state(margin_mode=rest.margin_mode)

    ws = BitgetWS(
        api_key=creds["key"],
        secret=creds["secret"],
        passphrase=creds["passphrase"],
        demo=demo,
    )
    await ws.load_markets()
    ws.set_symbol(symbol)

    # 주문 전용 WebSocket (private/trade) — 시세(public)·체결 구독(private)과 별도 연결.
    # 연결이 없거나 끊기면 자동으로 REST 로 주문한다.
    exec_cfg = cfg_.get("execution", {}) or {}
    ws_trade = None
    if bool(exec_cfg.get("ws_order", True)):
        from core.exchange.bitget_ws_trade import BitgetWsTrade
        ws_trade = BitgetWsTrade(
            api_key=creds["key"],
            secret=creds["secret"],
            passphrase=creds["passphrase"],
            demo=demo,
            ack_timeout=float(exec_cfg.get("ws_ack_timeout_sec", 2.0)),
            time_diff_ms=rest.time_difference_ms,
        )
        rest.attach_ws_trade(ws_trade)
        logger.info("주문 경로: WebSocket(전용 연결) 우선 · 실패 시 REST 폴백")
    else:
        logger.info("주문 경로: REST (execution.ws_order=false)")

    # 전략 로드 (rest 주입)
    engine_cfg = _build_engine_config(cfg_, rest, symbol)
    sm = StrategyManager()
    strategy = sm.load(strategy_name, engine_cfg)

    # WebSocket → market_data + 전략 (async 래퍼)
    async def _on_ticker(data: Dict[str, Any]) -> None:
        market_data.on_ticker(data)
        price = float(data.get("last_price") or 0)
        if price > 0:
            await strategy.on_ticker(price, int(time.time() * 1000))

    async def _on_kline(interval: str, candles: list) -> None:
        market_data.on_kline(interval, candles)
        await strategy.on_kline(interval, candles)

    async def _on_order(orders: list) -> None:
        for order in orders:
            await strategy.on_order_filled(order)

    def _subscribe_kline(interval: str) -> None:
        tf = normalize_timeframe(interval) or str(interval or "").strip()
        if not tf:
            return
        if tf not in ws._kline_cbs:
            ws.on_kline(tf, _on_kline)
        ws.ensure_kline(tf)

    ws.on_ticker(_on_ticker)
    for _tf in (direction_tf, entry_tf, reentry_tf):
        _subscribe_kline(_tf)
    ws.on_order(_on_order)
    bind = getattr(strategy, "bind_kline_feed", None)
    if bind:
        bind(_subscribe_kline)
    logger.info(
        "재진입 기준: 청산가 대비 %s포인트 이상 (분봉 시가는 기준이 아님)",
        f"{reentry_points:g}",
    )

    # 텔레그램 — 프로필(실운영/데모)마다 별도 설정.
    # 봇 토큰이 같으면 같은 채팅으로 발송하고, 명령어 수신은 실운영이 담당(데모는 발송 전용).
    tg = inst.telegram_effective(PROFILE)
    tag = inst.badge(PROFILE)           # 메시지 앞에 붙는 인스턴스 표시
    if tg["enabled"]:
        tg_notify_cfg(
            bot_token=tg["token"],
            chat_ids=tg["chat_ids"],
            enabled=True,
            notify_level=tg["notify_level"],
            tag=tag,
        )
        if tg["poll"]:
            tg_bot_cfg(
                bot_token=tg["token"],
                allowed_chat_ids=tg["chat_ids"],
                rest=rest,
                tag=tag,
            )
        if tg["shared_with"]:
            logger.info(
                "텔레그램: 실운영과 같은 봇 → 같은 채팅으로 발송 (%s)%s",
                ", ".join(tg["chat_ids"]) or "chat_id 없음",
                "" if tg["poll"] else " · 명령어 수신은 실운영이 담당",
            )
        else:
            logger.info("텔레그램: %s 전용 봇 (chat %s)", tag, ", ".join(tg["chat_ids"]) or "없음")

    update_state(
        is_running=True, is_paused=False,
        paper_mode=False, symbol=symbol, strategy_name=strategy_name,
        profile=PROFILE,
        leverage=leverage,
        engine_start_time=time.time(),
    )
    # 이 프로필 전용 UI(Streamlit)와 상태·명령을 주고받는 브릿지
    start_bridge()

    env_name = "데모" if demo else "실운영"
    info(f"엔진 시작 | {symbol} | {env_name} 실주문", "main")
    logger.info("엔진 시작 | %s | %s 실주문", symbol, env_name)

    tasks = []
    if ws_trade is not None:
        tasks.append(asyncio.create_task(ws_trade.run(), name="ws_trade"))
    tasks += [
        asyncio.create_task(strategy.start(), name="strategy"),
        asyncio.create_task(ws.start(), name="ws"),
        asyncio.create_task(_ws_rest_fallback(ws, rest, strategy, symbol), name="ws_fallback"),
        asyncio.create_task(_balance_poller(rest), name="balance"),
        asyncio.create_task(
            log_worker(
                LOG_FILE, LOG_LEVEL, await db.get_conn(),
                retention_days=LOG_RETENTION_DAYS,
            ),
            name="log",
        ),
    ]
    if tg["enabled"]:
        tasks.append(asyncio.create_task(tg_notify_wk(), name="tg_notify"))
        if tg["poll"]:
            tasks.append(asyncio.create_task(polling_worker(), name="tg_bot"))

    try:
        await asyncio.gather(*tasks)
    except asyncio.CancelledError:
        pass
    except Exception as exc:
        error(f"엔진 오류: {exc}", "main")
        raise
    finally:
        try:
            await strategy.stop()
        except Exception:
            pass
        try:
            await ws.stop()
        except Exception:
            pass
        if ws_trade is not None:
            try:
                await ws_trade.stop()
            except Exception:
                pass
        update_state(is_running=False)
        try:
            from ui.state import publish_now
            publish_now()  # UI가 즉시 '중지'로 표시하도록 마지막 스냅샷 기록
        except Exception:
            pass
        info("엔진 종료", "main")
        logger.info("엔진 종료")


# ── API 설정 체크 (CLI 직접 실행 시) ──────────────────────────────────────────
def _check_api_config_cli() -> bool:
    from utils.crypto import api_config_exists, save_api_config

    if api_config_exists():
        return True

    logger.warning("Bitget API 설정이 없습니다. 초기 설정을 진행합니다.")
    print("\n" + "=" * 60)
    print(f"  Bitget API 초기 설정 ({inst.label(PROFILE)} 슬롯)")
    print("=" * 60)

    try:
        import getpass
        api_key = input("  API Key      : ").strip()
        secret = getpass.getpass("  Secret Key   : ").strip()
        passphrase = getpass.getpass("  Passphrase   : ").strip()
        if not api_key or not secret or not passphrase:
            print("\n  ❌ 필수 항목이 비어 있습니다.")
            return False

        enc_pw = getpass.getpass("  암호화 비밀번호 (6자 이상): ").strip()
        enc_pw2 = getpass.getpass("  비밀번호 확인            : ").strip()
        if len(enc_pw) < 6 or enc_pw != enc_pw2:
            print("\n  ❌ 비밀번호 오류")
            return False

        # 이 프로세스의 프로필(--profile) 슬롯에 저장
        save_api_config(api_key, secret, passphrase, enc_pw, profile=PROFILE)

        # 이후 엔진이 바로 쓸 수 있도록 환경변수 설정
        os.environ["TRADING_BITGET_PASSWORD"] = enc_pw
        print("\n  ✅ API 설정 저장 완료\n")
        return True
    except (KeyboardInterrupt, EOFError):
        print("\n설정 취소")
        return False


# ── 엔트리포인트 ───────────────────────────────────────────────────────────────
def main() -> None:
    logger.info("=" * 60)
    logger.info("Bitget 매매 봇 시작 — %s 인스턴스 (포트 %d)", inst.label(PROFILE), UI_PORT)
    logger.info("=" * 60)

    if not _check_api_config_cli():
        logger.error("API 설정이 없습니다. 종료합니다.")
        sys.exit(1)

    if cfg.get("trading", {}).get("paper_mode"):
        logger.warning("설정의 paper_mode 는 더 이상 사용하지 않습니다 — 모든 주문이 실제 Bitget 으로 전송됩니다")

    st_proc = start_streamlit()
    logger.info("UI: http://localhost:%d", UI_PORT)

    try:
        asyncio.run(engine_main())
    except KeyboardInterrupt:
        logger.info("사용자 중단 (Ctrl+C)")
    except ValueError as exc:
        # API 키↔환경 불일치 등 사용자 조치가 필요한 오류
        from utils.bitget_env_check import is_env_mismatch_error
        msg = str(exc)
        logger.error("%s", msg)
        if is_env_mismatch_error(msg) or "30017" in msg or "API 키" in msg:
            print(f"\n❌ {msg}\n", flush=True)
        else:
            logger.exception("설정 오류: %s", exc)
        time.sleep(0.5)
        sys.exit(1)
    except Exception as exc:
        logger.exception("엔진 오류: %s", exc)
        # GUI 서브프로세스에서 로그를 볼 수 있도록 잠시 유지 후 종료
        time.sleep(0.5)
        sys.exit(1)
    finally:
        if st_proc is not None:
            st_proc.terminate()
            try:
                st_proc.wait(timeout=5)
            except Exception:
                st_proc.kill()
        logger.info("종료 완료")


if __name__ == "__main__":
    main()
