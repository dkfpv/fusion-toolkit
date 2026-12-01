#!/usr/bin/env python3
"""Install (or remove) the fusion-toolkit add-ins and command-line tools.

    python3 install.py              # both add-ins + CLIs
    python3 install.py --only parts # just the Parts Library
    python3 install.py --skills     # also make the optional AI-assistant skills available
    python3 install.py --dev        # also the developer helper: `fusion-dev reload` after editing the add-ins
    python3 install.py --uninstall

The add-ins are linked to this folder, so keep it where it is (re-run after moving it).
Anything already installed under the same name is moved to ~/.fusion-toolkit/previous-installs, never deleted.
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent
TOOLS = {
    "kicad": {"addin": "KiCadFusionSync", "cli": "kicad-fusion-sync", "skill": "kicad-fusion-sync"},
    "parts": {"addin": "FusionPartsLibrary", "cli": "fusion-parts", "skill": "fusion-parts-library"},
}
# Developer helper (opt-in): reload the add-ins from the command line after editing them.
DEV = {"addin": "FusionToolkitDev", "cli": "fusion-dev"}
RETIRED = ("FusionMechSync", "LegacyMechAux")  # earlier add-ins that used the same ports


def fusion_addins_dir(home: Path) -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", home / "AppData/Roaming")) / "Autodesk/Autodesk Fusion 360/API/AddIns"
    return home / "Library/Application Support/Autodesk/Autodesk Fusion 360/API/AddIns"


def plan(home: Path, only: list[str], skills: bool, codex: bool, dev: bool = False) -> list[tuple[Path, Path]]:
    links = []
    if dev:
        links.append((REPO / "addins" / DEV["addin"], fusion_addins_dir(home) / DEV["addin"]))
        links.append((REPO / "bin" / DEV["cli"], home / ".local/bin" / DEV["cli"]))
    for key in only:
        tool = TOOLS[key]
        links.append((REPO / "addins" / tool["addin"], fusion_addins_dir(home) / tool["addin"]))
        links.append((REPO / "bin" / tool["cli"], home / ".local/bin" / tool["cli"]))
        if skills:
            links.append((REPO / "skills" / tool["skill"], home / ".claude/skills" / tool["skill"]))
        if codex:
            links.append((REPO / "skills" / tool["skill"], home / ".codex/skills" / tool["skill"]))
    return links


def _points_here(dest: Path, source: Path) -> bool:
    return dest.is_symlink() and Path(os.path.realpath(dest)) == source.resolve()


def install(home: Path, links: list[tuple[Path, Path]]) -> list[str]:
    notes = []
    for source, dest in links:
        dest.parent.mkdir(parents=True, exist_ok=True)
        if _points_here(dest, source):
            notes.append(f"already linked  {dest}")
            continue
        if dest.exists() or dest.is_symlink():
            # Keep backups out of Fusion's AddIns folder so Fusion doesn't list them as add-ins.
            backup = home / ".fusion-toolkit/previous-installs" / f"{dest.name}-{time.strftime('%Y%m%d-%H%M%S')}"
            backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(dest), str(backup))
            notes.append(f"kept old copy   {backup}")
        try:
            dest.symlink_to(source, target_is_directory=source.is_dir())
            notes.append(f"linked          {dest}")
        except OSError:  # Windows without developer mode: copy instead
            (shutil.copytree if source.is_dir() else shutil.copy2)(source, dest)
            notes.append(f"copied          {dest} (re-run after updating)")
    return notes


def uninstall(links: list[tuple[Path, Path]]) -> list[str]:
    notes = []
    for source, dest in links:
        if _points_here(dest, source):
            dest.unlink()
            notes.append(f"removed         {dest}")
    return notes or ["nothing from this folder was installed"]


def main(argv: list[str] | None = None, home: Path | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", choices=sorted(TOOLS), action="append", help="install just one tool (repeatable)")
    ap.add_argument("--skills", action="store_true", help="link the optional skills into ~/.claude/skills")
    ap.add_argument("--codex", action="store_true", help="link the optional skills into ~/.codex/skills")
    ap.add_argument("--dev", action="store_true", help="also install the developer helper (fusion-dev reload)")
    ap.add_argument("--uninstall", action="store_true")
    args = ap.parse_args(argv)
    home = home or Path.home()
    links = plan(home, args.only or sorted(TOOLS), args.skills or args.uninstall, args.codex or args.uninstall,
                 args.dev or args.uninstall)
    for line in (uninstall(links) if args.uninstall else install(home, links)):
        print(line)
    if args.uninstall:
        print("\nStop the add-ins in Fusion (Utilities → Add-Ins) to finish. Your parts library and PCB snapshots are untouched.")
        return 0
    retired = [n for n in RETIRED if (fusion_addins_dir(home) / n).exists()]
    if retired:
        print(f"\nNote: older add-in(s) {', '.join(retired)} are installed. Stop them and untick 'Run on Startup' in "
              "Fusion's Scripts and Add-Ins, so they don't compete with these.")
    bin_dir = str(home / ".local/bin")
    if bin_dir not in os.environ.get("PATH", "").split(os.pathsep):
        print(f"\nTip: add {bin_dir} to your PATH to use the command-line tools from any terminal.")
    print("\nNext: restart Fusion (or open Utilities → Add-Ins → Scripts and Add-Ins, select each add-in, Run).\n"
          "You'll find 'Parts Library' and the 'KiCad: …' buttons in the Utilities → Add-Ins toolbar.")
    if args.dev:
        print("\nDeveloper helper: after the restart, `fusion-dev reload` restarts the add-ins with your edits "
              "(`fusion-dev relaunch` restarts Fusion).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
