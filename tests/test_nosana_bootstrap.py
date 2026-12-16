"""Real OpenSSL/Node interoperability; synthetic worker is not GPU proof."""
import base64
import json
import os
import socket
import threading
import time
from pathlib import Path
import subprocess

from fastapi.testclient import TestClient
import pytest
from app.nosana_worker import create_worker
from nosana_fixture import FixtureEngine

ATTEMPT = '12'*16


@pytest.fixture
def keys(tmp_path):
    private, public = tmp_path/'private.pem', tmp_path/'public.pem'
    subprocess.run(['openssl', 'genpkey', '-algorithm', 'RSA', '-pkeyopt',
        'rsa_keygen_bits:2048', '-out', str(private)], check=True, capture_output=True)
    subprocess.run(['openssl', 'pkey', '-in', str(private), '-pubout', '-out', str(public)],
        check=True, capture_output=True)
    return private, public


def decrypt(private, ciphertext, attempt=ATTEMPT):
    return subprocess.run(['openssl', 'pkeyutl', '-decrypt', '-inkey', str(private),
        '-pkeyopt', 'rsa_padding_mode:oaep', '-pkeyopt', 'rsa_oaep_md:sha256',
        '-pkeyopt', 'rsa_mgf1_md:sha256', '-pkeyopt',
        'rsa_oaep_label:'+('ACTVOICE-BOOTSTRAP-v1:'+attempt).encode().hex()],
        input=base64.b64decode(ciphertext), capture_output=True)


def test_bootstrap_encrypts_once_and_authenticates_real_fixture(keys):
    private, public = keys
    app = create_worker(FixtureEngine, bootstrap_public_key=public.read_text(), bootstrap_attempt=ATTEMPT)
    with TestClient(app) as client:
        response = client.get('/bootstrap').json()
        assert set(response) == {'scheme','attempt','keyfingerprint','ciphertext'}
        assert response == client.get('/bootstrap').json()
        token = decrypt(private, response['ciphertext']).stdout.decode()
        assert len(token) == 43
        assert token not in json.dumps(response)
        payload = {'text': 'Test.', 'language': 'English', 'speaker': 'Ryan'}
        assert client.post('/synthesize', json=payload).status_code == 401
        assert client.post('/synthesize', json=payload, headers={'Authorization':'Bearer wrong'}).status_code == 401
        audio = client.post('/synthesize', json=payload, headers={'Authorization':'Bearer '+token})
        assert audio.status_code == 200 and audio.content.startswith(b'RIFF')
        assert decrypt(private, response['ciphertext'], '34'*16).returncode != 0
        wrong_key = private.parent/'wrong-key.pem'
        subprocess.run(['openssl','genpkey','-algorithm','RSA','-pkeyopt','rsa_keygen_bits:2048',
            '-out',str(wrong_key)],capture_output=True,check=True)
        assert decrypt(wrong_key, response['ciphertext']).returncode != 0
        corrupted = bytearray(base64.b64decode(response['ciphertext']));corrupted[0] ^= 1
        assert decrypt(private, base64.b64encode(corrupted).decode()).returncode != 0


def test_legacy_has_no_bootstrap_and_no_ambiguous_auth(keys):
    _, public = keys
    with TestClient(create_worker(FixtureEngine, token='existing-token')) as client:
        assert client.get('/bootstrap').status_code == 404
    with pytest.raises(ValueError):
        create_worker(FixtureEngine, token='existing-token', bootstrap_public_key=public.read_text(), bootstrap_attempt=ATTEMPT)
    with pytest.raises(ValueError):
        create_worker(FixtureEngine)


def test_node_operator_interop_and_secure_state(tmp_path):
    helper = Path(__file__).resolve().parents[1]/'scripts/nosana_access.mjs'
    state = tmp_path/'operator'
    result = subprocess.run(['node', str(helper), 'init', str(state)], capture_output=True, check=True)
    metadata = json.loads(result.stdout)
    assert (state.stat().st_mode & 0o777) == 0o700
    assert ((state/'private-key.pem').stat().st_mode & 0o777) == 0o600
    assert 'private' not in result.stdout.decode().lower()
    public = (state/'public-key.pem').read_text()
    app = create_worker(FixtureEngine, bootstrap_public_key=public, bootstrap_attempt=metadata['attempt'])
    script = ('import {storeEnvelope} from '+json.dumps(helper.as_uri())+';'
        'let data="";for await(const chunk of process.stdin)data+=chunk;'
        'try{storeEnvelope(process.argv[1],JSON.parse(data));}catch{process.exit(2);}')
    def consume(envelope):
        return subprocess.run(['node','--input-type=module','-e',script,str(state)],
            input=json.dumps(envelope).encode(),capture_output=True)
    with TestClient(app) as client:
        envelope = client.get('/bootstrap').json()
        wrong = dict(envelope, attempt='ff'*16)
        assert consume(wrong).returncode == 2
        wrong = dict(envelope, keyfingerprint='00'*32)
        assert consume(wrong).returncode == 2
        assert consume(dict(envelope, token='plaintext')) .returncode == 2
        invalid = subprocess.run(['openssl','pkeyutl','-encrypt','-pubin','-inkey',str(state/'public-key.pem'),
            '-pkeyopt','rsa_padding_mode:oaep','-pkeyopt','rsa_oaep_md:sha256',
            '-pkeyopt','rsa_mgf1_md:sha256','-pkeyopt',
            'rsa_oaep_label:'+('ACTVOICE-BOOTSTRAP-v1:'+metadata['attempt']).encode().hex()],
            input=b'\xc1'*43,capture_output=True,check=True).stdout
        assert consume(dict(envelope,ciphertext=base64.b64encode(invalid).decode())).returncode == 2
        assert consume(envelope).returncode == 0
        token_path = state/'service-token'
        assert (token_path.stat().st_mode & 0o777) == 0o600
        token = token_path.read_text()
        assert client.post('/synthesize',json={'text':'Test.', 'language':'English','speaker':'Ryan'},
            headers={'Authorization':'Bearer '+token}).status_code == 200
        assert consume(envelope).returncode == 2  # existing token never overwritten
    assert subprocess.run(['node',str(helper),'init',str(state)],capture_output=True).returncode != 0
    assert subprocess.run(['node',str(helper),'fetch',str(state),'http://localhost/bootstrap'],capture_output=True).returncode != 0
    (state/'private-key.pem').chmod(0o644)
    assert consume(envelope).returncode == 2


def test_node_real_https_bootstrap_to_fixture(tmp_path):
    import requests
    import uvicorn
    helper = Path(__file__).resolve().parents[1]/'scripts/nosana_access.mjs'
    state = tmp_path/'https-operator'
    metadata = json.loads(subprocess.run(['node',str(helper),'init',str(state)],
        capture_output=True,check=True).stdout)
    cert, key = tmp_path/'cert.pem', tmp_path/'tls.pem'
    subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes',
        '-keyout',str(key),'-out',str(cert),'-days','1','-subj','/CN=localhost',
        '-addext','subjectAltName=IP:127.0.0.1'],capture_output=True,check=True)
    app = create_worker(FixtureEngine, bootstrap_public_key=(state/'public-key.pem').read_text(),
        bootstrap_attempt=metadata['attempt'])
    sock = socket.socket();sock.bind(('127.0.0.1',0));port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app,log_level='critical',access_log=False,
        timeout_keep_alive=1,timeout_graceful_shutdown=2,
        ssl_keyfile=str(key),ssl_certfile=str(cert)))
    thread = threading.Thread(target=lambda:server.run(sockets=[sock]),daemon=True)
    thread.start()
    try:
        until = time.monotonic()+15
        while not server.started and thread.is_alive() and time.monotonic()<until:
            time.sleep(0.05)
        assert server.started
        endpoint = f'https://127.0.0.1:{port}'
        result = subprocess.run(['node',str(helper),'fetch',str(state),endpoint+'/bootstrap'],
            env={**os.environ,'NODE_EXTRA_CA_CERTS':str(cert)},capture_output=True,timeout=20)
        assert result.returncode == 0, 'Node TLS bootstrap fetch rejected'
        assert json.loads(result.stdout)['tokenFile'] == str(state/'service-token')
        session = requests.Session();session.trust_env=False
        token = (state/'service-token').read_text()
        audio = session.post(endpoint+'/synthesize',json={'text':'Test.','language':'English','speaker':'Ryan'},
            headers={'Authorization':'Bearer '+token},verify=str(cert),timeout=10)
        assert audio.status_code == 200 and audio.content.startswith(b'RIFF')
        audio.close()
        session.close()
    finally:
        server.should_exit=True
        thread.join(10)
        sock.close()
    assert not thread.is_alive()


@pytest.mark.parametrize('attempt', [None, '', '12', 'g'*32, '12'*17])
def test_bootstrap_bad_attempt_rejected(keys, attempt):
    _, public = keys
    with pytest.raises(ValueError):
        create_worker(FixtureEngine, bootstrap_public_key=public.read_text(), bootstrap_attempt=attempt)
