"""Container CLI. No implicit token, network downloads or CPU inference."""
import argparse
import json
import os
from pathlib import Path
import sys

from app.nosana_runtime import engine_factory, require_cuda, verify_pinned_bundle


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--offline-verify', action='store_true')
    parser.add_argument('--cuda-check', action='store_true')
    args = parser.parse_args()
    if args.cuda_check:
        try:
            require_cuda()
        except RuntimeError as exc:
            print(str(exc), file=sys.stderr)
            return 3
        return 0
    if args.offline_verify:
        root = os.environ.get('ACTVOICE_QWEN_BUNDLE', '/opt/qwen-bundle')
        manifest = verify_pinned_bundle(root)
        # Import/register SDK configs without instantiating any model weights.
        from qwen_tts.core.models.configuration_qwen3_tts import Qwen3TTSConfig
        config = Qwen3TTSConfig.from_pretrained(root, local_files_only=True, trust_remote_code=False)
        tokenizer = json.loads((Path(root)/'speech_tokenizer/config.json').read_text())
        print(json.dumps({'offlineVerified': True, 'modelType': config.model_type,
            'tokenizerModelType': tokenizer['model_type'], 'manifest': manifest}, sort_keys=True))
        return 0
    secret_path = os.environ.get('ACTVOICE_SERVICE_TOKEN_FILE')
    public_key = os.environ.get('ACTVOICE_BOOTSTRAP_PUBLIC_KEY')
    attempt = os.environ.get('ACTVOICE_BOOTSTRAP_ATTEMPT')
    from app.nosana_worker import create_worker
    import uvicorn
    if public_key is not None or attempt is not None:
        if secret_path is not None:
            raise RuntimeError('bootstrap and token file are mutually exclusive')
        app = create_worker(engine_factory, bootstrap_public_key=public_key, bootstrap_attempt=attempt)
    else:
        if not secret_path:
            raise RuntimeError('public bootstrap key/attempt or service token file required')
        token = Path(secret_path).read_text().strip()
        if len(token) < 32:
            raise RuntimeError('service bearer too short')
        app = create_worker(engine_factory, token=token)
    uvicorn.run(app, host='0.0.0.0', port=8000, workers=1, access_log=False, log_level='warning')
    return 0


if __name__ == '__main__':
    sys.exit(main())
