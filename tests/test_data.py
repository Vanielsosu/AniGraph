"""Tests for animated_charts.data (pure stdlib, pytest-compatible)."""

import json
import math

import pytest

from animated_charts import data as d


# ------------------------------------------------------------------ round-trip


def test_roundtrip_dict():
    original = d.ChartData(
        title="Demo",
        items=[d.ChartItem("A", 1.5, "#ff0000"), d.ChartItem("B", 2.0)],
    )
    restored = d.data_from_dict(d.data_to_dict(original))
    assert restored.title == original.title
    assert len(restored.items) == 2
    assert restored.items[0].label == "A"
    assert restored.items[0].value == 1.5
    assert restored.items[0].color == "#ff0000"
    assert restored.items[1].color is None


def test_roundtrip_json():
    original = d.sample_data()
    text = d.data_to_json(original)
    parsed = json.loads(text)  # must be valid JSON
    assert parsed["title"] == original.title
    restored = d.parse_json(text)
    assert [i.label for i in restored.items] == [i.label for i in original.items]
    assert [i.value for i in restored.items] == [i.value for i in original.items]


def test_sample_data_valid():
    sample = d.sample_data()
    assert 4 <= len(sample.items) <= 6
    issues = d.validate(sample, "bar")
    assert not d.has_errors(issues)
    assert d.format_status(issues) == "Ready"


# ----------------------------------------------------------------- validation


def _levels(issues):
    return [(i.level, i.field) for i in issues]


def test_validate_empty():
    issues = d.validate(d.ChartData(), "bar")
    assert d.has_errors(issues)
    assert any(i.level == "error" and i.field == "items" for i in issues)


def test_validate_blank_label():
    data = d.ChartData(items=[d.ChartItem("  ", 10.0)])
    issues = d.validate(data, "bar")
    assert d.has_errors(issues)
    assert any(i.level == "error" and "label" in i.field for i in issues)


def test_validate_negative_value():
    data = d.ChartData(items=[d.ChartItem("A", -5.0)])
    issues = d.validate(data, "bar")
    assert d.has_errors(issues)
    assert any(i.level == "error" and "value" in i.field for i in issues)


def test_validate_non_finite_value():
    data = d.ChartData(items=[d.ChartItem("A", math.nan)])
    issues = d.validate(data, "bar")
    assert d.has_errors(issues)
    data2 = d.ChartData(items=[d.ChartItem("B", math.inf)])
    assert d.has_errors(d.validate(data2, "bar"))


def test_validate_duplicate_labels_warning():
    data = d.ChartData(items=[d.ChartItem("A", 1.0), d.ChartItem("A", 2.0)])
    issues = d.validate(data, "bar")
    assert not d.has_errors(issues)
    assert any(i.level == "warning" and "duplicate" in i.message.lower() for i in issues)


def test_validate_too_many_items_warning():
    data = d.ChartData(items=[d.ChartItem(f"L{i}", 1.0) for i in range(51)])
    issues = d.validate(data, "bar")
    assert not d.has_errors(issues)
    assert any(i.level == "warning" and "50" in i.message for i in issues)


def test_validate_pie_sum_mismatch():
    data = d.ChartData(items=[d.ChartItem("A", 30.0), d.ChartItem("B", 20.0)])
    issues = d.validate(data, "pie")
    assert d.has_errors(issues)
    hint_issues = [i for i in issues if i.level == "error" and i.hint]
    assert hint_issues, "sum error must carry a hint"
    # hint mentions the delta / sum
    assert any(("50" in i.hint or "delta" in i.hint.lower()) for i in hint_issues)


def test_validate_pie_ok():
    data = d.ChartData(items=[d.ChartItem("A", 60.0), d.ChartItem("B", 40.0)])
    issues = d.validate(data, "pie")
    assert not d.has_errors(issues)


def test_validate_pie_non_positive():
    data = d.ChartData(items=[d.ChartItem("A", 100.0), d.ChartItem("B", 0.0)])
    issues = d.validate(data, "donut")
    assert d.has_errors(issues)


def test_validate_pie_too_many_slices():
    data = d.ChartData(items=[d.ChartItem(f"S{i}", 100.0 / 13) for i in range(13)])
    issues = d.validate(data, "pie")
    assert not d.has_errors(issues)
    assert any(i.level == "warning" and "slices" in i.message.lower() for i in issues)


def test_validate_all_zero_bar_warning():
    data = d.ChartData(items=[d.ChartItem("A", 0.0), d.ChartItem("B", 0.0)])
    issues = d.validate(data, "bar")
    assert not d.has_errors(issues)
    assert any(i.level == "warning" and "zero" in i.message.lower() for i in issues)


def test_validate_invalid_color():
    data = d.ChartData(items=[d.ChartItem("A", 1.0, color="not-a-color")])
    issues = d.validate(data, "bar")
    assert d.has_errors(issues)
    assert any(i.level == "error" and "color" in i.field for i in issues)
    # valid colors pass
    ok = d.ChartData(items=[d.ChartItem("A", 1.0, color="#abc"), d.ChartItem("B", 2.0, color="#aabbcc")])
    assert not d.has_errors(d.validate(ok, "bar"))


def test_validate_never_raises_on_weird_values():
    data = d.ChartData(items=[d.ChartItem("A", True), d.ChartItem("B", "abc"), d.ChartItem(None, 1.0)])
    issues = d.validate(data, "bar")  # must not raise
    assert d.has_errors(issues)


# ------------------------------------------------------------------- CSV


def test_parse_csv_with_header():
    text = "label,value,color\nA,10,#ff0000\nB,20,\n"
    result = d.parse_csv(text)
    assert len(result.items) == 2
    assert result.items[0].label == "A"
    assert result.items[0].value == 10.0
    assert result.items[0].color == "#ff0000"
    assert result.items[1].color is None


def test_parse_csv_without_header():
    text = "A,10\nB,20.5\n"
    result = d.parse_csv(text)
    assert len(result.items) == 2
    assert result.items[1].value == 20.5


def test_parse_csv_blank_lines_and_whitespace():
    text = "\n  A , 10  \n\nB,20\n"
    result = d.parse_csv(text)
    assert len(result.items) == 2
    assert result.items[0].label == "A"
    assert result.items[0].value == 10.0


def test_parse_csv_bad_value_raises():
    with pytest.raises(ValueError, match="line 2"):
        d.parse_csv("A,10\nB,not-a-number\n")


# ------------------------------------------------------------------ JSON


def test_parse_json_list():
    text = json.dumps([{"label": "A", "value": 5}, {"label": "B", "value": 7}])
    result = d.parse_json(text)
    assert len(result.items) == 2
    assert result.items[0].label == "A"


def test_parse_json_items_object():
    text = json.dumps({"title": "T", "items": [{"label": "A", "value": 1}]})
    result = d.parse_json(text)
    assert result.title == "T"
    assert len(result.items) == 1


def test_parse_json_labels_values_object():
    text = json.dumps({"labels": ["A", "B"], "values": [3, 4]})
    result = d.parse_json(text)
    assert [i.label for i in result.items] == ["A", "B"]
    assert [i.value for i in result.items] == [3.0, 4.0]


def test_parse_json_bad_raises():
    with pytest.raises(ValueError):
        d.parse_json("{not json")
    with pytest.raises(ValueError):
        d.parse_json('"just a string"')


# --------------------------------------------------------- load_data_file


def test_load_data_file_csv(tmp_path):
    p = tmp_path / "x.csv"
    p.write_text("label,value\nA,1\nB,2\n", encoding="utf-8")
    result = d.load_data_file(p)
    assert len(result.items) == 2


def test_load_data_file_json(tmp_path):
    p = tmp_path / "x.json"
    p.write_text(json.dumps({"title": "J", "items": [{"label": "A", "value": 1}]}), encoding="utf-8")
    result = d.load_data_file(p)
    assert result.title == "J"


def test_load_data_file_txt_json_then_csv(tmp_path):
    pj = tmp_path / "a.txt"
    pj.write_text(json.dumps([{"label": "A", "value": 1}]), encoding="utf-8")
    assert len(d.load_data_file(pj).items) == 1

    pc = tmp_path / "b.txt"
    pc.write_text("A,1\nB,2\n", encoding="utf-8")
    assert len(d.load_data_file(pc).items) == 2


def test_load_data_file_unknown_suffix(tmp_path):
    p = tmp_path / "x.dat"
    p.write_text("A,1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="unsupported"):
        d.load_data_file(p)


# ------------------------------------------------------------ status strings


def test_format_status_ready():
    assert d.format_status([]) == "Ready"
    # warnings alone do not change the status
    warn = [d.ValidationIssue("warning", "items", "w")]
    assert d.format_status(warn) == "Ready"
    assert not d.has_errors(warn)


def test_format_status_singular_plural():
    one = [d.ValidationIssue("error", "items", "e")]
    assert d.format_status(one) == "Fix 1 issue"
    many = one + [d.ValidationIssue("error", "items", "e2"), d.ValidationIssue("error", "items", "e3")]
    assert d.format_status(many) == "Fix 3 issues"


def test_status_hint():
    assert d.status_hint([]) == ""
    issues = [
        d.ValidationIssue("warning", "items", "warn only"),
        d.ValidationIssue("error", "items", "boom", "do this"),
    ]
    assert d.status_hint(issues) == "do this"
    issues2 = [d.ValidationIssue("error", "items", "boom")]
    assert d.status_hint(issues2) == "boom"
