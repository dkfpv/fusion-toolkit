"""Panel/bridge logic for the FusionPartsLibrary add-in, kept free of Fusion imports so it can be tested.

The add-in supplies a small ``host`` object:

    host.run_on_main(fn)     -> run fn() on Fusion's main thread and return its result (from a worker)
    host.publish(state)      -> push a state dict to the palette
    host.insert(part)        -> fusion_ops.insert(...)
    host.open_part(part)     -> fusion_ops.open_part(...)
    host.save_to_cloud(part, project) -> fusion_ops.save_to_cloud(...)
    host.pick_files()        -> list of chosen file paths, empty if cancelled (main thread)
    host.pick_folder()       -> path or None (main thread)
    host.reveal(path)        -> show a file/folder in Finder/Explorer
    host.active_project()    -> {"id", "name"} of the active design's Fusion project, or None (main thread)
    host.make_preview(part)  -> render preview.png from the part's model (main thread; optional)
    host.design_bom()        -> {"design", "rows": [...]} of the active design (main thread)
    host.pick_save_file(name)-> path to save to, or None (main thread)

Libraries: the *shared* library is the folder in settings. A Fusion project can be linked (per computer)
to its own folder; while a design from that project is active, new parts go there and the panel lists
the project's parts followed by the shared ones, which can be copied into the project.
"""
from __future__ import annotations

import csv
import io
import re
import threading
import time
import traceback
from pathlib import Path
from typing import Any

from . import browser, config
from .catalog import Library

PANEL_ACTIONS = {"state", "add", "add_file", "insert", "open", "cloud", "reveal", "reveal_library", "remove",
                 "edit", "login", "settings", "choose_library", "project_library", "copy_to_project",
                 "preview", "make_previews", "bom"}
PART_FIELDS = ("id", "name", "category", "manufacturer", "mpn", "package", "supplier", "source", "size_mm",
               "model", "fusion_cloud", "folder", "model_sha256", "preview_path")


BOM_COLUMNS = (("Quantity", "quantity"), ("Name", "name"), ("Part number (MPN)", "mpn"),
               ("Manufacturer", "manufacturer"), ("Package", "package"), ("Supplier", "supplier"),
               ("Source link", "link"), ("Original source", "source"), ("Datasheet", "datasheet"),
               ("Category", "category"), ("Library part id", "id"), ("Fusion component", "component"))
UNKNOWN_SOURCE = "unknown source (not from the Parts Library)"
# McMaster-Carr part numbers (e.g. 91290A115, 95462A520): Fusion's McMaster-Carr insert names the
# component after them, so such lines can still lead back to the catalogue page.
_MCMASTER = re.compile(r"^\d{4,5}[A-Z]\d{1,5}$")


def recognise_catalogue(row: dict[str, Any]) -> dict[str, Any]:
    """Fill supplier and link for components inserted from a catalogue Fusion knows (McMaster-Carr)."""
    if row.get("from_library") or row.get("supplier"):
        return row
    number = next((str(v).strip() for v in (row.get("part_number"), row.get("component"))
                   if v and _MCMASTER.match(str(v).strip())), "")
    if number:
        row.update(supplier="McMaster-Carr", mpn=number, supplier_url=f"https://www.mcmaster.com/{number}/")
    return row


def merge_bom_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One line per library part: every Insert makes a new Fusion component, so the same part placed
    twice (or opened as the design itself) appears under several components; add their quantities."""
    merged: dict[Any, dict[str, Any]] = {}
    out: list[dict[str, Any]] = []
    for row in rows:
        key = (row.get("library") or "", row.get("id")) if row.get("from_library") and row.get("id") else None
        if key and key in merged:
            merged[key]["quantity"] = merged[key].get("quantity", 0) + row.get("quantity", 0)
            continue
        row = dict(row)
        if key:
            merged[key] = row
        out.append(row)
    return out


def bom_csv(rows: list[dict[str, Any]]) -> str:
    """A BOM as CSV text: library parts first (by name), then catalogue and unknown components."""
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow([title for title, _ in BOM_COLUMNS])

    def supplier(row: dict[str, Any]) -> str:
        if row.get("supplier"):
            return str(row["supplier"])
        if row.get("from_library"):
            return "Link" if str(row.get("source", "")).startswith(("http://", "https://")) else "Local file"
        return UNKNOWN_SOURCE
    def group(row: dict[str, Any]) -> int:  # library parts, then catalogue parts, then unknown
        return 0 if row.get("from_library") else 1 if row.get("supplier") else 2
    for row in sorted(rows, key=lambda r: (group(r), str(r.get("name") or r.get("component")).lower())):
        link = row.get("supplier_url") or (row.get("source") if str(row.get("source", "")).startswith(("http://", "https://")) else "")
        values = dict(row, link=link, supplier=supplier(row), mpn=row.get("mpn") or "",
                      name=row.get("name") or row.get("component") or row.get("description"))
        writer.writerow([values.get(key, "") for _, key in BOM_COLUMNS])
    return out.getvalue()


class Service:
    def __init__(self, host: Any, library_root: str | None = None):
        self.host = host
        self._root = library_root
        self.job: dict[str, Any] | None = None
        self.project: dict[str, str] | None = None  # active design's Fusion project, refreshed on the main thread
        self.cloud_projects: list[str] = []          # the hub's projects, for the Settings list
        self._lock = threading.Lock()

    # ---------- helpers ----------
    def refresh_project(self) -> dict[str, str] | None:
        """Read the active design's project (main thread only; worker threads use the cached value)."""
        try:
            self.project = getattr(self.host, "active_project", lambda: None)() or None
        except Exception:
            self.project = None
        try:
            self.cloud_projects = list(getattr(self.host, "cloud_projects", lambda: [])() or [])
        except Exception:
            pass  # keep the last list (e.g. offline)
        return self.project

    def shared(self) -> Library:
        return Library(self._root)

    def project_link(self) -> dict[str, str] | None:
        return config.project_library(self.project["id"]) if self.project else None

    def library(self) -> Library:
        """Where new parts go: the active project's library if it has one, else the shared library."""
        link = self.project_link()
        return Library(link["path"]) if link else self.shared()

    def state(self, query: str = "") -> dict[str, Any]:
        lib, shared = self.library(), self.shared()
        cfg = config.load()
        own = [dict({k: p.get(k) for k in PART_FIELDS}, library=str(lib.root), shared=False)
               for p in lib.parts(query or None)]
        parts = list(own)
        if shared.root != lib.root:  # project library: the shared parts follow (identical models only once)
            seen = {p.get("model_sha256") for p in own if p.get("model_sha256")}
            parts += [dict({k: p.get(k) for k in PART_FIELDS}, library=str(shared.root), shared=True)
                      for p in shared.parts(query or None) if p.get("model_sha256") not in seen]
        link = self.project_link()
        return {
            "ok": True,
            "library": str(lib.root),
            "library_name": lib.name,
            "shared_library": str(shared.root),
            "project": self.project,
            "project_setup": bool(self.project and not link),  # a project without a library yet
            "parts": parts,
            "categories": sorted(set(lib.categories()) | ({p["category"] for p in parts if p.get("category")})),
            "settings": {k: cfg[k] for k in ("cloud_project", "browser_mode")},
            "cloud_projects": self.cloud_projects,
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
            if action == "state":
                self.refresh_project()
            return self.state(str(data.get("query") or ""))
        if action == "list":
            return {"ok": True, "parts": self.library().parts(data.get("query"), data.get("category"))}
        if action == "get":
            return {"ok": True, "part": self._part(data)}
        if action == "add_file":  # one or more files already on this computer
            paths = [str(p) for p in (self.host.pick_files() or []) if p]
            if not paths:
                return {"ok": True, "message": "Cancelled."}
            data = dict(data, sources=paths)
            action = "add"
        if action == "add":
            # Fix the target now (the project may change while the download runs).
            return self._start(self._add_job, dict(data, library=data.get("library") or str(self.library().root)))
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
        if action == "reveal_library":  # the named library (created if it does not exist yet), else the current one
            root = Library(data["library"]).root if data.get("library") else self.library().root
            root.mkdir(parents=True, exist_ok=True)
            self.host.reveal(str(root))
            return {"ok": True}
        if action == "remove":
            result = self._library_for(data).remove(str(data.get("id")))
            self._publish()
            return dict(result, message=f"Moved {result['id']} to the library's .trash folder.")
        if action == "edit":
            fields = {k: data.get(k) for k in ("name", "category", "manufacturer", "mpn", "package", "description")}
            part = self._library_for(data).update(str(data.get("id")), **fields)
            self._publish()
            return {"ok": True, "part": part, "message": f"Saved {part['name']}."}
        if action == "settings":
            # cloud_project may be "" (the current design's project); the others need a value.
            cfg = config.save({k: data[k] for k in ("cloud_project", "browser_mode", "library_path")
                               if data.get(k) or (k == "cloud_project" and k in data)})
            self._publish()
            return {"ok": True, "settings": cfg}
        if action == "choose_library":  # the shared library
            folder = self.host.pick_folder()
            if folder:
                config.save({"library_path": folder})
                self._publish()
            return {"ok": True}
        if action == "project_library":
            return self._link_project(str(data.get("mode") or "choose"))
        if action == "preview":  # one part, now (main thread)
            res = self.host.make_preview(self._part(data))
            self._library_for(data).write_index()
            self._publish()
            return res
        if action == "bom":
            return self._bom(data)
        if action == "make_previews":
            return self._start(self._previews_job, data)
        if action == "copy_to_project":
            if not self.project_link():
                raise ValueError("Open a design from a project with its own library first.")
            source = self._library_for(data)
            copied = self.library().copy_in(source.get(str(data.get("id"))))
            self._publish()
            verb = "is already in" if copied.get("duplicate") else "copied to"
            return {"ok": True, "part": copied, "message": f"{copied['name']} {verb} {self.library().name}."}
        raise ValueError(action)

    def _bom(self, data: dict[str, Any]) -> dict[str, Any]:
        """The active design's BOM with each library part's provenance; saved as CSV unless the caller
        asks for the rows (command line)."""
        bom = self.host.design_bom()
        rows = merge_bom_rows([recognise_catalogue(self._with_library_details(dict(r))) for r in bom.get("rows") or []])
        design = str(bom.get("design") or "Design").rstrip("*")
        if data.get("format") == "rows":
            return {"ok": True, "design": design, "rows": rows}
        if not rows:
            return {"ok": True, "message": "This design has no components yet."}
        path = data.get("path") or self.host.pick_save_file(f"{design} BOM.csv")
        if not path:
            return {"ok": True, "message": "Cancelled."}
        Path(path).write_text(bom_csv(rows), encoding="utf-8")
        known = sum(1 for r in rows if r.get("from_library"))
        catalogue = sum(1 for r in rows if not r.get("from_library") and r.get("supplier"))
        unknown = len(rows) - known - catalogue
        detail = f"{known} from the Parts Library" + (f", {catalogue} from McMaster-Carr" if catalogue else "") \
            + (f", {unknown} of unknown source" if unknown else "")
        return {"ok": True, "path": str(path), "rows": len(rows),
                "message": f"Saved the BOM of {design}: {len(rows)} line{'s' if len(rows) != 1 else ''} ({detail}), to {path}."}

    def _with_library_details(self, row: dict[str, Any]) -> dict[str, Any]:
        """Fill what the component does not carry (parts inserted before provenance was stamped) from
        the library the part came from, else the current or shared library."""
        if not row.get("id"):
            return row
        libraries = []
        if row.get("library") and Path(str(row["library"])).is_dir():
            libraries.append(Library(row["library"]))
        libraries += [self.library(), self.shared()]
        for lib in libraries:
            try:
                part = lib.get(str(row["id"]))
            except KeyError:
                continue
            for key in ("name", "mpn", "manufacturer", "package", "supplier", "supplier_url", "source",
                        "datasheet", "category"):
                if not row.get(key) and part.get(key):
                    row[key] = part[key]
            if not row.get("library"):
                row["library"] = str(lib.root)
            break
        return row

    def _link_project(self, mode: str) -> dict[str, Any]:
        """Give the active project a library: the shared one, an existing folder, or a new folder."""
        project = self.refresh_project()
        if not project:
            raise ValueError("Save the design to a Fusion project first; unsaved designs use the shared library.")
        if mode == "shared":
            folder = self.shared().root
        else:
            picked = self.host.pick_folder()
            if not picked:
                return {"ok": True, "message": "Cancelled."}
            folder = Path(picked)
            if mode == "new":
                from .catalog import slug
                base = folder / f"{slug(project['name'], keep_spaces=True) or 'Project'} Parts"
                folder, n = base, 2
                while folder.exists():
                    folder, n = base.with_name(f"{base.name} ({n})"), n + 1
        lib = Library(folder).init(project["name"] if mode == "new" else None)
        config.link_project(project["id"], project["name"], lib.root)
        self._publish()
        return {"ok": True, "library": str(lib.root),
                "message": f"{project['name']} now uses the library \u201c{lib.name}\u201d ({lib.root})."}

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
        sources = [str(x).strip() for x in (data.get("sources") or [data.get("source")]) if str(x or "").strip()]
        lib = Library(data["library"]) if data.get("library") else self.library()  # created on first add
        several = len(sources) > 1
        added, failed, messages, last = [], [], [], None
        for n, source in enumerate(sources, 1):
            prefix = f"{n}/{len(sources)}: " if several else ""
            try:
                part = lib.add(
                    source,
                    name=None if several else (data.get("name") or "").strip() or None,  # one name fits one part
                    category=(data.get("category") or "").strip() or None,
                    part_id=None if several else (data.get("part_id") or "").strip() or None,
                    on_progress=lambda msg: self._set_job(message=prefix + msg),
                )
            except Exception as exc:
                if not several:
                    raise
                failed.append(f"{Path(source).name} ({exc})")
                continue
            added.append(part)
            last = part
            if not several:
                messages.append(("Already in the library: " if part.get("duplicate") else "Added ")
                                + f"{part['name']} ({part['id']}).")
            if data.get("cloud"):
                self._set_job(message=prefix + "Saving to the Fusion cloud…")
                res = self.host.run_on_main(lambda part=part: self._cloud(part, lib))
                if not several:
                    messages.append(res.get("message", ""))
                part = lib.get(part["id"])
            if not part.get("preview_path") and hasattr(self.host, "make_preview"):
                self._set_job(message=prefix + "Making a preview…")
                try:  # a preview is a nicety: never fail the add over it
                    self.host.run_on_main(lambda part=part: self.host.make_preview(lib.get(part["id"])))
                    lib.write_index()  # the preview may have filled in the size (.f3d)
                except Exception:
                    pass
            if data.get("insert"):
                self._set_job(message=prefix + "Inserting into the active design…")
                res = self.host.run_on_main(lambda part=part: self.host.insert(part))
                if not several:
                    messages.append(res.get("message", ""))
        if several:
            new = [p["name"] for p in added if not p.get("duplicate")]
            dupes = [p["name"] for p in added if p.get("duplicate")]
            if new:
                messages.append(f"Added {len(new)} part{'s' if len(new) != 1 else ''}: {', '.join(new)}.")
            if dupes:
                messages.append("Already in the library: " + ", ".join(dupes) + ".")
            if data.get("insert") and added:
                messages.append(f"Inserted {len(added)} into the active design.")
            if failed:
                messages.append("Could not add: " + "; ".join(failed) + ".")
        state = "failed" if several and not added else "done"
        self._set_job(state=state, message=" ".join(m for m in messages if m),
                      part_id=last["id"] if last else None)

    def _previews_job(self, data: dict[str, Any]) -> None:
        libraries = {self.library().root: self.library(), self.shared().root: self.shared()}
        missing = [p for lib in libraries.values() for p in lib.parts() if not p.get("preview_path") and p.get("model_path")]
        made, failed = 0, []
        for n, part in enumerate(missing, 1):
            self._set_job(message=f"Making previews… {n}/{len(missing)}: {part['name']}")
            try:
                self.host.run_on_main(lambda part=part: self.host.make_preview(part))
                made += 1
            except Exception:
                failed.append(part["name"])
        message = f"Made {made} preview{'s' if made != 1 else ''}." if missing else "Every part already has a preview."
        if failed:
            message += " No preview for: " + ", ".join(failed) + "."
        self._set_job(state="done", message=message)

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
