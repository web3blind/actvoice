"""User-owned loopback companion. Never mount this app on the public service.

Provider credentials enter only through the user's terminal, remain in process
memory and are never accepted by an HTTP endpoint. One private directory is one
consumed attempt; uncertain outcomes can only be stopped/reconciled, not retried.
"""
from __future__ import annotations

import argparse
from contextlib import asynccontextmanager
import getpass
import json
import multiprocessing
import os
from pathlib import Path
import secrets
import signal
import time
import threading
from functools import wraps


def serialized(method):
    @wraps(method)
    def call(self, *args, **kwargs):
        with self.mutex:
            return method(self, *args, **kwargs)
    return call

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response

from scripts import nosana_session as lifecycle

NOTICE = ('Publish only the fixed public worker definition and charge my own Nosana account. '
          'Project text is sent to the GPU host, not IPFS. No renewal or automatic retry. '
          'Account spending delta is not a verified per-job bill.')


def _run(directory, nosana_key, pinata_key):
    state = None
    def stop_once(*_):
        # Further clicks/signals must not interrupt the mandatory teardown finally.
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        if state and state.get('phase') in {'reconciliation_required', 'accounting_pending',
                                          'stopped_billing_unverified', 'account_delta_over_cap'}:
            return
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, stop_once)
    os.umask(0o077)
    try:
        with lifecycle.locked(directory):
            state = json.loads(lifecycle.private_read(directory / 'session.json'))
            lifecycle.publish(lifecycle.PinHTTP(pinata_key), directory, state,
                              lifecycle.publication_confirmation(state))
            lifecycle.launch(lifecycle.HTTP(nosana_key), directory, state, None, state['confirmation'])
    except BaseException:
        # launch owns mandatory known-job teardown; never expose exception bodies.
        pass


class Companion:
    def __init__(self, root, nosana_key, pinata_key):
        self.root = lifecycle.outside(root)
        info = self.root.stat()
        if not self.root.is_dir() or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError('Require an owned private state directory')
        for key in (nosana_key, pinata_key):
            if not isinstance(key, str) or not 1 <= len(key) <= 4096 or not all(33 <= ord(c) <= 126 for c in key):
                raise ValueError('Invalid terminal credential')
        self.nosana_key, self.pinata_key = nosana_key, pinata_key
        self.mutex = threading.RLock()
        self.root_lock = lifecycle.locked(self.root)
        self.root_lock.__enter__()
        self.directory = self.root / 'attempt'
        self.approval = None
        self.expires = 0
        self.process = None

    def state(self):
        if not self.directory.exists():
            return {}
        return json.loads(lifecycle.private_read(self.directory / 'session.json'))

    def running(self):
        return self.process is not None and self.process.is_alive()

    @serialized
    def preview(self, body):
        if self.directory.exists():
            raise HTTPException(409, 'Attempt already exists; inspect status and reconcile')
        if (type(body['project']) is not dict or type(body['market']) is not str
                or type(body['seconds']) is not int or type(body['cap_usd']) is not str):
            raise HTTPException(400, 'Invalid request')
        # For this speech-only UI no generated ambience, files, cues or remote assets.
        project = lifecycle.validated_project(json.dumps(body['project']).encode())
        if any(s['ambience'] or s['cues'] for s in project['scenes']):
            raise HTTPException(400, 'Speech-only projects require null ambience and no cues')
        if any(line['pause_after_ms'] > 10000 for s in project['scenes'] for line in s['lines']):
            raise HTTPException(400, 'Pause too long')
        quote = lifecycle.quote(lifecycle.HTTP(), body['market'], body['seconds'])
        if lifecycle.money(quote['maximum_quoted_usd']) > lifecycle.money(body['cap_usd']):
            raise HTTPException(400, 'Quote exceeds selected cap')
        project_file = self.root / 'input.json'
        lifecycle.save(project_file, project)
        try:
            lifecycle.prepare(self.directory, project_file, body['market'], body['seconds'], body['cap_usd'])
        finally:
            project_file.unlink(missing_ok=True)
        self.approval = secrets.token_urlsafe(32)
        self.expires = time.monotonic() + 180
        return {'session_id': self.state()['attempt'], 'phase': 'prepared', 'quote': quote,
                'approval': self.approval, 'publication_notice': NOTICE}

    def match(self, session_id):
        state = self.state()
        if not state or session_id != state['attempt']:
            raise HTTPException(404, 'Session not found')
        return state

    @serialized
    def start(self, body):
        state = self.match(body['session_id'])
        if (body['consent'] != 'publish-and-charge-my-nosana-account'
                or not self.approval or type(body['approval']) is not str
                or not secrets.compare_digest(body['approval'], self.approval)
                or time.monotonic() >= self.expires or state['phase'] != 'prepared'
                or state.get('publication_phase')):
            raise HTTPException(409, 'Approval expired or consumed')
        # Spawn transfers secrets only over an anonymous local multiprocessing pipe,
        # never command arguments, environment or temporary credential files.
        self.approval = None
        self.process = multiprocessing.get_context('spawn').Process(
            target=_run, args=(self.directory, self.nosana_key, self.pinata_key))
        self.process.start()
        return {'session_id': state['attempt'], 'phase': 'running'}

    @serialized
    def stop(self, session_id):
        state = self.match(session_id)
        self.approval = None
        process = self.process
        if process is not None and process.is_alive() and process.pid is not None:
            os.kill(process.pid, signal.SIGTERM)
            process.join(timeout=1)
            return {'phase': 'stopping' if self.running() else self.state()['phase']}
        if state.get('job'):
            with lifecycle.locked(self.directory):
                state = self.state()
                return lifecycle.reconcile(lifecycle.HTTP(self.nosana_key), self.directory, state,
                                           send_stop=not state.get('teardown_verified'))
        if state['phase'] == 'prepared' and not state.get('publication_phase'):
            state['phase'] = 'cancelled'
            lifecycle.save(self.directory / 'session.json', state)
            return {'phase': 'cancelled'}
        raise HTTPException(409, 'Outcome uncertain; manual reconciliation required; never rent again')

    def audio(self):
        state = self.state()
        if not state.get('render_succeeded') or self.running():
            raise HTTPException(409, 'No completed audio')
        receipt = json.loads(lifecycle.private_read(self.directory / 'render-receipt.json'))
        path = Path(receipt['artifact']['mp3_path'])
        base = (self.directory / 'render').resolve()
        if not path.is_absolute() or not path.resolve().is_relative_to(base):
            raise HTTPException(409, 'Invalid artifact')
        return lifecycle.private_read(path, 64 * 1024 * 1024)


def create_app(state_root, nosana_key, pinata_key, session_token, origin='http://127.0.0.1:8766'):
    if origin != 'http://127.0.0.1:8766' or len(session_token) < 32:
        raise ValueError('Fixed loopback origin and strong session required')
    companion = Companion(Path(state_root), nosana_key, pinata_key)

    @asynccontextmanager
    async def lifespan(app):
        yield
        process = companion.process
        if process is not None and process.is_alive() and process.pid is not None:
            os.kill(process.pid, signal.SIGTERM)
            process.join(timeout=90)
        companion.nosana_key = companion.pinata_key = ''
        companion.root_lock.__exit__(None, None, None)

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.companion = companion

    @app.middleware('http')
    async def guard(request, call_next):
        if (not request.client or request.client.host not in {'127.0.0.1', '::1', 'testclient'}
                or request.headers.get('host') != '127.0.0.1:8766'
                or request.headers.get('origin', origin) != origin
                or (request.method == 'POST' and request.headers.get('origin') != origin)):
            return Response(status_code=403)
        if request.url.path.startswith('/nosana/api/') and not secrets.compare_digest(
                request.headers.get('x-actvoice-session', ''), session_token):
            return Response(status_code=401)
        response = await call_next(request)
        response.headers.update({'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer',
                                 'X-Content-Type-Options': 'nosniff', 'X-Frame-Options': 'DENY',
                                 'Content-Security-Policy': "default-src 'self'; frame-ancestors 'none'; base-uri 'none'"})
        return response

    async def body(request, fields):
        if request.query_params or request.headers.get('content-type') != 'application/json':
            raise HTTPException(400, 'Invalid request')
        data = bytearray()
        async for chunk in request.stream():
            data.extend(chunk)
            if len(data) > 100000:
                raise HTTPException(413, 'Project too large')
        try:
            value = json.loads(data)
            if type(value) is not dict or set(value) != fields:
                raise ValueError
            return value
        except (ValueError, RecursionError):
            raise HTTPException(400, 'Invalid request') from None

    @app.exception_handler(lifecycle.Rejected)
    async def rejected(request, exc):
        return Response('Provider operation not completed; inspect status before any retry', status_code=409)

    @app.exception_handler(ValueError)
    async def invalid(request, exc):
        return Response('Invalid project or request', status_code=400)

    @app.get('/nosana')
    def studio():
        path = Path(__file__).parent / 'templates' / 'nosana_studio.html'
        if not path.is_file():
            raise HTTPException(503, 'Local studio UI unavailable')
        return Response(path.read_bytes(), media_type='text/html')

    @app.get('/nosana_studio.js')
    def javascript():
        path = Path(__file__).parent / 'assets' / 'nosana_studio.js'
        if not path.is_file():
            raise HTTPException(503, 'Local studio UI unavailable')
        return Response(path.read_bytes(), media_type='application/javascript')

    @app.get('/nosana_studio.css')
    def stylesheet():
        path = Path(__file__).parent / 'assets' / 'nosana_studio.css'
        if not path.is_file():
            raise HTTPException(503, 'Local studio UI unavailable')
        return Response(path.read_bytes(), media_type='text/css')

    @app.get('/nosana/api/markets')
    def markets():
        entries = lifecycle.HTTP().call('GET', lifecycle.HM, '/markets/')
        return [{k: row.get(k) for k in ('address', 'name', 'usd_reward_per_hour', 'network_fee_percentage')}
                for row in entries if row.get('client') is True]

    @app.post('/nosana/api/preview')
    async def preview(request: Request):
        import asyncio
        return await asyncio.to_thread(companion.preview, await body(request, {'project', 'market', 'seconds', 'cap_usd'}))

    @app.post('/nosana/api/start', status_code=202)
    async def start(request: Request):
        return companion.start(await body(request, {'session_id', 'approval', 'consent'}))

    @app.post('/nosana/api/stop')
    async def stop(request: Request):
        import asyncio
        item = await body(request, {'session_id'})
        return await asyncio.to_thread(companion.stop, item['session_id'])

    @app.get('/nosana/api/status')
    def status():
        state = companion.state()
        return {k: state.get(k) for k in ('phase', 'render_succeeded', 'teardown_verified',
                'publication_phase', 'account_spending_delta_usd')} | {
                    'phase': 'running' if companion.running() else state.get('phase', 'idle'),
                    'session_id': state.get('attempt'),
                    'download_ready': bool(state.get('render_succeeded')) and not companion.running()}

    @app.get('/nosana/api/download')
    def download():
        return Response(companion.audio(), media_type='audio/mpeg', headers={
            'Content-Disposition': 'attachment; filename="scene.mp3"'})

    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state', required=True, help='Existing owned 0700 directory outside repository')
    args = parser.parse_args()
    os.umask(0o077)
    token = secrets.token_urlsafe(32)
    app = create_app(args.state, getpass.getpass('Your Nosana key (local memory only): '),
                     getpass.getpass('Your Pinata key (local memory only): '), token)
    print('Open http://127.0.0.1:8766/nosana ; enter local session code: ' + token)
    import uvicorn
    uvicorn.run(app, host='127.0.0.1', port=8766, access_log=False, log_level='critical')


if __name__ == '__main__':
    main()
