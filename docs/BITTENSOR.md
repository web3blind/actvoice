# ActVoice — Build with Bittensor Subnets

**Late proposal, written after the prototype was built.** ActVoice began in May 2026. Its API, MCP tools, free speech engines and mixing pipeline predate this hackathon. The work submitted for judging is the December Chutes integration and its accessible browser workflow. Nosana is a separate provider, not a second Bittensor subnet.

## Problem and solution

Writers often want to hear a conversation before casting actors. Many audio tools require navigating a visual timeline. ActVoice lets a writer use speaker labels and keyboard controls to produce a two-voice table read in English or Russian.

## Architecture and integration

The browser sends the scene to a private FastAPI service. Chutes OAuth uses PKCE and server-side tokens. Preview validates the script without running inference. After single-use approval the server requests speech for each line through AudioDojo Qwen3-TTS on Chutes (Bittensor SN64), validates the responses and combines them with FFmpeg into one MP3. The user's Chutes account pays for inference. Paid calls are not automatically replayed. A separate API-key workflow shares the same concurrency ledger.

## Walkthrough

Open [ActVoice](https://actvoice.xyz/chutes-login?lang=en), choose Sign in with Chutes, and select More login options for an existing web session. Choose English and paste:

```text
Ryan: You said we were the first people to land on this moon. So whose footprints are those?
Vivian: They're ours, Captain. Look at the date on your watch. We've been here tomorrow.
```

Preview shows two requests. Stop here for a free check. Only approve if you want to pay for a fresh render. Our production run returned 12.696 seconds of audio; the two requests cost $0.0056 in total. This is one observation, not a guaranteed rate.

## Roadmap and go-to-market

Completed: connect Chutes, add script review and consent, verify a paid browser render and download. Next: test keyboard and screen-reader workflows with audio-fiction creators, compare pronunciation across languages, and publish reusable scripts. Reach early users through writing groups and accessibility communities. Explore team review tools only after validating demand.

[Source and setup](https://github.com/web3blind/actvoice) · [Integration code](https://github.com/web3blind/actvoice/blob/ee9fd1546c8c422ad713bb57954afb0830a51731/app/chutes_render.py)
