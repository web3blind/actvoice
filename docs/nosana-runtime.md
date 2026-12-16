# Offline Qwen runtime qualification

This page describes the CPU/offline build gates. Separate actual CUDA execution
and its limits are recorded in [GPU qualification](nosana-gpu-qualification.md).

## What the image contains

- Docker Hub base `pytorch/pytorch:2.6.0-cuda12.4-cudnn9-runtime` resolved to
  `sha256:77f17f843507062875ce8be2a6f76aa6aa3df7f9ef1e31d9d7432f4b0f563dee`.
  This is the upstream base manifest, **not** the final application image digest.
- Full transitive Python version/hash lock in `runtime/requirements.lock`, resolved
  on a standard remote runner using uv 0.9.18, installed with pip `--require-hashes`.
  Qwen 0.1.1 uses torch/torchaudio 2.6.0, Transformers 4.57.3, accelerate 1.12.0.
  No flash-attn, vLLM or GPU runner. Eager attention is explicit.
- The two exact model/tokenizer snapshots listed in `nosana-prototype.md`.
  Build excludes the model repository's embedded speech tokenizer and copies the
  separate approved tokenizer snapshot into `speech_tokenizer/`. No external
  cache symlinks remain. Apache licenses, READMEs and every bundled file are
  SHA256-listed in `manifest.json`; canonical manifest content is additionally
  pinned in source (`BUNDLE_MANIFEST_SHA256`). Both safetensors hashes match
  primary HF LFS metadata for their exact respective revisions.
- Model SHA256 `bc3c7e785eb961179c25450d1acff03f839e0002f2f3a5aeb67b5735c0fa2adb`;
  tokenizer SHA256 `836b7b357f5ea43e889936a3709af68dfe3751881acefe4ecf0dbd30ba571258`.
- System OpenSSL, pinned jammy SoX, application entrypoint, non-root UID 10001.
  The base and Python/model inputs are content/version locked; OS dependency
  package receipts are logged. Docker builds are not claimed bit-identical
  (timestamps and apt transitive mirrors can vary).

Startup requires CUDA and BF16 support **before model allocation**, loads BF16
without FP16 fallback, verifies the entire approved
bundle and sets HF_HUB_OFFLINE/TRANSFORMERS_OFFLINE. Only local directories are
passed to upstream loaders, `local_files_only=True`, `trust_remote_code=False`.
Upstream loads the speech tokenizer from this bundled local subtree. No hidden
`latest` request at startup; runtime verification runs with Docker `--network none`.
All model/tokenizer parameters and buffers must be CUDA-resident. Stock Ryan and
Vivian, Russian and English, plus guarded warmup are required before readiness.
The factory is a module-level function usable by multiprocessing spawn.

## Completion evidence, not waveform guessing

A per-instance context wraps **this** model's `talker.generate`, captures raw
`GenerateDecoderOnlyOutput.sequences` and returns the original output unchanged.
Upstream otherwise discards EOS while slicing its first codec codebook before
waveform decoding. The wrapper resets on each request, allows exactly one batch-1
inputs-embeds-only call, validates its configured EOS and token budget, requires
terminal EOS and rejects a cap-length result even if EOS lands exactly at the cap.
It restores the original bound method in `finally`; no global monkeypatch or
shared stale warmup result. Metadata records tokenCount/eos/budget for that request.
A real tiny CPU Transformers model separately characterizes that 4.57.3
inputs-embeds generation returns generated-only sequences, not prompt tokens.
This is not execution of Qwen weights and not audible completeness proof.

## Remote-only reproduction

Do not run the following build or NN probes on a constrained application host.
Use the registered branch workflow explicitly:

```sh
gh workflow run nosana-prototype.yml --ref agent/nosana-tts-prototype \
  -f qualify_runtime=true -f resolve_only=false
```

The runtime job is reachable only from explicit dispatch; normal pushes run the
legacy/full CPU test suite, not model downloads. One standard public
`ubuntu-24.04` runtime job, timeout35min, contents read-only, no secrets, GPU,
artifacts, cache export or GPU deployment by default. An explicit trusted-branch
`publish_runtime=true` gate alone grants packages-write and ephemeral registry login
for GHCR publication; the login is removed afterwards. Disk admission requires
30GB after cleaning unused SDKs **only on that disposable runner**. Multi-stage
build removes pip/HF download caches in the same build layer. OCI revision labels
carry the exact source SHA. Without the publication gate the image is tagged only
inside the ephemeral runner;
`docker image inspect .Id` is a local content ID, not an advertised registry digest.

Qualification runs offline bundle/config verification, real SDK import, tiny CPU
Transformers EOS characterization, native OpenSSL bootstrap round-trip, actual
factory rejection before CPU model allocation, CUDA-absence exit3 and missing-credential
startup refusal. No model allocation or speech inference on CPU is allowed.
Standard public runners:
https://docs.github.com/en/actions/how-tos/write-workflows/choose-where-workflows-run/choose-the-runner-for-a-job

## Bearer bootstrap for public job metadata

Initialize operator state **outside the repository**, in a new directory:

```sh
node scripts/nosana_access.mjs init /absolute/private/operator-state
```

Only public key path, key fingerprint and random per-attempt metadata are printed.
The new directory is0700, private/public PEM and state files0600, existing state is
never overwritten. Symlinks/insecure state permissions are rejected. Keep the
private key and eventual service-token outside source, job/IPFS, CI and logs.
Only public SPKI PEM `ACTVOICE_BOOTSTRAP_PUBLIC_KEY` and 32-lowercase-hex
`ACTVOICE_BOOTSTRAP_ATTEMPT` may be placed in public container job environment.
Never put bearer, Nosana lifecycle key or private key in that environment.

Worker startup creates a fresh random32-byte base64url bearer (43 characters),
encrypts once using OpenSSL RSA-OAEP SHA256/MGF1 SHA256 with context label
`ACTVOICE-BOOTSTRAP-v1:<attempt>`. Token is passed over stdin, never argv/tempfile.
RSA keys2048/3072/4096 only. `GET /bootstrap` returns only scheme, attempt,
SHA256(SPKI DER) fingerprint and base64 ciphertext. Repeated GET cannot consume,
rotate or regenerate the token. Wrong key/attempt/label/tampered ciphertext cannot
recover a valid bearer. Legacy `create_worker(..., token=...)` remains supported
without a bootstrap endpoint. Bootstrap and fixed-token modes are exclusive.

After an independently trusted TLS endpoint actually exists, fetch with the exact
`https://<trusted-host>/bootstrap` URL using the helper's `fetch STATE URL` command.
No URL userinfo, query, fragment, redirects or HTTP. Total15s timeout and <=4KiB
body. It verifies local attempt/fingerprint, decrypts with Node built-in crypto,
validates token shape and writes `STATE/service-token`0600 with exclusive creation;
only the file path is printed. Do not copy token bytes into a chat or public job.
An alternate confidential provisioner can mount `ACTVOICE_SERVICE_TOKEN_FILE` for
server startup; no default/fixed embedded token exists.

This protects operator-key-bound token transport, **not** the GPU host from seeing
the token or speech. It is not a TEE, does not authenticate a malicious host,
and does not replace trusted TLS ingress, body/header/slow-client deadlines,
network policy, redaction, actual Nosana auth/credit admission or lifecycle stop.
No deployable job definition is shipped or finance approval implied.

## Evidence boundaries

Logic tests use explicit stubs; HTTP/crypto tests use a synthetic FixtureEngine and
real OpenSSL/Node primitives. They are not GPU or spoken-Qwen evidence. Runtime
build logs record pins, hashes, local image ID and config/SDK characterization,
not model/audio binaries. The image is ephemeral until separately approved
publication; building it does not make a registry reference available.
Actual CUDA load, VRAM peak, warmup/request EOS, deadline behavior on GPU, RU/EN
speech/accent/full-text checks and verified bounded Nosana teardown remain gated.
