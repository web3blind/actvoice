"""Chromium drives the real OAuth sidecar; no credentials or external network."""
import html
import shutil
import ssl
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from app import chutes_oauth as oauth
from app import chutes_studio as studio
from test_chutes_oauth_shared import CANARIES, sidecar


def test_isolated_chromium_home_oauth_preview_recovery_and_signout(sidecar, tmp_path, monkeypatch):
    pw = pytest.importorskip('playwright.sync_api')
    executable = shutil.which('chromium')
    if executable is None:
        pytest.skip('installed Chromium required')
    _, provider_calls, renders, faults = sidecar
    monkeypatch.chdir(tmp_path)
    from app import main

    artifacts, posts, errors, console_errors, blocked = [], [], [], [], []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass  # Even synthetic callback queries must not be access-logged.

        def do_GET(self):
            self.dispatch()

        def do_POST(self):
            self.dispatch()

        def dispatch(self):
            if self.path.startswith('/fixture/authorize?'):
                # The consent fixture is cross-site: app host-only cookies must
                # not follow the browser to the synthetic identity provider.
                assert oauth.COOKIE not in self.headers.get('Cookie', '')
                assert oauth.FLOW_COOKIE not in self.headers.get('Cookie', '')
                params = parse_qs(urlsplit(self.path).query)
                assert params['scope'] == [oauth.SCOPES]
                assert params['code_challenge_method'] == ['S256']
                assert params['redirect_uri'] == [ORIGIN + '/oauth/callback']
                callback = ORIGIN + '/oauth/callback?code=offline-code&state=' + params['state'][0]
                body = ('<html lang="en"><main><a href="' + html.escape(callback, quote=True)
                        + '">Approve fixture sign-in</a></main></html>').encode()
                self.send_response(200)
                self.send_header('Content-Type', 'text/html')
                self.send_header('Referrer-Policy', 'no-referrer')
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path == '/favicon.ico':
                self.send_response(204)
                self.end_headers()
                return
            body = self.rfile.read(int(self.headers.get('Content-Length', 0)))
            headers = dict(self.headers)
            if self.command == 'POST':
                posts.append((urlsplit(self.path).path, body.decode()))
            if self.path == '/':
                response = public.get('/', headers={k: v for k, v in headers.items()
                                                    if k.lower() not in ('cookie', 'authorization')})
            else:
                # Browser cookies, never TestClient's jar, own each independent context.
                client.cookies.clear()
                response = client.request(self.command, self.path, content=body, headers=headers)
            artifacts.append(response.text + str(response.headers))
            self.send_response(response.status_code)
            for name, value in response.headers.multi_items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(response.content)

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    ORIGIN = 'https://127.0.0.1:' + str(server.server_port)
    fixture_origin = 'https://localhost:' + str(server.server_port)
    # Keep every real 303 hop offline. The fixed official URL is separately
    # verified by protocol tests; this one provider URL is a local consent fixture.
    monkeypatch.setenv('CHUTES_OAUTH_ORIGIN', ORIGIN)
    monkeypatch.setattr(oauth, 'AUTHORIZE', fixture_origin + '/fixture/authorize')
    app = studio.create_app()
    key, cert = tmp_path / 'fixture.key', tmp_path / 'fixture.crt'
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                    '-keyout', str(key), '-out', str(cert), '-subj', '/CN=localhost'],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)
    server.socket = tls.wrap_socket(server.socket, server_side=True)

    with TestClient(app, base_url=ORIGIN, follow_redirects=False) as client, \
            TestClient(main.app, base_url=ORIGIN) as public, pw.sync_playwright() as playwright:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        browser = playwright.chromium.launch(executable_path=executable, headless=True,
            args=['--no-sandbox', '--disable-dev-shm-usage', '--disable-background-networking',
                  '--renderer-process-limit=1', '--no-proxy-server',
                  '--host-resolver-rules=MAP localhost 127.0.0.1, MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'])

        def intercept(route):
            request = route.request
            if request.url.startswith(ORIGIN + '/') or request.url.startswith(fixture_origin + '/'):
                route.continue_()
            else:
                blocked.append(request.url)
                route.abort()

        def context_page():
            context = browser.new_context(service_workers='block', locale='en-US', ignore_https_errors=True,
                                          viewport={'width': 390, 'height': 844})
            context.route('**/*', intercept)
            page = context.new_page()
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.on('console', lambda message: console_errors.append(message.text)
                    if message.type == 'error' else None)
            return context, page

        def login(page):
            page.get_by_role('link', name='Sign in with Chutes', exact=True).click()
            pw.expect(page.get_by_role('link', name='Approve fixture sign-in')).to_be_visible()
            page.get_by_role('link', name='Approve fixture sign-in').click()
            pw.expect(page.locator('#text')).to_be_visible()
            assert page.url == ORIGIN + '/studio'
            page.get_by_role('button', name='English', exact=True).click()

        def preview(page):
            page.get_by_label('Script', exact=True).fill('Ryan: Hello.\nVivian: Hi.')
            page.get_by_role('button', name='Preview without rendering').click()
            pw.expect(page.locator('#heading')).to_be_focused()
            pw.expect(page.locator('#summary')).to_contain_text('Up to 2 requests')
            pw.expect(page.locator('#render')).to_be_disabled()
            assert page.evaluate('document.documentElement.scrollWidth <= document.documentElement.clientWidth')

        try:
            first, page = context_page()
            second, outsider = context_page()
            page.goto(ORIGIN + '/')
            pw.expect(page.get_by_role('link', name='Sign in with Chutes — no API key needed')).to_be_visible()
            assert page.get_by_role('link', name='Open Chutes studio (BYOK)').get_attribute('href') == '/chutes?lang=en'
            assert page.get_by_role('link', name='Open Nosana studio').get_attribute('href') == '/nosana?lang=en'
            page.get_by_role('button', name='Русский', exact=True).click()
            page.get_by_role('link', name='Войти через Chutes — без API-ключа').click()
            pw.expect(page.get_by_role('link', name='Войти через Chutes', exact=True)).to_be_visible()
            page.get_by_role('link', name='English', exact=True).click()
            login(page)
            assert not renders
            cookies = first.cookies(ORIGIN)
            session_cookie = next(c for c in cookies if c['name'] == oauth.COOKIE)
            assert session_cookie['secure'] and session_cookie['httpOnly']
            assert session_cookie['sameSite'] == 'Lax' and session_cookie['path'] == '/'
            outsider.goto(ORIGIN + '/studio')
            pw.expect(outsider.get_by_role('alert')).to_contain_text('Sign in again')
            assert outsider.url == ORIGIN + '/chutes-login?signin=required'
            preview(page)
            assert not renders and len(provider_calls) == 2
            page.get_by_role('checkbox').check()
            page.locator('#render').focus()
            page.keyboard.press('Enter')
            pw.expect(page.locator('#download')).to_be_visible()
            pw.expect(page.locator('#download')).to_be_focused()
            assert len(renders) == 1
            assert len([p for p in posts if p[0] == '/studio/render']) == 1
            for canary in CANARIES:
                assert canary not in page.content() + str(first.cookies())
                assert canary not in page.evaluate('JSON.stringify(localStorage) + JSON.stringify(sessionStorage)')
            page.get_by_role('button', name='Disconnect Chutes', exact=True).click()
            pw.expect(page.get_by_role('alert')).to_contain_text('Chutes disconnected')
            assert not first.cookies(ORIGIN)
            assert not app.state.chutes_oauth.sessions
            login(page)
            preview(page)
            page.get_by_role('checkbox').check()
            # Session expiry after approval must not cause a render or implicit replay.
            next(iter(app.state.chutes_oauth.sessions.values())).expires = 0
            page.locator('#render').click()
            pw.expect(page.locator('#status')).to_contain_text('Session ended')
            pw.expect(page.locator('#signin')).to_be_focused()
            pw.expect(page.locator('#review')).to_be_hidden()
            pw.expect(page.locator('#render')).to_be_disabled()
            assert len(renders) == 1
            page.locator('#signin').click()
            login(page)
            faults.add('/idp/token/revoke')
            page.get_by_role('button', name='Disconnect Chutes', exact=True).click()
            pw.expect(page.get_by_role('alert')).to_contain_text('revocation was not confirmed')
            assert page.url == ORIGIN + '/chutes-login?signin=unconfirmed'
            assert not first.cookies(ORIGIN) and not app.state.chutes_oauth.sessions
            page.goto(ORIGIN + '/oauth/callback?code=sensitive-offline-code&state=bad&error=sensitive-error')
            pw.expect(page.get_by_role('alert')).to_contain_text('Sign-in could not be completed')
            assert page.url == ORIGIN + '/chutes-login?signin=failed'
            assert not errors
            assert not blocked
            # Only intentional 401 and 502 recoveries may report HTTP console errors.
            assert all(('401' in e or '502' in e) and 'Failed to load resource' in e
                       for e in console_errors), console_errors
            for canary in CANARIES + ('sensitive-offline-code', 'sensitive-error'):
                assert all(canary not in artifact for artifact in artifacts)
        finally:
            browser.close()
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
