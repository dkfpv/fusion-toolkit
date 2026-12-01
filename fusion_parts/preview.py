"""Small shaded preview images of a part, rendered from its own triangle mesh (standard library only).

The mesh comes from Fusion (a STEP model tessellated in a hidden document) or straight from an STL
file. The view matches Fusion's home view: isometric, Z up, looking from front-right-top.
"""
from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path
from typing import Iterable, Sequence

Vec = tuple[float, float, float]
# One body: flat xyz coordinates, flat triangle indices, RGB colour (0-255).
Mesh = tuple[Sequence[float], Sequence[int], tuple[int, int, int]]

DEFAULT_COLOR = (176, 186, 196)
PREVIEW_NAME = "preview.png"


def _norm(v: Vec) -> Vec:
    n = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2]) or 1.0
    return (v[0] / n, v[1] / n, v[2] / n)


def _cross(a: Vec, b: Vec) -> Vec:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _dot(a: Vec, b: Vec) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


# Camera: looking from (+1, -1, +1) towards the origin with Z up, like Fusion's home view.
_EYE = _norm((1.0, -1.0, 0.85))
_RIGHT = _norm(_cross((0.0, 0.0, 1.0), _EYE))
_UP = _cross(_EYE, _RIGHT)
_LIGHT = _norm((0.45, -0.35, 1.0))


def render(meshes: Iterable[Mesh], size: int = 192, margin: float = 0.08) -> bytes:
    """Rasterise the meshes into an RGBA PNG (transparent background) and return its bytes."""
    tris: list[tuple[Vec, Vec, Vec, tuple[int, int, int]]] = []
    for coords, indices, color in meshes:
        pts = [(coords[i], coords[i + 1], coords[i + 2]) for i in range(0, len(coords) - 2, 3)]
        for i in range(0, len(indices) - 2, 3):
            try:
                tris.append((pts[indices[i]], pts[indices[i + 1]], pts[indices[i + 2]], color))
            except IndexError:
                continue
    if not tris:
        raise ValueError("Nothing to draw: the model has no triangles.")

    def view(p: Vec) -> Vec:  # screen x, screen y (up), depth (towards the eye)
        return (_dot(p, _RIGHT), _dot(p, _UP), _dot(p, _EYE))

    projected = [tuple(view(p) for p in t[:3]) for t in tris]
    xs = [v[0] for tri in projected for v in tri]
    ys = [v[1] for tri in projected for v in tri]
    span = max(max(xs) - min(xs), max(ys) - min(ys)) or 1.0
    scale = size * (1 - 2 * margin) / span
    cx, cy = (max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2

    depth = [[-math.inf] * size for _ in range(size)]
    rgba = bytearray(size * size * 4)
    for (a, b, c, color), tri in zip(tris, projected):
        normal = _norm(_cross((b[0] - a[0], b[1] - a[1], b[2] - a[2]), (c[0] - a[0], c[1] - a[1], c[2] - a[2])))
        if _dot(normal, _EYE) < 0:  # meshes are not always consistently wound: light both sides
            normal = (-normal[0], -normal[1], -normal[2])
        shade = 0.42 + 0.48 * max(0.0, _dot(normal, _LIGHT)) + 0.18 * max(0.0, _dot(normal, _EYE))
        rgb = tuple(min(255, int(ch * shade)) for ch in color)
        (x0, y0, z0), (x1, y1, z1), (x2, y2, z2) = (
            ((v[0] - cx) * scale + size / 2, size / 2 - (v[1] - cy) * scale, v[2]) for v in tri)
        area = (x1 - x0) * (y2 - y0) - (x2 - x0) * (y1 - y0)
        if abs(area) < 1e-9:
            continue
        for py in range(max(0, int(min(y0, y1, y2))), min(size - 1, int(max(y0, y1, y2)) + 1) + 1):
            for px in range(max(0, int(min(x0, x1, x2))), min(size - 1, int(max(x0, x1, x2)) + 1) + 1):
                sx, sy = px + 0.5, py + 0.5
                w0 = ((x1 - sx) * (y2 - sy) - (x2 - sx) * (y1 - sy)) / area
                w1 = ((x2 - sx) * (y0 - sy) - (x0 - sx) * (y2 - sy)) / area
                w2 = 1.0 - w0 - w1
                if w0 < 0 or w1 < 0 or w2 < 0:
                    continue
                z = w0 * z0 + w1 * z1 + w2 * z2
                if z > depth[py][px]:
                    depth[py][px] = z
                    o = (py * size + px) * 4
                    rgba[o:o + 4] = bytes((*rgb, 255))
    return _png(size, size, bytes(rgba))


def _png(width: int, height: int, rgba: bytes) -> bytes:
    rows = b"".join(b"\x00" + rgba[y * width * 4:(y + 1) * width * 4] for y in range(height))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b""))


def stl_mesh(path: str | Path) -> list[Mesh]:
    """Triangles of a binary or ASCII STL file."""
    data = Path(path).read_bytes()
    coords: list[float] = []
    if len(data) >= 84 and 84 + struct.unpack("<I", data[80:84])[0] * 50 == len(data):
        for i in range(struct.unpack("<I", data[80:84])[0]):
            coords.extend(struct.unpack_from("<9f", data, 84 + i * 50 + 12))
    else:
        import re
        num = r"([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)"
        for m in re.finditer(r"vertex\s+" + num + r"\s+" + num + r"\s+" + num, data.decode("utf-8", "replace")):
            coords.extend(float(g) for g in m.groups())
    return [(coords, list(range(len(coords) // 3)), DEFAULT_COLOR)]
