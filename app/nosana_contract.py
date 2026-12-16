"""Our optional worker protocol, NOT a native Nosana API."""
from __future__ import annotations

import io
import struct
import wave
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictStr, field_validator

MAX_WAV = 8 * 1024 * 1024
MAX_BODY = 16 * 1024


class SpeechRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    text: StrictStr = Field(min_length=1, max_length=1000)
    language: Literal['Russian', 'English']
    speaker: Literal['Ryan', 'Vivian']

    @field_validator('text')
    @classmethod
    def nonblank(cls, text):
        if not text.strip():
            raise ValueError('blank text')
        return text


def validate_wav(data: bytes) -> None:
    """Structural audio validation; NOT evidence of complete model speech/EOS."""
    try:
        if not 44 <= len(data) <= MAX_WAV:
            raise ValueError('WAV size')
        if data[:4] != b'RIFF' or struct.unpack('<I', data[4:8])[0] + 8 != len(data):
            raise ValueError('WAV length')
        with wave.open(io.BytesIO(data), 'rb') as wav:
            if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getcomptype()) != (1, 2, 24000, 'NONE'):
                raise ValueError('WAV format')
            frames = wav.getnframes()
            if frames < 1 or len(wav.readframes(frames)) != frames * 2:
                raise ValueError('WAV frames')
    except (wave.Error, EOFError, struct.error) as exc:
        raise ValueError('invalid WAV') from None
