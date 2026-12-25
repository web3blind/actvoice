"""Opt-in, fixed-endpoint Chutes scene rendering; no application state or fallback."""
from __future__ import annotations

import http.client
import json
import math
import re
import shutil
import struct
import subprocess
import tempfile
import time
import unicodedata
import wave
from pathlib import Path

from app.models import Character, DialogueLine, Project, RenderStatus, Scene
from app.render import RenderService
from app.sfx_provider import OpenverseSFXProvider
from app.store import ProjectStore

_HOST = "vonkaiser-audiodojo.chutes.ai"
_PATH = "/tts/qwen3custom"
_LANGUAGES = {"ru": "Russian", "en": "English"}
_MAX_WAV_BYTES = 6_000_000
_MAX_MP3_BYTES = 30_000_000
_MAX_LINE_SECONDS = 60
_MAX_SCENE_SECONDS = 1800
MAX_LINES = 64
MAX_LINE_CHARACTERS = 240
MAX_SPEECH_CHARACTERS = 12000
MAX_SCRIPT_CHARACTERS = MAX_LINES * (MAX_LINE_CHARACTERS + 1)
_IO_SECONDS = 40
_FINALIZE_SECONDS = 120

# Public metadata snapshot, 2026-12-24. Not an invoice or a scene-price promise.
TARIFF = {'usd_per_compute_second': 0.000625, 'usd_per_compute_hour': 2.25,
          'as_of': '2026-12-24', 'kind': 'estimate', 'total_usd': None,
          'model_url': 'https://chutes.ai/models/d6c66e0a-3e04-595b-825c-f3a65e50b2c7',
          'usage_url': 'https://chutes.ai/account/usage/'}


def render_budget(line_count: int) -> int:
    """Full cooperative budget including reserved local finalization time."""
    if type(line_count) is not int or not 1 <= line_count <= MAX_LINES:
        raise ValueError('invalid line count')
    return max(180, line_count * 45 + _FINALIZE_SECONDS)


def preflight(text: str, language: str) -> int:
    lines = parse_script(text)
    if not isinstance(language, str) or language not in _LANGUAGES:
        raise ValueError('language must be ru or en')
    executable = shutil.which('ffmpeg')
    if not executable or not shutil.which('ffprobe'):
        raise ChutesRenderError('ffmpeg and ffprobe are required')
    try:
        probe = subprocess.run([executable, '-hide_banner', '-h', 'encoder=libmp3lame'],
                               env={'LANG': 'C'}, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, timeout=5, check=True)
    except (OSError, subprocess.SubprocessError):
        raise ChutesRenderError('MP3 encoder check failed') from None
    if not probe.stdout.startswith(b'Encoder libmp3lame '):
        raise ChutesRenderError('MP3 encoder unavailable')
    if shutil.disk_usage(tempfile.gettempdir()).free < 2_000_000_000:
        raise ChutesRenderError('insufficient temporary disk space')
    return render_budget(len(lines))


class ChutesRenderError(RuntimeError):
    """Safe, non-provider diagnostic suitable for the caller's error boundary."""


class AuthorizationRejected(ChutesRenderError):
    pass


class PartialRenderError(ChutesRenderError):
    """Completed prefix only; safe metadata, no failed request replay."""
    def __init__(self, audio: bytes, completed: int, total: int, authorization_rejected=False):
        super().__init__('partial scene; charge possible; no retry attempted')
        self.audio = audio
        self.completed = completed
        self.total = total
        self.authorization_rejected = authorization_rejected


def parse_script(text: str) -> list[tuple[str, str]]:
    """Parse bounded exact Ryan/Vivian lines; no hidden controls or empty speech."""
    if not isinstance(text, str) or not text or len(text) > MAX_SCRIPT_CHARACTERS:
        raise ValueError('script is too large')
    if any((unicodedata.category(c).startswith("C") and c != "\n")
           or c in "\u2028\u2029" for c in text):
        raise ValueError("script contains unsupported control characters")
    lines = text.split("\n")
    # One final newline is a conventional text terminator, not an empty turn.
    if lines[-1] == "":
        lines.pop()
    if not 1 <= len(lines) <= MAX_LINES:
        raise ValueError(f"script must contain 1–{MAX_LINES} lines")
    result = []
    for line in lines:
        match = re.fullmatch(r"(Ryan|Vivian): (.+)", line)
        if len(line) > MAX_LINE_CHARACTERS or match is None or not match[2].strip():
            raise ValueError("each line must be Ryan: text or Vivian: text (max 240 characters)")
        if match[2] != match[2].strip():
            raise ValueError("speech must not have leading or trailing whitespace")
        result.append((match[1], match[2]))
    if sum(len(speech) for _, speech in result) > MAX_SPEECH_CHARACTERS:
        raise ValueError(f"total speech must not exceed {MAX_SPEECH_CHARACTERS} characters")
    return result


def _remaining(deadline: float, ceiling: float = _IO_SECONDS) -> float:
    left = deadline - time.monotonic()
    if left <= 0:
        raise ChutesRenderError("render time limit exceeded")
    return min(left, ceiling)


def _validate_wav(data: bytes) -> float:
    """Accept only complete, bounded RIFF PCM16 mono WAVs, without metadata."""
    if not 44 <= len(data) <= _MAX_WAV_BYTES:
        raise ChutesRenderError("invalid WAV size")
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise ChutesRenderError("invalid WAV container")
    if struct.unpack_from("<I", data, 4)[0] != len(data) - 8:
        raise ChutesRenderError("incomplete WAV container")
    offset = 12
    fmt = None
    pcm_size = None
    while offset < len(data):
        if offset + 8 > len(data):
            raise ChutesRenderError("invalid WAV chunk")
        tag, size = struct.unpack_from("<4sI", data, offset)
        offset += 8
        end = offset + size
        if end + size % 2 > len(data):
            raise ChutesRenderError("incomplete WAV chunk")
        if tag == b"fmt " and fmt is None and pcm_size is None and size == 16:
            fmt = struct.unpack_from("<HHIIHH", data, offset)
        elif tag == b"data" and fmt is not None and pcm_size is None:
            pcm_size = size
        else:
            raise ChutesRenderError("unsupported WAV chunks")
        offset = end + size % 2
    if fmt is None or pcm_size is None:
        raise ChutesRenderError("missing WAV audio")
    encoding, channels, rate, byte_rate, align, bits = fmt
    if (encoding, channels, align, bits) != (1, 1, 2, 16) or not 8000 <= rate <= 48000:
        raise ChutesRenderError("unsupported WAV format")
    duration = pcm_size / (rate * 2)
    if byte_rate != rate * 2 or pcm_size % 2 or not 0 < duration <= _MAX_LINE_SECONDS:
        raise ChutesRenderError("invalid WAV duration")
    return duration


class _Client:
    def __init__(self, token: str, language: str, deadline: float):
        self.token = token
        self.language = language
        self.deadline = deadline
        self.finalize_reserve = 0
        self.duration = 0.0
        self.rejected = False

    def fetch(self, voice: str, text: str) -> bytes:
        if self.duration >= _MAX_SCENE_SECONDS:
            raise ChutesRenderError("scene duration limit exceeded")
        # http.client has no environment proxy, redirect, retry, cookie or netrc support.
        connection = http.client.HTTPSConnection(_HOST, timeout=_remaining(self.deadline - self.finalize_reserve))
        response = None
        try:
            body = json.dumps({"text": text, "speaker": voice, "language": self.language,
                               "instruct": None}, ensure_ascii=False).encode("utf-8")
            connection.request("POST", _PATH, body=body, headers={
                "Authorization": "Bearer " + self.token,
                "Content-Type": "application/json", "Accept": "audio/wav",
                "Accept-Encoding": "identity",
            })
            response_socket = connection.sock
            if response_socket is not None:
                response_socket.settimeout(_remaining(self.deadline - self.finalize_reserve))
            response = connection.getresponse()
            if response.status in (401, 403):
                self.rejected = True
                raise AuthorizationRejected("speech provider rejected the request")
            if response.status != 200:
                raise ChutesRenderError("speech provider rejected the request")
            if response.getheader("Content-Type", "").split(";", 1)[0].strip().lower() != "audio/wav":
                raise ChutesRenderError("speech provider returned an unsupported media type")
            if response.getheader("Content-Encoding", "identity").lower() != "identity":
                raise ChutesRenderError("encoded speech responses are unsupported")
            length = response.getheader("Content-Length")
            if length is not None and (not length.isascii() or not length.isdecimal()
                                       or not 44 <= int(length) <= _MAX_WAV_BYTES):
                raise ChutesRenderError("invalid speech response size")
            parts = []
            size = 0
            while True:
                if response_socket is not None:
                    response_socket.settimeout(_remaining(self.deadline - self.finalize_reserve))
                _remaining(self.deadline - self.finalize_reserve)
                part = response.read1(min(65536, _MAX_WAV_BYTES + 1 - size))
                if not part:
                    break
                size += len(part)
                if size > _MAX_WAV_BYTES:
                    raise ChutesRenderError("speech response is too large")
                parts.append(part)
            if length is not None and int(length) != size:
                raise ChutesRenderError("incomplete speech response")
            data = b"".join(parts)
            duration = _validate_wav(data)
            if self.duration + duration > _MAX_SCENE_SECONDS:
                raise ChutesRenderError("scene duration limit exceeded")
            self.duration += duration
            _remaining(self.deadline - self.finalize_reserve)
            return data
        except ChutesRenderError:
            raise
        except (OSError, ValueError, http.client.HTTPException):
            raise ChutesRenderError("speech provider request failed; no retry attempted") from None
        finally:
            if response is not None:
                response.close()
            connection.close()


class _NoSounds(OpenverseSFXProvider):
    def __init__(self):
        # Do not initialize a cache or an external provider.
        pass

    def get_sound(self, *args, **kwargs):
        raise ChutesRenderError("sound effects are disabled")


class _SceneRenderer(RenderService):
    """Reuse the mixer/store while replacing all provider/sound/command seams."""
    def __init__(self, store: ProjectStore, client: _Client, ffmpeg: str, ffprobe: str):
        # Passing the client prevents default_tts_provider() from being constructed.
        super().__init__(store, tts_provider=client, sfx_provider=_NoSounds())
        self.client = client
        self.executables = {"ffmpeg": ffmpeg, "ffprobe": ffprobe}
        self.completed = []

    def _synthesize_line(self, *, text, voice, output_path, **options) -> dict:
        # The core concat demuxer requires identical stream parameters for all lines.
        source = output_path.with_suffix(".source.wav")
        source.write_bytes(self.client.fetch(voice, text))
        self._run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(source),
                   "-ar", "24000", "-ac", "1", str(output_path)])
        source.unlink()
        self.completed.append(output_path)
        return {"provider": "chutes", "voice": voice, "requested_provider": "chutes",
                "fallback_used": False}

    def _prepare_sound(self, *, duration_ms, output_path, **options) -> dict:
        # Core always requests an ambience bed. Preserve silence, never call SFX.
        if not 0 < duration_ms <= (_MAX_SCENE_SECONDS + 1) * 1000:
            raise ChutesRenderError("invalid scene timing")
        with wave.open(str(output_path), "wb") as stream:
            stream.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
            remaining = duration_ms * 24 * 2
            while remaining:
                size = min(65536, remaining)
                stream.writeframesraw(b'\0' * size)
                remaining -= size
        return {"provider": "silence", "fallback": False}

    def _run(self, cmd: list[str]) -> subprocess.CompletedProcess[str]:
        limits = (["-threads", "1", "-filter_threads", "1", "-filter_complex_threads", "1"]
                  if cmd[0] == "ffmpeg" else [])
        result = subprocess.run(
            [self.executables[cmd[0]], *limits, *cmd[1:]], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
            env={"LANG": "C.UTF-8"},
            timeout=_remaining(self.client.deadline, 20), check=False,
        )
        if result.returncode != 0:
            raise ChutesRenderError("audio processing failed")
        return result

    def _duration_sec(self, path: Path) -> float:
        duration = super()._duration_sec(path)
        if not math.isfinite(duration) or not 0 < duration <= _MAX_SCENE_SECONDS + 1:
            raise ChutesRenderError("invalid audio timing")
        return duration


def _read_mp3(output: Path) -> bytes:
    if output.stat().st_size > _MAX_MP3_BYTES:
        raise ChutesRenderError("MP3 output is too large")
    with output.open('rb') as stream:
        data = stream.read(_MAX_MP3_BYTES + 1)
    if not data or len(data) > _MAX_MP3_BYTES or not (
            data.startswith(b'ID3') or (len(data) >= 2 and data[0] == 255 and data[1] & 224 == 224)):
        raise ChutesRenderError("invalid MP3 output")
    return data


def render_script(text: str, language: str, token: str) -> bytes:
    """Render one already-approved script to MP3; caller owns auth and quota gates.

    Never pass a project id or load an existing store. All files and SQLite state
    live in a fresh private TemporaryDirectory, removed on both success/failure.
    """
    lines = parse_script(text)
    preflight(text, language)
    if (not isinstance(token, str) or not 1 <= len(token) <= 4096
            or re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", token) is None):
        raise ValueError("invalid bearer token")
    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        raise ChutesRenderError("ffmpeg and ffprobe are required")
    deadline = time.monotonic() + render_budget(len(lines))
    client = _Client(token, _LANGUAGES[language], deadline)
    client.finalize_reserve = _FINALIZE_SECONDS
    try:
        with tempfile.TemporaryDirectory(prefix="actvoice-chutes-") as temporary:
            root = Path(temporary)
            store = ProjectStore(root=root / "projects", db_path=root / "state.sqlite3")
            project = Project(title="Approved scene", language=language,
                characters=[Character(id=voice, name=voice, voice=voice) for voice in ("Ryan", "Vivian")],
                scenes=[Scene(title="Approved scene", ambience=None, lines=[
                    DialogueLine(speaker_id=voice, text=speech, pause_after_ms=0)
                    for voice, speech in lines])])
            store.save(project)
            renderer = _SceneRenderer(store, client, ffmpeg, ffprobe)
            job = renderer.render_final_mix(project.id)
            if job.status != RenderStatus.done or job.artifact is None:
                if renderer.completed:
                    # No provider calls here: preserve only the validated completed prefix.
                    try:
                        partial = root / 'partial.wav'
                        renderer._concat_wavs(renderer.completed, partial)
                        mp3 = root / 'partial.mp3'
                        renderer._run(['ffmpeg', '-y', '-hide_banner', '-loglevel', 'error',
                                       '-i', str(partial), '-codec:a', 'libmp3lame', '-b:a', '128k', str(mp3)])
                        audio = _read_mp3(mp3)
                    except (ChutesRenderError, OSError, ValueError, subprocess.SubprocessError):
                        if client.rejected:
                            raise AuthorizationRejected('speech provider rejected the request') from None
                        raise ChutesRenderError('partial audio processing failed; no retry attempted') from None
                    raise PartialRenderError(audio, len(renderer.completed), len(lines), client.rejected)
                if client.rejected:
                    raise AuthorizationRejected("speech provider rejected the request")
                raise ChutesRenderError("scene rendering failed; no retry attempted")
            output = (root / "projects" / project.id / "build" / "final_mix.mp3")
            data = _read_mp3(output)
            _remaining(deadline)
            return data
    except ChutesRenderError:
        raise
    except (OSError, ValueError, subprocess.SubprocessError):
        raise ChutesRenderError("scene rendering failed; no retry attempted") from None
    finally:
        client.token = ""
