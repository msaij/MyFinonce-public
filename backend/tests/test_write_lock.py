"""WRITE_LOCK is a Postgres advisory lock, so writers in different processes (the backend
and a Dagster run in its own container) take turns, as threads of one process always did.

A second DatabaseWriteLock, or a raw connection, stands in for another process: each holds
its own database connection, which is all that tells two processes apart to Postgres."""

import threading
import time

import psycopg

from app.db import connection

KEY = connection.WRITE_LOCK_KEY


def _held_elsewhere(dsn: str) -> bool:
    """Whether some session holds the write lock, asked from a connection of our own."""
    with psycopg.connect(dsn, autocommit=True) as c:
        got = c.execute("SELECT pg_try_advisory_lock(%s)", (KEY,)).fetchone()[0]
        if got:
            c.execute("SELECT pg_advisory_unlock(%s)", (KEY,))
        return not got


def _writer(lock: connection.DatabaseWriteLock):
    """A thread that takes `lock`, sets `got`, and holds it until `done` is set."""
    got, done = threading.Event(), threading.Event()

    def run():
        with lock:
            got.set()
            done.wait(10)

    t = threading.Thread(target=run)
    t.start()
    return got, done, t


def test_the_app_lock_is_a_database_lock():
    assert isinstance(connection.WRITE_LOCK, connection.DatabaseWriteLock)


def test_holding_it_holds_the_database_lock_and_leaving_gives_it_back(test_database_url):
    lock = connection.DatabaseWriteLock()
    assert not _held_elsewhere(test_database_url)
    with lock:
        assert _held_elsewhere(test_database_url)
    assert not _held_elsewhere(test_database_url)


def test_it_is_reentrant_and_only_the_outermost_exit_gives_it_up(test_database_url):
    """A writer that calls refresh_summary_table() takes the lock twice on one thread."""
    lock = connection.DatabaseWriteLock()
    with lock:
        with lock:
            assert _held_elsewhere(test_database_url)
        assert _held_elsewhere(test_database_url), "the inner exit let go of the outer writer's lock"
    assert not _held_elsewhere(test_database_url)


def test_a_writer_waits_while_another_process_writes(test_database_url):
    other = psycopg.connect(test_database_url, autocommit=True)
    other.execute("SELECT pg_advisory_lock(%s)", (KEY,))
    got, done, t = _writer(connection.DatabaseWriteLock())
    try:
        assert not got.wait(1.0), "wrote while another process held the lock"
        other.execute("SELECT pg_advisory_unlock(%s)", (KEY,))
        assert got.wait(10)
    finally:
        done.set()
        other.close()
        t.join(10)


def test_a_process_killed_mid_write_does_not_lock_writes_out(test_database_url):
    """A container killed while it holds the lock loses its connection; Postgres then
    releases the lock, where an orphaned lock would block every write until a restart."""
    other = psycopg.connect(test_database_url, autocommit=True)
    other.execute("SELECT pg_advisory_lock(%s)", (KEY,))
    got, done, t = _writer(connection.DatabaseWriteLock())
    try:
        assert not got.wait(0.5)
        other.close()  # the dying process's connection drops, with no unlock
        assert got.wait(10)
    finally:
        done.set()
        t.join(10)


def test_threads_of_one_process_still_take_turns():
    lock = connection.DatabaseWriteLock()
    inside, overlapped = [], []

    def write():
        with lock:
            inside.append(1)
            if len(inside) > 1:
                overlapped.append(1)
            time.sleep(0.05)
            inside.pop()

    threads = [threading.Thread(target=write) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert not overlapped


def test_a_failed_connection_leaves_the_lock_usable(monkeypatch):
    """The database being briefly unreachable fails that one write, not every later one."""
    lock = connection.DatabaseWriteLock()

    def unreachable():
        raise psycopg.OperationalError("connection refused")

    monkeypatch.setattr(lock, "_connect", unreachable)
    try:
        with lock:
            raise AssertionError("acquired without a database")
    except psycopg.OperationalError:
        pass
    monkeypatch.undo()
    acquired = threading.Event()
    t = threading.Thread(target=lambda: (lock.acquire(), acquired.set(), lock.release()))
    t.start()
    assert acquired.wait(10), "a failed acquire left the in-process lock held"
    t.join(10)
