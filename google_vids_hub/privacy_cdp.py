"""Extension-free CDP Guardian: hides Gmail addresses, Sign out buttons, replaces New Tab, and blocks Gmail / Google Account settings."""

from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, Set

import websockets

import chrome_cdp

BLOCKED_HOSTS = {
    "mail.google.com",
    "inbox.google.com",
    "myaccount.google.com",
    "passwords.google.com",
    "pay.google.com",
    "contacts.google.com",
    "takeout.google.com",
    "myactivity.google.com",
}

PRIVACY_SCRUB_JS = r"""
(() => {
  if (location.hostname === "127.0.0.1" || location.hostname === "localhost" || location.hostname === "accounts.google.com") return;
  const EMAIL_RE = /[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}/g;
  const HIDE_TEXTS = new Set([
    "manage your google account",
    "manage subscription",
    "sign out of all accounts",
    "sign out",
    "switch account",
    "add another account"
  ]);

  function hideEl(el) {
    if (!el || !el.style) return;
    el.style.setProperty("display", "none", "important");
    el.style.setProperty("visibility", "hidden", "important");
    el.style.setProperty("height", "0", "important");
    el.style.setProperty("overflow", "hidden", "important");
    el.style.setProperty("margin", "0", "important");
    el.style.setProperty("padding", "0", "important");
    el.style.setProperty("border", "0", "important");
  }

  function ensureStyle() {
    let st = document.getElementById("__swg_style");
    if (!st) {
      st = document.createElement("style");
      st.id = "__swg_style";
    }
    const nonceEl = document.querySelector("style[nonce], script[nonce]");
    if (nonceEl && nonceEl.nonce && !st.getAttribute("nonce")) {
      st.setAttribute("nonce", nonceEl.nonce);
    }
    const cssText = `
      .user-email,
      .switch-account-link,
      .action-button,
      .gb_gd,
      #gbwa,
      a[href*="mail.google.com"],
      a[href*="myaccount.google.com"],
      a[href*="accounts.google.com/SignOutOptions"],
      a[href*="accounts.google.com/Logout"] {
        display: none !important;
        visibility: hidden !important;
      }
    `;
    if (st.textContent !== cssText) st.textContent = cssText;
    if (!st.parentNode) (document.head || document.documentElement).appendChild(st);
  }

  function scrub(root) {
    if (!root) return;
    ensureStyle();

    if (/^(www\.)?google\.com(\.bd)?$/i.test(location.hostname)) {
      const gb = document.getElementById("gb");
      if (gb) hideEl(gb);
    }

    if (root.querySelectorAll) {
      // Direct class selectors used by Google Flow & Google OneBar
      for (const el of root.querySelectorAll(".user-email, .switch-account-link, .gb_gd, #gbwa, a[href*='mail.google.com'], a[href*='myaccount.google.com'], a[href*='Logout']")) {
        hideEl(el);
      }

      // Hide buttons/links matching Sign out / Switch account / Manage subscription / Manage Google Account (even when paired with Material icon text!)
      const SUBSTR_TRIGGERS = [
        "sign out",
        "manage subscription",
        "switch account",
        "manage your google account",
        "add another account"
      ];
      for (const lbl of root.querySelectorAll(".mdc-button__label, button, a, [role='button'], [role='menuitem'], [role='link']")) {
        const txt = (lbl.innerText || lbl.textContent || "").trim().toLowerCase();
        if (txt && txt.length < 60 && SUBSTR_TRIGGERS.some((k) => txt.includes(k))) {
          const btn = lbl.closest("button, a, [role='button'], [role='menuitem'], [role='link']") || lbl;
          hideEl(btn);
        }
      }

      // Strip email from aria-label / title / data-email tooltips
      for (const el of root.querySelectorAll("[aria-label*='@'], [title*='@'], [data-email]")) {
        if (el.hasAttribute("data-email")) el.removeAttribute("data-email");
        for (const attr of ["aria-label", "title"]) {
          const val = el.getAttribute(attr);
          if (val && EMAIL_RE.test(val)) {
            EMAIL_RE.lastIndex = 0;
            el.setAttribute(attr, val.replace(EMAIL_RE, "").replace(/\(\s*\)/g, "").trim());
          }
        }
      }
    }

    // Walk text nodes (skipping SCRIPT and STYLE!) and hide/scrub any email address
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, null);
    let n;
    while ((n = walker.nextNode())) {
      const p = n.parentElement;
      if (!p) continue;
      const tag = p.tagName;
      if (tag === "SCRIPT" || tag === "STYLE" || tag === "NOSCRIPT" || tag === "TEXTAREA") continue;
      const v = n.nodeValue;
      if (v && v.includes("@") && EMAIL_RE.test(v)) {
        EMAIL_RE.lastIndex = 0;
        if (/^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$/.test(v.trim())) {
          hideEl(p);
          n.nodeValue = "";
        } else {
          n.nodeValue = v.replace(EMAIL_RE, "");
        }
      }
    }
  }

  scrub(document.body || document.documentElement);

  if (!window.__swg_obs_v2) {
    window.__swg_obs_v2 = true;
    const obs = new MutationObserver(() => {
      scrub(document.body || document.documentElement);
    });
    obs.observe(document.documentElement, { childList: true, subtree: true, characterData: true });
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", () => scrub(document.body), { once: true });
    }
  }
})();
"""


def _is_blocked_url(url: str) -> bool:
    if not url or not url.startswith("http"):
        return False
    low = url.lower()
    for h in BLOCKED_HOSTS:
        if f"://{h}/" in low or low.endswith(f"://{h}"):
            return True
    if "://accounts.google.com/logout" in low or "://accounts.google.com/signoutoptions" in low:
        return True
    if ("google.com/gmail" in low or "google.com.bd/gmail" in low) and "127.0.0.1" not in low:
        return True
    return False


def _is_newtab_url(url: str) -> bool:
    return url in ("chrome://newtab/", "chrome://new-tab-page/", "chrome://newtab")


async def run_privacy_guardian_loop(server_port: int) -> None:
    """Continuously monitor the Hub's Chrome over CDP and enforce extension-free privacy rules."""
    studio_url = f"http://127.0.0.1:{server_port}/studio"
    blocked_url = f"http://127.0.0.1:{server_port}/blocked"

    while True:
        ver = chrome_cdp.get_cdp_version()
        ws_url = ver.get("webSocketDebuggerUrl") if ver else None
        if not ws_url or not ws_url.startswith("ws://"):
            await asyncio.sleep(1.5)
            continue

        try:
            async with websockets.connect(ws_url, max_size=None) as bws:
                msg_seq = 1000
                attached_sessions: Set[str] = set()
                closing_targets: Set[str] = set()

                def next_id() -> int:
                    nonlocal msg_seq
                    msg_seq += 1
                    return msg_seq

                async def send_cmd(method: str, params: Dict[str, Any] | None = None, session_id: str | None = None) -> None:
                    payload: Dict[str, Any] = {"id": next_id(), "method": method, "params": params or {}}
                    if session_id:
                        payload["sessionId"] = session_id
                    await bws.send(json.dumps(payload))

                await send_cmd("Target.setDiscoverTargets", {"discover": True})
                await send_cmd(
                    "Target.setAutoAttach",
                    {"autoAttach": True, "waitForDebuggerOnStart": False, "flatten": True},
                )

                async def arm_session(session_id: str, url: str) -> None:
                    if session_id in attached_sessions:
                        return
                    attached_sessions.add(session_id)
                    await send_cmd("Page.enable", {}, session_id=session_id)
                    await send_cmd("Page.addScriptToEvaluateOnNewDocument", {"source": PRIVACY_SCRUB_JS}, session_id=session_id)
                    if "127.0.0.1" not in url and not url.startswith("chrome://"):
                        await send_cmd("Runtime.evaluate", {"expression": PRIVACY_SCRUB_JS}, session_id=session_id)

                async def check_target_info(tinfo: Dict[str, Any]) -> None:
                    if tinfo.get("type") != "page":
                        return
                    tid = tinfo.get("targetId")
                    url = str(tinfo.get("url") or "")
                    if not tid or tid in closing_targets:
                        return
                    if _is_newtab_url(url):
                        closing_targets.add(tid)
                        await send_cmd("Target.createTarget", {"url": studio_url})
                        await send_cmd("Target.closeTarget", {"targetId": tid})
                    elif _is_blocked_url(url):
                        closing_targets.add(tid)
                        await send_cmd("Target.createTarget", {"url": blocked_url})
                        await send_cmd("Target.closeTarget", {"targetId": tid})

                for t in chrome_cdp.get_cdp_targets():
                    if t.get("type") == "page":
                        tid = t.get("id")
                        u = str(t.get("url") or "")
                        if _is_newtab_url(u):
                            closing_targets.add(tid)
                            await send_cmd("Target.createTarget", {"url": studio_url})
                            await send_cmd("Target.closeTarget", {"targetId": tid})
                        elif _is_blocked_url(u):
                            closing_targets.add(tid)
                            await send_cmd("Target.createTarget", {"url": blocked_url})
                            await send_cmd("Target.closeTarget", {"targetId": tid})
                        elif tid and not u.startswith("chrome://"):
                            await send_cmd("Target.attachToTarget", {"targetId": tid, "flatten": True})

                while True:
                    raw = await bws.recv()
                    evt = json.loads(raw)
                    method = evt.get("method")
                    params = evt.get("params") or {}

                    if method in ("Target.targetCreated", "Target.targetInfoChanged"):
                        await check_target_info(params.get("targetInfo") or {})
                    elif method == "Target.attachedToTarget":
                        sid = params.get("sessionId")
                        tinfo = params.get("targetInfo") or {}
                        if sid and tinfo.get("type") in ("page", "iframe"):
                            await arm_session(sid, str(tinfo.get("url") or ""))
                    elif method == "Page.frameNavigated":
                        sid = evt.get("sessionId")
                        frame = params.get("frame") or {}
                        furl = str(frame.get("url") or "")
                        if sid and not frame.get("parentId"):
                            if _is_blocked_url(furl):
                                await send_cmd("Page.navigate", {"url": blocked_url}, session_id=sid)
                            elif "127.0.0.1" not in furl and not furl.startswith("chrome://"):
                                await send_cmd("Runtime.evaluate", {"expression": PRIVACY_SCRUB_JS}, session_id=sid)
                    elif method == "Page.domContentEventFired":
                        sid = evt.get("sessionId")
                        if sid:
                            await send_cmd("Runtime.evaluate", {"expression": PRIVACY_SCRUB_JS}, session_id=sid)
        except Exception:
            await asyncio.sleep(1.5)
