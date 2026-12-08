"""Chart data model, import/export and validation for Animated Charts.

Pure stdlib module: dataclasses, csv parsing, JSON round-trip and a small
validation engine used by the UI status bar. Python 3.10+.
"""

from __future__ import annotations

import csv
import io
import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

from .i18n import _

__all__ = [
    "ChartItem",
    "ChartData",
    "ValidationIssue",
    "chart_item_from_dict",
    "data_to_dict",
    "data_from_dict",
    "data_to_json",
    "sample_data",
    "validate",
    "has_errors",
    "format_status",
    "status_hint",
    "parse_csv",
    "parse_json",
    "load_data_file",
]

_HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")


# ------------------------------------------------------------------ data model


@dataclass
class ChartItem:
    """One bar/slice/point of a chart."""

    label: str = ""
    value: float = 0.0
    color: str | None = None


@dataclass
class ChartData:
    """A titled collection of :class:`ChartItem` rows."""

    title: str = ""
    items: list[ChartItem] = field(default_factory=list)


@dataclass
class ValidationIssue:
    """A single validation finding.

    ``level`` is either ``"error"`` (blocks export/render) or ``"warning"``
    (informational only).
    """

    level: str
    field: str
    message: str
    hint: str = ""


# ------------------------------------------------------------- dict/JSON I/O


def chart_item_from_dict(obj: dict) -> ChartItem:
    """Build a :class:`ChartItem` from a plain dict, tolerating missing keys."""
    if not isinstance(obj, dict):
        raise ValueError(f"chart item must be a mapping, got {type(obj).__name__}")
    label = obj.get("label", "")
    value = obj.get("value", 0.0)
    color = obj.get("color", None)
    try:
        value = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"invalid value for item {label!r}: {obj.get('value')!r}") from None
    if color is not None and not isinstance(color, str):
        color = str(color)
    return ChartItem(label=str(label), value=value, color=color)


def data_to_dict(data: ChartData) -> dict:
    """Serialize :class:`ChartData` to a plain JSON-friendly dict."""
    return {
        "title": data.title,
        "items": [
            {"label": item.label, "value": item.value, "color": item.color}
            for item in data.items
        ],
    }


def data_from_dict(obj: dict) -> ChartData:
    """Build :class:`ChartData` from a plain dict (inverse of data_to_dict)."""
    if not isinstance(obj, dict):
        raise ValueError(f"chart data must be a mapping, got {type(obj).__name__}")
    title = str(obj.get("title", "") or "")
    raw_items = obj.get("items", [])
    if not isinstance(raw_items, list):
        raise ValueError("'items' must be a list")
    items = [chart_item_from_dict(entry) for entry in raw_items]
    return ChartData(title=title, items=items)


def data_to_json(data: ChartData) -> str:
    """Serialize :class:`ChartData` to pretty-printed JSON."""
    return json.dumps(data_to_dict(data), indent=2, ensure_ascii=False)


def sample_data() -> ChartData:
    """Return a small demo dataset (revenue by channel)."""
    return ChartData(
        title="Revenue by channel",
        items=[
            ChartItem("Online store", 42.0),
            ChartItem("Retail partners", 27.5),
            ChartItem("Marketplaces", 18.0),
            ChartItem("Wholesale", 9.5),
            ChartItem("Other", 3.0),
        ],
    )


# ---------------------------------------------------------------- validation


def _coerce_value(value) -> float | None:
    """Best-effort numeric coercion; returns None when not a real number."""
    if isinstance(value, bool):
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f


def validate(data: ChartData, chart_type: str = "bar") -> list[ValidationIssue]:
    """Validate *data* for *chart_type*; never raises.

    Returns a list of :class:`ValidationIssue` with level ``"error"`` or
    ``"warning"``.
    """
    issues: list[ValidationIssue] = []

    if data is None or not data.items:
        issues.append(
            ValidationIssue(
                "error",
                "items",
                _("The chart has no data."),
                _("Add at least one item or import a CSV/JSON file."),
            )
        )
        return issues

    if len(data.items) > 50:
        issues.append(
            ValidationIssue(
                "warning",
                "items",
                _("The chart has %(count)d items; more than 50 may render slowly.")
                % {"count": len(data.items)},
                _("Consider grouping or trimming the dataset."),
            )
        )

    seen_labels: dict[str, int] = {}
    values: list[float] = []
    for index, item in enumerate(data.items):
        label = (item.label or "").strip()
        if not label:
            issues.append(
                ValidationIssue(
                    "error",
                    f"items[{index}].label",
                    _("Item %(index)d has an empty label.") % {"index": index + 1},
                    _("Give every item a non-empty label."),
                )
            )
        else:
            seen_labels.setdefault(label, index)

        value = _coerce_value(item.value)
        if value is None or not math.isfinite(value):
            issues.append(
                ValidationIssue(
                    "error",
                    f"items[{index}].value",
                    _("Item %(label)s has a non-finite or invalid value: %(value)r.")
                    % {"label": label or index + 1, "value": item.value},
                    _("Use a finite number."),
                )
            )
        elif value < 0:
            issues.append(
                ValidationIssue(
                    "error",
                    f"items[{index}].value",
                    _("Item %(label)s has a negative value: %(value)s.")
                    % {"label": label or index + 1, "value": value},
                    _("Values must be zero or positive."),
                )
            )
        else:
            values.append(value)

        if item.color is not None and not _HEX_COLOR_RE.match(str(item.color)):
            issues.append(
                ValidationIssue(
                    "error",
                    f"items[{index}].color",
                    _("Item %(label)s has an invalid color: %(color)r.")
                    % {"label": label or index + 1, "color": item.color},
                    _("Use a hex color like #ff8800 or #f80."),
                )
            )

    for label, first in seen_labels.items():
        dupes = [i for i, it in enumerate(data.items) if (it.label or "").strip() == label]
        if len(dupes) > 1:
            issues.append(
                ValidationIssue(
                    "warning",
                    f"items[{first}].label",
                    _("Duplicate label %(label)r appears %(count)d times.")
                    % {"label": label, "count": len(dupes)},
                    _("Unique labels make the chart easier to read."),
                )
            )

    ctype = (chart_type or "bar").lower()
    if ctype in ("pie", "donut"):
        if values and any(v <= 0 for v in values):
            issues.append(
                ValidationIssue(
                    "error",
                    "items",
                    _("A %(chart)s chart requires all values to be positive.")
                    % {"chart": ctype},
                    _("Remove zero/negative items or switch chart type."),
                )
            )
        total = sum(values)
        if abs(total - 100.0) > 1.0:
            delta = 100.0 - total
            issues.append(
                ValidationIssue(
                    "error",
                    "items",
                    _("%(chart)s values must sum to 100 (got %(total)g).")
                    % {"chart": ctype.capitalize(), "total": total},
                    _("Adjust values by %(delta)+g to reach 100.")
                    % {"delta": delta},
                )
            )
        if len(data.items) > 12:
            issues.append(
                ValidationIssue(
                    "warning",
                    "items",
                    _("A %(chart)s chart with %(count)d slices is hard to read.")
                    % {"chart": ctype, "count": len(data.items)},
                    _("Consider grouping small slices into 'Other'."),
                )
            )
    elif ctype in ("bar", "barh", "line"):
        if values and all(v == 0 for v in values):
            issues.append(
                ValidationIssue(
                    "warning",
                    "items",
                    _("All values are zero; the chart will look empty."),
                    _("Provide non-zero values to see an animation."),
                )
            )

    return issues


def has_errors(issues) -> bool:
    """Return True when *issues* contains at least one error-level issue."""
    return any(getattr(i, "level", None) == "error" for i in issues or [])


def format_status(issues) -> str:
    """Human-readable status line based on error-level issues only."""
    errors = [i for i in (issues or []) if getattr(i, "level", None) == "error"]
    n = len(errors)
    if n == 0:
        return _("Ready")
    if n == 1:
        return _("Fix 1 issue")
    return _("Fix %d issues") % n


def status_hint(issues) -> str:
    """First error hint (or message), or empty string when there are none."""
    for issue in issues or []:
        if getattr(issue, "level", None) == "error":
            return issue.hint or issue.message
    return ""


# ------------------------------------------------------------------- parsers


def parse_csv(text: str) -> ChartData:
    """Parse ``label,value[,color]`` CSV text.

    A header row is detected and skipped when its value column is not numeric.
    Blank lines are ignored, whitespace is stripped, values are coerced via
    ``float``; a bad value raises ``ValueError`` mentioning the line number.
    """
    items: list[ChartItem] = []
    reader = csv.reader(io.StringIO(text))
    for lineno, row in enumerate(reader, start=1):
        if not row or all(not cell.strip() for cell in row):
            continue  # blank line
        cells = [cell.strip() for cell in row]
        if len(cells) < 2:
            raise ValueError(f"line {lineno}: expected 'label,value[,color]', got {len(cells)} field(s)")
        label, raw_value = cells[0], cells[1]
        color = cells[2] if len(cells) > 2 and cells[2] else None
        try:
            value = float(raw_value)
        except ValueError:
            # First row with a non-numeric value is treated as a header.
            if not items:
                continue
            raise ValueError(f"line {lineno}: invalid value {raw_value!r}") from None
        items.append(ChartItem(label=label, value=value, color=color))
    return ChartData(items=items)


def parse_json(text: str) -> ChartData:
    """Parse chart JSON.

    Accepts a bare list of items, ``{"items": [...]}`` or
    ``{"labels": [...], "values": [...]}``; an optional ``"title"`` key is
    honoured in the object forms. Malformed JSON raises ``ValueError``.
    """
    try:
        obj = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON: {exc}") from None

    if isinstance(obj, list):
        return ChartData(items=[chart_item_from_dict(entry) for entry in obj])

    if isinstance(obj, dict):
        title = str(obj.get("title", "") or "")
        if "items" in obj:
            raw_items = obj["items"]
            if not isinstance(raw_items, list):
                raise ValueError("'items' must be a list")
            return ChartData(
                title=title, items=[chart_item_from_dict(entry) for entry in raw_items]
            )
        if "labels" in obj or "values" in obj:
            labels = obj.get("labels", [])
            values = obj.get("values", [])
            if not isinstance(labels, list) or not isinstance(values, list):
                raise ValueError("'labels' and 'values' must be lists")
            if len(labels) != len(values):
                raise ValueError(
                    f"'labels' and 'values' have different lengths ({len(labels)} vs {len(values)})"
                )
            items = []
            for label, value in zip(labels, values):
                try:
                    value = float(value)
                except (TypeError, ValueError):
                    raise ValueError(f"invalid value for label {label!r}: {value!r}") from None
                items.append(ChartItem(label=str(label), value=value))
            return ChartData(title=title, items=items)

    raise ValueError("JSON must be a list of items or an object with 'items' or 'labels'/'values'")


def load_data_file(path) -> ChartData:
    """Load chart data from *path*, dispatching on the file suffix.

    ``.csv`` is parsed as CSV, ``.json`` as JSON and ``.txt`` tries JSON first
    then falls back to CSV. Any other suffix raises ``ValueError``.
    """
    path = Path(path)
    suffix = path.suffix.lower()
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"cannot read {path}: {exc}") from None

    if suffix == ".csv":
        return parse_csv(text)
    if suffix == ".json":
        return parse_json(text)
    if suffix == ".txt":
        try:
            return parse_json(text)
        except ValueError:
            return parse_csv(text)
    raise ValueError(
        f"unsupported data file {path.name!r}: expected .csv, .json or .txt"
    )
