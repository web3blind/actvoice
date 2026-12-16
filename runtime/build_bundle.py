"""Build-time only: copy two exact public snapshots into a self-contained tree."""
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import urllib.request

from huggingface_hub import HfApi, hf_hub_download
from app.nosana_runtime import SOURCES, write_manifest

root = Path('/opt/qwen-bundle')
root.mkdir(parents=True, exist_ok=True)
api = HfApi(token=False)
with tempfile.TemporaryDirectory() as cache:
    for kind, source in SOURCES.items():
        info = api.model_info(source['repo'], revision=source['revision'], files_metadata=True)
        if info.sha != source['revision'] or info.card_data.license != 'apache-2.0':
            raise RuntimeError('source revision/license mismatch')
        dest = root if kind == 'model' else root/'speech_tokenizer'
        for sibling in info.siblings:
            name = sibling.rfilename
            if name.startswith('.') or (kind == 'model' and name.startswith('speech_tokenizer/')):
                continue
            if Path(name).is_absolute() or '..' in Path(name).parts:
                raise ValueError('unsafe repository path')
            path = hf_hub_download(source['repo'], name, revision=source['revision'],
                cache_dir=cache, token=False)
            target = dest/name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
    license_url = ('https://raw.githubusercontent.com/QwenLM/Qwen3-TTS/'
                   '022e286b98fbec7e1e916cb940cdf532cd9f488e/LICENSE')
    license_text = urllib.request.urlopen(license_url, timeout=30).read()
    if hashlib.sha256(license_text).hexdigest() != 'a44a6081c73ad75f0255bb2bb5cab74ef1829565a895a24e53a4f11290ab7655':
        raise RuntimeError('source license checksum mismatch')
    for name in ('LICENSE-SDK', 'LICENSE-MODEL', 'LICENSE-TOKENIZER'):
        (root/name).write_bytes(license_text)
manifest = write_manifest(root)
print('ACTVOICE_BUNDLE_MANIFEST '+json.dumps(manifest, sort_keys=True), flush=True)
