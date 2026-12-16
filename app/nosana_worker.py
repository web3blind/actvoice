"""Bounded own-service worker. Engine lives in an owned killable subprocess."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import hmac
import multiprocessing
import threading

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from pydantic import ValidationError

from app.nosana_contract import MAX_BODY, MAX_WAV, SpeechRequest, validate_wav


def _engine_main(connection, factory):
    try:
        engine = factory()
        engine.warmup()
        from app.nosana_runtime import OfflineQwenEngine, MODEL_METADATA
        metadata = dict(MODEL_METADATA) if type(engine) is OfflineQwenEngine else {}
        if (engine.provenance not in {'fixture', 'nosana'}
                or (engine.provenance == 'nosana' and not metadata)):
            raise ValueError('engine provenance')
        connection.send(('ready', engine.provenance, metadata))
        while True:
            payload = connection.recv()
            audio = engine.synthesize(payload)
            validate_wav(audio)
            connection.send(('audio', audio))
    except Exception:
        # Never ship text, model exceptions or secrets across public error boundary.
        try:
            connection.send(('error', None))
        except (BrokenPipeError, EOFError, OSError):
            pass
    finally:
        connection.close()


class EngineProcess:
    def __init__(self, factory, *, generation_timeout=120, startup_timeout=300):
        if not 0 < generation_timeout <= 120 or not 0 < startup_timeout <= 600:
            raise ValueError('invalid process deadline')
        self.factory = factory
        self.generation_timeout = generation_timeout
        self.startup_timeout = startup_timeout
        self.ready = False
        self.provider = None
        self.metadata = {}
        self.process = None
        self.lock = threading.Lock()

    def start(self):
        context = multiprocessing.get_context('spawn')
        self.connection, child = context.Pipe()
        self.process = context.Process(target=_engine_main, args=(child, self.factory), daemon=True)
        self.process.start()
        child.close()
        try:
            if not self.connection.poll(self.startup_timeout):
                raise TimeoutError('engine startup deadline')
            message = self.connection.recv()
            from app.nosana_runtime import MODEL_METADATA
            if (len(message) != 3 or message[0] != 'ready' or message[1] not in {'fixture', 'nosana'}
                    or message[2] != (MODEL_METADATA if message[1] == 'nosana' else {})):
                raise RuntimeError('engine startup failed')
            _, self.provider, self.metadata = message
            self.ready = True
        except Exception:
            self.close()
            raise

    def close(self):
        self.ready = False
        if self.process is not None:
            if self.process.is_alive():
                self.process.terminate()
                self.process.join(2)
            if self.process.is_alive():
                self.process.kill()
            self.process.join(2)
        if hasattr(self, 'connection'):
            self.connection.close()

    def synthesize(self, payload):
        if not self.lock.acquire(blocking=False):
            raise BlockingIOError('busy')
        try:
            if not self.ready or not self.process.is_alive():
                raise RuntimeError('engine unavailable')
            self.connection.send(payload)
            if not self.connection.poll(self.generation_timeout):
                raise TimeoutError('generation deadline')
            kind, audio = self.connection.recv()
            if kind != 'audio' or not isinstance(audio, bytes) or len(audio) > MAX_WAV:
                raise RuntimeError('engine response rejected')
            validate_wav(audio)
            return audio
        except Exception:
            # Deadline/failure poisons this instance; no implicit costly retry/restart.
            self.close()
            raise
        finally:
            self.lock.release()


def create_worker(factory, *, token=None, bootstrap_public_key=None, bootstrap_attempt=None, generation_timeout=120):
    envelope = None
    if bootstrap_public_key is not None or bootstrap_attempt is not None:
        if token is not None:
            raise ValueError('fixed bearer and bootstrap are mutually exclusive')
        from app.nosana_bootstrap import create_bootstrap
        token, envelope = create_bootstrap(bootstrap_public_key, bootstrap_attempt)
    if not token or any(ord(c) < 33 or ord(c) > 126 for c in token):
        raise ValueError('service bearer required')
    engine = EngineProcess(factory, generation_timeout=generation_timeout)

    @asynccontextmanager
    async def lifespan(app):
        await asyncio.to_thread(engine.start)
        try:
            yield
        finally:
            await asyncio.to_thread(engine.close)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.engine = engine
    admission = asyncio.Lock()

    if envelope is not None:
        @app.get('/bootstrap')
        async def bootstrap():
            # Stable, public ciphertext. GET cannot consume/rekey the bearer.
            return JSONResponse(envelope, headers={'Cache-Control': 'no-store'})

    @app.get('/healthz')
    async def health():
        ready = engine.ready and engine.process is not None and engine.process.is_alive()
        return JSONResponse({'ready': ready, 'provider': engine.provider,
                             **(engine.metadata if ready else {})}, status_code=200 if ready else 503)

    @app.post('/synthesize')
    async def synthesize(request: Request):
        if not hmac.compare_digest(request.headers.get('authorization', '').encode(), ('Bearer ' + token).encode()):
            return Response(status_code=401)
        body = bytearray()
        async for part in request.stream():
            body.extend(part)
            if len(body) > MAX_BODY:
                return Response(status_code=413)
        try:
            payload = SpeechRequest.model_validate_json(body).model_dump()
        except (ValidationError, ValueError):
            return Response(status_code=422)
        if admission.locked():
            return Response(status_code=429)
        async with admission:
            try:
                audio = await asyncio.to_thread(engine.synthesize, payload)
                return Response(audio, media_type='audio/wav', headers={'X-ActVoice-Provider': engine.provider,
                    **{'X-ActVoice-'+key.replace('_', '-'): value for key, value in engine.metadata.items()}})
            except TimeoutError:
                return Response(status_code=504)
            except Exception:
                return Response(status_code=503)

    return app
