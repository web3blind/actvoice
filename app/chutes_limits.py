"""One-use approvals and durable concurrency reservations, never a USD invoice."""

import hashlib
import logging
import os
import uuid
import secrets
import sqlite3
import time
from contextlib import closing
from pathlib import Path


class LimitError(Exception):
    pass


def ledger_path(state: Path) -> Path:
    shared = os.getenv('ACTVOICE_CHUTES_LEDGER_DIR')
    if shared is None:
        return state / 'usage.sqlite3'
    root = Path(shared)
    path = root / 'usage.sqlite3'
    if (not root.is_absolute() or root.resolve() != root or not root.is_dir()
            or root.stat().st_mode & 0o007 or path.is_symlink() or not path.is_file()
            or path.stat().st_mode & 0o007):
        raise RuntimeError('Shared Chutes accounting unavailable')
    return path


class Allowance:
    def __init__(self, path: Path):
        self.path = path
        self.pending = {}
        self.active = {}
        if 'ACTVOICE_CHUTES_LEDGER_DIR' in os.environ:
            with closing(self._open()) as db:
                db.execute('SELECT owner, started, lines FROM usage LIMIT 0')
                db.execute('SELECT owner, reservation FROM active LIMIT 0')
            return
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS usage (owner TEXT, started INTEGER, lines INTEGER)')
            # No timed lease: an unknown outcome after a crash must not permit overlap.
            db.execute('CREATE TABLE IF NOT EXISTS active (owner TEXT PRIMARY KEY, reservation TEXT NOT NULL)')

    def _open(self):
        return sqlite3.connect(self.path.absolute().as_uri() + '?mode=rw', uri=True, timeout=0.25)

    @staticmethod
    def owner(sub: str) -> str:
        try:
            sub = str(uuid.UUID(sub))
        except ValueError:
            pass  # Keep opaque subjects case-sensitive.
        return hashlib.sha256(sub.encode()).hexdigest()

    def preview(self, sub, session, text, language, lines):
        now = time.monotonic()
        self.pending = {k: v for k, v in self.pending.items() if v[0] > now}
        owner = self.owner(sub)
        if len(self.pending) >= 128 and owner not in self.pending:
            raise LimitError
        nonce = secrets.token_urlsafe(24)
        self.pending[owner] = (now + 180, session, nonce, text, language, lines)
        return nonce

    def expire(self, owner, nonce):
        entry = self.pending.get(owner)
        if entry and entry[2] == nonce:
            del self.pending[owner]

    def inspect(self, sub, session, nonce):
        pending = self.pending.get(self.owner(sub))
        if not pending or pending[0] <= time.monotonic() or pending[1:3] != (session, nonce):
            raise LimitError
        return pending[3:5]

    def admit(self, sub, session, nonce):
        text, language = self.inspect(sub, session, nonce)
        owner = self.owner(sub)
        lines = self.pending.pop(owner)[5]
        now = int(time.time())
        reservation = secrets.token_hex(16)
        with closing(self._open()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('DELETE FROM usage WHERE started <= ?', (now - 86400,))
            last = db.execute('SELECT max(started) FROM usage WHERE owner=?', (owner,)).fetchone()[0]
            if (db.execute('SELECT 1 FROM active WHERE owner=?', (owner,)).fetchone()
                    or db.execute('SELECT count(*) FROM active').fetchone()[0] >= 2
                    or (last is not None and now - last < 60)):
                raise LimitError
            db.execute('INSERT INTO active VALUES (?,?)', (owner, reservation))
            db.execute('INSERT INTO usage VALUES (?,?,?)', (owner, now, lines))
        self.active[owner] = reservation
        return text, language

    def run_reserved(self, sub, render, *args):
        # The worker owns release. Cancelling its asyncio waiter cannot stop the thread.
        try:
            return render(*args)
        finally:
            try:
                self.finish(sub)
            except sqlite3.Error:
                logging.getLogger(__name__).error('Render ledger requires reconciliation')

    def finish(self, sub):
        owner = self.owner(sub)
        reservation = self.active.pop(owner, None)
        if reservation is not None:
            with closing(self._open()) as db, db:
                db.execute('DELETE FROM active WHERE owner=? AND reservation=?', (owner, reservation))
