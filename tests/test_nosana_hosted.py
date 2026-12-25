"""Hosted HTTPS contract, entirely offline; never rent or generate audio."""
import json
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from app import nosana_hosted as web

ORIGIN = 'https://actvoice.xyz'
MARKET = 'An4tqwD3mTzRipAdVxqSNrTtGfiqRh9DSgUjZ86zNrDa'
JOB = 'ACpUJ7AuiKMLqUJ7uvx1xSfiEA9VPzwnZBimqzXfc5cr'
CID = 'Qm' + 'a' * 44
KEY = 'synthetic-user-owned-nosana-key'
PROJECT = {'id': 'scene', 'title': 'Approved speech', 'language': 'en',
           'characters': [{'id': 'ryan', 'name': 'Ryan', 'provider': 'nosana', 'voice': 'Ryan'}],
           'scenes': [{'id': 'one', 'title': 'One', 'ambience': None, 'cues': [],
                       'lines': [{'id': 'l1', 'speaker_id': 'ryan', 'text': 'Approved sentence.'}]}]}


@pytest.fixture
def app(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    def blocked(*a, **k):
        raise AssertionError('Network forbidden')
    monkeypatch.setattr(web.lifecycle.requests.Session, 'request', blocked)
    monkeypatch.setattr(web.lifecycle, 'quote', lambda *a: {'maximum_quoted_usd': '0.55', 'market': MARKET})
    return web.create_app(tmp_path)


def connect(client, key=KEY):
    result = client.get('/nosana/api/session')
    assert result.status_code == 200, result.text
    client.headers.update({'Origin': ORIGIN, 'X-CSRF-Token': result.json()['csrf']})
    assert client.post('/nosana/api/connect', json={'key': key}).status_code == 200
    return result


def preview(client, **extra):
    return client.post('/nosana/api/preview', json={
        'project': PROJECT, 'market': MARKET, 'seconds': 3600, 'cap_usd': '0.60', **extra})


def start(client, review):
    return client.post('/nosana/api/start', json={
        'session_id': review['session_id'], 'approval': review['approval'],
        'consent': 'publish-and-charge-my-nosana-account'})


def test_https_cookie_csrf_no_ambient_and_secrets(app, caplog):
    with TestClient(app, base_url=ORIGIN) as client:
        assert client.get('/nosana/api/status').status_code == 401
        result = connect(client)
        cookie = result.headers['set-cookie']
        assert 'HttpOnly' in cookie and 'Secure' in cookie and 'SameSite=strict' in cookie
        assert web.COOKIE.startswith('__Secure-')
        assert 'Path=/nosana;' in cookie
        assert result.json()['authenticated'] is False
        assert client.get('/nosana/api/session').json()['authenticated'] is True
        assert client.get('/nosana/api/status', headers={'Host': 'evil.example'}).status_code == 403
        assert client.post('/nosana/api/connect', headers={'Origin': 'https://evil.example'}, json={'key': KEY}).status_code == 403
        assert client.post('/nosana/api/connect', headers={'X-CSRF-Token': 'bad'}, json={'key': KEY}).status_code == 403
        assert client.get('/nosana/api/status?key=' + KEY).status_code == 403
        assert client.get('/nosana/api/status', headers={'Sec-Fetch-Site': 'cross-site'}).status_code == 403
        assert client.get('http://actvoice.xyz/nosana/api/status').status_code == 403
        assert client.get('/nosana/api/status').headers['cache-control'] == 'no-store'
        assert client.post('/nosana/api/connect', json={'key': KEY, 'pinata_key': 'no'}).status_code == 400
        assert preview(client).status_code == 200
        for path in app.state.sessions.root.rglob('*'):
            if path.is_file():
                assert KEY.encode() not in path.read_bytes()
        assert KEY not in caplog.text


def test_review_replace_consent_expiry_and_cancel(app):
    with TestClient(app, base_url=ORIGIN) as client:
        connect(client)
        first = preview(client).json()
        second = preview(client, cap_usd='0.70').json()
        assert first['session_id'] != second['session_id']
        assert start(client, first).status_code == 404
        assert client.post('/nosana/api/start', json={**second, 'consent': 'yes'}).status_code == 400
        entry = app.state.sessions.get(client.cookies[web.COOKIE])
        entry.expires = 0
        assert start(client, second).status_code == 409
        assert len(list(entry.root.glob('attempt-*'))) == 1
        assert client.post('/nosana/api/stop', json={'session_id': second['session_id']}).json()['phase'] == 'cancelled'
        assert start(client, second).status_code == 409


@pytest.mark.parametrize('extra', [
    {'cap_usd': '5.01'}, {'cap_usd': 'NaN'}, {'cap_usd': '0'}, {'cap_usd': True},
    {'seconds': 3601.0}, {'seconds': 14401}, {'seconds': 3599}, {'project': []},
    {'endpoint': 'https://evil.example'},
])
def test_caps_and_input(app, extra):
    with TestClient(app, base_url=ORIGIN) as client:
        connect(client)
        assert preview(client, **extra).status_code in {400, 409}
        assert client.get('/nosana/api/status').json()['phase'] == 'idle'


def test_body_limits(app):
    with TestClient(app, base_url=ORIGIN) as client:
        connect(client)
        assert client.post('/nosana/api/connect', content='x' * 100001,
                           headers={'Content-Type': 'application/json'}).status_code == 413
        assert client.post('/nosana/api/connect', content='{}',
                           headers={'Content-Type': 'text/plain'}).status_code == 400
        assert client.post('/nosana/api/connect', content='not-json',
                           headers={'Content-Type': 'application/json'}).status_code == 400


def test_session_isolation_and_download(app):
    with TestClient(app, base_url=ORIGIN) as a:
        connect(a)
        review = preview(a).json()
        entry = app.state.sessions.get(a.cookies[web.COOKIE])
        state = entry.state()
        artifact = entry.directory / 'render' / 'fixture.mp3'
        artifact.parent.mkdir(mode=0o700)
        artifact.write_bytes(b'opaque-uploaded-fixture')
        artifact.chmod(0o600)
        web.lifecycle.save(entry.directory / 'render-receipt.json', {'artifact': {'mp3_path': str(artifact)}})
        state['render_succeeded'] = True
        web.lifecycle.save(entry.directory / 'session.json', state)
        # Same app, separate cookie jar; no nested lifespan (would shut app twice).
        b = TestClient(app, base_url=ORIGIN)
        connect(b, 'other-user-key')
        assert b.get('/nosana/api/status').json()['phase'] == 'idle'
        assert b.post('/nosana/api/stop', json={'session_id': review['session_id']}).status_code == 404
        assert b.get('/nosana/api/download').status_code == 409
        assert a.get('/nosana/api/download').content == b'opaque-uploaded-fixture'
        b.close()


def provider_fixture(monkeypatch, app, client, settlement):
    entry = app.state.sessions.get(client.cookies[web.COOKIE]) if client else None
    calls = []
    def call(self, method, origin, path, body=None, idempotency=None):
        current = entry or next(e for e in app.state.sessions.entries.values() if e.directory.exists())
        state = current.state()
        definition = json.loads(web.lifecycle.private_read(current.directory / 'definition.json'))
        calls.append((method, origin, path))
        if origin == web.lifecycle.PINATA:
            assert self.key == 'synthetic-public-sdk-default'
            assert body == {'pinataContent': definition}
            assert state['publication_phase'] == 'uncertain'
            assert KEY not in json.dumps(body)
            return {'IpfsHash': CID}
        if origin == web.lifecycle.GATEWAY:
            return definition
        if path == '/credits/balance':
            return {'assignedCredits': 10, 'reservedCredits': 0, 'settledCredits': 0}
        if path.startswith('/credits/spending-history'):
            return {'results': [{'total_usd': settlement[0] if state.get('stop_acknowledged') else '0'}]}
        if path == '/jobs/list':
            assert self.key == KEY
            assert state['phase'] == 'launch_uncertain'
            return {'job': JOB, 'credits': {'costUSD': '0.55'}}
        if path.endswith('/stop'):
            assert self.key == KEY
            return {'job': JOB, 'outcome': 'ended'}
        if path == '/jobs/' + JOB:
            return {'market': MARKET, 'ipfsJob': CID, 'state': 2}
        if path.endswith('/node/endpoints'):
            return {'status': 'OFFLINE', 'urls': {}}
        if path.endswith('/node/ops'):
            return {'tts': 'stopped'}
        raise AssertionError((method, origin, path))
    monkeypatch.setattr(web.lifecycle.HTTP, 'call', call)
    monkeypatch.setattr(web.lifecycle, 'kit_publication_key', lambda: 'synthetic-public-sdk-default')
    monkeypatch.setattr(web.lifecycle, 'local_preflight', lambda *a: None)
    monkeypatch.setattr(web.lifecycle, 'wait_ready', lambda *a: None)
    def render(directory, state):
        assert state['hosted_limited'] is True
        audio = directory / 'render' / 'fixture.mp3'
        audio.parent.mkdir(mode=0o700)
        audio.write_bytes(b'opaque-uploaded-fixture')
        audio.chmod(0o600)
        web.lifecycle.save(directory / 'render-receipt.json', {'artifact': {'mp3_path': str(audio)}})
    monkeypatch.setattr(web.lifecycle, 'render', render)
    class InlineProcess:
        def __init__(self, target, args):
            self.target, self.args = target, args
        def start(self):
            self.target(*self.args)
        def is_alive(self):
            return False
        def join(self, timeout=None):
            pass
    monkeypatch.setattr(web.signal, 'signal', lambda *a: None)
    monkeypatch.setattr(web.resource, 'setrlimit', lambda *a: None)
    monkeypatch.setattr(web.multiprocessing, 'get_context', lambda kind: SimpleNamespace(Process=InlineProcess))
    return entry, calls


def test_full_sdk_launch_delayed_settlement_reconcile(app, monkeypatch):
    with TestClient(app, base_url=ORIGIN) as client:
        connect(client)
        settlement = ['0']
        entry, calls = provider_fixture(monkeypatch, app, client, settlement)
        review = preview(client).json()
        assert not calls  # Quote fixture only; no auth/publication until consent.
        assert start(client, review).status_code == 202
        status = client.get('/nosana/api/status').json()
        assert status['phase'] == 'accounting_pending'
        assert status['teardown_verified'] and status['download_ready']
        assert status['billing_verified'] is None
        assert client.get('/nosana/api/download').content == b'opaque-uploaded-fixture'
        assert start(client, review).status_code == 409
        assert preview(client).status_code == 409
        assert client.post('/nosana/api/disconnect', json={}).status_code == 409
        settlement[0] = '0.1'
        result = client.post('/nosana/api/reconcile', json={'session_id': review['session_id']})
        assert result.status_code == 200
        assert result.json()['phase'] == 'stopped_billing_unverified'
        assert client.get('/nosana/api/status').json()['billing_verified'] is False
        assert sum(path == '/jobs/list' for _, _, path in calls) == 1
        assert client.post('/nosana/api/disconnect', json={}).json()['authenticated'] is False
        assert entry.nosana_key == ''
        assert client.get('/nosana/api/download').status_code == 401


@pytest.mark.parametrize('failure', ['unknown_create', 'render_failure', 'interrupt'])
def test_failure_never_relaunches_and_known_job_stops(app, monkeypatch, failure):
    with TestClient(app, base_url=ORIGIN) as client:
        connect(client)
        entry, calls = provider_fixture(monkeypatch, app, client, ['0.1'])
        if failure == 'unknown_create':
            original = web.lifecycle.HTTP.call
            def uncertain(self, method, origin, path, *args, **kwargs):
                if path == '/jobs/list':
                    raise web.lifecycle.Rejected('Create outcome unknown')
                return original(self, method, origin, path, *args, **kwargs)
            monkeypatch.setattr(web.lifecycle.HTTP, 'call', uncertain)
        else:
            def failed(*args):
                if failure == 'interrupt':
                    raise KeyboardInterrupt
                raise RuntimeError('synthetic failure')
            monkeypatch.setattr(web.lifecycle, 'render', failed)
        review = preview(client).json()
        assert start(client, review).status_code == 202
        status = client.get('/nosana/api/status').json()
        assert not status['download_ready']
        assert preview(client).status_code == 409
        assert start(client, review).status_code == 409
        if failure == 'unknown_create':
            assert status['phase'] == 'launch_uncertain'
            assert client.post('/nosana/api/reconcile', json={'session_id': review['session_id']}).status_code == 409
        else:
            assert status['teardown_verified']
            assert any(path.endswith('/stop') for _, _, path in calls)


def test_single_worker_origin_and_session_capacity(app, tmp_path, monkeypatch):
    with pytest.raises(web.lifecycle.Rejected):
        web.create_app(tmp_path)
    with pytest.raises(ValueError):
        web.create_app(tmp_path, origin='http://localhost:8000')
    monkeypatch.setattr(web, 'MAX_SESSIONS', 1)
    with TestClient(app, base_url=ORIGIN) as a:
        connect(a)
        b = TestClient(app, base_url=ORIGIN)
        assert b.get('/nosana/api/session').status_code == 503
        b.close()
        app.state.sessions.owner_pid = -1
        assert a.get('/nosana/api/status').status_code == 503


def test_mount_integration(app):
    parent = FastAPI()
    web.mount_app(parent, app)
    with TestClient(parent, base_url=ORIGIN, follow_redirects=False) as client:
        for path in ('/nosana', '/nosana/', '/nosana?lang=ru', '/nosana?lang=en'):
            page = client.get(path)
            assert page.status_code == 200
            assert '/nosana/nosana_hosted.js' in page.text
            assert 'id="key"' in page.text and 'id="session"' not in page.text
        connect(client)
        entry = app.state.sessions.get(client.cookies[web.COOKIE])
        assert preview(client).status_code == 200
        assert client.get('/nosana/nosana_hosted.js').headers['content-type'].startswith('application/javascript')
        assert client.get('/nosana/nosana_hosted.css').headers['content-type'].startswith('text/css')
        assert client.get('/nosana/nosana_studio.js').status_code == 404
        for path in ('/nosana?key=secret', '/nosana?lang=en&lang=ru', '/nosana?lang=de',
                     '/nosana/nosana_hosted.js?lang=en', '/nosana/api/session?lang=en'):
            assert client.get(path).status_code == 403
    assert entry.nosana_key == '' and entry.approval is None
    # Parent shutdown released both locks, rather than only testing child lifespan.
    with TestClient(web.create_app(app.state.sessions.root), base_url=ORIGIN):
        pass


def test_restart_keeps_consumed_fence_but_never_key(app, tmp_path):
    with TestClient(app, base_url=ORIGIN) as client:
        connect(client)
        review = preview(client).json()
        token = client.cookies[web.COOKIE]
        entry = app.state.sessions.get(token)
        state = entry.state()
        state['hosted_launch_consumed'] = True
        web.lifecycle.save(entry.directory / 'session.json', state)
    reopened = web.create_app(tmp_path)
    with TestClient(reopened, base_url=ORIGIN) as client:
        client.cookies.set(web.COOKIE, token)
        boot = client.get('/nosana/api/session')
        assert not boot.json()['authenticated']
        connect(client)
        assert client.get('/nosana/api/status').json()['phase'] == 'launch_uncertain'
        assert preview(client).status_code == 409
        assert start(client, review).status_code == 409
        assert client.post('/nosana/api/stop', json={'session_id': review['session_id']}).status_code == 409
        assert client.post('/nosana/api/disconnect', json={}).status_code == 409


def test_actual_spawn_rejects_cancelled_before_sdk_fetch(app):
    with TestClient(app, base_url=ORIGIN) as client:
        connect(client)
        review = preview(client).json()
        entry = app.state.sessions.get(client.cookies[web.COOKIE])
        client.post('/nosana/api/stop', json={'session_id': review['session_id']})
        process = web.multiprocessing.get_context('spawn').Process(
            target=web._run, args=(entry.directory, KEY))
        process.start()
        process.join(timeout=10)
        assert not process.is_alive()
        assert process.exitcode == 0
        assert entry.state()['phase'] == 'cancelled'
        assert not entry.state().get('publication_phase')


def test_stop_active_worker_sends_signal_and_returns_status(app, monkeypatch):
    with TestClient(app, base_url=ORIGIN) as client:
        connect(client)
        review = preview(client).json()
        entry = app.state.sessions.get(client.cookies[web.COOKIE])
        signals = []
        class Active:
            pid = 1234567
            def is_alive(self):
                return True
            def join(self, timeout=None):
                assert timeout == 1
        entry.process = Active()
        monkeypatch.setattr(web.os, 'kill', lambda pid, sig: signals.append((pid, sig)))
        result = client.post('/nosana/api/stop', json={'session_id': review['session_id']})
        assert result.json()['phase'] == 'stopping'
        assert signals == [(1234567, web.signal.SIGTERM)]
        entry.process = None  # The fixture has no OS process to shut down.


def test_emergency_rate_reserve_and_worker_cap(app, monkeypatch):
    with TestClient(app, base_url=ORIGIN) as client:
        connect(client)
        review = preview(client).json()
        entry = app.state.sessions.get(client.cookies[web.COOKIE])
        monkeypatch.setattr(web, 'MAX_ACTIVE', 0)
        assert start(client, review).status_code == 429
        entry.calls = [web.time.monotonic()] * 60
        assert client.get('/nosana/api/status').status_code == 429
        assert client.post('/nosana/api/stop', json={'session_id': review['session_id']}).status_code == 200


def test_expired_session_blocks_spending_not_emergency_controls(app):
    with TestClient(app, base_url=ORIGIN) as client:
        connect(client)
        review = preview(client).json()
        entry = app.state.sessions.get(client.cookies[web.COOKIE])
        entry.created -= web.SESSION_SECONDS + 1
        assert preview(client).status_code == 401
        assert start(client, review).status_code == 401
        assert client.get('/nosana/api/status').status_code == 200
        assert client.post('/nosana/api/stop', json={'session_id': review['session_id']}).status_code == 200


def test_download_path_escape_is_rejected(app, tmp_path):
    with TestClient(app, base_url=ORIGIN) as client:
        connect(client)
        preview(client)
        entry = app.state.sessions.get(client.cookies[web.COOKIE])
        state = entry.state()
        state['render_succeeded'] = True
        web.lifecycle.save(entry.directory / 'session.json', state)
        web.lifecycle.save(entry.directory / 'render-receipt.json',
                           {'artifact': {'mp3_path': str(tmp_path / 'outside.mp3')}})
        assert client.get('/nosana/api/download').status_code == 409


def test_same_account_unresolved_attempt_blocks_parallel_rental(app):
    with TestClient(app, base_url=ORIGIN) as a:
        connect(a)
        preview(a)
        entry = app.state.sessions.get(a.cookies[web.COOKIE])
        state = entry.state()
        state['hosted_launch_consumed'] = True
        web.lifecycle.save(entry.directory / 'session.json', state)
        b = TestClient(app, base_url=ORIGIN)
        connect(b)
        review = preview(b).json()
        assert start(b, review).status_code == 409
        b.close()


def test_duplicate_cookies_headers_and_json_are_rejected(app, caplog):
    with TestClient(app, base_url=ORIGIN) as client:
        connect(client)
        token = client.cookies[web.COOKIE]
        for cookies in (f'{web.COOKIE}={token}; {web.COOKIE}={token}',
                        f'{web.COOKIE}=wrong; {web.COOKIE}={token}'):
            assert client.get('/nosana/api/session', headers={'Cookie': cookies}).status_code == 403
        assert client.get('/nosana/api/session', headers=[
            ('Cookie', f'{web.COOKIE}={token}'), ('Cookie', f'{web.COOKIE}={token}')]).status_code == 403
        for header, value in (('Origin', ORIGIN), ('Host', 'actvoice.xyz'),
                              ('X-CSRF-Token', client.headers['x-csrf-token']),
                              ('Content-Type', 'application/json')):
            assert client.post('/nosana/api/connect', content='{"key":"' + KEY + '"}',
                headers=[(header, value), (header, value)]).status_code == 403
        duplicate = '{"key":"' + KEY + '","key":"other"}'
        result = client.post('/nosana/api/connect', content=duplicate,
                             headers={'Content-Type': 'application/json'})
        assert result.status_code == 400 and KEY not in result.text
        assert KEY not in caplog.text and duplicate not in caplog.text


def test_sensitive_provider_errors_do_not_echo_or_log_key_or_body(app, monkeypatch, caplog):
    import logging
    caplog.set_level(logging.INFO)
    secret_script = 'Private dialogue canary, never an exception payload.'
    def failure(*args):
        raise RuntimeError(KEY + secret_script)
    with TestClient(app, base_url=ORIGIN) as client:
        connect(client)
        monkeypatch.setattr(web.lifecycle, 'quote', failure)
        project = json.loads(json.dumps(PROJECT))
        project['scenes'][0]['lines'][0]['text'] = secret_script
        result = preview(client, project=project)
        assert result.status_code == 500
        assert KEY not in result.text and secret_script not in result.text
        assert KEY not in caplog.text and secret_script not in caplog.text


def test_state_root_environment_is_required_private_and_explicit(tmp_path, monkeypatch):
    monkeypatch.delenv('ACTVOICE_NOSANA_STATE', raising=False)
    with pytest.raises(ValueError, match='ACTVOICE_NOSANA_STATE'):
        web.create_app()
    tmp_path.chmod(0o700)
    monkeypatch.setenv('ACTVOICE_NOSANA_STATE', str(tmp_path))
    app = web.create_app()
    with TestClient(app, base_url=ORIGIN):
        assert app.state.sessions.root == tmp_path
    insecure = tmp_path / 'insecure'
    insecure.mkdir(mode=0o755)
    insecure.chmod(0o755)
    monkeypatch.setenv('ACTVOICE_NOSANA_STATE', str(insecure))
    with pytest.raises(web.lifecycle.Rejected):
        web.create_app()


def test_one_active_worker_rejects_another_account_before_consuming_approval(app):
    with TestClient(app, base_url=ORIGIN) as a:
        connect(a)
        preview(a)
        entry = app.state.sessions.get(a.cookies[web.COOKIE])
        class Active:
            def is_alive(self):
                return True
        entry.process = Active()
        b = TestClient(app, base_url=ORIGIN)
        try:
            connect(b, 'other-account')
            review = preview(b).json()
            assert start(b, review).status_code == 429
            other = app.state.sessions.get(b.cookies[web.COOKIE])
            assert other.approval == review['approval']
            assert not other.state().get('hosted_launch_consumed')
        finally:
            entry.process = None
            b.close()


def test_parent_shutdown_stops_worker_and_clears_keys(app, monkeypatch):
    parent = FastAPI()
    web.mount_app(parent, app)
    signals = []
    class Active:
        pid = 1234567
        alive = True
        def is_alive(self):
            return self.alive
        def join(self, timeout=None):
            assert timeout == 90
            self.alive = False
    monkeypatch.setattr(web.os, 'kill', lambda pid, sig: signals.append((pid, sig)))
    with TestClient(parent, base_url=ORIGIN) as client:
        connect(client)
        preview(client)
        entry = app.state.sessions.get(client.cookies[web.COOKIE])
        entry.process = Active()
    assert signals == [(1234567, web.signal.SIGTERM)]
    assert entry.nosana_key == '' and entry.approval is None
    with TestClient(web.create_app(app.state.sessions.root), base_url=ORIGIN):
        pass


def test_shutdown_does_not_release_instance_fence_while_worker_alive(app, monkeypatch):
    signals = []
    class Pending:
        pid = 1234567
        alive = True
        def is_alive(self):
            return self.alive
        def join(self, timeout=None):
            assert timeout == 90
    monkeypatch.setattr(web.os, 'kill', lambda pid, sig: signals.append((pid, sig)))
    with pytest.raises(RuntimeError, match='teardown pending'):
        with TestClient(app, base_url=ORIGIN) as client:
            connect(client)
            preview(client)
            entry = app.state.sessions.get(client.cookies[web.COOKIE])
            entry.process = Pending()
    assert signals == [(1234567, web.signal.SIGTERM)]
    assert entry.nosana_key == '' and entry.approval is None
    try:
        with pytest.raises(web.lifecycle.Rejected):
            web.create_app(app.state.sessions.root)
    finally:
        entry.process.alive = False
        app.state.sessions.close()
