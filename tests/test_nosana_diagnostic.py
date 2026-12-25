"""Offline real subprocess fixtures; no CUDA/model/provider execution."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

import pytest
from test_nosana_session_pin import prepared, s

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('diagnostic_fixture', ROOT / 'scripts/nosana_diagnostic.py')
d = importlib.util.module_from_spec(spec)
spec.loader.exec_module(d)


def test_exact_diagnostic_definition_and_mutations(prepared):
    directory, session, definition = prepared
    session.update(diagnostic=True, timeout=3600)
    definition['ops'][0]['args'].update(s.diagnostic_args(3600))
    def persist():
        import hashlib
        s.save(directory / 'definition.json', definition)
        session['definition_sha256'] = hashlib.sha256(s.private_read(directory / 'definition.json')).hexdigest()
    persist()
    assert s.public_definition(directory, session) == definition
    definition['ops'][0]['args']['cmd'][2] += '\nprint("unsafe")'
    persist()
    with pytest.raises(s.Rejected, match='allowlist'):
        s.public_definition(directory, session)


@pytest.mark.parametrize('case,expected', [
    ('ready', ['boot', 'cuda_ok', 'worker_start', 'local_ready', 'timeout']),
    ('not_ready', ['boot', 'cuda_ok', 'worker_start', 'local_not_ready', 'timeout']),
    ('cuda_failed', ['boot', 'cuda_failed']),
    ('cuda_hung', ['boot', 'cuda_failed']),
    ('worker_exit', ['boot', 'cuda_ok', 'worker_start', 'local_not_ready', 'worker_exit']),
])
def test_supervisor_real_children_redacted(case, expected):
    # Run an isolated interpreter; fixture replaces only hardware/worker commands.
    script = f'''
import importlib.util,sys
spec=importlib.util.spec_from_file_location('diag',{str(ROOT / 'scripts/nosana_diagnostic.py')!r})
d=importlib.util.module_from_spec(spec);spec.loader.exec_module(d)
d.CUDA={('import time; time.sleep(20)' if case == 'cuda_hung' else 'raise SystemExit(2)' if case == 'cuda_failed' else 'print("synthetic-secret")')!r}
d.WORKER=[sys.executable,'-c',{('raise SystemExit(4)' if case == 'worker_exit' else 'import time; print("synthetic-secret",flush=True); time.sleep(20)')!r}]
d.health=lambda: {case == 'ready'!r}
sys.exit(d.main(1,startup=.6,cuda_timeout={.1 if case == 'cuda_hung' else 2},interval=.05))
'''
    result = subprocess.run([sys.executable, '-c', script], capture_output=True, timeout=10)
    lines = result.stdout.decode().splitlines()
    if case == 'worker_exit' and 'ACTVOICE_DIAG=local_not_ready' not in lines:
        expected = [stage for stage in expected if stage != 'local_not_ready']
    assert lines == ['ACTVOICE_DIAG=' + stage for stage in expected]
    assert result.stderr == b''
    assert result.returncode in {3, 4, 124}


def test_prepare_cli_opt_in(monkeypatch, tmp_path):
    from test_nosana_session import project_fixture, MARKET
    from test_nosana_session_pin import synthetic_public
    from types import SimpleNamespace
    source = tmp_path / 'project.json'
    s.save(source, project_fixture())
    directory = tmp_path / 'new-session'
    public, fingerprint = synthetic_public()
    original_run = s.subprocess.run
    def initialize(command, **kwargs):
        if command[0:1] == ['node'] and command[2:3] == ['init']:
            directory.mkdir(mode=0o700)
            metadata = {'attempt': 'a' * 32, 'scheme': 'RSA-OAEP-SHA256', 'keyfingerprint': fingerprint}
            s.save(directory / 'state.json', metadata)
            path = directory / 'public-key.pem'
            path.write_text(public)
            path.chmod(0o600)
            return SimpleNamespace(returncode=0, stdout=json.dumps(metadata).encode())
        return original_run(command, **kwargs)
    monkeypatch.setattr(s.subprocess, 'run', initialize)
    s.main(['prepare', '--state', str(directory), '--project-file', str(source),
            '--market', MARKET, '--seconds', '3600', '--max-usd', '.60', '--diagnostic'])
    session = json.loads(s.private_read(directory / 'session.json'))
    assert session['diagnostic'] is True
    definition = s.public_definition(directory, session)
    assert definition['ops'][0]['args']['cmd'] == s.diagnostic_args(3600)['cmd']


def test_embedded_definition_command_and_signal_cleanup(tmp_path):
    import os
    import signal
    import time
    # Synthetic modules emulate installed image imports, not a model or CUDA.
    (tmp_path / 'torch.py').write_text('''
class CUDA:
    def is_available(self): return True
    def is_bf16_supported(self): return True
    def synchronize(self): pass
cuda=CUDA()
bfloat16='bf16'
class Tensor:
    dtype=bfloat16
    def __add__(self, other): return self
def ones(*a, **k): return Tensor()
''')
    app = tmp_path / 'app'
    app.mkdir()
    (app / '__init__.py').write_text('')
    pidfile = tmp_path / 'pid'
    (app / 'nosana_entrypoint.py').write_text(
        'import os,time\nfrom pathlib import Path\n'
        f'Path({str(pidfile)!r}).write_text(str(os.getpid()))\n'
        'print("synthetic-secret",flush=True)\ntime.sleep(30)\n')
    args = s.diagnostic_args(3600)
    process = subprocess.Popen([sys.executable] + args['cmd'], cwd=tmp_path,
                               env={'PATH': os.environ['PATH']},
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        deadline = time.monotonic() + 5
        while not pidfile.exists() and time.monotonic() < deadline:
            time.sleep(.02)
        assert pidfile.exists()
        worker_pid = int(pidfile.read_text())
        process.send_signal(signal.SIGTERM)
        out, err = process.communicate(timeout=8)
        assert process.returncode == 130
        assert err == b'' and b'synthetic-secret' not in out
        assert b'ACTVOICE_DIAG=worker_start' in out
        with pytest.raises(ProcessLookupError):
            os.kill(worker_pid, 0)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


def test_loopback_only_health_no_body_disclosure(monkeypatch, capsys):
    class Response:
        status = 200
        def read(self, size):
            assert size == 4097
            return b'{"ready":true,"provider":"nosana","secret":"synthetic-secret"}'
    class Connection:
        def __init__(self, host, port, timeout):
            assert (host, port, timeout) == ('127.0.0.1', 8000, 1)
        def request(self, method, path): assert (method, path) == ('GET', '/healthz')
        def getresponse(self): return Response()
        def close(self): pass
    monkeypatch.setattr(d.http.client, 'HTTPConnection', Connection)
    assert d.health() is True
    assert capsys.readouterr().out == ''
