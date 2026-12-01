"""Detect a file the browser has just finished downloading."""
from __future__ import annotations

import time
from pathlib import Path
from typing import Callable, Iterable

CAD_EXTS = {".step", ".stp", ".iges", ".igs", ".stl", ".f3d", ".f3z", ".sat", ".smt", ".obj", ".3mf"}
ARCHIVE_EXTS = {".zip"}
PARTIAL_SUFFIXES = (".crdownload", ".part", ".download", ".partial", ".tmp")


def user_downloads() -> Path:
    return Path.home() / "Downloads"


def snapshot(dirs: Iterable[Path]) -> dict[Path, dict[str, float]]:
    seen: dict[Path, dict[str, float]] = {}
    for d in dirs:
        try:
            seen[d] = {f.name: f.stat().st_mtime for f in d.iterdir() if f.is_file()}
        except OSError:
            seen[d] = {}
    return seen


def new_files(before: dict[Path, dict[str, float]]) -> list[Path]:
    """Completed CAD/ZIP files that appeared or changed since `before`, newest first."""
    found: list[Path] = []
    for d, previous in before.items():
        try:
            entries = list(d.iterdir())
        except OSError:
            continue
        if any(e.name.endswith(PARTIAL_SUFFIXES) for e in entries):
            continue  # a download is still in progress in this folder
        for f in entries:
            if not f.is_file() or f.name.startswith("."):
                continue
            if f.suffix.lower() not in CAD_EXTS | ARCHIVE_EXTS:
                continue
            try:
                st = f.stat()
            except OSError:
                continue
            if st.st_size and (f.name not in previous or st.st_mtime > previous[f.name]):
                found.append(f)
    return sorted(found, key=lambda p: p.stat().st_mtime, reverse=True)


def wait_for_download(
    before: dict[Path, dict[str, float]],
    timeout_s: float,
    poll_s: float = 1.0,
    on_tick: Callable[[float], None] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> Path:
    deadline = clock() + timeout_s
    while clock() < deadline:
        files = new_files(before)
        if files:
            # Let the file settle: same size on two consecutive checks.
            size = files[0].stat().st_size
            sleep(poll_s)
            if files[0].exists() and files[0].stat().st_size == size:
                return files[0]
            continue
        if on_tick:
            on_tick(deadline - clock())
        sleep(poll_s)
    raise TimeoutError(
        f"No CAD download appeared within {int(timeout_s)} s. "
        "Finish the download in the browser (sign in or pick STEP format if asked), then try again, "
        "or add the downloaded file directly."
    )


def latest_download(folder: Path | None = None) -> Path:
    folder = folder or user_downloads()
    candidates = [f for f in folder.iterdir()
                  if f.is_file() and f.suffix.lower() in CAD_EXTS | ARCHIVE_EXTS and not f.name.startswith(".")]
    if not candidates:
        raise FileNotFoundError(f"No CAD or ZIP files found in {folder}")
    return max(candidates, key=lambda f: f.stat().st_mtime)
