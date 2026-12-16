"""Configuration doubles only. Actual GPU stability is qualified separately."""
import sys
from types import SimpleNamespace
import pytest
from app import nosana_runtime as runtime


def fake_loader(monkeypatch, tmp_path, supported=True):
    bf16, fp16 = object(), object()
    torch = SimpleNamespace(bfloat16=bf16, float16=fp16,
        cuda=SimpleNamespace(is_bf16_supported=lambda: supported))
    tensor = SimpleNamespace(device=SimpleNamespace(type='cuda'))
    module = SimpleNamespace(parameters=lambda: iter([tensor]), buffers=lambda: iter([]))
    talker = SimpleNamespace(generate=lambda **kwargs: None)
    model = SimpleNamespace(model=SimpleNamespace(parameters=module.parameters, buffers=module.buffers,
        speech_tokenizer=SimpleNamespace(model=module), talker=talker,
        config=SimpleNamespace(talker_config=SimpleNamespace(codec_eos_token_id=2150))))
    calls=[]
    def load(*args, **kwargs):
        calls.append(kwargs)
        return model
    monkeypatch.setattr(runtime, 'require_cuda', lambda: torch)
    monkeypatch.setattr(runtime, 'verify_pinned_bundle', lambda bundle: {})
    monkeypatch.setitem(sys.modules, 'qwen_tts', SimpleNamespace(Qwen3TTSModel=SimpleNamespace(from_pretrained=load)))
    return calls, bf16


def test_qwen_loader_uses_stable_bf16(monkeypatch, tmp_path):
    calls,bf16=fake_loader(monkeypatch,tmp_path)
    runtime.load_engine(tmp_path)
    assert calls[0]['dtype'] is bf16
    assert calls[0]['device_map']=='cuda:0'


def test_no_silent_fp16_fallback_on_unsupported_gpu(monkeypatch, tmp_path):
    calls,_=fake_loader(monkeypatch,tmp_path,supported=False)
    with pytest.raises(RuntimeError, match='BF16'):
        runtime.load_engine(tmp_path)
    assert calls==[]
