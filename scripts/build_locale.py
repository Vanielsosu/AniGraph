#!/usr/bin/env python3
"""Compile gettext .po catalogs into .mo files for the animated_charts app.

Uses ``msgfmt`` when it is available; otherwise falls back to a pure-Python
writer for simple single-form catalogs (no plural forms required by this app).

Usage:
    python scripts/build_locale.py            # all locales
    python scripts/build_locale.py ru         # one language
"""

from __future__ import annotations

import re
import struct
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCALE_DIR = ROOT / "locale"


def po_entries(text: str) -> dict[str, str]:
    """Return a minimal {msgid: msgstr} mapping for a simple .po file."""
    entries: dict[str, str] = {}
    msgid: list[str] = []
    msgstr: list[str] = []
    target: list[str] | None = None
    in_entry = False

    def flush() -> None:
        nonlocal msgid, msgstr, target, in_entry
        if in_entry and msgid:
            entries["".join(msgid)] = "".join(msgstr)
        msgid, msgstr, target, in_entry = [], [], None, False

    for raw in text.splitlines():
        line = raw.rstrip("\n")
        if not line.strip():
            flush()
            continue
        if line.startswith("#"):
            continue
        match = re.match(r'^(msgid|msgstr)\s+"(.*)"\s*$', line)
        if match:
            key, value = match.group(1), _unescape(match.group(2))
            if key == "msgid":
                if in_entry and target is not None:
                    flush()
                in_entry = True
                msgid, msgstr = [value], []
                target = msgid
            else:
                target = msgstr
                msgstr.append(value)
            continue
        if target is not None and line.startswith('"'):
            target.append(_unescape(line.strip()[1:-1]))
            continue
    flush()
    return entries


def _unescape(value: str) -> str:
    return (value.replace("\\n", "\n").replace("\\t", "\t")
            .replace('\\"', '"').replace("\\\\", "\\"))


def write_mo_python(entries: dict[str, str], destination: Path) -> None:
    """Write a valid .mo file without msgfmt (simple catalogs only)."""
    items = sorted(entries.items())
    ids = b"\x00".join(key.encode("utf-8") for key, _ in items)
    strs = b"\x00".join(value.encode("utf-8") for _, value in items)
    count = len(items)
    header = struct.pack("<7I", 0x950412DE, 0, count, 28, 28 + 8 * count, 0, 0)
    id_table, str_table = b"", b""
    offset = 28 + 16 * count
    for key, _ in items:
        encoded = key.encode("utf-8")
        id_table += struct.pack("<2I", len(encoded), offset)
        offset += len(encoded) + 1
    str_offset = offset
    for _, value in items:
        encoded = value.encode("utf-8")
        str_table += struct.pack("<2I", len(encoded), str_offset)
        str_offset += len(encoded) + 1
    destination.write_bytes(header + id_table + str_table + ids + strs)


def compile_po(po_path: Path) -> Path:
    mo_path = po_path.with_suffix(".mo")
    try:
        subprocess.run(["msgfmt", "-o", str(mo_path), str(po_path)], check=True)
        print(f"compiled with msgfmt: {mo_path}")
    except (OSError, subprocess.CalledProcessError):
        entries = po_entries(po_path.read_text(encoding="utf-8"))
        if not entries:
            raise SystemExit(f"cannot compile empty catalog: {po_path}")
        write_mo_python(entries, mo_path)
        print(f"compiled with Python fallback: {mo_path}")
    return mo_path


def main(argv: list[str]) -> int:
    if not LOCALE_DIR.is_dir():
        print(f"no locale directory at {LOCALE_DIR}", file=sys.stderr)
        return 1
    wanted = argv[1:]
    po_files = sorted(LOCALE_DIR.glob("*/LC_MESSAGES/animated_charts.po"))
    if wanted:
        po_files = [p for p in po_files if p.parent.parent.name in wanted]
    if not po_files:
        print("no .po catalogs found", file=sys.stderr)
        return 1
    for po_path in po_files:
        compile_po(po_path)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
