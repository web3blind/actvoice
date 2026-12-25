"""Offline publication contracts: synthetic public RSA only, no keys generated."""
import base64
import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('nosana_pin_session_test', ROOT / 'scripts/nosana_session.py')
s = importlib.util.module_from_spec(spec)
spec.loader.exec_module(s)
CID = 'Qm' + 'a' * 44


def tlv(tag, data):
    size = len(data)
    length = bytes([size]) if size < 128 else bytes([0x82, size >> 8, size & 255])
    return bytes([tag]) + length + data


def synthetic_public(modulus_bytes=256):
    # Deliberately synthetic public modulus. There is no corresponding private fixture.
    rsa = tlv(0x30, tlv(2, b'\x00\x80' + b'\x55' * (modulus_bytes - 2) + b'\x01') + tlv(2, b'\x01\x00\x01'))
    der = tlv(0x30, bytes.fromhex('300d06092a864886f70d0101010500') + tlv(3, b'\x00' + rsa))
    encoded = base64.b64encode(der).decode()
    pem = '-----BEGIN PUBLIC KEY-----\n' + '\n'.join(encoded[i:i+64] for i in range(0, len(encoded), 64)) + '\n-----END PUBLIC KEY-----\n'
    return pem, hashlib.sha256(der).hexdigest()


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def blocked(*a, **k):
        raise AssertionError('Network forbidden')
    monkeypatch.setattr(s.requests.Session, 'request', blocked)


@pytest.fixture
def prepared(tmp_path):
    directory = tmp_path / 'session'
    directory.mkdir(mode=0o700)
    pem, fingerprint = synthetic_public()
    path = directory / 'public-key.pem'
    path.write_text(pem)
    path.chmod(0o600)
    attempt = 'a' * 32
    s.save(directory / 'state.json', {'scheme': 'RSA-OAEP-SHA256', 'attempt': attempt,
                                     'keyfingerprint': fingerprint})
    definition = {'version': '0.1', 'type': 'container', 'ops': [
        {'id': 'tts', 'type': 'container/run', 'args': {'image': s.IMAGE, 'gpu': True,
         'expose': 8000, 'env': {'ACTVOICE_BOOTSTRAP_PUBLIC_KEY': pem,
                               'ACTVOICE_BOOTSTRAP_ATTEMPT': attempt}}}]}
    s.save(directory / 'definition.json', definition)
    session = {'phase': 'prepared', 'attempt': attempt,
               'definition_sha256': hashlib.sha256(s.private_read(directory / 'definition.json')).hexdigest()}
    s.save(directory / 'session.json', session)
    return directory, session, definition


class Pinning:
    def __init__(self, directory, definition):
        self.directory, self.definition = directory, definition
        self.calls = []
        self.fail_post = self.fail_read = self.mismatch = False
        self.cid = CID

    def call(self, method, origin, path, body=None):
        self.calls.append((method, origin, path, body))
        if method == 'POST':
            assert origin == s.PINATA and path == '/pinning/pinJSONToIPFS'
            assert json.loads(s.private_read(self.directory / 'session.json'))['publication_phase'] == 'uncertain'
            assert body == {'pinataContent': self.definition}  # Current Pinata OpenAPI required wrapper.
            if self.fail_post:
                raise s.Rejected('Synthetic uncertain POST')
            return {'IpfsHash': self.cid}
        assert method == 'GET' and origin == s.GATEWAY and path == CID
        if self.fail_read:
            raise s.Rejected('Synthetic unavailable gateway')
        return {'wrong': True} if self.mismatch else self.definition


def publish(prepared, provider):
    directory, session, _ = prepared
    return s.publish(provider, directory, session, s.publication_confirmation(session))


def test_approved_pin_exact_readback_and_no_second_post(prepared):
    directory, session, definition = prepared
    provider = Pinning(directory, definition)
    result = publish(prepared, provider)
    assert result == {'publication_phase': 'verified', 'cid': CID}
    assert [c[0] for c in provider.calls] == ['POST', 'GET']
    saved = json.loads(s.private_read(directory / 'session.json'))
    assert saved['publication_cid'] == CID and saved['publication_phase'] == 'verified'
    with pytest.raises(s.Rejected):
        publish(prepared, provider)
    assert len(provider.calls) == 2


@pytest.mark.parametrize('fault', ['uncertain_post', 'unavailable_read', 'mismatch', 'bad_cid'])
def test_publication_fault_never_reposts(prepared, fault):
    directory, session, definition = prepared
    provider = Pinning(directory, definition)
    provider.fail_post = fault == 'uncertain_post'
    provider.fail_read = fault == 'unavailable_read'
    provider.mismatch = fault == 'mismatch'
    if fault == 'bad_cid':
        provider.cid = 'https://evil.invalid/?credential=synthetic'
    with pytest.raises(s.Rejected):
        publish(prepared, provider)
    reloaded = json.loads(s.private_read(directory / 'session.json'))
    with pytest.raises(s.Rejected):
        s.publish(provider, directory, reloaded, s.publication_confirmation(reloaded))
    assert sum(c[0] == 'POST' for c in provider.calls) == 1
    assert reloaded['publication_phase'] != 'verified'
    if fault == 'unavailable_read':
        provider.fail_read = False
        assert s.publication_readback(provider, directory, reloaded)['publication_phase'] == 'verified'
        assert sum(c[0] == 'POST' for c in provider.calls) == 1


@pytest.mark.parametrize('fault', ['confirmation', 'consumed', 'hash', 'env_secret', 'cmd', 'files', 'image',
                                  'port', 'gpu_integer', 'attempt', 'key', 'metadata'])
def test_public_allowlist_rejects_before_any_network(prepared, fault):
    directory, session, definition = prepared
    confirmation = s.publication_confirmation(session)
    args = definition['ops'][0]['args']
    if fault == 'confirmation':
        confirmation = 'wrong'
    elif fault == 'consumed':
        session['phase'] = 'launch_uncertain'
    elif fault == 'hash':
        session['definition_sha256'] = '0' * 64
    elif fault == 'env_secret':
        args['env']['SERVICE_TOKEN'] = 'synthetic-private-canary'
    elif fault in {'cmd', 'files'}:
        args[fault] = ['synthetic-private-canary']
    elif fault == 'image':
        args['image'] = 'untrusted:latest'
    elif fault == 'port':
        args['expose'] = 9999
    elif fault == 'gpu_integer':
        args['gpu'] = 1  # Python equality must not treat a number as the allowed boolean.
    elif fault == 'attempt':
        args['env']['ACTVOICE_BOOTSTRAP_ATTEMPT'] = 'b' * 32
    elif fault == 'key':
        args['env']['ACTVOICE_BOOTSTRAP_PUBLIC_KEY'] = '-----BEGIN PRIVATE KEY-----\nCANARY'
    else:
        s.save(directory / 'state.json', {'attempt': session['attempt'], 'scheme': 'RSA-OAEP-SHA256',
                                        'keyfingerprint': '0' * 64})
    if fault not in {'hash', 'confirmation', 'consumed', 'metadata'}:
        s.save(directory / 'definition.json', definition)
        session['definition_sha256'] = hashlib.sha256(s.private_read(directory / 'definition.json')).hexdigest()
        confirmation = s.publication_confirmation(session)
    provider = Pinning(directory, definition)
    with pytest.raises(s.Rejected):
        s.publish(provider, directory, session, confirmation)
    assert provider.calls == []


@pytest.mark.parametrize('bad_key', ['weak_rsa', 'private_marker', 'malformed_spki'])
def test_local_bootstrap_key_must_be_public_rsa_2048(monkeypatch, prepared, bad_key):
    directory, session, definition = prepared
    public, fingerprint = synthetic_public(128)
    if bad_key == 'private_marker':
        public = '-----BEGIN PRIVATE KEY-----\nSYNTHETIC\n-----END PRIVATE KEY-----\n'
    elif bad_key == 'malformed_spki':
        public = '-----BEGIN PUBLIC KEY-----\nQUJD\n-----END PUBLIC KEY-----\n'
    (directory / 'public-key.pem').write_text(public)
    definition['ops'][0]['args']['env']['ACTVOICE_BOOTSTRAP_PUBLIC_KEY'] = public
    s.save(directory / 'definition.json', definition)
    s.save(directory / 'state.json', {'scheme': 'RSA-OAEP-SHA256', 'attempt': session['attempt'],
                                     'keyfingerprint': fingerprint})
    session['definition_sha256'] = hashlib.sha256(s.private_read(directory / 'definition.json')).hexdigest()
    provider = Pinning(directory, definition)
    with pytest.raises(s.Rejected):
        publish(prepared, provider)
    assert provider.calls == []


def test_readback_only_never_publishes(prepared):
    directory, session, definition = prepared
    session.update(publication_phase='readback_required', publication_cid=CID)
    provider = Pinning(directory, definition)
    assert s.publication_readback(provider, directory, session)['cid'] == CID
    assert [c[0] for c in provider.calls] == ['GET']


def test_changed_kit_must_not_supply_a_publishing_key(monkeypatch):
    class Changed:
        status_code = 200
        content = b'changed source'
    monkeypatch.setattr(s.requests.Session, 'get', lambda *a, **k: Changed())
    with pytest.raises(s.Rejected, match='kit'):
        s.kit_publication_key()


def test_cli_publish_and_status_never_reads_lifecycle_or_private_key(monkeypatch, prepared, tmp_path):
    directory, session, definition = prepared
    keyfile = tmp_path / 'owned-pinata.key'
    keyfile.write_text('synthetic-owned-pinata')
    keyfile.chmod(0o600)
    provider = Pinning(directory, definition)
    seen = []
    read = s.private_read
    def guarded(path, *a, **k):
        seen.append(Path(path).name)
        assert Path(path).name not in {'private-key.pem', 'project.json', 'service-token'}
        return read(path, *a, **k)
    monkeypatch.setattr(s, 'private_read', guarded)
    monkeypatch.setattr(s, 'PinHTTP', lambda key: provider)
    status = s.main(['status', '--state', str(directory)])
    assert status['publication_confirmation'] == s.publication_confirmation(session)
    result = s.main(['publish', '--state', str(directory), '--pinata-key-file', str(keyfile),
                     '--confirm', status['publication_confirmation']])
    assert result['cid'] == CID
    assert 'synthetic-owned-pinata' not in (directory / 'session.json').read_text()
    assert 'owned-pinata.key' in seen


def test_transport_pinata_only_auth_redirects_and_no_ambient_credentials(monkeypatch):
    calls = []
    class Response:
        status_code = 200
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def iter_content(self, *a): yield b'{}'
    def request(self, method, url, **kwargs):
        calls.append((url, kwargs, self.trust_env))
        return Response()
    monkeypatch.setattr(s.requests.Session, 'request', request)
    http = s.PinHTTP('synthetic-owned-pinata')
    http.call('POST', s.PINATA, '/pinning/pinJSONToIPFS', {})
    http.call('GET', s.GATEWAY, CID)
    assert calls[0][1]['headers']['Authorization'] == 'Bearer synthetic-owned-pinata'
    assert 'Authorization' not in calls[1][1]['headers']
    assert all(not c[1]['allow_redirects'] and c[2] is False for c in calls)
    for origin in [s.CM, s.HM, 'https://evil.invalid']:
        with pytest.raises(s.Rejected):
            http.call('POST', origin, '/pinning/pinJSONToIPFS', {})
    assert len(calls) == 2


def test_cli_publication_real_transport_boundary(monkeypatch, prepared, tmp_path):
    directory, session, definition = prepared
    keyfile = tmp_path / 'pinata.key'
    keyfile.write_text('synthetic-owned-pinata')
    keyfile.chmod(0o600)
    calls = []
    class Response:
        status_code = 200
        def __init__(self, value): self.value = value
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def iter_content(self, *a): yield json.dumps(self.value).encode()
    def request(self, method, url, **kwargs):
        calls.append((method, url, kwargs))
        if method == 'POST':
            assert url == s.PINATA + '/pinning/pinJSONToIPFS'
            assert kwargs['json'] == {'pinataContent': definition}
            assert kwargs['headers'] == {'Authorization': 'Bearer synthetic-owned-pinata'}
            return Response({'IpfsHash': CID})
        assert method == 'GET' and url == s.GATEWAY + CID
        assert kwargs['headers'] == {}
        return Response(definition)
    monkeypatch.setattr(s.requests.Session, 'request', request)
    result = s.main(['publish', '--state', str(directory), '--pinata-key-file', str(keyfile),
                     '--confirm', s.publication_confirmation(session)])
    assert result == {'publication_phase': 'verified', 'cid': CID}
    assert json.loads(s.private_read(directory / 'session.json'))['publication_phase'] == 'verified'
    assert s.main(['publication-readback', '--state', str(directory)]) == result
    assert [c[0] for c in calls] == ['POST', 'GET', 'GET']


def test_write_failure_before_post_blocks_publication(monkeypatch, prepared):
    directory, session, definition = prepared
    provider = Pinning(directory, definition)
    monkeypatch.setattr(s, 'save', lambda *a: (_ for _ in ()).throw(OSError('synthetic disk full')))
    with pytest.raises(OSError):
        publish(prepared, provider)
    assert provider.calls == []


@pytest.mark.parametrize('point', ['post_interrupt', 'cid_write'])
def test_interruption_or_post_write_failure_keeps_durable_latch(monkeypatch, prepared, point):
    directory, session, definition = prepared
    provider = Pinning(directory, definition)
    original_save, original_call = s.save, provider.call
    def save(path, value):
        if point == 'cid_write' and value.get('publication_cid'):
            raise OSError('synthetic disk full')
        original_save(path, value)
    def call(*args, **kwargs):
        result = original_call(*args, **kwargs)
        if point == 'post_interrupt' and args[0] == 'POST':
            raise KeyboardInterrupt
        return result
    monkeypatch.setattr(s, 'save', save)
    monkeypatch.setattr(provider, 'call', call)
    with pytest.raises((OSError, KeyboardInterrupt)):
        publish(prepared, provider)
    saved = json.loads(s.private_read(directory / 'session.json'))
    assert saved['publication_phase'] == 'uncertain'
    with pytest.raises(s.Rejected):
        s.publish(provider, directory, saved, s.publication_confirmation(saved))
    assert [c[0] for c in provider.calls] == ['POST']


@pytest.mark.parametrize('status', [302, 401, 403, 429, 500])
def test_publication_transport_status_redacted_no_retry(monkeypatch, prepared, status):
    directory, session, _ = prepared
    calls = []
    class Response:
        status_code = status
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def iter_content(self, *a):
            raise AssertionError('Do not read error bodies')
    def request(*args, **kwargs):
        calls.append(kwargs)
        return Response()
    monkeypatch.setattr(s.requests.Session, 'request', request)
    with pytest.raises(s.Rejected) as error:
        publish(prepared, s.PinHTTP('synthetic-owned-pinata-canary'))
    assert 'synthetic-owned-pinata-canary' not in str(error.value)
    assert len(calls) == 1 and calls[0]['allow_redirects'] is False
    assert json.loads(s.private_read(directory / 'session.json'))['publication_phase'] == 'uncertain'


def test_publication_transport_timeout_redacted_no_retry(monkeypatch, prepared):
    calls = []
    def request(*a, **k):
        calls.append(1)
        raise s.requests.Timeout('synthetic-private-canary')
    monkeypatch.setattr(s.requests.Session, 'request', request)
    with pytest.raises(s.Rejected) as error:
        publish(prepared, s.PinHTTP('synthetic-owned-pinata-canary'))
    assert 'canary' not in str(error.value) and calls == [1]
