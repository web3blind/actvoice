"""Offline OAuth boundary tests; never imports app.main or production storage."""
import asyncio
import base64
import hashlib
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from app import chutes_oauth as oauth

ORIGIN = "https://testserver"


@pytest.fixture
def harness(monkeypatch):
    calls = []
    tokens = {"access_token": "cak_synthetic_only", "refresh_token": "refresh_synthetic_only",
              "expires_in": 3600, "token_type": "Bearer", "scope": oauth.SCOPES}
    info = {"sub": "subject-one"}
    errors = set()

    async def provider(path, data=None, token=None):
        calls.append((path, data, token))
        if path in errors:
            raise oauth._ProviderError()
        return {"/idp/token": tokens, "/idp/userinfo": info}.get(path, {})

    monkeypatch.setattr(oauth, "_provider_request", provider)
    app = oauth.create_app(oauth.OAuthConfig("synthetic-client", "synthetic-secret", ORIGIN))

    @app.get("/studio")
    def studio(request: Request):
        sub, _ = oauth.identity(request)
        return {"sub": sub, "csrf": oauth.csrf(request)}

    @app.post("/studio")
    def write(request: Request):
        sub, _ = oauth.identity(request)
        return {"sub": sub}

    @app.post("/preflight")
    async def preflight(request: Request, minimum: int = 30):
        sub, _ = await oauth.ensure_access(request, minimum)
        return {"sub": sub}

    client = TestClient(app, base_url=ORIGIN, follow_redirects=False)
    return app, client, calls, tokens, info, errors


def begin(client):
    result = client.get("/login")
    assert result.status_code == 303
    return parse_qs(urlsplit(result.headers["location"]).query)


def finish(client, params=None):
    params = params or begin(client)
    return client.get(oauth.CALLBACK, params={"state": params["state"][0], "code": "synthetic-code"})


def headers(client):
    return {"Origin": ORIGIN, "X-CSRF-Token": client.get("/studio").json()["csrf"]}


def test_full_login_pkce_identity_and_disconnect(harness):
    app, client, calls, _, _, _ = harness
    root = client.get("/")
    assert 'lang="en"' in root.text and '<main>' in root.text
    assert 'Sign in with Chutes' in root.text
    params = begin(client)
    assert params["scope"] == ["openid profile chutes:invoke"]
    assert params["redirect_uri"] == [ORIGIN + oauth.CALLBACK]
    assert params["code_challenge_method"] == ["S256"]
    login_cookie = client.cookies.get(oauth.FLOW_COOKIE)
    response = finish(client, params)
    assert response.status_code == 303 and response.headers["location"] == "/studio"
    assert client.cookies.get(oauth.COOKIE) != login_cookie
    exchange = calls[0][1]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(exchange["code_verifier"].encode()).digest()).rstrip(b"=").decode()
    assert params["code_challenge"] == [challenge]
    assert exchange["client_secret"] == "synthetic-secret"
    assert calls[1] == ("/idp/userinfo", None, "cak_synthetic_only")
    cookie = response.headers.get("set-cookie")
    assert "HttpOnly" in cookie and "Secure" in cookie and "SameSite=lax" in cookie
    assert "Domain=" not in cookie
    assert client.get("/studio").json()["sub"] == "subject-one"
    verified = headers(client)
    assert client.post("/studio", headers=verified).status_code == 200
    disconnected = client.post("/disconnect", headers=verified)
    assert disconnected.status_code == 303 and disconnected.headers["location"] == "/chutes-login?signin=signedout"
    assert client.get("/studio").headers["location"] == "/chutes-login?signin=required"
    assert [c[1]["token_type_hint"] for c in calls if c[0].endswith("revoke")] == ["access_token", "refresh_token"]
    assert app.state.chutes_oauth.sessions == {}


@pytest.mark.parametrize("bad", [{}, {"Origin": "https://evil.invalid"},
    {"Origin": ORIGIN}, {"Origin": "null", "X-CSRF-Token": "wrong"}])
def test_post_csrf_and_origin_fail_closed(harness, bad):
    _, client, calls, *_ = harness
    finish(client)
    count = len(calls)
    for path in ("/studio", "/disconnect"):
        assert client.post(path, headers=bad).status_code == 403
    assert len(calls) == count
    assert client.get("/studio").status_code == 200
    assert client.get("/disconnect").status_code == 405


def test_csrf_bound_to_session(harness):
    app, client, *_ = harness
    finish(client)
    other = TestClient(app, base_url=ORIGIN, follow_redirects=False)
    finish(other)
    assert other.post("/studio", headers=headers(client)).status_code == 403


@pytest.mark.parametrize("kind", ["state", "missing", "error", "duplicate", "cookie", "expired"])
def test_callback_rejects_bad_state_without_network(harness, kind):
    app, client, calls, *_ = harness
    params = begin(client)
    query = [("state", params["state"][0]), ("code", "synthetic-code")]
    if kind == "state":
        query[0] = ("state", "wrong")
    elif kind == "missing":
        query.pop(0)
    elif kind == "error":
        query.append(("error", "sensitive-provider-detail"))
    elif kind == "duplicate":
        query.append(("code", "second"))
    elif kind == "cookie":
        client.cookies.clear()
    elif kind == "expired":
        next(iter(app.state.chutes_oauth.flows.values())).expires = 0
    response = client.get(oauth.CALLBACK, params=query)
    assert response.status_code == 303 and response.headers["location"] == "/chutes-login?signin=failed"
    assert calls == []
    assert client.get("/studio").headers["location"] == "/chutes-login?signin=required"


def test_single_use_on_success_and_failure(harness):
    _, client, calls, _, _, errors = harness
    params = begin(client)
    errors.add("/idp/token")
    finish(client, params)
    errors.clear()
    finish(client, params)
    assert len(calls) == 1
    params = begin(client)
    finish(client, params)
    count = len(calls)
    finish(client, params)
    assert len(calls) == count


@pytest.mark.parametrize("field,value", [("access_token", ""), ("access_token", "cak_\u0000bad"),
    ("token_type", None), ("token_type", "JWT"),
    ("scope", "openid profile"), ("expires_in", -1), ("expires_in", True),
    ("expires_in", float("inf")), ("expires_in", "3600")])
def test_bad_token_response_never_authenticates(harness, field, value):
    _, client, _, tokens, *_ = harness
    tokens[field] = value
    assert finish(client).headers["location"] == "/chutes-login?signin=failed"
    assert client.get("/studio").headers["location"] == "/chutes-login?signin=required"


def test_unverified_subject_and_provider_failure(harness):
    _, client, calls, _, info, errors = harness
    info["sub"] = None
    assert finish(client).headers["location"] == "/chutes-login?signin=failed"
    assert any(c[0].endswith("revoke") for c in calls)
    info["sub"] = "restored"
    errors.add("/idp/userinfo")
    assert finish(client).headers["location"] == "/chutes-login?signin=failed"


def test_session_expiry_capacity_and_restart(harness, monkeypatch):
    app, client, *_ = harness
    monkeypatch.setattr(oauth, "MAX_ENTRIES", 1)
    params = begin(client)
    other = TestClient(app, base_url=ORIGIN)
    assert other.get("/login", follow_redirects=False).status_code == 503
    finish(client, params)
    assert client.get("/login").headers["location"] == "/studio"
    session = next(iter(app.state.chutes_oauth.sessions.values()))
    session.expires = 0
    assert client.get("/studio").headers["location"] == "/chutes-login?signin=required"
    assert app.state.chutes_oauth.sessions == {}
    finish(client)
    restarted = oauth.create_app(oauth.OAuthConfig("x", "y", ORIGIN))
    assert restarted.state.chutes_oauth.sessions == {}


def test_disconnect_failure_invalidates_local_session(harness):
    app, client, _, _, _, errors = harness
    finish(client)
    verified = headers(client)
    errors.add("/idp/token/revoke")
    result = client.post("/disconnect", headers=verified)
    assert result.status_code == 502 and "could not be confirmed" in result.text
    assert client.get("/studio").headers["location"] == "/chutes-login?signin=required"
    assert not app.state.chutes_oauth.sessions


def test_no_response_or_application_log_credentials(harness, caplog):
    _, client, *_ = harness
    responses = [client.get("/"), finish(client), client.get("/studio"),
                 client.get(oauth.CALLBACK, params={"code": "sensitive-code", "state": "wrong"})]
    # HTTP client test instrumentation is not application logging.
    application_logs = " ".join(r.message for r in caplog.records if r.name.startswith("app."))
    for response in responses:
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["referrer-policy"] == "no-referrer"
        assert "script-src 'self'" in response.headers["content-security-policy"]
        assert "unsafe-inline" not in response.headers["content-security-policy"]
        public = response.text + str(dict(response.headers)) + application_logs
        for secret in ("cak_synthetic_only", "refresh_synthetic_only", "synthetic-secret", "sensitive-code"):
            assert secret not in public


def test_host_and_configuration_validation(harness):
    _, client, *_ = harness
    result = client.get("/login", headers={"host": "evil.invalid"})
    assert result.status_code == 400
    for origin in ("http://testserver", "https://x/path", "https://x?y", "https://u:p@x", "https://x/"):
        with pytest.raises(ValueError):
            oauth.OAuthConfig("x", "y", origin)
    with pytest.raises(ValueError):
        oauth.OAuthConfig("", "", ORIGIN)


def test_wire_transport_fixed_host_rejects_redirects_and_oversize(monkeypatch):
    seen = []

    class Connection:
        def __init__(self, host, timeout):
            assert host == "api.chutes.ai" and timeout == 10
        def request(self, *args):
            seen.append(args)
        def getresponse(self):
            return self
        status = 302
        def read(self, size):
            assert size == 65537
            return b"{}"
        def close(self):
            seen.append("closed")

    monkeypatch.setattr(oauth.http.client, "HTTPSConnection", Connection)
    with pytest.raises(oauth._ProviderError):
        oauth._wire_request("/idp/token", {"code": "synthetic"})
    assert seen[-1] == "closed"
    Connection.status = 200
    assert oauth._wire_request("/idp/userinfo", token="synthetic") == {}
    Connection.read = lambda self, size: b"x" * size
    with pytest.raises(oauth._ProviderError):
        oauth._wire_request("/idp/userinfo", token="synthetic")


def _signed_request(app, client):
    session = next(iter(app.state.chutes_oauth.sessions.values()))
    return Request({"type": "http", "app": app, "method": "POST", "path": "/preflight",
        "headers": [(b"cookie", (oauth.COOKIE + "=" + client.cookies.get(oauth.COOKIE)).encode()),
                    (b"origin", ORIGIN.encode()), (b"x-csrf-token", session.csrf.encode())]})


def test_absolute_session_and_refresh_rotation(harness, monkeypatch):
    app, client, calls, tokens, *_ = harness
    clock = [1000.0]
    monkeypatch.setattr(oauth.time, "monotonic", lambda: clock[0])
    tokens["expires_in"] = 60
    response = finish(client)
    session = next(iter(app.state.chutes_oauth.sessions.values()))
    assert session.expires == 11800
    assert session.access_expires == 1055
    assert "Max-Age=10800" in response.headers["set-cookie"]
    verified = headers(client)
    assert client.post("/preflight", headers=verified).status_code == 200
    assert len(calls) == 2
    clock[0] = 1060
    assert client.get("/studio").status_code == 200  # sync identity and csrf survive token expiry
    tokens.update(access_token="new-access", refresh_token="new-refresh")
    assert client.post("/preflight", headers=verified).status_code == 200
    refresh = calls[2][1]
    assert refresh == {"grant_type": "refresh_token", "refresh_token": "refresh_synthetic_only",
                       "client_id": "synthetic-client", "client_secret": "synthetic-secret"}
    assert (session.access, session.refresh, session.access_expires) == ("new-access", "new-refresh", 1115)
    assert session.expires == 11800
    clock[0] = 11800
    count = len(calls)
    assert client.post("/preflight", headers=verified).status_code == 401
    assert len(calls) == count and not app.state.chutes_oauth.sessions


@pytest.mark.parametrize("bad", [{}, {"Origin": "https://evil.invalid"}])
def test_preflight_csrf_before_network(harness, bad):
    app, client, calls, *_ = harness
    finish(client)
    next(iter(app.state.chutes_oauth.sessions.values())).access_expires = 0
    assert client.post("/preflight", headers=bad).status_code == 403
    assert len(calls) == 2


@pytest.mark.parametrize("field,value", [("access_token", "bad token"), ("refresh_token", None),
    ("refresh_token", "refresh_synthetic_only"), ("expires_in", True), ("expires_in", 10),
    ("expires_in", float("nan")), ("token_type", None), ("scope", "openid profile")])
def test_refresh_bad_response_invalidates(harness, field, value):
    app, client, _, tokens, *_ = harness
    finish(client)
    verified = headers(client)
    session = next(iter(app.state.chutes_oauth.sessions.values()))
    session.access_expires = 0
    tokens.update(access_token="new-access", refresh_token="new-refresh")
    tokens[field] = value
    assert client.post("/preflight", headers=verified).status_code == 401
    assert not app.state.chutes_oauth.sessions
    assert client.get("/studio").headers["location"] == "/chutes-login?signin=required"


@pytest.mark.parametrize("kind", ["failure", "subject", "absolute", "latency"])
def test_refresh_failures_and_deadlines(harness, monkeypatch, kind):
    app, client, calls, tokens, info, errors = harness
    finish(client)
    verified = headers(client)
    session = next(iter(app.state.chutes_oauth.sessions.values()))
    session.access_expires = 0
    tokens.update(access_token="new-access", refresh_token="new-refresh", expires_in=60)
    if kind == "failure":
        errors.add("/idp/token")
    elif kind == "subject":
        info["sub"] = "different-user"
    elif kind == "absolute":
        session.expires = oauth.time.monotonic() + 30
    else:
        original = oauth._provider_request
        async def delayed(path, data=None, token=None):
            result = await original(path, data, token)
            if path == "/idp/userinfo":
                session.expires = 0
            return result
        monkeypatch.setattr(oauth, "_provider_request", delayed)
    count = len(calls)
    assert client.post("/preflight", headers=verified).status_code == 401
    if kind == "absolute":
        assert len(calls) == count
    else:
        assert not app.state.chutes_oauth.sessions


@pytest.mark.parametrize("minimum", [-1, True, 1.5, "30", None])
def test_preflight_minimum_contract(harness, minimum):
    app, client, *_ = harness
    finish(client)
    with pytest.raises(ValueError):
        asyncio.run(oauth.ensure_access(_signed_request(app, client), minimum))


@pytest.mark.parametrize("disconnect,revoke_failure", [(False, False), (True, False), (True, True)])
def test_concurrent_refresh_single_flight_and_disconnect(harness, monkeypatch, disconnect, revoke_failure):
    app, client, calls, tokens, _, errors = harness
    finish(client)
    session = next(iter(app.state.chutes_oauth.sessions.values()))
    session.access_expires = 0
    tokens.update(access_token="new-access", refresh_token="new-refresh")
    request = _signed_request(app, client)
    if revoke_failure:
        errors.add("/idp/token/revoke")
    original = oauth._provider_request

    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()
        async def blocked(path, data=None, token=None):
            if path == "/idp/token":
                entered.set()
                await release.wait()
                # Pair is not changed before validation/commit.
                assert session.access == "cak_synthetic_only"
            return await original(path, data, token)
        monkeypatch.setattr(oauth, "_provider_request", blocked)
        first = asyncio.create_task(oauth.ensure_access(request, 30))
        await entered.wait()
        second = asyncio.create_task(oauth.ensure_access(request, 30))
        if disconnect:
            endpoint = next(r.endpoint for r in app.routes if r.path == "/disconnect")
            signout = asyncio.create_task(endpoint(request))
            await asyncio.sleep(0)
            assert not app.state.chutes_oauth.sessions
        release.set()
        results = await asyncio.gather(first, second, return_exceptions=True)
        if disconnect:
            assert all(isinstance(r, oauth.HTTPException) and r.status_code == 401 for r in results)
            assert (await signout).status_code == (502 if revoke_failure else 303)
            assert not app.state.chutes_oauth.sessions
            revoked = [c[1]["token"] for c in calls if c[0].endswith("revoke")]
            assert "new-access" in revoked and "new-refresh" in revoked
        else:
            assert results == [("subject-one", "new-access")] * 2
        assert len([c for c in calls if c[0] == "/idp/token" and c[1]["grant_type"] == "refresh_token"]) == 1
    asyncio.run(scenario())


@pytest.mark.parametrize("delay_path", ["/idp/token", "/idp/userinfo"])
def test_exchange_latency_counts_against_access_expiry(harness, monkeypatch, delay_path):
    app, client, _, tokens, *_ = harness
    clock = [1000.0]
    monkeypatch.setattr(oauth.time, "monotonic", lambda: clock[0])
    tokens["expires_in"] = 10
    original = oauth._provider_request
    async def delayed(path, data=None, token=None):
        result = await original(path, data, token)
        if path == delay_path:
            clock[0] += 6
        return result
    monkeypatch.setattr(oauth, "_provider_request", delayed)
    assert finish(client).headers["location"] == "/chutes-login?signin=failed"
    assert not app.state.chutes_oauth.sessions


def test_refresh_cancellation_removes_session(harness, monkeypatch):
    app, client, calls, tokens, *_ = harness
    finish(client)
    session = next(iter(app.state.chutes_oauth.sessions.values()))
    session.access_expires = 0
    tokens.update(access_token="new-access", refresh_token="new-refresh")
    request = _signed_request(app, client)
    original = oauth._provider_request

    async def scenario():
        entered = asyncio.Event()
        async def blocked(path, data=None, token=None):
            if path == "/idp/userinfo":
                entered.set()
                await asyncio.Event().wait()
            return await original(path, data, token)
        monkeypatch.setattr(oauth, "_provider_request", blocked)
        task = asyncio.create_task(oauth.ensure_access(request, 30))
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not app.state.chutes_oauth.sessions
        revoked = [c[1]["token"] for c in calls if c[0].endswith("revoke")]
        assert "new-access" in revoked and "new-refresh" in revoked
    asyncio.run(scenario())
