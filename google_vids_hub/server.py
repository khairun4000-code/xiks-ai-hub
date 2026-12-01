"""FastAPI server for Google Vids Multi-Account Hub (XIKS AI Studio)."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from typing import Any, Optional

import uvicorn
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if sys.stdout is None:
    sys.stdout = open(os.path.join(BASE_DIR, "server.log"), "a", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.path.join(BASE_DIR, "server.log"), "a", encoding="utf-8")
STATIC_DIR = os.path.join(BASE_DIR, "static")
ACCOUNTS_FILE = os.path.join(BASE_DIR, "accounts.json")
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import accounts_store
import chrome_cdp
import privacy_cdp
import vault_sync

SERVER_HOST = "127.0.0.1"
SERVER_PORT = 5009
HUB_KIND = "vids"
DEFAULT_TARGET_URL = "https://docs.google.com/videos/"
HUB_LABEL = "Google Vids"

app = FastAPI(title="Google Vids Multi-Account Hub")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def private_network_cors_middleware(request: Request, call_next):
    origin = request.headers.get("origin", "*")
    if request.method == "OPTIONS":
        return Response(
            status_code=204,
            headers={
                "Access-Control-Allow-Origin": origin,
                "Access-Control-Allow-Methods": "GET, POST, PUT, DELETE, OPTIONS",
                "Access-Control-Allow-Headers": "*",
                "Access-Control-Allow-Private-Network": "true",
            },
        )
    response = await call_next(request)
    response.headers["Access-Control-Allow-Origin"] = origin
    response.headers["Access-Control-Allow-Private-Network"] = "true"
    return response


active_account_id: Optional[str] = None


class CreateAccountRequest(BaseModel):
    name: Optional[str] = None
    cookies: Any
    url: Optional[str] = None
    notes: str = ""
    email: str = ""
    chromeProfile: str = ""


class UpdateAccountRequest(BaseModel):
    name: Optional[str] = None
    url: Optional[str] = None
    notes: Optional[str] = None
    cookies: Any = None
    email: Optional[str] = None
    chromeProfile: Optional[str] = None


class OpenAccountRequest(BaseModel):
    mode: str = "tab"


class CaptureRequest(BaseModel):
    name: Optional[str] = None
    domain: str = "google.com"
    url: Optional[str] = DEFAULT_TARGET_URL
    notes: str = ""
    email: str = ""
    chromeProfile: str = ""


class FreshSessionRequest(BaseModel):
    domain: str = "google.com"
    url: str = DEFAULT_TARGET_URL


class UnlockVaultRequest(BaseModel):
    passcode: str


def _trigger_admin_auto_push() -> None:
    cfg = vault_sync.load_local_config()
    if cfg.get("mode") == "admin":
        asyncio.create_task(asyncio.to_thread(vault_sync.git_push_vault_sync))


@app.on_event("startup")
async def _startup_tasks():
    cfg = vault_sync.load_local_config()
    if cfg.get("mode") == "client":
        await asyncio.to_thread(vault_sync.git_pull_and_import, HUB_KIND, ACCOUNTS_FILE)
    asyncio.create_task(privacy_cdp.run_privacy_guardian_loop(SERVER_PORT))
    # Flow server (:5010) acts as primary periodic git pusher on Admin PC; Vids also pushes immediately on mutations
    asyncio.create_task(vault_sync.background_vault_sync_loop(HUB_KIND, ACCOUNTS_FILE, is_primary_pusher=False))


@app.get("/studio", response_class=HTMLResponse)
async def serve_studio_newtab():
    with open(os.path.join(STATIC_DIR, "studio.html"), "r", encoding="utf-8") as f:
        return f.read()


@app.get("/blocked", response_class=HTMLResponse)
async def serve_blocked_page():
    with open(os.path.join(STATIC_DIR, "blocked.html"), "r", encoding="utf-8") as f:
        return f.read()


@app.get("/", response_class=HTMLResponse)
async def serve_dashboard():
    index_path = os.path.join(STATIC_DIR, "index.html")
    with open(index_path, "r", encoding="utf-8") as f:
        return f.read()


@app.get("/api/health")
async def api_health():
    cdp_info = chrome_cdp.get_cdp_version()
    cfg = vault_sync.load_local_config()
    return {
        "ok": True,
        "hub": HUB_KIND,
        "serverPort": SERVER_PORT,
        "cdpPort": chrome_cdp.CDP_PORT,
        "chromeConnected": bool(cdp_info),
        "browser": cdp_info.get("Browser") if cdp_info else None,
        "activeAccountId": active_account_id,
        "syncMode": cfg.get("mode", ""),
        "vaultUnlocked": bool(cfg.get("vault_passcode")),
        "lastSyncAt": cfg.get("last_sync_at", ""),
    }


@app.get("/api/vault/status")
async def api_vault_status():
    cfg = vault_sync.load_local_config()
    return {
        "ok": True,
        "mode": cfg.get("mode", ""),
        "unlocked": bool(cfg.get("vault_passcode")),
        "lastSyncAt": cfg.get("last_sync_at", ""),
    }


@app.post("/api/vault/unlock")
async def api_vault_unlock(req: UnlockVaultRequest):
    cfg = vault_sync.load_local_config()
    cfg["vault_passcode"] = req.passcode.strip()
    if not cfg.get("mode"):
        cfg["mode"] = "client"
    vault_sync.save_local_config(cfg)
    try:
        res = await asyncio.to_thread(vault_sync.git_pull_and_import, HUB_KIND, ACCOUNTS_FILE)
        if not res.get("ok"):
            res = await asyncio.to_thread(vault_sync.import_encrypted_vault, HUB_KIND, ACCOUNTS_FILE)
        if not res.get("ok"):
            return JSONResponse({"success": False, "error": res.get("error") or res.get("reason") or "Unlock failed"}, status_code=400)
        return {"success": True, **res}
    except Exception as exc:
        return JSONResponse({"success": False, "error": str(exc)}, status_code=400)


@app.post("/api/vault/sync")
async def api_vault_sync():
    cfg = vault_sync.load_local_config()
    if cfg.get("mode") == "admin":
        res = await asyncio.to_thread(vault_sync.git_push_vault_sync)
    else:
        res = await asyncio.to_thread(vault_sync.git_pull_and_import, HUB_KIND, ACCOUNTS_FILE)
    if not res.get("ok"):
        return JSONResponse({"success": False, **res}, status_code=400)
    return {"success": True, **res}


@app.get("/api/accounts")
async def api_list_accounts():
    cfg = vault_sync.load_local_config()
    is_client = cfg.get("mode") == "client"
    accounts = accounts_store.list_accounts()
    if is_client:
        for a in accounts:
            a["email"] = ""
    return {
        "accounts": accounts,
        "total": len(accounts),
        "activeAccountId": active_account_id,
    }


@app.post("/api/accounts")
async def api_add_account(req: CreateAccountRequest):
    try:
        raw = req.cookies
        if isinstance(raw, str):
            raw = json.loads(raw)
        auto_email = req.email
        auto_name = req.name
        if isinstance(raw, dict):
            if not auto_email and isinstance(raw.get("emailHints"), list) and raw["emailHints"]:
                auto_email = str(raw["emailHints"][0])
            if not auto_name and raw.get("accountName"):
                auto_name = f"{raw['accountName']} ({HUB_LABEL})"
            elif not auto_name and auto_email:
                auto_name = auto_email.split("@")[0] + f" ({HUB_LABEL})"

        existing_match = None
        if auto_email:
            for summary in accounts_store.list_accounts():
                if str(summary.get("email", "")).strip().lower() == auto_email.strip().lower():
                    existing_match = summary["id"]
                    break
        if existing_match:
            created = accounts_store.update_account(
                account_id=existing_match,
                name=auto_name,
                raw_cookies=raw,
                email=auto_email,
            )
        else:
            created = accounts_store.add_account(
                name=auto_name,
                raw_cookies=raw,
                url=req.url or DEFAULT_TARGET_URL,
                notes=req.notes,
                email=auto_email,
                chrome_profile=req.chromeProfile,
            )
        _trigger_admin_auto_push()
        return {"success": True, "account": created}
    except Exception as exc:
        return JSONResponse({"success": False, "error": str(exc)}, status_code=400)


@app.put("/api/accounts/{account_id}")
async def api_update_account(account_id: str, req: UpdateAccountRequest):
    try:
        updated = accounts_store.update_account(
            account_id=account_id,
            name=req.name,
            url=req.url,
            notes=req.notes,
            raw_cookies=req.cookies,
            email=req.email,
            chrome_profile=req.chromeProfile,
        )
        _trigger_admin_auto_push()
        return {"success": True, "account": updated}
    except KeyError as exc:
        return JSONResponse({"success": False, "error": str(exc)}, status_code=404)
    except Exception as exc:
        return JSONResponse({"success": False, "error": str(exc)}, status_code=400)


@app.post("/api/accounts/{account_id}/detect")
async def api_detect_identity(account_id: str):
    try:
        updated = accounts_store.refresh_account_identity(account_id)
        return {"success": True, "account": updated}
    except KeyError as exc:
        return JSONResponse({"success": False, "error": str(exc)}, status_code=404)
    except Exception as exc:
        return JSONResponse({"success": False, "error": str(exc)}, status_code=400)


@app.delete("/api/accounts/{account_id}")
async def api_delete_account(account_id: str):
    global active_account_id
    deleted = accounts_store.delete_account(account_id)
    if not deleted:
        return JSONResponse({"success": False, "error": "Account not found."}, status_code=404)
    if active_account_id == account_id:
        active_account_id = None
    _trigger_admin_auto_push()
    return {"success": True}


@app.get("/api/accounts/{account_id}/cookies")
async def api_get_account_cookies(account_id: str):
    cfg = vault_sync.load_local_config()
    if cfg.get("mode") == "client":
        return JSONResponse({"success": False, "error": "Cookie export is disabled on client workstations."}, status_code=403)
    acc = accounts_store.get_account(account_id)
    if not acc:
        return JSONResponse({"success": False, "error": "Account not found."}, status_code=404)
    return {"success": True, "name": acc["name"], "cookies": acc["cookies"]}


@app.post("/api/accounts/{account_id}/open")
async def api_open_account(account_id: str, req: OpenAccountRequest):
    global active_account_id
    acc = accounts_store.get_account(account_id)
    if not acc:
        return JSONResponse({"success": False, "error": "Account not found."}, status_code=404)

    try:
        if req.mode == "isolated":
            result = await chrome_cdp.open_account_isolated_async(acc)
        else:
            result = await chrome_cdp.open_account_in_new_tab_async(acc)
            active_account_id = account_id

        accounts_store.mark_opened(account_id)
        summary = accounts_store.serialize_account_summary(accounts_store.get_account(account_id))
        if vault_sync.load_local_config().get("mode") == "client":
            summary["email"] = ""
        return {
            "success": True,
            "account": summary,
            "activeAccountId": active_account_id,
            "result": result,
        }
    except Exception as exc:
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)


@app.post("/api/chrome/capture")
async def api_capture_from_chrome(req: CaptureRequest):
    try:
        cap = await chrome_cdp.capture_staging_session_async(req.domain)
        cookies = cap["cookies"]
        if not cookies:
            return JSONResponse(
                {"success": False, "error": f"No cookies found in Chrome for '{req.domain}'. Log in first and try again."},
                status_code=400,
            )
        auto_email = req.email or cap.get("email") or ""
        auto_name = req.name or (f"{cap['name']} ({HUB_LABEL})" if cap.get("name") else None) or (auto_email.split("@")[0] if auto_email else None)
        existing_match = None
        if auto_email:
            for summary in accounts_store.list_accounts():
                if str(summary.get("email", "")).strip().lower() == auto_email.strip().lower():
                    existing_match = summary["id"]
                    break
        if existing_match:
            created = accounts_store.update_account(
                account_id=existing_match,
                name=auto_name,
                raw_cookies=cookies,
                email=auto_email,
            )
        else:
            created = accounts_store.add_account(
                name=auto_name,
                raw_cookies=cookies,
                url=req.url or DEFAULT_TARGET_URL,
                notes=req.notes,
                email=auto_email,
                chrome_profile=req.chromeProfile,
            )
        _trigger_admin_auto_push()
        return {"success": True, "account": created}
    except Exception as exc:
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)


@app.post("/api/chrome/fresh")
async def api_fresh_session(req: FreshSessionRequest):
    global active_account_id
    try:
        res = await chrome_cdp.clear_domain_and_open_fresh_async(domain=req.domain, url=req.url)
        active_account_id = None
        return {"success": True, "result": res}
    except Exception as exc:
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)


if __name__ == "__main__":
    os.makedirs(STATIC_DIR, exist_ok=True)
    print(f"Starting {HUB_LABEL} Multi-Account Hub on http://{SERVER_HOST}:{SERVER_PORT}")
    uvicorn.run(app, host=SERVER_HOST, port=SERVER_PORT, log_level="info")
