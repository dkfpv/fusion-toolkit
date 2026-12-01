"""Developer helper add-in: a localhost-only bridge (127.0.0.1:18770) that the `fusion-dev` command uses to
reload add-ins (this repo's or any other) after their code changes, and to list unsaved designs before it
relaunches Fusion. It has no buttons. The work itself is in fusion_dev/reloader.py.
"""
import json
import queue
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import adsk.core

ROOT = str(Path(__file__).resolve().parents[2])
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

HOST, PORT = "127.0.0.1", 18770
EVENT_ID = "FusionToolkitDev_MainThread"
_app = _event = _server = _reloader = None
_handlers = []
_calls = queue.Queue()


def _run_on_main(fn, timeout):
    box = queue.Queue()
    _calls.put((fn, box))
    _app.fireCustomEvent(EVENT_ID, "")
    ok, value = box.get(timeout=timeout)
    if not ok:
        raise value
    return value


class _MainThreadEvent(adsk.core.CustomEventHandler):
    def notify(self, args):
        while True:
            try:
                fn, box = _calls.get_nowait()
            except queue.Empty:
                return
            try:
                box.put((True, fn()))
            except Exception as exc:
                box.put((False, exc))


def _fresh_reloader():
    """Re-read fusion_dev/reloader.py on every request, so only this file needs a Fusion relaunch."""
    global _reloader
    import importlib
    _reloader = importlib.reload(_reloader)
    return _reloader


class _Bridge(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, data, code=200):
        body = json.dumps(data, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        try:
            if self.headers.get("Origin"):
                raise PermissionError("Browser requests are not accepted")
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length < 1 << 16:
                raise ValueError("Invalid request size")
            req = json.loads(self.rfile.read(length))
            action = str(req.get("action") or "status")
            payload = req.get("payload") or {}
            if not isinstance(payload, dict):
                raise ValueError("Expected a JSON object as payload")
            timeout = 30 if action == "status" else 120
            result = _run_on_main(lambda: _fresh_reloader().handle(_app, action, payload), timeout=timeout)
            self._send(result)
        except queue.Empty:
            self._send({"ok": False, "error": "Fusion is busy or showing a dialog: nothing happened in time."}, 504)
        except Exception as exc:
            self._send({"ok": False, "error": str(exc)}, 400)


def _stop_previous_servers():
    """A copy of this add-in that was reloaded without stop() may still hold the port."""
    for thread in threading.enumerate():
        server = getattr(getattr(thread, "_target", None), "__self__", None)
        if isinstance(server, ThreadingHTTPServer) and server.server_address == (HOST, PORT):
            server.shutdown()
            server.server_close()


def run(context):
    global _app, _event, _server, _reloader
    ui = None
    try:
        _app = adsk.core.Application.get()
        ui = _app.userInterface
        import importlib
        import fusion_dev.reloader
        _reloader = importlib.reload(fusion_dev.reloader)
        _stop_previous_servers()
        try:
            _app.unregisterCustomEvent(EVENT_ID)
        except Exception:
            pass
        _event = _app.registerCustomEvent(EVENT_ID)
        handler = _MainThreadEvent()
        _event.add(handler)
        _handlers.append(handler)
        _server = ThreadingHTTPServer((HOST, PORT), _Bridge)
        _server.daemon_threads = True
        threading.Thread(target=_server.serve_forever, daemon=True).start()
    except Exception as exc:
        if ui:
            ui.messageBox("FusionToolkitDev could not start: " + str(exc))


def stop(context):
    global _server
    if _server:
        _server.shutdown()
        _server.server_close()
        _server = None
    try:
        _app.unregisterCustomEvent(EVENT_ID)
    except Exception:
        pass
    _handlers.clear()
