"""Tests for animated_charts.project (pure stdlib module)."""

from __future__ import annotations

import json

import pytest

from animated_charts import config, project


@pytest.fixture()
def cfg_dir(tmp_path, monkeypatch):
    """Point config.config_dir() at a temp dir for every test."""

    d = tmp_path / "cfg"
    monkeypatch.setenv("ANIMATED_CHARTS_CONFIG_DIR", str(d))
    return d


def sample_settings() -> dict:
    s = config.default_settings()
    s["data"]["title"] = "Продажи"
    s["data"]["items"] = [{"label": "A", "value": 1.5, "color": None}]
    s["styling"]["palette"] = "Pastel"
    s["animation"]["chart_type"] = "function"
    s["function"]["expressions"] = ["sin(x) + 2"]
    s["export"]["output_dir"] = "/tmp/out"
    return s


# ------------------------------------------------------------------ build/save


def test_build_project_shape():
    doc = project.build_project(sample_settings())
    assert doc["app"] == "animated-charts"
    assert doc["kind"] == "project"
    assert doc["version"] == project.PROJECT_VERSION == 1
    for section in ("data", "styling", "animation", "function", "export"):
        assert section in doc
    assert set(doc) == {"app", "kind", "version", *project.SECTIONS}


def test_build_project_deep_copy_no_mutation():
    settings = sample_settings()
    snapshot = json.dumps(settings, sort_keys=True)
    doc = project.build_project(settings)

    # Mutating the document must not touch the input.
    doc["data"]["items"].append({"label": "Z", "value": 9, "color": None})
    doc["styling"]["palette"] = "Changed"
    assert json.dumps(settings, sort_keys=True) == snapshot

    # Two builds must not share mutable state either.
    a, b = project.build_project(settings), project.build_project(settings)
    a["function"]["expressions"].append("cos(x)")
    assert b["function"]["expressions"] == ["sin(x) + 2"]


def test_build_project_missing_sections_become_empty_dicts():
    doc = project.build_project({})
    for section in project.SECTIONS:
        assert doc[section] == {}


def test_save_appends_suffix_when_missing(tmp_path):
    target = tmp_path / "scene"
    result = project.save_project(target, sample_settings())
    assert result == tmp_path / "scene.chartproj"
    assert result.exists()
    # No file without the suffix was created.
    assert not (tmp_path / "scene").exists()


def test_save_keeps_existing_suffix(tmp_path):
    target = tmp_path / "scene.json"
    result = project.save_project(target, sample_settings())
    assert result == target


def test_save_roundtrip_all_sections(tmp_path):
    settings = sample_settings()
    path = project.save_project(tmp_path / "scene", settings)
    loaded = project.load_project(path)

    assert loaded["data"] == settings["data"]
    assert loaded["styling"] == settings["styling"]
    assert loaded["animation"] == settings["animation"]
    assert loaded["function"] == settings["function"]
    assert loaded["export"] == settings["export"]


def test_save_is_utf8_indented_with_trailing_newline(tmp_path):
    path = project.save_project(tmp_path / "scene", sample_settings())
    text = path.read_text(encoding="utf-8")
    assert text.endswith("\n")
    assert "\\u" not in text  # ensure_ascii=False keeps "Продажи" literal
    assert "Продажи" in text
    assert '\n  "app"' in text  # indent=2


def test_save_atomic_overwrite(tmp_path, monkeypatch):
    path = tmp_path / "scene.chartproj"
    project.save_project(path, sample_settings())

    calls = []
    real_replace = project.os.replace

    def spy_replace(src, dst):
        calls.append((src, dst))
        return real_replace(src, dst)

    monkeypatch.setattr(project.os, "replace", spy_replace)
    settings = sample_settings()
    settings["data"]["title"] = "Second"
    result = project.save_project(path, settings)

    assert result == path
    assert len(calls) == 1
    src, dst = calls[0]
    from pathlib import Path

    assert Path(dst) == path
    assert Path(src) != path  # written via a temp file, then replaced
    assert project.load_project(path)["data"]["title"] == "Second"
    # No leftover temp files in the directory.
    leftovers = [p.name for p in tmp_path.iterdir() if p.name.startswith(".project-")]
    assert leftovers == []


def test_save_creates_missing_parent_dirs(tmp_path):
    path = tmp_path / "deep" / "nested" / "scene"
    result = project.save_project(path, sample_settings())
    assert result.exists()


# ----------------------------------------------------------------------- load


def test_load_malformed_json_raises(tmp_path):
    path = tmp_path / "bad.chartproj"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="malformed"):
        project.load_project(path)


def test_load_non_object_json_raises(tmp_path):
    path = tmp_path / "list.chartproj"
    path.write_text("[1, 2, 3]", encoding="utf-8")
    with pytest.raises(ValueError):
        project.load_project(path)


def test_load_wrong_app_id_raises(tmp_path):
    path = tmp_path / "other.chartproj"
    path.write_text(
        json.dumps({"app": "some-other-app", "kind": "project", "version": 1}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="animated-charts"):
        project.load_project(path)


def test_load_newer_version_raises(tmp_path):
    doc = project.build_project(sample_settings())
    doc["version"] = project.PROJECT_VERSION + 1
    path = tmp_path / "future.chartproj"
    path.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(ValueError, match="newer"):
        project.load_project(path)


def test_load_legacy_without_wrapper(tmp_path):
    settings = sample_settings()
    legacy = {k: settings[k] for k in ("data", "styling")}
    path = tmp_path / "legacy.chartproj"
    path.write_text(json.dumps(legacy), encoding="utf-8")

    loaded = project.load_project(path)
    assert loaded["data"] == settings["data"]
    assert loaded["styling"] == settings["styling"]


def test_load_fills_defaults_for_missing_sections(tmp_path):
    doc = {"app": "animated-charts", "kind": "project", "version": 1,
           "data": {"title": "Only data"}}
    path = tmp_path / "partial.chartproj"
    path.write_text(json.dumps(doc), encoding="utf-8")

    loaded = project.load_project(path)
    assert loaded["data"]["title"] == "Only data"
    # Everything else comes from config defaults.
    assert loaded["styling"] == config.DEFAULT_STYLING
    assert loaded["animation"] == config.DEFAULT_ANIMATION
    assert loaded["function"] == config.DEFAULT_FUNCTION
    assert loaded["export"] == config.DEFAULT_EXPORT


def test_load_unreadable_file_raises_oserror(tmp_path):
    missing = tmp_path / "does-not-exist.chartproj"
    with pytest.raises(OSError):
        project.load_project(missing)


# ---------------------------------------------------------------- recent list


def test_recent_store_path_uses_config_dir(cfg_dir):
    assert project.recent_store_path() == cfg_dir / "recent_projects.json"


def test_add_recent_dedupe_and_order(cfg_dir, tmp_path):
    a = tmp_path / "a.chartproj"
    b = tmp_path / "b.chartproj"
    c = tmp_path / "c.chartproj"
    for p in (a, b, c):
        p.write_text("{}", encoding="utf-8")

    project.add_recent(a)
    project.add_recent(b)
    assert project.recent_paths() == [str(b.resolve()), str(a.resolve())]

    # Re-adding an existing entry moves it to the front without duplicating.
    project.add_recent(a)
    assert project.recent_paths() == [str(a.resolve()), str(b.resolve())]


def test_add_recent_caps_at_max(cfg_dir, tmp_path):
    paths = []
    for i in range(project.MAX_RECENT_PROJECTS + 3):
        p = tmp_path / f"p{i}.chartproj"
        p.write_text("{}", encoding="utf-8")
        paths.append(str(p.resolve()))

    for p in paths:
        project.add_recent(p)

    recent = project.recent_paths()
    assert len(recent) == project.MAX_RECENT_PROJECTS
    assert recent == list(reversed(paths))[: project.MAX_RECENT_PROJECTS]


def test_remove_recent(cfg_dir, tmp_path):
    a = tmp_path / "a.chartproj"
    b = tmp_path / "b.chartproj"
    for p in (a, b):
        p.write_text("{}", encoding="utf-8")
    project.add_recent(a)
    project.add_recent(b)

    remaining = project.remove_recent(a)
    assert remaining == [str(b.resolve())]
    assert project.recent_paths() == [str(b.resolve())]


def test_clear_recent(cfg_dir, tmp_path):
    a = tmp_path / "a.chartproj"
    a.write_text("{}", encoding="utf-8")
    project.add_recent(a)
    assert project.recent_paths()

    project.clear_recent()
    assert project.recent_paths() == []


def test_recent_paths_skips_missing_files(cfg_dir, tmp_path):
    a = tmp_path / "a.chartproj"
    a.write_text("{}", encoding="utf-8")
    b = tmp_path / "gone.chartproj"  # never created
    project.add_recent(a)
    project.add_recent(b)

    assert project.recent_paths() == [str(a.resolve())]


def test_relative_path_normalisation(cfg_dir, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    a = tmp_path / "a.chartproj"
    a.write_text("{}", encoding="utf-8")

    project.add_recent("a.chartproj")  # relative path
    recent = project.recent_paths()
    assert recent == [str(a.resolve())]
    for entry in recent:
        assert entry.startswith("/")  # absolute, normalised
