"""Real OpenSSL/Node interoperability; synthetic worker is not GPU proof."""
import base64
import json
from pathlib import Path
import subprocess

from fastapi.testclient import TestClient
import pytest
from app.nosana_worker import create_worker
from tests.nosana_fixture import FixtureEngine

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
