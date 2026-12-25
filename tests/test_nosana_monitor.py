import importlib.util
import json
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location('nosana_monitor', Path(__file__).parents[1] / 'scripts/nosana_monitor.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
JOB = 'CYF6uQ1LpdL4kxNhE6jo1pqwFqwyQt893wgoHhkAEZr8'
CID = 'Qmbt21qViB6t7Nhn8W6NNhU5vVs1bJzxhuzhJ7YkpLpg7b'
PIN = dict(job=JOB, cid=CID, market='FNchga9tXmcQU1DXCWapysjMCgUioiY6vQAb38Ts612K', project='EPwfezs5wLii6AZb1gEE6DicxF1NTXyEinpPosAKyiPi', node='APHuaTvhCQtKuQ2ZvZaX46pNp9BTQNBBtZpSYtGY5Snw')
PUBLIC = dict(address=JOB, ipfsJob=CID, market=PIN['market'], project=PIN['project'], node=PIN['node'], state=2)


def frame(message, **kw):
    return json.dumps(dict(path='flog', data=json.dumps(dict(opId='tts', type='container', message=message, **kw))))


@pytest.mark.parametrize('stage', sorted(m.STAGES))
def test_exact_markers(stage):
    assert m.marker(frame('ACTVOICE_DIAG=' + stage + '\n')) == {'marker': 'ACTVOICE_DIAG=' + stage}


@pytest.mark.parametrize('text', ['secret ACTVOICE_DIAG=boot', 'ACTVOICE_DIAG=boot secret', 'ACTVOICE_DIAG=unknown', 'ACTVOICE_DIAG=boot\nsecret', 'ACTVOICE_DIAG=BOOT', 'ACTVOICE_DIAG=boot\x1b[0m', '', 'ACTVOICE_DIAG=boot\nACTVOICE_DIAG=cuda_ok'])
def test_redacts_nonmarkers(text):
    assert m.marker(frame(text)) is None


def test_wrong_operation_and_frame():
    assert m.marker(frame('ACTVOICE_DIAG=boot').replace('tts', 'other')) is None
    assert m.marker('{"data": "secret"}') is None
    assert m.marker('not json secret') is None
    assert m.marker(frame('ACTVOICE_DIAG=boot').replace('container', 'info')) is None


@pytest.mark.parametrize('field', list(PIN))
def test_identity_mismatch_fails(field):
    pin = PIN | {field: '1' * 32}
    with pytest.raises(m.Rejected):
        m.verify_job(PUBLIC, pin)


def test_session_pin():
    assert m.pins(PIN, **PIN) == PIN
    with pytest.raises(m.Rejected):
        m.pins(PIN | {'job': '1' * 32}, **PIN)


def test_snapshot_projects_safe_fields(monkeypatch):
    calls = []
    def get(url, key=None):
        calls.append((url, key))
        if url.startswith(m.INDEX): return 200, PUBLIC | {'secret': 'canary'}
        if url.endswith('/ops'): return 200, {'tts': 'running', 'secret': 'canary'}
        if url.endswith('/endpoints'): return 200, {'status': 'ONLINE', 'urls': {'secret': 'canary'}}
        return 503, {'secret': 'canary'}
    monkeypatch.setattr(m, 'get', get)
    out = m.snapshot(PIN, 'test-key')
    assert out['tts_status'] == 'running' and out['ready'] is False
    assert out['health_http'] == 503
    assert 'canary' not in json.dumps(out)
    assert all(key is None or url.startswith(m.CM) for url, key in calls)


def test_no_authenticated_calls_after_mismatch(monkeypatch):
    calls = []
    def get(url, key=None):
        calls.append(url)
        return 200, PUBLIC | {'node': '1' * 32}
    monkeypatch.setattr(m, 'get', get)
    with pytest.raises(m.Rejected): m.snapshot(PIN, 'test-key')
    assert calls == [m.INDEX + '/jobs/' + JOB]


def test_closed_request_surface():
    for url in ['https://evil.example/', m.CM + '/jobs/' + JOB + '/stop', m.CM + '/jobs/' + JOB + '/node/results']:
        with pytest.raises(m.Rejected): m.get(url)
    with pytest.raises(m.Rejected): m.get(m.ingress(JOB) + '/healthz', 'key')


def test_private_file_and_cli_no_secret_output(tmp_path, monkeypatch, capsys):
    path = tmp_path / 'session.json'
    path.write_text(json.dumps(PIN))
    path.chmod(0o600)
    assert json.loads(m.private_read(path)) == PIN
    def fail(*args): raise RuntimeError('CANARY_SECRET')
    monkeypatch.setattr(m, 'snapshot', fail)
    args = ['--session', str(path)]
    for k, v in PIN.items(): args += ['--' + k, v]
    assert m.main(args) == 2
    assert 'CANARY_SECRET' not in capsys.readouterr().out
    path.chmod(0o644)
    with pytest.raises(m.Rejected): m.private_read(path)


def test_symlink_rejected(tmp_path):
    target = tmp_path / 'target'
    target.write_text('secret')
    target.chmod(0o600)
    link = tmp_path / 'link'
    link.symlink_to(target)
    with pytest.raises(m.Rejected): m.private_read(link)


@pytest.mark.parametrize('sidecar', [True, False])
@pytest.mark.parametrize('redirected', [False, True])
def test_native_stream_protocol(monkeypatch, sidecar, redirected):
    import asyncio
    import aiohttp
    from types import SimpleNamespace
    from yarl import URL
    sent = []
    emitted = []
    class Context:
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
    class Response(Context):
        status = 200 if sidecar else 404
        content = None
        def __init__(self): self.content = self
        async def read(self, size): return json.dumps(JOB if sidecar else None).encode()
    class Socket(Context):
        def __init__(self, url):
            self._response = SimpleNamespace(url=URL('wss://evil.example/' if redirected else url))
            self.messages = iter([SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=frame('secret')),
                                  SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=frame('ACTVOICE_DIAG=boot')),
                                  SimpleNamespace(type=aiohttp.WSMsgType.CLOSED)])
        async def send_json(self, payload): sent.append(payload)
        async def receive(self): return next(self.messages)
    class Client(Context):
        def __init__(self, **kw): assert kw['trust_env'] is False
        def get(self, url, **kw):
            assert kw['allow_redirects'] is False
            return Response()
        def ws_connect(self, url, **kw):
            target = JOB if sidecar else PIN['node']
            assert url == 'wss://' + target + '.' + m.DOMAIN
            return Socket(url)
    monkeypatch.setattr(aiohttp, 'ClientSession', Client)
    if redirected:
        with pytest.raises(m.Rejected):
            asyncio.run(m.stream(PIN, 'synthetic-signed-header', 1, emitted.append))
        assert sent == []
        return
    asyncio.run(m.stream(PIN, 'synthetic-signed-header', 1, emitted.append))
    assert sent == [{'path': '/flog', 'header': 'synthetic-signed-header',
                     'body': {'jobAddress': JOB, 'opId': 'tts', 'type': 'container', 'limit': 5000}}]
    assert emitted == [{'marker': 'ACTVOICE_DIAG=boot'}, {'logs': 'stream_closed'}]
