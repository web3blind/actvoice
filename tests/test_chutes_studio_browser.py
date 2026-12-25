"""Offline browser journey through real studio routes, with no external requests."""
import shutil

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app import chutes_studio as studio


def test_keyboard_approval_and_partial_download(tmp_path, monkeypatch):
    playwright = pytest.importorskip('playwright.sync_api')
    executable = shutil.which('chromium')
    if executable is None:
        pytest.skip('installed Chromium required for offline browser check')
    monkeypatch.setenv('ACTVOICE_CHUTES_ENABLE', '1')
    monkeypatch.setenv('ACTVOICE_CHUTES_STATE', str(tmp_path))
    tmp_path.chmod(0o700)
    monkeypatch.setattr(studio.oauth, 'create_app', FastAPI)
    monkeypatch.setattr(studio.oauth, 'csrf', lambda r: 'session')
    def identity(r):
        if r.method == 'POST' and r.headers.get('x-csrf-token') != 'session':
            raise HTTPException(403)
        return 'actor', 'offline-canary'
    monkeypatch.setattr(studio.oauth, 'identity', identity)
    budgets = []
    async def ensure(r, minimum_seconds):
        budgets.append(minimum_seconds)
        return identity(r)
    monkeypatch.setattr(studio.oauth, 'ensure_access', ensure)
    def render(*args):
        raise studio.PartialRenderError(b'ID3silent-fixture', 1, 16)
    monkeypatch.setattr(studio, 'render_script', render)
    with TestClient(studio.create_app(), base_url='https://studio.example') as client:
        with playwright.sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=executable, headless=True,
                args=['--no-sandbox', '--disable-dev-shm-usage', '--disable-background-networking'])
            try:
                context = browser.new_context(service_workers='block', viewport={'width': 390, 'height': 844})
                def route_request(route):
                    request = route.request
                    assert request.url.startswith('https://studio.example/')
                    response = client.request(request.method, request.url,
                        content=request.post_data_buffer, headers=request.headers)
                    route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)
                context.route('**/*', route_request)
                page = context.new_page()
                errors = []
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.goto('https://studio.example/studio')
                page.get_by_label('Сценарий', exact=True).fill('\n'.join(['Ryan: x'] * 16))
                page.get_by_role('button', name='Проверить без озвучки').click()
                playwright.expect(page.locator('#summary')).to_contain_text('Запросов: до 16')
                playwright.expect(page.locator('#summary')).to_contain_text('$0.000625')
                playwright.expect(page.locator('#heading')).to_be_focused()
                playwright.expect(page.locator('#render')).to_be_disabled()
                page.get_by_role('checkbox').check()
                page.locator('#render').focus()
                page.keyboard.press('Enter')
                playwright.expect(page.locator('#download')).to_be_visible()
                playwright.expect(page.locator('#status')).to_contain_text('Сохранены 1 из 16')
                playwright.expect(page.locator('#download')).to_be_focused()
                assert page.locator('#download').get_attribute('download') == 'scene-partial.mp3'
                assert budgets == [840]
                assert page.get_by_role('link', name='Использование и фактические списания Chutes (новая вкладка)').get_attribute('href') == 'https://chutes.ai/account/usage/'
                assert not errors
            finally:
                browser.close()
