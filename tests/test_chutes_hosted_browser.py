"""Real Chromium, offline network interception to actual BYOK ASGI routes; no Puppeteer."""
import re
import shutil

import pytest
from fastapi.testclient import TestClient

from app import chutes_hosted as hosted

playwright = pytest.importorskip('playwright.sync_api')
expect, sync_playwright = playwright.expect, playwright.sync_playwright
pytestmark = pytest.mark.skipif(shutil.which('chromium') is None, reason='installed Chromium required')

CANARY = 'cpk_' + 'a' * 32 + '.' + 'b' * 32 + '.' + 'C' * 32


def test_keyboard_byok_partial_download_and_no_secret_storage(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    monkeypatch.setenv('ACTVOICE_CHUTES_BYOK_ENABLE', '1')
    monkeypatch.setenv('ACTVOICE_CHUTES_BYOK_STATE', str(tmp_path))
    calls = []
    def render(text, language, key):
        calls.append((text, language, key))
        raise hosted.PartialRenderError(b'ID3silent-fixture', 1, 2, True)
    monkeypatch.setattr(hosted, 'render_script', render)
    with TestClient(hosted.create_app(), base_url=hosted.ORIGIN) as client, sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=shutil.which('chromium'), headless=True,
            args=['--no-sandbox', '--disable-dev-shm-usage', '--disable-background-networking',
                  '--renderer-process-limit=1'])
        try:
            context = browser.new_context(service_workers='block', viewport={'width': 390, 'height': 844})
            posts = []
            def route_request(route):
                request = route.request
                assert request.url.startswith(hosted.ORIGIN + '/')
                if request.method == 'POST':
                    posts.append((request.url, request.post_data))
                response = client.request(request.method, request.url,
                    content=request.post_data_buffer, headers=request.headers)
                route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)
            context.route('**/*', route_request)
            page = context.new_page()
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.on('console', lambda message: errors.append(message.text) if message.type == 'error' else None)
            page.goto(hosted.ORIGIN + '/chutes')
            page.get_by_role('button', name='English', exact=True).click()
            page.get_by_label('Script', exact=True).fill('Ryan: Hello.\nVivian: Hi.')
            page.get_by_role('button', name='Preview without rendering').click()
            expect(page.locator('#review-heading')).to_be_focused()
            expect(page.locator('#quote-text')).to_have_text('Ryan: Hello.\nVivian: Hi.')
            expect(page.locator('#pricing')).to_contain_text('Not an exact scene price')
            assert calls == []
            expect(page.locator('#render')).to_be_disabled()
            page.get_by_label('Temporary Chutes API key', exact=True).fill(CANARY)
            page.locator('#key-scope').check()
            page.locator('#consent').check()
            expect(page.locator('#render')).to_be_enabled()
            # Editing exact script invalidates consent and clears the key before any POST.
            page.get_by_label('Script', exact=True).fill('Ryan: Changed.\nVivian: Hi.')
            expect(page.locator('#review')).to_be_hidden()
            expect(page.locator('#api-key')).to_have_value('')
            expect(page.locator('#render')).to_be_disabled()
            page.wait_for_timeout(1100)
            page.locator('#preview').click()
            expect(page.locator('#review')).to_be_visible()
            page.locator('#api-key').fill(CANARY)
            page.locator('#key-scope').check()
            page.locator('#consent').check()
            page.locator('#render').focus()
            page.keyboard.press('Enter')
            expect(page.locator('#download')).to_be_visible()
            expect(page.locator('#status')).to_contain_text('Saved 1 of 2 lines')
            expect(page.locator('#download')).to_be_focused()
            expect(page.locator('#api-key')).to_have_value('')
            assert page.locator('#download').get_attribute('download') == 'scene-partial.mp3'
            assert calls == [('Ryan: Changed.\nVivian: Hi.', 'ru', CANARY)]
            render_posts = [p for p in posts if p[0].endswith('/render')]
            assert len(render_posts) == 1
            assert all(CANARY not in raw for url, raw in posts if not url.endswith('/render'))
            assert page.evaluate('JSON.stringify(localStorage)') == '{}'
            assert page.evaluate('JSON.stringify(sessionStorage)') == '{}'
            assert CANARY not in page.content()
            assert CANARY not in str(context.cookies())
            assert page.evaluate('document.documentElement.scrollWidth <= document.documentElement.clientWidth')
            assert not errors
            with page.expect_download() as downloaded:
                page.locator('#download').click()
            assert downloaded.value.suggested_filename == 'scene-partial.mp3'
            assert downloaded.value.failure() is None
            page.locator('#disconnect').click()
            expect(page.locator('#review')).to_be_hidden()
            expect(page.locator('#api-key')).to_have_value('')
        finally:
            browser.close()


def test_browser_uncertain_failure_no_automatic_retry(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    monkeypatch.setenv('ACTVOICE_CHUTES_BYOK_ENABLE', '1')
    monkeypatch.setenv('ACTVOICE_CHUTES_BYOK_STATE', str(tmp_path))
    calls = []
    def render(*args):
        calls.append(1)
        raise RuntimeError('synthetic provider timeout')
    monkeypatch.setattr(hosted, 'render_script', render)
    with TestClient(hosted.create_app(), base_url=hosted.ORIGIN) as client, sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=shutil.which('chromium'), headless=True,
            args=['--no-sandbox', '--disable-dev-shm-usage', '--disable-background-networking',
                  '--renderer-process-limit=1'])
        try:
            context = browser.new_context(service_workers='block')
            def route_request(route):
                req = route.request
                assert req.url.startswith(hosted.ORIGIN + '/')
                response = client.request(req.method, req.url, content=req.post_data_buffer, headers=req.headers)
                route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)
            context.route('**/*', route_request)
            page = context.new_page()
            page.goto(hosted.ORIGIN + '/chutes')
            page.locator('[data-lang=en]').click()
            page.locator('#text').fill('Ryan: Hello.')
            page.locator('#preview').click()
            expect(page.locator('#review')).to_be_visible()
            page.locator('#api-key').fill(CANARY)
            page.locator('#key-scope').check()
            page.locator('#consent').check()
            page.locator('#render').click()
            expect(page.locator('#status')).to_contain_text('Charges are possible')
            page.wait_for_timeout(1000)
            assert calls == [1]
            expect(page.locator('#download')).to_be_hidden()
            expect(page.locator('#render')).to_be_disabled()
            expect(page.locator('#api-key')).to_have_value('')
        finally:
            browser.close()
