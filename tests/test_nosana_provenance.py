"""CPU protocol/manifest contracts only: trusted headers are not GPU attestation."""
import json
from types import SimpleNamespace

import pytest

from app.nosana_qwen import MODEL_REPO, MODEL_REVISION
from app.nosana_runtime import BUNDLE_MANIFEST_SHA256

PINS = dict(model=MODEL_REPO, model_revision=MODEL_REVISION,
            model_bundle_manifest_sha=BUNDLE_MANIFEST_SHA256)


def test_actual_manifest_records_model_pins(tmp_path):
    from app.models import Character, DialogueLine, Scene
    from app.nosana_tts import OptionalNosanaProvider
    from app.render import RenderService
    from app.store import ProjectStore
    from nosana_fixture import FixtureEngine

    class TrustedResponse:
        def synthesize(self, **kw):
            kw['output_path'].write_bytes(FixtureEngine().synthesize({}))
            return SimpleNamespace(provider='nosana', voice=kw['voice'], path=kw['output_path'],
                                   fallback_used=False, fallback_reason=None, **PINS)

    store = ProjectStore(tmp_path/'projects')
    project = store.create_project('Protocol metadata only, not GPU evidence', 'en')
    character = Character(name='Preset', provider='nosana', voice='Ryan')
    store.add_character(project.id, character)
    scene = Scene(title='CPU', ambience='prototype_no_external_sfx')
    store.add_scene(project.id, scene)
    store.add_line(project.id, scene.id, DialogueLine(speaker_id=character.id, text='Hi.', pause_after_ms=0))
    job = RenderService(store, tts_provider=OptionalNosanaProvider(TrustedResponse())).render_final_mix(project.id)
    assert job.status == 'done', job.error
    line = json.loads(open(job.artifact.render_manifest_path).read())['scenes'][0]['timing_map']['lines'][0]
    assert {key: line.get('tts_'+key) for key in PINS} == PINS


@pytest.mark.parametrize('bad_key', [None, *PINS])
def test_client_requires_exact_model_headers(tmp_path, bad_key):
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from app.nosana_tts import NosanaHTTPProvider
    from nosana_fixture import FixtureEngine
    headers = {'X-ActVoice-'+key.replace('_', '-'): value for key, value in PINS.items()}
    if bad_key:
        headers['X-ActVoice-'+bad_key.replace('_', '-')] = 'unapproved'
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']))
            self.send_response(200)
            self.send_header('Content-Type', 'audio/wav')
            self.send_header('X-ActVoice-Provider', 'nosana')
            for key, value in headers.items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(FixtureEngine().synthesize({}))
        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        client = NosanaHTTPProvider(f'http://127.0.0.1:{server.server_port}', 'test-token', allow_local_http=True)
        target = tmp_path/'audio.wav'
        if bad_key:
            with pytest.raises(RuntimeError, match='optional TTS service failed'):
                client.synthesize(text='Hi.', voice='Ryan', output_path=target)
            assert not target.exists()
        else:
            result = client.synthesize(text='Hi.', voice='Ryan', output_path=target)
            assert {key: getattr(result, key, None) for key in PINS} == PINS
    finally:
        server.shutdown()
        server.server_close()
        thread.join(3)
