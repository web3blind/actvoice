"""Opt-in trusted-endpoint client. Never rents jobs or retries paid inference."""
from __future__ import annotations

import os
import tempfile
import time
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlsplit

import requests

from app.nosana_contract import MAX_WAV, SpeechRequest, validate_wav
from app.tts import (
    EDGE_DEFAULT_EN_VOICE, EDGE_DEFAULT_RU_VOICE,
    RHVOICE_DEFAULT_EN_VOICE, RHVOICE_DEFAULT_RU_VOICE,
    FallbackTTSProvider, SynthesisResult, VoiceInfo,
)


class NosanaHTTPProvider:
    name = 'nosana'

    def __init__(self, endpoint: str, token: str, *, allow_local_http=False):
        try:
            url = urlsplit(endpoint)
            valid_transport = url.scheme == 'https' or (
                allow_local_http and url.scheme == 'http' and url.hostname in {'localhost', '127.0.0.1', '::1'})
            if (not valid_transport or not url.hostname or url.username is not None or url.password is not None
                    or '?' in endpoint or '#' in endpoint or '\\' in endpoint
                    or any(ord(c) <= 32 for c in endpoint)):
                raise ValueError
            _ = url.port
        except ValueError:
            raise ValueError('invalid trusted TTS endpoint') from None
        if not token or any(ord(c) < 33 or ord(c) > 126 for c in token):
            raise ValueError('invalid service bearer')
        self.endpoint = endpoint.rstrip('/') + '/synthesize'
        self.token = token

    def synthesize(self, *, text, voice, output_path, language='Russian', rate=100, pitch=100, volume=100):
        if (rate, pitch, volume) != (100, 100, 100):
            raise ValueError('Nosana prototype supports neutral prosody only')
        payload = SpeechRequest(text=text, speaker=voice, language=language).model_dump()
        try:
            # Session has no retries and ignores ambient proxies/netrc credentials.
            with requests.Session() as session:
                session.trust_env = False
                with session.post(self.endpoint, json=payload, headers={'Authorization': 'Bearer ' + self.token},
                                  stream=True, allow_redirects=False, timeout=(5, 135)) as response:
                    if response.status_code != 200 or response.headers.get('Content-Type', '').split(';')[0] != 'audio/wav':
                        raise ValueError('TTS response rejected')
                    provenance = response.headers.get('X-ActVoice-Provider')
                    if provenance not in {'fixture', 'nosana'}:
                        raise ValueError('TTS provenance missing')
                    metadata = {}
                    if provenance == 'nosana':
                        from app.nosana_runtime import MODEL_METADATA
                        metadata = {key: response.headers.get('X-ActVoice-'+key.replace('_', '-'))
                                    for key in MODEL_METADATA}
                        if metadata != MODEL_METADATA:
                            raise ValueError('TTS model provenance missing or unapproved')
                    data = bytearray()
                    deadline = time.monotonic() + 135
                    for chunk in response.iter_content(65536):
                        data.extend(chunk)
                        if len(data) > MAX_WAV or time.monotonic() > deadline:
                            raise ValueError('TTS response limit')
            validate_wav(bytes(data))
        except (requests.RequestException, ValueError):
            # Do not expose remote body, URL, text, bearer or requests exception.
            raise RuntimeError('optional TTS service failed') from None
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        temp = None
        try:
            with tempfile.NamedTemporaryFile(dir=output_path.parent, prefix='.tts-', delete=False) as handle:
                temp = Path(handle.name)
                handle.write(data)
            temp.replace(output_path)
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
        return SynthesisResult(provider=provenance, voice=voice, path=output_path, **metadata)


class OptionalNosanaProvider:
    """Only explicit nosana lines cross the optional remote boundary."""
    name = 'optional-nosana'

    def __init__(self, remote=None, *, free=None):
        self.remote = remote
        self.free = free or FallbackTTSProvider()

    def is_available(self):
        return self.remote is not None or self.free.is_available()

    def list_voices(self):
        voices = self.free.list_voices()
        if self.remote is not None:
            voices += [VoiceInfo('nosana', speaker, lang) for lang in ('ru', 'en') for speaker in ('Ryan', 'Vivian')]
        return voices

    def synthesize(self, *, text, voice, output_path, provider=None, fallback_voice=None,
                   language='Russian', rate=100, pitch=100, volume=100):
        common = dict(text=text, output_path=output_path, rate=rate, pitch=pitch, volume=volume)
        if provider != 'nosana':
            return self.free.synthesize(**common, voice=voice, provider=provider, fallback_voice=fallback_voice)
        try:
            if self.remote is None:
                raise RuntimeError('disabled')
            return self.remote.synthesize(**common, voice=voice, language=language)
        except Exception:
            # Never propagate arbitrary remote exceptions into public render manifests.
            ru = language == 'Russian'
            result = self.free.synthesize(**common, provider='edge',
                voice=EDGE_DEFAULT_RU_VOICE if ru else EDGE_DEFAULT_EN_VOICE,
                fallback_voice=RHVOICE_DEFAULT_RU_VOICE if ru else RHVOICE_DEFAULT_EN_VOICE)
            return replace(result, fallback_used=True, fallback_reason='optional Nosana unavailable or unsupported')


def configured_optional_provider(free):
    if os.getenv('ACTVOICE_NOSANA_ENABLED') != '1':
        return free
    remote = NosanaHTTPProvider(os.environ['ACTVOICE_NOSANA_ENDPOINT'], os.environ['ACTVOICE_NOSANA_SERVICE_TOKEN'])
    return OptionalNosanaProvider(remote, free=free)
