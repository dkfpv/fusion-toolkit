"""`fusion-parts`: manage the local parts library from a terminal (or from an AI assistant)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import __version__, bridge, browser, config, step_info
from .catalog import Library


def _out(data: Any, as_json: bool) -> None:
    if as_json:
        print(json.dumps(data, indent=2, ensure_ascii=False, default=str))
    elif isinstance(data, dict) and "parts" in data:
        for p in data["parts"]:
            size = " x ".join(f"{v:g}" for v in p["size_mm"]) + " mm" if p.get("size_mm") else ""
            print(f"{p.get('id', ''):<22} {p.get('name', '')[:40]:<40} {p.get('category', ''):<14} {p.get('mpn', '') or ''} {size}")
        print(f"{len(data['parts'])} part(s) in {data.get('library', '')}")
    elif isinstance(data, dict):
        for k, v in data.items():
            print(f"{k}: {json.dumps(v, ensure_ascii=False, default=str) if isinstance(v, (dict, list)) else v}")
    else:
        print(data)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="fusion-parts", description="Local 3D parts library for Autodesk Fusion.")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    ap.add_argument("--library", help="library folder (default: the shared library from settings)")
    ap.add_argument("--project", help="use the library linked to this Fusion project (see 'projects')")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("add", help="download/import a part: C2040, a GrabCAD/TraceParts/file link, a path or 'latest'")
    a.add_argument("source")
    a.add_argument("--name")
    a.add_argument("--category")
    a.add_argument("--id", dest="part_id")
    a.add_argument("--tag", action="append", dest="tags")
    a.add_argument("--allow-duplicate", action="store_true")
    a.add_argument("--insert", action="store_true", help="also insert into the active Fusion design")
    a.add_argument("--cloud", action="store_true", help="also save to the Fusion cloud project")

    ls = sub.add_parser("list", help="list or search parts")
    ls.add_argument("query", nargs="*")
    ls.add_argument("--category")

    for name, text in (("show", "show one part"), ("insert", "insert into the active Fusion design"),
                       ("open", "open as a new Fusion design"), ("cloud", "save to the Fusion cloud project"),
                       ("remove", "move a part to the library trash")):
        sub.add_parser(name, help=text).add_argument("id")

    e = sub.add_parser("edit", help="change metadata; name/category changes move the folder")
    e.add_argument("id")
    for f in ("name", "category", "manufacturer", "mpn", "package", "description", "supplier", "datasheet"):
        e.add_argument("--" + f)
    e.add_argument("--tags", help="comma-separated")

    sub.add_parser("login", help="sign in to a download site once").add_argument("portal", choices=sorted(browser.PORTALS))
    sub.add_parser("inspect", help="size and names of a STEP/STL file").add_argument("file")
    sub.add_parser("reindex", help="measure every model again and rewrite index.csv")
    s = sub.add_parser("settings", help="show or change settings")
    s.add_argument("--library-path")
    s.add_argument("--cloud-project", help="existing Fusion project for 'cloud'; \"\" = the active design's project")
    s.add_argument("--browser-mode", choices=["auto", "manual"])
    sub.add_parser("status", help="check the library and the Fusion add-in")
    sub.add_parser("projects", help="Fusion projects linked to a library on this computer")
    bom = sub.add_parser("bom", help="bill of materials of the active Fusion design, with where each part came from")
    bom.add_argument("--out", help="write it as CSV to this file (default: print a table)")

    args = ap.parse_args(argv)
    if args.project and args.library:
        ap.error("use either --project or --library")
    if args.project:
        linked = config.project_by_name(args.project)
        if not linked:
            names = ", ".join(sorted(e["name"] for e in (config.load().get("project_libraries") or {}).values())) or "none"
            print(f"No library is linked to the Fusion project '{args.project}' on this computer (linked: {names}). "
                  "Open a design from that project and pick its library in the Parts Library panel.", file=sys.stderr)
            return 2
        args.library = linked["path"]
    lib = Library(args.library)
    try:
        if args.cmd == "add":
            part = lib.add(args.source, name=args.name, category=args.category, part_id=args.part_id, tags=args.tags,
                           allow_duplicate=args.allow_duplicate,
                           on_progress=lambda m: print(m, file=sys.stderr))
            result: dict[str, Any] = {"ok": True, "part": part}
            if not part.get("preview_path"):
                try:  # needs the add-in (Fusion tessellates the model); fine without it
                    bridge.call("preview", {"id": part["id"], "library": str(lib.root)})
                except Exception:
                    pass
            if args.cloud:
                result["cloud"] = bridge.call("cloud", {"id": part["id"], "library": str(lib.root)})
            if args.insert:
                result["insert"] = bridge.call("insert", {"id": part["id"], "library": str(lib.root)})
        elif args.cmd == "list":
            result = {"ok": True, "library": str(lib.root), "parts": lib.parts(" ".join(args.query) or None, args.category)}
        elif args.cmd == "show":
            result = {"ok": True, "part": lib.get(args.id)}
        elif args.cmd in ("insert", "open", "cloud"):
            lib.get(args.id)  # fail early with a clear message
            result = bridge.call(args.cmd, {"id": args.id, "library": str(lib.root)})
        elif args.cmd == "remove":
            result = lib.remove(args.id)
        elif args.cmd == "edit":
            fields = {k: getattr(args, k) for k in ("name", "category", "manufacturer", "mpn", "package",
                                                     "description", "supplier", "datasheet")}
            if args.tags is not None:
                fields["tags"] = [t.strip() for t in args.tags.split(",") if t.strip()]
            result = {"ok": True, "part": lib.update(args.id, **fields)}
        elif args.cmd == "login":
            result = browser.open_login(args.portal)
        elif args.cmd == "inspect":
            result = dict(step_info.inspect(args.file), sha256=step_info.sha256_file(args.file))
        elif args.cmd == "reindex":
            result = {"ok": True, "remeasured": lib.remeasure(), "index": str(lib.write_index())}
        elif args.cmd == "bom":
            from .service import bom_csv
            result = bridge.call("bom", {"format": "rows"})
            if result.get("ok") and args.out:
                Path(args.out).expanduser().write_text(bom_csv(result["rows"]), encoding="utf-8")
                result = {"ok": True, "design": result.get("design"), "lines": len(result["rows"]),
                          "path": str(Path(args.out).expanduser())}
            elif result.get("ok") and not args.json:
                print(f"BOM of {result.get('design')}:")
                for r in result["rows"]:
                    source = r.get("supplier_url") or r.get("source") or ("" if r.get("from_library") else "unknown source")
                    print(f"{r['quantity']:>4} x {str(r.get('name') or r.get('component'))[:36]:<36} "
                          f"{str(r.get('mpn') or '')[:20]:<20} {str(r.get('supplier') or '')[:12]:<12} {source}")
                return 0
        elif args.cmd == "projects":
            links = config.load().get("project_libraries") or {}
            result = {"ok": True, "shared_library": str(Library().root),
                      "projects": [dict(entry, id=pid, library_name=Library(entry["path"]).name)
                                   for pid, entry in sorted(links.items(), key=lambda kv: kv[1].get("name", ""))]}
        elif args.cmd == "settings":
            updates = {k: v for k, v in (("library_path", args.library_path), ("cloud_project", args.cloud_project),
                                         ("browser_mode", args.browser_mode)) if v or (k == "cloud_project" and v == "")}
            result = {"ok": True, "settings": config.save(updates) if updates else config.load(),
                      "config_file": str(config.CONFIG_FILE)}
        else:
            fusion = bridge.call("status", timeout=5)
            result = {"ok": True, "library": str(lib.root), "part_count": len(lib.parts()),
                      "fusion_addin": "running" if fusion.get("ok") else fusion.get("error"),
                      "download_browser": browser.find_chrome() or "not found (manual mode will be used)"}
    except (KeyError, ValueError, FileNotFoundError, RuntimeError, TimeoutError, OSError) as exc:
        result = {"ok": False, "error": str(exc).strip("'\"")}
    _out(result, args.json)
    return 0 if result.get("ok", True) else 1


if __name__ == "__main__":
    sys.exit(main())
