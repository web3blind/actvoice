"""Exercise the local child boundary without synthesis, ffmpeg or production data."""
import hashlib
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import nosana_session as session
from scripts import nosana_session_render as child


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.delitem(sys.modules, 'app.main', raising=False)
    monkeypatch.delitem(sys.modules, 'torch', raising=False)
    def forbidden(*args, **kwargs):
        pytest.fail('Network or default persistent store forbidden')
    monkeypatch.setattr(session.requests.Session, 'request', forbidden)
    import sqlite3
    monkeypatch.setattr(sqlite3, 'connect', forbidden)


@pytest.fixture
def snapshot(tmp_path):
    directory = tmp_path / 'state'
    directory.mkdir(mode=0o700)
    project = {'id': 'project', 'title': 'synthetic', 'language': 'en',
               'characters': [{'id': 'speaker', 'name': 'stock', 'provider': 'nosana', 'voice': 'Ryan'}],
               'scenes': [{'id': 'scene', 'title': 'synthetic', 'lines': [
                   {'id': 'line', 'speaker_id': 'speaker', 'text': 'Synthetic input; never synthesized.'}]}]}
    session.save(directory / 'project.json', project)
    state = {'phase': 'rendering', 'endpoint': 'https://' + 'a' * 32 + '.node.k8s.prd.nos.ci',
             'project_sha256': hashlib.sha256(session.private_read(directory / 'project.json')).hexdigest()}
    session.save(directory / 'session.json', state)
    token = directory / 'service-token'
    token.write_text('a' * 43)
    token.chmod(0o600)
    return directory


def test_child_real_provider_wiring_and_local_receipt_no_audio(monkeypatch, snapshot):
    from app.render import RenderService
    from app.nosana_tts import OptionalNosanaProvider, NosanaHTTPProvider
    observed = []
    def synthetic_render(renderer, project_id):
        assert isinstance(renderer.tts_provider, OptionalNosanaProvider)
        assert isinstance(renderer.tts_provider.remote, NosanaHTTPProvider)
        assert isinstance(renderer.tts_provider.free, child.NoFallback)
        assert renderer.store.root == snapshot / 'render'
        project = renderer.store.get(project_id)
        renderer.store.save(project)
        _, _, _ = renderer._preflight_paths(project)
        target = snapshot / 'synthetic-manifest.json'
        session.save(target, {'scenes': [{'timing_map': {'lines': [
            {'tts_provider': 'nosana', 'tts_fallback_used': False}]}}]})
        observed.append(project_id)
        artifact = SimpleNamespace(render_manifest_path=str(target), model_dump=lambda **k: {'synthetic': True})
        return SimpleNamespace(status='done', artifact=artifact)
    monkeypatch.setattr(RenderService, 'render_final_mix', synthetic_render)
    old_mask = os.umask(0o077)
    try:
        child.main(snapshot)
        with pytest.raises(FileExistsError):
            child.main(snapshot)
    finally:
        os.umask(old_mask)
    assert observed == ['project']
    receipt = json.loads(session.private_read(snapshot / 'render-receipt.json'))
    assert receipt['provider'] == 'nosana' and receipt['line_count'] == 1
    assert 'a' * 43 not in json.dumps(receipt)
    assert not list(snapshot.rglob('*.wav')) and not list(snapshot.rglob('*.mp3'))
    assert 'app.main' not in sys.modules and 'torch' not in sys.modules


def test_local_preflight_imports_only_no_persistent_store(monkeypatch, snapshot):
    # Probe the installed encoder, without creating audio or a persistent store.
    session.local_preflight(snapshot)
    assert 'app.main' not in sys.modules and 'torch' not in sys.modules
    monkeypatch.setattr(session.shutil, 'which', lambda name: None)
    with pytest.raises(session.Rejected, match='ffmpeg'):
        session.local_preflight(snapshot)


def test_child_forbids_fallback():
    with pytest.raises(RuntimeError, match='forbids'):
        child.NoFallback().synthesize(text='not synthesized')
