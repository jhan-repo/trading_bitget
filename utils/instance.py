"""
실행 프로필 (live / demo) — 완전히 독립된 인스턴스 구성

프로필마다 따로 갖는 것:
  - 엔진 프로세스
  - 설정 파일   config/settings.<profile>.yaml  (종목·그리드·리스크·텔레그램 …)
  - DB          data/trading_<profile>.db
  - 로그        logs/trading_<profile>.log
  - Streamlit   포트 (live=8501, demo=8502)
  - 상태/명령   data/state_<profile>.json, data/cmd_<profile>.json

config/settings.yaml 은 "기본 템플릿" 이며, 프로필 설정 파일이 없을 때
한 번 복사해서 만든다 (이후에는 서로 영향 없음).
"""
from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import yaml

ROOT = Path(__file__).resolve().parent.parent

PROFILE_LIVE = "live"
PROFILE_DEMO = "demo"
PROFILES = (PROFILE_LIVE, PROFILE_DEMO)

UI_PORTS: Dict[str, int] = {PROFILE_LIVE: 8501, PROFILE_DEMO: 8502}

TEMPLATE_PATH = ROOT / "config" / "settings.yaml"

DEMO_DEFAULT_SYMBOL = "BTC"   # 데모에서 항상 지원되는 종목


def normalize(profile: Optional[str]) -> str:
    return PROFILE_DEMO if str(profile or "").strip().lower() in ("demo", "testnet", "sandbox") else PROFILE_LIVE


def label(profile: str) -> str:
    return "데모" if normalize(profile) == PROFILE_DEMO else "실운영"


def badge(profile: str) -> str:
    return "🟡 데모" if normalize(profile) == PROFILE_DEMO else "🔴 실운영"


# ── 경로 ─────────────────────────────────────────────────────────────────────
def settings_path(profile: str) -> Path:
    return ROOT / "config" / f"settings.{normalize(profile)}.yaml"


def db_path(profile: str) -> str:
    return f"data/trading_{normalize(profile)}.db"


def log_path(profile: str) -> str:
    return f"logs/trading_{normalize(profile)}.log"


def streamlit_log_path(profile: str) -> Path:
    return ROOT / "logs" / f"streamlit_{normalize(profile)}.log"


def state_file(profile: str) -> Path:
    return ROOT / "data" / f"state_{normalize(profile)}.json"


def cmd_file(profile: str) -> Path:
    return ROOT / "data" / f"cmd_{normalize(profile)}.json"


def ui_port(profile: str) -> int:
    return UI_PORTS[normalize(profile)]


# ── 현재 프로필 결정 ──────────────────────────────────────────────────────────
def env_profile() -> Optional[str]:
    """환경변수 TRADING_PROFILE (없으면 None)"""
    v = os.environ.get("TRADING_PROFILE", "").strip().lower()
    return normalize(v) if v in PROFILES else None


def resolve_profile(argv: Optional[Sequence[str]] = None) -> str:
    """
    우선순위: --profile 인자 > 환경변수 TRADING_PROFILE > live
    """
    args = list(argv or [])
    for i, a in enumerate(args):
        if a == "--profile" and i + 1 < len(args):
            return normalize(args[i + 1])
        if a.startswith("--profile="):
            return normalize(a.split("=", 1)[1])
    return env_profile() or PROFILE_LIVE


# ── 설정 파일 ────────────────────────────────────────────────────────────────
def _load_yaml(path: Path) -> Dict[str, Any]:
    if path.exists():
        with open(path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    return {}


def apply_profile_fields(cfg: Dict[str, Any], profile: str) -> Dict[str, Any]:
    """프로필 고정 필드(환경·DB·로그·포트)를 강제 — 사용자가 바꿔도 섞이지 않게"""
    p = normalize(profile)
    api = cfg.setdefault("api", {})
    api["environment"] = p
    api["testnet"] = p == PROFILE_DEMO
    cfg.setdefault("database", {})["path"] = db_path(p)
    cfg.setdefault("logging", {})["file"] = log_path(p)
    cfg.setdefault("ui", {})["port"] = ui_port(p)
    return cfg


def ensure_settings(profile: str) -> Path:
    """
    프로필 설정 파일이 없으면 템플릿(config/settings.yaml)에서 생성.
    이미 있으면 그대로 사용.
    """
    p = normalize(profile)
    path = settings_path(p)
    if path.exists():
        return path

    cfg = copy.deepcopy(_load_yaml(TEMPLATE_PATH))
    apply_profile_fields(cfg, p)

    # Bitget 데모는 일부 종목(약 45개)만 지원 — 템플릿 종목(TQQQ 등)이 없을 수 있어
    # 데모 기본 종목은 항상 지원되는 BTC 로 시작
    if p == PROFILE_DEMO:
        cfg.setdefault("trading", {})["symbol"] = DEMO_DEFAULT_SYMBOL

    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        yaml.dump(cfg, f, allow_unicode=True, default_flow_style=False)
    return path


def load_settings(profile: str) -> Dict[str, Any]:
    path = ensure_settings(profile)
    return apply_profile_fields(_load_yaml(path), profile)


def _split_ids(value: Any) -> List[str]:
    return [x.strip() for x in str(value or "").split(",") if x.strip()]


def telegram_effective(profile: str) -> Dict[str, Any]:
    """
    프로필별 텔레그램 실제 적용값.

    - 텔레그램 설정은 프로필마다 따로 (config/settings.<profile>.yaml)
    - 데모의 봇 토큰이 실운영과 **같으면** → 같은 채팅(실운영 chat_id)으로 발송
      · 명령어 수신(polling)은 같은 토큰으로 두 곳에서 동시에 할 수 없으므로
        실운영이 담당하고, 데모는 발송 전용
    반환: {enabled, token, chat_ids, notify_level, poll, shared_with}
    """
    p = normalize(profile)
    tg = load_settings(p).get("telegram") or {}
    token = str(tg.get("bot_token", "") or "").strip()
    chat_ids = _split_ids(tg.get("chat_id", ""))
    enabled = bool(tg.get("enabled")) and bool(token)
    poll = enabled
    shared_with: Optional[str] = None

    if p == PROFILE_DEMO and token:
        live_tg = load_settings(PROFILE_LIVE).get("telegram") or {}
        if str(live_tg.get("bot_token", "") or "").strip() == token:
            shared_with = PROFILE_LIVE
            live_ids = _split_ids(live_tg.get("chat_id", ""))
            if live_ids:
                chat_ids = live_ids          # 같은 봇 → 같은 곳으로
            if live_tg.get("enabled"):
                poll = False                  # 명령어 수신은 실운영이 담당

    return {
        "enabled": enabled,
        "token": token,
        "chat_ids": chat_ids,
        "notify_level": tg.get("notify_level", "all"),
        "poll": poll,
        "shared_with": shared_with,
    }


def save_settings(profile: str, cfg: Dict[str, Any]) -> None:
    p = normalize(profile)
    apply_profile_fields(cfg, p)
    path = settings_path(p)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        yaml.dump(cfg, f, allow_unicode=True, default_flow_style=False)


def persist_first_entry_usdt(
    amount: float, profile: Optional[str] = None, unit: Optional[str] = None,
) -> bool:
    """매매 페이지 첫 진입 금액·단위를 프로필 설정의 grid 에 남긴다.

    엔진을 다시 시작해도 같은 금액과 단위를 읽게 한다. 프로필이 없으면 파일을 쓰지 않는다.
    unit 이 None 이면 금액만 맞추고 기존 단위는 그대로 둔다.
    """
    p = env_profile() if profile is None else normalize(profile)
    if p not in PROFILES:
        return False
    try:
        amount_f = float(amount)
    except (TypeError, ValueError):
        return False
    if amount_f < 0:
        return False
    cfg = load_settings(p)
    grid = dict(cfg.get("grid") or {})
    changed = False
    prev = float(grid.get("first_entry_usdt") or 0.0)
    if abs(prev - amount_f) >= 1e-9:
        grid["first_entry_usdt"] = amount_f
        changed = True
    if unit is not None:
        from strategies.strategy_01_grid_martingale.entry_amount import normalize_entry_unit
        unit_n = normalize_entry_unit(unit)
        if grid.get("first_entry_unit") != unit_n:
            grid["first_entry_unit"] = unit_n
            changed = True
    if not changed:
        return True
    cfg["grid"] = grid
    save_settings(p, cfg)
    return True


def persist_reentry_rule(
    timeframe: Optional[str] = None,
    points: Optional[float] = None,
    profile: Optional[str] = None,
) -> bool:
    """매매 페이지의 재진입 기준 타임프레임·포인트를 프로필 설정의 timeframe 에 남긴다.

    direction_tf(사이클 중 추세 전환)와 종목은 건드리지 않는다.
    엔진을 다시 시작해도 같은 값을 읽는다. 프로필이 없으면 파일을 쓰지 않는다.
    """
    from strategies.strategy_01_grid_martingale.reentry_move import (
        normalize_timeframe,
        parse_points,
    )

    p = env_profile() if profile is None else normalize(profile)
    if p not in PROFILES:
        return False
    tf: Optional[str] = None
    if timeframe is not None:
        tf = normalize_timeframe(timeframe)
        if not tf:
            return False
    pts: Optional[float] = None
    if points is not None:
        pts = parse_points(points)
        if pts is None:
            return False
    if tf is None and pts is None:
        return False
    cfg = load_settings(p)
    block = dict(cfg.get("timeframe") or {})
    changed = False
    if tf is not None and block.get("reentry_tf") != tf:
        block["reentry_tf"] = tf
        changed = True
    if pts is not None:
        try:
            prev = float(block.get("reentry_points"))
        except (TypeError, ValueError):
            prev = None
        if prev is None or abs(prev - pts) >= 1e-9:
            block["reentry_points"] = pts
            changed = True
    if not changed:
        return True
    cfg["timeframe"] = block
    save_settings(p, cfg)
    return True
