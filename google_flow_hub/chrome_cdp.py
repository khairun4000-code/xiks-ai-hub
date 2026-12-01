"""Chrome DevTools Protocol (CDP) controller for Google Flow Hub (Independent Unsigned Chrome Profile)."""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Set

import websockets

import accounts_store

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CHROME_PROFILE_DIR = os.path.join(BASE_DIR, "hub_chrome_profile")
CDP_HOST = "127.0.0.1"
CDP_PORT = 19237
CDP_BASE_URL = f"http://{CDP_HOST}:{CDP_PORT}"

CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
]

SAME_SITE_MAP = {
    "no_restriction": "None",
    "none": "None",
    "lax": "Lax",
    "strict": "Strict",
}


def ensure_unsigned_profile_prefs() -> None:
    """Force 'Allow Chrome sign-in = OFF' so logging into Google websites NEVER signs into the Chrome profile itself."""
    default_dir = os.path.join(CHROME_PROFILE_DIR, "Default")
    os.makedirs(default_dir, exist_ok=True)
    prefs_path = os.path.join(default_dir, "Preferences")
    prefs: Dict[str, Any] = {}
    if os.path.exists(prefs_path):
        try:
            with open(prefs_path, "r", encoding="utf-8") as f:
                prefs = json.load(f)
        except Exception:
            prefs = {}
    prefs.setdefault("signin", {})
    prefs["signin"]["allowed"] = False
    prefs["signin"]["allowed_on_next_startup"] = False
    prefs["credentials_enable_service"] = False
    prefs["credentials_enable_autosignin"] = False
    prefs.setdefault("profile", {})
    prefs["profile"]["password_manager_enabled"] = False
    prefs.setdefault("autofill", {})
    prefs["autofill"]["profile_enabled"] = False
    prefs["autofill"]["credit_card_enabled"] = False
    with open(prefs_path, "w", encoding="utf-8") as f:
        json.dump(prefs, f, indent=2)


def find_chrome_exe() -> str:
    for path in CHROME_CANDIDATES:
        if path and os.path.exists(path):
            return path
    raise FileNotFoundError("Google Chrome executable was not found in standard Windows locations.")


def _http_get_json(url: str, timeout: float = 2.0) -> Any:
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def get_cdp_version() -> Optional[Dict[str, Any]]:
    try:
        data = _http_get_json(f"{CDP_BASE_URL}/json/version", timeout=1.5)
        if isinstance(data, dict) and data.get("webSocketDebuggerUrl"):
            return data
    except Exception:
        return None
    return None


def get_cdp_targets() -> List[Dict[str, Any]]:
    try:
        data = _http_get_json(f"{CDP_BASE_URL}/json/list", timeout=2.0)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def ensure_chrome_running(initial_url: str = "http://127.0.0.1:5010") -> Dict[str, Any]:
    version_info = get_cdp_version()
    if version_info:
        return version_info

    ensure_unsigned_profile_prefs()
    chrome_exe = find_chrome_exe()
    block_rules = (
        "MAP mail.google.com 127.0.0.1, MAP inbox.google.com 127.0.0.1, "
        "MAP myaccount.google.com 127.0.0.1, MAP passwords.google.com 127.0.0.1, "
        "MAP contacts.google.com 127.0.0.1, MAP takeout.google.com 127.0.0.1"
    )
    subprocess.Popen(
        [
            "cmd.exe",
            "/c",
            "start",
            "",
            chrome_exe,
            f"--remote-debugging-port={CDP_PORT}",
            "--remote-allow-origins=*",
            f"--user-data-dir={CHROME_PROFILE_DIR}",
            f"--host-resolver-rules={block_rules}",
            "--no-first-run",
            "--no-default-browser-check",
            initial_url,
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    deadline = time.time() + 12.0
    while time.time() < deadline:
        version_info = get_cdp_version()
        if version_info:
            return version_info
        time.sleep(0.25)

    raise RuntimeError(
        f"Independent Chrome is not open on {CDP_BASE_URL}. Please open Google_Vids_Hub.bat from Desktop."
    )


async def _cdp_call(ws: websockets.WebSocketClientProtocol, msg_id: int, method: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    payload = {"id": msg_id, "method": method, "params": params or {}}
    await ws.send(json.dumps(payload))
    while True:
        raw = await asyncio.wait_for(ws.recv(), timeout=10.0)
        data = json.loads(raw)
        if data.get("id") == msg_id:
            if "error" in data:
                raise RuntimeError(f"CDP {method} failed: {data['error']}")
            return data.get("result", {})


def _to_cdp_cookie(cookie: Dict[str, Any], target_url: str) -> Dict[str, Any]:
    domain = str(cookie["domain"]).strip()
    path = str(cookie.get("path") or "/")
    name = str(cookie["name"])
    secure = bool(cookie.get("secure", False)) or name.startswith(("__Host-", "__Secure-"))
    http_only = bool(cookie.get("httpOnly", False))
    host_only = bool(cookie.get("hostOnly", not domain.startswith("."))) or name.startswith("__Host-")

    param: Dict[str, Any] = {
        "name": name,
        "value": cookie["value"],
        "path": "/" if name.startswith("__Host-") else path,
        "secure": secure,
        "httpOnly": http_only,
    }

    clean_host = domain.lstrip(".")
    if host_only:
        scheme = "https" if secure else "http"
        param["url"] = f"{scheme}://{clean_host}{param['path']}"
    else:
        param["domain"] = domain
        param["url"] = f"https://{clean_host}/"

    raw_ss = cookie.get("sameSite")
    if isinstance(raw_ss, str):
        mapped = SAME_SITE_MAP.get(raw_ss.strip().lower())
        if mapped:
            param["sameSite"] = mapped
            if mapped == "None":
                param["secure"] = True

    if not cookie.get("session") and cookie.get("expirationDate") is not None:
        try:
            exp = float(cookie["expirationDate"])
            if exp > 0:
                param["expires"] = exp
        except (TypeError, ValueError):
            pass
    return param


def _cdp_cookie_to_stored(c: Dict[str, Any]) -> Dict[str, Any]:
    ss = c.get("sameSite")
    mapped_ss = "no_restriction" if ss == "None" else (ss.lower() if isinstance(ss, str) else None)
    item: Dict[str, Any] = {
        "domain": c.get("domain", ""),
        "hostOnly": not str(c.get("domain", "")).startswith("."),
        "httpOnly": bool(c.get("httpOnly", False)),
        "name": c.get("name", ""),
        "path": c.get("path", "/"),
        "sameSite": mapped_ss,
        "secure": bool(c.get("secure", False)),
        "session": bool(c.get("session", False)),
        "storeId": None,
        "value": c.get("value", ""),
    }
    if not item["session"] and c.get("expires") and float(c["expires"]) > 0:
        item["expirationDate"] = float(c["expires"])
    return item


def _extract_sid_fingerprint(cookies: List[Dict[str, Any]]) -> Set[str]:
    out: Set[str] = set()
    for c in cookies:
        if c.get("name") in ("SID", "__Secure-1PSID", "__Secure-3PSID") and ("google" in str(c.get("domain", "")).lower()):
            val = str(c.get("value", "")).strip()
            if val:
                out.add(val)
    return out


def _auto_sync_live_google_cookies(live_cdp_cookies: List[Dict[str, Any]]) -> Optional[str]:
    """Save the currently active Google account's fresh rotated cookies back to accounts.json before switching."""
    live_google = [_cdp_cookie_to_stored(c) for c in live_cdp_cookies if ("google" in str(c.get("domain", "")).lower())]
    live_sids = _extract_sid_fingerprint(live_google)
    if not live_sids or len(live_google) < 5:
        return None

    for summary in accounts_store.list_accounts():
        full = accounts_store.get_account(summary["id"])
        if not full:
            continue
        saved_sids = _extract_sid_fingerprint(full.get("cookies", []))
        if saved_sids and (live_sids & saved_sids):
            accounts_store.update_account(full["id"], raw_cookies=live_google)
            return full["id"]
    return None


async def _pick_hub_or_page_ws(browser_ws: websockets.WebSocketClientProtocol) -> tuple[str, Optional[str]]:
    targets = get_cdp_targets()
    for t in targets:
        if t.get("type") == "page" and "127.0.0.1:5010" in str(t.get("url", "")) and t.get("webSocketDebuggerUrl"):
            return t["webSocketDebuggerUrl"], None
    for t in targets:
        if t.get("type") == "page" and t.get("webSocketDebuggerUrl"):
            return t["webSocketDebuggerUrl"], None

    res = await _cdp_call(browser_ws, 100, "Target.createTarget", {"url": "about:blank"})
    tid = res["targetId"]
    for _ in range(15):
        for t in get_cdp_targets():
            if t.get("id") == tid and t.get("webSocketDebuggerUrl"):
                return t["webSocketDebuggerUrl"], tid
        await asyncio.sleep(0.1)
    raise RuntimeError("Could not obtain a Chrome page target WebSocket.")


async def _close_old_google_tabs(browser_ws: websockets.WebSocketClientProtocol) -> int:
    closed = 0
    for t in get_cdp_targets():
        if t.get("type") != "page":
            continue
        u = str(t.get("url", "")).lower()
        if ("google" in u) and "127.0.0.1" not in u:
            try:
                await _cdp_call(browser_ws, 8500 + closed, "Target.closeTarget", {"targetId": t["id"]})
                closed += 1
            except Exception:
                pass
    return closed


async def open_account_in_new_tab_async(account: Dict[str, Any]) -> Dict[str, Any]:
    """Open Google Flow in a new tab inside the independent unsigned Chrome window (:19237)."""
    version_info = ensure_chrome_running()
    browser_ws_url = version_info["webSocketDebuggerUrl"]
    target_url = account.get("url") or "https://labs.google/fx/tools/flow"
    cookies = account.get("cookies") or []
    target_sids = _extract_sid_fingerprint(cookies)

    async with websockets.connect(browser_ws_url, max_size=None) as browser_ws:
        page_ws_url, temp_target_id = await _pick_hub_or_page_ws(browser_ws)
        try:
            await _close_old_google_tabs(browser_ws)

            async with websockets.connect(page_ws_url, max_size=None) as page_ws:
                msg_id = 1
                await _cdp_call(page_ws, msg_id, "Network.enable")
                msg_id += 1

                existing = await _cdp_call(page_ws, msg_id, "Network.getAllCookies")
                msg_id += 1
                live_list = existing.get("cookies", [])

                matched_live_id = _auto_sync_live_google_cookies(live_list)
                live_sids = _extract_sid_fingerprint([_cdp_cookie_to_stored(c) for c in live_list])

                # If this exact Google account is already active in this unsigned Chrome, keep its fresh rotated cookies intact!
                if matched_live_id == account["id"] or (target_sids and (live_sids & target_sids)):
                    live_count = sum(1 for c in live_list if ("google" in str(c.get("domain", "")).lower()))
                    created = await _cdp_call(browser_ws, 9001, "Target.createTarget", {"url": target_url})
                    new_target_id = created["targetId"]
                    await _cdp_call(browser_ws, 9002, "Target.activateTarget", {"targetId": new_target_id})
                    return {
                        "mode": "tab",
                        "targetId": new_target_id,
                        "url": target_url,
                        "clearedCookies": 0,
                        "injectedCookies": live_count,
                        "failedCookies": [],
                    }

                # Clear existing Google cookies and inject target account's cookies in the same window
                deleted_count = 0
                for c in live_list:
                    if ("google" in str(c.get("domain", "")).lower()):
                        await _cdp_call(
                            page_ws,
                            msg_id,
                            "Network.deleteCookies",
                            {"name": c["name"], "domain": c["domain"], "path": c.get("path", "/")},
                        )
                        msg_id += 1
                        deleted_count += 1

                refreshed = accounts_store.get_account(account["id"])
                if refreshed:
                    cookies = refreshed["cookies"]

                set_count = 0
                failed_cookies: List[str] = []
                for c in cookies:
                    cdp_cookie = _to_cdp_cookie(c, target_url)
                    res = await _cdp_call(page_ws, msg_id, "Network.setCookie", cdp_cookie)
                    msg_id += 1
                    if res.get("success"):
                        set_count += 1
                    else:
                        failed_cookies.append(c["name"])

            created = await _cdp_call(browser_ws, 9001, "Target.createTarget", {"url": target_url})
            new_target_id = created["targetId"]
            await _cdp_call(browser_ws, 9002, "Target.activateTarget", {"targetId": new_target_id})

            return {
                "mode": "tab",
                "targetId": new_target_id,
                "url": target_url,
                "clearedCookies": deleted_count,
                "injectedCookies": set_count,
                "failedCookies": failed_cookies,
            }
        finally:
            if temp_target_id:
                try:
                    await _cdp_call(browser_ws, 9003, "Target.closeTarget", {"targetId": temp_target_id})
                except Exception:
                    pass


async def open_account_isolated_async(account: Dict[str, Any]) -> Dict[str, Any]:
    """Open account in an isolated CDP BrowserContext window inside the independent Chrome."""
    version_info = ensure_chrome_running()
    browser_ws_url = version_info["webSocketDebuggerUrl"]
    target_url = account.get("url") or "https://labs.google/fx/tools/flow"
    cookies = account.get("cookies") or []

    async with websockets.connect(browser_ws_url, max_size=None) as browser_ws:
        ctx_res = await _cdp_call(browser_ws, 1, "Target.createBrowserContext", {"disposeOnDetach": False})
        ctx_id = ctx_res["browserContextId"]
        tab_res = await _cdp_call(
            browser_ws,
            2,
            "Target.createTarget",
            {"url": "about:blank", "browserContextId": ctx_id, "newWindow": True},
        )
        target_id = tab_res["targetId"]

        page_ws_url = None
        for _ in range(20):
            for t in get_cdp_targets():
                if t.get("id") == target_id and t.get("webSocketDebuggerUrl"):
                    page_ws_url = t["webSocketDebuggerUrl"]
                    break
            if page_ws_url:
                break
            await asyncio.sleep(0.1)

        if not page_ws_url:
            raise RuntimeError("Isolated Chrome window did not expose a page target.")

        async with websockets.connect(page_ws_url, max_size=None) as page_ws:
            msg_id = 10
            await _cdp_call(page_ws, msg_id, "Network.enable")
            msg_id += 1
            await _cdp_call(page_ws, msg_id, "Page.enable")
            msg_id += 1

            set_count = 0
            failed_cookies: List[str] = []
            for c in cookies:
                cdp_cookie = _to_cdp_cookie(c, target_url)
                res = await _cdp_call(page_ws, msg_id, "Network.setCookie", cdp_cookie)
                msg_id += 1
                if res.get("success"):
                    set_count += 1
                else:
                    failed_cookies.append(c["name"])

            await _cdp_call(page_ws, msg_id, "Page.navigate", {"url": target_url})

        await _cdp_call(browser_ws, 3, "Target.activateTarget", {"targetId": target_id})
        return {
            "mode": "isolated",
            "browserContextId": ctx_id,
            "targetId": target_id,
            "url": target_url,
            "clearedCookies": 0,
            "injectedCookies": set_count,
            "failedCookies": failed_cookies,
        }


async def capture_staging_session_async(domain_filter: str = "google.com") -> Dict[str, Any]:
    """Capture cookies + detected Gmail/name from the open Google Flow tab in this independent Chrome (:19237)."""
    version_info = ensure_chrome_running()
    browser_ws_url = version_info["webSocketDebuggerUrl"]
    targets = get_cdp_targets()
    google_tab = next((t for t in targets if t.get("type") == "page" and "google.com" in str(t.get("url", "")) and t.get("webSocketDebuggerUrl")), None)

    page_ws_url, temp_target_id = (google_tab["webSocketDebuggerUrl"], None) if google_tab else await _pick_hub_or_page_ws(
        await websockets.connect(browser_ws_url, max_size=None)
    )

    detected_email = ""
    detected_name = ""
    captured: List[Dict[str, Any]] = []

    async with websockets.connect(page_ws_url, max_size=None) as pws:
        await _cdp_call(pws, 1, "Network.enable")
        res = await _cdp_call(pws, 2, "Network.getAllCookies")
        for c in res.get("cookies", []):
            d = str(c.get("domain", "")).lstrip(".").lower()
            if ("google" in d):
                captured.append(_cdp_cookie_to_stored(c))

        if google_tab:
            try:
                js = '[...document.querySelectorAll("[aria-label]")].map(e => e.getAttribute("aria-label")).filter(s => s && s.includes("@")).slice(0, 5)'
                ev = await _cdp_call(pws, 3, "Runtime.evaluate", {"expression": js, "returnByValue": True})
                labels = ev.get("result", {}).get("value") or []
                for lbl in labels:
                    m = re.search(r"([a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+)", lbl)
                    if m:
                        detected_email = m.group(1)
                    if "Google Account:" in lbl:
                        detected_name = lbl.split("Google Account:")[1].split("(")[0].strip()
                    if detected_email:
                        break
            except Exception:
                pass

    return {"cookies": captured, "email": detected_email, "name": detected_name}


def save_staging_profile_for_account(account_id: str) -> None:
    pass


async def clear_domain_and_open_fresh_async(domain: str = "google.com", url: str = "https://labs.google/fx/tools/flow") -> Dict[str, Any]:
    """Save active Google account's rotated cookies first, clear Google cookies, and open a fresh login tab in :19237."""
    version_info = ensure_chrome_running()
    browser_ws_url = version_info["webSocketDebuggerUrl"]

    async with websockets.connect(browser_ws_url, max_size=None) as browser_ws:
        page_ws_url, temp_target_id = await _pick_hub_or_page_ws(browser_ws)
        try:
            await _close_old_google_tabs(browser_ws)
            async with websockets.connect(page_ws_url, max_size=None) as page_ws:
                msg_id = 1
                await _cdp_call(page_ws, msg_id, "Network.enable")
                msg_id += 1
                existing = await _cdp_call(page_ws, msg_id, "Network.getAllCookies")
                msg_id += 1
                live_list = existing.get("cookies", [])

                _auto_sync_live_google_cookies(live_list)

                deleted = 0
                for c in live_list:
                    if ("google" in str(c.get("domain", "")).lower()):
                        await _cdp_call(
                            page_ws,
                            msg_id,
                            "Network.deleteCookies",
                            {"name": c["name"], "domain": c["domain"], "path": c.get("path", "/")},
                        )
                        msg_id += 1
                        deleted += 1

            created = await _cdp_call(browser_ws, 9001, "Target.createTarget", {"url": url})
            await _cdp_call(browser_ws, 9002, "Target.activateTarget", {"targetId": created["targetId"]})
            return {"clearedCookies": deleted, "url": url, "targetId": created["targetId"]}
        finally:
            if temp_target_id:
                try:
                    await _cdp_call(browser_ws, 9003, "Target.closeTarget", {"targetId": temp_target_id})
                except Exception:
                    pass
