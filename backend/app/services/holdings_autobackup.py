"""Automatic holdings ledger backups, so the owner never has to take one by hand.

The ledger (portfolios, transactions, SIPs, goals, alert rules) is the one thing in this
database nothing can download again, and it lives only in the Docker volume that
`docker compose down -v` deletes. This thread runs in the backend only (Dagster's run
containers never run its startup hook). Every `holdings_backup_every_s` it checks whether
the ledger changed since its last copy. If it did, it writes the same JSON the Holdings
page's Download backup gives, which the restore on an empty ledger reads back, into
`holdings_backup_dir`: a folder compose bind-mounts from the host, outside the volume.

Each copy is written to a .partial file, read back and checked (format, and every table's
row count) before it takes its final name, so a file with the final name is always whole.
The newest `holdings_backup_keep` copies are kept; only files this module names
(holdings-YYYYMMDD-HHMMSS.json) are ever deleted from the folder.

An empty ledger is never written. After a wiped volume the ledger starts empty, and copies
of nothing must not crowd out the copies that could restore it.
"""

from __future__ import annotations

import datetime
import json
import logging
import os
import re
import threading
from pathlib import Path
from typing import Any, Dict, Optional

from app.core.config import settings
from app.db import holdings as hdb
from app.services import holdings_service as svc

logger = logging.getLogger("app.holdings_autobackup")

FILE_RE = re.compile(r"^holdings-\d{8}-\d{6}\.json$")
#: The first check waits this long after startup, so it never competes with the startup work.
FIRST_CHECK_AFTER_S = 30

_STOP = threading.Event()
_THREAD: Optional[threading.Thread] = None
_THREAD_LOCK = threading.Lock()
#: The ledger version (holdings_service.bump_ledger_version) the last copy was taken at. It
#: catches a write the timestamps could miss: one whose updated_at falls just before a copy's
#: start but that committed after the copy's snapshot was taken. None until the first copy.
_LAST_VERSION: Optional[int] = None


def _parse(at: Any) -> Optional[datetime.datetime]:
    try:
        return datetime.datetime.fromisoformat(at) if at else None
    except (TypeError, ValueError):
        return None


def _is_due(folder: Path, state: Dict[str, Any], version: int) -> Optional[str]:
    """Why a copy is due, or None when the last one still matches the ledger."""
    last_at = _parse(state.get("at"))
    if last_at is None:
        return "no automatic backup yet"
    changed = hdb.last_ledger_change()
    if changed is not None and changed > last_at:
        return "the ledger changed"
    if _LAST_VERSION is not None and version != _LAST_VERSION:
        return "the ledger changed"
    last_file = state.get("file")
    if not last_file or not (folder / last_file).is_file():
        return "the last copy is no longer in the folder"
    return None


def _write_verified(folder: Path, payload: Dict[str, Any], name: str) -> Path:
    final = folder / name
    tmp = folder / (name + ".partial")
    text = json.dumps(payload, indent=1)
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        with open(tmp, encoding="utf-8") as f:
            back = json.load(f)
        if back.get("format") != svc.BACKUP_FORMAT or back.get("version") != svc.BACKUP_VERSION:
            raise RuntimeError("the file read back is not a holdings backup")
        for table, _ in hdb.BACKUP_TABLES:
            if len(back.get(table) or []) != len(payload.get(table) or []):
                raise RuntimeError(f"the file read back has the wrong number of {table} rows")
        os.replace(tmp, final)
    finally:
        if tmp.exists():
            tmp.unlink()
    return final


def _prune(folder: Path, keep: int) -> int:
    mine = sorted((p for p in folder.iterdir() if p.is_file() and FILE_RE.match(p.name)),
                  key=lambda p: p.name, reverse=True)
    for p in mine[keep:]:
        p.unlink()
    return max(0, len(mine) - keep)


def run_once() -> Dict[str, Any]:
    """One check, and a copy if one is due. Returns what happened, and never raises: a
    failure is recorded (the Holdings page shows it) and the next check tries again."""
    global _LAST_VERSION
    folder = Path(settings.holdings_backup_dir)
    state = hdb.auto_backup_state()
    try:
        if not folder.is_dir():
            # Not created here: a folder made inside the container would vanish with it,
            # which is exactly the false safety this module exists to avoid.
            raise RuntimeError(f"the backup folder {folder} does not exist (is HOLDINGS_BACKUP_DIR mounted?)")
        version = svc.ledger_version()
        reason = _is_due(folder, state, version)
        if reason is None:
            return {"written": None, "reason": "up to date"}
        if hdb.ledger_is_empty():
            return {"written": None, "reason": "the ledger is empty"}
        # Taken before the snapshot: a change made while the copy is written carries a later
        # timestamp, so the next check sees it.
        at = datetime.datetime.now(datetime.timezone.utc)
        payload = svc.backup()
        name = "holdings-" + at.astimezone().strftime("%Y%m%d-%H%M%S") + ".json"
        _write_verified(folder, payload, name)
        _LAST_VERSION = version
        hdb.save_auto_backup_state({"at": at.isoformat(), "file": name, "error": None, "error_at": None})
        pruned = _prune(folder, max(1, settings.holdings_backup_keep))
        rows = sum(len(payload.get(t) or []) for t, _ in hdb.BACKUP_TABLES)
        logger.info("Holdings backed up to %s (%d rows; %s)%s", name, rows, reason,
                    f"; {pruned} older cop{'y' if pruned == 1 else 'ies'} removed" if pruned else "")
        return {"written": name, "reason": reason, "rows": rows, "pruned": pruned}
    except Exception as e:  # noqa: BLE001 -- see docstring
        logger.warning("Holdings automatic backup failed: %s", e)
        try:
            hdb.save_auto_backup_state({**state, "error": str(e),
                                        "error_at": datetime.datetime.now(datetime.timezone.utc).isoformat()})
        except Exception:  # noqa: BLE001 -- the database itself may be what failed
            logger.exception("Could not record the holdings backup failure")
        return {"written": None, "error": str(e)}


def _loop() -> None:
    if _STOP.wait(FIRST_CHECK_AFTER_S):
        return
    while True:
        run_once()
        if _STOP.wait(max(30, settings.holdings_backup_every_s)):
            return


def ensure_running() -> None:
    global _THREAD
    if not settings.enable_holdings_autobackup:
        logger.info("Holdings automatic backup NOT started: ENABLE_HOLDINGS_AUTOBACKUP is false.")
        return
    with _THREAD_LOCK:
        if _THREAD is None or not _THREAD.is_alive():
            _STOP.clear()
            _THREAD = threading.Thread(target=_loop, name="Holdings_Autobackup", daemon=True)
            _THREAD.start()
            logger.info("Holdings automatic backup started: every %ss into %s",
                        settings.holdings_backup_every_s, settings.holdings_backup_dir)


def stop() -> None:
    _STOP.set()
    with _THREAD_LOCK:
        thread = _THREAD
    if thread and thread.is_alive():
        thread.join(timeout=2.0)
