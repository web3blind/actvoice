import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app import chutes_studio as studio


@pytest.fixture
def browser(tmp_path, monkeypatch):
    monkeypatch.setenv('ACTVOICE_CHUTES_ENABLE', '1')
    monkeypatch.setenv('ACTVOICE_CHUTES_STATE', str(tmp_path))
    tmp_path.chmod(0o700)
    monkeypatch.setattr(studio.oauth, 'create_app', FastAPI)
    monkeypatch.setattr(studio.oauth, 'csrf', lambda r: 'session')

    def identity(r):
        if r.method == 'POST' and r.headers.get('x-csrf-token') != 'session':
            raise HTTPException(403)
        return 'actor', 'private-canary'

    monkeypatch.setattr(studio.oauth, 'identity', identity)
    async def ensure_access(r, minimum_seconds):
        assert minimum_seconds >= 180
        return identity(r)
    monkeypatch.setattr(studio.oauth, 'ensure_access', ensure_access)
    with TestClient(studio.create_app(), base_url='https://studio.example') as client:
        client.headers.update({'X-CSRF-Token': 'session'})
        yield client


SCENE = {'text': 'Ryan: Where are we?\nVivian: At home.', 'language': 'en'}


def approved(client):
    preview = client.post('/studio/preview', json=SCENE)
    assert preview.status_code == 200 and preview.json()['calls'] == 2
    assert 'private-canary' not in preview.text
    assert preview.headers['cache-control'] == 'no-store'
    return {'nonce': preview.json()['nonce'], 'consent': 'charge-my-chutes-account'}


def test_shutdown_cancellation_keeps_reservation(browser, monkeypatch, tmp_path):
    import asyncio
    import sqlite3
    import threading
    from concurrent.futures import ThreadPoolExecutor, CancelledError

    started, release, finished = threading.Event(), threading.Event(), threading.Event()
    monkeypatch.setattr(studio, 'preflight', lambda *_: 180)

    def block(*args):
        started.set()
        try:
            assert release.wait(15)
            return b'fixture'
        finally:
            finished.set()

    async def cancel_supervisor():
        target, = [t for t in asyncio.all_tasks() if t.get_coro().__qualname__.endswith('.supervised')]
        target.cancel()
        await asyncio.gather(target, return_exceptions=True)

    monkeypatch.setattr(studio, 'render_script', block)
    with ThreadPoolExecutor(1) as pool:
        req = pool.submit(browser.post, '/studio/render', json=approved(browser))
        try:
            assert started.wait(5)
            browser.portal.call(cancel_supervisor)
            with sqlite3.connect(tmp_path / 'usage.sqlite3') as db:
                assert db.execute('select count(*) from active').fetchone() == (1,)
        finally:
            release.set()
            assert finished.wait(5)
        try:
            req.result(timeout=5)
        except (CancelledError, RuntimeError):
            pass


def test_approval_is_the_only_route_to_charge(browser, monkeypatch):
    called = []

    def render(*args):
        called.append(args)
        return b'fixture'

    monkeypatch.setattr(studio, 'render_script', render)
    page = browser.get('/studio')
    assert 'private-canary' not in page.text
    assert 'frame-ancestors' in page.headers['content-security-policy']
    data = approved(browser)
    for invalid in [dict(data, text='replacement'), dict(data, consent='no'), {}]:
        assert browser.post('/studio/render', json=invalid).status_code == 400
    assert browser.post('/studio/render', json=data, headers={'X-CSRF-Token': 'wrong'}).status_code == 403
    assert not called
    out = browser.post('/studio/render', json=data)
    assert out.content == b'fixture' and out.headers['content-type'] == 'audio/mpeg'
    assert browser.post('/studio/render', json=data).status_code == 409
    assert called == [(SCENE['text'], 'en', 'private-canary')]


def test_ambiguous_failure_never_retries(browser, monkeypatch):
    calls = []

    def fail(*args):
        calls.append(True)
        raise TimeoutError('private-canary')

    monkeypatch.setattr(studio, 'render_script', fail)
    data = approved(browser)
    response = browser.post('/studio/render', json=data)
    assert response.status_code == 502 and 'private-canary' not in response.text
    assert browser.post('/studio/render', json=data).status_code == 409
    assert browser.post('/studio/render', json=approved(browser)).status_code == 409
    assert len(calls) == 1


@pytest.mark.parametrize('path,body', [
    ('/studio/preview', '{"text":"Ryan: original","text":"Ryan: replacement","language":"en"}'),
    ('/studio/render', '{"nonce":"n","consent":"no","consent":"charge-my-chutes-account"}'),
])
def test_duplicate_json_fields_never_reach_approval_or_spending(browser, monkeypatch, path, body):
    calls = []
    monkeypatch.setattr(studio, 'preflight', lambda *args: calls.append('preflight') or 180)
    monkeypatch.setattr(studio, 'render_script', lambda *args: calls.append('render'))
    response = browser.post(path, content=body, headers={'Content-Type': 'application/json'})
    assert response.status_code == 400
    assert calls == []


def test_bad_preview(browser):
    for item in [dict(SCENE, language='xx'), dict(SCENE, token='other'), dict(SCENE, text='no voice')]:
        assert browser.post('/studio/preview', json=item).status_code == 400
    assert browser.post('/studio/preview', json=dict(SCENE, text='x'*100001)).status_code == 413


def test_long_scene_preflight_refreshes_full_budget_before_spend(browser, monkeypatch):
    events = []
    text = '\n'.join(['Ryan: x'] * 64)
    async def ensure(r, minimum_seconds):
        events.append(('ensure', minimum_seconds))
        return 'actor', 'fresh-canary'
    monkeypatch.setattr(studio.oauth, 'ensure_access', ensure)
    monkeypatch.setattr(studio, 'render_script', lambda *args: events.append(('render', args)) or b'fixture')
    p = browser.post('/studio/preview', json={'text': text, 'language': 'en'}).json()
    assert p['calls'] == 64 and p['budget_seconds'] == 3000
    assert p['tariff']['kind'] == 'estimate' and p['tariff']['total_usd'] is None
    assert p['tariff']['usd_per_compute_second'] == 0.000625
    response = browser.post('/studio/render', json={'nonce': p['nonce'], 'consent': 'charge-my-chutes-account'})
    assert response.status_code == 200
    assert events == [('ensure', 3000), ('render', (text, 'en', 'fresh-canary'))]


def test_failed_refresh_does_not_consume_approval_or_spend(browser, monkeypatch):
    data = approved(browser)
    calls = []
    async def fail(r, minimum_seconds):
        raise HTTPException(401, 'Sign in again')
    monkeypatch.setattr(studio.oauth, 'ensure_access', fail)
    monkeypatch.setattr(studio, 'render_script', lambda *a: calls.append(a))
    assert browser.post('/studio/render', json=data).status_code == 401
    assert not calls


@pytest.mark.parametrize('rejected', [False, True])
@pytest.mark.parametrize('storage_fault', [False, True])
def test_partial_download_and_revocation(browser, monkeypatch, rejected, storage_fault):
    if storage_fault:
        def unavailable(self, sub):
            raise studio.sqlite3.OperationalError('busy')
        monkeypatch.setattr(studio.Allowance, 'finish', unavailable)
    invalidated = []
    async def invalidate(r):
        invalidated.append(True)
        response = studio.Response(status_code=401)
        response.delete_cookie('session')
        return response
    monkeypatch.setattr(studio.oauth, 'invalidate', invalidate)
    def partial(*args):
        raise studio.PartialRenderError(b'ID3silent', 1, 2, rejected)
    monkeypatch.setattr(studio, 'render_script', partial)
    data = approved(browser)
    response = browser.post('/studio/render', json=data)
    assert response.status_code == 200 and response.content == b'ID3silent'
    assert response.headers['x-actvoice-result'] == 'partial'
    assert response.headers['x-actvoice-completed-lines'] == '1'
    assert response.headers['x-actvoice-total-lines'] == '2'
    assert 'scene-partial.mp3' in response.headers['content-disposition']
    assert response.headers['cache-control'] == 'no-store'
    assert invalidated == ([True] if rejected else [])
    assert ('set-cookie' in response.headers) is rejected
    assert browser.post('/studio/render', json=data).status_code == 409
