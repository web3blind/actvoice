"""Offline BYOK contract tests. Never use real keys, inference or application data."""
import asyncio
import io
import json
import re
import socket
import sqlite3
import threading
import wave
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from app import chutes_hosted as hosted
from app import chutes_render as renderer

CANARY = 'cpk_' + 'a' * 32 + '.' + 'b' * 32 + '.' + 'C' * 32
TEXT = 'Ryan: Hello.\nVivian: Привет.'


@pytest.fixture
def app(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    monkeypatch.setenv('ACTVOICE_CHUTES_BYOK_ENABLE', '1')
    monkeypatch.setenv('ACTVOICE_CHUTES_BYOK_STATE', str(tmp_path))
    def forbidden(*args, **kwargs):
        raise AssertionError('Network is forbidden in offline tests')
    monkeypatch.setattr(socket, 'create_connection', forbidden)
    monkeypatch.setattr(socket, 'getaddrinfo', forbidden)
    return hosted.create_app()


def start(client):
    response = client.get('/chutes')
    assert response.status_code == 200
    return {'Origin': hosted.ORIGIN, 'X-CSRF-Token': re.search(
        'name="csrf" content="([^"]+)"', response.text)[1]}


def quote(client, headers, text=TEXT):
    result = client.post('/chutes/preview', headers=headers, json={'text': text, 'language': 'en'})
    assert result.status_code == 200, result.text
    return result.json()


def body(nonce, key=CANARY):
    return {'nonce': nonce, 'api_key': key, 'key_scope': 'my-temporary-invocation-only-key',
            'consent': 'approve-exact-scene-and-charge-my-chutes-account'}


def test_preview_is_unpaid_exact_and_key_never_retained(app, tmp_path, monkeypatch, caplog):
    calls = []
    def render(text, lang, key):
        calls.append((text, lang, key))
        return b'ID3fixture'
    monkeypatch.setattr(hosted, 'render_script', render)
    with TestClient(app, base_url=hosted.ORIGIN) as client:
        h = start(client)
        q = quote(client, h)
        assert calls == []
        assert q['text'] == TEXT and q['language'] == 'en' and q['calls'] == 2
        assert q['total_usd'] is None
        assert q['tariff']['kind'] == 'estimate'
        result = client.post('/chutes/render', headers=h, json=body(q['nonce']))
        assert result.status_code == 200 and result.content == b'ID3fixture'
        assert result.headers['content-disposition'] == 'attachment; filename="scene.mp3"'
        assert calls == [(TEXT, 'en', CANARY)]
        assert client.post('/chutes/render', headers=h, json=body(q['nonce'])).status_code == 409
        assert client.post('/chutes/render', headers=h, json={**body(q['nonce']), 'text': 'Ryan: changed'}).status_code == 400
    assert CANARY not in caplog.text
    for path in tmp_path.iterdir():
        assert CANARY.encode() not in path.read_bytes()
        assert TEXT.encode() not in path.read_bytes()
    with sqlite3.connect(tmp_path / 'usage.sqlite3') as db:
        assert db.execute('select count(*) from usage').fetchone()[0] == 1
        assert db.execute('select count(*) from active').fetchone()[0] == 0


@pytest.mark.parametrize('change', [
    {'Origin': 'https://evil.example'}, {'Origin': 'null'}, {'X-CSRF-Token': 'wrong'},
    {'Content-Type': 'text/plain'}, {'Sec-Fetch-Site': 'cross-site'}, {'Host': 'evil.example'},
])
def test_cross_origin_csrf_and_host_rejected_before_render(app, monkeypatch, change):
    monkeypatch.setattr(hosted, 'render_script', lambda *args: pytest.fail('must not render'))
    with TestClient(app, base_url=hosted.ORIGIN) as client:
        h = start(client)
        q = quote(client, h)
        result = client.post('/chutes/render', headers={**h, **change}, json=body(q['nonce']))
        assert result.status_code == 403
        assert CANARY not in result.text
        assert result.headers['cache-control'] == 'no-store'
        assert "frame-ancestors 'none'" in result.headers['content-security-policy']


def test_http_query_root_docs_and_static_boundaries(app):
    with TestClient(app, base_url=hosted.ORIGIN) as client:
        assert client.get('/').status_code == 403
        assert client.get('/docs').status_code == 403
        assert client.get('/chutes?api_key=canary').status_code == 403
        for lang in ('ru', 'en'):
            assert client.get('/chutes?lang=' + lang).status_code == 200
        assert client.get('/chutes?lang=ru&lang=en').status_code == 403
        assert client.get('/chutes/assets/chutes_hosted.js?lang=en').status_code == 403
        assert client.get('/chutes/unknown').status_code == 404
        assert client.get('http://actvoice.xyz/chutes').status_code == 403
        page = client.get('/chutes')
        cookie = page.headers['set-cookie']
        assert 'HttpOnly' in cookie and 'Secure' in cookie and 'SameSite=strict' in cookie
        assert 'Path=/chutes' in cookie
        for path in ['/chutes', '/chutes/assets/chutes_hosted.js', '/chutes/assets/chutes_hosted.css']:
            response = client.get(path)
            assert response.status_code == 200
            assert response.headers['cache-control'] == 'no-store'
            assert response.headers['x-content-type-options'] == 'nosniff'
            assert 'unsafe-inline' not in response.headers['content-security-policy']
        assert 'access-control-allow-origin' not in page.headers


@pytest.mark.parametrize('data', [
    {'api_key': 'admin-secret'}, {'consent': ''}, {'key_scope': ''},
    {'api_key': 'cak_oauth'}, {'api_key': CANARY + '\r\nX-Header: value'}, {'nonce': 'forged'},
    {'nonce': 'подделка'},
])
def test_keys_consent_and_nonce_are_not_implicitly_accepted(app, monkeypatch, data):
    monkeypatch.setattr(hosted, 'render_script', lambda *args: pytest.fail('must not render'))
    with TestClient(app, base_url=hosted.ORIGIN) as client:
        h = start(client)
        q = quote(client, h)
        assert client.post('/chutes/render', headers=h, json={**body(q['nonce']), **data}).status_code in (400, 409)


def test_duplicate_fields_size_types_and_utf8_errors_are_sanitized(app):
    with TestClient(app, base_url=hosted.ORIGIN) as client:
        h = {**start(client), 'Content-Type': 'application/json'}
        for raw in [b'{"text":"Ryan: x","text":"Ryan: y","language":"en"}',
                    json.dumps({'text': '\ud800', 'language': 'en'}).encode(),
                    b'\xff', b'{"text":2,"language":"en"}', b'[]']:
            response = client.post('/chutes/preview', headers=h, content=raw)
            assert response.status_code == 400
        assert client.post('/chutes/preview', headers=h, content=b'x' * 100001).status_code == 413


def test_replacement_expiry_cross_session_reload_and_disconnect(app, monkeypatch):
    monkeypatch.setattr(hosted, 'render_script', lambda *args: pytest.fail('must not render'))
    now = hosted.time.monotonic()
    # Patch the module's time object, not global time used by asyncio/httpx.
    class Clock:
        @staticmethod
        def monotonic(): return now
    monkeypatch.setattr(hosted, 'time', Clock)
    with TestClient(app, base_url=hosted.ORIGIN) as client:
        h = start(client)
        q = quote(client, h)
        now += 2
        q2 = quote(client, h, 'Ryan: Changed.')
        assert client.post('/chutes/render', headers=h, json=body(q['nonce'])).status_code == 409
        cookies = dict(client.cookies)
        client.cookies.clear()
        h2 = start(client)
        assert client.post('/chutes/render', headers=h2, json=body(q2['nonce'])).status_code == 409
        client.cookies.clear()
        client.cookies.update(cookies)
        now += 181
        assert client.post('/chutes/render', headers=h, json=body(q2['nonce'])).status_code == 409
        q3 = quote(client, h)
        client.get('/chutes')
        assert client.post('/chutes/render', headers=h, json=body(q3['nonce'])).status_code == 409
        assert client.post('/chutes/disconnect', headers=h, json={}).status_code == 204
        assert client.post('/chutes/preview', headers=h, json={'text': TEXT, 'language': 'en'}).status_code == 401


@pytest.mark.parametrize('failure', ['partial', 'auth', 'unknown', 'finish'])
def test_partial_rejection_uncertainty_never_replay(app, tmp_path, monkeypatch, failure):
    calls = []
    def render(*args):
        calls.append(1)
        if failure == 'partial':
            raise hosted.PartialRenderError(b'ID3partial', 1, 2, True)
        if failure == 'auth':
            raise hosted.AuthorizationRejected('remote response must not leak')
        if failure == 'unknown':
            raise RuntimeError(CANARY)
        return b'ID3fixture'
    monkeypatch.setattr(hosted, 'render_script', render)
    if failure == 'finish':
        def finish(*args): raise sqlite3.OperationalError('unavailable')
        monkeypatch.setattr(hosted.Allowance, 'finish', finish)
    with TestClient(app, base_url=hosted.ORIGIN) as client:
        h = start(client)
        q = quote(client, h)
        result = client.post('/chutes/render', headers=h, json=body(q['nonce']))
        assert result.status_code == {'partial': 200, 'auth': 401, 'unknown': 502, 'finish': 200}[failure]
        if failure == 'partial':
            assert result.headers['x-actvoice-result'] == 'partial'
            assert result.headers['x-actvoice-completed-lines'] == '1'
            assert result.content == b'ID3partial'
        assert CANARY.encode() not in result.content
        assert client.post('/chutes/render', headers=h, json=body(q['nonce'])).status_code == 409
        assert calls == [1]
    with sqlite3.connect(tmp_path / 'usage.sqlite3') as db:
        assert db.execute('select count(*) from active').fetchone()[0] == (1 if failure == 'finish' else 0)


def test_same_account_cooldown_shared_across_keys(app, monkeypatch):
    monkeypatch.setattr(hosted, 'render_script', lambda *args: b'ID3fixture')
    with TestClient(app, base_url=hosted.ORIGIN) as client:
        h = start(client)
        q = quote(client, h)
        assert client.post('/chutes/render', headers=h, json=body(q['nonce'])).status_code == 200
        client.cookies.clear()
        h = start(client)
        q = quote(client, h)
        # Distinct key id and secret; SAME provider-account component.
        other = CANARY.replace('a' * 32, 'd' * 32).replace('C' * 32, 'E' * 32)
        assert client.post('/chutes/render', headers=h, json=body(q['nonce'], other)).status_code == 409


def test_one_worker_and_private_state_required(app, tmp_path, monkeypatch):
    with TestClient(app, base_url=hosted.ORIGIN):
        with pytest.raises(RuntimeError, match='one BYOK worker'):
            hosted.create_app()
    # Normal shutdown releases lock.
    with TestClient(hosted.create_app(), base_url=hosted.ORIGIN):
        pass
    tmp_path.chmod(0o755)
    with pytest.raises(RuntimeError, match='private state'):
        hosted.create_app()
    monkeypatch.delenv('ACTVOICE_CHUTES_BYOK_ENABLE')
    with pytest.raises(RuntimeError, match='disabled'):
        hosted.create_app()


def test_global_concurrency_and_no_overlap(app, monkeypatch):
    release = threading.Event()
    started = threading.Event()
    running = []
    def render(text, language, key):
        running.append(key)
        if len(running) == 2: started.set()
        assert release.wait(10)
        return b'ID3fixture'
    monkeypatch.setattr(hosted, 'render_script', render)
    with TestClient(app, base_url=hosted.ORIGIN) as client:
        prepared = []
        for account in 'bde':
            client.cookies.clear()
            h = start(client)
            q = quote(client, h)
            prepared.append((h, dict(client.cookies), q, CANARY.replace('b' * 32, account * 32)))
        def invoke(item):
            h, cookies, q, key = item
            return client.post('/chutes/render', headers=h, cookies=cookies, json=body(q['nonce'], key))
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(invoke, p) for p in prepared[:2]]
            try:
                assert started.wait(10)
                assert invoke(prepared[2]).status_code == 409
                assert len(running) == 2
            finally:
                release.set()
            assert [f.result().status_code for f in futures] == [200, 200]


def test_disconnected_caller_cannot_release_running_reservation(app, monkeypatch, tmp_path):
    import httpx
    started, release, completed = threading.Event(), threading.Event(), threading.Event()
    def render(*args):
        started.set()
        assert release.wait(10)
        completed.set()
        return b'ID3fixture'
    monkeypatch.setattr(hosted, 'render_script', render)
    async def journey():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=hosted.ORIGIN) as client:
            page = await client.get('/chutes')
            token = re.search('name="csrf" content="([^"]+)"', page.text)
            assert token is not None
            headers = {'Origin': hosted.ORIGIN, 'X-CSRF-Token': token[1]}
            q = (await client.post('/chutes/preview', headers=headers,
                                  json={'text': TEXT, 'language': 'en'})).json()
            task = asyncio.create_task(client.post('/chutes/render', headers=headers, json=body(q['nonce'])))
            try:
                assert await asyncio.to_thread(started.wait, 5)
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
                with sqlite3.connect(tmp_path / 'usage.sqlite3') as db:
                    assert db.execute('select count(*) from active').fetchone()[0] == 1
                assert (await client.post('/chutes/render', headers=headers, json=body(q['nonce']))).status_code == 409
            finally:
                release.set()
            assert await asyncio.to_thread(completed.wait, 5)
            # Yield until the supervised task has finalized accounting.
            for _ in range(50):
                with sqlite3.connect(tmp_path / 'usage.sqlite3') as db:
                    if db.execute('select count(*) from active').fetchone()[0] == 0:
                        break
                await asyncio.sleep(.01)
            else:
                pytest.fail('reservation was not released after completed invocation')
    with TestClient(app, base_url=hosted.ORIGIN) as client:
        client.portal.call(journey)


def test_shared_oauth_reservations_fail_closed(app, monkeypatch, tmp_path):
    monkeypatch.setattr(hosted, 'render_script', lambda *args: pytest.fail('must not render'))
    with sqlite3.connect(tmp_path / 'usage.sqlite3') as db:
        db.executemany('insert into active values (?, ?)', [('oauth-owner-1', 'orphan-1'), ('oauth-owner-2', 'orphan-2')])
    with TestClient(app, base_url=hosted.ORIGIN) as client:
        headers = start(client)
        q = quote(client, headers)
        result = client.post('/chutes/render', headers=headers, json=body(q['nonce']))
        assert result.status_code == 409
    with sqlite3.connect(tmp_path / 'usage.sqlite3') as db:
        assert db.execute('select count(*) from active').fetchone()[0] == 2


def test_actual_backend_fixed_chutes_transport_and_encoder(app, monkeypatch, tmp_path):
    raw = io.BytesIO()
    with wave.open(raw, 'wb') as stream:
        stream.setparams((1, 2, 24000, 0, 'NONE', 'not compressed'))
        stream.writeframes(b'\0' * 2400)
    silent_wav = raw.getvalue()
    calls = []
    class Reply:
        status = 200
        def __init__(self): self.stream = io.BytesIO(silent_wav)
        def getheader(self, name, default=None):
            return {'Content-Type': 'audio/wav', 'Content-Length': str(len(silent_wav))}.get(name, default)
        def read1(self, size): return self.stream.read(size)
        def close(self): pass
    class Connection:
        sock = None
        def __init__(self, host, timeout):
            assert host == 'vonkaiser-audiodojo.chutes.ai'
            assert 0 < timeout <= 40
        def request(self, method, path, body, headers):
            assert method == 'POST' and path == '/tts/qwen3custom'
            assert headers['Authorization'] == 'Bearer ' + CANARY
            calls.append(json.loads(body))
        def getresponse(self): return Reply()
        def close(self): pass
    monkeypatch.setattr(renderer.http.client, 'HTTPSConnection', Connection)
    with TestClient(app, base_url=hosted.ORIGIN) as client:
        h = start(client)
        q = quote(client, h)
        result = client.post('/chutes/render', headers=h, json=body(q['nonce']))
        assert result.status_code == 200
        assert result.content.startswith(b'ID3')
        assert [x['text'] for x in calls] == ['Hello.', 'Привет.']
        assert [x['speaker'] for x in calls] == ['Ryan', 'Vivian']
        assert all(x['language'] == 'English' and x['instruct'] is None for x in calls)
    assert not list(tmp_path.glob('actvoice-chutes-*'))
