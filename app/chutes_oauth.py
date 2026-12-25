"""Optional, isolated single-process Chutes OAuth application (no app.main import).

Run without access logs: callback query strings contain authorization codes.
Only identity()/ensure_access() hand tokens to trusted in-process application code.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import html
import http.client
import json
import math
import os
import secrets
import time
from dataclasses import dataclass, field
from urllib.parse import urlencode, urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

AUTHORIZE = "https://api.chutes.ai/idp/authorize"
SCOPES = "openid profile chutes:invoke"
COOKIE = "__Host-actvoice_session"
FLOW_COOKIE = "__Host-actvoice_oauth"
CALLBACK = "/oauth/callback"
MAX_ENTRIES = 256
FLOW_TTL = 300
SESSION_TTL = 3 * 60 * 60
TOKEN_SKEW = 5


@dataclass(frozen=True)
class OAuthConfig:
    client_id: str
    client_secret: str = field(repr=False)
    origin: str = "https://localhost:8443"

    def __post_init__(self):
        url = urlsplit(self.origin)
        if (url.scheme != "https" or not url.netloc or url.username or url.password
                or url.path or url.query or url.fragment
                or any(c.isspace() for c in self.origin)):
            raise ValueError("OAuth origin must be an exact HTTPS origin without a path")
        if not self.client_id or not self.client_secret:
            raise ValueError("OAuth client configuration is required")

    @classmethod
    def from_env(cls):
        return cls(os.environ.get("CHUTES_OAUTH_CLIENT_ID", ""),
                   os.environ.get("CHUTES_OAUTH_CLIENT_SECRET", ""),
                   os.environ.get("CHUTES_OAUTH_ORIGIN", "https://localhost:8443"))


@dataclass(repr=False)
class _Flow:
    state: str
    verifier: str
    expires: float


@dataclass(repr=False)
class _Session:
    sub: str
    access: str
    refresh: str | None
    csrf: str
    expires: float
    access_expires: float = 0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    revocation_ok: bool = True


class _ProviderError(Exception):
    """Contains no provider payload, request, token or authorization code."""


def _wire_request(path: str, data: dict | None = None, token: str | None = None):
    # Direct TLS to a fixed host: no environment proxy, redirect or URL override.
    connection = http.client.HTTPSConnection("api.chutes.ai", timeout=10)
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    body = None
    if data is not None:
        body = urlencode(data).encode("ascii")
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    try:
        connection.request("POST" if data is not None else "GET", path, body, headers)
        response = connection.getresponse()
        payload = response.read(65537)
        if response.status != 200 or len(payload) > 65536:
            raise _ProviderError()
        if path == "/idp/token/revoke":
            return {}
        result = json.loads(payload)
        if not isinstance(result, dict):
            raise _ProviderError()
        return result
    except (OSError, ValueError, http.client.HTTPException):
        raise _ProviderError() from None
    finally:
        connection.close()


async def _provider_request(path, data=None, token=None):
    return await asyncio.to_thread(_wire_request, path, data, token)


class _Store:
    def __init__(self, config):
        self.config = config
        self.flows: dict[str, _Flow] = {}
        self.sessions: dict[str, _Session] = {}
        self.network = asyncio.Semaphore(8)
        self.active_callbacks = 0
        self.rates = {}

    def rate(self, key, limit, seconds=60):
        """Bounded process-local windows; never trust forwarded addresses."""
        now = time.monotonic()
        self.rates = {k: v for k, v in self.rates.items() if v[0] > now}
        entry = self.rates.get(key)
        if entry is None:
            if len(self.rates) >= 1024:
                raise HTTPException(429, 'Please wait before retrying', headers={'Retry-After': '60'})
            entry = self.rates[key] = [now + seconds, 0]
        if entry[1] >= limit:
            raise HTTPException(429, 'Please wait before retrying', headers={'Retry-After': '60'})
        entry[1] += 1

    def prune(self):
        now = time.monotonic()
        for entries in (self.flows, self.sessions):
            for key, value in list(entries.items()):
                if value.expires <= now:
                    del entries[key]

    def session(self, request):
        self.prune()
        session = self.sessions.get(request.cookies.get(COOKIE, ""))
        if session is None:
            raise HTTPException(401, "Sign in required")
        return session

    async def revoke(self, session):
        success = True
        for token, hint in ((session.access, "access_token"),
                            (session.refresh, "refresh_token")):
            if not token:
                continue
            try:
                await _provider_request("/idp/token/revoke", {
                    "token": token, "token_type_hint": hint,
                })
            except _ProviderError:
                success = False
        return success


def _store(request: Request) -> _Store:
    return request.app.state.chutes_oauth


def csrf(request: Request) -> str:
    """Session-bound value for a same-origin form/meta tag, never a credential."""
    return _store(request).session(request).csrf


def identity(request: Request) -> tuple[str, str]:
    """Return verified subject and access token ONLY to a trusted internal caller.

    This synchronous helper authenticates the absolute local session only; its
    cached token may have expired. Await ensure_access() before provider calls.
    All unsafe methods require exact configured Origin and X-CSRF-Token.
    Never serialize the returned tuple into a browser response or application log.
    """
    store = _store(request)
    session = store.session(request)
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        supplied = request.headers.get("x-csrf-token", "")
        if (request.headers.get("origin") != store.config.origin
                or not secrets.compare_digest(supplied.encode(), session.csrf.encode())):
            raise HTTPException(403, "Request verification failed")
    return session.sub, session.access


def _cookie(response, name, value, max_age):
    response.set_cookie(name, value, max_age=max_age, secure=True,
                        httponly=True, samesite="lax", path="/")


def _clear(response, name):
    response.delete_cookie(name, path="/", secure=True, httponly=True, samesite="lax")


def _failure():
    # Redirect strips code/state/provider errors from the displayed URL and body.
    response = RedirectResponse("/chutes-login?signin=failed", status_code=303)
    _clear(response, FLOW_COOKIE)
    return response


def _valid_token(token):
    return (isinstance(token, str) and 0 < len(token) <= 8192
            and token.isascii() and token.isprintable()
            and not any(c.isspace() for c in token))


def _token_pair(tokens, started):
    access, refresh = tokens.get("access_token"), tokens.get("refresh_token")
    expires, scope = tokens.get("expires_in"), tokens.get("scope", SCOPES)
    if (not _valid_token(access) or not _valid_token(refresh)
            or not isinstance(tokens.get("token_type"), str)
            or tokens["token_type"].lower() != "bearer"
            or isinstance(expires, bool) or not isinstance(expires, (int, float))
            or (isinstance(expires, float) and not math.isfinite(expires))
            or expires <= TOKEN_SKEW
            or not isinstance(scope, str) or not set(SCOPES.split()) <= set(scope.split())):
        raise _ProviderError()
    return access, refresh, started + min(expires, SESSION_TTL) - TOKEN_SKEW


def _current(store, request, session):
    return (store.sessions.get(request.cookies.get(COOKIE, "")) is session
            and session.expires > time.monotonic())


async def ensure_access(request: Request, minimum_seconds: int) -> tuple[str, str]:
    """Authorize like identity; refresh once if needed before a paid scene.

    Never retries inference. The caller must not expose the returned token.
    minimum_seconds is a nonnegative integer covering the upcoming operation.
    """
    if type(minimum_seconds) is not int or minimum_seconds < 0:
        raise ValueError("minimum_seconds must be a nonnegative integer")
    identity(request)
    store = _store(request)
    session = store.session(request)
    handle = request.cookies.get(COOKIE, "")
    async with session.lock:
        if not _current(store, request, session):
            raise HTTPException(401, "Sign in required")
        now = time.monotonic()
        if session.expires - now <= minimum_seconds:
            raise HTTPException(401, "Sign in required")
        if session.access_expires - now > minimum_seconds:
            return session.sub, session.access
        async with store.network:
            if not _current(store, request, session):
                raise HTTPException(401, "Sign in required")
            replacement = session
            try:
                started = time.monotonic()
                if not session.refresh:
                    raise _ProviderError()
                tokens = await _provider_request("/idp/token", {
                    "grant_type": "refresh_token", "refresh_token": session.refresh,
                    "client_id": store.config.client_id,
                    "client_secret": store.config.client_secret,
                })
                # Keep any usable replacement for revocation even if metadata is invalid.
                old_refresh = session.refresh
                access, refresh = tokens.get("access_token"), tokens.get("refresh_token")
                replacement = _Session(session.sub,
                    access if _valid_token(access) else session.access,
                    refresh if _valid_token(refresh) else session.refresh,
                    session.csrf, session.expires)
                access, refresh, expires = _token_pair(tokens, started)
                if refresh == old_refresh:
                    raise _ProviderError()
                info = await _provider_request("/idp/userinfo", token=access)
                if info.get("sub") != session.sub:
                    raise _ProviderError()
                now = time.monotonic()
                if (not _current(store, request, session)
                        or min(expires, session.expires) - now <= minimum_seconds):
                    raise _ProviderError()
                # No await between validation and commit/return; disconnect wins at awaits.
                session.access, session.refresh, session.access_expires = access, refresh, expires
                return session.sub, session.access
            except (_ProviderError, AttributeError, asyncio.CancelledError) as error:
                store.sessions.pop(handle, None)
                session.revocation_ok = await store.revoke(session)
                if replacement is not session:
                    revoked = await store.revoke(replacement)
                    session.revocation_ok = revoked and session.revocation_ok
                    # Only a removed session is changed, so a waiting disconnect
                    # also attempts revocation of the newly rotated pair.
                    session.access, session.refresh = replacement.access, replacement.refresh
                if isinstance(error, asyncio.CancelledError):
                    raise
                raise HTTPException(401, "Sign in required") from None


async def _exchange(store, code, flow):
    config = store.config
    started = time.monotonic()
    tokens = await _provider_request("/idp/token", {
        "grant_type": "authorization_code", "code": code,
        "redirect_uri": config.origin + CALLBACK, "client_id": config.client_id,
        "client_secret": config.client_secret, "code_verifier": flow.verifier,
    })
    access = tokens.get("access_token")
    refresh = tokens.get("refresh_token")
    if not _valid_token(access):
        raise _ProviderError()
    session = _Session("", access, refresh if _valid_token(refresh) else None,
                       secrets.token_urlsafe(32), started + SESSION_TTL)
    try:
        _, _, session.access_expires = _token_pair(tokens, started)
        info = await _provider_request("/idp/userinfo", token=access)
        sub = info.get("sub")
        if (not isinstance(sub, str) or not sub or len(sub) > 256
                or min(session.expires, session.access_expires) <= time.monotonic()):
            raise _ProviderError()
        session.sub = sub
        return session
    except (_ProviderError, AttributeError):
        await store.revoke(session)
        raise _ProviderError() from None


async def invalidate(request: Request) -> JSONResponse:
    store = _store(request)
    session = store.sessions.pop(request.cookies.get(COOKIE, ''), None)
    if session:
        async with session.lock:
            async with store.network:
                await store.revoke(session)
    response = JSONResponse({'detail': 'Sign in again; check usage before retrying.'}, status_code=401)
    _clear(response, COOKIE)
    return response


def create_app(config: OAuthConfig | None = None) -> FastAPI:
    """Factory. Isolated memory only; use ONE worker, HTTPS, no access logging."""
    config = config or OAuthConfig.from_env()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, debug=False)
    store = _Store(config)
    app.state.chutes_oauth = store

    @app.exception_handler(StarletteHTTPException)
    async def recover(request, error):
        if error.status_code == 401 and request.method == 'GET' and request.url.path == '/studio':
            response = RedirectResponse('/chutes-login?signin=required', status_code=303)
        elif request.method == 'GET' and error.status_code in (429, 503):
            response = HTMLResponse('<!doctype html><html lang="en"><meta charset="utf-8">'
                '<main><h1>Sign-in temporarily unavailable / Вход временно недоступен</h1>'
                '<p>Please wait a minute before retrying. / Подождите минуту перед повтором.</p>'
                '<a href="/chutes-login">Return to sign-in / Вернуться ко входу</a></main></html>',
                status_code=error.status_code, headers=error.headers)
        else:
            response = JSONResponse({'detail': error.detail}, status_code=error.status_code,
                                    headers=error.headers)
        if error.status_code == 401:
            _clear(response, COOKIE)
        return response

    @app.middleware("http")
    async def security_headers(request, call_next):
        if request.headers.get("host") != urlsplit(config.origin).netloc:
            response = JSONResponse({"detail": "Invalid host"}, status_code=400)
        else:
            response = await call_next(request)
        response.headers.update({
            "Cache-Control": "no-store", "Pragma": "no-cache",
            "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; "
                "connect-src 'self'; img-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
            "Strict-Transport-Security": "max-age=31536000",
            "X-Frame-Options": "DENY", "Cross-Origin-Resource-Policy": "same-origin",
            "X-Robots-Tag": "noindex, nofollow",
        })
        return response

    @app.get("/", response_class=HTMLResponse)
    @app.get("/chutes-login", response_class=HTMLResponse)
    async def home(request: Request):
        store.prune()
        signed_in = request.cookies.get(COOKIE, "") in store.sessions
        language = 'ru' if request.query_params.get('lang') == 'ru' else 'en'
        ru = language == 'ru'
        messages = {
            'failed': ('Вход не завершён. Попробуйте снова.', 'Sign-in could not be completed. Please try again.'),
            'required': ('Войдите снова и заново подтвердите озвучку.', 'Sign in again and approve a new preview.'),
            'signedout': ('Chutes отключён.', 'Chutes disconnected.'),
            'unconfirmed': ('Вы вышли из ActVoice. Отзыв токенов не подтверждён: удалите приложение в настройках Chutes.',
                            'Signed out locally. Token revocation was not confirmed: remove the app in Chutes settings.'),
        }
        message = messages.get(request.query_params.get('signin'), ('', ''))[0 if ru else 1]
        notice = '<p role="alert">' + html.escape(message) + '</p>' if message else ''
        label = ('Открыть студию' if ru else 'Open studio') if signed_in else ('Войти через Chutes' if ru else 'Sign in with Chutes')
        link = '<a href="' + ('/studio' if signed_in else '/login') + '">' + label + '</a>'
        explanation = ('Подключите свой аккаунт Chutes без копирования ключей. Вход и проверка текста не запускают модель и не списывают средства. '
            'Озвучка оплачивается с вашего счёта только после проверки реплик и отдельного подтверждения в студии.' if ru else
            'Connect your Chutes account without copying keys. Sign-in and text preview do not start a model request or charge your account. '
            'Rendering uses your Chutes credits only after you review the lines and explicitly approve in the studio.')
        return HTMLResponse('<!doctype html><html lang="' + language + '"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<title>ActVoice sign-in</title></head><body><main><h1>ActVoice</h1>'
            '<nav aria-label="Language / Язык"><a href="/chutes-login?lang=ru" lang="ru">Русский</a> '
            '<a href="/chutes-login?lang=en" lang="en">English</a></nav><p>' + explanation + '</p>'
            + notice + link + '<p><a href="/">' + ('На главную' if ru else 'ActVoice home') + '</a></p>'
            '<p><a href="/chutes">Chutes BYOK</a> · <a href="/nosana">Nosana</a> · '
            '<a href="/mcp-guide">' + ('Бесплатный Edge / RHVoice' if ru else 'Free Edge / RHVoice') + '</a></p>'
            '</main></body></html>')

    @app.get("/login")
    async def login(request: Request):
        store.prune()
        if request.cookies.get(COOKIE, "") in store.sessions:
            return RedirectResponse("/studio", status_code=303)
        store.rate(('login', request.client.host if request.client else ''), 12)
        store.rate(('login-global',), 60)
        old = request.cookies.get(FLOW_COOKIE, "")
        store.flows.pop(old, None)
        if len(store.flows) + len(store.sessions) + store.active_callbacks >= MAX_ENTRIES:
            raise HTTPException(503, "Sign-in temporarily unavailable")
        handle, state, verifier = (secrets.token_urlsafe(32) for _ in range(3))
        store.flows[handle] = _Flow(state, verifier, time.monotonic() + FLOW_TTL)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        response = RedirectResponse(AUTHORIZE + "?" + urlencode({
            "response_type": "code", "client_id": config.client_id,
            "redirect_uri": config.origin + CALLBACK, "scope": SCOPES, "state": state,
            "code_challenge": challenge, "code_challenge_method": "S256",
        }), status_code=303)
        _cookie(response, FLOW_COOKIE, handle, FLOW_TTL)
        return response

    @app.get(CALLBACK)
    async def callback(request: Request):
        store.prune()
        store.rate(('callback-global',), 120)
        flow = store.flows.pop(request.cookies.get(FLOW_COOKIE, ""), None)
        params = request.query_params
        if (flow is None or any(len(params.getlist(k)) != 1 for k in ("state", "code"))
                or "error" in params or len(params["code"]) > 4096 or not params["code"]
                or not secrets.compare_digest(params["state"].encode(), flow.state.encode())):
            return _failure()
        store.active_callbacks += 1
        try:
            async with store.network:
                session = await _exchange(store, params["code"], flow)
        except _ProviderError:
            return _failure()
        finally:
            store.active_callbacks -= 1
        store.prune()
        if len(store.flows) + len(store.sessions) >= MAX_ENTRIES or session.expires <= time.monotonic():
            async with store.network:
                await store.revoke(session)
            return _failure()
        handle = secrets.token_urlsafe(32)
        store.sessions[handle] = session
        # Rotating the cookie prevents pre-authentication session fixation.
        store.sessions.pop(request.cookies.get(COOKIE, ""), None)
        response = RedirectResponse("/studio", status_code=303)
        _cookie(response, COOKIE, handle, max(1, int(session.expires - time.monotonic())))
        _clear(response, FLOW_COOKIE)
        return response

    @app.post("/disconnect")
    async def disconnect(request: Request):
        identity(request)
        session = store.sessions.pop(request.cookies[COOKIE])
        async with session.lock:
            async with store.network:
                revoked = await store.revoke(session)
                success = revoked and session.revocation_ok
        if success and request.headers.get('accept') == 'application/json':
            response = JSONResponse({'disconnected': True})
        elif success:
            response = RedirectResponse("/chutes-login?signin=signedout", status_code=303)
        else:
            response = JSONResponse({"detail": "Signed out locally; Chutes revocation could not be confirmed. "
                                     "Remove this app in Chutes account settings."}, status_code=502)
        _clear(response, COOKIE)
        return response

    return app
