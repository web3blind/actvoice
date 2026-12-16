"""Remote CPU characterization only, never Qwen inference or a GPU claim."""
import base64
import hashlib
import importlib.metadata
import inspect
import json
from pathlib import Path
import subprocess
import tempfile
import torch
from transformers import GPT2Config, GPT2LMHeadModel, LogitsProcessor, LogitsProcessorList
from app.nosana_runtime import EOSCapture
from qwen_tts import Qwen3TTSModel


class ForceTokens(LogitsProcessor):
    def __init__(self):
        self.step = 0
    def __call__(self, input_ids, scores):
        assert input_ids.shape[1] == self.step
        token = [3, 4, 9][self.step]
        scores.fill_(-float('inf'))
        scores[:, token] = 0
        self.step += 1
        return scores


torch.manual_seed(7)
model = GPT2LMHeadModel(GPT2Config(vocab_size=16, n_positions=32, n_embd=16,
    n_layer=1, n_head=1, bos_token_id=1, eos_token_id=9, pad_token_id=0)).eval()
embeddings = model.get_input_embeddings()(torch.tensor([[1, 2, 3, 4]]))
guard = EOSCapture(model, 9, budget=8)
with torch.inference_mode(), guard.capture():
    result = model.generate(inputs_embeds=embeddings, max_new_tokens=8, eos_token_id=9,
        return_dict_in_generate=True, do_sample=False,
        logits_processor=LogitsProcessorList([ForceTokens()]))
assert result.sequences.tolist() == [[3, 4, 9]]
assert guard.last_completion == {'tokenCount': 3, 'eos': True, 'budget': 8}
print('ACTVOICE_TRANSFORMERS_CHARACTERIZATION '+json.dumps({
    'torch': torch.__version__, 'transformers': importlib.metadata.version('transformers'),
    'qwen-tts': importlib.metadata.version('qwen-tts'), 'qwenSdkImport': Qwen3TTSModel.__name__,
    'inputEmbeddingTokens': 4, 'generatedSequence': result.sequences.tolist(),
    'completion': guard.last_completion, 'qwenInference': False, 'gpuQualification': False}, sort_keys=True))

# Exercise the exact image's native OpenSSL primitive, never print test key/token.
from app.nosana_bootstrap import create_bootstrap
from app.nosana_runtime import engine_factory
from app.nosana_worker import create_worker
with tempfile.TemporaryDirectory(prefix='actvoice-crypto-probe-') as directory:
    private = Path(directory)/'key.pem'
    subprocess.run(['openssl','genpkey','-algorithm','RSA','-pkeyopt','rsa_keygen_bits:2048',
        '-out',str(private)],capture_output=True,check=True,timeout=10)
    public = subprocess.run(['openssl','pkey','-in',str(private),'-pubout'],
        capture_output=True,check=True,timeout=10).stdout.decode()
    attempt = '34'*16
    token, envelope = create_bootstrap(public, attempt)
    recovered = subprocess.run(['openssl','pkeyutl','-decrypt','-inkey',str(private),
        '-pkeyopt','rsa_padding_mode:oaep','-pkeyopt','rsa_oaep_md:sha256',
        '-pkeyopt','rsa_mgf1_md:sha256','-pkeyopt',
        'rsa_oaep_label:'+('ACTVOICE-BOOTSTRAP-v1:'+attempt).encode().hex()],
        input=base64.b64decode(envelope['ciphertext']),capture_output=True,check=True,timeout=10).stdout
    assert recovered == token.encode()
    app = create_worker(engine_factory, bootstrap_public_key=public, bootstrap_attempt=attempt)
    assert '/bootstrap' in {route.path for route in app.routes}
    del token, recovered
try:
    engine_factory()
except RuntimeError as exc:
    assert str(exc) == 'CUDA required; CPU fallback forbidden'
else:
    raise AssertionError('CPU factory must never create a Qwen engine')
source = Path(inspect.getfile(Qwen3TTSModel))
print('ACTVOICE_RUNTIME_CHARACTERIZATION '+json.dumps({'opensslBootstrapRoundTrip': True,
    'workerBootstrapRegistered': True, 'realFactoryCpuRejectedBeforeAllocation': True,
    'sdkWrapperSourceSha256':hashlib.sha256(source.read_bytes()).hexdigest()},sort_keys=True))
