"""Credential-free user E2E: real Chromium + hosted HTTPS ASGI API.

All browser requests pass through the actual combined ASGI application, including
HTML, JS, CSS and language query strings. Only external lifecycle I/O is replaced;
publication, launch, teardown and settlement transitions execute real code.
"""
from contextlib import contextmanager
from functools import partial
import importlib.util
from pathlib import Path
import shutil
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient
from playwright.sync_api import sync_playwright, expect

from app import nosana_hosted as hosted
from test_nosana_hosted import KEY, provider_fixture

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = 'https://actvoice.xyz'
CANARY = KEY
MARKET = 'An4tqwD3mTzRipAdVxqSNrTtGfiqRh9DSgUjZ86zNrDa'
AUDIO = b'opaque-uploaded-fixture'


@pytest.fixture
def offline(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    lifecycle = hosted.lifecycle
    def forbidden(*args, **kwargs):
        raise AssertionError('No external network or real worker allowed')
    monkeypatch.setattr(lifecycle.requests.Session, 'request', forbidden)
    monkeypatch.setattr(lifecycle, 'quote', lambda *args: {
        'maximum_quoted_usd': '0.55', 'market': MARKET, 'name': 'RTX 4090', 'timeout': 3600})
    private = tmp_path / 'nosana'
    private.mkdir(mode=0o700)
    monkeypatch.setenv('ACTVOICE_NOSANA_STATE', str(private))
    child = hosted.create_app()
    settlement = ['0']
    _, provider_calls = provider_fixture(monkeypatch, child, None, settlement)
    provider_call = lifecycle.HTTP.call
    def markets(self, method, origin, path, *args, **kwargs):
        if path == '/markets/':
            assert method == 'GET'
            return [{'address': MARKET, 'name': 'RTX 4090', 'client': True}]
        return provider_call(self, method, origin, path, *args, **kwargs)
    monkeypatch.setattr(lifecycle.HTTP, 'call', markets)
    # Load the actual main application, using real stores pointed only at this
    # fixture. No frontend handlers, assets or API responses are replaced.
    from app import store, auth
    monkeypatch.setattr(store, 'ProjectStore', partial(store.ProjectStore,
        root=tmp_path / 'projects', db_path=tmp_path / 'main.sqlite3'))
    monkeypatch.setattr(auth, 'AgentAuthStore', partial(auth.AgentAuthStore,
        path=tmp_path / 'agents.json', db_path=tmp_path / 'main.sqlite3'))
    spec = importlib.util.spec_from_file_location('offline_actvoice_main', ROOT / 'app/main.py')
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    hosted.mount_app(module.app, child)
    with TestClient(module.app, base_url=ORIGIN) as client:
        client.settlement = settlement
        client.provider_calls = provider_calls
        yield client
    assert all(not e.nosana_key and e.approval is None for e in child.state.sessions.entries.values())
    module.render_queue.executor.shutdown(wait=True)


@contextmanager
def browser_page(client, *, language='en', abort_start=False, reject_start=None):
    executable = shutil.which('chromium')
    assert executable, 'Chromium required; browser acceptance must not silently skip'
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=executable, headless=True,
            args=['--no-sandbox', '--disable-dev-shm-usage', '--disable-background-networking'])
        try:
            context = browser.new_context(service_workers='block', viewport={'width': 390, 'height': 844})
            requests, errors = [], []
            def dispatch(route):
                request = route.request
                parsed = urlsplit(request.url)
                headers = request.all_headers()
                assert f'{parsed.scheme}://{parsed.netloc}' == ORIGIN
                assert CANARY not in request.url
                assert all(CANARY not in str(value) for value in headers.values())
                if parsed.path != '/nosana' and not parsed.path.startswith('/nosana/'):
                    assert hosted.COOKIE not in headers.get('cookie', '')
                requests.append((request.method, parsed.path, request.post_data))
                if parsed.path == '/nosana/api/start' and reject_start:
                    route.fulfill(status=reject_start)
                    return
                if parsed.path == '/nosana/api/start' and abort_start:
                    route.abort('failed')
                    return
                # Browser cookies are the only identity source. The transport's
                # independent cookie jar must never repair missing browser cookies.
                client.cookies.clear()
                response = client.request(request.method, request.url,
                    content=request.post_data_buffer, headers=headers)
                route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)
            context.route('**/*', dispatch)
            page = context.new_page()
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.goto(ORIGIN + '/nosana?lang=' + language)
            expect(page.locator('#connect')).to_be_enabled()
            yield page, requests, errors
            assert not errors
            assert page.evaluate('document.documentElement.scrollWidth <= document.documentElement.clientWidth')
            assert page.evaluate('localStorage.length') == 0
            assert page.evaluate('sessionStorage.length') == 0
            assert CANARY not in page.content()
            cookies = context.cookies()
            session = next(c for c in cookies if c['name'] == hosted.COOKIE)
            assert session['secure'] and session['httpOnly'] and session['sameSite'] == 'Strict'
            assert session['path'] == '/nosana'
            assert not context.cookies(ORIGIN + '/mcp-guide')
        finally:
            browser.close()


def connect_and_quote(page):
    page.locator('#key').fill(CANARY)
    page.locator('#connect').click()
    expect(page.locator('#fields')).to_be_enabled()
    expect(page.locator('#key')).to_have_value('')
    page.locator('#text').fill('Ryan: Hello.\nVivian: Привет.')
    page.locator('#preview').click()
    expect(page.locator('#review-heading')).to_be_focused()
    expect(page.locator('#quote')).to_contain_text('0.55')
    expect(page.locator('#start')).to_be_disabled()


def test_combined_home_studio_and_guide_navigation(offline):
    with browser_page(offline) as (page, requests, errors):
        page.goto(ORIGIN + '/?lang=en')
        page.get_by_role('link', name='Open Nosana studio', exact=True).click()
        expect(page.locator('#connect')).to_be_enabled()
        expect(page.locator('html')).to_have_attribute('lang', 'en')
        page.locator('#guide').click()
        expect(page.get_by_role('heading', level=1)).to_have_text('From an idea to an approved scene')
        assert page.url == ORIGIN + '/mcp-guide?lang=en'
        assert not any(path.endswith('/start') for _, path, _ in requests)


def test_user_quote_single_launch_stop_verify_download(offline):
    with browser_page(offline) as (page, requests, errors):
        connect_and_quote(page)
        assert not any(path.endswith('/start') for _, path, _ in requests)
        page.get_by_role('checkbox').check()
        page.locator('#start').focus()
        page.keyboard.press('Enter')
        expect(page.locator('#status')).to_contain_text('settlement is still pending')
        expect(page.locator('#text')).to_be_disabled()
        assert all(e.nosana_key == CANARY for e in offline.app.state.nosana.state.sessions.entries.values())
        # Poll is a real status read, not a client-invented success.
        previous = sum(path.endswith('/status') for _, path, _ in requests)
        page.wait_for_timeout(3200)
        assert sum(path.endswith('/status') for _, path, _ in requests) > previous
        expect(page.locator('#stop')).to_be_disabled()
        expect(page.locator('#verification')).to_contain_text('Rental stop verified')
        assert any(path.endswith('/stop') for _, _, path in offline.provider_calls)
        offline.settlement[0] = '0.03'
        for entry in offline.app.state.nosana.state.sessions.entries.values():
            entry._next_readback = 0  # advance the 30s provider-read throttle
        expect(page.locator('#verification')).to_contain_text('not a verified per-job bill', timeout=8000)
        expect(page.locator('#verification')).to_contain_text('Rental stop verified')
        assert sum(path.endswith('/stop') for _, _, path in offline.provider_calls) == 1
        assert not any(path.endswith('/reconcile') for _, path, _ in requests)
        page.locator('#download').click()
        expect(page.locator('#save')).to_be_focused()
        with page.expect_download() as downloaded:
            page.locator('#save').click()
        assert Path(downloaded.value.path()).read_bytes() == AUDIO
        assert sum(path.endswith('/start') for _, path, _ in requests) == 1
        assert sum(CANARY in (body or '') for _, _, body in requests) == 1
        page.locator('#disconnect').click()
        expect(page.locator('#status')).to_contain_text('Revoke the temporary key')
        assert all(not e.nosana_key for e in offline.app.state.nosana.state.sessions.entries.values())


def test_ru_edit_invalidates_quote_language_and_reload_recovery(offline):
    with browser_page(offline, language='ru') as (page, requests, errors):
        connect_and_quote(page)
        page.get_by_role('checkbox').check()
        page.locator('#text').fill('Ryan: Изменённый сценарий.')
        expect(page.locator('#review')).to_be_hidden()
        page.locator('#preview').click()
        expect(page.locator('#review')).to_be_visible()
        page.get_by_role('button', name='English', exact=True).click()
        expect(page.locator('html')).to_have_attribute('lang', 'en')
        expect(page.locator('#quote')).to_contain_text('including fees')
        assert page.url.endswith('/nosana?lang=en')
        assert page.locator('#guide').get_attribute('href') == '/mcp-guide?lang=en'
        page.get_by_role('checkbox').check()
        page.locator('#start').click()
        expect(page.locator('#text')).to_be_disabled()
        page.reload()
        expect(page.locator('#reconcile')).to_be_enabled()
        expect(page.locator('#text')).to_be_disabled()
        expect(page.locator('#verification')).to_contain_text('Rental stop verified')
        assert sum(path.endswith('/start') for _, path, _ in requests) == 1


def test_uncertain_launch_never_replayed_after_refresh(offline):
    with browser_page(offline, abort_start=True) as (page, requests, errors):
        connect_and_quote(page)
        page.get_by_role('checkbox').check()
        page.locator('#start').click()
        expect(page.locator('#status')).to_contain_text('do not repeat the launch')
        page.locator('#refresh').click()
        expect(page.locator('#text')).to_be_disabled()
        expect(page.locator('#start')).to_be_disabled()
        assert sum(path.endswith('/start') for _, path, _ in requests) == 1


@pytest.mark.parametrize('status', [401, 403, 409, 502])
def test_rejected_launch_clears_approval_and_never_retries(offline, status):
    with browser_page(offline, reject_start=status) as (page, requests, errors):
        connect_and_quote(page)
        page.get_by_role('checkbox').check()
        page.locator('#start').click()
        expect(page.locator('#status')).to_contain_text(
            'Reload the page' if status in (401, 403) else 'do not repeat the launch')
        expect(page.locator('#text')).to_be_disabled()
        expect(page.locator('#start')).to_be_disabled()
        expect(page.locator('#download')).to_be_hidden()
        if status in (401, 403):
            expect(page.locator('#connect')).to_be_disabled()
        assert sum(path.endswith('/start') for _, path, _ in requests) == 1


def test_expired_review_requires_new_quote_and_consent(offline):
    with browser_page(offline) as (page, requests, errors):
        page.clock.install()
        connect_and_quote(page)
        page.get_by_role('checkbox').check()
        page.clock.fast_forward(180001)
        expect(page.locator('#review')).to_be_hidden()
        expect(page.locator('#status')).to_contain_text('Approval expired')
        page.locator('#preview').click()
        expect(page.locator('#review')).to_be_visible()
        expect(page.get_by_role('checkbox')).not_to_be_checked()
        expect(page.locator('#start')).to_be_disabled()
        assert not any(path.endswith('/start') for _, path, _ in requests)
