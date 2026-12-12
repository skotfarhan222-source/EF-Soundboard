"""Path resolution helpers compatible with both development and PyInstaller builds."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def is_frozen() -> bool:
    """Return True when running from a PyInstaller-packaged executable."""
    return bool(getattr(sys, "frozen", False))


def get_bundle_dir() -> Path:
    """Return the directory containing bundled read-only resources (assets, defaults)."""
    if is_frozen() and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)  # type: ignore[attr-defined]
    return Path(__file__).resolve().parent.parent


def get_app_data_dir() -> Path:
    """Return writable data directory for config.json and local sounds.

    Prefers a portable `data/` folder alongside the executable (or project root in dev),
    falling back to `%APPDATA%/EF-soundboard` if the install folder is read-only.
    """
    if is_frozen():
        base = Path(sys.executable).resolve().parent / "data"
    else:
        base = Path(__file__).resolve().parent.parent / "data"

    if _ensure_writable_dir(base):
        return base

    appdata = os.environ.get("APPDATA")
    fallback = (Path(appdata) if appdata else Path.home()) / "EF-soundboard" / "data"
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


def _ensure_writable_dir(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def get_sounds_dir() -> Path:
    sounds = get_app_data_dir() / "sounds"
    sounds.mkdir(parents=True, exist_ok=True)
    return sounds


def get_config_path() -> Path:
    return get_app_data_dir() / "config.json"


def get_assets_dir() -> Path:
    return get_bundle_dir() / "assets"


def resolve_sound_path(stored_path: str) -> Path:
    """Resolve a sound file path stored in config.json (relative to data/ or absolute)."""
    p = Path(stored_path)
    if p.is_absolute():
        return p
    return get_app_data_dir() / p
