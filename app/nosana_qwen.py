"""Unqualified Qwen 0.6B adapter; no runtime/weights installed by ActVoice.

There is deliberately no turnkey loader or deployment entrypoint: tokenizer pin
binding and model EOS/completeness instrumentation are unresolved prerequisites.
"""
from __future__ import annotations

import io
from pathlib import Path
import wave

from app.nosana_contract import SpeechRequest, validate_wav

MODEL_REPO = 'Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice'
MODEL_REVISION = '85e237c12c027371202489a0ec509ded67b5e4b5'
TOKENIZER_REVISION = '7dd38ad4e9bad454aae9cd937d0cd577604fe229'


class QwenCandidateEngine:
    """Wrap an independently pinned/offline-loaded Qwen3TTSModel.

    completion_guard must inspect instrumented generation (including EOS and
    token-cap termination), not just audio. No such qualified guard is supplied.
    An unqualified instance fails warmup and cannot become HTTP-ready.
    """
    provenance = 'nosana'

    def __init__(self, model, *, model_revision, tokenizer_revision, completion_guard=None):
        if (model_revision, tokenizer_revision) != (MODEL_REVISION, TOKENIZER_REVISION):
            raise ValueError('unapproved model revisions')
        self.model = model
        self.completion_guard = completion_guard

    def warmup(self):
        if self.completion_guard is None:
            raise RuntimeError('Qwen EOS/completeness qualification missing')
        import torch
        if not torch.cuda.is_available():
            raise RuntimeError('CUDA required; CPU fallback forbidden')
        tensors = list(self.model.model.parameters()) + list(self.model.model.buffers())
        if not tensors or any(tensor.device.type != 'cuda' for tensor in tensors):
            raise RuntimeError('model tensors must reside on CUDA')
        if not {'ryan', 'vivian'} <= {s.lower() for s in self.model.get_supported_speakers()}:
            raise RuntimeError('presets missing')
        if not {'russian', 'english'} <= {s.lower() for s in self.model.get_supported_languages()}:
            raise RuntimeError('languages missing')
        self.synthesize({'text': 'Ready.', 'language': 'English', 'speaker': 'Ryan'})

    def synthesize(self, request):
        if self.completion_guard is None:
            raise RuntimeError('Qwen EOS/completeness qualification missing')
        payload = SpeechRequest.model_validate(request)
        import numpy as np
        wavs, sr = self.model.generate_custom_voice(text=payload.text, language=payload.language,
            speaker=payload.speaker, non_streaming_mode=True, max_new_tokens=1536)
        # The high-level wrapper alone cannot prove EOS. Guard must be bound to
        # runtime instrumentation; a token-cap result MUST fail closed.
        if not self.completion_guard(self.model):
            raise RuntimeError('speech completeness not proven')
        if sr != 24000 or len(wavs) != 1:
            raise ValueError('model audio format')
        samples = np.asarray(wavs[0])
        if samples.ndim != 1 or not samples.size or not np.isfinite(samples).all():
            raise ValueError('model waveform')
        pcm = (np.clip(samples, -1, 1) * 32767).astype('<i2').tobytes()
        buffer = io.BytesIO()
        with wave.open(buffer, 'wb') as audio:
            audio.setparams((1, 2, sr, 0, 'NONE', 'not compressed'))
            audio.writeframes(pcm)
        data = buffer.getvalue()
        validate_wav(data)
        return data
