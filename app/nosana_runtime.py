"""Pinned offline Qwen runtime. Importing this module never imports NN libraries."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import threading

from app.nosana_qwen import MODEL_REPO, MODEL_REVISION, TOKENIZER_REVISION, QwenCandidateEngine

TOKENIZER_REPO = 'Qwen/Qwen3-TTS-Tokenizer-12Hz'
BUDGET = 1536
# Canonical manifest captured from real pinned snapshots in remote build; the
# safetensors hashes independently match the exact HF revision's LFS metadata.
BUNDLE_MANIFEST_SHA256 = '3f2d43a6993327c7756dfe94993383a7bca767b7f734e82cd5f44798db07440f'
MODEL_METADATA = dict(model=MODEL_REPO, model_revision=MODEL_REVISION,
                      model_bundle_manifest_sha=BUNDLE_MANIFEST_SHA256)
SOURCES = {'model': {'repo': MODEL_REPO, 'revision': MODEL_REVISION},
           'tokenizer': {'repo': TOKENIZER_REPO, 'revision': TOKENIZER_REVISION}}


def bundle_files(root):
    root = Path(root).resolve(strict=True)
    files = {}
    for path in sorted(root.rglob('*')):
        resolved = path.resolve(strict=True)
        if not resolved.is_relative_to(root):
            raise ValueError('bundle symlink escapes root')
        if path.is_file() and path != root/'manifest.json':
            relative = path.relative_to(root).as_posix()
            digest = hashlib.sha256()
            with path.open('rb') as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b''):
                    digest.update(block)
            files[relative] = digest.hexdigest()
    return files


def write_manifest(root):
    manifest = {'schema': 1, **SOURCES, 'files': bundle_files(root)}
    (Path(root)/'manifest.json').write_text(json.dumps(manifest, sort_keys=True, indent=2)+'\n')
    return manifest


def verify_bundle(root):
    root = Path(root).resolve(strict=True)
    manifest_path = root/'manifest.json'
    if manifest_path.is_symlink():
        raise ValueError('manifest must be regular file')
    manifest = json.loads(manifest_path.read_text())
    if manifest.get('schema') != 1 or any(manifest.get(k) != v for k, v in SOURCES.items()):
        raise ValueError('bundle provenance mismatch')
    if not manifest.get('files') or manifest['files'] != bundle_files(root):
        raise ValueError('bundle checksum mismatch')
    return manifest


def verify_pinned_bundle(root):
    manifest = verify_bundle(root)
    canonical = json.dumps(manifest, sort_keys=True, separators=(',', ':')).encode()
    if hashlib.sha256(canonical).hexdigest() != BUNDLE_MANIFEST_SHA256:
        raise ValueError('bundle does not match approved content pin')
    return manifest


class EOSCapture:
    """Capture raw talker sequences before SDK discards codec EOS.

    This is instance-scoped, concurrency-one and resets on every request. With
    Transformers 4.57.3 inputs_embeds-only generation, sequences contain generated
    tokens only (characterized separately using a real tiny CPU transformer).
    """
    def __init__(self, talker, eos, *, budget=BUDGET):
        if type(eos) is not int or eos < 0 or not 1 < budget <= BUDGET:
            raise ValueError('invalid EOS contract')
        self.talker, self.eos, self.budget = talker, eos, budget
        self.last_completion = None
        self.calls = 0
        self.lock = threading.Lock()

    def __call__(self, model):
        return self.calls == 1 and self.last_completion is not None

    def inspect(self, output, kwargs):
        if (kwargs.get('input_ids') is not None or kwargs.get('inputs_embeds') is None
                or kwargs.get('max_new_tokens') != self.budget
                or kwargs.get('eos_token_id') != self.eos):
            raise RuntimeError('unqualified generation arguments')
        sequences = output.sequences
        if sequences.ndim != 2 or sequences.shape[0] != 1:
            raise RuntimeError('expected generated batch one')
        tokens = sequences.tolist()[0]
        if (not 1 < len(tokens) < self.budget
                or any(type(t) is not int or t < 0 for t in tokens)
                or tokens[-1] != self.eos or self.eos in tokens[:-1]):
            raise RuntimeError('missing terminal EOS or token budget exhausted')
        self.last_completion = {'tokenCount': len(tokens), 'eos': True, 'budget': self.budget}

    @contextmanager
    def capture(self):
        if not self.lock.acquire(blocking=False):
            raise RuntimeError('concurrent generation forbidden')
        self.last_completion, self.calls = None, 0
        original = self.talker.generate
        had_instance_method = 'generate' in vars(self.talker)
        def instrumented(*args, **kwargs):
            self.calls += 1
            if self.calls != 1 or args:
                raise RuntimeError('expected exactly one keyword-only talker call')
            result = original(**kwargs)
            self.inspect(result, kwargs)
            return result
        self.talker.generate = instrumented
        try:
            yield
            if not self(None):
                raise RuntimeError('generation completion not captured')
        except BaseException:
            self.last_completion = None
            raise
        finally:
            if had_instance_method:
                self.talker.generate = original
            else:
                del self.talker.generate
            self.lock.release()


class OfflineQwenEngine(QwenCandidateEngine):
    def synthesize(self, request):
        with self.completion_guard.capture():
            return super().synthesize(request)


def require_cuda():
    import torch
    if not torch.cuda.is_available():
        raise RuntimeError('CUDA required; CPU fallback forbidden')
    return torch


def load_engine(bundle):
    # No model allocation is permitted before CUDA admission.
    torch = require_cuda()
    if not torch.cuda.is_bf16_supported():
        raise RuntimeError('BF16 CUDA support required; FP16 fallback forbidden')
    os.environ['HF_HUB_OFFLINE'] = '1'
    os.environ['TRANSFORMERS_OFFLINE'] = '1'
    verify_pinned_bundle(bundle)
    bundle = str(Path(bundle).resolve(strict=True))
    from qwen_tts import Qwen3TTSModel
    model = Qwen3TTSModel.from_pretrained(bundle, device_map='cuda:0',
        dtype=torch.bfloat16, attn_implementation='eager', local_files_only=True,
        trust_remote_code=False)
    # Upstream loads speech_tokenizer from this local model tree. Explicitly
    # check its tensors as well as model parameters/buffers before admission.
    tensors = list(model.model.parameters()) + list(model.model.buffers())
    tokenizer = model.model.speech_tokenizer
    tensors += list(tokenizer.model.parameters()) + list(tokenizer.model.buffers())
    if not tensors or any(t.device.type != 'cuda' for t in tensors):
        raise RuntimeError('all model and tokenizer tensors must reside on CUDA')
    eos = model.model.config.talker_config.codec_eos_token_id
    return OfflineQwenEngine(model, model_revision=MODEL_REVISION,
        tokenizer_revision=TOKENIZER_REVISION,
        completion_guard=EOSCapture(model.model.talker, eos))


def engine_factory():
    """Module-level factory remains importable under multiprocessing spawn."""
    return load_engine(os.environ.get('ACTVOICE_QWEN_BUNDLE', '/opt/qwen-bundle'))
