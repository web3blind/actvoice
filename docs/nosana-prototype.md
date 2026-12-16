# Optional Nosana prototype — bounded GPU-qualified

Actual immutable-image evidence and limitations: [GPU qualification](nosana-gpu-qualification.md).

## Scope and operator opt-in

Existing free Edge→RHVoice behavior is unchanged by default, including factory
return type. No job creation, wallet, payment, lifecycle key, training, cloning or
automatic paid retry is implemented. Public pinned weights download only during
explicit remote runtime image qualification, never application startup. Explicit local/offline/rhvoice modes keep Nosana-assigned speech in local RHVoice,
never Edge or GPU. The optional factory wrapper is selected in default `free` mode;
legacy factory return types remain unchanged. Existing API/MCP voice catalog consumers can
reuse `list_voices` when the optional wrapper is enabled.

Operator-only configuration (never accept endpoints/credentials in client JSON):

- `ACTVOICE_NOSANA_ENABLED=1`
- `ACTVOICE_NOSANA_ENDPOINT`: trusted HTTPS worker base URL, no userinfo, query,
  fragment or redirects. Production factory cannot enable localhost HTTP.
- `ACTVOICE_NOSANA_SERVICE_TOKEN`: service bearer, **not** Nosana API/lifecycle key.

Only characters explicitly selecting `provider: nosana`, `voice: Ryan|Vivian`
use the endpoint. Projects support `ru`/`en`. Neutral rate/pitch/volume 100 only;
unsupported controls fail before network and the optional router honestly falls
back to language-specific Edge, then language-specific RHVoice. Disabled explicit
Nosana lines also use that free chain. Requested and actual provider/voice and
fallback reason remain distinct in the render manifest. No fallback is labeled
Nosana. Test fixture responses are labeled `fixture`.

## Own worker contract (not a native Nosana API)

`create_worker(engine_factory, token=...)` is an application factory, not a
preconfigured public service. Its engine runs in an owned spawned subprocess;
startup warmup precedes readiness. One admitted generation, immediate busy 429,
120s maximum generation deadline, process terminate/kill/join on timeout/failure,
then unhealthy until an explicit operator restart. No dangling generation thread,
CPU fallback or automatic restart/retry. HTTP handling uses an asyncio admission
lock; a bounded helper thread waits on the killable subprocess, not GPU code.

`POST /synthesize`, service bearer, JSON strictly:

```json
{"text":"Пример.","language":"Russian","speaker":"Ryan"}
```

Text 1..1000 Unicode characters, nonblank; language Russian|English, speaker
Ryan|Vivian, body <=16KiB. Additional fields (including reference audio, URL,
path and instruct) are rejected. Text containing a URL is only spoken: no fetching.
200: audio/wav, PCM16 mono 24000Hz, <=8MiB, positive frame count and exact RIFF/frame
length. Invalid/truncated/stereo/wrong-rate/oversized WAV fails before atomic
client output replacement. `X-ActVoice-Provider` is fixture|nosana. This is trusted
service provenance, not cryptographic GPU attestation. `GET /healthz` exposes
ready and actual engine provenance without text, token or model exceptions.
401 auth, 413 body size, 422 schema, 429 busy, 503 failed/unavailable, 504 timeout.
Use trusted TLS ingress, body/header/slow-client deadlines, access-log redaction
and network controls before any deployment; application framing is not a full
internet-facing ingress. Client connect/read deadlines 5/135s, bounded response,
redirect rejection, no environment proxy/netrc, no inference retry. A stalled read
can last its read timeout; this is not a separately cancellable HTTP total timer.

## Qwen runtime: pinned offline image and BF16 CUDA

`QwenCandidateEngine` remains fail-closed without a completion guard (before torch
import). `app.nosana_runtime.engine_factory` now supplies the real offline loader
and instance-scoped guard. See [runtime qualification](nosana-runtime.md) for the
pinned base, full Python hash lock, model/tokenizer content binding, CLI and
application-level encrypted bearer bootstrap. The guard captures raw talker
sequences before upstream slices away EOS; missing/nonterminal EOS, cap stop,
multiple calls, malformed batches and stale completion fail closed. WAV/header
alone is never completion evidence.

Readiness requires CUDA with BF16 support (no FP16 fallback), all model/tokenizer parameters and buffers on CUDA,
Russian/English, Ryan/Vivian and a guarded warmup. No voice cloning, instruction
control, CPU fallback, automatic GPU lifecycle or paid retry. A real downloaded
model image is built on a standard remote CPU runner; that build alone does **not**
prove CUDA. A separate bounded real GPU run now verifies RU/EN rendering,
provenance, sampled device VRAM and request latency; see the linked qualification.
Voice naturalness/accent and production readiness are not certified.

Pinned public snapshots:

- Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice: `85e237c12c027371202489a0ec509ded67b5e4b5`
- Qwen/Qwen3-TTS-Tokenizer-12Hz: `7dd38ad4e9bad454aae9cd937d0cd577604fe229`
- QwenLM/Qwen3-TTS source: `022e286b98fbec7e1e916cb940cdf532cd9f488e`
- qwen-tts 0.1.1, transformers 4.57.3, accelerate 1.12.0, torch/torchaudio 2.6.0;
  transitive versions and hashes are committed in `runtime/requirements.lock`.

## Nosana deployment remains a separate gated operation

Primary references:

- https://learn.nosana.com/deployments/jobs/job-definition/schema.html
- https://learn.nosana.com/deployments/jobs/job-definition/services.html
- https://learn.nosana.com/deployments/jobs/job-definition/huggingface.html
- https://learn.nosana.com/api/create-deployments.html
- https://learn.nosana.com/api/wallet-authentication.html
- https://huggingface.co/Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice
- https://github.com/QwenLM/Qwen3-TTS

Schema excerpts document version 0.1, container job, container/run operations,
image/gpu/expose/resources and HF repo/target resources. No deployable job definition
is shipped; a built runtime image is not an approved Nosana deployment.
Do not invent an HF revision field: the image packages both exact snapshots.
Discover the endpoint from the actual job result, never guess it. Plain environment
variables inside a public/IPFS job definition are **not secret storage**. The
application bootstrap transports only public RSA key/attempt there; bearer is
created in the worker and delivered as operator-key-bound OAEP ciphertext.
Keep lifecycle keys outside the model container. TLS does not hide text from the
GPU node operator. Sensitive text needs explicit informed approval.

Before paid qualification: independently review the image receipt and encrypted
bootstrap, require TLS ingress, verify actual GPU memory/latency/full speech,
bounded job lifetime and verified stop. No finance or deployment approval is
implied by passing CPU tests.

## Reproduction and evidence

The automatic branch workflow runs only fast CPU verification. Its Python3.12
job has timeout10min, contents read-only, no secrets, GPU, cache, artifact upload,
deploy or model libraries. It installs normal application dependencies plus
pytest/httpx and constrains legacy MCP to >=1,<2.
Command: `python -m pytest tests -q -s` (all legacy tests included).
An explicit dispatch can additionally run the 35-minute standard CPU runtime-image
qualification described in [nosana-runtime.md](nosana-runtime.md). That job alone
downloads pinned weights and executes tiny CPU Transformers characterization,
never Qwen CPU inference or GPU rental. An additional explicit `publish_runtime=true`
gate publishes the CPU-qualified image to GHCR and verifies its immutable pull.
A separate manual `qualify_live_gpu=true` job can exercise an already-approved
existing GPU endpoint, using only its short-lived inference bearer in one step.
It cannot create, extend or pay for a GPU job. See the qualification guide.

The first commit deliberately fails on the missing enum capability. The second
makes that slice green and records connected worker/process-contract RED. Later
GREEN checks execute actual TCP HTTP client→owned CPU fixture worker→WAV validation
→RenderService→real FFmpeg MP3. The CI stdout includes exact commit SHA and synthetic
render manifest. Additional boundary tests are CPU hardening/characterization,
not separate claimed per-boundary RED/GREEN evidence. No binary artifacts are
uploaded: the bounded live GPU job logs only fixed non-sensitive MP3 evidence
as base64. Read exact job logs through the official API to recover it.
