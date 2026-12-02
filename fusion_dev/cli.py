"""fusion-dev: reload Fusion add-ins after editing them, or relaunch Fusion.

    fusion-dev status              # Fusion, running add-ins and any unsaved designs (--all: every add-in)
    fusion-dev reload              # restart this repo's add-ins with the current code (starts Fusion if needed)
    fusion-dev reload parts        # just the Parts Library (or: kicad)
    fusion-dev reload MyAddIn      # any add-in Fusion lists, by name or by folder path
    fusion-dev reload MyAddIn --package mylib   # also re-import a package it loads from outside its folder
    fusion-dev relaunch            # quit and reopen Fusion; refuses while designs have unsaved changes
    fusion-dev relaunch --force    # quit anyway: Fusion itself asks whether to save each design

`reload` needs the FusionToolkitDev helper add-in running in Fusion (`python3 install.py --dev`, then
start it once, or relaunch Fusion: it starts by itself from then on). The helper can't reload itself:
after changing addins/FusionToolkitDev/FusionToolkitDev.py, relaunch Fusion.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

HELPER_PORT = 18770
# This repo's add-ins: short name -> (add-in, its own bridge port: answering means it finished starting).
ADDINS = {"parts": ("FusionPartsLibrary", 18768), "kicad": ("KiCadFusionSync", 18766)}
MAC_BUNDLE_ID = "com.autodesk.fusion360"
MAC_PROCESS = "Autodesk Fusion.app/Contents/MacOS/Autodesk Fusion"
NOT_RUNNING_HELP = (
    "The FusionToolkitDev helper add-in isn't running in Fusion. Install it with `python3 install.py --dev`, "
    "then run `fusion-dev relaunch` once (it starts by itself afterwards), or start it in "
    "Utilities → Add-Ins → Scripts and Add-Ins.")


def post(port: int, action: str, payload: dict | None = None, timeout: float = 10) -> dict[str, Any]:
    """POST to one of the add-ins' localhost bridges. `connected` is False when nothing answers."""
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/", method="POST",
        data=json.dumps({"action": action, "command": action, "payload": payload or {}}).encode(),
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        try:
            return json.loads(exc.read().decode())
        except ValueError:
            return {"ok": False, "error": f"HTTP {exc.code}"}
    except (OSError, ValueError) as exc:
        return {"ok": False, "connected": False, "error": str(exc)}


class System:
    """Starting and stopping Fusion. Replaced by a fake in tests."""

    sleep = staticmethod(time.sleep)
    clock = staticmethod(time.monotonic)
    post = staticmethod(post)

    def fusion_running(self) -> bool:
        if sys.platform == "darwin":
            return subprocess.run(["pgrep", "-f", MAC_PROCESS], capture_output=True).returncode == 0
        if sys.platform == "win32":
            out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq Fusion360.exe"], capture_output=True, text=True)
            return "Fusion360.exe" in out.stdout
        return False

    def quit_fusion(self) -> None:
        if sys.platform == "darwin":
            # A normal quit: Fusion asks about unsaved designs itself, nothing is discarded silently. Don't wait
            # for Fusion's answer: it only comes once every question Fusion asks has been answered.
            script = f'ignoring application responses\ntell application id "{MAC_BUNDLE_ID}" to quit\nend ignoring'
            subprocess.run(["osascript", "-e", script], capture_output=True, timeout=30)
        elif sys.platform == "win32":
            subprocess.run(["taskkill", "/IM", "Fusion360.exe"], capture_output=True)  # no /F: asks to save
        else:
            raise RuntimeError("Fusion only runs on macOS and Windows.")

    def launch_fusion(self) -> None:
        if sys.platform == "darwin":
            launcher = Path.home() / "Applications/Autodesk Fusion.app"
            cmd = ["open", "-a", str(launcher)] if launcher.exists() else ["open", "-b", MAC_BUNDLE_ID]
            subprocess.run(cmd, check=True, capture_output=True)
        elif sys.platform == "win32":
            webdeploy = Path(os.environ.get("LOCALAPPDATA", "")) / "Autodesk/webdeploy/production"
            exes = sorted(webdeploy.glob("*/Fusion360.exe"), key=lambda p: p.stat().st_mtime)
            if not exes:
                raise RuntimeError(f"Couldn't find Fusion360.exe under {webdeploy}: start Fusion yourself.")
            subprocess.Popen([str(exes[-1])], close_fds=True)
        else:
            raise RuntimeError("Fusion only runs on macOS and Windows.")


def _names(names: list[str]) -> list[str]:
    out = []
    for name in names or ["all"]:
        for item in (list(ADDINS) if name == "all" else [name]):
            if item not in out:
                out.append(item)
    return out


def _wait(system: System, check: Callable[[], bool], timeout: float, poll: float = 1.0) -> bool:
    end = system.clock() + timeout
    while True:
        if check():
            return True
        if system.clock() >= end:
            return False
        system.sleep(poll)


def _bridges_up(system: System, keys: list[str]) -> dict[str, bool]:
    return {key: system.post(ADDINS[key][1], "status", timeout=5).get("connected", True) is not False
            for key in keys if key in ADDINS}


def _helper_addins(system: System) -> list[dict]:
    return system.post(HELPER_PORT, "status", timeout=10).get("addins") or []


def _running_folders(system: System) -> set[str]:
    return {e.get("real_folder") for e in _helper_addins(system) if e.get("running")}


def status(system: System, show_all: bool = False) -> dict[str, Any]:
    running = system.fusion_running()
    result: dict[str, Any] = {"ok": running, "fusion_running": running}
    if not running:
        result["message"] = "Fusion isn't running."
        return result
    helper = system.post(HELPER_PORT, "status")
    result["helper"] = helper.get("connected", True) is not False
    if result["helper"]:
        result.update({k: helper.get(k) for k in ("fusion_version", "repo", "documents", "unsaved")})
        addins = helper.get("addins") or []
        shown = addins if show_all else [e for e in addins if e.get("from_repo") or e.get("running")]
        result["addins"] = shown
        result["hidden_addins"] = len(addins) - len(shown)
    result["bridges"] = _bridges_up(system, list(ADDINS))
    return result


def _reload_in_fusion(system: System, names: list[str], packages: list[str]) -> dict[str, Any]:
    result = system.post(HELPER_PORT, "reload", {"addins": names, "packages": packages}, timeout=150)
    if result.get("connected") is False:
        return {"ok": False, "error": NOT_RUNNING_HELP}
    if not result.get("ok"):
        return result
    # Fusion starts the add-ins after the helper returns, so wait until each one is running again (and, for
    # this repo's add-ins, until its bridge answers: the old one is already closed).
    folders = {r["real_folder"] for r in result.get("results") or []}
    keys = [n for n in names if n in ADDINS]
    ready = _wait(system, lambda: folders <= _running_folders(system) and all(_bridges_up(system, keys).values()),
                  30)
    result["bridges"] = _bridges_up(system, keys)
    result["ok"] = ready
    if not ready:
        running = _running_folders(system)
        stopped = [r["addin"] for r in result.get("results") or [] if r["real_folder"] not in running]
        result["error"] = (f"{', '.join(stopped)} didn't start: check Fusion for an error message." if stopped else
                           "The add-in restarted but its bridge isn't answering: check Fusion for an error message.")
    return result


def reload(system: System, names: list[str], packages: list[str] = (), timeout: float = 300,
           say=print) -> dict[str, Any]:
    names = _names(names)
    if not system.fusion_running():
        say("Fusion isn't running: starting it.")
        started = _start(system, timeout, say)
        if not started.get("ok"):
            return started
    return _reload_in_fusion(system, names, list(packages))


def _start(system: System, timeout: float, say) -> dict[str, Any]:
    system.launch_fusion()
    if not _wait(system, lambda: system.post(HELPER_PORT, "status", timeout=5).get("ok") is True, timeout, 2):
        if system.fusion_running():
            return {"ok": False, "error": (
                f"Fusion started but the helper didn't answer within {timeout:.0f} s. "
                "If Fusion is waiting for you to sign in, do that and run `fusion-dev status`. " + NOT_RUNNING_HELP)}
        return {"ok": False, "error": "Fusion didn't start."}
    say("Fusion is up; waiting for the add-ins.")
    # This repo's add-ins that start with Fusion are ready when their bridges answer.
    startup = {e.get("name") for e in _helper_addins(system) if e.get("from_repo") and e.get("run_on_startup")}
    keys = [k for k, (addin, _) in ADDINS.items() if addin in startup]
    ready = _wait(system, lambda: all(_bridges_up(system, keys).values()), 60, 2)
    result = status(system)
    result["ok"] = ready
    if not ready:
        result["error"] = "Fusion started but not every add-in is answering: check Fusion for an error message."
    return result


def relaunch(system: System, force: bool = False, timeout: float = 300, say=print) -> dict[str, Any]:
    if system.fusion_running():
        helper = system.post(HELPER_PORT, "status")
        if helper.get("connected") is False and not force:
            return {"ok": False, "error": (
                "Can't check for unsaved designs: the FusionToolkitDev helper isn't running. Save your work, "
                "then run `fusion-dev relaunch --force` (Fusion still asks before discarding anything).")}
        unsaved = helper.get("unsaved") or []
        if unsaved and not force:
            return {"ok": False, "unsaved": unsaved, "error": (
                "Not relaunching: these designs have unsaved changes: " + ", ".join(unsaved)
                + ". Save or close them, or use --force (Fusion will ask whether to save each one).")}
        say("Quitting Fusion…")
        system.quit_fusion()
        asked = False
        started = system.clock()

        def gone() -> bool:
            nonlocal asked
            running = system.fusion_running()
            if running and not asked and (unsaved or system.clock() - started >= 10):
                say("Fusion is asking whether to save your designs: answer it there." if unsaved else
                    "Fusion hasn't quit yet: it's probably showing a question (such as saving a design). Answer it there.")
                asked = True
            return not running
        if not _wait(system, gone, 180, 1):
            return {"ok": False, "error": "Fusion didn't quit (is a dialog open in Fusion?). Nothing was relaunched."}
    say("Starting Fusion…")
    return _start(system, timeout, say)


def _print(result: dict[str, Any]) -> None:
    if result.get("error"):
        print(result["error"], file=sys.stderr)
    if "fusion_running" in result:
        if not result["fusion_running"]:
            print("Fusion isn't running.")
            return
        version = result.get("fusion_version")
        print(f"Fusion{' ' + version if version else ''} is running."
              + ("" if result.get("helper") else " The FusionToolkitDev helper isn't."))
        for entry in result.get("addins") or []:
            state = "running" if entry["running"] else "stopped"
            where = "built into Fusion" if entry.get("internal") else entry["folder"]
            startup = "  (starts with Fusion)" if entry.get("run_on_startup") else ""
            print(f"  {entry['name']:<28} {state:<8} {where}{startup}")
        if result.get("hidden_addins"):
            print(f"  … and {result['hidden_addins']} more stopped add-ins (fusion-dev status --all)")
        for key, up in (result.get("bridges") or {}).items():
            print(f"  {ADDINS[key][0]} bridge (port {ADDINS[key][1]}): {'answering' if up else 'not answering'}")
        if result.get("unsaved"):
            print("  Unsaved designs: " + ", ".join(result["unsaved"]))
    for entry in result.get("results") or []:
        if entry.get("ok"):
            count = entry["modules_reloaded"]
            print(f"Reloaded {entry['addin']} ({count} module{'' if count == 1 else 's'} re-imported).")
        else:
            print(f"{entry['addin']}: {entry.get('error')}", file=sys.stderr)


def main(argv: list[str] | None = None, system: System | None = None) -> int:
    ap = argparse.ArgumentParser(prog="fusion-dev", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--json", action="store_true", help="print the result as JSON")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("status", help="show Fusion, the add-ins and unsaved designs")
    p.add_argument("--all", action="store_true", help="list every add-in Fusion knows, not just running ones")
    p = sub.add_parser("reload", help="restart add-ins with their current code")
    p.add_argument("addins", nargs="*", metavar="ADDIN",
                   help="add-in name or folder, or parts / kicad / all (default: all = this repo's add-ins)")
    p.add_argument("--package", action="append", default=[], metavar="NAME",
                   help="also re-import this package the add-in loads from outside its folder (repeatable)")
    p.add_argument("--timeout", type=float, default=300, help="seconds to wait for Fusion to start")
    p = sub.add_parser("relaunch", help="quit and reopen Fusion")
    p.add_argument("--force", action="store_true", help="quit even with unsaved designs (Fusion asks to save)")
    p.add_argument("--timeout", type=float, default=300, help="seconds to wait for Fusion to start")
    args = ap.parse_args(argv)
    system = system or System()
    say = (lambda msg: print(msg, file=sys.stderr)) if args.json else print
    if args.cmd == "status":
        result = status(system, args.all)
    elif args.cmd == "reload":
        result = reload(system, args.addins, args.package, args.timeout, say)
    else:
        result = relaunch(system, args.force, args.timeout, say)
    if args.json:
        print(json.dumps(result, indent=2, default=str))
    else:
        _print(result)
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
