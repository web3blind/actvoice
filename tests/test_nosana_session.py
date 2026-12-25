"""Offline synthetic lifecycle contracts; never rent, infer or create audio."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import time
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('nosana_session_under_test', ROOT / 'scripts/nosana_session.py')
s = importlib.util.module_from_spec(spec)
spec.loader.exec_module(s)
MARKET = 'An4tqwD3mTzRipAdVxqSNrTtGfiqRh9DSgUjZ86zNrDa'
JOB = 'ACpUJ7AuiKMLqUJ7uvx1xSfiEA9VPzwnZBimqzXfc5cr'
CID = 'Qm' + 'a' * 44
ENDPOINT = 'https://' + JOB + '.node.k8s.prd.nos.ci'


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError('Network forbidden in session tests')
    monkeypatch.setattr(s.requests.Session, 'request', blocked)


@pytest.fixture
def prepared(tmp_path):
    directory = tmp_path / 'session'
    directory.mkdir(mode=0o700)
    project = {'id': 'project', 'characters': [], 'scenes': []}
    definition = {'version': '0.1', 'ops': [{'id': 'tts', 'args': {'image': s.IMAGE}}]}
    s.save(directory / 'project.json', project)
    s.save(directory / 'definition.json', definition)
    state = {'version': 1, 'phase': 'prepared', 'project_id': 'project', 'market': MARKET,
             'timeout': 3600, 'cap_usd': '0.60', 'launch_key': 'once', 'stop_key': 'stop-once',
             'confirmation': 'explicit-confirmation', 'attempt': 'a' * 32,
             'project_sha256': hashlib.sha256(s.private_read(directory / 'project.json')).hexdigest(),
             'definition_sha256': hashlib.sha256(s.private_read(directory / 'definition.json')).hexdigest()}
    s.save(directory / 'session.json', state)
    return directory, state, definition


class Provider:
    def __init__(self, directory, definition):
        self.directory = directory
        self.definition = definition
        self.calls = []
        self.create_error = False
        self.stop_error = False
        self.reserved = 0
        self.fee = 10
        self.nodes = 1
        self.rate = '0.5'
        self.cost = '0.55'
        self.terminal = True
        self.ingress_offline = True
        self.container_stopped = True
        self.indexer_error = False
        self.job_reads = 0
        self.spend = 0
        self.posted = False
        self.launch_key = 'once'
        self.stop_key = 'stop-once'

    def call(self, method, origin, path, body=None, idempotency=None):
        self.calls.append((method, origin, path, body, idempotency))
        if origin == s.GATEWAY:
            return self.definition
        if path == '/markets/':
            return [{'address': MARKET, 'name': 'synthetic', 'client': True,
                     'usd_reward_per_hour': self.rate, 'network_fee_percentage': self.fee}]
        if path == '/markets/' + MARKET:
            return {'address': MARKET, 'nodesInQueue': self.nodes, 'updatedAt': int(time.time())}
        if path == '/credits/balance':
            return {'assignedCredits': 15, 'reservedCredits': self.reserved, 'settledCredits': 0.4}
        if path.startswith('/credits/spending-history'):
            return {'results': [{'period': 'synthetic', 'total_usd': self.spend}]}
        if path == '/jobs/list':
            assert json.loads(s.private_read(self.directory / 'session.json'))['phase'] == 'launch_uncertain'
            assert idempotency == self.launch_key
            assert body == {'ipfsHash': CID, 'market': MARKET, 'timeout': 3600}
            self.posted = True
            if self.create_error:
                raise s.Rejected('Create outcome uncertain')
            return {'job': JOB, 'tx': 'synthetic', 'run': JOB, 'credits': {'costUSD': self.cost}}
        if path.endswith('/stop'):
            assert idempotency == self.stop_key
            if self.stop_error:
                raise s.Rejected('Stop uncertain')
            self.spend = 0.1
            return {'job': JOB, 'outcome': 'already_terminal', 'tx': None, 'delisted': False}
        if path == '/jobs/' + JOB:
            self.job_reads += 1
            if self.indexer_error:
                raise s.ProviderStatus(404)
            return {'ipfsJob': CID, 'market': MARKET, 'state': 2 if self.terminal else 1}
        if path.endswith('/node/endpoints'):
            return {'status': 'OFFLINE' if self.ingress_offline else 'ONLINE', 'urls': {}}
        if path.endswith('/node/ops'):
            return {'tts': 'finished' if self.container_stopped else 'running'}
        raise AssertionError((method, origin, path))


def run_launch(monkeypatch, prepared, ready=None, render=None):
    directory, state, definition = prepared
    provider = Provider(directory, definition)
    monkeypatch.setattr(s, 'wait_ready', ready or (lambda *a: None))
    monkeypatch.setattr(s, 'render', render or (lambda *a: None))
    monkeypatch.setattr(s, 'local_preflight', lambda *a: None)
    return provider, lambda: s.launch(provider, directory, state, CID, 'explicit-confirmation')


@pytest.mark.parametrize('point', ['create', 'cleanup'])
def test_disk_failure_cannot_prevent_stop(monkeypatch, prepared, point):
    provider, launch = run_launch(monkeypatch, prepared)
    original = s.save
    def broken(path, state):
        if provider.posted and (point == 'create' or state.get('phase') == 'reconciliation_required'):
            raise OSError('disk full')
        original(path, state)
    monkeypatch.setattr(s, 'save', broken)
    with pytest.raises(OSError):
        launch()
    assert sum(c[2].endswith('/stop') for c in provider.calls) == 1


def test_stopped_public_job_with_retired_node_proxy(monkeypatch, prepared):
    provider, launch = run_launch(monkeypatch, prepared)
    original = provider.call
    def retired(method, origin, path, *args, **kwargs):
        if '/node/' in path:
            raise s.ProviderStatus(404)
        if path == '/healthz':
            assert origin == s.public_tts_endpoint(JOB)
            raise s.ProviderStatus(503)
        result = original(method, origin, path, *args, **kwargs)
        if path == '/jobs/' + JOB:
            result['jobResult'] = {'opStates': [{'operationId': 'tts', 'status': 'stopped'}]}
        return result
    monkeypatch.setattr(provider, 'call', retired)
    assert launch()['phase'] == 'stopped_billing_unverified'


def test_no_encoder_no_lease(monkeypatch, prepared):
    monkeypatch.setattr(s.subprocess, 'run', lambda *a, **k: SimpleNamespace(returncode=0, stdout=b'Unknown encoder'))
    with pytest.raises(s.Rejected, match='encoder'):
        s.local_preflight(prepared[0])


def test_empty_spending_requires_readback(monkeypatch, prepared):
    provider, launch = run_launch(monkeypatch, prepared)
    original = provider.call
    def delayed(method, origin, path, *args, **kwargs):
        if path.startswith('/credits/spending-history'):
            return {'results': []}
        return original(method, origin, path, *args, **kwargs)
    monkeypatch.setattr(provider, 'call', delayed)
    with pytest.raises(s.Rejected, match='Settlement pending'):
        launch()
    state = json.loads(s.private_read(prepared[0] / 'session.json'))
    assert state['phase'] == 'accounting_pending' and state['teardown_verified']
    monkeypatch.setattr(provider, 'call', original)
    assert s.reconcile(provider, prepared[0], state, send_stop=False)['phase'] == 'stopped_billing_unverified'
    assert sum(c[2].endswith('/stop') for c in provider.calls) == 1


def test_one_confirmed_job_render_and_canonical_stop(monkeypatch, prepared):
    provider, launch = run_launch(monkeypatch, prepared)
    assert launch() == {'phase': 'stopped_billing_unverified', 'render_succeeded': True}
    assert [c[2] for c in provider.calls if c[0] == 'POST'] == ['/jobs/list', '/jobs/' + JOB + '/stop']
    assert provider.job_reads == 1
    assert json.loads(s.private_read(prepared[0] / 'session.json'))['account_spending_delta_usd'] == '0.1'
    with pytest.raises(s.Rejected, match='consumed'):
        launch()
    assert sum(c[2] == '/jobs/list' for c in provider.calls) == 1


@pytest.mark.parametrize('fault', ['warmup', 'render', 'interrupt'])
def test_failure_and_interrupt_still_stop_once(monkeypatch, prepared, fault):
    def fail(*args):
        if fault == 'interrupt':
            raise KeyboardInterrupt
        raise s.Rejected('Synthetic failure')
    provider, launch = run_launch(monkeypatch, prepared,
                                 ready=fail if fault == 'warmup' else None,
                                 render=fail if fault != 'warmup' else None)
    with pytest.raises((s.Rejected, KeyboardInterrupt)):
        launch()
    assert len([c for c in provider.calls if c[2].endswith('/stop')]) == 1
    assert json.loads(s.private_read(prepared[0] / 'session.json'))['phase'] == 'stopped_billing_unverified'


@pytest.mark.parametrize('fault', [None, 'unverified', 'override'])
def test_launch_uses_only_verified_saved_publication_cid(monkeypatch, prepared, fault):
    provider, _ = run_launch(monkeypatch, prepared)
    directory, state, _ = prepared
    state.update(publication_phase='verified', publication_cid=CID)
    cid = None
    if fault == 'unverified':
        state['publication_phase'] = 'readback_required'
    elif fault == 'override':
        cid = 'Qm' + 'b' * 44
    if fault:
        with pytest.raises(s.Rejected):
            s.launch(provider, directory, state, cid, 'explicit-confirmation')
        assert not provider.calls
    else:
        assert s.launch(provider, directory, state, cid, 'explicit-confirmation')['render_succeeded']
        assert provider.calls[0][:3] == ('GET', s.GATEWAY, CID)
        assert sum(c[2] == '/jobs/list' for c in provider.calls) == 1


def test_ambiguous_create_latches_no_retry_or_unidentified_stop(monkeypatch, prepared):
    provider, launch = run_launch(monkeypatch, prepared)
    provider.create_error = True
    with pytest.raises(s.Rejected):
        launch()
    assert json.loads(s.private_read(prepared[0] / 'session.json'))['phase'] == 'launch_uncertain'
    with pytest.raises(s.Rejected, match='consumed'):
        launch()
    assert [c[2] for c in provider.calls if c[0] == 'POST'] == ['/jobs/list']


@pytest.mark.parametrize('problem', ['no_nodes', 'price', 'reservation', 'confirmation', 'definition', 'project'])
def test_preflight_has_no_paid_post(monkeypatch, prepared, problem):
    provider, launch = run_launch(monkeypatch, prepared)
    directory, state, _ = prepared
    if problem == 'no_nodes':
        provider.nodes = 0
    elif problem == 'price':
        provider.rate = 1
    elif problem == 'reservation':
        provider.reserved = 0.1
    elif problem == 'confirmation':
        state['confirmation'] = 'another-session'
    else:
        s.save(directory / (problem + '.json'), {'changed': True})
    with pytest.raises(s.Rejected):
        launch()
    assert not [c for c in provider.calls if c[0] == 'POST']


def test_overcap_admission_stops_before_render(monkeypatch, prepared):
    def no_render(*args):
        pytest.fail('Inference must not run')
    provider, launch = run_launch(monkeypatch, prepared, ready=no_render, render=no_render)
    provider.cost = '0.7'
    with pytest.raises(s.Rejected, match='Admission'):
        launch()
    assert [c[2] for c in provider.calls if c[0] == 'POST'] == ['/jobs/list', '/jobs/' + JOB + '/stop']


@pytest.mark.parametrize('problem', ['stop_error', 'reservation', 'terminal', 'endpoint', 'container', 'indexer'])
def test_unverified_stop_is_never_closed(monkeypatch, prepared, problem):
    provider, launch = run_launch(monkeypatch, prepared)
    if problem == 'stop_error':
        provider.stop_error = True
    elif problem == 'reservation':
        original = provider.call
        def changed(*args, **kwargs):
            if args[2].endswith('/stop'):
                provider.reserved = 0.1
            return original(*args, **kwargs)
        provider.call = changed
    elif problem == 'terminal':
        provider.terminal = False
    elif problem == 'endpoint':
        provider.ingress_offline = False
    elif problem == 'container':
        provider.container_stopped = False
    else:
        provider.indexer_error = True
    with pytest.raises(s.Rejected):
        launch()
    assert json.loads(s.private_read(prepared[0] / 'session.json'))['phase'] == 'reconciliation_required'
    assert len([c for c in provider.calls if c[2].endswith('/stop')]) == 1


def test_read_only_reconciliation_after_delayed_settlement(monkeypatch, prepared):
    provider, launch = run_launch(monkeypatch, prepared)
    provider.container_stopped = False
    with pytest.raises(s.Rejected):
        launch()
    provider.container_stopped = True
    directory, state, _ = prepared
    assert s.reconcile(provider, directory, state, send_stop=False)['phase'] == 'stopped_billing_unverified'
    assert len([c for c in provider.calls if c[2].endswith('/stop')]) == 1


@pytest.mark.parametrize('value', ['NaN', 'Infinity', '-1', True, None, 'unknown'])
def test_unknown_amounts_fail_closed(value):
    with pytest.raises(s.Rejected):
        s.money(value)


@pytest.mark.parametrize('endpoint', ['http://localhost', ENDPOINT + '?key=secret', ENDPOINT + '/path',
                                     'https://other.invalid', ENDPOINT + ':443', 'https://u@' + JOB + '.node.k8s.prd.nos.ci'])
def test_only_provider_tls_origin_accepted(endpoint):
    assert not s.valid_endpoint(endpoint)


def test_private_file_and_lock_boundaries(tmp_path):
    private = tmp_path / 'private'
    private.mkdir(mode=0o700)
    path = private / 'key'
    path.write_text('synthetic-only')
    path.chmod(0o600)
    assert s.private_read(path) == b'synthetic-only'
    path.chmod(0o644)
    with pytest.raises(s.Rejected):
        s.private_read(path)
    path.chmod(0o600)
    linked = private / 'linked'
    linked.symlink_to(path)
    with pytest.raises(s.Rejected):
        s.private_read(linked)
    hard = private / 'hard'
    os.link(path, hard)
    with pytest.raises(s.Rejected):
        s.private_read(path)
    with s.locked(private):
        with pytest.raises(s.Rejected, match='already in use'):
            with s.locked(private):
                pass
    with pytest.raises(s.Rejected):
        s.outside(ROOT / 'data')


def test_child_does_not_inherit_ambient_secrets(monkeypatch):
    monkeypatch.setenv('NOSANA_API_KEY', 'synthetic-canary')
    monkeypatch.setenv('ACTVOICE_NOSANA_SERVICE_TOKEN', 'synthetic-canary')
    monkeypatch.setenv('HTTPS_PROXY', 'synthetic-canary')
    monkeypatch.setenv('PYTHONPATH', '/untrusted')
    assert 'synthetic-canary' not in str(s.child_env())
    assert s.child_env()['PYTHONPATH'] == str(ROOT)


def project_fixture():
    return {'id': 'project', 'title': 'synthetic', 'language': 'en',
            'characters': [{'id': 'speaker', 'name': 'stock', 'provider': 'nosana', 'voice': 'Ryan'}],
            'scenes': [{'id': 'scene', 'title': 'synthetic', 'lines': [
                {'id': 'line', 'speaker_id': 'speaker', 'text': 'Synthetic input; never synthesized.'}]}]}


def test_actual_project_contract_is_validated_without_app_main(monkeypatch):
    monkeypatch.delitem(sys.modules, 'app.main', raising=False)
    monkeypatch.delitem(sys.modules, 'torch', raising=False)
    result = s.validated_project(json.dumps(project_fixture()))
    assert result['characters'][0]['provider'] == 'nosana'
    assert 'app.main' not in sys.modules
    assert 'torch' not in sys.modules


@pytest.mark.parametrize('fault', ['free', 'voice', 'prosody', 'length', 'language', 'speaker'])
def test_unsupported_project_rejected_before_spending(fault):
    project = project_fixture()
    if fault == 'free':
        project['characters'][0]['provider'] = 'edge'
    elif fault == 'voice':
        project['characters'][0]['voice'] = 'unqualified'
    elif fault == 'prosody':
        project['scenes'][0]['lines'][0]['rate'] = 120
    elif fault == 'length':
        project['scenes'][0]['lines'][0]['text'] = 'x' * 1001
    elif fault == 'language':
        project['language'] = 'fr'
    else:
        project['scenes'][0]['lines'][0]['speaker_id'] = 'missing'
    with pytest.raises((s.Rejected, ValueError)):
        s.validated_project(json.dumps(project))


def test_transport_never_sends_lifecycle_key_to_worker_or_ipfs(monkeypatch):
    captured = []
    class Response:
        status_code = 200
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def iter_content(self, *a): yield b'{}'
    def request(self, method, url, **kwargs):
        captured.append((url, kwargs, self.trust_env))
        return Response()
    monkeypatch.setattr(s.requests.Session, 'request', request)
    http = s.HTTP('synthetic-lifecycle-key')
    for origin, path in [(s.CM, '/credits/balance'), (s.HM, '/markets/'), (s.GATEWAY, CID), (ENDPOINT, '/healthz')]:
        http.call('GET', origin, path)
    assert captured[0][1]['headers']['Authorization'] == 'Bearer synthetic-lifecycle-key'
    for _, kwargs, trust_env in captured[1:]:
        assert 'Authorization' not in kwargs['headers']
        assert not kwargs['allow_redirects'] and trust_env is False


def test_transport_redacts_error_and_never_retries(monkeypatch):
    calls = []
    def fail(*args, **kwargs):
        calls.append(1)
        raise s.requests.RequestException('synthetic-secret response body')
    monkeypatch.setattr(s.requests.Session, 'request', fail)
    with pytest.raises(s.Rejected) as error:
        s.HTTP('synthetic-key').call('POST', s.CM, '/jobs/list', {})
    assert 'synthetic-secret' not in str(error.value)
    assert len(calls) == 1


def test_prepare_to_launch_uses_only_public_job_metadata(monkeypatch, tmp_path):
    source = tmp_path / 'approved.json'
    s.save(source, project_fixture())
    directory = tmp_path / 'new-session'
    def initialize(command, **kwargs):
        assert command[2] == 'init'
        directory.mkdir(mode=0o700)
        public = {'attempt': 'a' * 32, 'scheme': 'RSA-OAEP-SHA256', 'keyfingerprint': 'b' * 64}
        s.save(directory / 'state.json', public)
        key = directory / 'public-key.pem'
        key.write_text('synthetic-public-only')
        key.chmod(0o600)
        return SimpleNamespace(returncode=0, stdout=json.dumps(public).encode())
    monkeypatch.setattr(s.subprocess, 'run', initialize)
    result = s.main(['prepare', '--state', str(directory), '--project-file', str(source),
                     '--market', MARKET, '--seconds', '3600', '--max-usd', '0.60'])
    definition = json.loads(s.private_read(directory / 'definition.json'))
    env = definition['ops'][0]['args']['env']
    assert set(env) == {'ACTVOICE_BOOTSTRAP_PUBLIC_KEY', 'ACTVOICE_BOOTSTRAP_ATTEMPT'}
    assert 'Synthetic input' not in json.dumps(definition)
    assert definition['ops'][0]['args']['image'] == s.IMAGE
    keyfile = tmp_path / 'local.key'
    keyfile.write_text('synthetic-lifecycle-key')
    keyfile.chmod(0o600)
    provider = Provider(directory, definition)
    state = json.loads(s.private_read(directory / 'session.json'))
    provider.launch_key = state['launch_key']
    provider.stop_key = state['stop_key']
    monkeypatch.setattr(s, 'HTTP', lambda key=None: provider)
    monkeypatch.setattr(s, 'local_preflight', lambda *a: None)
    monkeypatch.setattr(s, 'wait_ready', lambda *a: None)
    monkeypatch.setattr(s, 'render', lambda *a: None)
    assert s.main(['launch', '--state', str(directory), '--key-file', str(keyfile), '--cid', CID,
                   '--confirm', result['confirmation']])['render_succeeded']
    assert 'synthetic-lifecycle-key' not in (directory / 'session.json').read_text()
    assert s.main(['status', '--state', str(directory)])['phase'] == 'stopped_billing_unverified'


def test_public_tts_endpoint_kit_contract():
    assert s.public_tts_endpoint('a' * 44) == 'https://4TnhLZ9Jzyue4TWZGVmEobLJhgZs5X4UXDL27YUUAivG.node.k8s.prd.nos.ci'
    with pytest.raises(s.Rejected):
        s.public_tts_endpoint('bad/host')


def test_readiness_polls_pending_then_verifies_definition_tls_and_provenance(monkeypatch, prepared):
    directory, state, definition = prepared
    state.update(job=JOB, cid=CID, deadline=time.time() + 3600)
    from app.nosana_runtime import MODEL_METADATA
    calls = []
    pending = [True]
    cold = [True]
    monkeypatch.setattr(s, 'public_definition', lambda *a: definition)
    class Readiness:
        def call(self, method, origin, path, **kwargs):
            calls.append((method, origin, path))
            if path == '/jobs/' + JOB:
                if pending:
                    pending.pop()
                    raise s.ProviderStatus(404)
                return {'ipfsJob': CID, 'market': MARKET}
            if path.endswith('/job-definition'):
                return definition
            if path.endswith('/endpoints'):
                if cold:
                    cold.pop()
                    raise s.ProviderStatus(400)
                return {'status': 'ONLINE', 'urls': {'port': {'opID': 'tts', 'port': 8000,
                                                            'status': 'ONLINE', 'url': ENDPOINT}}}
            if path == '/healthz':
                if origin == s.public_tts_endpoint(JOB):
                    raise s.ProviderStatus(404)
                return {'ready': True, 'provider': 'nosana', **MODEL_METADATA}
            pytest.fail('Unexpected readiness route')
    bootstrap = []
    monkeypatch.setattr(s.time, 'sleep', lambda *_: None)
    def fetched(command, **kwargs):
        bootstrap.append(command)
        assert command[-1] == ENDPOINT + '/bootstrap'
        assert 'synthetic-key' not in str(kwargs)
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(s.subprocess, 'run', fetched)
    s.wait_ready(Readiness(), directory, state)
    assert len(bootstrap) == 1
    assert state['endpoint'] == ENDPOINT
    assert sum(path == '/jobs/' + JOB for _, _, path in calls) == 3
    assert 'torch' not in sys.modules


def test_renderer_deadline_kills_only_owned_process_tree(monkeypatch, prepared):
    directory, state, _ = prepared
    state.update(deadline=time.time() + 3600)
    calls = []
    class Process:
        pid = 12345678
        def wait(self, timeout=None):
            calls.append(('wait', timeout))
            if timeout is not None:
                raise s.subprocess.TimeoutExpired('synthetic', timeout)
            return -9
    monkeypatch.setattr(s.subprocess, 'Popen', lambda *a, **k: Process())
    monkeypatch.setattr(s.os, 'killpg', lambda pid, sig: calls.append(('kill', pid, sig)))
    with pytest.raises(s.subprocess.TimeoutExpired):
        s.render(directory, state)
    assert ('kill', 12345678, s.signal.SIGKILL) in calls
    assert calls[-1] == ('wait', None)
