"""Independent read-only observer. No controller import, locks, writes or signing."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import time

import requests

CM = 'https://client-manager.k8s.prd.nosana.com'
INDEX = 'https://blockchain-indexer.k8s.prd.nos.ci'
DOMAIN = 'node.k8s.prd.nos.ci'
ADDRESS = r'[1-9A-HJ-NP-Za-km-z]{32,44}'
STAGES = frozenset('boot cuda_ok cuda_failed worker_start local_ready local_not_ready worker_exit timeout'.split())
STATUSES = frozenset('running pending stopped success failed finished starting waiting active completed error'.split())


class Rejected(Exception):
    """Never include provider content or credentials in errors."""


def require(ok):
    if not ok:
        raise Rejected('Invalid or mismatched monitor input')


def private_read(path):
    path = Path(path)
    require(path.is_absolute() and '..' not in path.parts)
    require(not any(p.is_symlink() for p in (path, *path.parents)))
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, 'rb') as f:
        info = os.fstat(f.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1)
        raw = f.read(1048577)
    require(len(raw) <= 1048576)
    return raw


def pins(session, job, cid, market, project, node):
    expected = dict(job=job, cid=cid, market=market)
    require(all(isinstance(x, str) and re.fullmatch(ADDRESS, x)
                for x in (job, market, project, node)))
    require(isinstance(cid, str) and re.fullmatch(r'(?:Qm[1-9A-HJ-NP-Za-km-z]{44}|bafy[a-z2-7]{20,100})', cid))
    require(all(session.get(k) == v for k, v in expected.items()))
    return expected | dict(project=project, node=node)


def verify_job(data, pin):
    require(isinstance(data, dict))
    for key, source in [('job', 'address'), ('cid', 'ipfsJob'), ('market', 'market'),
                        ('project', 'project'), ('node', 'node')]:
        require(data.get(source) == pin[key])
    state = data.get('state')
    return state if type(state) is int and state in range(10) else None


def ingress(job):
    raw = hashlib.sha512(f'0:8000:{job}'.encode('ascii')).digest()
    num = int.from_bytes(raw, 'big')
    text = ''
    alphabet = '123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz'
    while num:
        num, digit = divmod(num, 58)
        text = alphabet[digit] + text
    name = ('1' * (len(raw) - len(raw.lstrip(b'\0'))) + text)[:44]
    return f'https://{name}.{DOMAIN}'


def get(url, key=None):
    # Closed origin/path set: even an accidental future caller cannot issue arbitrary GETs.
    allowed = (re.fullmatch(re.escape(INDEX) + '/jobs/' + ADDRESS, url)
               or re.fullmatch(re.escape(CM) + '/jobs/' + ADDRESS + '/node/(ops|endpoints)', url)
               or re.fullmatch(r'https://' + ADDRESS + r'\.node\.k8s\.prd\.nos\.ci/healthz', url))
    require(allowed)
    require(key is None or url.startswith(CM + '/jobs/'))
    headers = {'Authorization': 'Bearer ' + key} if key else {}
    with requests.Session() as s:
        s.trust_env = False
        with s.get(url, headers=headers, timeout=(5, 10), allow_redirects=False, stream=True) as r:
            status = r.status_code
            if status != 200:
                return status, None
            raw = bytearray()
            deadline = time.monotonic() + 15
            for chunk in r.iter_content(16384):
                raw.extend(chunk)
                require(len(raw) <= 1048576 and time.monotonic() < deadline)
            try:
                return status, json.loads(raw)
            except (ValueError, RecursionError):
                return status, None


def marker(frame):
    """Reject non-tts logs, metadata, prefixes, unknown stages and trailing secrets."""
    try:
        outer = json.loads(frame)
        require(isinstance(outer, dict) and outer.get('path') == 'flog')
        require(isinstance(outer.get('data'), str))
        data = json.loads(outer['data'])
        require(isinstance(data, dict) and data.get('opId') == 'tts' and data.get('type') == 'container')
        message = data.get('message')
        require(isinstance(message, str))
        match = re.fullmatch(r'ACTVOICE_DIAG=([a-z_]+)\r?\n?', message)
        require(match is not None and match[1] in STAGES)
        return {'marker': 'ACTVOICE_DIAG=' + match[1]}
    except (Rejected, ValueError, TypeError, RecursionError):
        return None


def snapshot(pin, key=None):
    status, job = get(INDEX + '/jobs/' + pin['job'])
    require(status == 200)
    state = verify_job(job, pin)  # Fail closed before any authenticated traffic.
    out = {'job': pin['job'], 'job_state': state, 'identity_verified': True}
    if key:
        status, ops = get(CM + '/jobs/' + pin['job'] + '/node/ops', key)
        value = ops.get('tts') if isinstance(ops, dict) else None
        out['container_http'] = status
        out['tts_status'] = value if isinstance(value, str) and value in STATUSES else 'unknown'
        status, endpoints = get(CM + '/jobs/' + pin['job'] + '/node/endpoints', key)
        out['endpoints_http'] = status
        value = endpoints.get('status') if isinstance(endpoints, dict) else None
        out['ingress_status'] = value if value in ('ONLINE', 'OFFLINE', 'UNKNOWN') else 'unknown'
    status, health = get(ingress(pin['job']) + '/healthz')
    out['health_http'] = status
    out['ready'] = (status == 200 and isinstance(health, dict)
                    and health.get('provider') == 'nosana' and health.get('ready') is True)
    return out


async def stream(pin, header, seconds, emit):
    import aiohttp
    # Probe the exact job sidecar first; otherwise use the exact pinned node.
    url = f'https://{pin["job"]}.{DOMAIN}'
    timeout = aiohttp.ClientTimeout(total=seconds, connect=5, sock_read=10)
    # Probe is public; transport failure falls back to the exact pinned node.
    async with aiohttp.ClientSession(trust_env=False, timeout=timeout) as client:
        found = False
        try:
            async with client.get(url + '/', allow_redirects=False) as response:
                raw = await response.content.read(257)
                found = response.status == 200 and len(raw) <= 256
                if found:
                    try:
                        found = json.loads(raw) == pin['job']
                    except ValueError:
                        found = False
        except (aiohttp.ClientError, asyncio.TimeoutError):
            found = False
        if not found:
            url = f'https://{pin["node"]}.{DOMAIN}'
        async with client.ws_connect(url.replace('https:', 'wss:'), max_msg_size=65536,
                                     heartbeat=20) as ws:
            require(ws._response.url.host == url.split('//', 1)[1].lower()
                    and ws._response.url.scheme == 'wss'
                    and ws._response.url.port == 443
                    and not ws._response.url.query_string
                    and ws._response.url.path in ('', '/'))
            await ws.send_json({'path': '/flog', 'header': header,
                                'body': {'jobAddress': pin['job'], 'opId': 'tts',
                                         'type': 'container', 'limit': 5000}})
            deadline = time.monotonic() + seconds
            while time.monotonic() < deadline:
                msg = await asyncio.wait_for(ws.receive(), max(.01, deadline - time.monotonic()))
                if msg.type == aiohttp.WSMsgType.TEXT:
                    result = marker(msg.data)
                    if result:
                        emit(result)
                elif msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.ERROR):
                    emit({'logs': 'stream_closed'})
                    break


async def observe(pin, key, header, seconds, emit):
    async def poll():
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            await asyncio.sleep(min(10, max(0, deadline - time.monotonic())))
            if time.monotonic() < deadline:
                emit(await asyncio.to_thread(snapshot, pin, key))
    async def logs():
        if header is None:
            emit({'logs': 'unavailable_without_native_job_authorization'})
            return
        try:
            await stream(pin, header, seconds, emit)
        except asyncio.TimeoutError:
            emit({'logs': 'observation_window_ended'})
    await asyncio.gather(poll(), logs())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('session', 'job', 'cid', 'market', 'project', 'node'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--api-key-file')
    parser.add_argument('--authorization-file', help='Existing native job-owner signed header; never an API key')
    parser.add_argument('--seconds', type=float, default=30)
    args = parser.parse_args(argv)
    emit = lambda value: print(json.dumps(value, sort_keys=True), flush=True)
    try:
        require(math.isfinite(args.seconds) and 1 <= args.seconds <= 600)
        pin = pins(json.loads(private_read(args.session)), args.job, args.cid, args.market, args.project, args.node)
        key = private_read(args.api_key_file).decode().strip() if args.api_key_file else None
        require(key is None or (0 < len(key) <= 8192 and not any(c.isspace() for c in key)))
        emit(snapshot(pin, key))
        header = None
        if args.authorization_file:
            header = private_read(args.authorization_file).decode().strip()
            require(0 < len(header) <= 16384 and '\n' not in header and '\r' not in header)
        asyncio.run(observe(pin, key, header, args.seconds, emit))
        return 0
    except Exception:
        # Includes transport/parser/library errors, whose text can contain signed headers.
        emit({'error': 'monitor_unavailable_or_identity_rejected'})
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
