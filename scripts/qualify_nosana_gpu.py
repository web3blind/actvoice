"""Bounded real GPU qualification; only non-sensitive fixed text, no lifecycle key."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
from urllib.parse import urlsplit

from app.models import Character, DialogueLine, Scene
from app.nosana_tts import NosanaHTTPProvider, OptionalNosanaProvider
from app.render import RenderService
from app.store import ProjectStore


def main():
    endpoint = os.environ['ACTVOICE_QA_ENDPOINT']
    parsed = urlsplit(endpoint)
    if (parsed.scheme != 'https' or parsed.username or parsed.password or parsed.query or parsed.fragment
            or parsed.path not in ('', '/') or parsed.port is not None
            or not re.fullmatch(r'[1-9A-HJ-NP-Za-km-z]{32,44}\.node\.k8s\.prd\.nos\.ci', parsed.hostname or '')):
        raise ValueError('Unapproved operator-controlled Nosana endpoint')
    token = os.environ['ACTVOICE_GPU_QA_TOKEN']
    job = os.environ['ACTVOICE_QA_JOB_ID']
    if not re.fullmatch(r'[1-9A-HJ-NP-Za-km-z]{32,44}', job):
        raise ValueError('Invalid job identity')

    class NoFallback:
        def is_available(self):
            return False
        def synthesize(self, **kwargs):
            raise RuntimeError('GPU qualification forbids fallback')

    class MeasuredClient(NosanaHTTPProvider):
        def synthesize(self, **kwargs):
            start = time.monotonic()
            result = super().synthesize(**kwargs)
            self.last_latency = time.monotonic() - start
            return result

    remote = MeasuredClient(endpoint, token)
    provider = OptionalNosanaProvider(remote, free=NoFallback())
    examples = [
        ('ru-ryan', 'ru', 'Ryan', 'Это настоящая русская речь на GPU. Начало и конец реплики должны быть слышны полностью.'),
        ('en-ryan', 'en', 'Ryan', 'This is real speech on a Nosana GPU. The sentence ends here.'),
        ('ru-vivian', 'ru', 'Vivian', 'Это второй голос. У каждого персонажа должен быть свой голос. Реплика заканчивается здесь.'),
    ]
    with tempfile.TemporaryDirectory(prefix='actvoice-live-') as directory:
        store = ProjectStore(Path(directory)/'projects')
        for name, language, voice, text in examples:
            project = store.create_project(name, language)
            character = Character(name=voice, provider='nosana', voice=voice)
            store.add_character(project.id, character)
            scene = Scene(title=name, ambience='prototype_no_external_sfx')
            store.add_scene(project.id, scene)
            store.add_line(project.id, scene.id, DialogueLine(speaker_id=character.id, text=text, pause_after_ms=0))
            result = RenderService(store, tts_provider=provider).render_final_mix(project.id)
            if result.status != 'done':
                raise RuntimeError('Actual remote render failed (no retry or fallback)')
            manifest = json.loads(Path(result.artifact.render_manifest_path).read_text())
            line = manifest['scenes'][0]['timing_map']['lines'][0]
            assert line['tts_provider'] == 'nosana' and line['tts_voice'] == voice
            assert not line['tts_fallback_used']
            assert line['tts_model_revision'] == '85e237c12c027371202489a0ec509ded67b5e4b5'
            audio = Path(result.artifact.mp3_path).read_bytes()
            if len(audio) > 1024*1024:
                raise ValueError('Bounded audio evidence too large')
            probe = json.loads(subprocess.check_output(['ffprobe','-v','error','-show_entries',
                'stream=codec_name,sample_rate,channels:format=duration','-of','json',result.artifact.mp3_path]))
            receipt = {'name':name,'text':text,'language':language,'job':job,'synthetic':False,
                'diagnostic_overlay':os.environ.get('ACTVOICE_QA_DIAGNOSTIC_OVERLAY') == 'true',
                'latency_seconds':remote.last_latency,'duration_seconds':float(probe['format']['duration']),
                'line':line,'probe':probe,'mp3_sha256':hashlib.sha256(audio).hexdigest(),
                'mp3_base64':base64.b64encode(audio).decode()}
            # Public CI evidence is only fixed non-sensitive speech. Never log the token.
            print('ACTVOICE_REAL_GPU_AUDIO='+json.dumps(receipt,ensure_ascii=False),flush=True)


if __name__ == '__main__':
    main()
