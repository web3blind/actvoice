import multiprocessing as mp
import sqlite3
import uuid
import pytest
from app.chutes_limits import Allowance, LimitError, ledger_path


def admit(a, owner):
    n = a.preview(owner, 's', 'text', 'en', 1)
    a.admit(owner, 's', n)


def other(state, owner):
    a = Allowance(ledger_path(state))
    a.finish(owner)
    with pytest.raises(LimitError):
        admit(a, owner.upper())
    admit(a, 'second')
    with pytest.raises(LimitError):
        admit(a, 'third')
    a.finish('second')


def test_shared_workers(tmp_path, monkeypatch):
    db = tmp_path / 'usage.sqlite3'
    Allowance(db)
    db.chmod(0o660)
    monkeypatch.setenv('ACTVOICE_CHUTES_LEDGER_DIR', str(tmp_path))
    a = Allowance(ledger_path(tmp_path / 'byok'))
    owner = str(uuid.uuid4())
    admit(a, owner)
    p = mp.get_context('spawn').Process(target=other, args=(tmp_path / 'oauth', owner))
    p.start(); p.join(15)
    assert p.exitcode == 0
    with sqlite3.connect(db) as con:
        assert con.execute('select * from active').fetchall() == [(a.owner(owner), a.active[a.owner(owner)])]
    a.finish(owner)
    with pytest.raises(LimitError):
        admit(a, owner.upper())
    db.unlink()
    with pytest.raises((sqlite3.Error, RuntimeError, OSError)):
        admit(a, 'new')
    assert not db.exists()
    with pytest.raises(RuntimeError):
        ledger_path(tmp_path)
    db.symlink_to(tmp_path / 'other')
    with pytest.raises(RuntimeError):
        ledger_path(tmp_path)
