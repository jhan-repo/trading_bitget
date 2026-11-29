"""
거래소 환경: live(실운영) / demo(데모)

규칙:
  - 실운영·데모 키 모두 있음 → 기본 실운영, 데모 선택 가능
  - 실운영 키만 있음 → 실운영만
  - 데모 키만 있음 → 데모만
  - 둘 다 없음 → 설정 필요

설정 키:
  api.environment: "live" | "demo"
  api.testnet: true/false   (구버전 호환)
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple


ENV_LIVE = "live"
ENV_DEMO = "demo"


def available_environments(has_live: bool, has_demo: bool) -> List[str]:
    """선택 가능한 환경 목록"""
    opts: List[str] = []
    if has_live:
        opts.append(ENV_LIVE)
    if has_demo:
        opts.append(ENV_DEMO)
    return opts


def resolve_environment(
    has_live: bool,
    has_demo: bool,
    preferred: Optional[str] = None,
) -> str:
    """
    사용할 환경 결정.
    - preferred 가 가능 목록에 있으면 그대로 사용
    - 없으면 기본: live 우선, 없으면 demo
    """
    opts = available_environments(has_live, has_demo)
    if not opts:
        raise ValueError("실운영·데모 API가 모두 없습니다. API를 먼저 등록하세요.")

    pref = (preferred or "").strip().lower()
    if pref in opts:
        return pref

    # 기본값: 실운영 우선
    if ENV_LIVE in opts:
        return ENV_LIVE
    return ENV_DEMO


def get_environment(cfg: Dict[str, Any] | None = None) -> str:
    """settings에 저장된 값 (표시·preferred 용)."""
    api = (cfg or {}).get("api", {}) if cfg else {}
    env = str(api.get("environment", "")).strip().lower()
    if env in (ENV_LIVE, ENV_DEMO):
        return env
    if api.get("testnet") is True:
        return ENV_DEMO
    return ENV_LIVE


def sync_environment_from_keys(
    cfg: Dict[str, Any],
    has_live: bool,
    has_demo: bool,
    preferred: Optional[str] = None,
) -> Tuple[str, Dict[str, Any]]:
    """
    키 등록 상태 + (선택) preferred 로 environment 동기화.
    preferred 가 None 이면 settings 의 현재 값을 preferred 로 사용.
    """
    if preferred is None:
        preferred = get_environment(cfg)
    env = resolve_environment(has_live, has_demo, preferred=preferred)
    set_environment(cfg, env)
    return env, cfg


def is_demo(cfg: Dict[str, Any] | None = None) -> bool:
    return get_environment(cfg) == ENV_DEMO


def is_live(cfg: Dict[str, Any] | None = None) -> bool:
    return get_environment(cfg) == ENV_LIVE


def set_environment(cfg: Dict[str, Any], environment: str) -> Dict[str, Any]:
    env = ENV_DEMO if str(environment).lower() in (ENV_DEMO, "testnet", "sandbox") else ENV_LIVE
    api = cfg.setdefault("api", {})
    api["environment"] = env
    api["testnet"] = env == ENV_DEMO
    return cfg


def env_label(environment: str) -> str:
    if environment == ENV_DEMO:
        return "데모 (Demo)"
    return "실운영 (Live)"


def env_badge(environment: str) -> str:
    if environment == ENV_DEMO:
        return "🟡 데모 모드"
    return "🔴 실운영 모드"


def env_rule_caption(has_live: bool, has_demo: bool) -> str:
    if has_live and has_demo:
        return "실운영·데모 API가 모두 있습니다. 기본은 실운영이며, 데모로 전환할 수 있습니다."
    if has_live:
        return "실운영 API만 등록되어 실운영 모드로만 동작합니다."
    if has_demo:
        return "실운영 API가 없어 데모 모드로만 동작합니다."
    return "API를 등록하면 모드가 결정됩니다."
