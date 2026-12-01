"""Panel/bridge logic for the FusionPartsLibrary add-in, kept free of Fusion imports so it can be tested.

The add-in supplies a small ``host`` object:

    host.run_on_main(fn)     -> run fn() on Fusion's main thread and return its result (from a worker)
    host.publish(state)      -> push a state dict to the palette
    host.insert(part)        -> fusion_ops.insert(...)
    host.open_part(part)     -> fusion_ops.open_part(...)
    host.save_to_cloud(part, project) -> fusion_ops.save_to_cloud(...)
    host.pick_file() / host.pick_folder() -> path or None (main thread)
    host.reveal(path)        -> show a file/folder in Finder/Explorer
"""
from __future__ import annotations

import threading
import time
import traceback
from pathlib import Path
from typing import Any

from . import browser, config
from .catalog import Library

PANEL_ACTIONS = {"state", "add", "add_file", "insert", "open", "cloud", "reveal", "reveal_library", "remove",
                 "edit", "login", "settings", "choose_library"}


class Service:
    def __init__(self, host: Any, library_root: str | None = None):
        self.host = host
        self._root = library_root
        self.job: dict[str, Any] | None = None
        self._lock = threading.Lock()

    # ---------- helpers ----------
    def library(self) -> Library:
        return Library(self._root)

    def state(self, query: str = "") -> dict[str, Any]:
        lib = self.library()
        cfg = config.load()
        return {
            "ok": True,
            "library": str(lib.root),
            "parts": [{k: p.get(k) for k in ("id", "name", "category", "manufacturer", "mpn", "package",
                                             "supplier", "size_mm", "model", "fusion_cloud", "folder")}
                      for p in lib.parts(query or None)],
            "categories": lib.categories(),
            "settings": {k: cfg[k] for k in ("cloud_project", "browser_mode")},
            "portals": sorted(browser.PORTALS),
            "job": self.job,
        }

    def _publish(self, **extra: Any) -> None:
        try:
            self.host.publish(dict(self.state(), **extra))
        except Exception:
            pass

    def _set_job(self, **fields: Any) -> None:
        self.job = dict(self.job or {}, **fields, updated=time.time())
        self._publish()

    def _library_for(self, data: dict[str, Any]) -> Library:
        """The library a request names (the command line may use another one than the add-in), else ours."""
        root = data.get("library")
        if not root:
            return self.library()
        path = Path(str(root)).expanduser()
        if not path.is_dir():
            raise ValueError(f"{path} is not a parts library.")
        return Library(path)

    def _part(self, data: dict[str, Any]) -> dict[str, Any]:
        part_id = str(data.get("id") or "").strip()
        if not part_id:
            raise ValueError("No part selected.")
        return self._library_for(data).get(part_id)

    # ---------- entry point ----------
    def handle(self, action: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
        """Run a panel or bridge action. Called on Fusion's main thread."""
        data = data or {}
        if action not in PANEL_ACTIONS | {"status", "list", "get"}:
            raise ValueError(f"Unknown action: {action}")
        if action in ("state", "status"):
            return self.state(str(data.get("query") or ""))
        if action == "list":
            return {"ok": True, "parts": self.library().parts(data.get("query"), data.get("category"))}
        if action == "get":
            return {"ok": True, "part": self._part(data)}
        if action == "add_file":
            path = self.host.pick_file()
            if not path:
                return {"ok": True, "message": "Cancelled."}
            data = dict(data, source=path)
            action = "add"
        if action == "add":
            return self._start(self._add_job, data)
        if action == "login":
            return self._start(self._login_job, data)
        if action == "insert":
            return self.host.insert(self._part(data))
        if action == "open":
            return self.host.open_part(self._part(data))
        if action == "cloud":
            return self._cloud(self._part(data), self._library_for(data))
        if action == "reveal":
            part = self._part(data)
            self.host.reveal(part.get("model_path") or part["folder"])
            return {"ok": True}
        if action == "reveal_library":
            lib = self.library()
            lib.root.mkdir(parents=True, exist_ok=True)
            self.host.reveal(str(lib.root))
            return {"ok": True}
        if action == "remove":
            result = self.library().remove(str(data.get("id")))
            self._publish()
            return dict(result, message=f"Moved {result['id']} to the library's .trash folder.")
        if action == "edit":
            fields = {k: data.get(k) for k in ("name", "category", "manufacturer", "mpn", "package", "description")}
            part = self.library().update(str(data.get("id")), **fields)
            self._publish()
            return {"ok": True, "part": part, "message": f"Saved {part['name']}."}
        if action == "settings":
            cfg = config.save({k: data[k] for k in ("cloud_project", "browser_mode", "library_path") if data.get(k)})
            self._publish()
            return {"ok": True, "settings": cfg}
        if action == "choose_library":
            folder = self.host.pick_folder()
            if folder:
                config.save({"library_path": folder})
                self._publish()
            return {"ok": True}
        raise ValueError(action)

    # ---------- background jobs ----------
    def _start(self, target: Any, data: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if self.job and self.job.get("state") == "running":
                raise ValueError("Wait for the current download to finish.")
            self.job = {"id": str(time.time_ns()), "state": "running", "message": "Starting…", "updated": time.time()}
        threading.Thread(target=self._guard, args=(target, data), daemon=True).start()
        return {"ok": True, "queued": True, "job": self.job}

    def _guard(self, target: Any, data: dict[str, Any]) -> None:
        try:
            target(data)
        except Exception as exc:  # report every failure in the panel
            self._set_job(state="failed", message=str(exc) or exc.__class__.__name__,
                          detail=traceback.format_exc(limit=3))

    def _add_job(self, data: dict[str, Any]) -> None:
        source = str(data.get("source") or "").strip()
        lib = self.library()
        part = lib.add(
            source,
            name=(data.get("name") or "").strip() or None,
            category=(data.get("category") or "").strip() or None,
            part_id=(data.get("part_id") or "").strip() or None,
            on_progress=lambda msg: self._set_job(message=msg),
        )
        messages = [("Already in the library: " if part.get("duplicate") else "Added ") + f"{part['name']} ({part['id']})."]
        if data.get("cloud"):
            self._set_job(message="Saving to the Fusion cloud…")
            res = self.host.run_on_main(lambda: self._cloud(part))
            messages.append(res.get("message", ""))
            part = lib.get(part["id"])
        if data.get("insert"):
            self._set_job(message="Inserting into the active design…")
            res = self.host.run_on_main(lambda: self.host.insert(part))
            messages.append(res.get("message", ""))
        self._set_job(state="done", message=" ".join(m for m in messages if m), part_id=part["id"])

    def _login_job(self, data: dict[str, Any]) -> None:
        res = browser.open_login(str(data.get("portal") or "grabcad"))
        self._set_job(state="done", message=res.get("message", "Opened."))

    def _cloud(self, part: dict[str, Any], lib: Library | None = None) -> dict[str, Any]:
        project = config.load()["cloud_project"]
        res = self.host.save_to_cloud(part, project)
        if res.get("ok") and res.get("data_file_id"):
            (lib or self.library()).update(part["id"], fusion_cloud={
                "project": res.get("project"), "folder": res.get("folder"), "data_file_id": res["data_file_id"]})
            self._publish()
        return res
