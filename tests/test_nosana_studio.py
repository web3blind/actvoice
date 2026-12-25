"""Offline website-to-lifecycle tests. No rental, inference or audio generation."""
import json
import time

from fastapi.testclient import TestClient
import pytest

from app import nosana_studio as web

ORIGIN = 'http://127.0.0.1:8766'
TOKEN = 'local-session-' + 'x' * 40
MARKET = 'An4tqwD3mTzRipAdVxqSNrTtGfiqRh9DSgUjZ86zNrDa'
JOB = 'ACpUJ7AuiKMLqUJ7uvx1xSfiEA9VPzwnZBimqzXfc5cr'
CID = 'Qm' + 'a' * 44
PROJECT = {'id': 'scene', 'title': 'Approved speech', 'language': 'en',
           'characters': [{'id': 'ryan', 'name': 'Ryan', 'provider': 'nosana', 'voice': 'Ryan'}],
           'scenes': [{'id': 'one', 'title': 'One', 'ambience': None, 'cues': [],
                       'lines': [{'id': 'l1', 'speaker_id': 'ryan', 'text': 'Approved sentence.'}]}]}


@pytest.fixture
def client(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    def blocked(*a, **k):
        raise AssertionError('Network forbidden')
    monkeypatch.setattr(web.lifecycle.requests.Session, 'request', blocked)
    monkeypatch.setattr(web.lifecycle, 'quote', lambda *a: {'maximum_quoted_usd': '0.55', 'market': MARKET})
    app = web.create_app(tmp_path, 'synthetic-nosana', 'synthetic-pinata', TOKEN)
    with TestClient(app, base_url=ORIGIN, headers={'X-ActVoice-Session': TOKEN, 'Origin': ORIGIN}) as c:
        c.companion = app.state.companion
        yield c


def preview(client, **extra):
    return client.post('/nosana/api/preview', json={
        'project': PROJECT, 'market': MARKET, 'seconds': 3600, 'cap_usd': '0.60', **extra})


def test_isolation_origins_body_and_secrets(client):
    assert client.get('/nosana/api/status', headers={'X-ActVoice-Session': 'other'}).status_code == 401
    assert client.get('/nosana/api/status', headers={'Host': 'evil.example'}).status_code == 403
    assert client.post('/nosana/api/preview', headers={'Origin': 'https://evil.example'}, json={}).status_code == 403
    assert preview(client, endpoint='http://localhost/secret').status_code == 400
    assert preview(client, cap_usd='0.1').status_code == 400
    p = preview(client)
    assert p.status_code == 200, p.text
    for path in client.companion.root.rglob('*'):
        if path.is_file():
            assert b'synthetic-nosana' not in path.read_bytes()
            assert b'synthetic-pinata' not in path.read_bytes()
    status = client.get('/nosana/api/status')
    assert 'approval' not in status.json()
    assert status.headers['cache-control'] == 'no-store'
    assert client.get('/nosana/api/download').status_code == 409
    assert preview(client).status_code == 409


def test_approval_cancel_restart_no_replay(client):
    p = preview(client).json()
    assert client.post('/nosana/api/start', json={
        'session_id': p['session_id'], 'approval': p['approval'], 'consent': 'yes'}).status_code == 409
    assert client.post('/nosana/api/stop', json={'session_id': 'another'}).status_code == 404
    assert client.post('/nosana/api/stop', json={'session_id': p['session_id']}).json()['phase'] == 'cancelled'
    assert client.post('/nosana/api/start', json={
        'session_id': p['session_id'], 'approval': p['approval'],
        'consent': 'publish-and-charge-my-nosana-account'}).status_code == 409
    assert preview(client).status_code == 409


def test_expired_approval(client):
    p = preview(client).json()
    client.companion.expires = 0
    assert client.post('/nosana/api/start', json={
        'session_id': p['session_id'], 'approval': p['approval'],
        'consent': 'publish-and-charge-my-nosana-account'}).status_code == 409


@pytest.mark.parametrize('render_failure', [False, True, 'interrupt'])
def test_automatic_fixed_lifecycle_and_download(client, monkeypatch, render_failure):
    s = web.lifecycle
    directory = client.companion.directory
    def call(self, method, origin, path, body=None, idempotency=None):
        state = json.loads(s.private_read(directory / 'session.json'))
        definition = json.loads(s.private_read(directory / 'definition.json'))
        if origin == s.PINATA:
            assert self.key == 'synthetic-pinata'
            assert body == {'pinataContent': definition}
            assert state['publication_phase'] == 'uncertain'
            return {'IpfsHash': CID}
        if origin == s.GATEWAY:
            return definition
        if path == '/credits/balance':
            return {'assignedCredits': 10, 'reservedCredits': 0, 'settledCredits': 0}
        if path.startswith('/credits/spending-history'):
            return {'results': [{'total_usd': '0.1' if state.get('stop_acknowledged') else '0'}]}
        if path == '/jobs/list':
            assert self.key == 'synthetic-nosana'
            assert state['phase'] == 'launch_uncertain'
            return {'job': JOB, 'credits': {'costUSD': '0.55'}}
        if path.endswith('/stop'):
            return {'job': JOB, 'outcome': 'ended'}
        if path == '/jobs/' + JOB:
            return {'market': MARKET, 'ipfsJob': CID, 'state': 2}
        if path.endswith('/node/endpoints'):
            return {'status': 'OFFLINE', 'urls': {}}
        if path.endswith('/node/ops'):
            return {'tts': 'stopped'}
        raise AssertionError((method, origin, path))
    monkeypatch.setattr(s.HTTP, 'call', call)
    monkeypatch.setattr(s, 'local_preflight', lambda *a: None)
    monkeypatch.setattr(s, 'wait_ready', lambda *a: None)
    def render(directory, state):
        if render_failure == 'interrupt':
            raise KeyboardInterrupt
        if render_failure:
            raise RuntimeError('Synthetic render failure')
        # Opaque transfer fixture, deliberately NOT generated or claimed valid audio.
        audio = directory / 'render' / 'fixture.mp3'
        audio.parent.mkdir(mode=0o700)
        audio.write_bytes(b'opaque-uploaded-fixture')
        audio.chmod(0o600)
        s.save(directory / 'render-receipt.json', {'artifact': {'mp3_path': str(audio)}})
    monkeypatch.setattr(s, 'render', render)
    import signal
    from types import SimpleNamespace
    class InlineProcess:
        def __init__(self, target, args):
            self.target, self.args = target, args
        def start(self):
            self.target(*self.args)
        def join(self, timeout=None):
            pass
        def is_alive(self):
            return False
    monkeypatch.setattr(web.signal, 'signal', lambda *args: None)
    monkeypatch.setattr(web.multiprocessing, 'get_context', lambda kind: SimpleNamespace(Process=InlineProcess))
    p = preview(client).json()
    body = {'session_id': p['session_id'], 'approval': p['approval'],
            'consent': 'publish-and-charge-my-nosana-account'}
    assert client.post('/nosana/api/start', json=body).status_code == 202
    client.companion.process.join(timeout=10)
    assert not client.companion.running()
    status = client.get('/nosana/api/status').json()
    assert status['phase'] == 'stopped_billing_unverified', status
    assert status['teardown_verified']
    assert status['download_ready'] is (not render_failure)
    audio = client.get('/nosana/api/download')
    if render_failure:
        assert audio.status_code == 409
    else:
        assert audio.content == b'opaque-uploaded-fixture'
    assert client.post('/nosana/api/start', json=body).status_code == 409


def test_spawn_worker_rejects_consumed_state_without_network(client):
    p = preview(client).json()
    client.post('/nosana/api/stop', json={'session_id': p['session_id']})
    process = web.multiprocessing.get_context('spawn').Process(
        target=web._run, args=(client.companion.directory, 'synthetic-nosana', 'synthetic-pinata'))
    process.start()
    process.join(timeout=10)
    assert not process.is_alive()
    assert process.exitcode == 0
    assert client.companion.state()['phase'] == 'cancelled'


def test_unknown_create_blocks_new_attempt_and_download(client, monkeypatch):
    p = preview(client).json()
    state = client.companion.state()
    state['phase'] = 'launch_uncertain'
    web.lifecycle.save(client.companion.directory / 'session.json', state)
    assert client.post('/nosana/api/stop', json={'session_id': p['session_id']}).status_code == 409
    assert preview(client).status_code == 409
    assert client.get('/nosana/api/download').status_code == 409
