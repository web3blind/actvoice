"""Offline browser contracts for the local frontend; no provider calls or app.main import."""
import ast
import json
from pathlib import Path
import shutil

import pytest

ROOT = Path(__file__).resolve().parents[1]


def literal(name, file):
    tree = ast.parse((ROOT / file).read_text())
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return ast.literal_eval(node.value)
    raise AssertionError(name)


@pytest.fixture
def browser():
    pw = pytest.importorskip('playwright.sync_api')
    executable = shutil.which('chromium')
    if not executable:
        pytest.skip('installed Chromium required')
    with pw.sync_playwright() as driver:
        instance = driver.chromium.launch(executable_path=executable, headless=True,
            args=['--no-sandbox', '--disable-dev-shm-usage', '--disable-background-networking'])
        yield instance
        instance.close()


def test_local_quote_edit_approval_download_and_no_replay(browser):
    context = browser.new_context(viewport={'width': 390, 'height': 844}, service_workers='block')
    calls = []
    phase = {'value': 'idle'}
    def route(request):
        path = request.request.url.split('http://127.0.0.1:8766', 1)[1]
        if path == '/nosana':
            return request.fulfill(body=(ROOT / 'app/templates/nosana_studio.html').read_text(), content_type='text/html')
        if path in ('/nosana_studio.js', '/nosana_studio.css'):
            name = path.rsplit('/', 1)[1]
            return request.fulfill(body=(ROOT / 'app/assets' / name).read_text(), content_type='text/css' if name.endswith('.css') else 'application/javascript')
        assert request.request.headers['x-actvoice-session'] == 'offline-session-canary'
        assert 'offline-session-canary' not in request.request.url
        body = request.request.post_data_json if request.request.method == 'POST' else None
        calls.append((path, body))
        if path.endswith('/markets'):
            result = [{'name':'RTX 4090', 'address':'market-canary'}]
        elif path.endswith('/preview'):
            assert body['project']['characters'][0]['provider'] == 'nosana'
            assert body['project']['scenes'][0]['cues'] == []
            result = {'session_id':'session-1', 'approval':'approval-1', 'phase':'prepared',
                'quote':{'maximum_quoted_usd':'0.55', 'timeout':3600}, 'publication_notice':'Public technical definition only'}
        elif path.endswith('/start'):
            assert body == {'session_id':'session-1', 'approval':'approval-1', 'consent':'publish-and-charge-my-nosana-account'}
            phase['value'] = 'stopped_billing_unverified'
            result = {'session_id':'session-1', 'phase':'running'}
        elif path.endswith('/status'):
            result = {'session_id':'session-1', 'phase':phase['value'], 'download_ready':phase['value'] != 'idle'}
        elif path.endswith('/download'):
            return request.fulfill(body=b'ID3offline-fixture', content_type='audio/mpeg')
        else:
            raise AssertionError(path)
        request.fulfill(json=result)
    context.route('**/*', route)
    page = context.new_page()
    errors = []
    page.on('pageerror', lambda e: errors.append(str(e)))
    page.goto('http://127.0.0.1:8766/nosana')
    page.locator('#session').fill('offline-session-canary')
    page.locator('#connect').click()
    page.locator('#text').fill('Ryan: Привет.\nVivian: Hello.')
    page.locator('#preview').click()
    from playwright.sync_api import expect
    expect(page.locator('#review-heading')).to_be_focused()
    expect(page.locator('#quote')).to_contain_text('0.55')
    expect(page.locator('#start')).to_be_disabled()
    page.locator('#consent').check()
    page.locator('#text').fill('Ryan: Revised.')
    expect(page.locator('#review')).to_be_hidden()
    page.get_by_role('button', name='English', exact=True).click()
    expect(page.locator('html')).to_have_attribute('lang', 'en')
    page.locator('#preview').click()
    expect(page.locator('#script')).to_have_text('Ryan: Revised.')
    page.locator('#consent').check()
    page.locator('#start').focus()
    page.keyboard.press('Enter')
    expect(page.locator('#status')).to_contain_text('final charges are not yet verified')
    page.locator('#refresh').click()
    page.locator('#download').click()
    expect(page.locator('#save')).to_be_focused()
    assert page.locator('#save').get_attribute('href').startswith('blob:')
    assert len([p for p, _ in calls if p.endswith('/start')]) == 1
    assert page.evaluate('localStorage.length + sessionStorage.length') == 0
    assert page.locator('#session').input_value() == ''
    assert page.evaluate('document.documentElement.scrollWidth <= document.documentElement.clientWidth')
    assert not errors
    context.close()


def test_chutes_english_preview_and_edit_clears_consent(browser):
    context = browser.new_context(service_workers='block')
    def route(request):
        path = request.request.url.split('https://studio.example', 1)[1]
        if path == '/studio':
            request.fulfill(body=literal('PAGE', 'app/chutes_studio.py').replace('CSRF_VALUE', 'canary'), content_type='text/html')
        elif path == '/studio.js':
            request.fulfill(body=literal('JS', 'app/chutes_studio.py'), content_type='application/javascript')
        elif path == '/studio/preview':
            request.fulfill(json={'nonce':'one', 'language':'en', 'calls':1, 'text':'Ryan: Hello.',
                'tariff':{'usd_per_compute_second':'0.000625', 'usd_per_compute_hour':'2.25'}})
        else:
            raise AssertionError(path)
    context.route('**/*', route)
    page = context.new_page()
    page.goto('https://studio.example/studio')
    page.get_by_role('button', name='English', exact=True).click()
    page.get_by_label('Script', exact=True).fill('Ryan: Hello.')
    page.get_by_role('button', name='Preview without rendering').click()
    from playwright.sync_api import expect
    expect(page.locator('#summary')).to_contain_text('Approval expires in 3 minutes')
    expect(page.locator('#heading')).to_be_focused()
    page.get_by_role('checkbox').check()
    expect(page.locator('#render')).to_be_enabled()
    page.locator('#text').fill('Ryan: Changed.')
    expect(page.locator('#render')).to_be_disabled()
    expect(page.locator('#review')).to_be_hidden()
    context.close()


@pytest.mark.parametrize('language', ['en', 'ru'])
def test_homepage_provider_navigation_preserves_language_and_free_guide(browser, language):
    context = browser.new_context(service_workers='block')
    def route(request):
        request.fulfill(body=literal('HOME_HTML', 'app/main.py'), content_type='text/html')
    context.route('**/*', route)
    page = context.new_page()
    page.goto('https://actvoice.example/?lang=' + language)
    from playwright.sync_api import expect
    panel = page.locator('[data-language-panel=' + language + ']')
    expect(panel).to_be_visible()
    expect(panel.locator('a[href="/nosana?lang=' + language + '"]')).to_be_visible()
    expect(panel.locator('a[href="/chutes?lang=' + language + '"]')).to_be_visible()
    expect(panel.locator('a[href="/mcp-guide?lang=' + language + '"]').first).to_be_visible()
    assert not panel.locator('a[href="/studio"]').count()
    context.close()

@pytest.mark.parametrize('failure_code', [401, 502])
def test_uncertain_launch_is_not_replayed(browser, failure_code):
    context = browser.new_context(service_workers='block')
    launches = []
    def route(request):
        path = request.request.url.split('http://127.0.0.1:8766', 1)[1]
        if path == '/nosana':
            return request.fulfill(body=(ROOT / 'app/templates/nosana_studio.html').read_text(), content_type='text/html')
        if path in ('/nosana_studio.js', '/nosana_studio.css'):
            return request.fulfill(body=(ROOT / 'app/assets' / path[1:]).read_text(), content_type='text/css' if path.endswith('.css') else 'application/javascript')
        if path.endswith('/markets'):
            return request.fulfill(json=[{'name':'RTX 4090', 'address':'market'}])
        if path.endswith('/status'):
            return request.fulfill(json={'phase':'idle', 'download_ready':False})
        if path.endswith('/preview'):
            return request.fulfill(json={'session_id':'s', 'approval':'a', 'quote':{'maximum_quoted_usd':'0.5'}, 'publication_notice':'Public definition'})
        if path.endswith('/start'):
            launches.append(request.request.post_data_json)
            return request.fulfill(status=failure_code)
        raise AssertionError(path)
    context.route('**/*', route)
    page = context.new_page()
    page.goto('http://127.0.0.1:8766/nosana')
    page.get_by_role('button', name='English', exact=True).click()
    page.locator('#session').fill('offline-canary')
    page.locator('#connect').click()
    page.locator('#text').fill('Ryan: Hello.')
    page.locator('#preview').click()
    from playwright.sync_api import expect
    expect(page.locator('#review')).to_be_visible()
    page.locator('#consent').check()
    page.locator('#start').click()
    expect(page.locator('#status')).to_contain_text('replayed automatically' if failure_code == 401 else 'do not repeat')
    expect(page.locator('#start')).to_be_disabled()
    expect(page.locator('#preview')).to_be_disabled()
    expect(page.locator('#text')).to_be_disabled()
    assert len(launches) == 1
    assert page.evaluate('localStorage.length + sessionStorage.length') == 0
    assert not page.locator('#download').is_visible()
    context.close()

def test_local_frontend_against_real_companion_routes(browser, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app import nosana_studio as studio
    origin = 'http://127.0.0.1:8766'
    token = 'offline-session-' + 'x' * 40
    market = 'An4tqwD3mTzRipAdVxqSNrTtGfiqRh9DSgUjZ86zNrDa'
    tmp_path.chmod(0o700)
    def no_network(*args, **kwargs):
        raise AssertionError('Network forbidden')
    monkeypatch.setattr(studio.lifecycle.requests.Session, 'request', no_network)
    monkeypatch.setattr(studio.lifecycle, 'quote', lambda *args: {'maximum_quoted_usd':'0.55', 'market':market, 'timeout':3600})
    def markets(self, method, host, path, *args, **kwargs):
        assert path == '/markets/'
        return [{'client':True, 'name':'RTX 4090', 'address':market}]
    monkeypatch.setattr(studio.lifecycle.HTTP, 'call', markets)
    with TestClient(studio.create_app(tmp_path, 'offline-nosana', 'offline-pinata', token), base_url=origin) as client:
        context = browser.new_context(service_workers='block')
        def route(request):
            req = request.request
            assert req.url.startswith(origin + '/')
            response = client.request(req.method, req.url, headers=req.headers, content=req.post_data_buffer)
            request.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)
        context.route('**/*', route)
        page = context.new_page()
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.goto(origin + '/nosana')
        page.locator('#session').fill(token)
        page.locator('#connect').click()
        page.locator('#text').fill('Ryan: Привет.\nVivian: Hello.')
        page.locator('#preview').click()
        from playwright.sync_api import expect
        expect(page.locator('#review')).to_be_visible()
        expect(page.locator('#quote')).to_contain_text('0.55')
        expect(page.locator('#publication')).to_contain_text('not IPFS')
        assert client.app.state.companion.state()['phase'] == 'prepared'
        assert not errors
        context.close()
