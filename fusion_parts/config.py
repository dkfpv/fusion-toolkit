"""Where the library lives and the few user settings, all in one small JSON file."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

CONFIG_DIR = Path(os.environ.get("FUSION_TOOLKIT_HOME", Path.home() / ".fusion-toolkit"))
CONFIG_FILE = CONFIG_DIR / "config.json"
DEFAULT_LIBRARY = Path.home() / "Documents" / "Fusion Parts Library"
DEFAULTS: dict[str, Any] = {
    "library_path": str(DEFAULT_LIBRARY),
    # Fusion cloud project used when "Save to Fusion cloud" is ticked.
    "cloud_project": "Parts Library",
    # "auto" drives a dedicated Chrome window; "manual" opens your normal browser and waits for the download.
    "browser_mode": "auto",
    "download_timeout_s": 180,
}
CATEGORIES = (
    "connectors", "fasteners", "switches", "displays", "sensors", "modules",
    "passives", "semiconductors", "enclosures", "mechanical", "uncategorized",
)


def load() -> dict[str, Any]:
    data = dict(DEFAULTS)
    try:
        data.update(json.loads(CONFIG_FILE.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    if os.environ.get("FUSION_PARTS_LIBRARY"):
        data["library_path"] = os.environ["FUSION_PARTS_LIBRARY"]
    return data


def save(updates: dict[str, Any]) -> dict[str, Any]:
    current: dict[str, Any] = {}
    try:
        current = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    current.update({k: v for k, v in updates.items() if k in DEFAULTS})
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(current, indent=2) + "\n", encoding="utf-8")
    tmp.replace(CONFIG_FILE)
    return load()


def library_root(override: str | Path | None = None) -> Path:
    return Path(override or load()["library_path"]).expanduser().resolve()


def browser_profile_dir() -> Path:
    return CONFIG_DIR / "chrome-profile"
