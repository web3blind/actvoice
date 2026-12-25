import sqlite3

import pytest

from app import chutes_limits as limits


def preview(q, sub='A', lines=2):
    return q.preview(sub, 'session', 'private script', 'en', lines)


def test_exact_approval_is_replaced_session_bound_and_consumed(tmp_path, monkeypatch):
    q = limits.Allowance(tmp_path / 'usage.sqlite3')
    old = preview(q)
    code = preview(q)
    for sub, session, value in [('A', 'session', old), ('B', 'session', code), ('A', 'other', code)]:
        with pytest.raises(limits.LimitError):
            q.admit(sub, session, value)
    assert q.admit('A', 'session', code) == ('private script', 'en')
    q.finish('A')
    with pytest.raises(limits.LimitError):
        q.admit('A', 'session', code)
    assert b'private script' not in q.path.read_bytes()
    assert b'session' not in q.path.read_bytes()
    code = preview(q, 'B')
    later = limits.time.monotonic() + 181
    monkeypatch.setattr(limits.time, 'monotonic', lambda: later)
    with pytest.raises(limits.LimitError):
        q.admit('B', 'session', code)


def test_charge_attempt_survives_relogin_restart_and_unknown_outcome(tmp_path, monkeypatch):
    now = 100000
    monkeypatch.setattr(limits.time, 'time', lambda: now)
    q = limits.Allowance(tmp_path / 'usage.sqlite3')
    q.admit('A', 'session', preview(q, lines=8))
    q = limits.Allowance(q.path)
    with pytest.raises(limits.LimitError):
        q.admit('A', 'session', preview(q))
    now += 86400
    # An unknown crashed reservation is not cleared by time, relogin or restart.
    with pytest.raises(limits.LimitError):
        q.admit('A', 'session', preview(q, lines=64))


def test_concurrency_and_missing_ledger_fail_closed(tmp_path):
    q = limits.Allowance(tmp_path / 'usage.sqlite3')
    for user in 'AB':
        q.admit(user, 'session', preview(q, user))
    with pytest.raises(limits.LimitError):
        q.admit('C', 'session', preview(q, 'C'))
    q.finish('B')
    q.path.unlink()
    with pytest.raises(sqlite3.Error):
        q.admit('C', 'session', preview(q, 'C'))


def test_no_daily_scene_line_or_global_daily_cap(tmp_path, monkeypatch):
    now = [100000]
    monkeypatch.setattr(limits.time, 'time', lambda: now[0])
    q = limits.Allowance(tmp_path / 'usage.sqlite3')
    for _ in range(101):
        q.admit('A', 'session', preview(q, lines=64))
        q.finish('A')
        now[0] += 60
    with sqlite3.connect(q.path) as db:
        assert db.execute('SELECT count(*),sum(lines) FROM usage').fetchone() == (101, 6464)


def test_global_concurrency_survives_multiple_instances(tmp_path, monkeypatch):
    now = [100000]
    monkeypatch.setattr(limits.time, 'time', lambda: now[0])
    q = limits.Allowance(tmp_path / 'usage.sqlite3')
    other = limits.Allowance(q.path)
    q.admit('A', 'session', preview(q))
    other.admit('B', 'session', preview(other, 'B'))
    with pytest.raises(limits.LimitError):
        q.admit('C', 'session', preview(q, 'C'))
    now[0] += 60
    with pytest.raises(limits.LimitError):
        other.admit('A', 'session', preview(other))
    other.finish('A')  # Cannot release somebody else's reservation.
    q.finish('A')
    other.admit('C', 'session', preview(other, 'C'))
