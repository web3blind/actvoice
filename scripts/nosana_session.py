"""User-local, one-shot credit lease. No server/MCP integration or ambient credentials."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_CEILING
import fcntl
import hashlib
import importlib
import json
import os
from pathlib import Path
import re
import signal
import shutil
import stat
import subprocess
import sys
import time
import uuid

import requests

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))
CM = 'https://client-manager.k8s.prd.nosana.com'
HM = 'https://host-manager.k8s.prd.nosana.com'
INDEX = 'https://blockchain-indexer.k8s.prd.nos.ci'
GATEWAY = 'https://nosana.mypinata.cloud/ipfs/'
PINATA = 'https://api.pinata.cloud'
IMAGE = 'ghcr.io/web3blind/actvoice-nosana@sha256:85092edf7cbf1827df4676f2dc7e8b0e3e53c2a2e486ce075fdb4b46ece72265'
ADDRESS = r'[1-9A-HJ-NP-Za-km-z]{32,44}'
CID = r'(?:Qm[1-9A-HJ-NP-Za-km-z]{44}|bafy[a-z2-7]{20,100})'


class Rejected(RuntimeError):
    """Safe fixed messages only; never remote response text."""


class ProviderStatus(Rejected):
    health_kind = 'unknown'

    def __init__(self, status):
        super().__init__('Provider request rejected or uncertain; no automatic retry')
        self.status = status


def require(condition, message='Session rejected'):
    if not condition:
        raise Rejected(message)


def money(value):
    try:
        require(not isinstance(value, bool))
        amount = Decimal(str(value))
        require(amount.is_finite() and amount >= 0)
        return amount
    except (InvalidOperation, ValueError, TypeError):
        raise Rejected('Invalid nonnegative amount') from None


def outside(path):
    path = Path(path)
    require(path.is_absolute() and '..' not in path.parts, 'Use an absolute private path')
    require(not path.is_relative_to(REPO), 'State and credentials must be outside the repository')
    for part in (path, *path.parents):
        require(not part.is_symlink(), 'Symlink rejected')
    return path


def private_read(path, limit=2 * 1024 * 1024):
    path = outside(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1,
                'Require an owned, single-link 0600 file')
        raw = stream.read(limit + 1)
    require(len(raw) <= limit, 'File too large')
    return raw


def save(path, value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2).encode()
    temp = path.with_name('.' + path.name + '-' + uuid.uuid4().hex)
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        temp.unlink(missing_ok=True)


@contextmanager
def locked(directory):
    directory = outside(directory)
    info = directory.stat()
    require(directory.is_dir() and info.st_uid == os.getuid()
            and stat.S_IMODE(info.st_mode) == 0o700, 'Require an owned 0700 session directory')
    fd = os.open(directory / 'session.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        require(stat.S_IMODE(info.st_mode) == 0o600 and info.st_uid == os.getuid() and info.st_nlink == 1)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Rejected('Session already in use') from None
        yield directory
    finally:
        os.close(fd)


def health_failure_kind(response):
    # Never retain arbitrary headers, body text or error details in the session.
    mime = response.headers.get('Content-Type', '').split(';')[0].strip().lower()
    if mime == 'text/html':
        return 'html'
    if mime == 'application/json' and not response.headers.get('Content-Encoding'):
        try:
            data = json.loads(next(response.iter_content(513), b'').decode('utf-8'))
            if data == {'provider': 'nosana', 'ready': False} and data['ready'] is False:
                return 'worker_not_ready'
        except (ValueError, requests.RequestException, RecursionError):
            return 'unknown'
    return 'unknown'


class HTTP:
    def __init__(self, key=None):
        self.key = key

    def headers(self, origin):
        # Auth is sent exclusively to the lifecycle API, never IPFS/worker/redirects.
        require(origin in {CM, HM, INDEX, GATEWAY} or valid_endpoint(origin))
        if origin == CM:
            require(self.key is not None, 'Local API key required')
            return {'Authorization': 'Bearer ' + self.key}
        return {}

    def call(self, method, origin, path, body=None, idempotency=None):
        headers = self.headers(origin)
        if idempotency:
            headers['Idempotency-Key'] = idempotency
        try:
            with requests.Session() as session:
                session.trust_env = False
                with session.request(method, origin + path, json=body, headers=headers,
                                     timeout=(5, 15), allow_redirects=False, stream=True) as response:
                    if response.status_code != 200:
                        failure = ProviderStatus(response.status_code)
                        if path == '/healthz' and failure.status == 503:
                            failure.health_kind = health_failure_kind(response)
                        raise failure
                    raw = bytearray()
                    deadline = time.monotonic() + 20
                    for chunk in response.iter_content(16384):
                        raw.extend(chunk)
                        require(len(raw) <= 2 * 1024 * 1024 and time.monotonic() < deadline,
                                'Provider response limit')
                    return json.loads(raw)
        except (requests.RequestException, ValueError):
            raise Rejected('Provider request failed or uncertain; no automatic retry') from None


def kit_publication_key():
    """Use only the explicitly public, rate-limited default from the audited SDK revision."""
    url = ('https://raw.githubusercontent.com/nosana-ci/nosana-kit/'
           '1d0957a4fea5e5f51416c870b71effe7738cbe71/packages/ipfs/src/defaults/index.ts')
    with requests.Session() as client:
        client.trust_env = False
        response = client.get(url, allow_redirects=False, timeout=(5, 10))
    require(response.status_code == 200 and hashlib.sha256(response.content).hexdigest() ==
            '6e3a429e2d2f3eacd5efd9644eadaf8a2df05e5c65fe0d058d352ab06e8bd9d4', 'Unexpected kit source')
    matches = re.findall(rb'eyJ[\w-]+\.[\w-]+\.[\w-]+', response.content)
    require(len(matches) == 1, 'Invalid kit default')
    return matches[0].decode('ascii')


class PinHTTP(HTTP):
    """Explicit Pinata credential, never a Nosana lifecycle key."""

    def headers(self, origin):
        require(origin in {PINATA, GATEWAY}, 'Untrusted publication origin')
        if origin == PINATA:
            require(self.key is not None, 'User-owned Pinata key required')
            return {'Authorization': 'Bearer ' + self.key}
        return {}


def publication_confirmation(session):
    return 'PUBLISH-' + session['attempt'] + '-SHA256-' + session['definition_sha256']


def diagnostic_args(seconds):
    require(type(seconds) is int and 3600 <= seconds <= 14400, 'Invalid diagnostic lifetime')
    source = (REPO / 'scripts/nosana_diagnostic.py').read_text()
    return {'entrypoint': ['python'], 'cmd': ['-u', '-c', source, str(seconds)]}


def public_definition(directory, session):
    """Read only allowlisted public files; never project, private key or service token."""
    raw = private_read(directory / 'definition.json', 16384)
    require(hashlib.sha256(raw).hexdigest() == session['definition_sha256'],
            'Definition changed after preparation')
    definition = json.loads(raw)
    public = private_read(directory / 'public-key.pem', 4096).decode('ascii')
    require(re.fullmatch(r'-----BEGIN PUBLIC KEY-----\n[A-Za-z0-9+/=\n]+\n-----END PUBLIC KEY-----\n?', public)
            is not None, 'Require an RSA SPKI public key only')
    attempt = session['attempt']
    require(isinstance(attempt, str) and re.fullmatch(r'[0-9a-f]{32}', attempt) is not None,
            'Invalid bootstrap attempt')
    expected = {'version': '0.1', 'type': 'container', 'ops': [
        {'id': 'tts', 'type': 'container/run', 'args': {'image': IMAGE, 'gpu': True,
         'expose': 8000, 'env': {'ACTVOICE_BOOTSTRAP_PUBLIC_KEY': public,
                               'ACTVOICE_BOOTSTRAP_ATTEMPT': attempt}}}]}
    mode = session.get('diagnostic', False)
    require(type(mode) is bool, 'Invalid diagnostic opt-in')
    if mode:
        expected['ops'][0]['args'].update(diagnostic_args(session.get('timeout')))
    # Serialized comparison also distinguishes true from 1, and 8000 from 8000.0.
    require(json.dumps(definition, sort_keys=True) == json.dumps(expected, sort_keys=True),
            'Public definition violates strict allowlist')
    metadata = json.loads(private_read(directory / 'state.json', 4096))
    require(metadata.get('attempt') == attempt and metadata.get('scheme') == 'RSA-OAEP-SHA256',
            'Bootstrap metadata mismatch')
    # Node is already a bootstrap prerequisite. Parse PUBLIC material only, over stdin.
    script = """const {createPublicKey,createHash}=require('node:crypto');
const fs=require('node:fs');
const k=createPublicKey(fs.readFileSync(0));
if(k.asymmetricKeyType!=='rsa'||k.asymmetricKeyDetails.modulusLength<2048)process.exit(1);
process.stdout.write(createHash('sha256').update(k.export({type:'spki',format:'der'})).digest('hex'));
"""
    parsed = subprocess.run(['node', '-e', script], input=public.encode(), capture_output=True,
                            timeout=10, env=child_env())
    require(parsed.returncode == 0 and parsed.stdout.decode('ascii') == metadata.get('keyfingerprint'),
            'RSA public key fingerprint rejected')
    return definition


def publication_readback(http, directory, session):
    require(session.get('publication_phase') in {'readback_required', 'verified'},
            'No known publication CID; recover exact outcome manually, never republish')
    cid = session.get('publication_cid')
    require(isinstance(cid, str) and re.fullmatch(CID, cid) is not None, 'Invalid public job CID')
    definition = public_definition(directory, session)
    fetched = http.call('GET', GATEWAY, cid)
    require(json.dumps(fetched, sort_keys=True) == json.dumps(definition, sort_keys=True),
            'Published CID readback differs')
    session['publication_phase'] = 'verified'
    save(directory / 'session.json', session)
    return {'publication_phase': 'verified', 'cid': cid}


def publish(http, directory, session, confirmation):
    require(session['phase'] == 'prepared' and not session.get('publication_phase'),
            'Publication consumed or lease already started; never republish')
    require(confirmation == publication_confirmation(session), 'Explicit public publication approval required')
    definition = public_definition(directory, session)
    session['publication_phase'] = 'uncertain'
    # Durable one-shot public-write latch; a timeout/crash must not authorize another POST.
    save(directory / 'session.json', session)
    # Pinata's current schema requires this wrapper; CID resolves to its content.
    posted = http.call('POST', PINATA, '/pinning/pinJSONToIPFS', {'pinataContent': definition})
    cid = posted.get('IpfsHash') if isinstance(posted, dict) else None
    require(isinstance(cid, str) and re.fullmatch(CID, cid) is not None,
            'Publication result uncertain; recover exact outcome manually, never republish')
    session.update(publication_phase='readback_required', publication_cid=cid)
    save(directory / 'session.json', session)
    return publication_readback(http, directory, session)


def valid_endpoint(endpoint):
    return isinstance(endpoint, str) and re.fullmatch(
        r'https://' + ADDRESS + r'\.node\.k8s\.prd\.nos\.ci', endpoint) is not None


def quote(http, market, seconds):
    require(re.fullmatch(ADDRESS, market) is not None and type(seconds) is int and 3600 <= seconds <= 14400,
            'Choose a market and 3600–14400 seconds; no renewal')
    entries = http.call('GET', HM, '/markets/')
    require(isinstance(entries, list))
    matches = [item for item in entries if item.get('address') == market]
    require(len(matches) == 1 and matches[0].get('client') is True, 'Market is not credit eligible')
    entry = matches[0]
    rate = money(entry.get('usd_reward_per_hour'))
    fee = money(entry.get('network_fee_percentage'))
    require(rate > 0 and fee <= 100, 'Unknown market price')
    queue = http.call('GET', INDEX, '/markets/' + market)
    require(queue.get('address') == market)
    nodes = queue.get('nodesInQueue')
    require(type(nodes) is int and nodes > 0, 'No queued GPU node; do not rent blindly')
    require(type(queue.get('updatedAt')) is int and abs(time.time() - queue['updatedAt']) <= 300,
            'Availability snapshot is stale')
    total = (rate * (1 + fee / 100) * Decimal(seconds) / 3600).quantize(
        Decimal('0.000001'), rounding=ROUND_CEILING)
    return {'market': market, 'name': entry.get('name'), 'timeout': seconds,
            'maximum_quoted_usd': str(total), 'nodes_in_queue': nodes,
            'timestamp': int(time.time())}


def validated_project(raw):
    # No app.main, store, sqlite, torch or model imports during preparation.
    from app.models import Project
    from app.nosana_contract import SpeechRequest
    project = Project.model_validate_json(raw)
    require(project.language in {'ru', 'en'}, 'Only ru/en projects are qualified')
    characters = {c.id: c for c in project.characters}
    require(len(characters) == len(project.characters), 'Duplicate character IDs')
    count = 0
    for scene in project.scenes:
        for line in scene.lines:
            character = characters.get(line.speaker_id)
            if character is None or character.provider.value != 'nosana':
                raise Rejected('Session renders only explicitly selected Nosana lines')
            require((line.rate, line.pitch, line.volume) == (100, 100, 100), 'Only neutral prosody is qualified')
            SpeechRequest.model_validate({'text': line.text, 'speaker': character.voice,
                                          'language': 'Russian' if project.language == 'ru' else 'English'})
            count += 1
    require(0 < count <= 100, 'Select one project with 1–100 Nosana lines')
    return project.model_dump(mode='json')


def prepare(directory, project_file, market, seconds, cap, diagnostic=False):
    directory = outside(directory)
    require(re.fullmatch(ADDRESS, market) is not None and type(seconds) is int and 3600 <= seconds <= 14400)
    require(money(cap) > 0, 'Positive USD cap required')
    project = validated_project(private_read(project_file))
    # Existing bootstrap validates exclusive creation and generates only local key material.
    result = subprocess.run(['node', str(REPO / 'scripts/nosana_access.mjs'), 'init', str(directory)],
                            capture_output=True, timeout=30, env=child_env())
    require(result.returncode == 0, 'Local bootstrap initialization failed')
    public = json.loads(result.stdout)
    definition = {'version': '0.1', 'type': 'container', 'ops': [
        {'id': 'tts', 'type': 'container/run', 'args': {'image': IMAGE, 'gpu': True,
         'expose': 8000, 'env': {
             'ACTVOICE_BOOTSTRAP_PUBLIC_KEY': private_read(directory / 'public-key.pem').decode(),
             'ACTVOICE_BOOTSTRAP_ATTEMPT': public['attempt']}}}]}
    require(type(diagnostic) is bool, 'Invalid diagnostic opt-in')
    if diagnostic:
        definition['ops'][0]['args'].update(diagnostic_args(seconds))
    save(directory / 'project.json', project)
    save(directory / 'definition.json', definition)
    session = {'version': 1, 'phase': 'prepared', 'project_id': project['id'], 'market': market,
               'timeout': seconds, 'cap_usd': str(money(cap)), 'attempt': public['attempt'],
               'launch_key': str(uuid.uuid4()), 'stop_key': str(uuid.uuid4()),
               'confirmation': 'LAUNCH-' + public['attempt'] + '-USD-' + str(money(cap)),
               'project_sha256': hashlib.sha256(private_read(directory / 'project.json')).hexdigest(),
               'definition_sha256': hashlib.sha256(private_read(directory / 'definition.json')).hexdigest()}
    if diagnostic:
        session['diagnostic'] = True
    save(directory / 'session.json', session)
    return {'phase': 'prepared', 'definition_file': str(directory / 'definition.json'),
            'confirmation': session['confirmation'],
            'publication_confirmation': publication_confirmation(session)}


def child_env():
    # Do not inherit lifecycle keys, ActVoice server settings, proxies or tracing hooks.
    return {k: os.environ[k] for k in ('PATH', 'LANG', 'LC_ALL', 'TMPDIR', 'SYSTEMROOT') if k in os.environ} | {
        'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONPATH': str(REPO)}


def spending(http, start):
    raw = http.call('GET', CM, '/credits/spending-history?start_date=' + start + '&group_by=day')
    require(isinstance(raw.get('results'), list), 'Unknown spending response')
    return sum((money(row['total_usd']) for row in raw['results']), Decimal(0))


def unreserved(http):
    balance = http.call('GET', CM, '/credits/balance')
    for field in ('assignedCredits', 'reservedCredits', 'settledCredits'):
        money(balance[field])
    require(money(balance['reservedCredits']) == 0, 'Reservations remain; reconciliation required')
    # Raw units deliberately not converted: provider schema and observed units have differed.
    return {field: balance[field] for field in ('assignedCredits', 'reservedCredits', 'settledCredits')}


def check_job(http, session):
    job = http.call('GET', INDEX, '/jobs/' + session['job'])
    require(job.get('ipfsJob') == session['cid'] and job.get('market') == session['market'],
            'Job identity/definition mismatch')
    return job


def public_tts_endpoint(job):
    # nosana-kit packages/endpoints getExposeIdHash, fixed public op 0, port 8000.
    require(re.fullmatch(ADDRESS, job) is not None, 'Invalid job')
    raw = hashlib.sha512(f'0:8000:{job}'.encode('ascii')).digest()
    num = int.from_bytes(raw, 'big')
    encoded = ''
    while num:
        num, digit = divmod(num, 58)
        encoded = '123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz'[digit] + encoded
    name = ('1' * (len(raw) - len(raw.lstrip(b'\0'))) + encoded)[:44]
    return f'https://{name}.node.k8s.prd.nos.ci'


def wait_ready(http, directory, session):
    deadline = min(time.time() + 600, session['deadline'] - 60)
    while time.time() < deadline:
        try:
            require(check_job(http, session).get('state') != 2, 'Job already terminal')
            actual = http.call('GET', CM, '/jobs/' + session['job'] + '/node/job-definition')
            require(actual == json.loads(private_read(directory / 'definition.json')), 'Running definition differs')
            try:
                endpoints = http.call('GET', CM, '/jobs/' + session['job'] + '/node/endpoints')
            except ProviderStatus as exc:
                # The node's endpoint route reads private URLs. Public ports have a deterministic hostname.
                if exc.status != 400:
                    raise
                require(actual == public_definition(directory, session), 'Expected fixed public definition')
                endpoints = None
        except ProviderStatus as exc:
            if exc.status not in {404, 409, 502, 503}:
                raise
            time.sleep(5)
            continue
        urls = endpoints.get('urls', {}) if endpoints is not None else {}
        candidates = [e['url'] for e in urls.values() if e.get('opID') == 'tts'
                      and str(e.get('port')) == '8000' and e.get('status') == 'ONLINE']
        # A public port without provider health checks may remain UNKNOWN even
        # while the original worker is serving. Probe only its exact pinned URL.
        expected = public_tts_endpoint(session['job'])
        unknown = [e for e in urls.values() if e.get('opID') == 'tts'
                   and str(e.get('port')) == '8000' and e.get('status') == 'UNKNOWN'
                   and e.get('url') in (expected, expected + '/')]
        probe_public = not candidates and len(urls) == len(unknown) == 1
        if probe_public:
            require(actual == public_definition(directory, session), 'Expected fixed public definition')
        if endpoints is None or probe_public or (endpoints.get('status') == 'ONLINE' and len(candidates) == 1):
            endpoint = expected if endpoints is None or probe_public else candidates[0].removesuffix('/')
            require(valid_endpoint(endpoint), 'Untrusted worker endpoint')
            session['endpoint'] = endpoint
            save(directory / 'session.json', session)
            try:
                health = http.call('GET', endpoint, '/healthz')
            except ProviderStatus as exc:
                if exc.status not in {404, 502, 503, 504}:
                    raise
                counts = session.setdefault('health_failures', {})
                key = f'{exc.status}_{exc.health_kind}'
                counts[key] = counts.get(key, 0) + 1
                save(directory / 'session.json', session)
                time.sleep(5)
                continue
            from app.nosana_runtime import MODEL_METADATA
            require(health.get('ready') is True and health.get('provider') == 'nosana'
                    and all(health.get(k) == v for k, v in MODEL_METADATA.items()), 'Worker provenance/readiness rejected')
            # Node 22 fetch otherwise reserves a multi-GiB Wasm guard region
            # under the hosted worker's 1 GiB address-space ceiling.
            node_args = ['node']
            env = child_env()
            if session.get('hosted_limited'):
                node_args += ['--disable-wasm-trap-handler', '--max-old-space-size=96', '--v8-pool-size=1']
                env.update(UV_THREADPOOL_SIZE='1', MALLOC_ARENA_MAX='2')
            result = subprocess.run([*node_args, str(REPO / 'scripts/nosana_access.mjs'), 'fetch',
                                     str(directory), endpoint + '/bootstrap'], capture_output=True,
                                    timeout=25, env=env)
            require(result.returncode == 0, 'Bootstrap failed; no inference attempted')
            return
        time.sleep(5)
    raise Rejected('Worker readiness deadline exceeded')


def render(directory, session):
    seconds = min(1800, int(session['deadline'] - time.time() - 60))
    require(seconds > 0, 'Lease has insufficient remaining time')
    command = [sys.executable, str(REPO / 'scripts/nosana_session_render.py'), str(directory)]
    process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               start_new_session=True, env=child_env(), cwd=REPO)
    try:
        require(process.wait(timeout=seconds) == 0, 'Project render failed; no automatic fallback/retry')
    finally:
        # Kill the whole owned tree, including ffmpeg, on deadline, interrupt or child exit.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()


def reconcile(http, directory, session, send_stop=True):
    require(session.get('job'), 'Unknown create outcome: recover exact job; never launch again')
    session['phase'] = 'reconciliation_required'
    if send_stop:
        # A failed journal write must never block emergency shutdown.
        try:
            stopped = http.call('POST', CM, '/jobs/' + session['job'] + '/stop', idempotency=session['stop_key'])
            require(stopped.get('job') == session['job'] and stopped.get('outcome') in
                    {'ended', 'delisted', 'already_terminal'}, 'Stop result uncertain')
            session['stop_acknowledged'] = True
        finally:
            save(directory / 'session.json', session)
    # One explicit bounded readback, not a success inferred from the POST.
    job = check_job(http, session)
    require(type(job.get('state')) is int and job['state'] == 2, 'Job not terminal; reconcile again later')
    terminal = {'finished', 'failed', 'stopped'}
    try:
        endpoints = http.call('GET', CM, '/jobs/' + session['job'] + '/node/endpoints')
        # OFFLINE with an unmonitored public port can coexist with HTTP 200.
        offline = endpoints.get('status') == 'OFFLINE' and not endpoints.get('urls')
        probe = endpoints.get('status') == 'OFFLINE' and not offline
    except Rejected:
        offline = False
        probe = True
    if probe:
        try:
            http.call('GET', public_tts_endpoint(session['job']), '/healthz')
        except ProviderStatus as exc:
            offline = exc.status in {404, 503} and exc.health_kind != 'worker_not_ready'
        except Rejected:
            offline = False
    try:
        operations = http.call('GET', CM, '/jobs/' + session['job'] + '/node/ops')
        stopped = isinstance(operations, dict) and operations.get('tts') in terminal
    except Rejected:
        rows = (job.get('jobResult') or {}).get('opStates') or []
        stopped = len(rows) == 1 and rows[0].get('operationId') == 'tts' and rows[0].get('status') in terminal
    session.update(ingress_offline=offline, container_stopped=stopped)
    save(directory / 'session.json', session)
    require(offline, 'Worker ingress not confirmed offline')
    require(stopped, 'Container termination unconfirmed')
    if session.get('hosted_launch_consumed'):
        # A delayed refund must not hide a verified stop or cause another POST.
        session.update(phase='accounting_pending', teardown_verified=True)
        save(directory / 'session.json', session)
    balance = unreserved(http)
    session.update(phase='accounting_pending', teardown_verified=True, final_balance_raw=balance)
    save(directory / 'session.json', session)
    actual = spending(http, session['start_date']) - money(session['baseline_spending_usd'])
    require(actual > 0, 'Settlement pending; inspect provider UI and reconcile later')
    session.update(final_balance_raw=balance, account_spending_delta_usd=str(actual),
                   billing_verified=False,
                   phase='stopped_billing_unverified' if actual <= money(session['cap_usd']) else 'account_delta_over_cap')
    save(directory / 'session.json', session)
    require(session['phase'] == 'stopped_billing_unverified', 'Account delta exceeds quote cap; manual review required')
    return {'phase': session['phase'], 'render_succeeded': session.get('render_succeeded', False),
            'account_spending_delta_usd': str(actual)}


def local_preflight(directory):
    # These imports define classes only; never initialize app.main or the default store.
    importlib.import_module('app.render')
    importlib.import_module('app.nosana_tts')
    ffmpeg = shutil.which('ffmpeg')
    require(ffmpeg and shutil.which('ffprobe'), 'Install ffmpeg/ffprobe locally before rent')
    probe = subprocess.run([ffmpeg, '-hide_banner', '-h', 'encoder=libmp3lame'],
                           capture_output=True, env={'LANG': 'C'}, timeout=5)
    require(probe.returncode == 0 and probe.stdout.startswith(b'Encoder libmp3lame '), 'MP3 encoder unavailable')
    validated_project(private_read(directory / 'project.json'))


def launch(http, directory, session, cid, confirmation):
    require(session['phase'] == 'prepared', 'This session is consumed; never repeat create')
    require(confirmation == session['confirmation'], 'Explicit session/cap confirmation required')
    if cid is None:
        require(session.get('publication_phase') == 'verified', 'Publish and verify the definition first, or supply a trusted CID')
        cid = session.get('publication_cid')
    if session.get('publication_cid'):
        require(cid == session['publication_cid'], 'CID differs from this session publication')
    require(isinstance(cid, str) and re.fullmatch(CID, cid) is not None, 'Invalid public job CID')
    require(hashlib.sha256(private_read(directory / 'project.json')).hexdigest() == session['project_sha256'],
            'Project changed after confirmation')
    require(hashlib.sha256(private_read(directory / 'definition.json')).hexdigest() == session['definition_sha256'],
            'Definition changed after preparation')
    local_preflight(directory)
    definition = (public_definition(directory, session) if session.get('diagnostic')
                  else json.loads(private_read(directory / 'definition.json')))
    require(http.call('GET', GATEWAY, cid) == definition, 'Public CID does not match local definition')
    fresh = quote(http, session['market'], session['timeout'])
    require(money(fresh['maximum_quoted_usd']) <= money(session['cap_usd']), 'Fresh quote exceeds cap')
    session['baseline_balance_raw'] = unreserved(http)
    session['start_date'] = datetime.now(timezone.utc).date().isoformat()
    session['baseline_spending_usd'] = str(spending(http, session['start_date']))
    session.update(cid=cid, quote=fresh, phase='launch_uncertain',
                   deadline=time.time() + session['timeout'])
    # Durable one-shot latch BEFORE the potentially paid POST, including process crashes.
    save(directory / 'session.json', session)
    try:
        posted = http.call('POST', CM, '/jobs/list',
                           {'ipfsHash': cid, 'market': session['market'], 'timeout': session['timeout']},
                           idempotency=session['launch_key'])
        require(re.fullmatch(ADDRESS, posted.get('job', '')) is not None, 'Create outcome unknown')
        session['job'] = posted['job']
        # Public transaction/run identifiers assist manual reconciliation; never save raw bodies.
        for field in ('tx', 'run'):
            value = posted.get(field)
            if isinstance(value, str) and re.fullmatch(r'[1-9A-HJ-NP-Za-km-z]{1,128}', value):
                session[field] = value
        save(directory / 'session.json', session)
        session['admitted_cost_usd'] = str(money(posted['credits']['costUSD']))
        save(directory / 'session.json', session)
        require(money(session['admitted_cost_usd']) <= money(session['cap_usd']), 'Admission exceeded quote cap')
        wait_ready(http, directory, session)
        session['phase'] = 'rendering'
        save(directory / 'session.json', session)
        render(directory, session)
        session['render_succeeded'] = True
    finally:
        if session.get('job'):
            # On every known-job failure, attempt canonical credit stop, then reconciliation.
            reconcile(http, directory, session)
    return {'phase': session['phase'], 'render_succeeded': session.get('render_succeeded', False)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    prep = sub.add_parser('prepare')
    prep.add_argument('--state', required=True)
    prep.add_argument('--project-file', required=True)
    prep.add_argument('--market', required=True)
    prep.add_argument('--seconds', required=True, type=int)
    prep.add_argument('--max-usd', required=True)
    prep.add_argument('--diagnostic', action='store_true', help='Fixed bounded same-image startup supervisor')
    sub.add_parser('markets')
    preview = sub.add_parser('quote')
    preview.add_argument('--state', required=True)
    for command in ('publish', 'publication-readback'):
        p = sub.add_parser(command)
        p.add_argument('--state', required=True)
        if command == 'publish':
            source = p.add_mutually_exclusive_group(required=True)
            source.add_argument('--pinata-key-file')
            source.add_argument('--nosana-kit-default', action='store_true')
            p.add_argument('--confirm', required=True)
    for command in ('launch', 'reconcile', 'status'):
        p = sub.add_parser(command)
        p.add_argument('--state', required=True)
        if command != 'status':
            p.add_argument('--key-file', required=True)
        if command == 'launch':
            p.add_argument('--cid', help='Optional after this session publication is verified')
            p.add_argument('--confirm', required=True)
        if command == 'reconcile':
            p.add_argument('--recovered-job')
            p.add_argument('--stop-again', action='store_true', help='Explicit same-key canonical stop; never a new rent')
    args = parser.parse_args(argv)
    if args.command == 'prepare':
        return prepare(args.state, args.project_file, args.market, args.seconds, args.max_usd, args.diagnostic)
    if args.command == 'markets':
        return [{'address': m['address'], 'name': m.get('name'), 'usd_reward_per_hour': m.get('usd_reward_per_hour'),
                 'network_fee_percentage': m.get('network_fee_percentage'), 'availability': 'not reserved'}
                for m in HTTP().call('GET', HM, '/markets/') if m.get('client') is True]
    with locked(args.state) as directory:
        session = json.loads(private_read(directory / 'session.json'))
        if args.command == 'quote':
            fresh = quote(HTTP(), session['market'], session['timeout'])
            return fresh | {'cap_usd': session['cap_usd'],
                            'within_cap': money(fresh['maximum_quoted_usd']) <= money(session['cap_usd'])}
        if args.command == 'status':
            result = {k: session.get(k) for k in ('phase', 'job', 'cap_usd', 'render_succeeded',
                      'account_spending_delta_usd', 'publication_phase', 'publication_cid')}
            if session['phase'] == 'prepared' and not session.get('publication_phase'):
                result['publication_confirmation'] = publication_confirmation(session)
            return result
        if args.command == 'publication-readback':
            return publication_readback(HTTP(), directory, session)
        if args.command == 'publish':
            require(args.confirm == publication_confirmation(session) and not session.get('publication_phase'),
                    'Check approval and previous publication status')
            key = kit_publication_key() if args.nosana_kit_default else private_read(args.pinata_key_file, 4096).decode().strip()
            require(key and all(33 <= ord(c) <= 126 for c in key), 'Invalid user-owned Pinata key')
            return publish(PinHTTP(key), directory, session, args.confirm)
        key = private_read(args.key_file, 4096).decode().strip()
        require(key and all(33 <= ord(c) <= 126 for c in key), 'Invalid local API key')
        http = HTTP(key)
        if args.command == 'launch':
            return launch(http, directory, session, args.cid, args.confirm)
        require(session['phase'] in {'launch_uncertain', 'rendering', 'reconciliation_required', 'accounting_pending', 'cap_exceeded', 'stopped_billing_unverified', 'account_delta_over_cap'},
                'No unresolved lease in this session')
        if args.recovered_job:
            require(not session.get('job') and re.fullmatch(ADDRESS, args.recovered_job) is not None)
            session['job'] = args.recovered_job
            check_job(http, session)
        return reconcile(http, directory, session, send_stop=not session.get('teardown_verified') and (args.stop_again or not session.get('stop_acknowledged')))


def interrupt(*_):
    raise KeyboardInterrupt


if __name__ == '__main__':
    try:
        # SIGTERM follows the same cleanup path as Ctrl-C; SIGKILL/power loss cannot.
        signal.signal(signal.SIGTERM, interrupt)
        print(json.dumps(main(), ensure_ascii=False))
    except (Exception, KeyboardInterrupt):
        print('Nosana session not completed. Inspect local status; reconcile before any further rental. No credentials printed.', file=sys.stderr)
        sys.exit(1)
