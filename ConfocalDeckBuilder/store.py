"""Persistence: review settings (in the image folder) and app preferences (in the user config folder)."""
import json
import os
import sys
from dataclasses import asdict
from pathlib import Path

from core import ChannelSetting, SampleSettings, atomic_path

REVIEW_FILE = ".confocal_deck.json"
VERSION = 2


def _atomic_write(path, data):
    """Write JSON via a temp file; the result is readable by others as umask allows (see core.atomic_path)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with atomic_path(path) as tmp:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1)


def _tuple(v):
    if v is None:
        return None
    if not isinstance(v, (list, tuple)):
        raise ValueError("bad roi")
    return tuple(v)


def _names(v):
    """Optional per-sample "names" (fluorescence names in channel order); older files don't have it."""
    if isinstance(v, list) and all(isinstance(x, str) for x in v):
        return list(v)
    return None


def _setting_from_dict(d):
    chans = {str(n): ChannelSetting(**c) for n, c in d["channels"].items()}
    return SampleSettings(chans, include=bool(d.get("include", True)),
                          roi_center=_tuple(d.get("roi_center")), roi_free=_tuple(d.get("roi_free")),
                          names=_names(d.get("names")))


def save_review(folder, settings, roi_size_um):
    data = {"version": VERSION, "roi_size_um": roi_size_um,
            "samples": {k: asdict(st) for k, st in settings.items()}}
    _atomic_write(Path(folder) / REVIEW_FILE, data)


def load_review(folder):
    path = Path(folder) / REVIEW_FILE
    if not path.exists():
        return {}, None, None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("version") != VERSION:
            return {}, None, "saved review settings have an unsupported version; ignored"
        size = data.get("roi_size_um")
        if size is not None:
            size = float(size)
        settings = {str(k): _setting_from_dict(v) for k, v in data["samples"].items()}
        return settings, size, None
    except Exception as e:  # corrupt or wrong shape: never raise
        return {}, None, f"saved review settings could not be read ({type(e).__name__}); ignored"


def _prefs_path():
    override = os.environ.get("CONFOCAL_DECK_CONFIG_DIR")
    if override:
        return Path(override) / "prefs.json"
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    elif sys.platform.startswith("win"):
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    else:
        base = Path.home() / ".config"
    return base / "ConfocalDeck" / "prefs.json"


def load_prefs():
    try:
        d = json.loads(_prefs_path().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def save_prefs(d):
    _atomic_write(_prefs_path(), d)
