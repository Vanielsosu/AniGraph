"""Tests for animated_charts.presets (pure stdlib module)."""

from __future__ import annotations

import json

import pytest

from animated_charts import config, data, presets


@pytest.fixture()
def cfg_dir(tmp_path, monkeypatch):
    """Point config.config_dir() at a temp dir for every test."""

    d = tmp_path / "config"
    monkeypatch.setenv("ANIMATED_CHARTS_CONFIG_DIR", str(d))
    return d


# ------------------------------------------------------------------ presets


def test_default_preset_shape_and_deep_copies():
    p = presets.default_preset()
    assert p["version"] == 1
    assert p["name"] == "Default"
    assert set(p) == {"version", "name", "data", "styling", "animation"}

    # Mutating the preset must not leak into config defaults.
    p["data"]["items"].append({"label": "x", "value": 1, "color": None})
    p["styling"]["title_size"] = 999
    p["animation"]["duration"] = 42.0
    assert len(config.DEFAULT_DATA["items"]) == 4
    assert config.DEFAULT_STYLING["title_size"] != 999
    assert config.DEFAULT_ANIMATION["duration"] != 42.0

    # Two calls must not share mutable state either.
    a, b = presets.default_preset(), presets.default_preset()
    a["styling"]["colors"]["0"] = "#123456"
    assert "0" not in b["styling"]["colors"]


def test_build_preset_serializes_data_and_copies_sections():
    chart = data.ChartData(
        title="T", items=[data.ChartItem("A", 1.0), data.ChartItem("B", 2.0)]
    )
    styling = {"palette": "Ocean", "colors": {}}
    animation = {"chart_type": "pie", "duration": 3.0}
    p = presets.build_preset("Demo", chart, styling, animation)

    assert p["version"] == 1
    assert p["name"] == "Demo"
    assert p["data"] == data.data_to_dict(chart)
    assert p["styling"]["palette"] == "Ocean"
    assert p["animation"]["chart_type"] == "pie"

    styling["palette"] = "Sunset"
    animation["duration"] = 9.0
    assert p["styling"]["palette"] == "Ocean"
    assert p["animation"]["duration"] == 3.0


def test_save_load_round_trip(tmp_path):
    chart = data.sample_data()
    preset = presets.build_preset("Round", chart, {"title_size": 30}, {"loop": True})
    path = tmp_path / "nested" / "dir" / "preset.json"

    presets.save_preset(path, preset)
    assert path.exists()

    loaded = presets.load_preset(path)
    assert loaded["version"] == 1
    assert loaded["name"] == "Round"
    assert loaded["data"]["title"] == chart.title
    assert len(loaded["data"]["items"]) == len(chart.items)
    assert loaded["styling"]["title_size"] == 30
    assert loaded["animation"]["loop"] is True


def test_save_preset_rejects_invalid_presets(tmp_path):
    path = tmp_path / "bad.json"
    for bad in (
        None,
        [],
        {"version": 1},  # missing sections
        {"version": 2, "data": {}, "styling": {}, "animation": {}},
        {"version": 1, "data": [], "styling": {}, "animation": {}},
    ):
        with pytest.raises(ValueError):
            presets.save_preset(path, bad)
    assert not path.exists()


def test_save_preset_creates_parent_dirs(tmp_path):
    path = tmp_path / "a" / "b" / "c.json"
    presets.save_preset(path, presets.default_preset())
    assert path.exists()
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["version"] == 1


def test_load_preset_fills_missing_styling_and_animation_keys(tmp_path):
    partial = {
        "version": 1,
        "name": "Partial",
        "data": {"title": "X", "items": [{"label": "a", "value": 1.0}]},
        "styling": {"palette": "Forest"},
        # animation missing entirely
    }
    path = tmp_path / "partial.json"
    path.write_text(json.dumps(partial), encoding="utf-8")

    loaded = presets.load_preset(path)
    assert loaded["styling"]["palette"] == "Forest"
    for key, value in config.DEFAULT_STYLING.items():
        assert key in loaded["styling"]
    assert loaded["animation"] == config.DEFAULT_ANIMATION


def test_load_preset_fills_missing_data(tmp_path):
    path = tmp_path / "nodata.json"
    path.write_text(
        json.dumps({"version": 1, "name": "N", "styling": {}, "animation": {}}),
        encoding="utf-8",
    )
    loaded = presets.load_preset(path)
    assert loaded["data"] == config.DEFAULT_DATA


def test_load_preset_tolerates_missing_version_with_all_sections(tmp_path):
    path = tmp_path / "nover.json"
    path.write_text(
        json.dumps({"name": "Old", "data": {}, "styling": {}, "animation": {}}),
        encoding="utf-8",
    )
    loaded = presets.load_preset(path)
    assert loaded["version"] == 1


def test_load_preset_raises_on_corrupt_json(tmp_path):
    path = tmp_path / "corrupt.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="invalid JSON"):
        presets.load_preset(path)


def test_load_preset_raises_on_wrong_shape(tmp_path):
    path = tmp_path / "shape.json"
    path.write_text(json.dumps([1, 2, 3]), encoding="utf-8")
    with pytest.raises(ValueError):
        presets.load_preset(path)

    path2 = tmp_path / "noversion_nosections.json"
    path2.write_text(json.dumps({"name": "x"}), encoding="utf-8")
    with pytest.raises(ValueError):
        presets.load_preset(path2)


def test_load_preset_missing_file_raises_valueerror(tmp_path):
    with pytest.raises(ValueError, match="cannot read"):
        presets.load_preset(tmp_path / "nope.json")


# ------------------------------------------------------------- recent presets


def test_recent_store_path_follows_config_dir(cfg_dir):
    assert presets.recent_store_path() == cfg_dir / "recent_presets.json"


def test_recent_paths_empty_when_missing(cfg_dir):
    assert presets.recent_paths() == []


def test_recent_paths_empty_on_corrupt_file(cfg_dir):
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "recent_presets.json").write_text("{{{", encoding="utf-8")
    assert presets.recent_paths() == []

    (cfg_dir / "recent_presets.json").write_text('{"paths": 5}', encoding="utf-8")
    assert presets.recent_paths() == []


def test_add_recent_dedupes_and_caps(cfg_dir):
    paths = [str(cfg_dir / f"p{i}.json") for i in range(10)]
    current = []
    for p in paths:
        current = presets.add_recent(p, limit=8)
    assert len(current) == 8
    assert current[0] == paths[-1]  # most recent first

    # Re-adding an existing path moves it to the front without growing.
    again = presets.add_recent(paths[3], limit=8)
    assert again[0] == paths[3]
    assert len(again) == 8
    assert again.count(paths[3]) == 1


def test_add_recent_stores_absolute_paths(cfg_dir, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = presets.add_recent("rel.json")
    assert result == [str((tmp_path / "rel.json").resolve())]


def test_remove_and_clear_recent(cfg_dir):
    a = str(cfg_dir / "a.json")
    b = str(cfg_dir / "b.json")
    presets.add_recent(a)
    presets.add_recent(b)
    assert presets.recent_paths() == [b, a]

    remaining = presets.remove_recent(a)
    assert remaining == [b]
    assert presets.recent_paths() == [b]

    presets.clear_recent()
    assert presets.recent_paths() == []


def test_remove_and_clear_never_raise_on_missing_store(cfg_dir):
    # No store file exists at all.
    assert presets.remove_recent(str(cfg_dir / "x.json")) == []
    presets.clear_recent()  # must not raise
    assert presets.recent_paths() == []


def test_recent_survives_reload(cfg_dir):
    p = str(cfg_dir / "keep.json")
    presets.add_recent(p)
    assert presets.recent_paths() == [p]
    raw = json.loads((cfg_dir / "recent_presets.json").read_text(encoding="utf-8"))
    assert raw == {"paths": [p]}
