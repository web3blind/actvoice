import json
from html import unescape
from html.parser import HTMLParser
import re

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.models import SoundCue


class Document(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.elements = []
        self.text = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.elements.append((tag, dict(attrs)))

    def handle_data(self, data):
        self.text.append(data)


@pytest.mark.parametrize("language,title", [("en", "From an idea to an approved scene"), ("ru", "Из мысли в утверждённую сцену")])
def test_guide_is_readable_accessible_and_linked_from_home(language, title):
    with TestClient(main.app) as client:
        home = Document(client.get("/").text)
        link = next(attrs["href"] for tag, attrs in home.elements
                    if tag == "a" and attrs.get("href") == f"/mcp-guide?lang={language}")
        response = client.get(link)
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/html")
        doc = Document(response.text)
        assert ("html", {"lang": language}) in doc.elements
        assert title in "".join(doc.text)
        assert sum(tag == "h1" for tag, attrs in doc.elements) == 1
        assert sum(tag == "main" for tag, attrs in doc.elements) == 1
        assert not any(tag in {"form", "audio", "iframe"} for tag, attrs in doc.elements)
        ids = [attrs["id"] for tag, attrs in doc.elements if "id" in attrs]
        assert len(ids) == len(set(ids))
        for tag, attrs in doc.elements:
            if attrs.get("href", "").startswith("#"):
                assert attrs["href"][1:] in ids
            for reference in attrs.get("aria-labelledby", "").split():
                assert reference in ids
        for other in ("en", "ru"):
            assert any(tag == "a" and attrs.get("href") == f"/mcp-guide?lang={other}"
                       and attrs.get("hreflang") == other for tag, attrs in doc.elements)
        assert any(tag == "a" and attrs.get("href") == "/" for tag, attrs in doc.elements)


@pytest.mark.parametrize("language", ["en", "ru"])
def test_guide_describes_real_tools_timing_and_local_security(language):
    with TestClient(main.app) as client:
        doc = Document(client.get(f"/mcp-guide?lang={language}").text)
    text = "".join(doc.text)
    for name in ("python -m app.mcp_server", "ACTVOICE_API_KEY", "data/actvoice.sqlite3",
                 "list_voices", "create_audio_drama_project", "add_character", "add_scene",
                 "add_dialogue_line", "add_sound_cue", "render_final_mix", "get_render_status",
                 "get_final_artifact", "speaker_id", "pause_after_ms", "line_id", "after_line",
                 "before_line", "scene_start", "scene_end", "offset_ms", "start_ms", "timing_map",
                 "edge", "rhvoice", "openai_byo_key"):
        assert name in text
    assert not any(tag == "a" and attrs.get("href", "").endswith("/mcp") for tag, attrs in doc.elements)
    assert "https://actvoice.xyz/mcp" not in text
    assert not any(tag == "script" for tag, attrs in doc.elements)


def test_english_example_keeps_approval_dictation_privacy_and_optional_mode_boundaries():
    with TestClient(main.app) as client:
        text = "".join(Document(client.get("/mcp-guide?lang=en").text).text)
    for phrase in ("Offer three distinct story openings and wait for my choice.",
                   "Do not write to ActVoice or render until I approve the final version and the voice provider.",
                   "Do not publish the result.", "device’s dictation", "same local database",
                   "not a connection to the hosted site", "not deployed", "outside prompts",
                   "public read endpoints", "does not guarantee offline processing",
                   "external services", "planned", "Nosana", "Chutes", "explicit consent"):
        assert phrase in text


def test_russian_example_preserves_the_same_safety_boundaries():
    with TestClient(main.app) as client:
        text = "".join(Document(client.get("/mcp-guide?lang=ru").text).text)
    for phrase in ("Предложи три разные завязки и дождись моего выбора.",
                   "Не записывай ничего в ActVoice и не запускай озвучку, пока я не утвержу итоговый текст и выбор голосового сервиса.",
                   "Не публикуй результат.", "диктовки устройства", "той же локальной базой",
                   "не подключение к публичному сайту", "не развёрнут", "вне запросов",
                   "публичные endpoints чтения", "не гарантирует работу без сети",
                   "внешним сервисам", "планируемый", "явного согласия"):
        assert phrase in text


@pytest.mark.parametrize("language", ["en", "ru"])
def test_timing_example_is_valid_for_the_actual_tool_schema(language):
    with TestClient(main.app) as client:
        html = client.get(f"/mcp-guide?lang={language}").text
    examples = re.findall(r"<pre><code>(.*?)</code></pre>", html, re.DOTALL)
    payload = json.loads(unescape(examples[-1]))
    assert payload.pop("project_id") == "[PROJECT_ID]"
    assert payload.pop("scene_id") == "[SCENE_ID]"
    cue = SoundCue(type=payload.pop("cue_type"), **payload)
    assert cue.anchor is not None
    assert cue.anchor.type == "after_line"
    assert cue.anchor.line_id == "[LINE_ID]"
    assert cue.anchor.offset_ms == 500
    assert cue.duration_ms == 1200
    assert cue.level == 0.2


def test_reading_guide_does_not_register_write_or_render(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("A documentation GET must not register, create or render")

    monkeypatch.setattr(main.auth_store, "register", forbidden)
    monkeypatch.setattr(main.store, "create_project", forbidden)
    monkeypatch.setattr(main.render_queue, "submit", forbidden)
    monkeypatch.setattr(main.render_service, "render_final_mix", forbidden)
    with TestClient(main.app) as client:
        for url in ("/", "/mcp-guide", "/mcp-guide?lang=en", "/mcp-guide?lang=ru"):
            assert client.get(url).status_code == 200


def test_unknown_language_is_safe_and_does_not_echo_input():
    with TestClient(main.app) as client:
        response = client.get("/mcp-guide", params={"lang": '<script>alert("test")</script>'})
    assert response.status_code == 200
    assert '<html lang="en">' in response.text
    assert 'alert("test")' not in response.text
