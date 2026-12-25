"""Standalone, script-free MCP onboarding page; no editor or runtime services."""

from html import escape
from typing import TypedDict


class GuideCopy(TypedDict):
    title: str
    skip: str
    home: str
    intro: str
    headings: tuple[str, ...]
    setup: str
    key: str
    transport: str
    prompt_intro: str
    approval: str
    steps: tuple[str, ...]
    timing: str
    modes: str
    privacy: str
    source: str


PROMPTS = {
    "en": (
        "My idea: the last train stops at a station that no longer exists. "
        "Offer three distinct story openings and wait for my choice. Then draft a short scene "
        "that makes sense with sound alone. Label speakers, pauses and sound cues. Tell me "
        "what a listener will learn from each sound. Let me revise the script. Do not write "
        "to ActVoice or render until I approve the final version and the voice provider. "
        "Do not publish the result."
    ),
    "ru": (
        "Моя мысль: последний поезд останавливается на станции, которой больше нет. "
        "Предложи три разные завязки и дождись моего выбора. Затем напиши короткую сцену, "
        "понятную на слух без картинки. Укажи, кто говорит, где паузы и какие звуки нужны. "
        "Объясни, что слушатель поймёт по каждому звуку. Дай мне внести правки. Не записывай "
        "ничего в ActVoice и не запускай озвучку, пока я не утвержу итоговый текст и выбор "
        "голосового сервиса. Не публикуй результат."
    ),
}

# Public copy only. Neither language includes operator state or credentials.
COPY: dict[str, GuideCopy] = {
    "en": {
        "title": "From an idea to an approved scene",
        "skip": "Skip to guide",
        "home": "ActVoice home",
        "intro": "Type an idea or use your device’s dictation in a writing-capable agent with MCP support. Your agent develops the story in conversation; ActVoice stages the approved script. No extra writing model or skill is needed inside ActVoice. This is a guide, not a scene editor or a microphone recorder.",
        "headings": ("1. Connect your local MCP client", "2. Try this in your agent", "3. Choose, revise and approve", "4. Produce only the approved scene", "5. Place sounds around dialogue", "6. Choose modes and protect your material"),
        "setup": "Install the local ActVoice project and its dependencies using the source README. Configure your MCP client to launch the project’s Python interpreter with arguments -m app.mcp_server, using stdio. Start it from the local project directory (or configure PYTHONPATH to that directory). The command below uses your installed environment’s Python:",
        "key": "Register through your local API’s POST /api/agents/register using a trusted local interface. An invite code may be required. Store the one-time key in your MCP client’s protected secret/environment settings as ACTVOICE_API_KEY, outside prompts, source files, screenshots and shared configuration. Do not disable authentication. The local API and MCP must use the same local database, data/actvoice.sqlite3, in the same project installation: a key registered on the hosted site is not automatically valid locally.",
        "transport": "This local stdio server calls the local service layer: it is not a connection to the hosted site. A public hosted MCP endpoint is not deployed; do not configure a hosted /mcp URL. Streamable HTTP support in source is not an available public service. See the source setup instructions for installation details.",
        "prompt_intro": "Replace the first sentence with your own idea. Copy or select this text; it contains no key. Dictation is a feature of your device or agent, not an ActVoice upload/transcription service.",
        "approval": "Ask for three different openings, choose one, and refine a short scene. Make speaker changes, pauses and each sound’s narrative purpose explicit. Ask the agent to check list_voices, then agree on the final text, voice/provider, sound plan and any external processing or costs. Only then authorize creating the project and rendering. Approval is an instruction to your agent, not a new server-side approval lock. Do not publish without separate permission.",
        "steps": (
            "Use list_voices before approval to check available voices and their providers.",
            "If prepare_scene is available, choose edge, rhvoice, nosana or chutes for a short dialogue. This prepares text only. For Chutes, review it in the separate OAuth studio and authorize the charge there. For Nosana, confirm the rental locally with your own account. The steps below describe the standard project workflow.",
            "After approval only: create_audio_drama_project, then add_character and add_scene. Keep the returned project, character and scene IDs.",
            "Use add_dialogue_line with the character ID as speaker_id and pause_after_ms in milliseconds. Keep the returned line IDs; do not guess them.",
            "Use add_sound_cue with cue_type, duration_ms, level and the approved timing anchor. Sounds should communicate action or setting without masking speech.",
            "Call render_final_mix only when authorized. If a job ID is returned and work is pending, use get_render_status with that job ID; the current local MCP path can complete synchronously. The REST render endpoint is queued. On success use get_final_artifact with the project ID. Report errors rather than claiming success or automatically repeating a chargeable request.",
            "Review the MP3/WAV and render manifest, including actual provider/voice and timing_map. Request revisions if needed. Retrieving an artifact is not permission to publish it.",
        ),
        "timing": "Use scene_start or scene_end for scene-relative cues; before_line or after_line requires a returned line_id. offset_ms shifts the cue relative to that boundary. Absolute start_ms is also supported. ActVoice measures rendered line durations and resolves anchors into timing_map; the agent designs the timing, not a built-in LLM. Example add_sound_cue arguments: a quiet laptop close after an approved line (replace every ID):",
        "modes": "edge is the current free/default cloud voice mode with RHVoice fallback. Explicit rhvoice uses installed local voices; confirm the selected voice exists. openai_byo_key is a planned mode, not a currently available paid option. Nosana is an experimental, opt-in self-managed provider, not a permanent public GPU service. Chutes integration is separate work, not an available hosted option in this guide. Optional remote/paid modes require setup, explicit consent to text disclosure and costs, and agreed limits; never switch to them silently.",
        "privacy": "Local MCP does not guarantee offline processing: your writing agent and cloud voices may send text to external services. RHVoice speech can run locally, but that does not make your agent or SFX lookup offline. Sound lookup may contact Openverse/source sites. Use fictional material for trials. Project/artifact access has public read endpoints when the API is exposed; bearer keys guard writes/rendering, not private per-user storage. Do not submit confidential material or treat an unlisted project ID as an access control.",
        "source": "Source setup and API documentation",
    },
    "ru": {
        "title": "Из мысли в утверждённую сцену",
        "skip": "Перейти к руководству",
        "home": "Главная ActVoice",
        "intro": "Введите мысль в диалог с агентом, который умеет писать и поддерживает MCP, или воспользуйтесь средствами диктовки устройства. Агент разрабатывает историю в диалоге, а ActVoice ставит утверждённый сценарий. Отдельная языковая модель или навык внутри ActVoice не нужны. Это руководство, а не редактор сцен или запись с микрофона.",
        "headings": ("1. Подключите локальный MCP-клиент", "2. Попробуйте этот запрос", "3. Выберите, исправьте и утвердите", "4. Поставьте только утверждённую сцену", "5. Привяжите звуки к репликам", "6. Выберите режим и защитите материал"),
        "setup": "Установите локальный ActVoice и зависимости по README исходного кода. Настройте MCP-клиент на запуск Python из окружения проекта с аргументами -m app.mcp_server через stdio. Рабочим каталогом должен быть локальный каталог проекта; также можно указать его в PYTHONPATH. В команде ниже python — интерпретатор установленного окружения:",
        "key": "Зарегистрируйтесь через POST /api/agents/register локального API в доверенном локальном интерфейсе. Может потребоваться код приглашения. Сохраните однократно показанный ключ в защищённых настройках секретов/окружения MCP-клиента как ACTVOICE_API_KEY, вне запросов, исходного кода, снимков экрана и общих конфигураций. Не отключайте аутентификацию. Локальные API и MCP должны работать с той же локальной базой data/actvoice.sqlite3 в одной установке проекта: ключ публичного сайта автоматически не становится действительным локально.",
        "transport": "Локальный stdio-сервер вызывает локальный слой сервиса: это не подключение к публичному сайту. Публичный hosted MCP endpoint не развёрнут; не указывайте URL публичного /mcp. Поддержка Streamable HTTP в исходном коде не означает доступность публичного сервиса. Подробности установки приведены в README исходного кода.",
        "prompt_intro": "Замените первую фразу своей мыслью. Скопируйте или выделите этот текст: ключа в нём нет. Диктовку предоставляет устройство или агент, а не сервис загрузки и распознавания записей ActVoice.",
        "approval": "Попросите три разные завязки, выберите одну и доработайте короткую сцену. Явно обозначьте смену говорящих, паузы и смысл каждого звука. Попросите агента проверить list_voices, затем согласуйте итоговый текст, голоса и провайдера, звуковой план, внешнюю обработку и возможные расходы. Только после этого разрешите создание проекта и озвучку. Это инструкция агенту, а не новая серверная блокировка согласования. Публикация требует отдельного разрешения.",
        "steps": (
            "До согласования проверьте доступные голоса и провайдеров через list_voices.",
            "Если доступен prepare_scene, выберите edge, rhvoice, nosana или chutes для короткого диалога. Инструмент только готовит текст. Для Chutes проверьте его и подтвердите оплату в отдельной студии с входом через OAuth. Для Nosana подтвердите аренду на своём устройстве со своего аккаунта. Ниже описан обычный процесс постановки.",
            "Только после согласования: create_audio_drama_project, затем add_character и add_scene. Сохраните полученные идентификаторы проекта, персонажей и сцен.",
            "В add_dialogue_line передайте идентификатор персонажа как speaker_id и паузу pause_after_ms в миллисекундах. Сохраните полученные идентификаторы реплик, не придумывайте их.",
            "В add_sound_cue передайте cue_type, duration_ms, level и согласованную временную привязку. Звуки передают действие или обстановку, не заглушая речь.",
            "Вызывайте render_final_mix только с разрешения. Если получен идентификатор незавершённого задания, проверяйте его через get_render_status. Текущий локальный MCP может завершать рендер синхронно; REST-рендер работает через очередь. После успеха вызовите get_final_artifact с идентификатором проекта. Сообщайте об ошибках, не выдавайте их за успех и не повторяйте платный запрос автоматически.",
            "Проверьте MP3/WAV и манифест рендера: фактические провайдер, голос и timing_map. При необходимости внесите правки. Получение файла не разрешает его публикацию.",
        ),
        "timing": "scene_start и scene_end привязывают звук к границе сцены; before_line и after_line требуют полученного line_id. offset_ms задаёт смещение относительно границы. Поддерживается и абсолютный start_ms. ActVoice измеряет длительности озвученных реплик и записывает разрешённые привязки в timing_map. Звуковой план составляет агент, а не встроенная языковая модель. Пример аргументов add_sound_cue: тихое закрытие ноутбука после утверждённой реплики (замените все идентификаторы):",
        "modes": "edge — текущий бесплатный облачный режим по умолчанию с резервным RHVoice. Явный rhvoice использует установленные локальные голоса: проверьте наличие выбранного голоса. openai_byo_key — планируемый режим, а не доступная платная опция. Nosana — экспериментальный провайдер с отдельной настройкой и управлением, а не постоянный публичный GPU-сервис. Интеграция Chutes — отдельная работа, не доступная hosted-опция этого руководства. Удалённые/платные режимы требуют настройки, явного согласия на передачу текста и расходы, а также согласованных лимитов; нельзя переключаться на них незаметно.",
        "privacy": "Локальный MCP не гарантирует работу без сети: пишущий агент и облачная озвучка могут отправлять текст внешним сервисам. RHVoice может озвучивать локально, но это не делает агента и поиск звуков автономными. Поиск звуков может обращаться к Openverse и сайтам-источникам. Для пробы используйте вымышленную историю. У открытого в сеть API есть публичные endpoints чтения проектов и файлов: bearer-ключ защищает запись и рендер, а не приватное хранилище каждого пользователя. Не передавайте конфиденциальный материал и не считайте неизвестный другим идентификатор проекта защитой доступа.",
        "source": "Исходный код, установка и документация API",
    },
}


def render_mcp_guide(language: str = "en") -> str:
    """Render one fully readable locale, including when JavaScript is unavailable."""
    language = language if language in COPY else "en"
    copy = COPY[language]
    sections = []
    bodies = (
        f'<p>{escape(copy["setup"])}</p><pre><code>python -m app.mcp_server</code></pre>'
        f'<p>{escape(copy["key"])}</p><p>{escape(copy["transport"])}</p>',
        f'<p>{escape(copy["prompt_intro"])}</p><pre>{escape(PROMPTS[language])}</pre>',
        f'<p>{escape(copy["approval"])}</p>',
        '<ol>' + ''.join(f'<li>{escape(step)}</li>' for step in copy["steps"]) + '</ol>',
        f'<p>{escape(copy["timing"])}</p><pre><code>{{\n'
        '  "project_id": "[PROJECT_ID]",\n  "scene_id": "[SCENE_ID]",\n'
        '  "cue_type": "laptop_close",\n  "duration_ms": 1200,\n  "level": 0.2,\n'
        '  "anchor": {"type": "after_line", "line_id": "[LINE_ID]", "offset_ms": 500}\n'
        '}</code></pre>',
        f'<p>{escape(copy["modes"])}</p><p>{escape(copy["privacy"])}</p>',
    )
    for number, (heading, body) in enumerate(zip(copy["headings"], bodies), 1):
        sections.append(f'<section aria-labelledby="step-{number}"><h2 id="step-{number}">{escape(heading)}</h2>{body}</section>')
    return f'''<!doctype html>
<html lang="{language}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(copy["title"])} — ActVoice MCP</title>
<style>
:root {{ color-scheme: dark; font-family: system-ui, sans-serif; }}
body {{ margin: 0; background: #101018; color: #f4f4f5; line-height: 1.65; }}
main, nav {{ max-width: 58rem; margin: auto; padding: 1.25rem; }}
nav {{ display: flex; flex-wrap: wrap; gap: 1rem; }}
a {{ color: #00d992; text-underline-offset: .2em; }}
a:focus-visible, main:focus {{ outline: 3px solid #d4a843; outline-offset: 4px; }}
section {{ margin: 1.5rem 0; padding: 1rem; border: 1px solid #454551; border-radius: .75rem; }}
h1, h2, p, li {{ overflow-wrap: anywhere; }}
pre {{ white-space: pre-wrap; overflow-wrap: anywhere; padding: 1rem; background: #050507; border-radius: .5rem; }}
li + li {{ margin-top: .75rem; }}
.skip-link {{ position: absolute; top: .5rem; left: .5rem; transform: translateY(-200%); background: #101018; padding: .5rem; }}
.skip-link:focus {{ transform: translateY(0); }}
</style>
</head>
<body>
<a class="skip-link" href="#guide">{escape(copy["skip"])}</a>
<nav aria-label="Language / Язык">
<a href="/">{escape(copy["home"])}</a>
<a href="/mcp-guide?lang=en" lang="en" hreflang="en"{' aria-current="page"' if language == 'en' else ''}>English</a>
<a href="/mcp-guide?lang=ru" lang="ru" hreflang="ru"{' aria-current="page"' if language == 'ru' else ''}>Русский</a>
</nav>
<main id="guide" tabindex="-1">
<h1>{escape(copy["title"])}</h1>
<p>{escape(copy["intro"])}</p>
{''.join(sections)}
<p><a href="https://github.com/web3blind/actvoice#run-mcp-server" rel="noopener noreferrer">{escape(copy["source"])}</a></p>
</main>
</body>
</html>'''
