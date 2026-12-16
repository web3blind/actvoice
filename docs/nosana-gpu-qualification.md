# Bounded real GPU qualification

The optional provider was exercised on Nosana with actual Qwen speech, not a
CPU fixture. This is an experimental-branch qualification, not a production
promotion, permanent endpoint, voice-naturalness assessment or comparison to Edge.

## Qualified artifact

- Image: `ghcr.io/web3blind/actvoice-nosana@sha256:85092edf7cbf1827df4676f2dc7e8b0e3e53c2a2e486ce075fdb4b46ece72265`.
- Image source: `11ba214caec8cf13f10b2f84d51ecf29f66f64ac`.
- Live-controller source: `c551f6575ff1ed8a5af855c958399906370256f5`.
- [Build/offline qualification](https://github.com/web3blind/actvoice/actions/runs/49771565734).
- [Real authenticated full render](https://github.com/web3blind/actvoice/actions/runs/49775262841).
- Machine-readable pins, measurements and sample hashes:
  [qualification receipt](../runtime/gpu-qualification-20261216.json).

The initial FP16 artifact failed real CUDA warmup with NaN probabilities. A BF16
in-container overlay established the cause, but was not accepted as a released
artifact. The loader was repaired with a BF16-support guard; behavioural tests
were RED before repair and GREEN afterwards. A newly built immutable image was
then pulled and started by the actual node, with its exact native job definition
read back. Three complete renders below were repeated on that image, without a
source overlay. On-chain initial job metadata still references the original
image; native definition readback and pull/start events distinguish the final
operation from the earlier diagnostic revisions.

## Actual results

Real HTTPS -> `NosanaHTTPProvider` -> `OptionalNosanaProvider` -> `RenderService`
-> FFmpeg MP3 completed for Russian Ryan, English Ryan and Russian Vivian. Every
line manifest reports actual `nosana`, the assigned voice, pinned model/revision/
bundle, and no fallback. WAV protocol and final MP3 were validated; timing maps
record actual speech lengths. A failing remote request cannot pass this QA by
falling back to Edge or a fixture.

- Russian Ryan: 7.52 seconds of speech, 11.956 seconds for the remote call.
- English Ryan: 5.60 seconds of speech, 9.234 seconds for the remote call.
- Russian Vivian: 8.40 seconds of speech, 13.260 seconds for the remote call.
- Real-time factors: 1.58–1.65 including request/network overhead. This setup is
  **slower than real-time**, not a streaming/realtime acceptance.
- RTX4090: observed device-memory peak 2940 MiB of 24564 MiB, sampled every two
  seconds. This includes CUDA/cache/device allocations, not just model tensors;
  it is a sampled peak, not an allocator's exact transient high-water mark.
- Independent Groq `whisper-large-v3`, without a supplied prompt, recognized all
  three first/end phrases. Proper-name spelling varies (Nosana became “no sauna”
  in the English transcript). ASR verifies words and boundaries, not subjective
  naturalness/accent. No reviewer claims to have listened to the audio.
- Two independent `gpt-6.3-astra` reviews were actually executed. The preflight's
  local-mode privacy finding was reproduced/fixed; final source/controller
  review found no confirmed blockers. The parent separately checked its remaining
  final-image, VRAM and stop/settlement gates.
- CPU regression suite: 185 passed, two RHVoice-dependent tests skipped because
  the hosted runner has no RHVoice. This suite is not itself CUDA evidence.

All test attempts together settled at USD0.416. The final job and container are
stopped, outstanding credit reservations are zero, temporary provider read-only
key is revoked, and the temporary inference secret was deleted from GitHub with
readback verification. There is no permanent GPU service left running. No main
merge, production data change, grant submission or automatic rental/renewal.

## Repeating a bounded live check

First obtain separate spend approval, provision one capped job outside ActVoice,
verify the exact immutable native definition, then use the existing RSA-OAEP
bootstrap instructions in [runtime setup](nosana-runtime.md). Only non-sensitive
text is appropriate unless the user approves sending it to the host operator.

Keep the inference bearer in a restricted file outside the repository. Never
supply the provider lifecycle key, wallet/Google credentials or RSA private key
to the container or hosted controller. Store only this one-job inference bearer
in the temporary Actions secret:

```sh
gh secret set ACTVOICE_GPU_QA_TOKEN --repo web3blind/actvoice < /private/state/service-token
gh workflow run nosana-prototype.yml --ref agent/nosana-tts-prototype \
  -f qualify_live_gpu=true -f gpu_endpoint=https://ACTUAL_SERVICE_HOST.node.k8s.prd.nos.ci \
  -f gpu_job=ACTUAL_JOB_ADDRESS -f diagnostic_overlay=false
```

Replace placeholders only with verified provider results. Inputs are environment
data, never shell interpolation; the controller accepts only trusted-branch
manual dispatch and the validated Nosana HTTPS namespace. It speaks three fixed
public phrases, cannot rent/extend a GPU, does not upload Actions artifacts or
caches, and receives its bearer only in the actual qualification step, not during
package installation. Regular push/CPU tests receive no inference credential.

The fixed non-sensitive MP3s are encoded in bounded JSON log lines. Some older
`gh run view --log` versions omit large lines and reusable-job logs. Recover the
exact job through the official API, not by guessing a missing result:

```sh
gh api repos/web3blind/actvoice/actions/jobs/ACTUAL_JOB_ID/logs
```

Parse `ACTVOICE_REAL_GPU_AUDIO=` lines, decode `mp3_base64` and verify
`mp3_sha256`; expect exactly three records. Do not print or publish private text
or credentials through this evidence mechanism.

After the run, remove the temporary secret (`gh secret remove`, or the supported
command shown by `gh secret --help`) and verify its exact endpoint returns404.
Stop the native job **and finish the credit-manager stop lifecycle** even when it
returns `already_terminal`: native stop alone can leave a billing reservation.
Read back terminal chain/container state, zero reserved credits and settled cost;
then revoke the temporary API key with the documented provider method and verify
it is absent and old-key authentication fails. Do not substitute support contact
or manually alter billing records.
