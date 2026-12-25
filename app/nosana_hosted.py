"""Hosted, same-origin Nosana BYO-key boundary; run exactly one ASGI worker.

Keys exist only in process memory and the anonymous spawn pipe. State contains
no account credentials. HTTPS termination must preserve Host and set scheme via
trusted proxy configuration; do not enable body/header logging at the proxy.
Integrate with ``mount_app(parent, create_app())``; ACTVOICE_NOSANA_STATE names
the existing private state root. The helper owns the mounted child's lifespan.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import re
import resource
import secrets
import signal
import shutil
import threading
import time
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute

from app.nosana_studio import Companion, serialized
from scripts import nosana_session as lifecycle

ORIGIN = 'https://actvoice.xyz'
COOKIE = '__Secure-actvoice-nosana'
MAX_SESSIONS = 32
MAX_ACTIVE = 1
MAX_USD = '5.00'
SESSION_SECONDS = 24 * 3600
BODY_LIMIT = 100000


def _run(directory, nosana_key):
    """One fixed worker; public SDK publication, then user-funded lifecycle."""
    state = None

    def interrupt(*_):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        # Do not interrupt an in-progress mandatory teardown.
        if state and state.get('phase') in {
            'reconciliation_required', 'accounting_pending',
            'stopped_billing_unverified', 'account_delta_over_cap',
        }:
            return
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupt)
    signal.signal(signal.SIGXCPU, interrupt)
    # Inherited by render/ffmpeg: bound host-local per-process resources.
    resource.setrlimit(resource.RLIMIT_FSIZE, (64 * 1024 * 1024, 64 * 1024 * 1024))
    resource.setrlimit(resource.RLIMIT_NOFILE, (128, 128))
    resource.setrlimit(resource.RLIMIT_AS, (1024 * 1024 * 1024, 1024 * 1024 * 1024))
    resource.setrlimit(resource.RLIMIT_CPU, (1800, 1860))
    os.umask(0o077)
    try:
        with lifecycle.locked(directory):
            state = json.loads(lifecycle.private_read(directory / 'session.json'))
            state['hosted_limited'] = True
            # Never fetch the SDK default or publish before the one-shot consent.
            lifecycle.require(state['phase'] == 'prepared' and not state.get('publication_phase'))
            lifecycle.publish(lifecycle.PinHTTP(lifecycle.kit_publication_key()), directory,
                              state, lifecycle.publication_confirmation(state))
            lifecycle.launch(lifecycle.HTTP(nosana_key), directory, state, None,
                             state['confirmation'])
    except BaseException:
        # launch owns known-job teardown. Unknown outcomes stay latched on disk.
        # Never log arbitrary provider exceptions, request bodies or credentials.
        return


class HostedCompanion(Companion):
    def __init__(self, root):
        # The base owns directory validation/locking and the artifact boundary.
        # No ambient provider credential is read or accepted.
        super().__init__(root, 'not-connected', 'public-sdk-loaded-only-after-consent')
        self.nosana_key = ''
        self.pinata_key = ''
        existing = sorted(root.glob('attempt-*'))
        if existing:
            self.directory = existing[-1]
        self.csrf = secrets.token_urlsafe(32)
        metadata = self.root / 'session-meta.json'
        if not metadata.exists():
            lifecycle.save(metadata, {'created': time.time()})
        created = json.loads(lifecycle.private_read(metadata))['created']
        self.created = time.monotonic() - max(0, time.time() - created)
        self.calls = []

    @serialized
    def connect(self, key):
        if (type(key) is not str or not 1 <= len(key) <= 4096
                or not all(33 <= ord(c) <= 126 for c in key)):
            raise HTTPException(400, 'Invalid temporary API key')
        if self.running() or (self.nosana_key and (self.state().get('publication_phase')
                                                  or self.state().get('hosted_launch_consumed'))):
            raise HTTPException(409, 'Keep the original account for reconciliation')
        self.nosana_key = key
        return {'authenticated': True}

    @serialized
    def preview(self, body):
        state = self.state()
        if self.running() or (state and (state['phase'] != 'prepared' or state.get('publication_phase')
                                        or state.get('hosted_launch_consumed'))):
            raise HTTPException(409, 'Attempt consumed; stop or reconcile before proceeding')
        if (type(body['cap_usd']) is not str or len(body['cap_usd']) > 16
                or not re.fullmatch(r'\d{1,2}(?:\.\d{1,6})?', body['cap_usd'])
                or not 0 < lifecycle.money(body['cap_usd']) <= lifecycle.money(MAX_USD)):
            raise HTTPException(400, 'USD quote cap must be positive and no more than 5.00')
        # Validate before invalidating an existing review; bound retained previews.
        project = lifecycle.validated_project(json.dumps(body['project']).encode())
        if len(json.dumps(project).encode()) > BODY_LIMIT:
            raise HTTPException(413, 'Project too large')
        self.approval = None
        previous = self.directory
        # Monotonic numeric prefix survives process restarts without unbounded dirs.
        self.directory = self.root / ('attempt-' + str(time.time_ns()).zfill(20))
        try:
            result = super().preview(body)
        except BaseException:
            if self.directory.exists():
                shutil.rmtree(self.directory)
            self.directory = previous
            raise
        if previous.exists():
            shutil.rmtree(previous)
        return result

    @serialized
    def start(self, body):
        state = self.match(body['session_id'])
        if not self.nosana_key:
            raise HTTPException(401, 'Connect your own temporary API key')
        if (body['consent'] != 'publish-and-charge-my-nosana-account'
                or not self.approval or type(body['approval']) is not str
                or not secrets.compare_digest(body['approval'].encode(), self.approval.encode())
                or time.monotonic() >= self.expires or state['phase'] != 'prepared'
                or state.get('publication_phase') or state.get('hosted_launch_consumed')):
            raise HTTPException(409, 'Approval expired or consumed')
        self.approval = None
        state['hosted_launch_consumed'] = True
        lifecycle.save(self.directory / 'session.json', state)
        self.process = multiprocessing.get_context('spawn').Process(
            target=_run, args=(self.directory, self.nosana_key))
        self.process.start()
        return {'session_id': state['attempt'], 'phase': 'running'}

    @serialized
    def stop(self, session_id):
        state = self.match(session_id)
        if state.get('hosted_launch_consumed') and not state.get('job') and not self.running():
            raise HTTPException(409, 'Launch outcome uncertain; inspect provider account; never rent again')
        return super().stop(session_id)

    @serialized
    def reconcile(self, session_id):
        state = self.match(session_id)
        if self.running():
            raise HTTPException(409, 'Worker active; request stop first')
        if not state.get('job'):
            raise HTTPException(409, 'No known job; inspect provider account; never rent again')
        try:
            with lifecycle.locked(self.directory):
                return lifecycle.reconcile(lifecycle.HTTP(self.nosana_key), self.directory,
                                           state, send_stop=not state.get('teardown_verified'))
        except lifecycle.Rejected:
            # Settlement delay is status, never a successful bill or generic 500.
            return self.status()

    @serialized
    def refresh_status(self):
        state = self.state()
        now = time.monotonic()
        if (self.nosana_key and not self.running() and state.get('job')
                and state.get('stop_acknowledged') is True
                and state.get('phase') in ('accounting_pending', 'reconciliation_required')
                and now >= getattr(self, '_next_readback', 0)):
            self._next_readback = now + 30
            try:
                with lifecycle.locked(self.directory):
                    lifecycle.reconcile(lifecycle.HTTP(self.nosana_key), self.directory,
                                        state, send_stop=False)
            except lifecycle.Rejected:
                # The last verified receipt remains visible while credits settle.
                return self.status()
        return self.status()

    @serialized
    def status(self):
        state = self.state()
        phase = state.get('phase', 'idle')
        if phase == 'prepared' and state.get('hosted_launch_consumed'):
            phase = 'launch_uncertain'
        return {k: state.get(k) for k in (
            'render_succeeded', 'teardown_verified', 'publication_phase',
            'account_spending_delta_usd', 'billing_verified', 'job', 'cap_usd',
        )} | {'phase': 'running' if self.running() else phase,
             'session_id': state.get('attempt'),
             'download_ready': bool(state.get('render_succeeded')) and not self.running()}


class Sessions:
    def __init__(self, root):
        self.root = lifecycle.outside(Path(root))
        info = self.root.stat()
        lifecycle.require(self.root.is_dir() and info.st_uid == os.getuid()
                          and info.st_mode & 0o777 == 0o700,
                          'Require an existing owned 0700 state directory')
        self.owner_pid = os.getpid()
        self.lock = lifecycle.locked(self.root)
        # Held for app lifetime: fail closed on a second ASGI worker/process.
        self.lock.__enter__()
        self.entries = {}
        self.mutex = threading.RLock()
        self.bootstrap_calls = []

    def get(self, token):
        if not token or re.fullmatch(r'[A-Za-z0-9_-]{43}', token) is None:
            return None
        name = hashlib.sha256(token.encode()).hexdigest()
        with self.mutex:
            entry = self.entries.get(name)
            if entry is None and (self.root / name).is_dir():
                entry = HostedCompanion(self.root / name)
                self.entries[name] = entry
            return entry

    def create(self):
        with self.mutex:
            now = time.monotonic()
            self.bootstrap_calls = [t for t in self.bootstrap_calls if now - t < 60]
            if len(self.bootstrap_calls) >= 10:
                raise HTTPException(429, 'Session creation limit; try later')
            self.bootstrap_calls.append(now)
            if sum(p.is_dir() for p in self.root.iterdir()) >= MAX_SESSIONS:
                raise HTTPException(503, 'Session capacity reached')
            token = secrets.token_urlsafe(32)
            name = hashlib.sha256(token.encode()).hexdigest()
            path = self.root / name
            path.mkdir(mode=0o700)
            entry = HostedCompanion(path)
            self.entries[name] = entry
            return token, entry

    def close(self):
        active = False
        for entry in self.entries.values():
            try:
                process = entry.process
                if process and process.is_alive() and process.pid:
                    os.kill(process.pid, signal.SIGTERM)
                    process.join(timeout=90)
                if entry.running():
                    active = True
                else:
                    entry.root_lock.__exit__(None, None, None)
            finally:
                entry.nosana_key = ''
                entry.approval = None
        if active:
            # Keep the instance fence: a replacement must not rent alongside
            # an unfinished worker. Never SIGKILL mandatory provider teardown.
            raise RuntimeError('Worker teardown pending; instance remains locked')
        self.lock.__exit__(None, None, None)


def create_app(state_root=None, origin=ORIGIN):
    """Create the HTTPS-only app. Parent may mount this at /nosana.

    The private root must already be owned mode 0700, outside the repository.
    No deployment or provider operations occur during construction/startup.
    """
    parsed = urlsplit(origin)
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password
            or parsed.path or parsed.query or parsed.fragment or origin != 'https://' + parsed.netloc
            or parsed.hostname in {'localhost', '127.0.0.1', '::1'}):
        raise ValueError('A fixed non-loopback HTTPS origin is required')
    if state_root is None:
        state_root = os.environ.get('ACTVOICE_NOSANA_STATE')
        if not state_root:
            raise ValueError('ACTVOICE_NOSANA_STATE must name an existing private directory')
    sessions = Sessions(state_root)

    @asynccontextmanager
    async def lifespan(app):
        try:
            yield
        finally:
            await asyncio.to_thread(sessions.close)

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.sessions = sessions

    @app.middleware('http')
    async def guard(request, call_next):
        async def dispatch():
            if os.getpid() != sessions.owner_pid:
                return JSONResponse({'detail': 'Exactly one non-prefork ASGI worker is required'}, status_code=503)
            # Reject ambiguous security headers and shadowed path-scoped cookies.
            for name in ('host', 'origin', 'sec-fetch-site', 'x-csrf-token', 'content-type', 'content-length'):
                if len(request.headers.getlist(name)) > 1:
                    return Response(status_code=403)
            cookies = [part.strip().partition('=')[0]
                       for header in request.headers.getlist('cookie')
                       for part in header.split(';')]
            if cookies.count(COOKIE) > 1:
                return Response(status_code=403)
            path = request.url.path
            query = list(request.query_params.multi_items())
            if query and not (request.method == 'GET' and path in {'/nosana', '/nosana/'}
                              and len(query) == 1 and query[0] in [('lang', 'ru'), ('lang', 'en')]):
                return Response(status_code=403)
            if (request.url.scheme != 'https' or request.headers.get('host') != parsed.netloc
                    or request.headers.get('origin', origin) != origin
                    or request.headers.get('sec-fetch-site', 'same-origin') not in {'same-origin', 'none'}):
                return Response(status_code=403)
            if request.method not in {'GET', 'POST'}:
                return Response(status_code=405)
            if path != '/nosana' and not path.startswith('/nosana/'):
                return Response(status_code=404)
            is_api = path.startswith('/nosana/api/')
            entry = sessions.get(request.cookies.get(COOKIE))
            request.state.entry = entry
            if is_api and not path.endswith('/api/session'):
                if entry is None:
                    return Response(status_code=401)
                if time.monotonic() - entry.created > SESSION_SECONDS:
                    # Expiration revokes key use for new work; retain emergency controls.
                    if not path.endswith(('/status', '/stop', '/reconcile', '/download')):
                        return Response(status_code=401)
                if path.endswith('/connect'):
                    pass
                elif not entry.nosana_key:
                    return Response(status_code=401)
                now = time.monotonic()
                entry.calls = [t for t in entry.calls if now - t < 60]
                if len(entry.calls) >= (120 if path.endswith(('/stop', '/reconcile')) else 60):
                    return Response(status_code=429)
                entry.calls.append(now)
            if request.method == 'POST':
                if (entry is None or request.headers.get('origin') != origin
                        or not secrets.compare_digest(request.headers.get('x-csrf-token', '').encode(), entry.csrf.encode())):
                    return Response(status_code=403)
            try:
                return await call_next(request)
            except Exception:
                # Avoid framework traceback logging of sensitive input/provider objects.
                return JSONResponse({'detail': 'Operation uncertain; inspect status and reconcile'}, status_code=500)

        response = await dispatch()
        response.headers.update({
            'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer',
            'X-Content-Type-Options': 'nosniff', 'X-Frame-Options': 'DENY',
            'Strict-Transport-Security': 'max-age=31536000',
            'Content-Security-Policy': "default-src 'self'; connect-src 'self'; script-src 'self'; style-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
        })
        return response

    async def body(request, fields):
        if request.headers.get('content-type', '').split(';')[0].strip() != 'application/json':
            raise HTTPException(400, 'JSON required')
        data = bytearray()
        async def consume():
            async for chunk in request.stream():
                data.extend(chunk)
                if len(data) > BODY_LIMIT:
                    raise HTTPException(413, 'Request too large')
        try:
            await asyncio.wait_for(consume(), timeout=10)
        except asyncio.TimeoutError:
            raise HTTPException(408, 'Request timeout') from None
        try:
            def unique(pairs):
                result = {}
                for key, value in pairs:
                    if key in result:
                        raise ValueError
                    result[key] = value
                return result
            value = json.loads(data, object_pairs_hook=unique)
            if type(value) is not dict or set(value) != fields:
                raise ValueError
            return value
        except (ValueError, RecursionError):
            raise HTTPException(400, 'Invalid request') from None

    @app.exception_handler(lifecycle.Rejected)
    async def rejected(request, exc):
        return JSONResponse({'detail': 'Provider operation not completed; inspect status before retry'}, status_code=409)

    @app.exception_handler(ValueError)
    async def invalid(request, exc):
        return JSONResponse({'detail': 'Invalid project or request'}, status_code=400)

    @app.get('/nosana/api/session')
    def bootstrap(request: Request):
        entry = request.state.entry
        token = None
        if entry is None:
            token, entry = sessions.create()
        response = JSONResponse({'csrf': entry.csrf, 'authenticated': bool(entry.nosana_key)})
        if token:
            response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, path='/nosana',
                                secure=True, httponly=True, samesite='strict')
        return response

    @app.post('/nosana/api/connect')
    async def connect(request: Request):
        data = await body(request, {'key'})
        # No logging, disk, environment, CLI args, shared credentials or remote validation.
        return await asyncio.to_thread(request.state.entry.connect, data['key'])

    @app.post('/nosana/api/disconnect')
    async def disconnect(request: Request):
        await body(request, set())
        entry = request.state.entry
        def clear():
            with entry.mutex:
                state = entry.state()
                if entry.running() or ((state.get('publication_phase') or state.get('hosted_launch_consumed'))
                                       and state.get('phase') != 'stopped_billing_unverified'):
                    raise HTTPException(409, 'Stop and reconcile before disconnecting')
                entry.nosana_key = ''
                entry.approval = None
            return {'authenticated': False}
        return await asyncio.to_thread(clear)

    @app.get('/nosana/api/markets')
    def markets():
        entries = lifecycle.HTTP().call('GET', lifecycle.HM, '/markets/')
        return [{k: row.get(k) for k in ('address', 'name', 'usd_reward_per_hour', 'network_fee_percentage')}
                for row in entries if row.get('client') is True]

    @app.post('/nosana/api/preview')
    async def preview(request: Request):
        data = await body(request, {'project', 'market', 'seconds', 'cap_usd'})
        return await asyncio.to_thread(request.state.entry.preview, data)

    @app.post('/nosana/api/start', status_code=202)
    async def start(request: Request):
        data = await body(request, {'session_id', 'approval', 'consent'})
        entry = request.state.entry
        def admit():
            # Never hold the global admission lock while waiting for a preview.
            with entry.mutex, sessions.mutex:
                if sum(e.running() for e in sessions.entries.values()) >= MAX_ACTIVE:
                    raise HTTPException(429, 'Active worker capacity reached')
                if any(e is not entry and e.nosana_key == entry.nosana_key
                       and (e.running() or ((e.state().get('publication_phase') or e.state().get('hosted_launch_consumed'))
                            and e.state().get('phase') != 'stopped_billing_unverified'))
                       for e in sessions.entries.values()):
                    raise HTTPException(409, 'This account has an unresolved attempt')
                return entry.start(data)
        return await asyncio.to_thread(admit)

    @app.post('/nosana/api/stop')
    async def stop(request: Request):
        data = await body(request, {'session_id'})
        try:
            return await asyncio.to_thread(request.state.entry.stop, data['session_id'])
        except lifecycle.Rejected:
            return request.state.entry.status()

    @app.post('/nosana/api/reconcile')
    async def reconcile(request: Request):
        data = await body(request, {'session_id'})
        return await asyncio.to_thread(request.state.entry.reconcile, data['session_id'])

    @app.get('/nosana/api/status')
    def status(request: Request):
        return request.state.entry.refresh_status()

    @app.get('/nosana/api/download')
    def download(request: Request):
        return Response(request.state.entry.audio(), media_type='audio/mpeg', headers={
            'Content-Disposition': 'attachment; filename="actvoice-nosana.mp3"'})

    @app.get('/nosana')
    @app.get('/nosana/')
    def studio():
        path = Path(__file__).parent / 'templates' / 'nosana_hosted.html'
        if not path.is_file():
            raise HTTPException(503, 'Studio UI unavailable')
        return Response(path.read_bytes(), media_type='text/html')

    @app.get('/nosana/nosana_hosted.js')
    def javascript():
        return asset('nosana_hosted.js', 'application/javascript')

    @app.get('/nosana/nosana_hosted.css')
    def stylesheet():
        return asset('nosana_hosted.css', 'text/css')

    def asset(name, media_type):
        path = Path(__file__).parent / 'assets' / name
        if not path.is_file():
            raise HTTPException(503, 'Studio asset unavailable')
        return Response(path.read_bytes(), media_type=media_type)

    # The same app runs standalone or mounted at /nosana. Starlette strips the
    # mount root for matching, but middleware still validates the full URL path.
    for route in list(app.routes):
        if not isinstance(route, APIRoute):
            continue
        relative = route.path.removeprefix('/nosana') or '/'
        app.add_api_route(relative, route.endpoint, methods=list(route.methods),
                          status_code=route.status_code, include_in_schema=False)
    return app


def mount_app(parent, child):
    """Serve /nosana exactly (no redirect) and its subtree; own child shutdown.

    Call once before serving, after installing the parent's own lifespan.
    Construct child with create_app() to require ACTVOICE_NOSANA_STATE. Do not
    also enter the child's lifespan elsewhere or mount the loopback companion.
    """
    parent_lifespan = parent.router.lifespan_context

    @asynccontextmanager
    async def lifespan(app):
        async with parent_lifespan(app) as state:
            async with child.router.lifespan_context(child):
                yield state

    parent.router.lifespan_context = lifespan
    parent.add_route('/nosana', child, methods=['GET', 'POST'], include_in_schema=False)
    parent.mount('/nosana', child)
    parent.state.nosana = child
