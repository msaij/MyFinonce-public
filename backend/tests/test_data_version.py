"""The data version is shared through the database, so a change written by another process
(a Dagster run in its own container) clears the API's caches, as one written by the API
itself always did. A raw connection stands in for the other process."""

import time

import psycopg
import pytest

from app.core import cache
from app.db import connection


@pytest.fixture()
def fresh(pg_db, monkeypatch):
    """A process that has not looked at the shared count yet, and a counter of cache clears."""
    monkeypatch.setattr(connection, "_STORED_SEEN", None)
    clears = []
    monkeypatch.setattr(cache, "_clear_hooks", cache._clear_hooks + [lambda: clears.append(1)])
    return pg_db, clears


def _stored(dsn):
    with psycopg.connect(dsn, autocommit=True) as c:
        row = c.execute("SELECT value FROM sync_meta WHERE key = %s", (connection.DATA_VERSION_KEY,)).fetchone()
        return int(row[0]) if row else 0


def _bump_from_another_process(dsn):
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute(
            """INSERT INTO sync_meta (key, value) VALUES (%s, '1')
               ON CONFLICT (key) DO UPDATE SET value = (sync_meta.value::bigint + 1)::text""",
            (connection.DATA_VERSION_KEY,),
        )


def test_a_bump_is_recorded_where_other_processes_see_it(fresh):
    dsn, clears = fresh
    before_stored, before_local = _stored(dsn), connection.get_data_version()
    connection.bump_data_version()
    assert _stored(dsn) == before_stored + 1
    assert connection.get_data_version() > before_local
    assert clears == [1]


def test_a_change_made_by_another_process_clears_this_ones_caches(fresh):
    dsn, clears = fresh
    assert connection.check_for_outside_data_change() is False, "the first look only takes note"
    before = connection.get_data_version()

    _bump_from_another_process(dsn)

    assert connection.check_for_outside_data_change() is True
    assert clears == [1]
    assert connection.get_data_version() > before
    assert connection.check_for_outside_data_change() is False, "the same change counted twice"
    assert clears == [1]


def test_this_processs_own_bump_is_not_mistaken_for_an_outside_change(fresh):
    _, clears = fresh
    connection.check_for_outside_data_change()
    connection.bump_data_version()
    assert connection.check_for_outside_data_change() is False
    assert clears == [1], "the watcher cleared the caches a second time for our own write"


def test_the_version_never_goes_back(fresh, monkeypatch):
    """Open pages refetch when the number changes; one that went back could match a number
    they already hold. A fresh database's count is far below a long-running process's."""
    dsn, _ = fresh
    monkeypatch.setattr(connection, "_DATA_VERSION", 100)
    connection.check_for_outside_data_change()
    _bump_from_another_process(dsn)
    connection.check_for_outside_data_change()
    assert connection.get_data_version() == 101


def test_without_the_table_a_bump_still_clears_this_process(fresh):
    dsn, clears = fresh
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute("DROP TABLE sync_meta")
    before = connection.get_data_version()
    assert connection.bump_data_version() == before + 1
    assert clears == [1]
    assert connection.check_for_outside_data_change() is False


def test_the_watcher_notices_an_outside_change_by_itself(fresh):
    dsn, clears = fresh
    connection.start_data_version_watcher(interval=0.1)
    try:
        connection.start_data_version_watcher(interval=0.1)  # idempotent
        _bump_from_another_process(dsn)
        deadline = time.monotonic() + 5
        while not clears and time.monotonic() < deadline:
            time.sleep(0.05)
        assert clears, "the watcher did not see the change"
    finally:
        connection.stop_data_version_watcher()
    assert connection._WATCHER is None
