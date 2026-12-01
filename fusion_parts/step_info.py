"""Quick, dependency-free facts about a STEP or STL file: size (bounding box) and names."""
from __future__ import annotations

import hashlib
import re
import struct
from pathlib import Path
from typing import Any

_NUM = r"([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)"
_POINT = re.compile(r"#(\d+)\s*=\s*CARTESIAN_POINT\s*\(\s*'[^']*'\s*,\s*\(\s*" + _NUM + r"\s*,\s*" + _NUM + r"\s*,\s*" + _NUM + r"\s*\)\s*\)")
_VERTEX = re.compile(r"VERTEX_POINT\s*\(\s*'[^']*'\s*,\s*#(\d+)\s*\)")
_DIRECTION = re.compile(r"#(\d+)\s*=\s*DIRECTION\s*\(\s*'[^']*'\s*,\s*\(\s*" + _NUM + r"\s*,\s*" + _NUM + r"\s*,\s*" + _NUM + r"\s*\)\s*\)")
_PLACEMENT = re.compile(r"#(\d+)\s*=\s*AXIS2_PLACEMENT_3D\s*\(\s*'[^']*'\s*,\s*#(\d+)\s*,\s*#(\d+)")
_CIRCLE = re.compile(r"#(\d+)\s*=\s*CIRCLE\s*\(\s*'[^']*'\s*,\s*#(\d+)\s*,\s*" + _NUM + r"\s*\)")
_EDGE = re.compile(r"EDGE_CURVE\s*\(\s*'[^']*'\s*,\s*#(\d+)\s*,\s*#(\d+)\s*,\s*#(\d+)")
MAX_PARSE_BYTES = 200 * 1024 * 1024


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _box(points: list[tuple[float, float, float]]) -> list[float] | None:
    if not points:
        return None
    return [round(max(p[i] for p in points) - min(p[i] for p in points), 3) for i in range(3)]


def inspect(path: str | Path) -> dict[str, Any]:
    """Return {'format', 'size_mm': [x, y, z], ...}. The STEP size uses vertex points plus the extent of
    circular edges, a close approximation of the model's bounding box (good enough for sorting and
    sanity checks; free-form curves can still poke out a little)."""
    p = Path(path)
    if p.stat().st_size > MAX_PARSE_BYTES:
        return {"format": p.suffix.lstrip(".").upper(), "size_mm": None, "note": "file too large to inspect"}
    ext = p.suffix.lower()
    if ext in (".step", ".stp"):
        return _step(p)
    if ext == ".stl":
        return _stl(p)
    raise ValueError(f"Cannot inspect {ext} files")


def _step(p: Path) -> dict[str, Any]:
    text = p.read_text(encoding="utf-8", errors="replace")
    if "ISO-10303-21" not in text[:2048]:
        raise ValueError("Not a STEP file")
    scale = 1.0
    if re.search(r"CONVERSION_BASED_UNIT\s*\(\s*'INCH'", text, re.I):
        scale = 25.4
    elif re.search(r"SI_UNIT\s*\(\s*\$\s*,\s*\.METRE\.\s*\)", text) and not re.search(r"\.MILLI\.\s*,\s*\.METRE\.", text):
        scale = 1000.0
    vertex_ids = set(_VERTEX.findall(text))
    pts, every = [], []
    by_id: dict[str, tuple[float, float, float]] = {}
    for m in _POINT.finditer(text):
        xyz = tuple(float(m.group(i)) * scale for i in (2, 3, 4))
        if all(abs(v) < 1e5 for v in xyz):
            by_id[m.group(1)] = xyz
            every.append(xyz)
            if m.group(1) in vertex_ids:
                pts.append(xyz)
    if pts:
        pts += _circle_extents(text, by_id, scale)
    products = []
    for m in re.finditer(r"PRODUCT\s*\(\s*'([^']*)'\s*,\s*'([^']*)'", text):
        label = (m.group(2) or m.group(1)).strip()
        if label and label not in products:
            products.append(label)
    origin = re.search(r"FILE_NAME\s*\((?:[^']*'[^']*'){5}[^']*'([^']*)'", text)
    return {
        "format": "STEP",
        "size_mm": _box(pts or every),
        "products": products[:20],
        "bodies": len(re.findall(r"MANIFOLD_SOLID_BREP\s*\(", text)),
        "originating_system": origin.group(1) if origin else None,
    }


def _circle_extents(text: str, points: dict[str, tuple[float, float, float]], scale: float) -> list[tuple[float, float, float]]:
    """Round parts have few vertices (one per circular edge), so add the extent of every full circle
    (an edge that starts and ends on the same vertex; an arc's ends are vertices already). Along
    world axis i a circle reaches r * sqrt(1 - n_i^2) from its centre, n being its normal."""
    closed = {m.group(3) for m in _EDGE.finditer(text) if m.group(1) == m.group(2)}
    directions = {m.group(1): tuple(float(m.group(i)) for i in (2, 3, 4)) for m in _DIRECTION.finditer(text)}
    placements = {m.group(1): (m.group(2), m.group(3)) for m in _PLACEMENT.finditer(text)}
    out: list[tuple[float, float, float]] = []
    for m in _CIRCLE.finditer(text):
        if m.group(1) not in closed:
            continue
        placement = placements.get(m.group(2))
        centre = points.get(placement[0]) if placement else None
        normal = directions.get(placement[1]) if placement else None
        if not centre or not normal:
            continue
        length = sum(v * v for v in normal) ** 0.5 or 1.0
        r = abs(float(m.group(3))) * scale
        reach = [r * max(0.0, 1 - (v / length) ** 2) ** 0.5 for v in normal]
        out.append(tuple(c - d for c, d in zip(centre, reach)))
        out.append(tuple(c + d for c, d in zip(centre, reach)))
    return out


def _stl(p: Path) -> dict[str, Any]:
    data = p.read_bytes()
    pts: list[tuple[float, float, float]] = []
    if len(data) >= 84 and 84 + struct.unpack("<I", data[80:84])[0] * 50 == len(data):
        count = struct.unpack("<I", data[80:84])[0]
        for i in range(count):
            v = struct.unpack_from("<12f", data, 84 + i * 50)
            pts.extend((v[3:6], v[6:9], v[9:12]))
        triangles = count
    else:
        text = data.decode("utf-8", errors="replace")
        pts = [tuple(float(x) for x in m.groups()) for m in re.finditer(r"vertex\s+" + _NUM + r"\s+" + _NUM + r"\s+" + _NUM, text)]
        triangles = len(pts) // 3
    return {"format": "STL", "size_mm": _box(pts), "triangles": triangles}
