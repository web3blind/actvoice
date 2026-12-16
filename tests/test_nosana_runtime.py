"""CPU logic contracts; stubs are not Qwen/GPU qualification."""
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest


def runtime():
    assert importlib.util.find_spec('app.nosana_runtime') is not None, 'offline loader and EOS guard missing'
    from app import nosana_runtime
    return nosana_runtime


class Sequence:
    def __init__(self, value):
        self.value = value
        self.ndim = 2
        self.shape = (len(value), len(value[0]))
    def tolist(self):
        return self.value


class Talker:
    def __init__(self, tokens):
        self.tokens = tokens
    def generate(self, **kwargs):
        return SimpleNamespace(sequences=Sequence([self.tokens]))


def test_instance_capture_terminal_eos_and_restoration():
    r = runtime()
    talker = Talker([12, 14, 99])
    original = talker.generate
    guard = r.EOSCapture(talker, 99, budget=8)
    with guard.capture():
        result = talker.generate(inputs_embeds=object(), max_new_tokens=8, eos_token_id=99)
        assert result.sequences.tolist() == [[12, 14, 99]]
    assert talker.generate == original
    assert guard(None)
    assert guard.last_completion == {'tokenCount': 3, 'eos': True, 'budget': 8}
    with pytest.raises(RuntimeError):
        with guard.capture():
            pass
    assert not guard(None)  # cannot reuse warmup/previous-request completion


@pytest.mark.parametrize('tokens', [[12, 14], [99, 14], [12]*7+[99], []])
def test_missing_nonterminal_or_cap_eos_fails(tokens):
    r = runtime()
    talker = Talker(tokens)
    guard = r.EOSCapture(talker, 99, budget=8)
    with pytest.raises((RuntimeError, ValueError)):
        with guard.capture():
            talker.generate(inputs_embeds=object(), max_new_tokens=8, eos_token_id=99)
    assert not guard(None)


def test_multiple_calls_and_exception_restore():
    r = runtime()
    talker = Talker([1, 99])
    original = talker.generate
    guard = r.EOSCapture(talker, 99, budget=8)
    with pytest.raises(RuntimeError):
        with guard.capture():
            talker.generate(inputs_embeds=object(), max_new_tokens=8, eos_token_id=99)
            talker.generate(inputs_embeds=object(), max_new_tokens=8, eos_token_id=99)
    assert talker.generate == original
    assert not guard(None)


def test_bundle_integrity_and_external_symlinks(tmp_path):
    r = runtime()
    (tmp_path/'config.json').write_text('{}')
    manifest = r.write_manifest(tmp_path)
    assert r.verify_bundle(tmp_path) == manifest
    with pytest.raises(ValueError, match='approved content pin'):
        r.verify_pinned_bundle(tmp_path)  # matching self-written hashes are not provenance
    (tmp_path/'config.json').write_text('{"changed":true}')
    with pytest.raises(ValueError):
        r.verify_bundle(tmp_path)
    (tmp_path/'config.json').unlink()
    (tmp_path/'config.json').symlink_to('/etc/hosts')
    with pytest.raises(ValueError):
        r.write_manifest(tmp_path)


def test_bundle_extra_file_and_wrong_pin_rejected(tmp_path):
    r = runtime()
    (tmp_path/'config.json').write_text('{}')
    r.write_manifest(tmp_path)
    (tmp_path/'unlisted').write_text('x')
    with pytest.raises(ValueError):
        r.verify_bundle(tmp_path)
    (tmp_path/'unlisted').unlink()
    manifest = json.loads((tmp_path/'manifest.json').read_text())
    manifest['model']['revision'] = 'latest'
    (tmp_path/'manifest.json').write_text(json.dumps(manifest))
    with pytest.raises(ValueError):
        r.verify_bundle(tmp_path)
