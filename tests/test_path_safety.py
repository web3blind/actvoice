from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.models import Character, DialogueLine, Project, RenderJob, Scene, SoundCue
from app.render import RenderService
from app.sfx import silence
from app.store import ProjectStore


class FakeTTS:
    def __init__(self):
        self.calls = []

    def synthesize(self, *, output_path, **kwargs):
        self.calls.append(output_path)
        silence(output_path, 120)


class NoSFX:
    def __init__(self):
        self.calls = []

    def get_sound(self, *args, **kwargs):
        self.calls.append(args)
        raise RuntimeError("offline synthetic test")


def fixture_project():
    return Project(id="Проект custom.1", title="Test", characters=[Character(id="voice", name="N")],
                   scenes=[Scene(id="Сцена custom_1.2", title="S", lines=[
                       DialogueLine(id="Реплика custom_1.2", speaker_id="voice", text="Hello", pause_after_ms=30)],
                       cues=[SoundCue(id="Звук custom_1.2", type=" Notification ", duration_ms=50)])])


def isolated_store(tmp_path):
    return ProjectStore(tmp_path / "projects", db_path=tmp_path / "test.sqlite3")


BAD = ["../outside", "a/../../outside", "a\\..\\outside", "/absolute", "", ".", "..", "nul\x00id", "control\nid", "del\x7fid"]


@pytest.mark.parametrize("bad", BAD)
@pytest.mark.parametrize("model,kwargs", [(Scene, {"title": "S"}), (DialogueLine, {"speaker_id": "v", "text": "T"}),
                                          (Project, {"title": "P"}), (SoundCue, {"type": "notification"})])
def test_models_reject_unsafe_ids(model, kwargs, bad):
    with pytest.raises(ValidationError):
        model(id=bad, **kwargs)


@pytest.mark.parametrize("bad", BAD)
def test_cue_type_rejected_after_normalization(bad):
    with pytest.raises(ValidationError):
        SoundCue(type=" " + bad + " ")


@pytest.mark.parametrize("field", ["scene", "line", "cue", "project", "ambience"])
@pytest.mark.parametrize("bad", ["../outside", "a/../../outside", "a\\..\\outside"])
def test_direct_render_preflight_rejects_bypassed_models(tmp_path, field, bad):
    store = isolated_store(tmp_path)
    project = fixture_project()
    target, name = {"scene": (project.scenes[0], "id"), "line": (project.scenes[0].lines[0], "id"),
                    "cue": (project.scenes[0].cues[0], "type"), "project": (project, "id"), "ambience": (project.scenes[0], "ambience")}[field]
    setattr(target, name, bad)  # assignment is deliberately not validated by Pydantic
    tts, sfx = FakeTTS(), NoSFX()
    sentinel = tmp_path / "outside"
    sentinel.write_bytes(b"untouched")
    before = {p for p in tmp_path.rglob("*") if not p.name.startswith("test.sqlite3")}
    try:
        with pytest.raises(ValueError):
            RenderService(store, tts, sfx)._render(project, RenderJob(project_id="job"))
    finally:
        assert tts.calls == []
        assert sfx.calls == []
        assert sentinel.read_bytes() == b"untouched"
        assert {p for p in tmp_path.rglob("*") if not p.name.startswith("test.sqlite3")} == before


@pytest.mark.parametrize("sink", ["project", "build", "lines", "scenes", "line_wav", "line_txt", "pause", "empty", "dialogue", "concat", "ambience", "cue", "mixed", "final_wav", "final_mp3", "final_concat", "manifest", "cache", "cache_raw", "cache_ready", "cache_raw_file", "cache_raw_metadata", "cache_ready_file", "cache_ready_metadata"])
def test_preflight_rejects_symlink_sinks(tmp_path, sink):
    store = isolated_store(tmp_path)
    project = fixture_project()
    base = store.project_dir(project.id)
    build = base / "build"
    scene, line = project.scenes[0], project.scenes[0].lines[0]
    paths = {"project": base, "build": build, "lines": build / "lines", "scenes": build / "scenes",
             "line_wav": build / "lines" / f"{scene.id}_000_{line.id}.wav",
             "line_txt": build / "lines" / f"{scene.id}_000_{line.id}.txt",
             "pause": build / "lines" / f"{scene.id}_000_{line.id}_pause.wav",
             "cache": build / "sfx_cache",
             "cache_raw": build / "sfx_cache/raw", "cache_ready": build / "sfx_cache/ready",
             "cache_raw_file": build / "sfx_cache/raw/hash.wav",
             "cache_raw_metadata": build / "sfx_cache/raw/hash.wav.json",
             "cache_ready_file": build / "sfx_cache/ready/synthetic_room_tone_100.wav",
             "cache_ready_metadata": build / "sfx_cache/ready/hash.wav.json"}
    for key, suffix in [("empty", "empty.wav"), ("dialogue", "dialogue.wav"), ("concat", "dialogue.concat.txt"),
                        ("ambience", "ambience.wav"), ("cue", "cue_000_notification.wav"), ("mixed", "mixed.wav")]:
        paths[key] = build / "scenes" / f"{scene.id}_{suffix}"
    for key, filename in [("final_wav", "final_mix.wav"), ("final_mp3", "final_mix.mp3"),
                          ("final_concat", "final_mix.concat.txt"), ("manifest", "render_manifest.json")]:
        paths[key] = build / filename
    if sink == "empty":
        scene.lines = []
    outside = tmp_path / "outside"
    if sink in {"project", "build", "lines", "scenes", "cache", "cache_raw", "cache_ready"}:
        outside.mkdir()
        sentinel = outside / "sentinel"
    else:
        sentinel = outside
    sentinel.write_bytes(b"untouched")
    path = paths[sink]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.symlink_to(outside)
    before = {p for p in tmp_path.rglob("*") if not p.name.startswith("test.sqlite3")}
    tts, sfx = FakeTTS(), NoSFX()
    try:
        with pytest.raises(ValueError):
            RenderService(store, tts, sfx)._render(project, RenderJob(project_id=project.id))
    finally:
        assert tts.calls == []
        assert sfx.calls == []
        assert sentinel.read_bytes() == b"untouched"
        assert {p for p in tmp_path.rglob("*") if not p.name.startswith("test.sqlite3")} == before


@pytest.mark.parametrize("kind", ["scene", "line", "cue", "ambience"])
@pytest.mark.parametrize("bad", ["../outside", "a/../../outside", "a\\..\\outside"])
def test_api_rejects_path_input(tmp_path, monkeypatch, kind, bad):
    import app.main as main
    store = isolated_store(tmp_path)
    project = fixture_project()
    store.save(project)
    monkeypatch.setattr(main, "store", store)
    main.app.dependency_overrides[main.require_agent_key] = lambda: None
    scene_url = f"/api/projects/{project.id}/scenes"
    url, payload = {"scene": (scene_url, {"id": bad, "title": "S"}),
                    "ambience": (scene_url, {"title": "S", "ambience": bad, "ambience_query": "fixture"}),
                    "line": (scene_url + f"/{project.scenes[0].id}/lines", {"id": bad, "speaker_id": "voice", "text": "T"}),
                    "cue": (scene_url + f"/{project.scenes[0].id}/sound-cues", {"type": bad})}[kind]
    before = store.get(project.id).model_dump()
    try:
        assert TestClient(main.app).post(url, json=payload).status_code == 422
        assert store.get(project.id).model_dump() == before
    finally:
        main.app.dependency_overrides.pop(main.require_agent_key, None)


def test_custom_ids_sqlite_legacy_and_real_final_mix(tmp_path):
    project = fixture_project()
    store = isolated_store(tmp_path)
    store.save(project)
    assert store.get(project.id).model_dump() == project.model_dump()
    legacy = ProjectStore(tmp_path / "legacy", db_path=tmp_path / "legacy.sqlite3")
    path = legacy.project_path(project.id)
    path.parent.mkdir(parents=True)
    path.write_text(project.model_dump_json(), encoding="utf-8")
    assert legacy.get(project.id).model_dump() == project.model_dump()
    tts, sfx = FakeTTS(), NoSFX()
    job = RenderService(store, tts, sfx).render_final_mix(project.id)
    assert job.status == "done", job.error
    artifact = job.artifact
    assert artifact.duration_sec > 0
    for value in [artifact.wav_path, artifact.mp3_path, artifact.render_manifest_path]:
        p = Path(value)
        assert p.is_file() and p.stat().st_size > 0
        assert p.resolve().is_relative_to(store.project_dir(project.id).resolve() / "build")
    manifest = json.loads(Path(artifact.render_manifest_path).read_text())
    scene = manifest["scenes"][0]
    assert scene["id"] == project.scenes[0].id
    timing = scene["timing_map"]["lines"][0]
    assert timing["id"] == project.scenes[0].lines[0].id
    assert timing["duration_ms"] == 120 and timing["end_ms"] == 120
    assert scene["dialogue_duration_ms"] == 150
    assert scene["cues"][0]["type"] == "notification"
    assert scene["cues"][0]["provider"] == "synthetic"
    assert Path(scene["file"]).resolve().is_relative_to(store.project_dir(project.id).resolve() / "build" / "scenes")
    assert store.get(project.id).artifact == artifact
