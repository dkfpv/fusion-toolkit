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
    "traceparts": {"host": "traceparts.com", "login": "https://www.traceparts.com/en/sign-in"},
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
_CLICK_DOWNLOAD_JS = r"""
(() => {
  const host = location.hostname.toLowerCase();
  const els = [...document.querySelectorAll('a,button,[role="button"],input[type="button"],input[type="submit"]')];
  const label = e => ((e.innerText || e.value || e.getAttribute('aria-label') || '') + '').trim().toLowerCase();
  if (host.includes('traceparts.com')) {
    for (const sel of document.querySelectorAll('select')) {
      const opt = [...(sel.options || [])].find(o => /step/i.test(o.text || ''));
      if (opt) { sel.value = opt.value; sel.dispatchEvent(new Event('change', {bubbles: true})); }
    }
  }
  const wanted = [/^download files?$/, /download (cad|step|3d|model)/, /^download$/, /^télécharger/];
  for (const re of wanted) {
    const el = els.find(e => re.test(label(e)) && e.offsetParent !== null);
    if (el) { el.click(); return {clicked: true, text: label(el)}; }
  }
  const link = els.find(e => /\.(step|stp|zip)(\?|$)/i.test(e.getAttribute('href') || ''));
  if (link) { link.click(); return {clicked: true, href: link.getAttribute('href')}; }
  return {clicked: false, title: document.title};
})()
"""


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


def download(url: str, dest_dir: Path, on_progress: Callable[[str], None] | None = None,
             mode: str | None = None, timeout_s: float | None = None) -> Path:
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
    else:
        ensure_browser("about:blank")
        ws = _CDP(_page())
        try:
            ws.call("Page.enable")
            ws.call("Browser.setDownloadBehavior",
                    {"behavior": "allow", "downloadPath": str(dest_dir), "eventsEnabled": True})
            ws.call("Page.navigate", {"url": url})
            say("Opened the page in the download browser…")
            time.sleep(4)
            clicked = ws.evaluate(_CLICK_DOWNLOAD_JS) or {}
            if not clicked.get("clicked"):
                time.sleep(4)  # single-page apps render late
                clicked = ws.evaluate(_CLICK_DOWNLOAD_JS) or {}
            say("Clicked the download button; waiting for the file…" if clicked.get("clicked") else
                "Couldn't find the download button. Finish the download in the browser window; I'm waiting.")
        finally:
            ws.close()

    found = downloads.wait_for_download(before, timeout_s)
    if found.parent.resolve() != dest_dir.resolve():
        copy = dest_dir / found.name
        shutil.copy2(found, copy)
        return copy
    return found
