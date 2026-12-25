# Independent Nosana monitor

`scripts/nosana_monitor.py` is a separate observer: it never imports the session controller, takes its lock, updates its files, rents, stops, extends, signs, renders, or fetches results. Output is JSON Lines on stdout; the utility writes no state. Start it in another terminal once the controller has persisted the exact job address. It can coexist with a running controller.

## Verified provider contract (important limitation)

Official source inspected at these immutable revisions:

- Node **1.1.122**, `bd70571af7d1835b9c2eedaae2089d5f61875aa0`:
  [WS handler](https://github.com/nosana-ci/nosana-node/blob/bd70571af7d1835b9c2eedaae2089d5f61875aa0/packages/job-runtime/src/api/wsHandler.ts),
  [owner signature validation](https://github.com/nosana-ci/nosana-node/blob/bd70571af7d1835b9c2eedaae2089d5f61875aa0/packages/job-runtime/src/api/middlewares/verifyWSSignatures.ts),
  [log record](https://github.com/nosana-ci/nosana-node/blob/bd70571af7d1835b9c2eedaae2089d5f61875aa0/packages/job-runtime/src/taskManager/types.ts).
- Kit/API **3.2.4**, `1d0957a4fea5e5f51416c870b71effe7738cbe71` (both package manifests checked):
  [native jobLogs implementation](https://github.com/nosana-ci/nosana-kit/blob/1d0957a4fea5e5f51416c870b71effe7738cbe71/packages/api/src/routes/node/actions/nodeSocket/nodeJobLogs.ts),
  [socket handshake](https://github.com/nosana-ci/nosana-kit/blob/1d0957a4fea5e5f51416c870b71effe7738cbe71/packages/api/src/routes/node/actions/nodeSocket/socket.ts),
  [credits API schema](https://github.com/nosana-ci/nosana-kit/blob/1d0957a4fea5e5f51416c870b71effe7738cbe71/packages/api/src/client/client-manager/schema.ts),
  [node/runtime URL rules](https://github.com/nosana-ci/nosana-kit/blob/1d0957a4fea5e5f51416c870b71effe7738cbe71/packages/api/src/client/node/index.ts).

**There is no live container log GET endpoint in this credits API schema.** `/node/ops` returns operation statuses, not logs; `/node/info` is SSE with logs removed. Do not invent `/node/logs`. `/node/results` is not a read-only monitoring substitute: the pinned node handler only serves it at `waiting-for-result` and emits `job-result` as a side effect. This monitor never calls it.

The native supported live log transport is a WebSocket subscription: send `{path:"/flog", header:<signed authorization>, body:{jobAddress:<exact job>, opId:"tts", type:"container", limit:5000}}`. Replies contain `{path:"flog", data:<JSON-encoded TaskLog>}`. Native auth is an owner signature over the job address, checked against on-chain `job.project`; a credits API key is **not** a native node header. The monitor implements that documented wire protocol with `aiohttp`, not an invented REST log API. It probes the exact job sidecar publicly for matching identity, otherwise uses the exact pinned node.

`--api-key-file` supports credits-authenticated **status** GETs only. For live logs, `--authorization-file` must contain an **already authorized, fresh native signed header for this exact job**, supplied by an authorized wallet/SDK workflow. This utility intentionally does not generate signatures, load wallets, or call the credits signing POST service. With no native header, it explicitly reports `unavailable_without_native_job_authorization`; an API key alone does not satisfy live-log acceptance. No live credentials or paid run were used to validate this implementation. Obtaining the real fresh authorization and proving a connected live marker stream remains an integration prerequisite, not a claimed success.

## Usage

Dependencies: Python 3.11+, `requests`; `aiohttp` for native log streaming. The task environment `$TMPDIR/av24env/bin/python` already contained both; no installation or dependency changes were made.

Use existing owner-only 0600 regular files, absolute paths with no symlink components, for the session, API key and native authorization. Never put secrets in command-line values, chat, shell history, repository files, or JSON output. Keys are not read from ambient environment. The session must contain the matching `job`, `cid`, and `market`; supply all identity pins explicitly. Do not select a latest job or auto-follow controller replacements.

```sh
PYTHONDONTWRITEBYTECODE=1 "$TMPDIR/av24env/bin/python" scripts/nosana_monitor.py \
  --session /absolute/private/session/session.json \
  --job EXACT_SESSION_JOB \
  --cid EXACT_PUBLISHED_DEFINITION_CID \
  --market EXACT_MARKET_ADDRESS \
  --project EXACT_ONCHAIN_PROJECT_OWNER \
  --node EXACT_ASSIGNED_NODE_ADDRESS \
  --api-key-file /absolute/private/credits-api-key \
  --authorization-file /absolute/private/fresh-job-native-authorization \
  --seconds 120
```

Omit both credential options for public job identity/state and ingress health only. Omit only the authorization option for credits operation/endpoint statuses without container logs. The key file contains only the key (not `Bearer `); the native authorization file contains exactly the SDK-produced authorization string. `--seconds` is 1–600 (default 30). Public/credits snapshots repeat about every 10 seconds, with a fresh identity check before credentials are sent. Individual network calls have separate bounded timeouts, so a final poll can extend wall-clock duration. There is no reconnect or credential refresh; restart explicitly with fresh authorization if necessary. Exit 2 means rejected input/identity or unavailable transport; errors never include provider bodies or exception details. Observation timeout/stream closure is separately reported and does not prove a healthy worker.

## Output and safety boundaries

- Exact job, CID, market, owner/project and assigned node must match the public indexer before any authenticated traffic. Session job/CID/market must match the explicit pins; mismatches fail closed. No job-list discovery or fallback job.
- Public output includes numeric job state (left uninterpreted), safe whitelisted `tts` operation status, safe endpoint ONLINE/OFFLINE/UNKNOWN, HTTP status, and a health boolean. A running operation does **not** imply ready ingress. `ready` requires HTTP 200 and JSON `provider=nosana, ready=true`.
- The health origin is derived from operation index 0 / exposed port 8000 / pinned job, matching the existing session convention. This is the single-op ActVoice definition, not a generic endpoint resolver.
- Only complete `ACTVOICE_DIAG=<stage>` lines from `tts`, type `container`, path `flog` are emitted. Allowed stages: `boot`, `cuda_ok`, `cuda_failed`, `worker_start`, `local_ready`, `local_not_ready`, `worker_exit`, `timeout`. An optional final LF/CRLF is accepted. Prefixes, suffixes, ANSI escapes, multiline messages, unknown stages and arbitrary log bodies are discarded; no timestamps, log metadata, endpoints, error details or secrets are reflected.
- Replay is bounded to the newest 5000 logs; markers may have aged out. Missing markers do not prove a stage was never reached. No raw log persistence and no synthetic marker reconstruction.
- HTTP redirects are disabled, proxies/ambient auth disabled, reads bounded, and API keys sent only to the fixed client-manager status endpoints. A WebSocket redirect destination is checked before the signed subscription header is sent.
- Native headers may authorize more than observing in the provider's system: protect them as credentials. The utility sends only the `/flog` subscription and never terminal/control messages. No HTTP results, create, stop, extend, signing or accounting endpoints are in its closed request surface.

## Verification

```sh
PYTHONDONTWRITEBYTECODE=1 "$TMPDIR/av24env/bin/python" -m pytest -q -p no:cacheprovider tests/test_nosana_monitor.py
```

32 tests passed, including exact marker whitelist/redaction, every pinned identity field, session mismatch, credential origin routing, prohibited endpoints (including results), private-file permissions/symlinks, fixed-message CLI failure, both sidecar/node native handshake paths with controlled transports, and redirected WebSocket credential rejection. These transport tests exercise the real subscription/parser code, not a real authorized provider connection.

A separate real **unauthenticated GET-only** snapshot of stopped job `CYF6uQ1LpdL4kxNhE6jo1pqwFqwyQt893wgoHhkAEZr8` returned:

```json
{"health_http":503,"identity_verified":true,"job":"CYF6uQ1LpdL4kxNhE6jo1pqwFqwyQt893wgoHhkAEZr8","job_state":2,"ready":false}
```

This confirms current stopped-job identity/ingress observation, not behavior during its earlier running phase. No rental, lifecycle request, live credential access, external write, controller/plan edit or git mutation was performed.
