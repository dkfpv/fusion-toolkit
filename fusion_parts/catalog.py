"""The parts library on disk: one folder per part with its 3D model and a part.json.

    <library>/
      connectors/
        USB-C Receptacle/
          USB-C_Receptacle.step     <- the model Fusion inserts
          part.json                 <- name, MPN, supplier, size, source, ...
          files/                    <- datasheets and alternative formats from the download
      index.csv                     <- regenerated list of every part (open it in a spreadsheet)

Everything is plain files, so the library can live in Dropbox/iCloud/git and be organised by hand.
"""
from __future__ import annotations

import csv
import json
import re
import shutil
import tempfile
import zipfile
from struct import error as struct_error
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from . import config, preview, sources, step_info

MODEL_PRIORITY = {".step": 0, ".stp": 0, ".f3d": 1, ".iges": 2, ".igs": 2, ".sat": 3, ".smt": 3, ".stl": 4,
                  ".obj": 5, ".3mf": 5, ".f3z": 6}
EXTRA_EXTS = {".pdf", ".png", ".jpg", ".jpeg", ".txt", ".md"} | set(MODEL_PRIORITY)
MAX_ARCHIVE_BYTES = 1024 ** 3
INDEX_FIELDS = ("id", "name", "category", "manufacturer", "mpn", "package", "supplier", "size_mm", "model", "source", "folder")


def slug(text: str, keep_spaces: bool = False) -> str:
    pattern = r"[^A-Za-z0-9 ._+-]+" if keep_spaces else r"[^A-Za-z0-9._+-]+"
    out = re.sub(pattern, "_" if not keep_spaces else " ", text).strip(" _.")
    return re.sub(r"\s{2,}", " ", out)[:80]


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _write_json(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def safe_extract(archive: Path, dest: Path) -> Path:
    """Extract a ZIP, refusing absolute paths, '..' and archives that expand beyond 1 GB."""
    with zipfile.ZipFile(archive) as zf:
        total = 0
        for info in zf.infolist():
            name = info.filename
            if name.startswith(("/", "\\")) or ".." in Path(name).parts or ":" in name:
                raise ValueError(f"Unsafe path in archive: {name}")
            total += info.file_size
            if total > MAX_ARCHIVE_BYTES:
                raise ValueError("Archive expands beyond 1 GB; extract it yourself and add the model file.")
        zf.extractall(dest)
    for nested in list(dest.rglob("*.zip")):  # TraceParts often nests one more ZIP
        if nested.stat().st_size < MAX_ARCHIVE_BYTES:
            target = nested.with_suffix("")
            target.mkdir(exist_ok=True)
            try:
                safe_extract(nested, target)
            except (ValueError, zipfile.BadZipFile):
                pass
    return dest


def _usable(f: Path) -> bool:
    return f.is_file() and not f.name.startswith((".", "._")) and "__MACOSX" not in f.parts


def find_models(folder: Path) -> list[Path]:
    models = [f for f in folder.rglob("*") if _usable(f) and f.suffix.lower() in MODEL_PRIORITY]
    return sorted(models, key=lambda f: (MODEL_PRIORITY[f.suffix.lower()], -f.stat().st_size))


class Library:
    def __init__(self, root: str | Path | None = None):
        self.root = config.library_root(root)

    # ---------- reading ----------
    def parts(self, query: str | None = None, category: str | None = None) -> list[dict[str, Any]]:
        out = []
        if not self.root.is_dir():
            return out
        words = (query or "").lower().split()
        for pj in sorted(self.root.rglob("part.json")):
            if any(p.startswith(".") for p in pj.relative_to(self.root).parts):
                continue
            try:
                part = json.loads(pj.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            part["folder"] = str(pj.parent)
            model = pj.parent / str(part.get("model") or "")
            part["model_path"] = str(model) if part.get("model") and model.is_file() else None
            thumb = pj.parent / preview.PREVIEW_NAME
            part["preview_path"] = str(thumb) if thumb.is_file() else None
            if category and str(part.get("category", "")).lower() != category.lower():
                continue
            hay = " ".join(str(part.get(k, "")) for k in
                           ("id", "name", "category", "manufacturer", "mpn", "package", "supplier", "description", "tags")).lower()
            if all(w in hay for w in words):
                out.append(part)
        return out

    def get(self, part_id: str) -> dict[str, Any]:
        wanted = part_id.strip().lower()
        matches = [p for p in self.parts() if str(p.get("id", "")).lower() == wanted]
        if not matches:
            matches = [p for p in self.parts() if str(p.get("name", "")).lower() == wanted]
        if not matches:
            raise KeyError(f"No part '{part_id}' in {self.root}")
        return matches[0]

    @property
    def name(self) -> str:
        """Display name from library.json (shared by everyone using the folder), else the folder name."""
        try:
            return str(json.loads((self.root / "library.json").read_text(encoding="utf-8")).get("name") or self.root.name)
        except (OSError, ValueError):
            return self.root.name

    def init(self, name: str | None = None) -> "Library":
        """Create the folder and its library.json (kept if it exists)."""
        self.root.mkdir(parents=True, exist_ok=True)
        marker = self.root / "library.json"
        if not marker.exists():
            _write_json(marker, {"name": name or self.root.name, "format": 1})
        return self

    def categories(self) -> list[str]:
        found = {str(p.get("category")) for p in self.parts() if p.get("category")}
        return sorted(found | set(config.CATEGORIES))

    # ---------- writing ----------
    def add_file(self, path: Path, *, name: str | None = None, category: str | None = None,
                 part_id: str | None = None, meta: dict[str, Any] | None = None,
                 source: str | None = None, allow_duplicate: bool = False) -> dict[str, Any]:
        """Add a model file, ZIP or folder to the library and return the stored part record."""
        meta = dict(meta or {})
        path = Path(path)
        with tempfile.TemporaryDirectory(prefix="fusion-parts-") as tmp:
            if path.is_dir():
                search = path
            elif path.suffix.lower() == ".zip":
                search = safe_extract(path, Path(tmp) / "x")
            else:
                search = None
            models = find_models(search) if search else ([path] if path.suffix.lower() in MODEL_PRIORITY else [])
            if not models:
                raise ValueError(f"No 3D model (STEP, IGES, F3D, STL, ...) found in {path.name}")
            primary = models[0]
            digest = step_info.sha256_file(primary)
            if not allow_duplicate:
                for existing in self.parts():
                    if existing.get("model_sha256") == digest:
                        return dict(existing, duplicate=True)

            category = slug(category or meta.get("category") or "uncategorized").lower() or "uncategorized"
            name = (name or meta.get("name") or primary.stem.replace("_", " ")).strip()
            part_id = (part_id or meta.get("id") or meta.get("lcsc") or slug(name).upper()).strip()
            if any(str(p.get("id", "")).lower() == part_id.lower() for p in self.parts()):
                part_id = f"{part_id}-{digest[:6].upper()}"
            folder = self.root / category / (slug(name, keep_spaces=True) or part_id)
            n = 2
            while folder.exists():
                folder = folder.with_name(f"{folder.name.rsplit(' (', 1)[0]} ({n})")
                n += 1
            folder.mkdir(parents=True)
            model = folder / f"{slug(name) or part_id}{primary.suffix.lower()}"
            shutil.copy2(primary, model)
            extras = []
            if search:
                for f in search.rglob("*"):
                    if _usable(f) and f != primary and f.suffix.lower() in EXTRA_EXTS:
                        (folder / "files").mkdir(exist_ok=True)
                        target = folder / "files" / f.name
                        if not target.exists():
                            shutil.copy2(f, target)
                            extras.append(target.name)

        info = {}
        try:
            info = step_info.inspect(model)
        except (OSError, ValueError):
            pass
        if model.suffix.lower() == ".stl":  # STEP previews need Fusion to tessellate; STL is triangles already
            try:
                (folder / preview.PREVIEW_NAME).write_bytes(preview.render(preview.stl_mesh(model)))
            except (OSError, ValueError, struct_error):
                pass
        record = {
            "id": part_id,
            "name": name,
            "category": category,
            "manufacturer": meta.get("manufacturer", ""),
            "mpn": meta.get("mpn", ""),
            "package": meta.get("package", ""),
            "description": meta.get("description", ""),
            "supplier": meta.get("supplier", ""),
            "supplier_url": meta.get("supplier_url", ""),
            "datasheet": meta.get("datasheet", ""),
            "tags": list(meta.get("tags") or []),
            "source": source or str(path),
            "model": model.name,
            "model_sha256": digest,
            "size_mm": info.get("size_mm"),
            "files": extras,
            "added_at": _now(),
        }
        for key in ("lcsc", "easyeda_model_uuid"):
            if meta.get(key):
                record[key] = meta[key]
        _write_json(folder / "part.json", record)
        self.write_index()
        record["folder"] = str(folder)
        record["model_path"] = str(model)
        return record

    def add(self, source: str, *, name: str | None = None, category: str | None = None,
            part_id: str | None = None, tags: list[str] | None = None,
            on_progress: Callable[[str], None] | None = None, allow_duplicate: bool = False) -> dict[str, Any]:
        """Fetch `source` (part number, link, file or 'latest') and add it to the library."""
        with tempfile.TemporaryDirectory(prefix="fusion-parts-dl-") as tmp:
            fetched = sources.fetch(source, Path(tmp), on_progress)
            meta = dict(fetched.meta)
            if tags:
                meta["tags"] = tags
            return self.add_file(fetched.path, name=name, category=category, part_id=part_id, meta=meta,
                                 source=fetched.origin, allow_duplicate=allow_duplicate)

    def copy_in(self, part: dict[str, Any]) -> dict[str, Any]:
        """Copy a part (with its files) from another library; an identical model already here is returned
        with duplicate=True instead."""
        for existing in self.parts():
            if part.get("model_sha256") and existing.get("model_sha256") == part["model_sha256"]:
                return dict(existing, duplicate=True)
        source = Path(part["folder"])
        record = {k: v for k, v in part.items() if k not in ("folder", "model_path", "duplicate", "library", "shared")}
        if any(str(p.get("id", "")).lower() == str(record.get("id", "")).lower() for p in self.parts()):
            record["id"] = f"{record['id']}-{str(part.get('model_sha256') or '')[:6].upper()}"
        folder = self.root / str(record.get("category") or "uncategorized") / source.name
        n = 2
        while folder.exists():
            folder = folder.with_name(f"{source.name.rsplit(' (', 1)[0]} ({n})")
            n += 1
        shutil.copytree(source, folder)
        _write_json(folder / "part.json", record)
        self.write_index()
        return dict(record, folder=str(folder), model_path=str(folder / str(record.get("model") or "")))

    def update(self, part_id: str, **fields: Any) -> dict[str, Any]:
        """Edit metadata. Changing name or category moves the folder accordingly."""
        part = self.get(part_id)
        folder = Path(part.pop("folder"))
        part.pop("model_path", None)
        allowed = {"name", "category", "manufacturer", "mpn", "package", "description", "supplier",
                   "supplier_url", "datasheet", "tags", "fusion_cloud", "id"}
        part.update({k: v for k, v in fields.items() if k in allowed and v is not None})
        part["category"] = slug(str(part.get("category") or "uncategorized")).lower()
        target = self.root / part["category"] / (slug(str(part["name"]), keep_spaces=True) or part["id"])
        if target != folder:
            if target.exists():
                raise ValueError(f"A part folder already exists at {target}")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(folder), str(target))
            self._prune(folder.parent)
            folder = target
        _write_json(folder / "part.json", part)
        self.write_index()
        return dict(part, folder=str(folder), model_path=str(folder / part["model"]))

    def remove(self, part_id: str) -> dict[str, Any]:
        """Move a part into <library>/.trash (never deleted outright)."""
        part = self.get(part_id)
        folder = Path(part["folder"])
        trash = self.root / ".trash" / f"{folder.name}-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
        trash.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(folder), str(trash))
        self._prune(folder.parent)
        self.write_index()
        return {"ok": True, "id": part["id"], "moved_to": str(trash)}

    def _prune(self, folder: Path) -> None:
        if folder != self.root and folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()

    def remeasure(self) -> list[str]:
        """Measure every part's model again (after a fix to the size estimate); returns the ids changed."""
        changed = []
        for part in self.parts():
            folder = Path(part["folder"])
            try:
                size = step_info.inspect(folder / part["model"]).get("size_mm")
            except (OSError, ValueError):
                continue
            if size and size != part.get("size_mm"):
                stored = json.loads((folder / "part.json").read_text(encoding="utf-8"))
                stored["size_mm"] = size
                _write_json(folder / "part.json", stored)
                changed.append(part["id"])
        if changed:
            self.write_index()
        return changed

    def write_index(self) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.root / "index.csv"
        rows = self.parts()
        tmp = path.with_suffix(".tmp")
        with tmp.open("w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=INDEX_FIELDS, extrasaction="ignore")
            w.writeheader()
            for p in rows:
                row = dict(p)
                row["folder"] = str(Path(p["folder"]).relative_to(self.root))
                if isinstance(row.get("size_mm"), list):
                    row["size_mm"] = " x ".join(f"{v:g}" for v in row["size_mm"])
                w.writerow(row)
        tmp.replace(path)
        return path
