"""Offline contract tests. All WAV fixtures are zero-valued PCM, never speech."""
import io
import json
import socket
import struct
import subprocess
import time
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import chutes_render as cr
from app.models import Artifact, RenderStatus


def silent_wav(frames=480, rate=24000):
    out = io.BytesIO()
    with wave.open(out, "wb") as stream:
        stream.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        stream.writeframes(b"\0\0" * frames)
    return out.getvalue()


class Response:
    def __init__(self, data=None, status=200, headers=None):
        self.data = silent_wav() if data is None else data
        self.status = status
        self.headers = {"Content-Type": "audio/wav", **(headers or {})}
        self.offset = 0
        self.reads = 0
        self.closed = False

    def getheader(self, name, default=None):
        return self.headers.get(name, default)

    def read1(self, size):
        self.reads += 1
        part = self.data[self.offset:self.offset + size]
        self.offset += len(part)
        return part

    def close(self):
        self.closed = True


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def deny(*args, **kwargs):
        raise AssertionError("network is forbidden in offline tests")
    monkeypatch.setattr(socket, "create_connection", deny)
    monkeypatch.setattr(socket.socket, "connect", deny)
    monkeypatch.setattr(socket, "getaddrinfo", deny)


@pytest.fixture
def fake_http(monkeypatch):
    state = SimpleNamespace(responses=[], connections=[], requests=[], timeouts=[])

    class Connection:
        def __init__(self, host, timeout):
            assert host == "vonkaiser-audiodojo.chutes.ai"
            assert 0 < timeout <= 40
            self.closed = False
            self.sock = SimpleNamespace(settimeout=state.timeouts.append)
            state.connections.append(self)

        def request(self, method, path, body, headers):
            state.requests.append((method, path, json.loads(body), headers))

        def getresponse(self):
            if not state.responses:
                raise AssertionError("unexpected paid request")
            response = state.responses.pop(0)
            if isinstance(response, Exception):
                raise response
            return response

        def close(self):
            self.closed = True

    monkeypatch.setattr(cr.http.client, "HTTPSConnection", Connection)
    return state


def test_mp3_encoder_required_before_inference(monkeypatch):
    monkeypatch.setattr(cr.subprocess, 'run', lambda *a, **k: cr.subprocess.CompletedProcess([], 0, b'No encoder'))
    with pytest.raises(cr.ChutesRenderError, match='encoder'):
        cr.preflight('Ryan: Hi', 'en')


def client():
    return cr._Client("offline-token", "English", time.monotonic() + 180)


@pytest.mark.parametrize('status', [401, 403])
def test_rejected_token_survives_render_boundary(fake_http, status):
    fake_http.responses.append(Response(status=status))
    with pytest.raises(cr.AuthorizationRejected):
        cr.render_script('Ryan: Hi', 'en', 'offline-token')
    assert len(fake_http.requests) == 1


def test_parse_exact_contract():
    assert cr.parse_script("Ryan: Hello: there.\nVivian: Привет!\n") == [
        ("Ryan", "Hello: there."), ("Vivian", "Привет!")]
    assert len(cr.parse_script("\n".join(["Ryan: x"] * 8))) == 8
    assert cr.parse_script("Ryan: " + "x" * 234) == [("Ryan", "x" * 234)]
    assert sum(len(t) for _, t in cr.parse_script("\n".join(["Ryan: " + "x" * 200] * 5))) == 1000


@pytest.mark.parametrize("value", [None, "", "Ryan:", "Ryan: ", "ryan: text", "Ryan:text",
    "Serena: text", " Ryan: text", "Ryan:  text", "Ryan: text ", "Ryan: x\n\nVivian: y",
    "Ryan: x\n\n", "\n".join(["Ryan: x"] * 65), "Ryan: " + "x" * 235,
    "\n".join(["Ryan: " + "x" * 200] * 61), "Ryan: x\r\nVivian: y", "Ryan: x\t",
    "Ryan: x\x00", "Ryan: x\x7f", "Ryan: x\u202e", "Ryan: x\u200b", "Ryan: x\u2028",
    "Ryan: x\u2029", "Ryan: x\ud800"])
def test_parse_rejects_invalid(value):
    with pytest.raises(ValueError):
        cr.parse_script(value)


def test_request_matches_published_contract(fake_http):
    fake_http.responses.append(Response(headers={"Content-Length": str(len(silent_wav()))}))
    assert client().fetch("Ryan", "Hello") == silent_wav()
    method, path, body, headers = fake_http.requests[0]
    assert (method, path) == ("POST", "/tts/qwen3custom")
    assert body == {"text": "Hello", "speaker": "Ryan", "instruct": None, "language": "English"}
    assert headers == {"Authorization": "Bearer offline-token", "Content-Type": "application/json",
                       "Accept": "audio/wav", "Accept-Encoding": "identity"}
    assert all(c.closed for c in fake_http.connections)
    assert fake_http.timeouts and max(fake_http.timeouts) <= 40


@pytest.mark.parametrize("status", [301, 302, 307, 308, 401, 403, 429, 500, 503])
def test_no_redirect_retry_or_error_body(fake_http, status):
    response = Response(b"provider error with secrets", status=status,
                        headers={"Location": "https://attacker.invalid/"})
    fake_http.responses.append(response)
    with pytest.raises(cr.ChutesRenderError, match="rejected"):
        client().fetch("Ryan", "Hello")
    assert len(fake_http.requests) == 1 and response.reads == 0
    assert response.closed
    assert all(c.closed for c in fake_http.connections)


@pytest.mark.parametrize("headers", [{"Content-Type": "application/json"},
    {"Content-Encoding": "gzip"}, {"Content-Length": "6000001"}, {"Content-Length": "0"},
    {"Content-Length": "-1"}, {"Content-Length": "44,44"}, {"Content-Length": "４４"}])
def test_reject_response_headers_before_read(fake_http, headers):
    response = Response(headers=headers)
    fake_http.responses.append(response)
    with pytest.raises(cr.ChutesRenderError):
        client().fetch("Ryan", "Hello")
    assert response.reads == 0


def test_bounded_stream_and_length_mismatch(fake_http, monkeypatch):
    monkeypatch.setattr(cr, "_MAX_WAV_BYTES", 100)
    fake_http.responses.append(Response(b"x" * 101))
    with pytest.raises(cr.ChutesRenderError, match="too large"):
        client().fetch("Ryan", "Hello")
    fake_http.responses.append(Response(silent_wav(frames=10), headers={"Content-Length": "99"}))
    with pytest.raises(cr.ChutesRenderError, match="incomplete"):
        client().fetch("Ryan", "Hello")


def test_timeout_is_redacted_no_retry(fake_http):
    fake_http.responses.append(TimeoutError("offline-token provider internals"))
    with pytest.raises(cr.ChutesRenderError) as error:
        client().fetch("Ryan", "Hello")
    assert "offline-token" not in str(error.value)
    assert len(fake_http.requests) == 1
    assert all(c.closed for c in fake_http.connections)


def test_slow_stream_deadline(fake_http, monkeypatch):
    response = Response()
    original = response.read1
    clock = [0.0]
    def slow_read(size):
        clock[0] = 181
        return original(size)
    response.read1 = slow_read
    fake_http.responses.append(response)
    monkeypatch.setattr(cr.time, "monotonic", lambda: clock[0])
    with pytest.raises(cr.ChutesRenderError, match="time limit"):
        cr._Client("offline-token", "English", 180).fetch("Ryan", "x")
    assert len(fake_http.requests) == 1


def test_wav_validation():
    assert cr._validate_wav(silent_wav()) == 0.02
    assert cr._validate_wav(silent_wav(rate=16000)) == 0.03
    assert cr._validate_wav(silent_wav(frames=60 * 24000)) == 60


@pytest.mark.parametrize("mutation", [
    lambda w: b"not audio", lambda w: w[:-2], lambda w: w + b"junk",
    lambda w: w[:20] + struct.pack("<H", 3) + w[22:],  # float PCM
    lambda w: w[:22] + struct.pack("<H", 2) + w[24:],  # stereo
    lambda w: w[:24] + struct.pack("<I", 96000) + w[28:],
    lambda w: w[:28] + struct.pack("<I", 3) + w[32:],
    lambda w: w[:34] + struct.pack("<H", 24) + w[36:],
    lambda w: w[:36] + b"LIST" + w[40:],
    lambda w: silent_wav(frames=0), lambda w: silent_wav(frames=60 * 24000 + 1),
])
def test_rejects_malformed_wav(mutation):
    with pytest.raises(cr.ChutesRenderError):
        cr._validate_wav(mutation(silent_wav()))


def test_cumulative_duration_limit(fake_http):
    current = client()
    current.duration = cr._MAX_SCENE_SECONDS - 0.01
    fake_http.responses.append(Response())
    with pytest.raises(cr.ChutesRenderError, match="scene duration"):
        current.fetch("Ryan", "x")


@pytest.mark.parametrize("language,token", [("fr", "token"), ("EN", "token"),
    (None, "token"), ("en", ""), ("en", "a\r\nX: y"), ("ru", " bearer "),
    ("en", None), ("en", "x" * 4097)])
def test_invalid_call_never_reaches_network(fake_http, language, token):
    with pytest.raises(ValueError):
        cr.render_script("Ryan: Hello", language, token)
    assert not fake_http.requests


def test_missing_encoder_before_paid_request(fake_http, monkeypatch):
    monkeypatch.setattr(cr.shutil, "which", lambda _: None)
    with pytest.raises(cr.ChutesRenderError, match="required"):
        cr.render_script("Ryan: Hello", "en", "offline-token")
    assert not fake_http.requests


def test_isolated_scene_real_renderer_silent_fixtures(fake_http, monkeypatch, tmp_path):
    """Real RenderService/store/ffmpeg; transforms silent bytes, no sound synthesis."""
    fake_http.responses.extend([Response(), Response(silent_wav(rate=16000))])
    original_temp = cr.tempfile.TemporaryDirectory
    directories = []
    def temporary(**kwargs):
        directory = original_temp(dir=tmp_path, **kwargs)
        directories.append(Path(directory.name))
        return directory
    monkeypatch.setattr(cr.tempfile, "TemporaryDirectory", temporary)
    def no_other_provider(*args, **kwargs):
        raise AssertionError("fallback or sound synthesis must never be reached")
    monkeypatch.setattr("app.render.default_tts_provider", no_other_provider)
    monkeypatch.setattr("app.render.synth_sound", no_other_provider)
    monkeypatch.setattr("app.render.OpenverseSFXProvider", no_other_provider)
    original_save = cr.ProjectStore.save
    persisted = []
    manifests = []
    def save(store, project):
        assert store.root.is_relative_to(tmp_path)
        assert store.db_path.is_relative_to(tmp_path)
        assert store.db_path.name == "state.sqlite3"
        persisted.append(project.model_copy(deep=True))
        original_save(store, project)
        if project.artifact.render_manifest_path:
            manifests.append(json.loads(Path(project.artifact.render_manifest_path).read_text()))
    monkeypatch.setattr(cr.ProjectStore, "save", save)
    output = cr.render_script("Ryan: Hello.\nVivian: Привет.", "ru", "offline-token")
    assert output.startswith(b"ID3")
    assert len(fake_http.requests) == 2
    assert [r[2]["speaker"] for r in fake_http.requests] == ["Ryan", "Vivian"]
    assert all(r[2]["language"] == "Russian" for r in fake_http.requests)
    assert len(persisted[-1].scenes) == 1
    assert len(persisted[-1].scenes[0].lines) == 2
    assert not persisted[-1].scenes[0].cues
    lines = manifests[0]["scenes"][0]["timing_map"]["lines"]
    assert [line["tts_provider"] for line in lines] == ["chutes", "chutes"]
    assert [line["tts_voice"] for line in lines] == ["Ryan", "Vivian"]
    assert [line["tts_fallback_used"] for line in lines] == [False, False]
    assert [line["duration_ms"] for line in lines] == [20, 30]
    assert [line["start_ms"] for line in lines] == [0, 20]
    assert manifests[0]["scenes"][0]["ambience"]["provider"] == "silence"
    assert "offline-token" not in json.dumps(manifests)
    assert directories and all(not p.exists() for p in directories)
    assert not list(tmp_path.iterdir())


def test_failure_cleans_store_and_stops_before_next_line(fake_http, monkeypatch, tmp_path):
    original_temp = cr.tempfile.TemporaryDirectory
    monkeypatch.setattr(cr.tempfile, "TemporaryDirectory",
                        lambda **kw: original_temp(dir=tmp_path, **kw))
    fake_http.responses.extend([Response(status=429), Response()])
    with pytest.raises(cr.ChutesRenderError, match="no retry"):
        cr.render_script("Ryan: Hello\nVivian: World", "en", "offline-token")
    assert len(fake_http.requests) == 1
    assert not list(tmp_path.iterdir())


def test_subprocess_timeout_bounded_and_no_error_leak(monkeypatch, tmp_path):
    monkeypatch.setenv('CHUTES_OAUTH_CLIENT_SECRET', 'synthetic-only')
    current = client()
    renderer = cr._SceneRenderer(SimpleNamespace(root=tmp_path), current, "/ffmpeg", "/ffprobe")
    def fail(cmd, **kwargs):
        assert cmd[0] == "/ffmpeg"
        assert kwargs["timeout"] <= 20
        assert kwargs["stderr"] == subprocess.DEVNULL
        assert kwargs['env'] == {'LANG': 'C.UTF-8'}
        assert kwargs["stdin"] == subprocess.DEVNULL
        assert "-threads" in cmd and "-filter_threads" in cmd
        return SimpleNamespace(returncode=1)
    monkeypatch.setattr(cr.subprocess, "run", fail)
    with pytest.raises(cr.ChutesRenderError, match="audio processing failed"):
        renderer._run(["ffmpeg", "-i", "fixture.wav"])


@pytest.mark.parametrize("duration", ["nan", "inf", "-1", "0", "1802"])
def test_invalid_measured_timing_fails(monkeypatch, tmp_path, duration):
    renderer = cr._SceneRenderer(SimpleNamespace(root=tmp_path), client(), "/ffmpeg", "/ffprobe")
    monkeypatch.setattr(renderer, "_run", lambda _: SimpleNamespace(stdout=duration))
    with pytest.raises(cr.ChutesRenderError, match="timing"):
        renderer._duration_sec(tmp_path / "fixture.wav")


def test_expired_budget_never_makes_request(fake_http):
    with pytest.raises(cr.ChutesRenderError, match="time limit"):
        cr._Client("offline-token", "English", time.monotonic() - 1).fetch("Ryan", "x")
    assert not fake_http.requests


@pytest.mark.parametrize("output,maximum", [(b"not an mp3", 100), (b"ID3" * 10, 10), (b"", 100)])
def test_final_output_fails_closed(monkeypatch, tmp_path, fake_http, output, maximum):
    original_temp = cr.tempfile.TemporaryDirectory
    monkeypatch.setattr(cr.tempfile, "TemporaryDirectory",
                        lambda **kw: original_temp(dir=tmp_path, **kw))
    monkeypatch.setattr(cr, "_MAX_MP3_BYTES", maximum)
    clients = []
    def finish(renderer, project_id):
        clients.append(renderer.client)
        build = renderer.store.root / project_id / "build"
        build.mkdir()
        (build / "final_mix.mp3").write_bytes(output)
        return SimpleNamespace(status=RenderStatus.done, artifact=Artifact())
    monkeypatch.setattr(cr._SceneRenderer, "render_final_mix", finish)
    with pytest.raises(cr.ChutesRenderError):
        cr.render_script("Ryan: x", "en", "offline-token")
    assert clients[0].token == ""
    assert not fake_http.requests and not list(tmp_path.iterdir())


def test_processing_timeout_never_retries_or_reaches_next_line(fake_http, monkeypatch, tmp_path):
    original_temp = cr.tempfile.TemporaryDirectory
    monkeypatch.setattr(cr.tempfile, "TemporaryDirectory",
                        lambda **kw: original_temp(dir=tmp_path, **kw))
    fake_http.responses.extend([Response(), Response()])
    original_run = cr.subprocess.run
    def timeout(*args, **kwargs):
        if 'encoder=libmp3lame' in args[0]:
            return original_run(*args, **kwargs)
        raise subprocess.TimeoutExpired("offline-token", timeout=20)
    monkeypatch.setattr(cr.subprocess, "run", timeout)
    with pytest.raises(cr.ChutesRenderError) as error:
        cr.render_script("Ryan: first\nVivian: second", "en", "offline-token")
    assert "offline-token" not in str(error.value)
    assert len(fake_http.requests) == 1
    assert not list(tmp_path.iterdir())


def test_long_scene_and_budget_contract():
    assert len(cr.parse_script('\n'.join(['Ryan: x'] * 64))) == 64
    assert sum(len(t) for _, t in cr.parse_script('\n'.join(['Ryan: ' + 'x'*200] * 60))) == 12000
    assert cr.render_budget(64) == 3000
    assert cr.render_budget(1) == 180


@pytest.mark.parametrize('status', [429, 401, 403, 503, 200])
def test_partial_provider_failure_preserves_completed_audio(fake_http, monkeypatch, tmp_path, status):
    original_temp = cr.tempfile.TemporaryDirectory
    monkeypatch.setattr(cr.tempfile, 'TemporaryDirectory', lambda **kw: original_temp(dir=tmp_path, **kw))
    fake_http.responses.extend([Response(), Response(b'broken', status=status), Response()])
    with pytest.raises(cr.PartialRenderError) as error:
        cr.render_script('Ryan: first\nVivian: second\nRyan: third', 'en', 'offline-token')
    partial = error.value
    assert partial.audio.startswith(b'ID3')
    assert (partial.completed, partial.total) == (1, 3)
    assert partial.authorization_rejected is (status in (401, 403))
    assert 'offline-token' not in str(partial)
    assert len(fake_http.requests) == 2
    assert not list(tmp_path.iterdir())


def test_preflight_disk_shortage_never_calls_provider(fake_http, monkeypatch):
    monkeypatch.setattr(cr.shutil, 'disk_usage', lambda p: SimpleNamespace(free=1))
    with pytest.raises(cr.ChutesRenderError, match='disk'):
        cr.render_script('Ryan: x', 'en', 'offline-token')
    assert not fake_http.requests


def test_64_line_render_silent_fixtures(fake_http):
    fake_http.responses.extend(Response() for _ in range(64))
    output = cr.render_script('\n'.join(['Ryan: x'] * 64), 'en', 'offline-token')
    assert output.startswith(b'ID3') and len(fake_http.requests) == 64


def test_timeout_after_completed_line_returns_prefix_without_retry(fake_http):
    fake_http.responses.extend([Response(), TimeoutError('private-canary'), Response()])
    with pytest.raises(cr.PartialRenderError) as error:
        cr.render_script('Ryan: first\nVivian: second\nRyan: third', 'en', 'offline-token')
    assert error.value.completed == 1 and error.value.audio.startswith(b'ID3')
    assert 'private-canary' not in str(error.value)
    assert len(fake_http.requests) == 2


def test_auth_rejection_still_propagates_if_partial_encoding_fails(fake_http, monkeypatch):
    fake_http.responses.extend([Response(), Response(status=401)])
    def fail(*args):
        raise cr.ChutesRenderError('audio processing failed')
    monkeypatch.setattr(cr._SceneRenderer, '_concat_wavs', fail)
    with pytest.raises(cr.AuthorizationRejected):
        cr.render_script('Ryan: first\nVivian: second', 'en', 'offline-token')
    assert len(fake_http.requests) == 2
