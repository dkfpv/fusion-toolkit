"""Command-line interface for KiCad <-> Fusion sync (`kicad-fusion-sync`)."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from .core import (
    call_fusion_bridge,
    diff_fusion_to_kicad,
    find_kicad_cli,
    import_and_link_kicad_pcb,
    link_fusion_pcb,
    push_fusion_to_kicad,
    rollback_kicad_pcb,
    update_from_kicad,
)


def _print_result(data: Any, as_json: bool = False) -> None:
    if as_json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return
    if isinstance(data, dict):
        for k, v in data.items():
            if isinstance(v, (dict, list)):
                print(f"{k}: {json.dumps(v, indent=2, ensure_ascii=False)}")
            else:
                print(f"{k}: {v}")
    else:
        print(data)


def cmd_status(args: argparse.Namespace) -> int:
    try:
        kcli = find_kicad_cli()
    except Exception:
        kcli = None
    bridge = call_fusion_bridge("status", timeout=5.0)
    res = {
        "ok": bool(kcli is not None and bridge.get("connected") and bridge.get("ok")),
        "kicad_cli": str(kcli) if kcli else None,
        "kicad_cli_installed": kcli is not None,
        "fusion_bridge": bridge,
    }
    _print_result(res, args.json)
    return 0 if res["ok"] else 1


def cmd_import(args: argparse.Namespace) -> int:
    try:
        extra = {}
        for k in ("include_silkscreen", "include_pads", "include_soldermask", "include_tracks", "include_zones"):
            if getattr(args, k, False):
                extra[k] = True
        res = import_and_link_kicad_pcb(
            pcb_file=args.pcb,
            create_sketch=not args.no_sketch,
            force_export=args.force,
            no_open=args.no_open,
            **extra,
        )
    except Exception as exc:
        res = {"ok": False, "error": str(exc)}
    _print_result(res, args.json)
    return 0 if res.get("ok") else 1


def cmd_link(args: argparse.Namespace) -> int:
    try:
        res = link_fusion_pcb(
            pcb_file=args.pcb,
            reset_baseline_from_kicad=not args.keep_fusion_baseline,
        )
    except Exception as exc:
        res = {"ok": False, "error": str(exc)}
    _print_result(res, args.json)
    return 0 if res.get("ok") else 1


def cmd_diff(args: argparse.Namespace) -> int:
    try:
        res = diff_fusion_to_kicad(
            pcb_file=args.pcb,
            pos_tol_mm=args.pos_tol,
            rot_tol_deg=args.rot_tol,
            outline_tol_mm=args.outline_tol,
        )
    except Exception as exc:
        res = {"ok": False, "error": str(exc)}
    _print_result(res, args.json)
    return 0 if res.get("ok") else 1


def cmd_push(args: argparse.Namespace) -> int:
    try:
        res = push_fusion_to_kicad(
            pcb_file=args.pcb,
            include_outline=not args.no_outline,
            include_components=not args.no_components,
            dry_run=args.dry_run,
            pos_tol_mm=args.pos_tol,
            rot_tol_deg=args.rot_tol,
            outline_tol_mm=args.outline_tol,
            refs=args.ref,
            resolution=args.resolve,
        )
    except Exception as exc:
        res = {"ok": False, "error": str(exc)}
    _print_result(res, args.json)
    return 0 if res.get("ok") else 1


def cmd_rollback(args: argparse.Namespace) -> int:
    try:
        res = rollback_kicad_pcb(
            pcb_file=args.pcb,
            snapshot_id=args.snapshot,
            list_only=args.list,
        )
    except Exception as exc:
        res = {"ok": False, "error": str(exc)}
    _print_result(res, args.json)
    return 0 if res.get("ok") else 1


def cmd_update(args):
    try:
        extra = {}
        for k in ("include_silkscreen", "include_pads", "include_soldermask", "include_tracks", "include_zones"):
            if getattr(args, k, False):
                extra[k] = True
        res = update_from_kicad(args.pcb, dry_run=args.dry_run, refs=args.ref,
                                resolution=args.resolve, replace_geometry=args.replace_geometry,
                                **extra)
    except Exception as exc:
        res = {"ok": False, "error": str(exc)}
    _print_result(res, args.json)
    return 0 if res.get("ok") else 1


def cmd_watch(args):
    import time
    from pathlib import Path
    from .core import resolve_pcb_path, sha256_file
    pcb = resolve_pcb_path(args.pcb)
    previous = None
    try:
        while True:
            try:
                current = sha256_file(pcb)
                # Wait for a stable save before comparing; atomic replacement saves work too.
                if current != previous:
                    time.sleep(.5)
                    if current != sha256_file(pcb): continue
                    res = diff_fusion_to_kicad(pcb)
                    _print_result(res, args.json)
                    previous = current
            except (OSError, ValueError, RuntimeError) as exc:
                _print_result({"ok": False, "error": str(exc)}, args.json)
            time.sleep(max(.5, args.interval))
    except KeyboardInterrupt:
        return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="kicad-fusion-sync",
        description=(
            "Keep a KiCad 10+ board and its Autodesk Fusion 3D assembly in sync (macOS).\n"
            "Works with any .kicad_pcb file, including new boards without an outline yet."
        ),
    )
    p.add_argument("--json", action="store_true", help="Emit JSON output")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp_status = sub.add_parser("status", help="Check KiCad 10 CLI and Fusion 360 Add-In connection status")
    sp_status.set_defaults(func=cmd_status)

    sp_import = sub.add_parser(
        "import",
        help="One-step: Export STEP + Edge.Cuts from ANY .kicad_pcb, import into Fusion 360, and link all footprints",
    )
    sp_import.add_argument("pcb", help="Path to any .kicad_pcb file (or its parent directory)")
    sp_import.add_argument("--no-sketch", action="store_true", help="Do not create the 2D PCB_<Board>_Interface sketch")
    sp_import.add_argument("--no-open", action="store_true", help="Export artifacts only, without contacting Fusion")
    sp_import.add_argument("--force", action="store_true", help="Force re-export of STEP/DXF from KiCad")
    sp_import.add_argument("--include-silkscreen", action="store_true", help="Export 3D silkscreen graphics into the STEP model")
    sp_import.add_argument("--include-pads", action="store_true", help="Export 3D copper pads into the STEP model")
    sp_import.add_argument("--include-soldermask", action="store_true", help="Export 3D soldermask surface into the STEP model")
    sp_import.add_argument("--include-tracks", action="store_true", help="Export 3D copper tracks and vias into the STEP model")
    sp_import.add_argument("--include-zones", action="store_true", help="Export 3D copper zones into the STEP model")
    sp_import.set_defaults(func=cmd_import)

    sp_link = sub.add_parser(
        "link",
        help="Bind the active Fusion 360 assembly to a .kicad_pcb file and stamp Ref/UUID attributes",
    )
    sp_link.add_argument("pcb", nargs="?", default=None, help="Path to .kicad_pcb file (auto-detected from active Fusion tab if omitted)")
    sp_link.add_argument("--keep-fusion-baseline", action="store_true", help="Use current Fusion positions as baseline instead of KiCad")
    sp_link.set_defaults(func=cmd_link)

    sp_diff = sub.add_parser(
        "diff",
        help="Compare live Fusion 360 PCB assembly against .kicad_pcb (outline + component placement diff)",
    )
    sp_diff.add_argument("pcb", nargs="?", default=None, help="Path to .kicad_pcb file (auto-detected from active Fusion tab if omitted)")
    sp_diff.add_argument("--pos-tol", type=float, default=0.02, help="Position change threshold in mm (default: 0.02)")
    sp_diff.add_argument("--rot-tol", type=float, default=0.2, help="Rotation change threshold in degrees (default: 0.2)")
    sp_diff.add_argument("--outline-tol", type=float, default=0.02, help="Outline bbox change threshold in mm (default: 0.02)")
    sp_diff.set_defaults(func=cmd_diff)

    sp_push = sub.add_parser(
        "push",
        help="Push outline and/or component placement changes from Fusion 360 to .kicad_pcb (with snapshot backup)",
    )
    sp_push.add_argument("pcb", nargs="?", default=None, help="Path to .kicad_pcb file (auto-detected from active Fusion tab if omitted)")
    sp_push.add_argument("--no-outline", action="store_true", help="Do not push Edge.Cuts outline changes")
    sp_push.add_argument("--no-components", action="store_true", help="Do not push component / mounting hole placement changes")
    sp_push.add_argument("--dry-run", action="store_true", help="Preview changes without modifying .kicad_pcb")
    sp_push.add_argument("--pos-tol", type=float, default=0.02, help="Position change threshold in mm (default: 0.02)")
    sp_push.add_argument("--rot-tol", type=float, default=0.2, help="Rotation change threshold in degrees (default: 0.2)")
    sp_push.add_argument("--outline-tol", type=float, default=0.02, help="Outline bbox change threshold in mm (default: 0.02)")
    sp_push.add_argument("--ref", action="append", help="Send only this reference; repeat for multiple components")
    sp_push.add_argument("--resolve", choices=["fusion"], help="Explicitly keep Fusion values for selected conflicts")
    sp_push.set_defaults(func=cmd_push)

    sp_update = sub.add_parser("update", help="Receive saved KiCad changes into the linked Fusion assembly")
    sp_update.add_argument("pcb", nargs="?", default=None)
    sp_update.add_argument("--dry-run", action="store_true")
    sp_update.add_argument("--ref", action="append", help="Receive only this reference; repeat as needed")
    sp_update.add_argument("--resolve", choices=["kicad"], help="Explicitly keep KiCad values for selected conflicts")
    sp_update.add_argument("--replace-geometry", action="store_true", help="Rebuild changed geometry; retains old assembly hidden; external references need review")
    sp_update.add_argument("--include-silkscreen", action="store_true", help="Include 3D silkscreen when rebuilding geometry")
    sp_update.add_argument("--include-pads", action="store_true", help="Include 3D copper pads when rebuilding geometry")
    sp_update.add_argument("--include-soldermask", action="store_true", help="Include 3D soldermask when rebuilding geometry")
    sp_update.add_argument("--include-tracks", action="store_true", help="Include 3D copper tracks/vias when rebuilding geometry")
    sp_update.add_argument("--include-zones", action="store_true", help="Include 3D copper zones when rebuilding geometry")
    sp_update.set_defaults(func=cmd_update)

    sp_watch = sub.add_parser("watch", help="Report saved PCB changes while running; never applies changes")
    sp_watch.add_argument("pcb")
    sp_watch.add_argument("--interval", type=float, default=2.0)
    sp_watch.set_defaults(func=cmd_watch)

    sp_rollback = sub.add_parser(
        "rollback",
        help="Restore .kicad_pcb from the latest (or specified) pre-push snapshot in <pcb_dir>/.fusion-sync/snapshots/",
    )
    sp_rollback.add_argument("pcb", nargs="?", default=None, help="Path to .kicad_pcb file (auto-detected from active Fusion tab if omitted)")
    sp_rollback.add_argument("--snapshot", default=None, help="Specific snapshot file path to restore")
    sp_rollback.add_argument("--list", action="store_true", help="List available snapshots without restoring")
    sp_rollback.set_defaults(func=cmd_rollback)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
