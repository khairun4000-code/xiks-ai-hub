"""Persistent JSON storage for saved browser cookie accounts."""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import tempfile
import urllib.request
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STORE_PATH = os.path.join(BASE_DIR, "accounts.json")

DEFAULT_DOLA_URL = "https://labs.google/fx/tools/flow"

DOMAIN_URL_MAP = {
    "google.com": "https://labs.google/fx/tools/flow",
    "labs.google": "https://labs.google/fx/tools/flow",
    "docs.google.com": "https://labs.google/fx/tools/flow",
    "dola.com": "https://www.dola.com/",
    "cici.com": "https://www.cici.com/",
    "minimax.io": "https://www.minimax.io/",
    "hailuoai.video": "https://hailuoai.video/",
    "muse.ai": "https://muse.ai/",
    "chatgpt.com": "https://chatgpt.com/",
    "claude.ai": "https://claude.ai/",
}


def now_iso() -> str:
    """Return the current local ISO timestamp."""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def normalize_cookies(raw_cookies: Any) -> List[Dict[str, Any]]:
    """Validate and normalize a Cookie-Editor JSON array or object wrapper."""
    if isinstance(raw_cookies, str):
        raw_cookies = json.loads(raw_cookies)

    if isinstance(raw_cookies, dict) and isinstance(raw_cookies.get("cookies"), list):
        raw_cookies = raw_cookies["cookies"]

    if not isinstance(raw_cookies, list) or len(raw_cookies) == 0:
        raise ValueError("Cookies must be a non-empty JSON array of cookie objects.")

    cleaned: List[Dict[str, Any]] = []
    for idx, item in enumerate(raw_cookies):
        if not isinstance(item, dict):
            raise ValueError(f"Cookie entry #{idx + 1} must be an object.")
        name = str(item.get("name", "")).strip()
        value = str(item.get("value", ""))
        domain = str(item.get("domain", "")).strip()
        if not name or not domain:
            raise ValueError(f"Cookie entry #{idx + 1} is missing 'name' or 'domain'.")

        entry: Dict[str, Any] = {
            "domain": domain,
            "hostOnly": bool(item.get("hostOnly", not domain.startswith("."))),
            "httpOnly": bool(item.get("httpOnly", False)),
            "name": name,
            "path": str(item.get("path") or "/"),
            "sameSite": item.get("sameSite"),
            "secure": bool(item.get("secure", False)),
            "session": bool(item.get("session", False)),
            "storeId": item.get("storeId"),
            "value": value,
        }
        if item.get("expirationDate") is not None:
            try:
                entry["expirationDate"] = float(item["expirationDate"])
            except (TypeError, ValueError):
                pass
        cleaned.append(entry)

    return cleaned


def extract_primary_domain(cookies: List[Dict[str, Any]]) -> str:
    """Return the primary root domain across a list of cookies."""
    for c in cookies:
        d = c.get("domain", "").lstrip(".")
        if "google.com" in d:
            return "google.com"
    for c in cookies:
        d = c.get("domain", "").lstrip(".")
        if d:
            parts = d.split(".")
            if len(parts) >= 2:
                return ".".join(parts[-2:])
            return d
    return "google.com"


def detect_target_url(cookies: List[Dict[str, Any]], explicit_url: Optional[str] = None) -> str:
    """Resolve the best target URL to open for a cookie set."""
    if explicit_url and explicit_url.strip():
        url = explicit_url.strip()
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        return url

    primary = extract_primary_domain(cookies).lower()
    if primary in DOMAIN_URL_MAP:
        return DOMAIN_URL_MAP[primary]
    return f"https://www.{primary}/"


def _load_raw_store() -> Dict[str, Any]:
    if not os.path.exists(STORE_PATH):
        return {"accounts": []}
    with open(STORE_PATH, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict) or not isinstance(data.get("accounts"), list):
        return {"accounts": []}
    return data


def _save_raw_store(data: Dict[str, Any]) -> None:
    os.makedirs(BASE_DIR, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=BASE_DIR, prefix="accounts_", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        os.replace(tmp_path, STORE_PATH)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def compute_expiry_status(cookies: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Inspect key auth cookies (e.g. sessionid_ss) for expiration metadata."""
    now_ts = datetime.now(timezone.utc).timestamp()
    key_names = {"sessionid_ss", "sid_ucp_v1", "ssid_ucp_v1", "uid_tt_ss", "__Secure-1PSID"}
    expirations: List[float] = []
    for c in cookies:
        exp = c.get("expirationDate")
        if exp is None:
            continue
        if c.get("name") in key_names or not expirations:
            if c.get("name") in key_names:
                expirations.append(float(exp))
    if not expirations:
        expirations = [float(c["expirationDate"]) for c in cookies if c.get("expirationDate") is not None]

    if not expirations:
        return {"status": "session", "earliestExpiry": None, "daysLeft": None}

    earliest = min(expirations)
    days_left = round((earliest - now_ts) / 86400.0, 1)
    status = "expired" if earliest <= now_ts else ("expiring_soon" if days_left < 3 else "valid")
    return {
        "status": status,
        "earliestExpiry": datetime.fromtimestamp(earliest, tz=timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M"),
        "daysLeft": days_left,
    }


def _clean_profile_label(raw_name: Any, gaia_name: str, folder: str) -> str:
    """Avoid storing corrupted base64 data URIs from Chrome Local State as profile labels."""
    txt = str(raw_name or "").strip()
    if not txt or "data:image" in txt or len(txt) > 45:
        return gaia_name or folder
    return txt


def _load_chrome_profiles_by_gaia() -> Dict[str, Dict[str, str]]:
    """Read Chrome Local State profile.info_cache keyed by gaia_id."""
    local_state = os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\User Data\Local State")
    if not os.path.exists(local_state):
        return {}
    try:
        with open(local_state, "r", encoding="utf-8") as f:
            cache = json.load(f).get("profile", {}).get("info_cache", {})
        by_gaia: Dict[str, Dict[str, str]] = {}
        for folder, info in cache.items():
            gid = str(info.get("gaia_id") or "").strip()
            if gid:
                gaia_name = str(info.get("gaia_name") or "").strip()
                by_gaia[gid] = {
                    "folder": folder,
                    "profileName": _clean_profile_label(info.get("name"), gaia_name, folder),
                    "email": str(info.get("user_name") or "").strip(),
                    "gaiaName": gaia_name,
                }
        return by_gaia
    except Exception:
        return {}


def _match_chrome_profile_by_ttwid(cookies: List[Dict[str, Any]]) -> Dict[str, str]:
    """Fallback: match Dola ttwid creation timestamp against recent Chrome History visits to dola.com."""
    ttwid_val = next((str(c.get("value") or "") for c in cookies if c.get("name") == "ttwid"), "")
    if not ttwid_val:
        return {}
    try:
        parts = ttwid_val.replace("%7C", "|").split("|")
        ttwid_ts = int(parts[2])
    except Exception:
        return {}

    user_data = os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\User Data")
    local_state = os.path.join(user_data, "Local State")
    if not os.path.exists(local_state):
        return {}

    try:
        with open(local_state, "r", encoding="utf-8") as f:
            cache = json.load(f).get("profile", {}).get("info_cache", {})
    except Exception:
        return {}

    best_diff = 20.0
    best_match: Dict[str, str] = {}

    for folder, info in cache.items():
        email = str(info.get("user_name") or "").strip()
        if not email:
            continue
        hist_path = os.path.join(user_data, folder, "History")
        if not os.path.exists(hist_path):
            continue
        tmp = tempfile.mktemp(suffix=".db")
        try:
            shutil.copyfile(hist_path, tmp)
            conn = sqlite3.connect(tmp)
            row = conn.execute(
                "SELECT last_visit_time FROM urls WHERE url LIKE '%dola.com%' ORDER BY last_visit_time DESC LIMIT 1"
            ).fetchone()
            conn.close()
            if row and row[0]:
                visit_ts = row[0] / 1_000_000 - 11_644_473_600
                diff = abs(visit_ts - ttwid_ts)
                if diff < best_diff:
                    best_diff = diff
                    gaia_name = str(info.get("gaia_name") or "").strip()
                    p_label = _clean_profile_label(info.get("name"), gaia_name, folder)
                    best_match = {
                        "name": gaia_name or p_label,
                        "email": email,
                        "chromeProfile": f"{p_label} ({folder})",
                    }
        except Exception:
            pass
        finally:
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except Exception:
                    pass

    return best_match


def resolve_dola_identity(cookies: List[Dict[str, Any]]) -> Dict[str, str]:
    """Fetch Dola screen name / platform_uid from /chat/ and match against local Chrome profiles."""
    if extract_primary_domain(cookies).lower() != "dola.com":
        return {}

    result: Dict[str, str] = {}
    try:
        cookie_header = "; ".join(f"{c['name']}={c['value']}" for c in cookies)
        req = urllib.request.Request(
            "https://www.dola.com/chat/",
            headers={
                "Cookie": cookie_header,
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            },
        )
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            html = resp.read().decode("utf-8", errors="ignore")

        m_name = re.search(r'"platform_screen_name":"([^"]+)"', html)
        m_uid = re.search(r'"platform_uid":"([^"]+)"', html)
        screen_name = m_name.group(1).strip() if m_name else ""
        platform_uid = m_uid.group(1).strip() if m_uid else ""

        if screen_name:
            result["name"] = screen_name

        if platform_uid:
            by_gaia = _load_chrome_profiles_by_gaia()
            matched = by_gaia.get(platform_uid)
            if matched:
                if matched.get("email"):
                    result["email"] = matched["email"]
                p_label = matched.get("profileName") or matched.get("folder")
                if p_label:
                    result["chromeProfile"] = f"{p_label} ({matched['folder']})"
                if not result.get("name") and matched.get("gaiaName"):
                    result["name"] = matched["gaiaName"]
    except Exception:
        pass

    if not result.get("email") or not result.get("chromeProfile"):
        fallback = _match_chrome_profile_by_ttwid(cookies)
        if not result.get("name") and fallback.get("name"):
            result["name"] = fallback["name"]
        if not result.get("email") and fallback.get("email"):
            result["email"] = fallback["email"]
        if not result.get("chromeProfile") and fallback.get("chromeProfile"):
            result["chromeProfile"] = fallback["chromeProfile"]

    return result


def serialize_account_summary(acc: Dict[str, Any]) -> Dict[str, Any]:
    """Return UI-safe account metadata without dumping full secret cookie strings on list calls."""
    cookies = acc.get("cookies", [])
    cookie_names = [c.get("name", "") for c in cookies]
    expiry = compute_expiry_status(cookies)
    return {
        "id": acc["id"],
        "name": acc["name"],
        "email": acc.get("email", ""),
        "chromeProfile": acc.get("chromeProfile", ""),
        "url": acc.get("url") or detect_target_url(cookies),
        "domain": acc.get("domain") or extract_primary_domain(cookies),
        "notes": acc.get("notes", ""),
        "cookieCount": len(cookies),
        "cookieNames": cookie_names,
        "expiry": expiry,
        "createdAt": acc.get("createdAt"),
        "updatedAt": acc.get("updatedAt"),
        "lastOpenedAt": acc.get("lastOpenedAt"),
        "openCount": acc.get("openCount", 0),
    }


def list_accounts() -> List[Dict[str, Any]]:
    """Return all saved accounts sorted by creation/update order."""
    data = _load_raw_store()
    return [serialize_account_summary(a) for a in data["accounts"]]


def get_account(account_id: str) -> Optional[Dict[str, Any]]:
    """Fetch a single full account record including cookies."""
    data = _load_raw_store()
    for a in data["accounts"]:
        if a.get("id") == account_id:
            return a
    return None


def add_account(
    name: Optional[str],
    raw_cookies: Any,
    url: Optional[str] = None,
    notes: str = "",
    email: str = "",
    chrome_profile: str = "",
    auto_detect: bool = True,
) -> Dict[str, Any]:
    """Validate and append a new account to the store."""
    cookies = normalize_cookies(raw_cookies)
    target_url = detect_target_url(cookies, url)
    domain = extract_primary_domain(cookies)

    clean_name = (name or "").strip()
    clean_email = (email or "").strip()
    clean_profile = (chrome_profile or "").strip()

    if auto_detect and (not clean_name or not clean_email or not clean_profile):
        detected = resolve_dola_identity(cookies)
        if not clean_name and detected.get("name"):
            clean_name = detected["name"]
        if not clean_email and detected.get("email"):
            clean_email = detected["email"]
        if not clean_profile and detected.get("chromeProfile"):
            clean_profile = detected["chromeProfile"]

    data = _load_raw_store()
    if not clean_name:
        clean_name = clean_email or f"Dola Account {len(data['accounts']) + 1}"

    ts = now_iso()
    record = {
        "id": f"acc_{uuid.uuid4().hex[:10]}",
        "name": clean_name,
        "email": clean_email,
        "chromeProfile": clean_profile,
        "domain": domain,
        "url": target_url,
        "notes": (notes or "").strip(),
        "cookies": cookies,
        "createdAt": ts,
        "updatedAt": ts,
        "lastOpenedAt": None,
        "openCount": 0,
    }

    data["accounts"].append(record)
    _save_raw_store(data)
    return serialize_account_summary(record)


def update_account(
    account_id: str,
    name: Optional[str] = None,
    url: Optional[str] = None,
    notes: Optional[str] = None,
    raw_cookies: Any = None,
    email: Optional[str] = None,
    chrome_profile: Optional[str] = None,
) -> Dict[str, Any]:
    """Update fields or cookies of an existing account."""
    data = _load_raw_store()
    for a in data["accounts"]:
        if a.get("id") == account_id:
            if name is not None:
                clean_name = name.strip()
                if not clean_name:
                    raise ValueError("Account name cannot be empty.")
                a["name"] = clean_name
            if email is not None:
                a["email"] = email.strip()
            if chrome_profile is not None:
                a["chromeProfile"] = chrome_profile.strip()
            if raw_cookies is not None:
                cookies = normalize_cookies(raw_cookies)
                a["cookies"] = cookies
                a["domain"] = extract_primary_domain(cookies)
            if url is not None:
                a["url"] = detect_target_url(a["cookies"], url)
            if notes is not None:
                a["notes"] = notes.strip()
            a["updatedAt"] = now_iso()
            _save_raw_store(data)
            return serialize_account_summary(a)
    raise KeyError(f"Account '{account_id}' not found.")


def refresh_account_identity(account_id: str) -> Dict[str, Any]:
    """Re-detect Dola name, Gmail, and Chrome profile for a stored account."""
    data = _load_raw_store()
    for a in data["accounts"]:
        if a.get("id") == account_id:
            detected = resolve_dola_identity(a.get("cookies", []))
            if detected.get("name"):
                a["name"] = detected["name"]
            if detected.get("email"):
                a["email"] = detected["email"]
            if detected.get("chromeProfile"):
                a["chromeProfile"] = detected["chromeProfile"]
            a["updatedAt"] = now_iso()
            _save_raw_store(data)
            return serialize_account_summary(a)
    raise KeyError(f"Account '{account_id}' not found.")


def delete_account(account_id: str) -> bool:
    """Remove an account by ID."""
    data = _load_raw_store()
    before = len(data["accounts"])
    data["accounts"] = [a for a in data["accounts"] if a.get("id") != account_id]
    if len(data["accounts"]) == before:
        return False
    _save_raw_store(data)
    return True


def mark_opened(account_id: str) -> None:
    """Record lastOpenedAt and increment openCount."""
    data = _load_raw_store()
    for a in data["accounts"]:
        if a.get("id") == account_id:
            a["lastOpenedAt"] = now_iso()
            a["openCount"] = int(a.get("openCount", 0)) + 1
            _save_raw_store(data)
            return
