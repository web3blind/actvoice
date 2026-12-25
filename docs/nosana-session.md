# User-local Nosana session (not a hosted feature)

This opt-in CLI rents **one credit-paid job for one approved project snapshot**,
uses the qualified immutable worker, renders locally, and attempts the canonical
credit-manager stop even if readiness, bootstrap or rendering fails. It never
renews, extends, replaces a job, retries create, or silently falls back to another
speech provider. Nothing is enabled in the ActVoice website, API, MCP tools,
server environment, queue or operator demo. The operator demonstration remains a
separate, off-by-default route; these scripts do not configure it.

**Live diagnostic result:** The same-image supervisor and authenticated SDK logs confirmed local CUDA and HTTP readiness. A real public port returned aggregate `OFFLINE` and per-port `UNKNOWN` while its `/healthz` returned 200. For this case the controller verifies the single URL against the job-derived public address and definition before probing, and still requires model metadata and encrypted bootstrap. The corrected readiness and render functions produced a verified four-line mix within that lease. The original controller was interrupted for cleanup, not a fully unattended run. This does not identify the cause of an earlier persistent 503. Existing worker qualification is documented
in [GPU qualification](nosana-gpu-qualification.md).

## Local boundary and prerequisites

Run this on the user's own trusted Linux workstation, from an ActVoice checkout
with its existing Python dependencies and Node.js available. This is a local
operator CLI, **not an MCP command**. Do not execute it through a remote agent's
terminal tool while handling real credentials. The process cannot attest that the
machine is the user's workstation; keeping the execution venue local is an
operational requirement.

- Obtain/retain the user's own Nosana API key through Nosana's normal account UI.
  Required scopes: `credits:read`, `jobs:read`, `jobs:write`. `wallet:sign` is not
  requested by this controller. `jobs:write` is broad enough to spend account
  credits outside this script; this is not a provider-enforced restricted key.
- Store the key in an owned, single-link **0600 file outside the repository**.
  Never paste its bytes into chat, MCP arguments, project JSON, a public job,
  remote ActVoice, logs or shell arguments. CLI arguments contain a path only.
  No cookie extraction, wallet onboarding, automatic top-up, free-credit claim,
  support request or account creation is included.
- Export one approved project's JSON through your existing authorized workflow.
  Put that export outside the repository with mode0600. The CLI copies/normalizes
  it into private session state; it never opens the checkout's `data/`, SQLite,
  remote ActVoice project store or root application. Every used character must
  explicitly select `nosana`, stock `Ryan` or `Vivian`; only `ru`/`en`, neutral
  prosody, 1–100 lines and the existing per-line worker bounds are accepted.
- A fresh session directory is created0700 by `nosana_access.mjs`. It contains
  local RSA bootstrap keys, `service-token`0600 after bootstrap, project snapshot,
  public definition, journal and render artifacts. Never upload that directory.
  Symlink paths, insecure files, hardlinked key files and reused state are rejected.
- Publication can now be performed by the separate, explicitly approved `publish`
  command below. Replace `--pinata-key-file PATH` with `--nosana-kit-default`
  for the official rate-limited community route. It checks the fixed SDK source
  against a pinned digest without executing it or storing the credential. There
  is no automatic switch or resubmission. Otherwise use your own Pinata JWT with
  permission for `pinning/pinJSONToIPFS` and sufficient public-IPFS pin quota.
  The user's Pinata account/plan must support this documented endpoint; any Pinata
  charges/terms are separate from the Nosana GPU quote. Obtain it through your own
  Pinata account UI and store it in a separate owned, single-link **0600 file
  outside the repository**. No account creation, subscription, purchase or quota
  change is automated. A Nosana API key with `jobs:write` is **not** a Pinata key.
  No wallet or `wallet:sign` permission is needed for this public pin route.
- Publication uses the documented Pinata endpoint also named in the Nosana SDK:
  one HTTPS `POST https://api.pinata.cloud/pinning/pinJSONToIPFS` with
  `{"pinataContent": <allowlisted job object>}` as required by Pinata's current
  OpenAPI, `Authorization: Bearer` from the chosen source, then an
  unauthenticated GET at the fixed Nosana gateway. The CID resolves to the job
  object itself, not the request wrapper. No SDK installation, ambient environment credentials, browser cookie,
  bundled credential, provider lifecycle key or alternative host is used.
  Network access to both fixed HTTPS origins is required. The account's actual
  authorization/quota and gateway availability remain **unverified until a later
  approved live pin/readback**; offline tests do not establish them.
- Alternatively, publish only `definition.json` through an existing trusted route
  and supply its CID to `launch --cid`. Never publish `project.json`, private keys,
  session journal or token. The public kit route is quota-limited; never use
  credentials scraped from the dashboard or supplied by another user.

## Commands

The commands below are instructions for a later explicitly authorized local
session, not evidence that a lease was launched. Replace paths and placeholders;
no key bytes appear in these commands.

```sh
python scripts/nosana_session.py markets

python scripts/nosana_session.py prepare \
  --state /absolute/private/new-session \
  --project-file /absolute/private/approved-project.json \
  --market '<selected-credit-eligible-market-address>' \
  --seconds 3600 --max-usd 0.60

python scripts/nosana_session.py quote --state /absolute/private/new-session
```

`prepare` does not use a provider key, contact the provider or rent anything. It
validates the project and generates the existing local bootstrap. Duration must
be3600–14400seconds: the actual credit API schema requires **at least3600**, even
though prose examples still show600. Reserve the entire quoted duration; early
stop is not a refund promise. `markets` and `quote` are public reads, not a
reservation. The quote includes the declared network fee, rejects unknown prices,
requires an indexer snapshot no older than300seconds and at least one queued node.
No queued GPU means stop, not an unattended waiting rental. Availability can still
change between quote and admission; no GPU/hour commitment is promised.

After review, explicitly approve publication **separately from rental**:

```sh
python scripts/nosana_session.py publish \
  --state /absolute/private/new-session \
  --pinata-key-file /absolute/private/owned-pinata.key \
  --confirm '<exact-publication_confirmation-from-prepare-or-status>'
```

`prepare` (or `status` before publication) reports the exact nonsecret
`PUBLISH-<attempt>-SHA256-<definition-hash>` approval string. Publication rechecks
that hash, the strict entire-definition allowlist, and the local bootstrap's RSA
SPKI public-key fingerprint and attempt. Only the immutable image, GPU flag,
port8000, RSA **public** key and random attempt identifier may be published. Extra
commands, files, scripts, private data, environment entries or operations are
rejected before any network request. Each newly prepared session still generates
its own fresh RSA keypair and attempt; publication never generates/reuses keys or
reads the private key, project snapshot or service token.

The publication latch is durably saved **before its single POST**. A failed,
redirected, rate-limited, interrupted or ambiguous pin is never retried, even on a
new invocation. If a valid CID was returned, it is saved before the gateway GET;
only exact parsed-JSON readback marks publication `verified`. Readback is through
the fixed HTTPS gateway, not an independent cryptographic CID verifier. A timeout,
403 or differing object remains unresolved; no fallback gateway is tried. For a
known saved CID you can explicitly repeat **only the read** without credentials:

```sh
python scripts/nosana_session.py status --state /absolute/private/new-session
python scripts/nosana_session.py publication-readback --state /absolute/private/new-session
```

If no CID was saved, recover the exact pin in your own Pinata UI; do not republish
or clear the latch. A crash between POST and CID persistence can leave a public
pin with unknown local identity. These commands do not unpin or claim to erase
public IPFS content. A recovered CID can use the existing manual `launch --cid`
path after exact gateway readback, but cannot authorize another publication.

The fixed worker image is:

```text
ghcr.io/web3blind/actvoice-nosana@sha256:85092edf7cbf1827df4676f2dc7e8b0e3e53c2a2e486ce075fdb4b46ece72265
```

After reviewing the quoted full reservation and chosen cap, make one explicit
launch confirmation. `prepare` prints the exact nonsecret confirmation string;
it binds this session's random attempt and USD cap. Do not invent/reuse a string
from another session.

```sh
python scripts/nosana_session.py launch \
  --state /absolute/private/new-session \
  --key-file /absolute/private/nosana.key \
  --cid '<published-definition-CID>' \
  --confirm '<exact-confirmation-from-prepare>'
```

After a verified `publish`, omit `--cid` to use the saved session CID; the
controller still reads it back again immediately before rental. The explicit
`--cid` option remains for an independently published definition; if this session
already saved a publication CID, a different override is rejected.

The controller first checks local renderer imports and ffmpeg/ffprobe availability,
checks project/definition hashes, fetches the CID back through the
fixed Nosana IPFS gateway and compares parsed definitions, re-quotes at admission,
requires no existing account reservation, records raw credit balance and explicit
`total_usd` spending baseline, then durably consumes the create latch **before**
its sole `POST /jobs/list`. It sends the saved `Idempotency-Key` but does not
exercise the provider's retry/fresh-key mechanisms. A crash or rejected/ambiguous
POST cannot authorize another create on this state.

Readiness checks the exact job CID/market and node's exact running definition,
then reads the authenticated node endpoint mapping. Only the `tts` operation's
port8000, HTTPS Nosana ingress origin is allowed. It checks worker readiness and
pinned model metadata and delegates encrypted-token recovery to the existing
`nosana_access.mjs fetch`. Public readiness reads may poll pending states for at
most600seconds; there are **no paid inference retries**. Unknown schemas or auth
failures stop the path. API key headers go only to the fixed credit-manager origin;
redirects, ambient proxies and netrc credentials are disabled.

The child invokes `NosanaHTTPProvider -> OptionalNosanaProvider -> RenderService`
on the local snapshot, with a raising no-fallback provider, explicit private
artifact root and **no default ProjectStore/SQLite initialization**. A sanitized
child environment contains no inherited keys/server settings. One child-only
`render-started` latch prevents re-execution. Existing renderer SFX behavior is
unchanged; speech/provenance checks require actual `nosana` and no fallback. A
wall deadline of at most1800seconds, or the remaining lease less60seconds, kills
the owned child process group, including ffmpeg. Results stay under
`STATE/render/PROJECT_ID/build/`; `render-receipt.json` lists local artifact paths.
There is no upload/import back to hosted ActVoice.

## Opt-in bounded startup diagnostics

Add `--diagnostic` to **prepare** for a fresh explicitly approved session. It
keeps the identical pinned image, bootstrap public fields, GPU and port 8000.
Do not edit an already prepared/published definition or reuse a consumed session.
Publication/launch approvals, caps and canonical teardown remain unchanged.
`launch` still renders the selected project after readiness; diagnostics is not a
no-inference rental command. No deployment or inference is needed to test it offline.

The public definition contains only the fixed `scripts/nosana_diagnostic.py`
source in `cmd: ["-u", "-c", SOURCE, SECONDS]`, with `entrypoint: ["python"]`.
The allowlist compares these exact bytes and lifetime: arbitrary commands,
wrappers, mounts, extra environment fields and source changes are rejected.
Changing the local supervisor after preparation requires a new preparation.
No worker or image modifications, downloads or shell interpolation occur.

The supervisor emits single constant lines `ACTVOICE_DIAG=<stage>` only:
`boot`, `cuda_ok`, `cuda_failed`, `worker_start`, `local_not_ready`,
`local_ready`, `worker_exit`, `timeout`. CUDA admission has a 30-second limit
and checks CUDA availability, BF16 support and a tiny BF16 tensor operation
(no model/inference). On success it starts the original
`python -m app.nosana_entrypoint`, polls only loopback `/healthz` every five
seconds, and suppresses both children’s raw stdout/stderr. Readiness requires
HTTP 200 plus `ready: true`, `provider: nosana`; the controller separately
verifies full model provenance. No response text, environment, GPU identifiers
or exceptions are logged. `local_not_ready` is emitted once, not every poll.
The worker may not bind its listener until model startup/warmup finishes.
No `boot` means no evidence the container interpreter started; provisioning and
image pulls can already count as `running`. `local_ready` with public HTML 503
points beyond local startup, not proof of working ingress.

Startup is limited to 600 seconds including CUDA admission; after readiness the
worker continues within the prepared 3600–14400-second lifetime. Timeout and
SIGINT/SIGTERM clean up the owned process group (TERM, at most three seconds,
then KILL and bounded reap), including the engine process. This does **not**
settle credits: the controller must still perform canonical stop/reconciliation.

Compatibility was checked read-only against node 1.1.122 revision
`bd70571af7d1835b9c2eedaae2089d5f61875aa0`: Docker maps `cmd`/`entrypoint`
to `Cmd`/`Entrypoint`; Podman maps them to `command`/`entrypoint`. The pinned
node declares kit/types 3.2.4 compatibility. GHCR published config for the exact
image digest confirms `Entrypoint=["python","-m","app.nosana_entrypoint"]`,
working directory `/opt/actvoice`, UID `10001:10001`, exposed port `8000/tcp`,
and source revision `11ba214caec8cf13f10b2f84d51ecf29f66f64ac`.
No image layers were downloaded and no live GPU execution was performed.

## Stop, uncertain outcomes and reconciliation

On success **and every known-job failure**, including Ctrl-C/SIGTERM, the parent
attempts `POST /jobs/{address}/stop` through credit manager. Native/container stop
alone does not settle credits. It then reads the exact job back and requires:

1. terminal indexer state2;
2. node ingress `OFFLINE`;
3. node `tts` operation `finished`, `failed` or `stopped` (not `stopping`);
4. zero account reservation;
5. explicit account `total_usd` spending delta within the approved cap.

`accounting_pending` means teardown was verified but no positive spending delta is available. `stopped_billing_unverified` means a positive account-wide delta was seen, **not** an invoice for this job. `account_delta_over_cap` also requires manual investigation. All three support subsequent read-only reconciliation. Check the provider ledger separately.

The controller makes one bounded reconciliation readback. Provider settlement
can lag for minutes, and node read-proxy availability may differ by account or
job lifecycle. A404/502, unknown operation state, nonzero reserve or incomplete
stop **remains unresolved**, not a fabricated success. No new job is permitted
on that session. Inspect the safe local status:

```sh
python scripts/nosana_session.py status --state /absolute/private/new-session
python scripts/nosana_session.py reconcile \
  --state /absolute/private/new-session --key-file /absolute/private/nosana.key
```

If a canonical stop was acknowledged, `reconcile` performs reads only. If that
stop failed/was uncertain, it explicitly attempts the same-key canonical stop;
`--stop-again` requests this even after acknowledgment. Neither path rents,
extends, retries inference or clears the create latch. Provider idempotency is
not a guarantee that every failure has been accounted for.

If create was ambiguous and **no job address is known**, the journal stays
`launch_uncertain`. Recover that exact attempt in the provider UI/indexer using
its CID, time and saved idempotency key; do not make a new rental or guess a job.
An exact recovered address can be supplied with `reconcile --recovered-job ADDRESS`;
its authoritative market and CID must match before it is persisted/stopped. A
provider accounting anomaly or missing job must be resolved manually, not by
editing the local journal or assuming a refund. Keep the local key until teardown
and accounting are independently verified; key revocation/removal is left to the
user, never performed against pre-existing credentials by these scripts.

## Residual boundaries (do not describe these as guarantees)

- The current `POST /jobs/list` schema has **no atomic max-USD field**. The cap is
  a fail-closed local quotation/admission check, fixed maximum duration and
  post-settlement detection—not an inviolable provider spending limit. A provider
  price race or overcharge can occur before the response; over-cap admission is
  stopped before inference. Use separately restricted provider funding if a truly
  hard financial ceiling is required. The script does not add funds.
- Balance schema comments say cents, but prior observed account units disagreed.
  Balances are stored raw; no guessed conversion or balance-derived dollar promise
  is made. Reservation zero is unit-independent. `costUSD` and spending
  `results[].total_usd` are used for explicit USD values.
- Spending delta is **account-level**, not a per-job invoice or proof of a refund.
  Do not use the same account concurrently elsewhere during a session. The local
  lock protects one state directory, not every machine/account/session. Cross-check
  the exact job's provider billing UI; other charges, ledger corrections and delayed
  reports can invalidate attribution. A closed local check is not independent
  accounting certification.
- SIGKILL, power loss, lost network and provider stop failures defeat automatic
  cleanup. Provider timeout is the remaining backstop; keep the journal and
  reconcile manually. No daemon, scheduler, unattended renewal or recovery rental
  is installed. Local deadlines cannot guarantee immediate remote cancellation.
- Node APIs/SDK docs may lead deployed services. If account proxy routes or final
  node status are unavailable, this version deliberately cannot mark closure;
  use the provider's authorized UI/native SDK to verify, without guessing success.
- Bootstrap is token transport, **not TEE/attestation**. The GPU operator sees
  speech prompts and worker bearer. API key never enters the GPU container.
  Local text/audio/project copies remain sensitive. An owned workstation process,
  compromised same-user account or malicious GPU host is outside this boundary.
- Partial local artifacts are retained after failure. No automatic retry, fallback,
  resume, cleanup of user exports, publication or server-wide provider enablement
  is implied. Free Edge/RHVoice paths remain unchanged in the main application.

## Official source contract

Retrieved24December2026 from official `nosana-ci/nosana-kit` commit
[`1d0957a4fea5e5f51416c870b71effe7738cbe71`](https://github.com/nosana-ci/nosana-kit/tree/1d0957a4fea5e5f51416c870b71effe7738cbe71):

- [Jobs endpoints, idempotency, node reads](https://github.com/nosana-ci/nosana-kit/blob/1d0957a4fea5e5f51416c870b71effe7738cbe71/docs/api/jobs.md).
- [Actual credit-manager schema](https://github.com/nosana-ci/nosana-kit/blob/1d0957a4fea5e5f51416c870b71effe7738cbe71/packages/api/src/client/client-manager/schema.ts): `/jobs/list`,3600second minimum, `costUSD`, canonical stop/outcomes, balances and explicit spending USD.
- [Market client source](https://github.com/nosana-ci/nosana-kit/blob/1d0957a4fea5e5f51416c870b71effe7738cbe71/packages/api/src/routes/markets/index.ts), [job client source](https://github.com/nosana-ci/nosana-kit/blob/1d0957a4fea5e5f51416c870b71effe7738cbe71/packages/api/src/routes/jobs/index.ts), [scopes](https://github.com/nosana-ci/nosana-kit/blob/1d0957a4fea5e5f51416c870b71effe7738cbe71/docs/api/scopes.md).
- [IPFS pin implementation](https://github.com/nosana-ci/nosana-kit/blob/1d0957a4fea5e5f51416c870b71effe7738cbe71/packages/ipfs/src/actions/pin.ts), [configuration overrides](https://github.com/nosana-ci/nosana-kit/blob/1d0957a4fea5e5f51416c870b71effe7738cbe71/packages/ipfs/src/index.ts), [HTTP transport](https://github.com/nosana-ci/nosana-kit/blob/1d0957a4fea5e5f51416c870b71effe7738cbe71/packages/ipfs/src/utils/createIPFSFetchClient.ts) and [defaults](https://github.com/nosana-ci/nosana-kit/blob/1d0957a4fea5e5f51416c870b71effe7738cbe71/packages/ipfs/src/defaults/index.ts). The SDK's `jwt` override is the own-account credential route. Unlike the SDK transport, this controller deliberately sends no Pinata bearer on gateway GET.
- Pinata's current [Pin JSON OpenAPI](https://docs.pinata.cloud/api-reference/endpoint/ipfs/pin-json-to-ipfs) requires `pinataContent`, and its [API-key documentation](https://docs.pinata.cloud/account-management/api-keys) supports endpoint-scoped, limited-use user-owned JWTs. Both were retrieved24December2026 without authentication. **Source discrepancy:** the pinned Nosana kit implementation serializes its input directly, without the wrapper required by Pinata's current schema. This controller follows the endpoint owner's documented wrapper, then verifies that the resolved content is exactly the job definition; it does not depend on undocumented raw-object compatibility.
- The pinned SDK explicitly designates its default as public for community use. Its one-shot publication and exact gateway readback were verified on 24 December 2026. Neither action establishes GPU readiness. The endpoints API returned HTTP 400 for two public jobs, including after 90 seconds of waiting. On that response the controller now revalidates the public job and derives the public hostname per [Nosana kit](https://github.com/nosana-ci/nosana-kit/blob/1d0957a4fea5e5f51416c870b71effe7738cbe71/packages/endpoints/src/index.ts). Worker readiness, model and encrypted bootstrap checks still apply. The corrected route needs a live rendering test. No extra rental is attempted automatically.
- Public host-manager `/markets/` reads supplied actual `client`, `usd_reward_per_hour`, `network_fee_percentage`; public indexer `/markets/{address}` supplied `nodesInQueue`, `updatedAt`. A market list with `nodes:[]` is not evidence of availability.
- [Official node TaskManager status values](https://github.com/nosana-ci/nosana-node/blob/3f07617a7c64820202cf55adbc69625bc4390d72/src/NodeManager/node/task/TaskManager.ts) and [status serialization](https://github.com/nosana-ci/nosana-node/blob/3f07617a7c64820202cf55adbc69625bc4390d72/src/NodeManager/node/task/operations/getOperationsInfos.ts): operation status `finished` differs from flow status `success`.

### Diagnosing startup

The operation clock includes provisioning. Compare the indexed operation start with Docker `StartedAt` and `FinishedAt` before attributing elapsed time to warmup. The [deployed node release](https://registry.npmjs.org/@nosana/node/1.1.122) uses the operation index, port and flow ID for public routing; the private endpoint lookup can return 400. Neither a running operation nor a derived URL means the model is ready.

The local session journal records `health_failures` counters, never error bodies. `503_html` suggests an upstream page, `503_worker_not_ready` matches the worker's negative health response, and `503_unknown` is inconclusive. These signals do not authenticate the responder. Compare with container startup and proxy registration logs from the same live job before changing routing, container commands or timeouts. Never infer the cause from a post-stop probe.

Offline contracts use synthetic provider replies and project state only. They
cover create latching, explicit caps, no availability, failure/interrupt cleanup,
ambiguous create, canonical stop/readback, pending reservations, privacy, filesystem
permissions, readiness and process-tree deadline behavior. These are not new GPU,
CUDA, speech quality, billing or provider-account interoperability evidence.
