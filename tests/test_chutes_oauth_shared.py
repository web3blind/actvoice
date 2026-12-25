"""Shared-origin sidecar contracts. Only provider replies/rendering are fixtures."""
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from app import chutes_oauth as oauth
from app import chutes_studio as studio

ORIGIN = 'https://actvoice.example'
CANARIES = ('access-offline-canary', 'refresh-offline-canary', 'client-secret-offline-canary')


@pytest.fixture
def sidecar(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    monkeypatch.setenv('ACTVOICE_CHUTES_ENABLE', '1')
    monkeypatch.setenv('ACTVOICE_CHUTES_STATE', str(tmp_path))
    monkeypatch.setenv('CHUTES_OAUTH_CLIENT_ID', 'offline-client')
    monkeypatch.setenv('CHUTES_OAUTH_CLIENT_SECRET', CANARIES[2])
    monkeypatch.setenv('CHUTES_OAUTH_ORIGIN', ORIGIN)
    calls, renders = [], []
    faults = set()

    async def provider(path, data=None, token=None):
        calls.append((path, data, token))
        if path in faults:
            raise oauth._ProviderError()
        if path == '/idp/token':
            return dict(access_token=CANARIES[0], refresh_token=CANARIES[1],
                        expires_in=3600, token_type='Bearer', scope=oauth.SCOPES)
        if path == '/idp/userinfo':
            return {'sub': 'offline-subject'}
        assert path == '/idp/token/revoke'
        return {}

    monkeypatch.setattr(oauth, '_provider_request', provider)
    monkeypatch.setattr(studio, 'preflight', lambda text, lang: 180)

    def render(text, lang, token):
        renders.append((text, lang, token))
        return b'ID3offline-download-fixture'

    monkeypatch.setattr(studio, 'render_script', render)
    return studio.create_app(), calls, renders, faults


def sign_in(client):
    login = client.get('/login')
    assert login.headers['location'].startswith('https://api.chutes.ai/idp/authorize?')
    params = parse_qs(urlsplit(login.headers['location']).query)
    assert client.get('/oauth/callback', params={'state': params['state'][0],
                     'code': 'offline-code'}).headers['location'] == '/studio'
    session_page = client.get('/studio')
    match = re.search(r'<meta name="csrf" content="([^"]+)"', session_page.text)
    assert match is not None
    csrf = match[1]
    return {'Origin': ORIGIN, 'X-CSRF-Token': csrf}


def test_full_paths_landing_recovery_and_privacy(sidecar):
    app, calls, renders, _ = sidecar
    with TestClient(app, base_url=ORIGIN, follow_redirects=False) as client:
        for lang, label in [('ru', 'Войти через Chutes'), ('en', 'Sign in with Chutes')]:
            page = client.get('/chutes-login', params={'lang': lang})
            assert f'lang="{lang}"' in page.text and label in page.text
            assert 'href="/chutes"' in page.text and 'href="/nosana"' in page.text
        assert client.get('/studio').headers['location'] == '/chutes-login?signin=required'
        for path in ['/studio/preview', '/studio/render', '/disconnect']:
            result = client.post(path, content=b'invalid')
            assert result.status_code == 401
        assert calls == [] and renders == []
        verified = sign_in(client)
        responses = [client.get('/studio'), client.get('/studio.js')]
        preview = client.post('/studio/preview', headers=verified,
                              json={'text': 'Ryan: Hello.', 'language': 'en'})
        assert preview.status_code == 200 and not renders
        consent = {'nonce': preview.json()['nonce'], 'consent': 'charge-my-chutes-account'}
        other = TestClient(app, base_url=ORIGIN, follow_redirects=False)
        assert other.post('/studio/render', headers=verified, json=consent).status_code == 401
        assert client.post('/studio/render', json=consent).status_code == 403
        assert client.post('/studio/render', headers={**verified, 'Origin': 'https://evil.example'},
                           json=consent).status_code == 403
        assert not renders
        responses.append(client.post('/studio/render', headers=verified, json=consent))
        assert responses[-1].content == b'ID3offline-download-fixture'
        assert client.post('/studio/render', headers=verified, json=consent).status_code == 409
        assert len(renders) == 1
        for response in responses + [preview, client.get('/missing')]:
            assert response.headers['cache-control'] == 'no-store'
            assert response.headers['referrer-policy'] == 'no-referrer'
            assert response.headers['cross-origin-resource-policy'] == 'same-origin'
            assert response.headers['x-frame-options'] == 'DENY'
            for canary in CANARIES:
                assert canary not in response.text + str(response.headers)
        signed_out = client.post('/disconnect', headers={**verified, 'Accept': 'application/json'})
        assert signed_out.json() == {'disconnected': True}
        assert not client.cookies.get(oauth.COOKIE)
        assert client.get('/studio').headers['location'] == '/chutes-login?signin=required'
        assert client.get('/chutes-login?signin=signedout').status_code == 200


def test_rate_gates_before_media_probe_and_reset(sidecar, monkeypatch):
    app, _, renders, _ = sidecar
    probes = []
    monkeypatch.setattr(studio, 'preflight', lambda *args: probes.append(True) or 180)
    with TestClient(app, base_url=ORIGIN, follow_redirects=False) as client:
        verified = sign_in(client)
        for _ in range(12):
            assert client.post('/studio/preview', headers=verified,
                json={'text': 'Ryan: Hello.', 'language': 'en'}).status_code == 200
        limited = client.post('/studio/preview', headers=verified,
            json={'text': 'Ryan: Hello.', 'language': 'en'})
        assert limited.status_code == 429 and limited.headers['retry-after'] == '60'
        assert len(probes) == 12 and not renders
        app.state.chutes_oauth.rates.clear()
        assert client.post('/studio/preview', headers=verified,
            json={'text': 'Ryan: Hello.', 'language': 'en'}).status_code == 200
    anonymous = TestClient(app, base_url=ORIGIN, follow_redirects=False)
    for _ in range(12):
        assert anonymous.get('/login').status_code == 303
    limited = anonymous.get('/login')
    assert limited.status_code == 429 and 'href="/chutes-login"' in limited.text


def test_provider_error_is_scrubbed_and_revocation_failure_is_recoverable(sidecar):
    app, calls, renders, faults = sidecar
    with TestClient(app, base_url=ORIGIN, follow_redirects=False) as client:
        client.get('/login')
        response = client.get('/oauth/callback?error=secret-provider-message&state=bad&code=secret-code')
        assert response.headers['location'] == '/chutes-login?signin=failed'
        assert not calls and not renders
        assert 'secret-' not in client.get(response.headers['location']).text
        verified = sign_in(client)
        faults.add('/idp/token/revoke')
        response = client.post('/disconnect', headers={**verified, 'Accept': 'application/json'})
        assert response.status_code == 502 and not app.state.chutes_oauth.sessions
        assert not client.cookies.get(oauth.COOKIE)
        assert 'revocation was not confirmed' in client.get('/chutes-login?signin=unconfirmed').text


def test_cookie_scope_and_disabled_factory(sidecar, monkeypatch):
    app, _, _, _ = sidecar
    with TestClient(app, base_url=ORIGIN, follow_redirects=False) as client:
        response = client.get('/login')
        cookie = response.headers['set-cookie']
        assert cookie.startswith(oauth.FLOW_COOKIE + '=')
        for flag in ['Secure', 'HttpOnly', 'SameSite=lax', 'Path=/']:
            assert flag in cookie
        assert 'Domain=' not in cookie
        verified = sign_in(client)
        assert verified['X-CSRF-Token']
        assert client.get('/login', headers={'Host': 'hostile.example'}).status_code == 400
    monkeypatch.setenv('ACTVOICE_CHUTES_ENABLE', '0')
    with pytest.raises(RuntimeError, match='disabled'):
        studio.create_app()


def test_factory_does_not_load_dotenv_or_import_core(tmp_path):
    tmp_path.chmod(0o700)
    environment = {
        'PATH': os.environ.get('PATH', ''), 'TMPDIR': str(tmp_path),
        'ACTVOICE_CHUTES_ENABLE': '1', 'ACTVOICE_CHUTES_STATE': str(tmp_path),
        'CHUTES_OAUTH_CLIENT_ID': 'offline-client', 'CHUTES_OAUTH_CLIENT_SECRET': CANARIES[2],
        'CHUTES_OAUTH_ORIGIN': ORIGIN,
    }
    script = '''
import sys
def guard(event, args):
    if event == 'open' and str(args[0]).split('/')[-1] == '.env':
        raise AssertionError('Local environment file access is forbidden')
sys.addaudithook(guard)
from app.chutes_studio import create_app
assert 'app.main' not in sys.modules
app = create_app()
assert 'app.main' not in sys.modules
assert {r.path for r in app.routes} == {'/', '/chutes-login', '/login', '/oauth/callback',
    '/studio', '/studio.js', '/studio/preview', '/studio/render', '/disconnect'}
print('isolated factory: no core import, no dotenv read, exact full paths')
'''
    result = subprocess.run([sys.executable, '-c', script],
        cwd=Path(__file__).resolve().parents[1], env=environment,
        text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert 'isolated factory:' in result.stdout
