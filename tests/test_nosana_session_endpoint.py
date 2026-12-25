"""Offline public-ingress regression checks; no rental or bootstrap execution."""
import pytest

from test_nosana_session import CID, JOB, MARKET, offline, prepared, s


def test_historical_successful_job_keeps_its_verified_public_hostname():
    # The Dec 16 successful qualification used this job and public origin.
    assert s.public_tts_endpoint(JOB) == (
        'https://2Yg6pqdkRSQFUbPdNwUTqG6HkHSXWqrY3mKgKTnwkYgG.node.k8s.prd.nos.ci'
    )


def test_running_operation_and_public_proxy_503_never_authorize_bootstrap(monkeypatch, prepared):
    directory, session, definition = prepared
    now = [1000.0]
    session.update(job=JOB, cid=CID, deadline=4600.0)
    calls = []
    monkeypatch.setattr(s.time, 'time', lambda: now[0])
    monkeypatch.setattr(s.time, 'sleep', lambda seconds: now.__setitem__(0, now[0] + seconds))
    monkeypatch.setattr(s, 'public_definition', lambda *args: definition)

    def no_bootstrap(*args, **kwargs):
        pytest.fail('A running container with unavailable ingress is not ready')
    monkeypatch.setattr(s.subprocess, 'run', no_bootstrap)

    class PendingIngress:
        def call(self, method, origin, path, **kwargs):
            calls.append((method, origin, path))
            if path == '/jobs/' + JOB:
                return {'ipfsJob': CID, 'market': MARKET, 'state': 1}
            if path.endswith('/node/job-definition'):
                return definition
            if path.endswith('/node/endpoints'):
                raise s.ProviderStatus(400)
            if path == '/healthz':
                assert origin == s.public_tts_endpoint(JOB)
                raise s.ProviderStatus(503)
            pytest.fail('Unexpected readiness route')

    with pytest.raises(s.Rejected, match='readiness deadline exceeded'):
        s.wait_ready(PendingIngress(), directory, session)
    assert now[0] == 1600.0
    assert all(method == 'GET' for method, _, _ in calls)
    assert any(path == '/healthz' for _, _, path in calls)
    assert 'render_succeeded' not in session
    assert session['health_failures'] == {'503_unknown': len([c for c in calls if c[2] == '/healthz'])}


@pytest.mark.parametrize('content,expected', [
    (b'<html>unavailable</html>', 'html'),
    (b'{"provider":"nosana","ready":false}', 'worker_not_ready'),
    (b'{"provider":"other","ready":false}', 'unknown'),
    (b'{"ready":true}', 'unknown'),
])
def test_503_evidence_is_bounded_and_not_a_readiness_signal(monkeypatch, content, expected):
    response = s.requests.Response()
    response.status_code = 503
    response._content = content
    response._content_consumed = True
    response.headers['Content-Type'] = 'text/html' if content.startswith(b'<') else 'application/json'
    monkeypatch.setattr(s.requests.Session, 'request', lambda *a, **kw: response)
    with pytest.raises(s.ProviderStatus) as failure:
        s.HTTP().call('GET', s.public_tts_endpoint(JOB), '/healthz')
    assert failure.value.health_kind == expected
    assert content.decode() not in str(failure.value)


@pytest.mark.parametrize('mismatch', [True, False])
def test_unknown_port_requires_exact_origin_and_verified_health(monkeypatch, prepared, mismatch):
    from app.nosana_runtime import MODEL_METADATA
    from types import SimpleNamespace
    directory, state, definition = prepared
    state.update(job=JOB, cid=CID, deadline=s.time.time() + 3600)
    expected = s.public_tts_endpoint(JOB)
    probes = []
    monkeypatch.setattr(s, 'public_definition', lambda *args: definition)
    monkeypatch.setattr(s.time, 'sleep', lambda *_: pytest.fail('unexpected wait'))
    class Node:
        def call(self, method, origin, path):
            if path == '/jobs/' + JOB:
                return {'ipfsJob': CID, 'market': MARKET, 'state': 1}
            if path.endswith('/job-definition'):
                return definition
            if path.endswith('/endpoints'):
                return {'status': 'OFFLINE', 'urls': {'port': {'opID': 'tts', 'port': 8000,
                        'status': 'UNKNOWN', 'url': expected + ('/other' if mismatch else '')}}}
            assert path == '/healthz' and origin == expected
            probes.append(origin)
            return {'ready': True, 'provider': 'nosana', **MODEL_METADATA}
    def bootstrap(command, **kwargs):
        assert probes == [expected] and command[-1] == expected + '/bootstrap'
        probes.append('bootstrap')
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(s.subprocess, 'run', bootstrap)
    if mismatch:
        monkeypatch.setattr(s.time, 'sleep', lambda *_: (_ for _ in ()).throw(TimeoutError()))
        with pytest.raises(TimeoutError):
            s.wait_ready(Node(), directory, state)
        assert not probes
    else:
        s.wait_ready(Node(), directory, state)
        assert probes == [expected, 'bootstrap']
