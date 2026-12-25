"""Fixed same-image supervisor, embedded verbatim in the public definition.

Only constant stage lines reach logs. No worker output, headers, bodies or env.
"""
import http.client
import json
import os
import signal
import subprocess
import sys
import time

CUDA = ('import torch; assert torch.cuda.is_available(); '
        'assert torch.cuda.is_bf16_supported(); '
        'x=torch.ones(1,device="cuda",dtype=torch.bfloat16); '
        'assert (x+x).dtype == torch.bfloat16; torch.cuda.synchronize()')
WORKER = [sys.executable, '-m', 'app.nosana_entrypoint']


def emit(stage):
    print('ACTVOICE_DIAG=' + stage, flush=True)


def stop(process):
    # The group also owns the worker's spawned engine, even if its parent exited.
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait(timeout=3)


def health():
    connection = http.client.HTTPConnection('127.0.0.1', 8000, timeout=1)
    try:
        connection.request('GET', '/healthz')
        response = connection.getresponse()
        if response.status != 200:
            return False
        raw = response.read(4097)
        if len(raw) > 4096:
            return False
        data = json.loads(raw)
        return isinstance(data, dict) and data.get('ready') is True and data.get('provider') == 'nosana'
    except (OSError, ValueError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def interrupted(*_):
    raise KeyboardInterrupt


def main(lifetime, *, startup=600, cuda_timeout=30, interval=5):
    emit('boot')
    process = None
    began = time.monotonic()
    try:
        process = subprocess.Popen([sys.executable, '-c', CUDA], start_new_session=True,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            ok = process.wait(timeout=cuda_timeout) == 0
        except subprocess.TimeoutExpired:
            ok = False
        finally:
            stop(process)
        process = None
        if not ok:
            emit('cuda_failed')
            return 3
        emit('cuda_ok')
        process = subprocess.Popen(WORKER, start_new_session=True,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        emit('worker_start')
        ready = False
        not_ready_reported = False
        while time.monotonic() - began < lifetime:
            if process.poll() is not None:
                emit('worker_exit')
                return process.returncode if process.returncode > 0 else 1
            if not ready:
                ready = health()
                if ready:
                    emit('local_ready')
                elif not not_ready_reported:
                    emit('local_not_ready')
                    not_ready_reported = True
                if not ready and time.monotonic() - began >= startup:
                    emit('timeout')
                    return 124
            time.sleep(interval)
        emit('timeout')
        return 124
    except KeyboardInterrupt:
        return 130
    finally:
        if process is not None:
            stop(process)


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGINT, interrupted)
    try:
        seconds = int(sys.argv[1])
        if not 3600 <= seconds <= 14400:
            raise ValueError
        sys.exit(main(seconds))
    except Exception:
        # Never allow exception rendering to disclose runtime material.
        sys.exit(1)
