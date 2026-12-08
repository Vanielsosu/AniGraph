"""Preset save/load and recent-preset list for Animated Charts.

A preset is a JSON document bundling chart data, styling and animation:

    {"version": 1, "name": "...", "data": {...}, "styling": {...}, "animation": {...}}

The recent list lives in ``<config_dir()>/recent_presets.json`` as
``{"paths": [...]}``. Missing or corrupt files never raise from the recent-list
helpers. Pure stdlib, Python 3.10+.
"""

from __future__ import annotations

import copy
import json
import os
import tempfile
from pathlib import Path

from . import config
from .data import ChartData, data_to_dict

__all__ = [
    "PRESET_VERSION",
    "default_preset",
    "build_preset",
    "save_preset",
    "load_preset",
    "recent_paths",
    "add_recent",
    "remove_recent",
    "clear_recent",
    "recent_store_path",
]

PRESET_VERSION = 1
RECENT_FILE = "recent_presets.json"
_REQUIRED_KEYS = ("data", "styling", "animation")


# ------------------------------------------------------------------- presets


def default_preset() -> dict:
    """Return a fresh preset built from the config defaults (deep copies)."""

    return {
        "version": PRESET_VERSION,
        "name": "Default",
        "data": copy.deepcopy(config.DEFAULT_DATA),
        "styling": copy.deepcopy(config.DEFAULT_STYLING),
        "animation": copy.deepcopy(config.DEFAULT_ANIMATION),
    }


def build_preset(name: str, data: ChartData, styling: dict, animation: dict) -> dict:
    """Build a preset dict from live UI state.

    ``data`` is serialized via :func:`animated_charts.data.data_to_dict`;
    ``styling``/``animation`` are deep-copied so the preset never shares
    mutable state with the caller.
    """

    return {
        "version": PRESET_VERSION,
        "name": str(name),
        "data": data_to_dict(data),
        "styling": copy.deepcopy(styling or {}),
        "animation": copy.deepcopy(animation or {}),
    }


def _validate_preset(preset, *, strict: bool) -> None:
    """Validate a preset mapping.

    ``strict`` (used by :func:`save_preset`) requires version + all three
    section keys. Loading is more lenient: a preset without ``"version"`` is
    tolerated as version 1 only when data/styling/animation are all present,
    and missing sections are filled from the config defaults later on.
    """

    if not isinstance(preset, dict):
        raise ValueError(f"preset must be a mapping, got {type(preset).__name__}")

    version = preset.get("version")
    has_sections = all(key in preset for key in _REQUIRED_KEYS)
    if version is None:
        if strict or not has_sections:
            missing = [k for k in _REQUIRED_KEYS if k not in preset]
            raise ValueError(
                "preset has no 'version' and is missing required keys: "
                + ", ".join(missing)
            )
    elif version != PRESET_VERSION:
        raise ValueError(
            f"unsupported preset version {version!r} (expected {PRESET_VERSION})"
        )

    for key in _REQUIRED_KEYS:
        if key not in preset:
            if strict:
                raise ValueError(f"preset is missing required section {key!r}")
        elif not isinstance(preset[key], dict):
            raise ValueError(f"preset section {key!r} must be a mapping")


def save_preset(path, preset: dict) -> None:
    """Atomically write *preset* as JSON to *path*.

    Raises ``ValueError`` when *preset* is not a valid version-1 preset.
    Parent directories are created as needed.
    """

    _validate_preset(preset, strict=True)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".preset-", suffix=".json", dir=target.parent
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(preset, fh, ensure_ascii=False, indent=2, sort_keys=True)
            fh.write("\n")
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _merge_defaults(defaults: dict, incoming: dict) -> dict:
    """Recursively merge *incoming* into a deep copy of *defaults*."""

    result = copy.deepcopy(defaults)
    for key, value in (incoming or {}).items():
        if isinstance(result.get(key), dict) and isinstance(value, dict):
            result[key] = _merge_defaults(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def load_preset(path) -> dict:
    """Read and validate a preset file, filling in defaults.

    Missing ``styling``/``animation`` keys are merged from the config
    defaults; missing ``data`` is replaced with ``config.DEFAULT_DATA``. A
    preset saved without ``"version"`` is accepted as version 1 only when all
    three sections are present. Bad JSON or a wrong shape raises
    ``ValueError`` with a useful message.
    """

    target = Path(path)
    try:
        text = target.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"cannot read preset {target}: {exc}") from None
    try:
        raw = json.loads(text)
    except ValueError as exc:
        raise ValueError(f"invalid JSON in preset {target.name}: {exc}") from None

    _validate_preset(raw, strict=False)
    preset = copy.deepcopy(raw)
    if "version" not in preset:
        preset["version"] = PRESET_VERSION
    if "name" not in preset:
        preset["name"] = "Unnamed"
    if not isinstance(preset.get("data"), dict):
        preset["data"] = copy.deepcopy(config.DEFAULT_DATA)
    else:
        preset["data"] = copy.deepcopy(preset["data"])
    preset["styling"] = _merge_defaults(
        config.DEFAULT_STYLING, preset.get("styling") or {}
    )
    preset["animation"] = _merge_defaults(
        config.DEFAULT_ANIMATION, preset.get("animation") or {}
    )
    return preset


# ------------------------------------------------------------- recent presets


def recent_store_path() -> Path:
    """Path of the recent-presets store inside the (overridable) config dir."""

    return config.config_dir() / RECENT_FILE


def _read_recent() -> list[str]:
    """Read the recent list; missing/corrupt files yield ``[]``."""

    try:
        raw = json.loads(recent_store_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(raw, dict):
        return []
    paths = raw.get("paths", [])
    if not isinstance(paths, list):
        return []
    result: list[str] = []
    seen: set[str] = set()
    for entry in paths:
        if isinstance(entry, str) and entry and entry not in seen:
            seen.add(entry)
            result.append(entry)
    return result


def _write_recent(paths: list[str]) -> None:
    """Atomically persist the recent list (may raise OSError)."""

    target = recent_store_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".recent-", suffix=".json", dir=target.parent
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"paths": list(paths)}, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _normalize_path(path) -> str:
    return str(Path(path).expanduser().resolve())


def recent_paths() -> list[str]:
    """Return the stored recent preset paths (most recent first)."""

    return _read_recent()


def add_recent(path, limit: int = 8) -> list[str]:
    """Add *path* to the recent list; never raises on write errors.

    Paths are stored absolute, most recent first, deduplicated and capped at
    *limit*. On a write failure the currently stored list is returned.
    """

    entry = _normalize_path(path)
    current = [p for p in _read_recent() if p != entry]
    current.insert(0, entry)
    current = current[: max(limit, 0)]
    try:
        _write_recent(current)
    except OSError:
        return _read_recent()
    return current


def remove_recent(path) -> list[str]:
    """Remove *path* from the recent list; never raises on missing files."""

    entry = _normalize_path(path)
    current = [p for p in _read_recent() if p != entry]
    try:
        _write_recent(current)
    except OSError:
        return _read_recent()
    return current


def clear_recent() -> None:
    """Empty the recent list; never raises on missing files."""

    try:
        _write_recent([])
    except OSError:
        pass
