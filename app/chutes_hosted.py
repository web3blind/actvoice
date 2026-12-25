"""Standalone BYOK website, deliberately not imported by main or OAuth studio.

Run: uvicorn app.chutes_hosted:create_app --factory --host 127.0.0.1 --port 8021
     --workers 1 --no-access-log --no-proxy-headers
Required env: ACTVOICE_CHUTES_BYOK_ENABLE=1, ACTVOICE_CHUTES_BYOK_STATE=/private/dir
(directory must already exist, mode 0700; use the OAuth studio's state directory
if both are served, so usage.sqlite3 enforces the combined concurrency/cooldown).
No provider-key environment variable.
Terminate TLS at the actvoice.xyz proxy; forward ONLY /chutes and /chutes/*,
Host: actvoice.xyz and X-Forwarded-Proto: https, to this loopback service. The
service must NOT be directly internet reachable. Disable proxy/APM body/header
capture, exception-local capture and request buffering to disk for these routes.
Use private TMPDIR with >=2GB free; ffmpeg/ffprobe and current app deps required.

Official contract checked via public GET only, 2026-12-25:
https://api.chutes.ai/openapi.json (/api_keys/ POST description: inference-only
scopes [{"object_type":"chutes","action":"invoke"}], Bearer secret_key,
requests billed to key creator); https://chutes.ai/docs/getting-started/authentication/
https://github.com/chutesai/chutes-api/blob/main/api/api_key/util.py
API key wire form: cpk_<key id hex32>.<user id hex32>.<secret alnum32>.
Scopes are NOT encoded in the key; invocation-only keys cannot introspect their
own metadata. We cannot attest scopes server-side without broader credentials.
Users must create/revoke their own invocation-only, preferably model-scoped key.
We never create keys, request admin access, use shared funds, or query billing.
Chutes publishes an estimated compute tariff, NOT an exact pre-inference USD
quote or spending cap. This UI binds approval to exact text/language/max calls
and discloses unknown final cost; it must not be described as exact USD pricing.
No API for a guaranteed exact USD quote was found. If that is mandatory, live
activation must remain blocked pending a provider-supported quotation contract.

Only random sessions/approvals in bounded process memory; key exists only in the
submitted render request and its supervised invocation, never session/ledger.
Python/browser strings cannot be securely zeroized; do not capture heap dumps.
One process lock, durable fail-closed reservations, two global renders, one per
key-account and 60s spacing. Unknown crash reservations require operator usage
reconciliation, never automatic expiry. No result persistence or paid retries.
"""
from __future__ import annotations

import asyncio
import fcntl
import html
import json
import os
import re
import secrets
import sqlite3
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from app.chutes_limits import Allowance, LimitError, ledger_path
from app.chutes_render import (AuthorizationRejected, ChutesRenderError, PartialRenderError,
                               TARIFF, parse_script, preflight, render_script)

ORIGIN = 'https://actvoice.xyz'
COOKIE = '__Secure-actvoice_byok'
ROOT = Path(__file__).parent
KEY = re.compile(r'cpk_([a-f0-9]{32})\.([a-f0-9]{32})\.([A-Za-z0-9]{32})')
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
       "media-src blob:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'; "
       "object-src 'none'")


@dataclass(repr=False)
class Session:
    csrf: str
    expires: float
    quote: tuple | None = None
    last_preview: float = 0
    expiry: asyncio.TimerHandle | None = None


class Boundary:
    """Raw ASGI boundary: validate before parsing; no secret-bearing validation errors."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        headers = scope.get('headers', [])
        def values(name):
            return [v for k, v in headers if k == name]
        # Proxy trust is confined to loopback by the installation contract above.
        valid = (values(b'host') == [b'actvoice.xyz']
                 and (scope.get('scheme') == 'https' or
                      (scope.get('client', ('',))[0] in ('127.0.0.1', '::1')
                       and values(b'x-forwarded-proto') == [b'https']))
                 and (not scope.get('query_string') or (
                     scope['method'] == 'GET' and scope['path'] in ('/chutes', '/chutes/')
                     and scope['query_string'] in (b'lang=ru', b'lang=en'))))
        path = scope['path']
        valid = valid and (path == '/chutes' or path.startswith('/chutes/'))
        if scope['method'] == 'POST':
            valid = (valid and values(b'origin') == [ORIGIN.encode()]
                     and values(b'content-type') == [b'application/json']
                     and len(values(b'x-csrf-token')) == 1
                     and values(b'sec-fetch-site') in ([], [b'same-origin']))
        async def secured(message):
            if message['type'] == 'http.response.start':
                message['headers'] = [(k, v) for k, v in message.get('headers', [])
                                      if k.lower() not in (b'cache-control', b'content-security-policy')]
                message['headers'].extend([
                    (b'cache-control', b'no-store'), (b'content-security-policy', CSP.encode()),
                    (b'referrer-policy', b'no-referrer'), (b'x-content-type-options', b'nosniff'),
                    (b'x-frame-options', b'DENY'), (b'permissions-policy', b'camera=(), microphone=(), geolocation=()'),
                ])
            await send(message)
        if not valid:
            return await Response('Request rejected', status_code=403)(scope, receive, secured)
        return await self.app(scope, receive, secured)


def _pairs(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError
        obj[key] = value
    return obj


async def _payload(request, fields):
    data = bytearray()
    try:
        async for part in request.stream():
            if len(data) + len(part) > 100_000:
                raise HTTPException(413, 'Request too large')
            data.extend(part)
        obj = json.loads(data.decode('utf-8'), object_pairs_hook=_pairs)
        if type(obj) is not dict or set(obj) != fields or not all(type(v) is str for v in obj.values()):
            raise ValueError
        for value in obj.values():
            value.encode('utf-8')
        return obj
    except (ValueError, RecursionError):
        raise HTTPException(400, 'Invalid request') from None
    finally:
        data.clear()


def create_app():
    if os.getenv('ACTVOICE_CHUTES_BYOK_ENABLE') != '1':
        raise RuntimeError('BYOK is disabled')
    state = Path(os.environ['ACTVOICE_CHUTES_BYOK_STATE'])
    if (not state.is_absolute() or state.is_symlink() or not state.is_dir()
            or state.stat().st_mode & 0o077):
        raise RuntimeError('Use an existing private state directory (0700)')
    ledger = ledger_path(state)
    # O_NOFOLLOW prevents a pre-existing symlink from redirecting the worker lock.
    lock_fd = os.open(state / 'worker.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(lock_fd)
        raise RuntimeError('Exactly one BYOK worker is required') from None
    sessions = {}
    tasks = set()
    checks = asyncio.Semaphore(2)
    if ledger.is_symlink():
        os.close(lock_fd)
        raise RuntimeError('Private accounting unavailable')
    try:
        allowance = Allowance(ledger)
    except Exception:
        os.close(lock_fd)
        raise RuntimeError('Private accounting unavailable') from None

    def clear_quote(item):
        item.quote = None
        if item.expiry:
            item.expiry.cancel()
            item.expiry = None

    @asynccontextmanager
    async def lifespan(app):
        try:
            yield
        finally:
            # Never release the lock while a disconnected paid invocation is still running.
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            os.close(lock_fd)
            for item in sessions.values():
                clear_quote(item)
            sessions.clear()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.add_middleware(Boundary)

    def session(request):
        sid = request.cookies.get(COOKIE, '')
        item = sessions.get(sid)
        if not item or item.expires <= time.monotonic():
            if item:
                clear_quote(item)
            sessions.pop(sid, None)
            raise HTTPException(401, 'Reload this page before continuing')
        if request.method == 'POST' and not secrets.compare_digest(
                request.headers.get('x-csrf-token', '').encode(), item.csrf.encode()):
            raise HTTPException(403, 'Request rejected')
        return sid, item

    @app.get('/chutes')
    @app.get('/chutes/')
    async def page(request: Request):
        now = time.monotonic()
        for sid in list(sessions):
            if sessions[sid].expires <= now:
                clear_quote(sessions[sid])
                del sessions[sid]
        sid = request.cookies.get(COOKIE, '')
        item = sessions.get(sid)
        if item is None:
            if len(sessions) >= 128:
                raise HTTPException(429, 'Busy; try again later')
            sid = secrets.token_urlsafe(32)
            item = sessions[sid] = Session(secrets.token_urlsafe(32), now + 900)
        # Reload never reuses a previous approval or secret.
        clear_quote(item)
        content = (ROOT / 'templates/chutes_hosted.html').read_text(encoding='utf-8')
        result = HTMLResponse(content.replace('CSRF_VALUE', html.escape(item.csrf)))
        result.set_cookie(COOKIE, sid, max_age=900, path='/chutes', secure=True,
                          httponly=True, samesite='strict')
        return result

    @app.get('/chutes/assets/chutes_hosted.js')
    async def javascript():
        return Response((ROOT / 'assets/chutes_hosted.js').read_bytes(), media_type='application/javascript')

    @app.get('/chutes/assets/chutes_hosted.css')
    async def stylesheet():
        return Response((ROOT / 'assets/chutes_hosted.css').read_bytes(), media_type='text/css')

    async def check(text, language):
        if checks.locked():
            raise HTTPException(429, 'Audio checks busy; try again later')
        await checks.acquire()
        async def worker():
            try:
                return await asyncio.to_thread(preflight, text, language)
            finally:
                checks.release()
        # Cancellation cannot release a slot while the thread still runs.
        task = asyncio.create_task(worker())
        tasks.add(task)
        task.add_done_callback(tasks.discard)
        return await asyncio.shield(task)

    def expire_quote(item, nonce):
        if item.quote and item.quote[1] == nonce:
            clear_quote(item)

    @app.post('/chutes/preview')
    async def preview(request: Request):
        _, item = session(request)
        obj = await _payload(request, {'text', 'language'})
        clear_quote(item)
        now = time.monotonic()
        if now - item.last_preview < 1:
            raise HTTPException(429, 'Please wait before another preview')
        item.last_preview = now
        try:
            lines = parse_script(obj['text'])
            if obj['language'] not in ('ru', 'en'):
                raise ValueError
            # Cheap parser check above avoids creating a thread for invalid/large bodies.
            budget = await check(obj['text'], obj['language'])
        except ValueError:
            raise HTTPException(400, 'Use Ryan: or Vivian: lines within the displayed limits') from None
        except ChutesRenderError:
            raise HTTPException(503, 'Audio processing unavailable; nothing sent to Chutes') from None
        nonce = secrets.token_urlsafe(32)
        item.quote = (now + 180, nonce, obj['text'], obj['language'], len(lines), budget)
        item.expiry = asyncio.get_running_loop().call_later(180, expire_quote, item, nonce)
        return {'nonce': nonce, 'text': obj['text'], 'language': obj['language'],
                'calls': len(lines), 'expires_seconds': 180, 'tariff': TARIFF,
                'total_usd': None, 'price_kind': 'estimated_compute_tariff_not_exact_total'}

    async def supervised(text, language, key, account):
        try:
            try:
                audio = await asyncio.to_thread(allowance.run_reserved, account, render_script, text, language, key)
                return Response(audio, media_type='audio/mpeg', headers={
                    'Content-Disposition': 'attachment; filename="scene.mp3"'})
            except PartialRenderError as partial:
                return Response(partial.audio, media_type='audio/mpeg', headers={
                    'Content-Disposition': 'attachment; filename="scene-partial.mp3"',
                    'X-ActVoice-Result': 'partial', 'X-ActVoice-Completed-Lines': str(partial.completed),
                    'X-ActVoice-Total-Lines': str(partial.total)})
            except AuthorizationRejected:
                return Response('Key rejected. Check permissions in Chutes. No automatic retry.', status_code=401)
            except Exception:
                return Response('Result unavailable; charges possible. Check Chutes usage before retrying.', status_code=502)
        finally:
            key = ''

    @app.post('/chutes/render')
    async def render(request: Request):
        sid, item = session(request)
        obj = await _payload(request, {'nonce', 'consent', 'api_key', 'key_scope'})
        key = obj.pop('api_key')
        try:
            match = KEY.fullmatch(key)
            if (not match or obj['key_scope'] != 'my-temporary-invocation-only-key'
                    or obj['consent'] != 'approve-exact-scene-and-charge-my-chutes-account'):
                raise HTTPException(400, 'A temporary invocation-only Chutes API key and explicit approval are required')
            quote = item.quote
            if not quote or quote[0] <= time.monotonic() or not secrets.compare_digest(
                    quote[1].encode(), obj['nonce'].encode()):
                raise HTTPException(409, 'Approval expired or already used; preview again')
            # Consume BEFORE yielding. Network uncertainty never restores an approval.
            clear_quote(item)
            _, _, text, language, count, _ = quote
            account = str(uuid.UUID(match[2]))
            match = None
            try:
                await check(text, language)
                nonce = allowance.preview(account, sid, text, language, count)
                allowance.admit(account, sid, nonce)
            except ValueError:
                raise HTTPException(400, 'Invalid scene') from None
            except ChutesRenderError:
                raise HTTPException(503, 'Audio processing unavailable; no provider request sent') from None
            except LimitError:
                raise HTTPException(409, 'Busy or recent launch; no provider request sent') from None
            except sqlite3.Error:
                raise HTTPException(503, 'Accounting unavailable; no provider request sent') from None
            task = asyncio.create_task(supervised(text, language, key, account))
            tasks.add(task)
            task.add_done_callback(tasks.discard)
            key = ''
            return await asyncio.shield(task)
        finally:
            key = ''
            obj.clear()

    @app.post('/chutes/disconnect')
    async def disconnect(request: Request):
        sid, item = session(request)
        await _payload(request, set())
        clear_quote(item)
        sessions.pop(sid, None)
        result = Response(status_code=204)
        result.delete_cookie(COOKIE, path='/chutes', secure=True, httponly=True, samesite='strict')
        return result

    return app
