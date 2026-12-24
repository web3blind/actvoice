# ActVoice

Accessible-first audio drama production service for humans and AI agents.

Domain target: `actvoice.xyz`

ActVoice is designed as a server-side audio drama studio:

- humans use a web/API interface;
- AI agents use MCP/API tools;
- the server stores project manifests;
- the server renders voices, ambience, cues, and final MP3 artifacts;
- no built-in LLM dependency is required for the MVP.

## From an idea to a scene / Из мысли в сцену

Use a writing-capable agent with the [local MCP server](#run-mcp-server). Your agent writes the script in conversation. ActVoice stages the approved text. No extra writing model or skill is needed in ActVoice. Type your idea or use your device’s dictation.

**Try this in your agent:**

> My idea: the last train stops at a station that no longer exists. Offer three distinct story openings and wait for my choice. Then draft a short scene that makes sense with sound alone. Label speakers, pauses and sound cues. Tell me what a listener will learn from each sound. Let me revise the script. Do not write to ActVoice or render until I approve the final version and the voice provider. Do not publish the result.

**Пример для агента с подключённым [локальным MCP-сервером](#run-mcp-server):**

> Моя мысль: последний поезд останавливается на станции, которой больше нет. Предложи три разные завязки и дождись моего выбора. Затем напиши короткую сцену, понятную на слух без картинки. Укажи, кто говорит, где паузы и какие звуки нужны. Объясни, что слушатель поймёт по каждому звуку. Дай мне внести правки. Не записывай ничего в ActVoice и не запускай озвучку, пока я не утвержу итоговый текст и выбор голосового сервиса. Не публикуй результат.

Замените первую фразу своей мыслью. Её можно надиктовать средствами устройства. Сценарий пишет ваш агент в диалоге, а ActVoice ставит утверждённую сцену. Отдельная языковая модель или навык в ActVoice не нужны.

**Agent checklist / Порядок действий для агента**

1. `list_voices` — check voices before approval. До согласования проверьте доступные голоса.
2. After approval only / Только после согласования: `create_audio_drama_project`, `add_character`, `add_scene`.
3. `add_dialogue_line` — use the character ID as `speaker_id` and set `pause_after_ms`. Передайте идентификатор персонажа и паузу в миллисекундах.
4. `add_sound_cue` — use the returned line ID for [relative timing](#production-sound-timing). Привяжите звук к реплике по её идентификатору, например через `after_line`.
5. `render_final_mix` — check the job status with `get_render_status` if needed. On success use `get_final_artifact` with the project ID. Проверьте статус задания и получите сведения о готовом файле по идентификатору проекта.

Keep keys out of prompts. Local MCP does not guarantee offline processing: your agent and cloud voices may send text to external services. Use fictional material for trials.

Не вставляйте ключи в запрос. Локальный MCP не гарантирует работу без сети: агент и облачная озвучка могут отправлять текст внешним сервисам. Для пробы используйте вымышленную историю.

## MVP Modes

TTS provider modes:

1. `edge` — free/default neural Microsoft voices.
2. `rhvoice` — local/offline fallback and explicit open-source mode.
3. `openai_byo_key` — future user-provided OpenAI key, fast/paid by user.

Current implementation includes `EdgeTTSProvider`, `RHVoiceProvider`, an Edge→RHVoice fallback chain, SQLite-backed project/agent/job storage, in-process `RenderQueue`, Openverse CC0 SFX lookup, timing anchors, and downloadable artifact endpoints.

## Requirements

Ubuntu packages:

```bash
apt-get install -y rhvoice rhvoice-russian rhvoice-english ffmpeg
```

Python dependencies include `edge-tts`. If Edge is unavailable at runtime, ActVoice falls back to RHVoice.

Python:

```bash
python3 -m pip install -e .[dev]
```

## Run API

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8080
```

With aaPanel Python Manager, configure the same command as the managed Python app/start command. aaPanel can replace a separate `systemd` service for process supervision if it is configured for auto-start after reboot, restart on crash, environment variables, and log access.

Runtime data is stored under `data/` by default:

- `data/actvoice.sqlite3` — SQLite database for projects, render jobs, and agent key hashes.
- `data/projects/PROJECT_ID/` — rendered WAV/MP3/manifest artifacts and caches.

Back up both the SQLite file and `data/projects/`.

## Run MCP Server

Stdio MCP server for local clients such as Hermes:

```bash
python -m app.mcp_server
```

Hermes config example:

```yaml
mcp_servers:
  actvoice:
    command: "python"
    args: ["-m", "app.mcp_server"]
    env:
      ACTVOICE_API_KEY: "[REDACTED]"
```

Run from the project directory or set `PYTHONPATH` to the repo root. The MCP server exposes the same service layer as the REST API.

HTTP/streamable transport is available for later deployment:

```bash
ACTVOICE_MCP_TRANSPORT=streamable-http python -m app.mcp_server
```

For MVP, write tools still require an ActVoice key, either through `ACTVOICE_API_KEY` or an `api_key` tool argument.

## TTS Provider Chain

Default free mode is Edge first with RHVoice fallback:

```text
edge -> rhvoice
```

Useful runtime modes:

```bash
# Default quality-first free mode
export ACTVOICE_TTS_MODE=free
export ACTVOICE_TTS_DEFAULT=edge

# Fully local/offline open-source mode
export ACTVOICE_TTS_MODE=rhvoice

# Optional RHVoice fallback voice when Edge fails
export ACTVOICE_RHVOICE_FALLBACK_VOICE=aleksandr
```

Characters default to `provider=edge` and `voice=ru-RU-DmitryNeural`. Set `provider=rhvoice` and `voice=aleksandr` when a project must use local RHVoice only. The render manifest records the actual provider/voice for each line plus whether fallback was used.

## Agent Registration / Minimal Anti-Spam

ActVoice does not implement full login/password auth in the MVP. Instead, agents register and receive a bearer key.

Optional invite protection:

```bash
export ACTVOICE_REGISTRATION_CODE='change-me'
```

Register an agent:

```bash
curl -X POST http://localhost:8080/api/agents/register \
  -H 'content-type: application/json' \
  -d '{"agent_name":"Hermes","purpose":"demo","registration_code":"change-me"}'
```

The response includes an `api_key` once. Write/render endpoints require:

```text
Authorization: Bearer [REDACTED]
```

This is intentionally simpler than full MCP/OAuth auth, but prevents casual write/render spam by just knowing the endpoint.

## Basic API Flow

```bash
ACTVOICE_KEY='paste-the-registration-response-key-here'

curl -X POST http://localhost:8080/api/projects \
  -H "authorization: Bearer $ACTVOICE_KEY" \
  -H 'content-type: application/json' \
  -d '{"title":"Demo","language":"ru"}'
```

Then add characters, scenes, lines, sound cues, and render.

Render requests are queued and return `202 Accepted` with a durable SQLite-backed job id:

```bash
curl -X POST http://localhost:8080/api/projects/PROJECT_ID/render \
  -H "authorization: Bearer $ACTVOICE_KEY"
```

Poll job status:

```bash
curl http://localhost:8080/api/jobs/JOB_ID
```

When done, fetch metadata and files:

```text
GET /api/projects/PROJECT_ID/artifact
GET /api/projects/PROJECT_ID/artifact.mp3
GET /api/projects/PROJECT_ID/artifact.wav
GET /api/projects/PROJECT_ID/render-manifest.json
```

Render jobs are persisted in SQLite. Completed/failed jobs survive aaPanel or process restarts. If a process restarts while a job is `rendering`, ActVoice marks it back to `queued` and can resume it on startup.

## Production Sound Timing

ActVoice does not need a built-in AI to place sounds. External agents or human tools send deterministic timing instructions; the server resolves them during render.

Sound cues can use absolute timing:

```json
{
  "type": "footsteps",
  "start_ms": 31000,
  "duration_ms": 9000,
  "level": 0.2
}
```

Or production-friendly relative anchors:

```json
{
  "type": "laptop_close",
  "duration_ms": 1200,
  "level": 0.45,
  "anchor": {
    "type": "after_line",
    "line_id": "wife_asks_walk",
    "offset_ms": 500
  }
}
```

Supported anchor types:

- `scene_start` with `offset_ms`
- `scene_end` with `offset_ms`
- `before_line` with `line_id` and `offset_ms`
- `after_line` with `line_id` and `offset_ms`

During render, ActVoice measures each generated speech line, writes a `timing_map` into the render manifest, resolves anchors into final `start_ms`, and mixes SFX from those resolved positions. This keeps the core AI-free while letting any MCP agent build sound design from text.

## Development

```bash
python3 -m pytest -q
```

If `pytest` is unavailable, install dev dependencies first.

## Notes

- `data/` is local runtime storage and is gitignored.
- MCP should call the same service layer as REST; do not duplicate business logic.
- Sound cues are semantic (`footsteps`, `water_drip`) instead of raw filenames.
- SFX rendering prefers Openverse CC0 audio for known cue types (`brook`, `birds`, `footsteps`, `laptop_close`) and falls back to synthetic generation only when search/download fails or no mapping exists.

