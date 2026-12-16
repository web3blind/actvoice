"""Remote CPU characterization only, never Qwen inference or a GPU claim."""
import importlib.metadata
import json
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
