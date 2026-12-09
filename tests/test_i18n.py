"""Tests for animated_charts.i18n (pure stdlib, no GTK required).

All paths are derived from this file's location so the tests do not depend on
the current working directory.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from animated_charts import i18n  # noqa: E402

APP_PY = ROOT / "animated_charts" / "app.py"
PO_FILE = ROOT / "locale" / "ru" / "LC_MESSAGES" / "animated_charts.po"

EXTRA_MSGIDS = [
    "Bar chart", "Horizontal bars", "Line chart", "Pie chart", "Donut chart",
    "Linear", "Ease in", "Ease out", "Ease in-out", "Cubic", "Bounce",
    "Right", "Bottom", "Top", "Left", "Clockwise", "Counter-clockwise",
    "Light", "Dark",
    "Elastic", "Spring", "Back (overshoot)", "Sweep (rotate in)", "Grow from center",
    "MP4 video (.mp4)", "WebM video (.webm)", "Animated GIF (.gif)",
    "PNG sequence (folder)", "Animated PNG (.png)",
]


def _extracted_app_msgids() -> set[str]:
    text = APP_PY.read_text(encoding="utf-8")
    return set(re.findall(r'_\("([^"]*)"', text))


def _parse_po(path: Path) -> dict[str, str]:
    """Minimal .po parser returning {msgid: msgstr} (skips the header)."""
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

    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = re.match(r'^(msgid|msgstr)\s+"(.*)"\s*$', line)
        if match:
            key, value = match.group(1), match.group(2)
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
            target.append(line.strip()[1:-1])
    flush()
    entries.pop("", None)  # drop the header entry
    return entries


def test_setup_ru_translates():
    i18n.setup("ru")
    assert i18n.current_language() == "ru"
    result = i18n._("Styling")
    assert result and result != "Styling"
    assert i18n.gettext("Styling") == result


def test_setup_en_returns_source():
    i18n.setup("en")
    assert i18n.current_language() == "en"
    assert i18n._("Styling") == "Styling"


def test_translate_without_global_setup():
    # Force a neutral global state, then translate explicitly.
    i18n.setup("en")
    assert i18n.translate("Styling", "ru") != "Styling"
    assert i18n.current_language() == "en"  # global state untouched
    assert i18n._("Styling") == "Styling"


def test_setup_unknown_language_falls_back_to_source():
    i18n.setup("xx")
    assert i18n.current_language() == "en"
    assert i18n._("Styling") == "Styling"
    i18n.setup("ru")  # restore for other tests


def test_setup_idempotent():
    i18n.setup("ru")
    first = i18n._("Styling")
    i18n.setup("ru")
    i18n.setup("ru")
    assert i18n._("Styling") == first
    assert i18n.current_language() == "ru"


def test_imported_underscore_survives_later_setup():
    from animated_charts.i18n import _ as underscore

    i18n.setup("en")
    assert underscore("Styling") == "Styling"
    i18n.setup("ru")
    assert underscore("Styling") != "Styling"
    i18n.setup("en")


def test_catalog_covers_every_app_msgid():
    catalog = _parse_po(PO_FILE)
    app_ids = _extracted_app_msgids()
    expected = app_ids | set(EXTRA_MSGIDS)
    missing = sorted(expected - set(catalog))
    assert not missing, f"missing msgids in .po: {missing}"


def test_catalog_translations_nonempty_and_not_duplicates():
    catalog = _parse_po(PO_FILE)
    for msgid, msgstr in catalog.items():
        assert msgstr.strip(), f"empty translation for {msgid!r}"
        assert msgstr != msgid, f"untranslated duplicate for {msgid!r}"


def test_placeholders_preserved():
    catalog = _parse_po(PO_FILE)
    placeholders = re.compile(r"%[sd]")
    for msgid, msgstr in catalog.items():
        assert sorted(placeholders.findall(msgid)) == sorted(
            placeholders.findall(msgstr)
        ), f"placeholder mismatch for {msgid!r}: {msgstr!r}"
