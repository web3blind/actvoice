"""Real OAuth/studio/ledger boundary with synthetic provider responses only."""
import json
import re
import socket
import sqlite3
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from app import chutes_oauth as oauth
from app import chutes_studio as studio


ORIGIN = 'https://studio.example'
SCENE = {'text': 'Ryan: Hello.\nVivian: Welcome.', 'language': 'en'}


@pytest.fixture
def connected(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    for key, value in {
        'ACTVOICE_CHUTES_ENABLE': '1', 'ACTVOICE_CHUTES_STATE': str(tmp_path),
        'CHUTES_OAUTH_CLIENT_ID': 'synthetic-client',
        'CHUTES_OAUTH_CLIENT_SECRET': 'synthetic-secret',
        'CHUTES_OAUTH_ORIGIN': ORIGIN,
    }.items():
        monkeypatch.setenv(key, value)
    provider_calls = []
    renders = []

    def no_network(*args, **kwargs):
        raise AssertionError('Network forbidden in offline integration test')

    monkeypatch.setattr(socket, 'create_connection', no_network)
    monkeypatch.setattr(socket, 'getaddrinfo', no_network)

    async def provider(path, data=None, token=None):
        provider_calls.append((path, data, token))
        if path == '/idp/token':
            assert data['grant_type'] == 'authorization_code'
            assert data['redirect_uri'] == ORIGIN + oauth.CALLBACK
            assert data['client_id'] == 'synthetic-client'
            assert data['client_secret'] == 'synthetic-secret'
            return {'access_token': 'cak_synthetic', 'refresh_token': 'refresh_synthetic',
                    'token_type': 'Bearer', 'expires_in': 3600, 'scope': oauth.SCOPES}
        if path == '/idp/userinfo':
            assert token == 'cak_synthetic'
            return {'sub': 'synthetic-user'}
        assert path == '/idp/token/revoke'
        return {}

    monkeypatch.setattr(oauth, '_provider_request', provider)
    monkeypatch.setattr(studio, 'preflight', lambda text, lang: 180)

    def render(text, lang, token):
        renders.append((text, lang, token))
        return b'ID3silent-fixture'

    monkeypatch.setattr(studio, 'render_script', render)
    app = studio.create_app()
    with TestClient(app, base_url=ORIGIN, follow_redirects=False) as client:
        denied = client.get('/studio')
        assert denied.status_code == 303 and denied.headers['location'] == '/chutes-login?signin=required'
        assert client.post('/studio/preview', json=SCENE).status_code == 401
        login = client.get('/login')
        assert login.status_code == 303
        params = parse_qs(urlsplit(login.headers['location']).query)
        assert params['scope'] == [oauth.SCOPES]
        assert params['code_challenge_method'] == ['S256']
        callback = client.get(oauth.CALLBACK, params={
            'state': params['state'][0], 'code': 'synthetic-code'})
        assert callback.status_code == 303 and callback.headers['location'] == '/studio'
        page = client.get('/studio')
        assert page.status_code == 200
        assert 'cak_synthetic' not in page.text and 'refresh_synthetic' not in page.text
        csrf = re.search(r'<meta name="csrf" content="([^"]+)"', page.text)[1]
        client.headers.update({'Origin': ORIGIN, 'X-CSRF-Token': csrf})
        yield client, app, renders, provider_calls, tmp_path / 'usage.sqlite3'


@pytest.mark.parametrize('partial', [False, True])
def test_connected_approval_render_replay_and_disconnect(connected, monkeypatch, partial):
    client, app, renders, provider_calls, ledger = connected
    if partial:
        def interrupted(text, lang, token):
            renders.append((text, lang, token))
            raise studio.PartialRenderError(b'ID3prefix-fixture', 1, 2, True)
        monkeypatch.setattr(studio, 'render_script', interrupted)
    preview = client.post('/studio/preview', json=SCENE)
    assert preview.status_code == 200 and preview.json()['calls'] == 2
    assert renders == [] and len(provider_calls) == 2
    approval = {'nonce': preview.json()['nonce'], 'consent': 'charge-my-chutes-account'}
    for headers in [{'Origin': 'https://evil.example'}, {'X-CSRF-Token': 'wrong'}]:
        assert client.post('/studio/render', json=approval, headers=headers).status_code == 403
    ambiguous = json.dumps(approval)[:-1] + ',"consent":"charge-my-chutes-account"}'
    assert client.post('/studio/render', content=ambiguous,
                       headers={'Content-Type': 'application/json'}).status_code == 400
    assert not renders
    result = client.post('/studio/render', json=approval)
    assert result.status_code == 200 and result.headers['content-type'] == 'audio/mpeg'
    assert result.headers['cache-control'] == 'no-store'
    assert renders == [(SCENE['text'], SCENE['language'], 'cak_synthetic')]
    with sqlite3.connect(ledger) as db:
        assert db.execute('SELECT lines FROM usage').fetchall() == [(2,)]
        assert db.execute('SELECT count(*) FROM active').fetchone() == (0,)
    if partial:
        assert result.content == b'ID3prefix-fixture'
        assert result.headers['x-actvoice-result'] == 'partial'
        assert result.headers['x-actvoice-completed-lines'] == '1'
        denied = client.get('/studio')
        assert denied.status_code == 303 and denied.headers['location'] == '/chutes-login?signin=required'
        assert client.post('/studio/preview', json=SCENE).status_code == 401
        assert client.post('/studio/render', json=approval).status_code == 401
    else:
        assert result.content == b'ID3silent-fixture'
        assert client.post('/studio/render', json=approval).status_code == 409
        disconnected = client.post('/disconnect')
        assert disconnected.status_code == 303
        denied = client.get('/studio')
        assert denied.status_code == 303 and denied.headers['location'] == '/chutes-login?signin=required'
        assert client.post('/studio/preview', json=SCENE).status_code == 401
    assert app.state.chutes_oauth.sessions == {}
    revoked = [data['token_type_hint'] for path, data, _ in provider_calls
               if path == '/idp/token/revoke']
    assert revoked == ['access_token', 'refresh_token']
    assert len(renders) == 1


def test_oauth_not_silently_replaced_by_api_key(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    monkeypatch.setenv('ACTVOICE_CHUTES_ENABLE', '1')
    monkeypatch.setenv('ACTVOICE_CHUTES_STATE', str(tmp_path))
    monkeypatch.delenv('CHUTES_OAUTH_CLIENT_ID', raising=False)
    monkeypatch.delenv('CHUTES_OAUTH_CLIENT_SECRET', raising=False)
    monkeypatch.setenv('CHUTES_API_KEY', 'synthetic-unapproved-fallback')
    with pytest.raises(ValueError, match='OAuth client configuration is required'):
        studio.create_app()
    assert not (tmp_path / 'usage.sqlite3').exists()
