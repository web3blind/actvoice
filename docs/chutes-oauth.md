# Chutes OAuth sidecar for actvoice.xyz

This sidecar is separate from `app.main`, the existing API/MCP service and project storage. The OAuth protocol layer makes no inference or billing calls; the integrated studio renders only after per-request approval. Importing either module does not initialize runtime state. Sign-in delegates `openid profile chutes:invoke`; **`chutes:invoke` is not model-scoped** and calls made with it use the user's account permissions and billing. Authentication alone is not consent to spend credits.

## Factory and integration contract

```python
from app.chutes_studio import create_app
app = create_app()
```

The protocol factory `app.chutes_oauth.create_app(config: OAuthConfig | None = None) -> FastAPI` reads only these environment variables when no explicit config is provided:

- `CHUTES_OAUTH_CLIENT_ID`: registered client ID.
- `CHUTES_OAUTH_CLIENT_SECRET`: server-only confidential-client secret.
- `CHUTES_OAUTH_ORIGIN`: exact public HTTPS origin, `https://actvoice.xyz` for this integration (no trailing slash, path, credentials, query or fragment).

The integrated `app.chutes_studio:create_app` additionally requires `ACTVOICE_CHUTES_ENABLE=1` and `ACTVOICE_CHUTES_STATE` pointing to an existing absolute, non-symlink private directory (mode 0700). Provision the environment in the deployment service; neither factory loads local environment files. The lower-level `app.chutes_oauth:create_app` remains available for isolated protocol integrations and tests.

Standalone mode creates a private ledger in state. When BYOK and OAuth run together set `ACTVOICE_CHUTES_LEDGER_DIR` in **both** services to a canonical dedicated directory containing the same existing `usage.sqlite3` and journals. Share no other state. Block world access, preserve reservations and verify both service identities can transact before routing traffic. Missing shared DB or schema prevents startup.

Missing client configuration fails closed at factory creation. No client registration, secret acquisition or deployment is performed by this module. Provision these separately through an approved secret mechanism; never put credentials in the repository or browser bundle. There is no HTTP insecure-cookie mode; local testing uses synthetic HTTPS TestClient requests. A real development browser needs trusted local HTTPS.

Routes supplied by the factory:

| Method | Path | Behavior |
| --- | --- | --- |
| GET | `/chutes-login` | RU/EN accessible OAuth landing (`?lang=ru` or `?lang=en`), billing/consent explanation, generic recovery or studio link. `/` is a standalone-factory compatibility alias only; do not proxy the public homepage to it. |
| GET | `/login` | Start browser-bound OAuth with fresh state and S256 PKCE; an existing session goes to `/studio`. |
| GET | `/oauth/callback` | Single-use state check, token exchange and verified userinfo; success is **303 `/studio`**. Errors become **303 `/chutes-login?signin=failed`**, never reflected provider text. Register `https://actvoice.xyz/oauth/callback` exactly. |
| GET | `/studio` | Authenticated accessible scene editor. Missing/expired sessions become **303 `/chutes-login?signin=required`**, clearing the stale cookie rather than displaying raw JSON. |
| GET | `/studio.js` | Static first-party studio script, no credentials. |
| POST | `/studio/preview` | Session + Origin + CSRF; bounded text validation and one-use preview, no model request or charge. |
| POST | `/studio/render` | Session + Origin + CSRF + exact one-use preview + separate explicit charging consent. No automatic replay. |
| POST | `/disconnect` | Requires session, exact Origin and `X-CSRF-Token`; removes local session, revokes access and refresh tokens. Confirmed revocation returns JSON for the studio or **303 `/chutes-login?signin=signedout`**. If provider revocation fails, clear the local cookie/session anyway and return generic **502**, without claiming remote success. The studio then shows `/chutes-login?signin=unconfirmed` with account-settings instructions. |

`identity(request: Request) -> tuple[str, str]` returns `(verified_sub, access_token)` **only to trusted in-process callers**. No public identity/token endpoint is added. Never serialize this tuple, put the token into templates, exception text, URLs, browser storage, projects, manifests or logs. GET callers receive 401 without a session. POST and every other unsafe method additionally require exact configured `Origin` and the session's `X-CSRF-Token`, or return 403. Identity is established by the fixed TLS `/idp/userinfo` endpoint, not by decoding the opaque token or trusting browser claims. It authenticates the absolute local session; the cached token may have expired. Keep synchronous `identity()` and `csrf()` for page rendering, local authorization and disconnect, but do not use that cached token for a provider operation. Provider revocation can occur sooner. Downstream provider 401/403 must fail closed, clear consent, and require sign-in; never automatically replay an inference request.

`await ensure_access(request: Request, minimum_seconds: int) -> tuple[str, str]` returns the same internal `(sub, token)` pair, with the same session/Origin/CSRF checks. Call it **immediately before each paid scene**, after explicit consent, with a nonnegative integer covering the upcoming operation timeout (plus any downstream setup latency). It returns only when both the absolute session and access-token deadlines exceed that interval. Otherwise it refreshes once, or returns generic 401; never replay a paid operation automatically. Invalid argument types, bools and negative values raise `ValueError`. No public preflight/token endpoint is added.

`csrf(request: Request) -> str` returns a random session-bound form value; without a session it returns 401. Put only that value in an escaped hidden form field or meta tag. `/studio.js` reads it and sends it as `X-CSRF-Token` for both studio POST and `/disconnect`. A plain HTML form POST does not provide the required header. No inline script, event handler or inline style is allowed. Serve scripts/styles as same-origin external resources. Use `identity()` before any studio mutation, provider call or authorization decision, and explicitly select only safe response fields.

All responses receive `Cache-Control: no-store`, `Pragma: no-cache`, `Referrer-Policy: no-referrer`, HSTS, nosniff, and CSP:

```text
default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'
```

`/studio.js` is compatible with this CSP. The integrated studio factory supplies all studio routes; the lower-level protocol factory does not. No permissive CORS or public API docs are enabled. The exact configured Host is required. Responses also carry `X-Frame-Options: DENY`, `Cross-Origin-Resource-Policy: same-origin` and `X-Robots-Tag: noindex, nofollow`. Terminate TLS at a trusted proxy, preserve Host, restrict direct backend ingress, and do not trust arbitrary forwarded headers.

Studio preview moves keyboard focus to the review heading and lists the exact lines, language, maximum request count, tariff estimate and approval expiry. Rendering remains disabled until the separate unchecked consent control is selected. Editing text, speech language or UI language clears that approval. A 401/403 clears browser approval and focuses the sign-in link; signing in never resumes a paid request. The script text is not copied into a recovery URL or browser storage. The existing free Edge/RHVoice, Nosana and Chutes BYOK workflows remain separate homepage choices.

## Shared-origin privacy and deployment contract

Run the sidecar separately from `app.main`, on a private loopback listener or Unix socket, with **one worker**. Reverse-proxy these **full paths unchanged**: `/chutes-login`, `/login`, `/oauth/callback`, `/studio`, `/studio.js`, `/studio/preview`, `/studio/render`, `/disconnect`. Do not mount under `/chutes`, strip a prefix, or route `/`, `/chutes` (BYOK), `/nosana`, `/api`, MCP or artifacts to this process. Do not expose its private listener publicly. Losing the sidecar must not stop those existing workflows.

OAuth secret, access/refresh tokens and PKCE verifier must remain confined to this process and its trusted administrator. Do not pass OAuth client secrets to core, BYOK or Nosana workers. Browser cookies remain `__Host-` Secure/HttpOnly/SameSite=Lax/Path=/, without Domain; weakening the cookie prefix or changing Path to simulate route isolation is not permitted. Because Path=/ cookies are sent to **all** same-origin paths, the edge must remove **only the two named OAuth cookies** before forwarding unrelated routes to other workers (preserve their own cookies), and disable cookie/header logging across the entire origin. Never forward provider Authorization headers or callback query strings to another service, an error renderer, analytics or a redirect logger. Core homepage changes are navigation links only, not an OAuth import or shared credential store.

Paths and HttpOnly cookies are not a browser security boundary against malicious same-origin JavaScript. All pages/scripts on actvoice.xyz must be trusted, free of third-party analytics on these flows, and hardened against XSS. No origin-wide service worker may control or cache the OAuth paths; remove old registrations/caches through the approved deployment procedure before enabling these routes. A service worker already controlling the origin can intercept before the server sees the request. Do not claim process or path isolation prevents that. The offline Chromium fixture blocks service workers intentionally; production origin/proxy guarantees require deployment verification.

Keep the process environment restricted, private state inaccessible to core/other workers, and crash/core dumps, process inspection, debug endpoints, APM and error capture disabled/restricted. The usage ledger stores a hashed subject, timestamps, line counts and durable active reservations, not dialogue or OAuth tokens. Text, tokens, consent nonces and downloaded audio are not persisted by the OAuth session store. Rendering uses the existing bounded temporary-media cleanup; do not log its input or credentials. Public model metadata advertises TEE, but this application does not implement remote attestation or end-to-end encrypted inference: ordinary TLS/model metadata is not proof of confidential runtime execution.

## State, expiry and capacity

- Single process, **one worker only**, no shared or persistent auth storage. Restarting invalidates local sessions. Do not use multiworker, autoscaled or rolling load-balanced instances without replacing this state design.
- Browser cookies contain only random opaque handles: `__Host-actvoice_oauth` and `__Host-actvoice_session`; Secure, HttpOnly, SameSite=Lax, Path=/, no Domain. No access/refresh tokens, code, secret or PKCE verifier are stored in cookies.
- Pending state/verifier live only in server memory for 5 minutes. Callback consumes state before network access, including failed exchanges, malformed callbacks and provider errors. Login replaces a browser's prior pending flow. Successful login rotates the session handle.
- Sessions have a **3-hour absolute deadline**, starting before the initial token exchange. The opaque session cookie expires at that same deadline; refreshing never renews it. Access tokens have a separate monotonic deadline based on `expires_in`, capped at 3 hours with a 5-second safety margin, starting before each token request so exchange/userinfo latency counts. Expired access tokens do not prevent local identity/CSRF checks or disconnect.
- `ensure_access()` serializes refreshes per session, rechecks deadlines after lock/network waits and userinfo, and commits the validated rotated access/refresh pair without an intervening await. It uses form-encoded `grant_type=refresh_token`, `refresh_token`, `client_id`, `client_secret`; no new scopes are requested. Both token strings, Bearer type, finite positive lifetime, retained scopes, rotated refresh token and unchanged userinfo `sub` must validate. If scope is omitted it retains the originally delegated scopes. Short refreshed lifetimes that cannot cover the requested interval fail closed.
- Refresh/provider/identity-validation failures remove the local session and best-effort revoke known old and replacement tokens. Cancellation removes the local session; if the transport was cancelled while the provider was rotating tokens, remote revocation of an unseen replacement cannot be guaranteed. A session with insufficient absolute time returns 401 without network refresh; a new sign-in is required before that scene.
- Disconnect/invalidate remove the session **before** waiting for an in-flight refresh lock. Refresh must recheck membership after network waits and may never recreate or return a removed session; newly received tokens are revoked. Disconnect then revokes the latest known pair under the same lock. A revocation failure during that race is preserved in the disconnect result. Local removal cannot recall a token already handed to a caller or stop a provider request already sent.
- Expired state is removed on subsequent auth requests. At most 256 pending/session/in-flight callback reservations are admitted; at capacity new sign-in is refused with 503. At most eight OAuth callback/refresh/disconnect network operations run concurrently. Provider operations use fixed host/paths, direct TLS (no environment proxy), 10-second socket timeout, 64-KiB response bound, no redirects and no retries.
- Local fixed-window rates: login 12/minute per direct peer and 60/minute globally; callbacks 120/minute globally; preview 12/minute per session and 60/minute globally, checked before body parsing/media probes. Rate tracking is bounded to 1024 keys and expires after 60 seconds. Refusals return 429 with Retry-After; login overload has accessible recovery navigation. Forwarded addresses are not trusted by application code. If all traffic appears as the reverse proxy peer, the peer allowance is shared: configure only trusted proxy handling or an appropriate edge admission policy, not arbitrary client-supplied forwarding headers. Keep edge connection/body/query limits and per-client rate controls as well.
- Paid rendering retains the separate durable limits: one launch per account and two per service concurrently, at least 60 seconds between launches per account, single-use 3-minute approvals, no automatic inference retries and no daily call/line quota. Ledger failure fails closed; crash reservations require operator reconciliation before another launch. These are service safety limits, not Chutes provider quotas or a dollar spending cap.
- Expiry/restart discards local credentials, not the user's provider-side application authorization. Explicit disconnect attempts token revocation, not removal of the entire application grant. Users can remove the app in Chutes account settings. In-memory Python strings cannot be guaranteed securely zeroized.

## Logging and deployment boundary

**Disable access logging at every layer before enabling OAuth.** Uvicorn access logs, reverse-proxy access logs, CDN request logs, APM spans, request/error body capture, browser analytics and debug middleware must not record callback queries, tokens, cookies, headers or client secrets. Query strings include an authorization code even on failed callbacks. This module never logs provider payloads, codes or tokens, and returns only generic failures; it cannot sanitize an outer proxy/logger that recorded the request first. Never enable HTTP wire debugging, capture authentication network traces, or use production credentials in tests. No service worker/browser caching of auth/studio responses. Keep core dumps, process inspection and application debug access restricted.

Illustrative factory launch (only after separately approved provisioning and review):

```text
uvicorn app.chutes_studio:create_app --factory --workers 1 --no-access-log --host 127.0.0.1
```

The lower-level protocol-only factory is `app.chutes_oauth:create_app`; it is not the integrated studio entry point. No production service launch, account registration, live OAuth, inference, revocation or deployment was performed during implementation.

## Official protocol evidence

Public documentation rechecked on 25 December 2026 (public GET only, no account, token or inference calls):

- [OAuth overview](https://chutes.ai/docs/sign-in-with-chutes/overview/) and its [Markdown](https://chutes.ai/docs-text/sign-in-with-chutes/overview.md): exact callbacks, confidential-client secret with PKCE, S256, form-encoded exchange, userinfo, opaque access token and no JWT ID token; refresh uses client credentials and rotates the refresh token, with serialized refresh and atomic replacement. No `offline_access` scope is documented as required, so none is added.
- [Scopes](https://chutes.ai/agents/oauth/scopes/): `openid profile chutes:invoke` for identity plus invocation; per-model `chutes:invoke:{chute_id}` strings are not accepted. No balance, usage, billing, account-write or admin scopes requested.
- [Discovery](https://api.chutes.ai/.well-known/openid-configuration): authorization `https://api.chutes.ai/idp/authorize`, token `/idp/token`, userinfo `/idp/userinfo`, revocation `/idp/token/revoke`. URLs are fixed in the implementation, not taken from requests or dynamic discovery. Discovery advertises plain PKCE, but the official guide explicitly requires S256; only S256 is used.
- [Identity Provider API](https://chutes.ai/docs/api-reference/identity-provider/), [Markdown](https://chutes.ai/docs-text/api-reference/identity-provider.md): revocation is POST form `token`, optional `token_type_hint` (`access_token` or `refresh_token`), no client credentials declared for revocation. Userinfo provides stable `sub`, username, created_at, not email/balance/roles.
- [Public AudioDojo metadata](https://api.chutes.ai/chutes/d6c66e0a-3e04-595b-825c-f3a65e50b2c7): slug `vonkaiser-audiodojo`, public POST path `/tts/qwen3custom`, `current_estimated_price.usd.second=0.000625`, `hour=2.25`, matching the explicitly dated 24 December UI estimate. Compute time and final charge are unknown; this is not pricing per audio second and is not an invoice. No paid request was sent to verify availability/quality.

Public-doc retrieval receipts are retained outside the repository in tool output logs. Tests use synthetic provider replies only:

```text
$TMPDIR/av24env/bin/python -m pytest tests/test_chutes_oauth.py -q -p no:cacheprovider
# Integrated protocol, safety and actual Chromium fixtures:
$TMPDIR/av24env/bin/python -m pytest tests/test_chutes_oauth_shared.py tests/test_chutes_oauth_browser.py tests/test_chutes_studio.py tests/test_chutes_studio_browser.py tests/test_homepage.py -q -p no:cacheprovider
```

Offline tests cover login→callback→verified identity→CSRF-protected studio POST→disconnect, PKCE binding, session rotation, cookie flags, hostile/missing/duplicate state and replay, expiry/capacity, malformed token/scope responses, userinfo rejection, revocation failure, 3-hour absolute expiry, short-token preflight and rotated refresh, concurrent single-flight refresh, disconnect-versus-refresh race, refresh failure/subject mismatch/latency and minimum-lifetime rejection, exact host/origin, CSP/no-store, sanitized public responses and fixed-host bounded transport. A subprocess audit verifies no `.env` read or core-app import during factory creation. Chromium uses fresh isolated contexts and a disposable loopback HTTPS adapter to actual ASGI routes (native 303 redirects and separate Set-Cookie headers), synthetic provider consent/token replies and synthetic download bytes. The browser test replaces only the authorization URL with a local consent fixture and blocks external hosts; official URLs are separately checked by protocol tests and primary-source retrieval. It exercises RU/EN homepage navigation, browser-enforced Secure/HttpOnly cookies, outsider rejection, keyboard preview/approval, no automatic render, expired-session recovery and both confirmed/unconfirmed disconnect. It does not generate audio. A real provider sign-in and the production proxy/privacy boundary require separately authorized application provisioning/deployment; they are not established by offline checks.
