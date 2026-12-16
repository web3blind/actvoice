from app.models import TTSProviderName
from app.tts import default_tts_provider, FallbackTTSProvider


def test_explicit_nosana_capability_preserves_default(monkeypatch):
    monkeypatch.delenv('ACTVOICE_NOSANA_ENABLED', raising=False)
    monkeypatch.delenv('ACTVOICE_TTS_MODE', raising=False)
    assert isinstance(default_tts_provider(), FallbackTTSProvider)
    assert 'nosana' in {provider.value for provider in TTSProviderName}


def test_connected_worker_client_render_contract(tmp_path):
    # Imports inside test: RED remains an assertion failure, not collection error.
    import importlib.util
    assert importlib.util.find_spec('app.nosana_tts') is not None, 'optional HTTP provider missing'
    _connected(tmp_path)


def _connected(tmp_path):
    import json
    import socket
    import threading
    import time
    import requests
    import uvicorn
    from nosana_fixture import FixtureEngine
    from app.nosana_worker import create_worker
    from app.nosana_tts import NosanaHTTPProvider, OptionalNosanaProvider
    from app.models import Character, DialogueLine, Scene
    from app.render import RenderService
    from app.store import ProjectStore
    app = create_worker(FixtureEngine, token='synthetic-test-token', generation_timeout=3)
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level='error', access_log=False))
    thread = threading.Thread(target=server.run, kwargs={'sockets': [sock]})
    thread.start()
    try:
        for _ in range(100):
            if server.started:
                break
            time.sleep(.05)
        assert server.started
        url = f'http://127.0.0.1:{port}'
        http = NosanaHTTPProvider(url, 'synthetic-test-token', allow_local_http=True)
        assert requests.get(url + '/healthz', timeout=2).json() == {'ready': True, 'provider': 'fixture'}
        assert requests.post(url + '/synthesize', json={'text': 'hi'}, timeout=2).status_code == 401
        headers = {'Authorization': 'Bearer synthetic-test-token'}
        for extra in ('ref_audio', 'instruct', 'path', 'url'):
            response = requests.post(url + '/synthesize', headers=headers, json={'text':'hi','language':'English','speaker':'Ryan',extra:'bad'}, timeout=2)
            assert response.status_code == 422
        assert requests.post(url + '/synthesize', headers=headers, data=b'x'*17000, timeout=2).status_code == 413
        store = ProjectStore(tmp_path / 'projects')
        project = store.create_project('Synthetic CPU connected test', 'ru')
        character = Character(name='Preset', provider='nosana', voice='Ryan')
        store.add_character(project.id, character)
        scene = Scene(title='CPU', ambience='prototype_no_external_sfx')
        store.add_scene(project.id, scene)
        store.add_line(project.id, scene.id, DialogueLine(speaker_id=character.id, text='Синтетическая проверка.', pause_after_ms=0))
        job = RenderService(store, tts_provider=OptionalNosanaProvider(http)).render_final_mix(project.id)
        assert job.status == 'done', job.error
        manifest = json.loads(open(job.artifact.render_manifest_path).read())
        line = manifest['scenes'][0]['timing_map']['lines'][0]
        assert (line['tts_requested_provider'], line['tts_requested_voice']) == ('nosana', 'Ryan')
        assert (line['tts_provider'], line['tts_voice']) == ('fixture', 'Ryan')
        assert not line['tts_fallback_used']
        assert job.artifact.duration_sec > 0
        import hashlib
        import subprocess
        from pathlib import Path
        mp3 = Path(job.artifact.mp3_path)
        probe = subprocess.run(['ffprobe', '-v', 'error', '-show_entries',
            'stream=codec_name,sample_rate,channels:format=duration', '-of', 'json', str(mp3)],
            check=True, capture_output=True, text=True)
        metadata = json.loads(probe.stdout)
        assert metadata['streams'][0]['codec_name'] == 'mp3'
        assert metadata['streams'][0]['sample_rate'] == '24000'
        assert metadata['streams'][0]['channels'] == 1
        print('CONNECTED_CPU_PROBE=' + json.dumps({'synthetic': True, 'provider': 'fixture',
            'mp3_sha256': hashlib.sha256(mp3.read_bytes()).hexdigest(), 'ffprobe': metadata}))
        print('CONNECTED_CPU_MANIFEST=' + json.dumps(manifest, ensure_ascii=False))
    finally:
        server.should_exit = True
        thread.join(10)
        sock.close()
        assert not thread.is_alive()


def test_worker_timeout_kills_owned_process():
    import importlib.util
    assert importlib.util.find_spec('app.nosana_worker') is not None, 'worker missing'
    from app.nosana_worker import EngineProcess
    from nosana_fixture import SlowEngine
    engine = EngineProcess(SlowEngine, generation_timeout=.1)
    engine.start()
    import pytest
    with pytest.raises(TimeoutError):
        engine.synthesize({'text': 'hi', 'language': 'English', 'speaker': 'Ryan'})
    assert not engine.process.is_alive()
    assert not engine.ready
