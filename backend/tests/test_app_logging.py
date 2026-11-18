"""The activity log's ring buffer leaves out per-request access lines, which otherwise
filled all 500 entries with page polls and pushed out the night's sync lines."""

import logging

import pytest

from app import app_logging


@pytest.fixture
def handler():
    with app_logging._buffer_lock:
        saved = list(app_logging._buffer)
        app_logging._buffer.clear()
    yield app_logging._RingBufferHandler()
    with app_logging._buffer_lock:
        app_logging._buffer.clear()
        app_logging._buffer.extend(saved)


def _emit(handler, name, level, msg):
    handler.emit(logging.LogRecord(name, level, __file__, 1, msg, None, None))


def _messages():
    with app_logging._buffer_lock:
        return [(e["logger"], e["message"]) for e in app_logging._buffer]


def test_an_access_line_for_a_normal_request_is_left_out(handler):
    _emit(handler, "access", logging.INFO, '{"path": "/api/admin/status", "status": 200}')
    assert _messages() == []


def test_a_failed_request_still_shows(handler):
    _emit(handler, "access", logging.WARNING, '{"path": "/api/admin/status", "status": 500}')
    assert _messages() == [("access", '{"path": "/api/admin/status", "status": 500}')]


def test_other_loggers_info_lines_are_kept(handler):
    _emit(handler, "amfi_sync", logging.INFO, "Syncing today's NAVs")
    assert _messages() == [("amfi_sync", "Syncing today's NAVs")]
