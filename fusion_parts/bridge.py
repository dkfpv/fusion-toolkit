"""Talk to the running FusionPartsLibrary add-in (127.0.0.1:18768)."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any

PORT = 18768


def call(action: str, payload: dict[str, Any] | None = None, timeout: float = 300) -> dict[str, Any]:
    req = urllib.request.Request(
        f"http://127.0.0.1:{PORT}/", method="POST",
        data=json.dumps({"action": action, "payload": payload or {}}).encode(),
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        try:
            return json.loads(exc.read().decode())
        except ValueError:
            return {"ok": False, "error": f"HTTP {exc.code}"}
    except OSError as exc:
        return {"ok": False, "connected": False, "error": (
            f"Fusion isn't reachable ({exc}). Start Fusion and make sure the FusionPartsLibrary add-in "
            "is running (Utilities → Add-Ins → Scripts and Add-Ins).")}
