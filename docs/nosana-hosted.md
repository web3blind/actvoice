# Hosted Nosana integration (source-ready, not deployed)

This is the HTTPS, user-owned temporary-key application, **not** the loopback
`app.nosana_studio` companion. It uses the hosted HTML/JS/CSS under `/nosana`.
Opening the page and connecting a key do not rent or publish a job. Quote/market
reads use public provider endpoints. Only one explicit, unexpired, single-use
approval may publish the public technical definition and launch a rental.
No automatic retry, renewal or operator-paid credential fallback is provided.

## Application wiring

Before serving the combined application, after installing its own lifespan:

```python
from app.nosana_hosted import create_app, mount_app

mount_app(app, create_app())
```

`create_app()` requires `ACTVOICE_NOSANA_STATE` to name an existing absolute,
owned **0700 directory outside the checkout/web root**, with no symlink path
components. An explicit private path can instead be passed to `create_app(path)`
in tests or another integrator. Never use `data/` or a shared provider's state
root. Do not mount twice or separately enter the child's lifespan.
`mount_app` composes parent/child lifespans, serves `/nosana` without a redirect,
and mounts `/nosana/*`. A bare FastAPI mount does **not** own child shutdown.
The state root is locked against a second process. Run one non-prefork ASGI
worker, without reload. Across browser sessions, at most **one** worker is active.

For a separate loopback ASGI process, the same full paths are supported:

```sh
uvicorn app.nosana_hosted:create_app --factory --workers 1 \
  --host 127.0.0.1 --port 8022 --no-access-log \
  --proxy-headers --forwarded-allow-ips=127.0.0.1
```

This is a recipe for a later authorized integration, not a deployment action.
TLS must terminate at the fixed origin `https://actvoice.xyz`; preserve Host and
forward HTTPS scheme only from a trusted loopback proxy. Never expose the
loopback upstream directly. Forward **both** exact `/nosana` and `/nosana/*`
without stripping the prefix. Only the page paths `/nosana` and `/nosana/` accept
one query parameter, `lang=ru` or `lang=en`; APIs and assets accept no query.

## Secrets and operational limits

- Disable ASGI and proxy access logs for these paths, including rejected URLs.
  Disable request/response body capture, header/cookie capture, exception-local
  capture and APM payload capture. Do not buffer incoming key bodies to disk.
  Keys must never be put in URLs, shell arguments, environment variables or logs.
- The cookie is `__Secure-actvoice-nosana`, Secure, HttpOnly, SameSite=Strict,
  host-only with `Path=/nosana`. Duplicate session cookies, security headers and
  JSON object keys are rejected instead of selecting an ambiguous identity/key.
- A submitted Nosana key stays in parent/worker memory; it is not saved with
  session state or sent to the public publication service. Python strings cannot
  be securely zeroized. Do not collect memory dumps. Disconnect after settlement
  and revoke the temporary key with Nosana; restart requires reconnecting it.
- Private state includes the approved script, bootstrap material and artifacts.
  Preserve it for recovery/settlement. Never expose it as static files, upload it
  publicly, or delete unresolved state to bypass a consumed launch latch.
- Keep the worker's existing 1 GiB address-space cap. `_run` sets
  `state['hosted_limited'] = True` before bootstrap/publication; the lifecycle's
  bounded bootstrap honors that flag. No extra credentials or logging are needed.
- Shutdown sends SIGTERM and waits up to 90 seconds for mandatory teardown;
  allow longer ASGI/service graceful shutdown. Keys/approvals are cleared. If a
  child is still alive, the instance lock remains held; do not force a new rental
  or kill mandatory teardown. Inspect the provider account and reconcile known
  jobs before replacement. Unknown create outcomes never authorize retry.
- A verified rental stop and an account spending delta are **not** a verified
  per-job bill. Delayed settlement stays `accounting_pending`; the key remains
  required for reconciliation. The quoted launch ceiling is not a guaranteed
  final spending cap. The SDK community publication route has separate quotas.

## Offline acceptance

`tests/test_nosana_hosted.py` covers cookie/CSRF/origin boundaries, admission,
state-root selection, real lifecycle transitions with synthetic provider I/O,
settlement, spawned cancellation, restart fences and parent-owned shutdown.
`tests/test_nosana_hosted_browser.py` drives installed Chromium through the actual
combined `app.main` application with disposable real stores. All HTML/JS/CSS and
language requests go through ASGI; frontend files/responses are not mocked.
Provider transport, rendering I/O and process execution are controlled offline.
No provider credential, external request, rental or charge is needed. Browser
transport errors are deliberately injected only for failure/no-replay cases.
