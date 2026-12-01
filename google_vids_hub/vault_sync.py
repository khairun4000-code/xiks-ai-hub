"""AES/Fernet PBKDF2-HMAC-SHA256 Encrypted GitHub Vault Sync for XIKS AI Hub.

- Never stores plain-text cookies, emails, or secret keys in Git.
- Local config lives strictly in %LOCALAPPDATA%\\XiksAI\\config.json (outside Git).
- Admin PC: encrypts accounts.json -> vault/*.vault.enc and git pushes automatically.
- Client PC (Dhaka): git pulls vault/*.vault.enc and decrypts -> accounts.json automatically.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import subprocess
import time
import urllib.request
from typing import Any, Dict, Optional

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

LOCAL_CONFIG_DIR = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "XiksAI")
LOCAL_CONFIG_PATH = os.path.join(LOCAL_CONFIG_DIR, "config.json")
MAGIC_PREFIX = b"XIKSV1:"
PBKDF2_ITERATIONS = 600_000


def _derive_fernet_key(passcode: str, salt: bytes) -> bytes:
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=PBKDF2_ITERATIONS,
    )
    return base64.urlsafe_b64encode(kdf.derive(passcode.strip().encode("utf-8")))


def encrypt_json_bytes(plain_bytes: bytes, passcode: str) -> bytes:
    salt = os.urandom(16)
    key = _derive_fernet_key(passcode, salt)
    token = Fernet(key).encrypt(plain_bytes)
    payload = base64.urlsafe_b64encode(salt) + b":" + token
    return MAGIC_PREFIX + payload


def decrypt_json_bytes(enc_bytes: bytes, passcode: str) -> bytes:
    raw = enc_bytes.strip()
    if not raw.startswith(MAGIC_PREFIX):
        raise ValueError("Invalid vault header.")
    rest = raw[len(MAGIC_PREFIX):]
    salt_b64, token = rest.split(b":", 1)
    salt = base64.urlsafe_b64decode(salt_b64)
    key = _derive_fernet_key(passcode, salt)
    try:
        return Fernet(key).decrypt(token)
    except InvalidToken as exc:
        raise ValueError("Incorrect XIKS Vault PIN / Passcode.") from exc


def load_local_config() -> Dict[str, Any]:
    if not os.path.exists(LOCAL_CONFIG_PATH):
        return {}
    try:
        with open(LOCAL_CONFIG_PATH, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_local_config(cfg: Dict[str, Any]) -> None:
    os.makedirs(LOCAL_CONFIG_DIR, exist_ok=True)
    with open(LOCAL_CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)


def get_vault_file_path(hub_kind: str, cfg: Optional[Dict[str, Any]] = None) -> Optional[str]:
    cfg = cfg if cfg is not None else load_local_config()
    repo_dir = cfg.get("repo_dir")
    if not repo_dir or not os.path.isdir(repo_dir):
        return None
    return os.path.join(repo_dir, "vault", f"{hub_kind}.vault.enc")


def export_encrypted_vault(hub_kind: str, accounts_json_path: str) -> Dict[str, Any]:
    """Encrypt local accounts.json into repo/vault/{hub_kind}.vault.enc."""
    cfg = load_local_config()
    passcode = str(cfg.get("vault_passcode") or "").strip()
    repo_dir = cfg.get("repo_dir")
    if not passcode or not repo_dir or not os.path.isdir(repo_dir):
        return {"ok": False, "reason": "Vault config not initialized"}
    if not os.path.exists(accounts_json_path):
        return {"ok": False, "reason": "accounts.json missing"}

    with open(accounts_json_path, "rb") as f:
        plain = f.read()

    vault_dir = os.path.join(repo_dir, "vault")
    os.makedirs(vault_dir, exist_ok=True)
    vault_path = os.path.join(vault_dir, f"{hub_kind}.vault.enc")

    # Avoid re-encrypting if underlying plaintext SHA256 hasn't changed since last export
    digest = hashlib.sha256(plain).hexdigest()
    meta_key = f"last_export_sha_{hub_kind}"
    if cfg.get(meta_key) == digest and os.path.exists(vault_path):
        return {"ok": True, "changed": False, "vaultPath": vault_path}

    enc = encrypt_json_bytes(plain, passcode)
    with open(vault_path, "wb") as f:
        f.write(enc)

    cfg[meta_key] = digest
    save_local_config(cfg)
    return {"ok": True, "changed": True, "vaultPath": vault_path}


def import_encrypted_vault(hub_kind: str, accounts_json_path: str) -> Dict[str, Any]:
    """Decrypt repo/vault/{hub_kind}.vault.enc into local accounts.json if newer/different."""
    cfg = load_local_config()
    passcode = str(cfg.get("vault_passcode") or "").strip()
    vault_path = get_vault_file_path(hub_kind, cfg)
    if not passcode or not vault_path or not os.path.exists(vault_path):
        return {"ok": False, "reason": "Vault file or passcode not available"}

    with open(vault_path, "rb") as f:
        enc = f.read()

    plain = decrypt_json_bytes(enc, passcode)
    parsed = json.loads(plain.decode("utf-8"))

    existing_bytes = b""
    if os.path.exists(accounts_json_path):
        with open(accounts_json_path, "rb") as f:
            existing_bytes = f.read()

    if hashlib.sha256(existing_bytes).hexdigest() == hashlib.sha256(plain).hexdigest():
        return {"ok": True, "updated": False, "accounts": len(parsed.get("accounts", parsed) if isinstance(parsed, dict) else parsed)}

    os.makedirs(os.path.dirname(accounts_json_path), exist_ok=True)
    tmp_path = accounts_json_path + ".tmp"
    with open(tmp_path, "wb") as f:
        f.write(plain)
    os.replace(tmp_path, accounts_json_path)
    return {"ok": True, "updated": True, "accounts": len(parsed.get("accounts", parsed) if isinstance(parsed, dict) else parsed)}


def git_push_vault_sync() -> Dict[str, Any]:
    """Export both Vids & Flow encrypted vaults and push to GitHub."""
    cfg = load_local_config()
    repo_dir = cfg.get("repo_dir")
    if not repo_dir or not os.path.isdir(os.path.join(repo_dir, ".git")):
        return {"ok": False, "error": "Git repo not configured"}

    vids_json = cfg.get("vids_accounts_path")
    flow_json = cfg.get("flow_accounts_path")
    if vids_json and os.path.exists(vids_json):
        export_encrypted_vault("vids", vids_json)
    if flow_json and os.path.exists(flow_json):
        export_encrypted_vault("flow", flow_json)

    try:
        subprocess.run(["git", "add", "vault/"], cwd=repo_dir, check=True, capture_output=True, text=True, timeout=15)
        st = subprocess.run(["git", "status", "--porcelain", "vault/"], cwd=repo_dir, capture_output=True, text=True, timeout=10)
        if not st.stdout.strip():
            return {"ok": True, "pushed": False, "message": "Already up to date on GitHub"}
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        subprocess.run(
            ["git", "commit", "-m", f"Sync encrypted XIKS account vault ({ts})"],
            cwd=repo_dir,
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
        subprocess.run(["git", "push", "origin", "main"], cwd=repo_dir, check=True, capture_output=True, text=True, timeout=30)
        fresh_cfg = load_local_config()
        fresh_cfg["last_sync_at"] = ts
        save_local_config(fresh_cfg)
        return {"ok": True, "pushed": True, "syncedAt": ts}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def git_pull_and_import(hub_kind: str, accounts_json_path: str) -> Dict[str, Any]:
    """Fetch latest encrypted vault over HTTPS from GitHub (no Git needed on Client PC!) and decrypt into accounts.json."""
    cfg = load_local_config()
    passcode = str(cfg.get("vault_passcode") or "").strip()
    if not passcode:
        return {"ok": False, "error": "Vault PIN not set yet"}

    raw_url = f"https://raw.githubusercontent.com/khairun4000-code/xiks-ai-hub/main/vault/{hub_kind}.vault.enc?t={int(time.time())}"
    try:
        req = urllib.request.Request(
            raw_url,
            headers={"User-Agent": "XiksAI-Sync/1.0", "Cache-Control": "no-cache", "Pragma": "no-cache"},
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            enc_bytes = resp.read()

        vault_path = get_vault_file_path(hub_kind, cfg)
        if vault_path:
            os.makedirs(os.path.dirname(vault_path), exist_ok=True)
            with open(vault_path, "wb") as vf:
                vf.write(enc_bytes)

        plain = decrypt_json_bytes(enc_bytes, passcode)
        parsed = json.loads(plain.decode("utf-8"))

        existing_bytes = b""
        if os.path.exists(accounts_json_path):
            with open(accounts_json_path, "rb") as f:
                existing_bytes = f.read()

        updated = hashlib.sha256(existing_bytes).hexdigest() != hashlib.sha256(plain).hexdigest()
        if updated:
            os.makedirs(os.path.dirname(accounts_json_path), exist_ok=True)
            tmp_path = accounts_json_path + ".tmp"
            with open(tmp_path, "wb") as f:
                f.write(plain)
            os.replace(tmp_path, accounts_json_path)

        cfg["last_sync_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        save_local_config(cfg)
        return {
            "ok": True,
            "updated": updated,
            "accounts": len(parsed.get("accounts", parsed) if isinstance(parsed, dict) else parsed),
            "syncedAt": cfg["last_sync_at"],
        }
    except Exception as exc:
        # Fallback to local vault file if offline
        local_res = import_encrypted_vault(hub_kind, accounts_json_path)
        if local_res.get("ok"):
            return local_res
        return {"ok": False, "error": str(exc)}


async def background_vault_sync_loop(hub_kind: str, accounts_json_path: str, is_primary_pusher: bool = False) -> None:
    """Admin mode: auto-push encrypted vault within seconds of local changes. Client mode: auto-pull every 45s."""
    await asyncio.sleep(3)
    while True:
        try:
            cfg = load_local_config()
            mode = cfg.get("mode", "")
            if mode == "admin" and is_primary_pusher:
                await asyncio.to_thread(git_push_vault_sync)
                await asyncio.sleep(12)
            elif mode == "client":
                await asyncio.to_thread(git_pull_and_import, hub_kind, accounts_json_path)
                await asyncio.sleep(45)
            else:
                await asyncio.sleep(20)
        except Exception:
            await asyncio.sleep(20)
