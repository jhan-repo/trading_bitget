"""
API 키 AES-256-GCM 암호화/복호화
실운영(live) · 데모(demo) 자격증명을 한 파일에 분리 저장.
암호화 비밀번호는 실운영·데모 공통 1개 (같은 파일·같은 비밀번호).

파일 형식 (복호화 후 JSON):
{
  "live": {"key": "...", "secret": "...", "passphrase": "..."},
  "demo": {"key": "...", "secret": "...", "passphrase": "..."}
}

구버전 단일 형식 {"key","secret","passphrase"} 은 로드 시 live 슬롯으로 마이그레이션.
"""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path
from typing import Any, Dict, Optional

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from cryptography.hazmat.primitives import hashes


_ENC_PATH = Path("config/api_config.enc")
_SALT_LEN = 16
_NONCE_LEN = 12
_ITER = 390_000

Profile = str  # "live" | "demo"


def _derive_key(password: str, salt: bytes) -> bytes:
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=_ITER,
    )
    return kdf.derive(password.encode())


def _encrypt_blob(data: dict, password: str) -> str:
    salt = os.urandom(_SALT_LEN)
    nonce = os.urandom(_NONCE_LEN)
    derived = _derive_key(password, salt)
    ciphertext = AESGCM(derived).encrypt(nonce, json.dumps(data).encode(), None)
    return base64.b64encode(salt + nonce + ciphertext).decode()


def _decrypt_blob(password: str) -> dict:
    if not _ENC_PATH.exists():
        raise FileNotFoundError("API 설정 파일이 없습니다. UI에서 먼저 저장하세요.")

    raw = base64.b64decode(_ENC_PATH.read_text())
    salt = raw[:_SALT_LEN]
    nonce = raw[_SALT_LEN: _SALT_LEN + _NONCE_LEN]
    ciphertext = raw[_SALT_LEN + _NONCE_LEN:]

    derived = _derive_key(password, salt)
    try:
        plaintext = AESGCM(derived).decrypt(nonce, ciphertext, None)
    except Exception as exc:
        raise ValueError("비밀번호가 틀렸거나 파일이 손상되었습니다.") from exc
    return json.loads(plaintext)


def _normalize_store(data: dict) -> Dict[str, Any]:
    """구버전 단일 키 → live/demo 구조로 정규화"""
    if "live" in data or "demo" in data:
        return {
            "live": data.get("live") or {},
            "demo": data.get("demo") or {},
        }
    # 구버전: 최상위에 key/secret/passphrase
    if "key" in data:
        return {"live": dict(data), "demo": {}}
    return {"live": {}, "demo": {}}


def _has_creds(slot: dict | None) -> bool:
    if not slot:
        return False
    return bool(slot.get("key") and slot.get("secret") and slot.get("passphrase"))


def api_config_exists() -> bool:
    return _ENC_PATH.exists()


def profile_exists(password: str, profile: Profile) -> bool:
    """해당 프로필(live/demo) 자격증명이 있는지"""
    store = _normalize_store(_decrypt_blob(password))
    return _has_creds(store.get(profile))


def list_profiles(password: str) -> Dict[str, bool]:
    """{"live": True/False, "demo": True/False}"""
    store = _normalize_store(_decrypt_blob(password))
    return {
        "live": _has_creds(store.get("live")),
        "demo": _has_creds(store.get("demo")),
    }


def save_api_config(
    key: str,
    secret: str,
    passphrase: str,
    password: str,
    profile: Profile = "live",
) -> None:
    """
    지정 프로필(live|demo) API 자격증명 저장.
    다른 프로필은 유지 (같은 암호화 비밀번호 필요 — 파일이 있으면 기존 복호화 후 병합).
    """
    profile = "demo" if profile == "demo" else "live"
    store: Dict[str, Any] = {"live": {}, "demo": {}}

    if _ENC_PATH.exists():
        try:
            store = _normalize_store(_decrypt_blob(password))
        except ValueError:
            # 비밀번호가 다르면 새 파일로 덮어쓰기 전 확인은 UI에서 처리
            raise

    store[profile] = {"key": key, "secret": secret, "passphrase": passphrase}

    _ENC_PATH.parent.mkdir(parents=True, exist_ok=True)
    _ENC_PATH.write_text(_encrypt_blob(store, password))


def load_api_config(password: str, profile: Profile = "live") -> dict[str, str]:
    """지정 프로필 자격증명 로드"""
    profile = "demo" if profile == "demo" else "live"
    store = _normalize_store(_decrypt_blob(password))
    slot = store.get(profile) or {}
    if not _has_creds(slot):
        raise FileNotFoundError(
            f"{'실운영' if profile == 'live' else '데모'} API가 저장되어 있지 않습니다."
        )
    return {
        "key": slot["key"],
        "secret": slot["secret"],
        "passphrase": slot["passphrase"],
    }


def reset_api_config(profile: Optional[Profile] = None, password: Optional[str] = None) -> bool:
    """
    profile=None  → 전체 삭제
    profile=live|demo + password → 해당 슬롯만 비움
    """
    if profile is None or password is None:
        if not _ENC_PATH.exists():
            return False
        _ENC_PATH.unlink()
        return True

    store = _normalize_store(_decrypt_blob(password))
    store[profile if profile == "demo" else "live"] = {}
    if not _has_creds(store.get("live")) and not _has_creds(store.get("demo")):
        _ENC_PATH.unlink(missing_ok=True)
        return True
    _ENC_PATH.write_text(_encrypt_blob(store, password))
    return True


def verify_password(password: str) -> bool:
    try:
        _decrypt_blob(password)
        return True
    except Exception:
        return False


def get_key_hint(password: str, profile: Profile = "live") -> dict[str, str]:
    try:
        cfg = load_api_config(password, profile)
    except Exception:
        return {"key_hint": "(미등록)", "passphrase_set": "미설정", "registered": "no"}
    key = cfg.get("key", "")
    hint = (key[:4] + "*" * (len(key) - 4)) if len(key) > 4 else "****"
    return {
        "key_hint": hint,
        "passphrase_set": "설정됨" if cfg.get("passphrase") else "미설정",
        "registered": "yes",
    }
