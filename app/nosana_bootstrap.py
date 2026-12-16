"""One-shot instance bearer envelope using the system OpenSSL OAEP primitive.

The GPU host sees plaintext bearer and speech: this is not a TEE. Only the
operator's public RSA key and attempt are suitable for public job metadata.
"""
import base64
import hashlib
import re
import secrets
import subprocess
import tempfile
from pathlib import Path


SCHEME = 'RSA-OAEP-SHA256'


def _openssl(args, data=None):
    try:
        result = subprocess.run(['openssl', *args], input=data, capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError('bootstrap cryptographic operation unavailable') from None
    if result.returncode:
        raise ValueError('bootstrap key or encryption rejected')
    return result.stdout


def create_bootstrap(public_key, attempt):
    if (not isinstance(attempt, str) or re.fullmatch('[0-9a-f]{32}', attempt) is None
            or not isinstance(public_key, str) or len(public_key) > 4096
            or not public_key.startswith('-----BEGIN PUBLIC KEY-----\n')
            or 'PRIVATE KEY' in public_key):
        raise ValueError('RSA SPKI public key and 32-hex attempt required')
    pem = public_key.encode('ascii')
    details = _openssl(['rsa', '-pubin', '-text', '-noout'], pem).decode('ascii')
    match = re.search(r'Public-Key: \((\d+) bit\)', details)
    if not match or int(match[1]) not in {2048, 3072, 4096}:
        raise ValueError('RSA key strength rejected')
    der = _openssl(['pkey', '-pubin', '-outform', 'DER'], pem)
    token = secrets.token_urlsafe(32)
    label = ('ACTVOICE-BOOTSTRAP-v1:'+attempt).encode().hex()
    # Only PUBLIC key material ever touches a temporary file. Token goes to
    # OpenSSL over stdin, never argv, environment, filesystem or logs.
    with tempfile.TemporaryDirectory(prefix='actvoice-bootstrap-') as directory:
        public_path = Path(directory)/'public.pem'
        public_path.write_bytes(pem)
        public_path.chmod(0o600)
        encrypted = _openssl(['pkeyutl', '-encrypt', '-pubin', '-inkey', str(public_path),
            '-pkeyopt', 'rsa_padding_mode:oaep', '-pkeyopt', 'rsa_oaep_md:sha256',
            '-pkeyopt', 'rsa_mgf1_md:sha256', '-pkeyopt', 'rsa_oaep_label:'+label], token.encode())
    if len(encrypted) != int(match[1])//8:
        raise ValueError('unexpected bootstrap envelope')
    return token, {'scheme': SCHEME, 'attempt': attempt,
        'keyfingerprint': hashlib.sha256(der).hexdigest(),
        'ciphertext': base64.b64encode(encrypted).decode('ascii')}
