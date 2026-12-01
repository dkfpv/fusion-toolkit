"""Stop and restart Fusion add-ins so edited code takes effect.

Runs inside Fusion (the FusionToolkitDev add-in re-imports this file on every request) but imports nothing from
Fusion, so it can be tested with fake objects. Uses `app.scripts`, the API behind Fusion's Scripts and Add-Ins
dialog. Works for any add-in Fusion lists; this repo's add-ins also have short names.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
HELPER = "FusionToolkitDev"
# Short names for this repo's add-ins -> (add-in folder, packages it imports from outside that folder).
KNOWN = {
    "parts": ("FusionPartsLibrary", ["fusion_parts"]),
    "kicad": ("KiCadFusionSync", ["kicad_fusion_sync"]),
}
# Never dropped from sys.modules: Fusion's own API and this helper.
PROTECTED = ("adsk", "fusion_dev")


def _real(path) -> Path | None:
    try:
        return Path(os.path.realpath(os.path.expanduser(str(path))))
    except (OSError, ValueError, TypeError):
        return None


def _addins(app) -> list:
    found = []
    for i in range(len(app.scripts)):
        script = app.scripts.item(i)
        if script.isAddIn and _real(script.folder) is not None:
            found.append(script)
    return found


def _entry(script) -> dict:
    real = _real(script.folder)
    return {
        "name": real.name,
        "folder": script.folder,
        "real_folder": str(real),
        "running": bool(script.isRunning),
        "run_on_startup": bool(script.isRunOnStartup),
        "internal": bool(getattr(script, "isInternal", False)),
        "from_repo": real.parent == REPO / "addins",
    }


def status(app) -> dict:
    documents = []
    for i in range(app.documents.count):
        doc = app.documents.item(i)
        documents.append({"name": doc.name, "modified": bool(doc.isModified), "saved": bool(doc.isSaved)})
    return {
        "ok": True,
        "fusion_version": getattr(app, "version", ""),
        "repo": str(REPO),
        "addins": [_entry(s) for s in _addins(app)],
        "documents": documents,
        "unsaved": [d["name"] for d in documents if d["modified"]],
    }


def _stdlib(name: str) -> bool:
    names = getattr(sys, "stdlib_module_names", None)  # Python 3.10+ (Fusion's is newer)
    if names:
        return name in names
    if name in sys.builtin_module_names:
        return True
    import importlib.util
    import sysconfig
    try:
        spec = importlib.util.find_spec(name)
    except (ImportError, ValueError):
        return False
    stdlib = _real(sysconfig.get_paths()["stdlib"])
    origin = _real(spec.origin) if spec and spec.origin else None
    return bool(origin and stdlib and stdlib in origin.parents and "site-packages" not in origin.parts)


def check_package(package: str) -> str | None:
    """Why `package` can't be dropped, or None."""
    top = package.split(".")[0]
    if not package.replace(".", "").replace("_", "").isalnum():
        return f"{package!r} isn't a Python package name."
    if top in PROTECTED or _stdlib(top):
        return f"{package!r} belongs to Python or Fusion and is never reloaded."
    return None


def purge_modules(folder: Path | None, packages: list[str], modules: dict | None = None) -> list[str]:
    """Forget the add-in's cached code so it imports the edited files on its next start: every module loaded
    from its folder (except its main file, which Fusion re-runs itself) plus the named packages."""
    modules = sys.modules if modules is None else modules
    main = folder / (folder.name + ".py") if folder else None
    removed = []
    for name, module in list(modules.items()):
        if name.split(".")[0] in PROTECTED:
            continue
        path = _real(getattr(module, "__file__", None) or "") if getattr(module, "__file__", None) else None
        in_folder = folder is not None and path is not None and folder in path.parents and path != main
        in_package = any(name == p or name.startswith(p + ".") for p in packages)
        if in_folder or in_package:
            del modules[name]
            removed.append(name)
    return sorted(removed)


def resolve(entries: list, name: str) -> tuple[list, list[str], str | None]:
    """Fusion's entries for one add-in (it can list the same folder twice: a repo folder and a link to it in
    Fusion's AddIns folder), the packages to drop with it, and an error message."""
    packages: list[str] = []
    if name in KNOWN:
        folder_name, packages = KNOWN[name]
        target = REPO / "addins" / folder_name
        mine = [s for s in entries if _real(s.folder) == target]
        if not mine:
            return [], packages, f"Fusion doesn't list {folder_name}. Run `python3 install.py`, then reload again."
        return mine, list(packages), None
    if os.sep in name or name.startswith("~") or (os.altsep and os.altsep in name):
        target = _real(name)
        mine = [s for s in entries if _real(s.folder) == target]
        if not mine:
            return [], [], f"Fusion doesn't list an add-in in {name}. Add it in Scripts and Add-Ins (the + button) first."
        return mine, [], None
    wanted = name.lower()
    mine = [s for s in entries if wanted in (str(getattr(s, "name", "")).lower(), _real(s.folder).name.lower())]
    if not mine:
        return [], [], f"No add-in called {name!r}. `fusion-dev status --all` lists the add-ins Fusion knows."
    folders = sorted({str(_real(s.folder)) for s in mine})
    if len(folders) > 1:
        return [], [], f"Several add-ins are called {name!r}: pass the folder instead: " + ", ".join(folders)
    return mine, [], None


def _pick(entries: list, was_running: list):
    """The entry to start: the one that was running, else the AddIns-folder link, else any."""
    if was_running:
        return was_running[0]
    for script in entries:
        if "AddIns" in Path(script.folder).parts:
            return script
    return entries[0]


def reload(app, names: list[str], packages: list[str] = (), modules: dict | None = None) -> dict:
    """Stop each add-in (every copy Fusion runs), drop its cached modules, start it again."""
    modules = sys.modules if modules is None else modules
    bad = [msg for msg in (check_package(p) for p in packages) if msg]
    if bad:
        return {"ok": False, "error": " ".join(bad)}
    entries = _addins(app)
    results = []
    for name in names:
        mine, extra, error = resolve(entries, name)
        folder = _real(mine[0].folder) if mine else None
        if not error and folder.name == HELPER:
            error = "The helper can't restart itself: run `fusion-dev relaunch` after changing it."
        if error:
            results.append({"addin": name, "ok": False, "error": error})
            continue
        was_running = [s for s in mine if s.isRunning]
        for script in was_running:
            script.stop()
        removed = purge_modules(folder, list(extra) + list(packages), modules)
        target = _pick(mine, was_running)
        # Fusion starts the add-in after this event handler returns, so isRunning is still False here:
        # the fusion-dev command waits for it and then checks status.
        started = bool(target.run(False))
        results.append({
            "addin": folder.name,
            "ok": started,
            "folder": target.folder,
            "real_folder": str(folder),
            "copies_stopped": len(was_running),
            "modules_reloaded": len(removed),
            **({} if started else {"error": f"Fusion refused to start {folder.name}."}),
        })
    return {"ok": bool(results) and all(r["ok"] for r in results), "results": results}


def handle(app, action: str, payload: dict) -> dict:
    """Entry point for the helper add-in, so protocol changes here don't need a Fusion relaunch."""
    if action == "status":
        return status(app)
    if action == "reload":
        names = [str(n) for n in payload.get("addins") or list(KNOWN)]
        return reload(app, names, [str(p) for p in payload.get("packages") or []])
    raise ValueError("Unknown action: " + action)
