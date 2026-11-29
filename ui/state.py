"""
엔진 ↔ Streamlit UI 공유 상태 객체
thread-safe 읽기/쓰기 (Lock 사용)
"""
from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import List, Dict, Any


@dataclass
class OrderSnapshot:
    order_id: str = ""
    side: str = ""          # long / short
    price: float = 0.0
    qty: float = 0.0
    status: str = ""
    is_maker: bool = True
    fee: float = 0.0
    created_at: float = 0.0


@dataclass
class SharedState:
    # ── 시세 ──────────────────────────────────
    last_price: float = 0.0
    mark_price: float = 0.0
    bid_price: float = 0.0
    ask_price: float = 0.0
    funding_rate: float = 0.0

    # ── 롱 포지션 ─────────────────────────────
    long_qty: float = 0.0
    long_avg_price: float = 0.0
    long_liq_price: float = 0.0
    long_unrealized_pnl: float = 0.0
    long_margin: float = 0.0
    long_entries: int = 0           # 추가 진입 횟수

    # ── 숏 포지션 ─────────────────────────────
    short_qty: float = 0.0
    short_avg_price: float = 0.0
    short_liq_price: float = 0.0
    short_unrealized_pnl: float = 0.0
    short_margin: float = 0.0
    short_entries: int = 0

    # ── 바스켓 ────────────────────────────────
    basket_pnl: float = 0.0         # 합산 미실현 P&L
    basket_pnl_pct: float = 0.0     # 합산 P&L %
    basket_tp_pct: float = 0.05     # 익절 목표 %
    basket_id: int = 0              # 현재 바스켓 ID
    margin_loss_pct: float = 0.0    # 격리 마진 손실률

    # ── 계좌 ──────────────────────────────────
    available_usdt: float = 0.0
    total_equity: float = 0.0
    total_margin_used: float = 0.0

    # ── 엔진 상태 ─────────────────────────────
    is_running: bool = False
    is_paused: bool = False
    paper_mode: bool = False        # 과거 호환용 — 항상 실주문이므로 False
    api_permission: str = ""        # write(주문 가능) | read(읽기 전용) | unknown
    api_permission_source: str = ""  # account_info | probe
    account_type: str = ""          # UTA | 클래식
    profile: str = ""               # live | demo (독립 인스턴스 식별)
    symbol: str = ""
    strategy_name: str = "strategy_01"
    engine_start_time: float = 0.0
    awaiting_entry: bool = False       # 대시보드에서 첫 진입 방향을 기다리는 중
    initial_direction: str = ""         # 이번 사이클에 고른 첫 진입 방향 long/short

    # ── 오늘 통계 ─────────────────────────────
    today_realized_pnl: float = 0.0
    today_fee: float = 0.0
    today_net_pnl: float = 0.0
    today_trades: int = 0
    today_reversals: int = 0
    today_maker_count: int = 0
    today_taker_count: int = 0

    # ── 최근 주문 목록 (최대 50개) ───────────────
    recent_orders: List[Dict[str, Any]] = field(default_factory=list)

    # ── P&L 히스토리 (차트용, 최대 1000포인트) ──
    pnl_history: List[Dict[str, Any]] = field(default_factory=list)

    # ── UI → 엔진 명령 플래그 ──────────────────
    cmd_pause: bool = False
    cmd_resume: bool = False
    cmd_close_all: bool = False
    cmd_close_all_confirmed: bool = False
    cmd_start_long: bool = False
    cmd_start_short: bool = False

    # ── 에러 메시지 ───────────────────────────
    last_error: str = ""
    last_error_time: float = 0.0


# 싱글톤 인스턴스 + Lock
_state = SharedState()
_lock = threading.Lock()

# ── 프로세스 간 브릿지 (프로필별 독립 인스턴스) ───────────────────────────────
# 엔진(asyncio)과 Streamlit 은 서로 다른 프로세스이므로 메모리 싱글톤이 공유되지 않는다.
#   엔진  : 1초마다 data/state_<profile>.json 스냅샷 기록, data/cmd_<profile>.json 명령 수신
#   UI    : TRADING_ROLE=ui 이면 get_state() 가 스냅샷 파일을 읽고,
#           update_state(cmd_*) 는 명령 파일로 전달한다.
_CMD_KEYS = (
    "cmd_pause", "cmd_resume", "cmd_close_all", "cmd_close_all_confirmed",
    "cmd_start_long", "cmd_start_short",
)
_STALE_SEC = 6.0
_ui_cache: Dict[str, Any] = {"mtime": 0.0, "state": None}


def _profile() -> str:
    return os.environ.get("TRADING_PROFILE", "").strip().lower()


def _is_ui_role() -> bool:
    return os.environ.get("TRADING_ROLE", "") == "ui" and _profile() in ("live", "demo")


def _state_path() -> Path:
    from utils.instance import state_file
    return state_file(_profile())


def _cmd_path() -> Path:
    from utils.instance import cmd_file
    return cmd_file(_profile())


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _publish_snapshot() -> None:
    with _lock:
        data = asdict(_state)
    data["_published_at"] = time.time()
    _atomic_write(_state_path(), json.dumps(data, ensure_ascii=False, default=str))


def _apply_commands() -> None:
    path = _cmd_path()
    if not path.exists():
        return
    try:
        cmds = json.loads(path.read_text(encoding="utf-8") or "{}")
        path.unlink(missing_ok=True)
    except Exception:
        return
    with _lock:
        for k in _CMD_KEYS:
            if cmds.get(k):
                setattr(_state, k, True)


def publish_now() -> None:
    """엔진 종료 직전 등 즉시 스냅샷 기록"""
    if _profile() in ("live", "demo"):
        _publish_snapshot()


def start_bridge(interval: float = 1.0) -> threading.Thread | None:
    """
    엔진 프로세스에서 호출 — 상태 스냅샷 발행 + UI 명령 수신 스레드 시작.
    TRADING_PROFILE 이 없으면(레거시 단일 실행) 아무것도 하지 않는다.
    """
    if _profile() not in ("live", "demo"):
        return None

    def _loop() -> None:
        while True:
            try:
                _apply_commands()
                _publish_snapshot()
            except Exception:
                pass
            time.sleep(interval)

    t = threading.Thread(target=_loop, name="state-bridge", daemon=True)
    t.start()
    return t


def _load_snapshot() -> SharedState:
    """UI 프로세스: 엔진이 발행한 스냅샷 로드 (mtime 캐시)"""
    path = _state_path()
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return SharedState(profile=_profile())  # 엔진 미기동

    if _ui_cache["state"] is not None and _ui_cache["mtime"] == mtime:
        st: SharedState = _ui_cache["state"]
    else:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return _ui_cache["state"] or SharedState(profile=_profile())
        published = float(raw.pop("_published_at", 0.0) or 0.0)
        names = {f.name for f in fields(SharedState)}
        st = SharedState(**{k: v for k, v in raw.items() if k in names})
        st._published_at = published  # type: ignore[attr-defined]
        _ui_cache["mtime"] = mtime
        _ui_cache["state"] = st

    # 오래된 스냅샷 = 엔진 종료/중단
    if time.time() - getattr(st, "_published_at", 0.0) > _STALE_SEC:
        st.is_running = False
    return st


def get_state() -> SharedState:
    """현재 SharedState 반환 (UI 프로세스는 엔진 스냅샷 파일 기준)"""
    if _is_ui_role():
        return _load_snapshot()
    with _lock:
        return _state


def update_state(**kwargs: Any) -> None:
    """상태 업데이트 (thread-safe). UI 프로세스의 cmd_* 는 명령 파일로 전달."""
    if _is_ui_role():
        cmds = {k: bool(v) for k, v in kwargs.items() if k in _CMD_KEYS and v}
        if cmds:
            path = _cmd_path()
            try:
                cur = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            except Exception:
                cur = {}
            cur.update(cmds)
            _atomic_write(path, json.dumps(cur))
        return
    with _lock:
        for k, v in kwargs.items():
            if hasattr(_state, k):
                setattr(_state, k, v)


def append_order(order: Dict[str, Any]) -> None:
    """최근 주문 목록에 추가 (최대 50개 유지)"""
    with _lock:
        _state.recent_orders.insert(0, order)
        if len(_state.recent_orders) > 50:
            _state.recent_orders.pop()


def append_pnl_point(pnl: float, timestamp: float | None = None) -> None:
    """P&L 히스토리에 포인트 추가 (최대 1000개 유지)"""
    with _lock:
        _state.pnl_history.append({
            "ts": timestamp or time.time(),
            "pnl": pnl,
        })
        if len(_state.pnl_history) > 1000:
            _state.pnl_history.pop(0)


def set_error(message: str) -> None:
    """에러 메시지 기록"""
    with _lock:
        _state.last_error = message
        _state.last_error_time = time.time()
