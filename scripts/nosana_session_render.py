"""Private child of nosana_session; renders exactly the prepared local snapshot."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys

# Direct script entry must not import app.main (which initializes production data).
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.nosana_session import private_read, require, save, validated_project, valid_endpoint


class LocalSnapshot:
    """RenderService's small store contract, with no default SQLite/data path."""
    def __init__(self, directory, project):
        self.root = directory / 'render'
        self.project = project

    def get(self, project_id):
        require(project_id == self.project.id, 'Only the prepared project is permitted')
        return self.project

    def save(self, project):
        require(project.id == self.project.id)
        self.project = project


class NoFallback:
    def is_available(self):
        return False

    def synthesize(self, **kwargs):
        raise RuntimeError('Session forbids free fallback and inference retries')


def main(directory):
    os.umask(0o077)
    directory = Path(directory)
    session = json.loads(private_read(directory / 'session.json'))
    require(session['phase'] == 'rendering' and valid_endpoint(session['endpoint']))
    raw = private_read(directory / 'project.json')
    require(hashlib.sha256(raw).hexdigest() == session['project_sha256'])
    validated_project(raw)
    token = private_read(directory / 'service-token', 128).decode()
    require(len(token) == 43 and all(c.isascii() and (c.isalnum() or c in '_-') for c in token))
    from app.models import Project
    from app.nosana_tts import NosanaHTTPProvider, OptionalNosanaProvider
    from app.render import RenderService
    marker = os.open(directory / 'render-started', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        os.fsync(marker)
    finally:
        os.close(marker)
    project = Project.model_validate_json(raw)
    store = LocalSnapshot(directory, project)
    remote = NosanaHTTPProvider(session['endpoint'], token)
    provider = OptionalNosanaProvider(remote, free=NoFallback())
    result = RenderService(store, tts_provider=provider).render_final_mix(project.id)
    require(result.status == 'done' and result.artifact is not None, 'One-project render failed')
    manifest = json.loads(Path(result.artifact.render_manifest_path).read_text())
    lines = [line for scene in manifest['scenes'] for line in scene['timing_map']['lines']]
    require(lines and all(line['tts_provider'] == 'nosana' and not line['tts_fallback_used'] for line in lines),
            'Unexpected rendering provenance')
    save(directory / 'render-receipt.json', {'project_id': project.id, 'provider': 'nosana',
                                           'line_count': len(lines),
                                           'artifact': result.artifact.model_dump(mode='json')})


if __name__ == '__main__':
    try:
        main(sys.argv[1])
    except BaseException:
        # Never log project text, URLs, credentials or arbitrary renderer errors.
        sys.exit(1)
