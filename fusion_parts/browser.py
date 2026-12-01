"""Download models from sites that need a signed-in browser (GrabCAD, TraceParts, ...).

Two modes:

* ``auto``: launch a dedicated Chrome/Chromium window with its own profile (you sign in once,
  cookies are kept), open the page through the DevTools protocol, try to click the site's
  download button and wait for the file.
* ``manual``: open the page in your normal browser and wait for a new CAD/ZIP file to appear
  in ~/Downloads. Works with any browser and any site.

Either way you can finish the download yourself in the window if a site asks for a format,
a licence click-through or a sign-in; the waiting step only watches for the finished file.
"""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, Callable

from . import config, downloads

CDP_PORT = 19222

PORTALS = {
    "grabcad": {"host": "grabcad.com", "login": "https://grabcad.com/login"},
    "traceparts": {"host": "traceparts.com", "login": "https://www.traceparts.com/en/sign-in",
                   "return_param": "ReturnUrl"},
    "3dcontentcentral": {"host": "3dcontentcentral.com", "login": "https://www.3dcontentcentral.com/"},
    "snapeda": {"host": "snapeda.com", "login": "https://www.snapeda.com/account/login/"},
    "ultralibrarian": {"host": "ultralibrarian.com", "login": "https://app.ultralibrarian.com/"},
}

_CHROME_CANDIDATES = {
    "darwin": [
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
        "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    ],
    "win32": [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    ],
}

# Clicks the most likely "download" control. Sites change; when this misses, the user
# finishes the download in the opened window and the watcher still picks it up.
# Returns {clicked: bool, ...}; {selected: ...} means a format was picked and the click comes next time.
_CLICK_DOWNLOAD_JS = r"""
(() => {
  const host = location.hostname.toLowerCase();
  const visible = e => e && e.offsetParent !== null;
  const text = e => ((e.innerText || e.textContent || e.value || e.getAttribute('aria-label') || e.title || '') + '').trim();
  const STEP = [/step\s*ap\s*214/i, /step\s*ap\s*242/i, /step\s*ap\s*203/i, /\bstep\b/i];
  const pick = items => STEP.map(re => items.find(i => re.test(text(i)))).find(Boolean);
  // A captcha the user has to solve (never touched by this script): a visible captcha/challenge
  // widget, or a full-page "Just a moment…" check.
  const captcha = () => /^just a moment/i.test(document.title) ||
    [...document.querySelectorAll('iframe')].some(f => visible(f) && f.offsetWidth > 30 &&
      /captcha|turnstile|challenges\.cloudflare/i.test((f.src || '') + ' ' + (f.title || '')));
  if (host.includes('traceparts.com')) {
    // 1. A prepared file shows up under "My activity" as a downloads.traceparts.com link: take it.
    const product = new URLSearchParams(location.search).get('Product') || '';
    const ready = [...document.querySelectorAll('a.download-item[href]')].find(a =>
      /downloads\.traceparts\.com/i.test(a.href) && (!product || (a.dataset.uid || '').includes('[' + product + ']')));
    if (ready) { ready.click(); return {clicked: true, text: 'TraceParts file'}; }
    // Free accounts get a few downloads a day from "limited catalogs". When none are left the
    // "My activity" counter says "0 remaining" (ours, right after a request of ours, is not a sign of it).
    const counter = [...document.querySelectorAll('.status-container')].find(e => visible(e) && /\b0 remaining\b/i.test(e.innerText || ''));
    if (counter && !window.__fusionPartsRequested) return {clicked: false, limit: counter.innerText.replace(/\s+/g, ' ').trim().slice(0, 200)};
    // 2. Pick an unlocked STEP format in the list (custom dropdown since 2026). Formats the account
    //    cannot download are disabled with a lock ("CAD format available in the PRO plan").
    const items = [...document.querySelectorAll('#dropdown-cad-format .dropdown-item')].filter(i => i.dataset.value !== '-1');
    const locked = i => /\bdisabled\b/.test(i.className) || !!i.querySelector('.tp-i-lock');
    const label = document.querySelector('#cad-format-display-label');
    if (items.length) {
      const step = pick(items.filter(i => !locked(i)));
      if (!step) {
        const lockedStep = pick(items);
        if (lockedStep) return {clicked: false, locked: text(lockedStep), why: (lockedStep.parentElement.getAttribute('title') || '').trim()};
      } else if (!label || !/step/i.test(label.textContent) || /\bdisabled\b/.test(label.className)) {
        step.click(); return {clicked: false, selected: text(step)};
      }
    }
    for (const sel of document.querySelectorAll('select')) {  // older layout
      const opt = pick([...(sel.options || [])]);
      if (opt && sel.value !== opt.value) { sel.value = opt.value; sel.dispatchEvent(new Event('change', {bubbles: true})); }
    }
    // 3. Ask for the file once (each request counts against the account's daily quota), then wait for step 1.
    const btn = document.querySelector('#direct-cad-download');
    if (btn) {
      const disabled = btn.disabled || btn.classList.contains('disabled');
      // TraceParts keeps the button disabled until its captcha is solved (a solved one stays on screen).
      if (disabled && captcha()) { window.__fusionPartsRequested = false; return {clicked: false, captcha: true}; }
      if (window.__fusionPartsRequested) return {clicked: false, waiting: 'preparing'};
      if (disabled) return {clicked: false, waiting: 'download button disabled'};
      btn.click(); window.__fusionPartsRequested = true;
      return {clicked: false, requested: true};
    }
  }
  const limit = (document.body.innerText || '').match(/[^\n]*(download limit (has been |is )?reached|reached (your|the) (daily |download )*limit|exceeded (your|the) download)[^\n]*/i);
  if (limit) return {clicked: false, limit: limit[0].trim().slice(0, 200)};
  const els = [...document.querySelectorAll('a,button,[role="button"],input[type="button"],input[type="submit"]')];
  const label = e => text(e).toLowerCase();
  // English labels only: ads on these pages ("Télécharger – extension pour Mac") must never match.
  const wanted = [/^download files?$/, /^download (cad|step|3d|model)/, /^download$/];
  for (const re of wanted) {
    const el = els.find(e => re.test(label(e)) && visible(e));
    if (el) { el.click(); return {clicked: true, text: label(el)}; }
  }
  const sameSite = e => { try { return new URL(e.href, location.href).hostname.endsWith(host.replace(/^www\./, '')); } catch (_) { return false; } };
  const link = els.find(e => /\.(step|stp|zip)(\?|$)/i.test(e.getAttribute('href') || '') && sameSite(e));
  if (link) { link.click(); return {clicked: true, href: link.getAttribute('href')}; }
  if (captcha()) return {clicked: false, captcha: true};
  return {clicked: false, title: document.title};
})()
"""

# A visible "Sign in"/"Log in" control in the page header means the user is signed out.
_SIGNED_OUT_JS = r"""
(() => [...document.querySelectorAll('a,button,[role="button"]')].some(e => e.offsetParent !== null &&
  e.getBoundingClientRect().top < 250 && /^(sign ?in|log ?in)$/i.test((e.innerText || '').trim())))()
"""

# The part's title on its page (GrabCAD: <h1>); read just before the download click.
_PAGE_TITLE_JS = "((document.querySelector('h1') || {}).innerText || '').trim().slice(0, 120)"

_SIGN_IN_PATH = re.compile(r"/(sign[-_]?in|log[-_]?in|signin|login)(/|$)", re.IGNORECASE)
SITE_NAMES = {"grabcad": "GrabCAD", "traceparts": "TraceParts", "3dcontentcentral": "3D ContentCentral",
              "snapeda": "SnapEDA", "ultralibrarian": "Ultra Librarian"}


def is_sign_in_page(url: str) -> bool:
    return bool(_SIGN_IN_PATH.search(urllib.parse.urlparse(url or "").path or ""))


def login_url(url: str) -> str | None:
    """The sign-in page of the portal `url` belongs to, returning to `url` where the site supports it."""
    info = PORTALS.get(portal_for(url) or "")
    if not info:
        return None
    param = info.get("return_param")
    return info["login"] + (f"?{param}={urllib.parse.quote(url, safe='')}" if param else "")


def _same_page(a: str, b: str) -> bool:
    pa, pb = urllib.parse.urlparse(a or ""), urllib.parse.urlparse(b or "")
    return (pa.hostname or "").removeprefix("www.") == (pb.hostname or "").removeprefix("www.") and \
        pa.path.rstrip("/") == pb.path.rstrip("/")


def portal_for(url: str) -> str | None:
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    for name, info in PORTALS.items():
        if host == info["host"] or host.endswith("." + info["host"]):
            return name
    return None


def find_chrome() -> str | None:
    env = os.environ.get("FUSION_TOOLKIT_CHROME")
    if env and Path(env).exists():
        return env
    for path in _CHROME_CANDIDATES.get(sys.platform, []):
        if Path(path).exists():
            return path
    for name in ("google-chrome", "chromium", "chromium-browser", "chrome"):
        found = shutil.which(name)
        if found:
            return found
    return None


class _CDP:
    """Minimal WebSocket client for the Chrome DevTools protocol (stdlib only)."""

    def __init__(self, ws_url: str, timeout: float = 30.0):
        parsed = urllib.parse.urlparse(ws_url)
        host, port = parsed.hostname or "127.0.0.1", parsed.port or CDP_PORT
        self.sock = socket.create_connection((host, port), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        self.sock.sendall((
            f"GET {parsed.path or '/'} HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\n"
            f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
        ).encode("ascii"))
        response = b""
        while b"\r\n\r\n" not in response:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("DevTools connection closed during handshake")
            response += chunk
        if b" 101 " not in response.split(b"\r\n", 1)[0]:
            raise ConnectionError("Browser refused the DevTools connection")
        self._id = 0

    def call(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self._id += 1
        msg_id = self._id
        self._send(json.dumps({"id": msg_id, "method": method, "params": params or {}}).encode())
        while True:
            data = json.loads(self._recv().decode("utf-8", errors="replace"))
            if data.get("id") == msg_id:
                return data

    def evaluate(self, expression: str) -> Any:
        res = self.call("Runtime.evaluate", {"expression": expression, "returnByValue": True})
        return res.get("result", {}).get("result", {}).get("value")

    def _send(self, payload: bytes) -> None:
        header = bytearray([0x81])
        n = len(payload)
        if n < 126:
            header.append(0x80 | n)
        elif n < 65536:
            header.append(0x80 | 126)
            header += struct.pack("!H", n)
        else:
            header.append(0x80 | 127)
            header += struct.pack("!Q", n)
        mask = os.urandom(4)
        self.sock.sendall(bytes(header) + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    def _read(self, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("DevTools connection closed")
            buf += chunk
        return buf

    def _recv(self) -> bytes:
        message = b""
        while True:
            b1, b2 = self._read(2)
            n = b2 & 0x7F
            if n == 126:
                n = struct.unpack("!H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack("!Q", self._read(8))[0]
            mask = self._read(4) if b2 & 0x80 else b""
            payload = self._read(n)
            if mask:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            opcode = b1 & 0x0F
            if opcode == 0x8:
                raise ConnectionError("DevTools connection closed")
            if opcode in (0x9, 0xA):  # ping/pong
                continue
            message += payload
            if b1 & 0x80:
                return message

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


def _cdp_running(port: int = CDP_PORT) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1.5) as r:
            return r.status == 200
    except Exception:
        return False


def ensure_browser(start_url: str = "about:blank", port: int = CDP_PORT) -> dict[str, Any]:
    """Start the dedicated download browser (its own profile, DevTools on localhost only)."""
    profile = config.browser_profile_dir()
    profile.mkdir(parents=True, exist_ok=True)
    if _cdp_running(port):
        return {"ok": True, "already_running": True, "profile_dir": str(profile)}
    chrome = find_chrome()
    if not chrome:
        raise FileNotFoundError(
            "Google Chrome (or Chromium/Brave/Edge) was not found. Install Chrome, or switch the "
            "download mode to 'manual' to use your normal browser.")
    # No --remote-allow-origins: web pages cannot connect to this DevTools port; our client sends no Origin.
    subprocess.Popen(
        [chrome, f"--user-data-dir={profile}", f"--remote-debugging-port={port}",
         "--remote-debugging-address=127.0.0.1", "--no-first-run", "--no-default-browser-check", start_url],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    for _ in range(50):
        if _cdp_running(port):
            return {"ok": True, "already_running": False, "profile_dir": str(profile)}
        time.sleep(0.3)
    raise RuntimeError("The download browser did not start. Close other Chrome windows using that profile and retry.")


def _page(port: int = CDP_PORT) -> str:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=5) as r:
        targets = json.loads(r.read().decode())
    pages = [t for t in targets if t.get("type") == "page" and "webSocketDebuggerUrl" in t]
    if pages:
        return pages[0]["webSocketDebuggerUrl"]
    req = urllib.request.Request(f"http://127.0.0.1:{port}/json/new", method="PUT")
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read().decode())["webSocketDebuggerUrl"]


def open_login(portal: str) -> dict[str, Any]:
    """Open a portal's sign-in page in the download browser. Sign in once; it is remembered."""
    info = PORTALS.get(portal.lower())
    url = info["login"] if info else portal
    if config.load()["browser_mode"] == "manual":
        webbrowser.open(url)
        return {"ok": True, "url": url, "message": "Opened in your browser. Sign in there."}
    ensure_browser(url)
    ws = _CDP(_page())
    try:
        ws.call("Page.navigate", {"url": url})
    finally:
        ws.close()
    return {"ok": True, "url": url,
            "message": "Sign in in the window that opened. The session is saved for future downloads."}


def _open_tab(port: int = CDP_PORT) -> str:
    """A new background tab for one download: it does not pull the download window in front of
    Fusion (only a sign-in brings it forward), and leaves a sign-in in another tab alone."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=5) as r:
            browser_ws = json.loads(r.read().decode())["webSocketDebuggerUrl"]
        ws = _CDP(browser_ws)
        try:
            target = ws.call("Target.createTarget", {"url": "about:blank", "background": True})["result"]["targetId"]
        finally:
            ws.close()
        return f"ws://127.0.0.1:{port}/devtools/page/{target}"
    except (OSError, KeyError, ValueError, ConnectionError):
        req = urllib.request.Request(f"http://127.0.0.1:{port}/json/new?about:blank", method="PUT")
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read().decode())["webSocketDebuggerUrl"]


def _settled(path: Path, sleep: Callable[[float], None], poll_s: float) -> bool:
    size = path.stat().st_size
    sleep(poll_s)
    return path.exists() and path.stat().st_size == size


def drive_download(ws: Any, url: str, before: dict[Path, dict[str, float]], timeout_s: float,
                   say: Callable[[str], None], sleep: Callable[[float], None] = time.sleep,
                   clock: Callable[[], float] = time.monotonic, poll_s: float = 1.0,
                   retry_s: float = 2.5, sign_in: str | None = None, info: dict[str, Any] | None = None) -> Path:
    """Click the page's download control until a file arrives, handling a sign-in on the way.

    With ``sign_in`` (the portal's sign-in URL), a part page that shows a "Sign in" button sends the
    tab to the sign-in page first. On a sign-in page the window comes to the front, the user is told,
    and the timeout restarts; once they are through, the part page is opened again (if the site did
    not return there itself) and the download is clicked. The page's part title goes into
    ``info["title"]``.
    """
    site = SITE_NAMES.get(portal_for(url) or "", "the site")
    started = clock()
    deadline = started + timeout_s
    next_try = clock() + retry_s
    need_part, clicked, told_sign_in, told_missing, told_captcha = False, False, False, False, False
    attempts = 0
    while clock() < deadline:
        files = downloads.new_files(before)
        if files:
            if _settled(files[0], sleep, poll_s):
                return files[0]
            continue
        if clock() >= next_try:
            next_try = clock() + retry_s
            here = ws.evaluate("location.href") or ""
            if is_sign_in_page(here):
                if not told_sign_in:
                    told_sign_in = True
                    try:
                        ws.call("Page.bringToFront")
                    except Exception:
                        pass
                    say(f"Sign in to {site} in the download window. The download continues after you sign in.")
                    deadline = clock() + max(timeout_s, 300)
                need_part, clicked = True, False
            elif need_part and not _same_page(here, url):
                ws.call("Page.navigate", {"url": url})
                say("Signed in. Opening the part page…" if told_sign_in else "Opening the part page…")
                need_part, told_sign_in, attempts = False, False, 0
                next_try = clock() + 2 * retry_s
            elif not clicked and sign_in and not told_sign_in and ws.evaluate(_SIGNED_OUT_JS):
                ws.call("Page.navigate", {"url": sign_in})  # reported on the next check, once it has loaded
                need_part = True
            elif not clicked:
                need_part = False
                attempts += 1
                if info is not None and not info.get("title"):
                    info["title"] = ws.evaluate(_PAGE_TITLE_JS) or ""
                result = ws.evaluate(_CLICK_DOWNLOAD_JS) or {}
                if result.get("clicked"):
                    clicked = True
                    say("Clicked the download button; waiting for the file…")
                elif result.get("selected"):
                    say(f"Chose {result['selected']}…")
                    next_try = clock() + 1
                elif result.get("requested"):
                    say(f"{site} is preparing the file…")
                elif result.get("limit"):
                    raise PermissionError(
                        f"You've used up your free {site} downloads for now (\u201c{result['limit']}\u201d). "
                        "Try again when the limit renews, or get the model elsewhere and add it with Choose file\u2026")
                elif result.get("locked"):
                    why = f" (\u201c{result['why']}\u201d)" if result.get("why") else ""
                    raise PermissionError(
                        f"This part is only available on a paid {site} plan: its STEP files are locked for your "
                        f"account{why}. Get the model elsewhere and add it with Choose file\u2026")
                elif result.get("captcha"):
                    attempts = 0
                    if not told_captcha:
                        told_captcha = True
                        try:
                            ws.call("Page.bringToFront")
                        except Exception:
                            pass
                        say(f"{site} is asking for a captcha. Solve it in the download window; "
                            "the download continues after that.")
                        deadline = clock() + max(timeout_s, 300)
                elif result.get("waiting"):
                    told_captcha = False
                elif attempts >= 4 and not told_missing:
                    told_missing = True
                    say("Couldn't find the download button. Finish the download in the browser window; I'm waiting.")
        sleep(poll_s)
    waited = int(clock() - started)
    if told_captcha:
        raise TimeoutError(f"The {site} captcha was not solved (waited {waited} s). Solve it in the download "
                           "window, then add the part again.")
    if need_part and told_sign_in:
        raise TimeoutError(f"You're not signed in to {site} yet (waited {waited} s). Sign in in the download "
                           "window, then add the part again.")
    raise TimeoutError(
        f"No CAD download appeared within {waited} s. "
        "Finish the download in the browser (sign in or pick STEP format if asked), then try again, "
        "or add the downloaded file directly."
    )


def download(url: str, dest_dir: Path, on_progress: Callable[[str], None] | None = None,
             mode: str | None = None, timeout_s: float | None = None, info: dict[str, Any] | None = None) -> Path:
    """Open `url`, trigger or wait for its CAD download, and return the downloaded file."""
    cfg = config.load()
    mode = mode or cfg["browser_mode"]
    timeout_s = float(timeout_s or cfg["download_timeout_s"])
    say = on_progress or (lambda _msg: None)
    dest_dir.mkdir(parents=True, exist_ok=True)
    watch = [dest_dir]
    if downloads.user_downloads().is_dir():
        watch.append(downloads.user_downloads())
    before = downloads.snapshot(watch)

    if mode == "manual" or (mode == "auto" and not find_chrome()):
        webbrowser.open(url)
        say("Opened the page in your browser. Download the STEP/ZIP there; I'm watching ~/Downloads.")
        found = downloads.wait_for_download(before, timeout_s)
    else:
        ensure_browser("about:blank")
        ws = _CDP(_open_tab())
        try:
            ws.call("Page.enable")
            ws.call("Browser.setDownloadBehavior",
                    {"behavior": "allow", "downloadPath": str(dest_dir), "eventsEnabled": True})
            ws.call("Page.navigate", {"url": url})
            say("Opened the part in the download window…")
            # A signed-out user is sent to the sign-in page first instead of finding out after the click.
            try:
                found = drive_download(ws, url, before, timeout_s, say, sign_in=login_url(url), info=info)
            except ConnectionError as exc:  # the user closed the tab or the download window
                raise RuntimeError("The download window or its tab was closed before the file arrived. "
                                   "Add the part again to retry.") from exc
            try:  # done with this tab; on failure it stays open so the user can finish by hand
                ws.call("Page.close")
            except Exception:
                pass
        finally:
            ws.close()

    if found.parent.resolve() != dest_dir.resolve():
        copy = dest_dir / found.name
        shutil.copy2(found, copy)
        return copy
    return found
