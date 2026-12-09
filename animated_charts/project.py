"""Full project files (``.chartproj``) and the recent-projects list.

A project bundles every settings section so a whole scene can be saved and
reopened later. Files are plain JSON with an ``app``/``kind``/``version``
wrapper; legacy files that only contain the sections are also accepted on load.
"""

from __future__ import annotations

import copy
import json
import os
import tempfile
from pathlib import Path

from . import config

PROJECT_VERSION = 1
PROJECT_SUFFIX = ".chartproj"
MAX_RECENT_PROJECTS = 8

APP_ID = "anigraph"
LEGACY_APP_IDS = frozenset({"animated-charts"})
KIND = "project"

SECTIONS = ("data", "styling", "animation", "function", "export")

RECENT_FILE = "recent_projects.json"


# ------------------------------------------------------------------ build/save


def build_project(settings: dict) -> dict:
    """Return a project document for ``settings`` (deep copies, no mutation)."""

    settings = settings or {}
    doc = {
        "app": APP_ID,
        "kind": KIND,
        "version": PROJECT_VERSION,
    }
    for section in SECTIONS:
        doc[section] = copy.deepcopy(settings.get(section, {}))
    return doc


def save_project(path, settings: dict) -> Path:
    """Atomically write ``settings`` as a project file; returns the final path.

    The ``PROJECT_SUFFIX`` is appended when ``path`` has no suffix. Writing
    uses ``tempfile.mkstemp`` in the target directory plus ``os.replace`` so a
    crash never leaves a half-written project behind. Raises OSError on write
    failure.
    """

    target = Path(path)
    if not target.suffix:
        target = target.with_suffix(PROJECT_SUFFIX)
    directory = target.parent
    directory.mkdir(parents=True, exist_ok=True)

    payload = json.dumps(
        build_project(settings), ensure_ascii=False, indent=2
    ) + "\n"

    fd, tmp_name = tempfile.mkstemp(prefix=".project-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return target


# ----------------------------------------------------------------------- load


def _extract_sections(raw: dict) -> dict:
    """Pull the section dicts out of a wrapped or legacy project document."""

    if (raw.get("app") not in {APP_ID, *LEGACY_APP_IDS}
            and not any(k in raw for k in SECTIONS)):
        raise ValueError(
            "not an AniGraph project file "
            f'(expected app="{APP_ID}")'
        )
    sections = {}
    for section in SECTIONS:
        value = raw.get(section)
        if isinstance(value, dict):
            sections[section] = value
    return sections


def load_project(path) -> dict:
    """Read a project file and return complete settings.

    Accepts both wrapped documents (``app``/``kind``/``version`` + sections)
    and legacy files that only contain the section keys. Missing sections are
    filled from :func:`config.normalize_settings` defaults. Raises ValueError
    for malformed JSON or an unexpected shape, and OSError when the file cannot
    be read.
    """

    path = Path(path)
    try:
        with path.open("r", encoding="utf-8") as fh:
            raw = json.load(fh)
    except json.JSONDecodeError as exc:
        raise ValueError(f"malformed project JSON in {path.name}: {exc}") from exc

    if not isinstance(raw, dict):
        raise ValueError(
            f"project file {path.name} must contain a JSON object"
        )

    version = raw.get("version", PROJECT_VERSION)
    if not isinstance(version, int) or isinstance(version, bool):
        raise ValueError(f"invalid project version in {path.name}: {version!r}")
    if version > PROJECT_VERSION:
        raise ValueError(
            f"project file {path.name} was written by a newer version "
            f"(version {version}, this build supports up to {PROJECT_VERSION})"
        )

    sections = _extract_sections(raw)
    return config.normalize_settings(sections)


# ---------------------------------------------------------------- recent list


def recent_store_path() -> Path:
    """Path of the JSON file holding the recent-projects list."""

    return config.config_dir() / RECENT_FILE


def _read_recent() -> list[str]:
    path = recent_store_path()
    try:
        with path.open("r", encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, ValueError):
        return []
    if not isinstance(raw, list):
        return []
    return [str(item) for item in raw if isinstance(item, str)]


def _write_recent(paths: list[str]) -> None:
    path = recent_store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".recent-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(paths, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def recent_paths() -> list[str]:
    """Existing normalised absolute paths from the recent list, newest first."""

    result: list[str] = []
    for item in _read_recent():
        try:
            resolved = str(Path(item).expanduser().resolve())
        except OSError:
            continue
        if Path(resolved).exists() and resolved not in result:
            result.append(resolved)
    return result


def add_recent(path) -> list[str]:
    """Add ``path`` to the recent list (dedupe, newest first, capped)."""

    resolved = str(Path(path).expanduser().resolve())
    paths = [p for p in _read_recent() if p != resolved]
    paths.insert(0, resolved)
    paths = paths[:MAX_RECENT_PROJECTS]
    _write_recent(paths)
    return recent_paths()


def remove_recent(path) -> list[str]:
    """Remove ``path`` from the recent list; returns the remaining entries."""

    resolved = str(Path(path).expanduser().resolve())
    paths = [p for p in _read_recent() if p != resolved]
    _write_recent(paths)
    return recent_paths()


def clear_recent() -> None:
    """Empty the recent-projects list."""

    _write_recent([])
