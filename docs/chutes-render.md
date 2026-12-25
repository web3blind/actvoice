# Isolated Chutes scene rendering

This opt-in adapter is not wired to REST, MCP, the render queue, or the default
provider chain. It does not change application configuration or the provider enum.
The caller must enforce OAuth, CSRF, a **single-use approval for the exact script
and language**, OAuth lifetime for the full render budget and concurrency gates
**before** calling it. Approval covers up to one billable request per line (64 max).

## Exact Python contract

```python
from app.chutes_render import ChutesRenderError, PartialRenderError, parse_script, preflight, render_budget, render_script

parse_script(text: str) -> list[tuple[str, str]]
render_script(text: str, language: str, token: str) -> bytes  # MP3
```

- A script is 1–64 LF-separated lines, each exactly `Ryan: text` or
  `Vivian: text`. Speaker names are case-sensitive. One terminal LF is allowed;
  blank lines, CR/CRLF, tabs, leading/trailing speech whitespace and empty speech
  are rejected.
- Each **entire source line, including speaker and separator**, is at most 240
  Unicode code points. Total spoken text (excluding labels) is at most 12000 code
  points. Text is preserved, not translated or normalized.
- Unicode control/format/surrogate/private/unassigned characters and Unicode line
  separators are rejected. Only LF is permitted as a control character.
- `language` is exactly `ru` or `en`, sent as `Russian` or `English`.
- `token` is an explicit 1–4096-character ASCII bearer token matching
  `[A-Za-z0-9._~+/-]+=*`; no environment, config, account or credential lookup.
- Invalid caller input raises `ValueError`. Provider/processing failures raise
  `ChutesRenderError` with a sanitized message, never a provider body, submitted
  text or token. Callers must not log function arguments or exception-frame locals.
- Success returns MP3 bytes, not a path, URL, job id or durable artifact. A later provider failure can return a completed prefix through
  `PartialRenderError` (see below). **Never automatically retry** an uncertain failure;
  an earlier line may already have incurred a charge.

## Pinned provider contract

Public source inspected (metadata GET only, no inference):
<https://chutes.ai/models/d6c66e0a-3e04-595b-825c-f3a65e50b2c7/openapi.json>.
The implementation does not fetch metadata at runtime.

Exactly one fixed destination is allowed:

```text
POST https://vonkaiser-audiodojo.chutes.ai/tts/qwen3custom
Authorization: Bearer <explicit token>
Content-Type: application/json
Accept: audio/wav
Accept-Encoding: identity

{"text": "<approved line>", "speaker": "Ryan or Vivian",
 "language": "Russian or English", "instruct": null}
```

The published Qwen3-CustomVoice contract specifies these field names, preset
speakers, language names and binary `audio/wav` output. There is no reference
audio, cloning, free-form delivery instruction or user-selected URL. There are
no redirects (including same-origin redirects), HTTP proxy/environment proxy,
cookie jar, netrc lookup, HTTP retries, alternate endpoint or TTS fallback.
Only HTTP 200 with `audio/wav` and identity encoding is accepted. Non-200 bodies
are not read. No remote diagnostics or additional outbound requests are made.

## Isolation and limits

`render_script` builds **one new project containing one approved scene**. It does
not accept project IDs, load existing projects, read application data, or mutate
an approved source project. Rendering an existing project requires the caller to
extract and approve an eligible script first; this module never reads its store.

It invokes the existing `RenderService.render_final_mix` and `ProjectStore` with
both the project root and SQLite database explicitly set inside a fresh private
`TemporaryDirectory`. All intermediate WAVs, manifests, the database and final
files are removed on success/failure. Only complete or partial MP3 bytes leave that directory.
The standard mixer, measured timing, scene concatenation and MP3 encoder are
reused. The adapter overrides only provider, sound and subprocess seams:

- Ryan/Vivian are synthesized in source order; validated source WAVs are conformed
  to 24 kHz mono before concatenation so mixed provider sample rates preserve
  measured line timing. No parallel paid requests, caching, fallback, synthesized
  sound effects, music, or external ambience lookup.
- A zero-valued silence bed satisfies the core renderer's required ambience input;
  dialogue has no added inter-line pauses. Manifests mark `chutes`, actual preset
  voice, no fallback, and `silence` ambience. No unverified revision is claimed.
- WAV input: at most 6,000,000 bytes per response; complete RIFF/WAVE PCM16 mono,
  8–48 kHz, exactly one 16-byte `fmt ` and one `data` chunk, no ancillary chunks or
  trailing/truncated content, consistent rates/alignment, positive duration up to
  60 seconds per line and at most 1800 seconds total. Stricter than arbitrary WAV:
  a provider format change fails closed, not through permissive decoding.
- HTTP connection/read timeouts are at most 40 seconds. An overall monotonic
  budget of `max(180, 45 * line_count + 120)` seconds (180–3000 seconds) is checked before
  each request/read/command and before return. The final 120 seconds are reserved
  for local finalization and unavailable to provider requests.
  Subprocess timeout is at most 20 seconds or the remaining budget. These are
  cooperative/IO limits, **not an OS-level hard wall deadline**: DNS resolution and
  a slow-dripped HTTP header can exceed them inside the standard library. If a
  strict wall deadline is required, the caller must supervise a dedicated worker
  process and terminate that worker on expiry; do not retry its uncertain request.
- Only local `ffmpeg`/`ffprobe` found before the first billable request are run,
  without a shell or stdin, with one encoder/filter thread and discarded stderr.
  There are no installs, dependency changes or environment mutations.
- Measured audio duration must be finite, positive and at most 1801 seconds
  (one-second MP3 encoding allowance). MP3 is read from the exact internal final
  path, capped at 30,000,000 bytes, and must have an ID3 or MPEG frame signature.

`ffmpeg` and `ffprobe`, plus the existing application dependencies, are required.
No live inference, speech completeness, pronunciation, intelligibility, latency,
provider cost or Russian quality has been qualified. A valid WAV is not evidence
that the provider spoke every approved word.

## Offline verification

`tests/test_chutes_render.py` uses only zero-valued PCM WAV fixtures and a fake
HTTPS connection. Real socket connect/DNS calls are forbidden. The integration
check exercises the actual RenderService, temporary SQLite store and installed
ffmpeg/ffprobe with those silent fixtures; it never synthesizes speech or sound,
uses accounts, accesses application data, or calls inference. Tests cover exact
payloads, validation boundaries, redirect/error/retry rejection, response limits,
malformed WAVs, deadlines, measured timing, sanitized failures, provenance and
successful/failed cleanup. Run in a minimal scratch copy with a single pytest
worker using `$TMPDIR/av24env/bin/python -m pytest` and keep receipts in scratch.

## Studio admission and ledger

`preflight(text, language) -> int` parses the entire script, checks installed
ffmpeg/ffprobe and at least 2 GB free on the temporary filesystem, and returns
`render_budget(line_count) = max(180, 45 * line_count + 120)` seconds. Disk headroom is a
check, not a reservation. The studio preflights preview and again before spending,
then awaits `oauth.ensure_access(request, minimum_seconds=budget)` **before**
consuming approval or recording an attempt. Returned subject must still match.
Refresh failure starts no inference. MCP `prepare_scene` is an unpaid handoff;
it returns the Chutes `requests` count and tariff, never a render authorization.

Approval expires after 180 seconds, is exact-text/language, subject- and CSRF-session
bound, and can be consumed only once. Replacement previews replace the previous
approval. At most 128 pending approvals/scripts are held in memory. JSON bodies
are capped at 100000 bytes. Source scripts are capped at 15424 code points;
HTML permits 30848 UTF-16 code units to avoid rejecting valid supplementary
Unicode characters before server validation.

There is **no 3-scene/day quota, no 12-line/day quota and no global daily cap**.
The resource limits are **one active render per subject, two across the ledger**,
and at least 60 seconds between admitted starts for the same subject. A SQLite
`BEGIN IMMEDIATE` transaction reserves the slot and records the admitted attempt;
different Allowance instances sharing the ledger cannot independently exceed it.
The opt-in service remains **single-ASGI-worker**, because OAuth/approval state is
process-local. Shared ledger locking is not a multi-worker deployment promise.

The 24-hour rolling usage table records hashed subject, admitted time and approved
line count: **attempts, not completed calls or USD invoices**. Active reservations
store hashed subject and an unrelated random reservation id, not approval nonces.
Scripts, sessions, tokens and audio never enter this ledger. Only the owning
instance releases its reservation. Unknown reservations after a process crash do
**not** expire automatically: an operator must verify the old worker is stopped
and reconcile Chutes usage before clearing orphaned reservations in the private
ledger. Automatic expiry could overlap an uncertain paid request. A missing/broken
ledger fails closed. Neither attempts nor consumed approvals are rolled back after
an uncertain outcome.

## USD estimate, not invoice

Public metadata GET on 2026-12-24 (no inference or account access):
<https://api.chutes.ai/chutes/d6c66e0a-3e04-595b-825c-f3a65e50b2c7>
reported `current_estimated_price.usd.second = 0.000625` and `.hour = 2.25`.
The studio displays this dated **estimated compute tariff**, request count and
model tariff link before explicit payment confirmation. It is not a USD spending
cap, an invoice or a price per second of audio. The tariff may change. Compute
consumption and final price are unknown beforehand; `tariff.total_usd` is `null`,
not a fabricated scene quote. No runtime billing/price request is made.

Preview returns `calls`, `budget_seconds`, `tariff`, exact `text`, `language` and
one-use `nonce`. Chutes `prepare_scene` returns `requests` and the same tariff.
The tariff includes `kind: estimate`, `as_of`, `usd_per_compute_second`,
`usd_per_compute_hour`, `total_usd: null`, `model_url`, and
`usage_url: https://chutes.ai/account/usage/`. The UI links to Chutes usage for checking
actual charges, especially after failures, opening separately without a referrer.

## Partial provider interruption

If a later provider request fails after at least one line was validated and
conformed, only the completed prefix is locally encoded. The renderer raises
`PartialRenderError`, a `ChutesRenderError` subclass, with `audio: bytes` (MP3),
`completed: int`, `total: int` and `authorization_rejected: bool`. No failed or
unattempted speech is reconstructed, and no provider request is repeated.

The studio returns the prefix as HTTP 200 `audio/mpeg`, attachment
`scene-partial.mp3`, with `X-ActVoice-Result: partial`,
`X-ActVoice-Completed-Lines` and `X-ActVoice-Total-Lines`. The UI announces the
interruption and count, focuses the download link and asks the user to check
Chutes usage before another deliberate launch. It does not label partial audio
as a completed scene. No automatic retry/resume occurs.

Partial 401/403 invalidates the session and revokes refresh authorization via the
OAuth module; session-deletion cookies accompany the partial audio. With no
completed audio, 401/403 uses the normal invalidation response. If local prefix
encoding fails too, no artifact is invented; authorization rejection still
invalidates the session. Other failures with no result return HTTP 502 and a
charge-possible warning. Callers must not log audio-bearing exception attributes.

The supervised render survives caller disconnect until processing and authorization
cleanup settle, retaining its concurrency slot. **This is not durable result
retrieval**: closing the page may lose delivery, and no audio is persisted for
later reconnect. Never restart an uncertain render simply because delivery failed.

`tests/test_chutes_studio_browser.py` exercises real headless Chromium keyboard
approval and partial-download UI against the actual FastAPI TestClient with
synthetic identity and silent-result seams. All browser requests are intercepted;
there is no network server, inference, billing or production state. It requires
already-installed Playwright and Chromium (otherwise the optional test skips).
The renderer tests also exercise 64 sequential silent fixtures through the real
mixer/encoder, partial 401/403/429/503/malformed responses and uncertain timeouts.
