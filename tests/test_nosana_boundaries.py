"""CPU protocol boundaries; no model imports, downloads or vendor requests."""
import io
import json
from pathlib import Path
import struct
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import wave

import pytest
from fastapi.testclient import TestClient

from app.nosana_contract import MAX_WAV, SpeechRequest, validate_wav
from app.nosana_qwen import QwenCandidateEngine, MODEL_REVISION, TOKENIZER_REVISION
from app.nosana_tts import NosanaHTTPProvider, OptionalNosanaProvider
from app.nosana_worker import create_worker
from app.tts import FallbackTTSProvider, SynthesisResult, default_tts_provider
from nosana_fixture import FixtureEngine, SlowEngine


def wav_bytes(channels=1, rate=24000):
    buffer = io.BytesIO()
    with wave.open(buffer, 'wb') as audio:
        audio.setparams((channels, 2, rate, 0, 'NONE', 'not compressed'))
        audio.writeframes(b'\x00\x01' * 480 * channels)
    return buffer.getvalue()


@pytest.mark.parametrize('bad', [b'html', wav_bytes(2), wav_bytes(rate=16000), wav_bytes()[:-2], b'x'*(MAX_WAV+1)])
def test_invalid_wav_rejected(bad):
    with pytest.raises(ValueError):
        validate_wav(bad)


@pytest.mark.parametrize('url', ['http://example.org', 'https://user:pass@example.org', 'https://example.org?x', 'https://example.org#x', 'file:///path', 'https://example.org\\evil', 'https://example.org/?', 'https://example.org/#'])
def test_endpoint_rejected_without_leaking_url(url):
    with pytest.raises(ValueError, match='^invalid trusted TTS endpoint$'):
        NosanaHTTPProvider(url, 'service-token')


@pytest.mark.parametrize('payload', [
    {'text':'', 'language':'Russian', 'speaker':'Ryan'},
    {'text':'x'*1001, 'language':'Russian', 'speaker':'Ryan'},
    {'text':1, 'language':'Russian', 'speaker':'Ryan'},
    {'text':'x', 'language':'ru', 'speaker':'Ryan'},
    {'text':'x', 'language':'Russian', 'speaker':'unknown'},
    {'text':'x', 'language':'Russian', 'speaker':'Ryan', 'instruct':'act'},
])
def test_strict_contract(payload):
    with pytest.raises(ValueError):
        SpeechRequest.model_validate(payload)


def test_qwen_unqualified_fails_closed_without_importing_nn():
    engine = QwenCandidateEngine(object(), model_revision=MODEL_REVISION, tokenizer_revision=TOKENIZER_REVISION)
    with pytest.raises(RuntimeError, match='qualification missing'):
        engine.warmup()
    with pytest.raises(RuntimeError, match='qualification missing'):
        engine.synthesize({'text':'hi','language':'English','speaker':'Ryan'})


def test_off_never_constructs_http_provider(monkeypatch):
    monkeypatch.delenv('ACTVOICE_NOSANA_ENABLED', raising=False)
    monkeypatch.delenv('ACTVOICE_TTS_MODE', raising=False)
    monkeypatch.setenv('ACTVOICE_NOSANA_ENDPOINT', 'not-a-url')
    assert type(default_tts_provider()) is FallbackTTSProvider


def test_opt_in_is_operator_configuration(monkeypatch):
    monkeypatch.setenv('ACTVOICE_NOSANA_ENABLED', '1')
    monkeypatch.setenv('ACTVOICE_NOSANA_ENDPOINT', 'https://trusted.example/worker')
    monkeypatch.setenv('ACTVOICE_NOSANA_SERVICE_TOKEN', 'service-token')
    monkeypatch.delenv('ACTVOICE_TTS_MODE', raising=False)
    assert isinstance(default_tts_provider(), OptionalNosanaProvider)


@pytest.mark.parametrize('language,edge_voice,rh_voice', [('Russian','ru-RU-DmitryNeural','aleksandr'), ('English','en-US-GuyNeural','alan')])
def test_fallback_uses_language_specific_free_voices(tmp_path, language, edge_voice, rh_voice):
    class Free:
        def __init__(self, fail):
            self.fail, self.calls = fail, []
        def synthesize(self, **kw):
            self.calls.append(kw['voice'])
            if self.fail:
                raise RuntimeError('private body and secret')
            kw['output_path'].write_bytes(wav_bytes())
            return SynthesisResult('rhvoice', kw['voice'], kw['output_path'])
    edge, rh = Free(True), Free(False)
    provider = OptionalNosanaProvider(free=FallbackTTSProvider(primary=edge, fallback=rh))
    result = provider.synthesize(text='hi', voice='Ryan', output_path=tmp_path/'out.wav', provider='nosana', language=language)
    assert edge.calls == [edge_voice]
    assert rh.calls == [rh_voice]
    assert result.provider == 'rhvoice' and result.fallback_used
    assert result.fallback_reason == 'optional Nosana unavailable or unsupported'


def test_http_rejects_bad_audio_redirect_and_body_with_no_partial(tmp_path):
    state = {'body': wav_bytes()[:-2], 'code': 200, 'calls': 0}
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            state['calls'] += 1
            self.rfile.read(int(self.headers['Content-Length']))
            self.send_response(state['code'])
            self.send_header('Content-Type', 'audio/wav')
            self.send_header('X-ActVoice-Provider', 'fixture')
            self.send_header('Location', '/redirect')
            self.end_headers()
            self.wfile.write(state['body'])
        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        provider = NosanaHTTPProvider(f'http://127.0.0.1:{server.server_port}', 'private-token', allow_local_http=True)
        target = tmp_path/'audio.wav'
        target.write_bytes(b'previous')
        for code, body in [(200,wav_bytes()[:-2]), (200,wav_bytes(2)), (200,b'x'*(MAX_WAV+1)), (302,b'private-token'), (500,b'private-token')]:
            state.update(code=code, body=body)
            before = state['calls']
            with pytest.raises(RuntimeError, match='^optional TTS service failed$'):
                provider.synthesize(text='hi', voice='Ryan', output_path=target)
            assert state['calls'] == before + 1
            assert target.read_bytes() == b'previous'
            assert list(tmp_path.iterdir()) == [target]
        before = state['calls']
        with pytest.raises(ValueError, match='neutral'):
            provider.synthesize(text='hi', voice='Ryan', output_path=target, rate=110)
        assert state['calls'] == before
    finally:
        server.shutdown()
        server.server_close()
        thread.join(3)


def test_worker_busy_and_timeout_then_not_ready():
    app = create_worker(SlowEngine, token='test-token', generation_timeout=.3)
    headers = {'Authorization': 'Bearer test-token'}
    payload = {'text': 'hi', 'language': 'English', 'speaker':'Ryan'}
    with TestClient(app) as client:
        responses = []
        thread = threading.Thread(target=lambda: responses.append(client.post('/synthesize', headers=headers, json=payload)))
        thread.start()
        import time
        time.sleep(.1)
        assert client.post('/synthesize', headers=headers, json=payload).status_code == 429
        thread.join(3)
        assert responses[0].status_code == 504
        assert client.get('/healthz').status_code == 503
        assert not app.state.engine.process.is_alive()
