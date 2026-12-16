"""Container CLI. No implicit token, network downloads or CPU inference."""
import argparse
import json
import os
from pathlib import Path
import sys

from app.nosana_runtime import engine_factory, require_cuda, verify_bundle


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
        manifest = verify_bundle(root)
        # Import/register SDK configs without instantiating any model weights.
        from qwen_tts.core.models.configuration_qwen3_tts import Qwen3TTSConfig
        config = Qwen3TTSConfig.from_pretrained(root, local_files_only=True, trust_remote_code=False)
        tokenizer = json.loads((Path(root)/'speech_tokenizer/config.json').read_text())
        print(json.dumps({'offlineVerified': True, 'modelType': config.model_type,
            'tokenizerModelType': tokenizer['model_type'], 'manifest': manifest}, sort_keys=True))
        return 0
    secret_path = os.environ.get('ACTVOICE_SERVICE_TOKEN_FILE')
    if not secret_path:
        raise RuntimeError('ACTVOICE_SERVICE_TOKEN_FILE required; no default bearer')
    token = Path(secret_path).read_text().strip()
    if len(token) < 32:
        raise RuntimeError('service bearer too short')
    from app.nosana_worker import create_worker
    import uvicorn
    app = create_worker(engine_factory, token=token)
    uvicorn.run(app, host='0.0.0.0', port=8000, workers=1, access_log=False, log_level='warning')
    return 0


if __name__ == '__main__':
    sys.exit(main())
