"""Putting AMFI's own NAVs back where the old split normaliser rewrote them in place.

Until 2026-11-24 a unit split was handled by multiplying every NAV before it, in nav_history,
onto the new unit basis. Measured that day, 23 to 262 funds on any one date held figures that
were not AMFI's. NAVs are now kept exactly as AMFI publishes them and splits are applied when
they are read (nav_split_events, the nav_adjusted view); this module brings the rewritten rows
back to AMFI's figures without changing a single return.

Three steps, each safe to stop and run again:

  fetch   AMFI's history, one day per request (the unit app/sync/nav_history.py fetches), and
          compared with what is stored. Only rows whose stored NAV differs are staged
          (nav_restore_staging). Writes nothing else; days done are remembered
          (nav_restore_days), so a later run picks up where this one stopped.
  check   Per fund, in a transaction that is always rolled back: AMFI's figures are put in,
          the fund's splits are detected on them, and its split-adjusted series is compared,
          day by day, with what it read before. The verdict per fund (nav_restore_schemes)
          is the report a person approves.
  apply   The same transaction, committed for each fund whose check still passes: every row
          overwritten is logged beside AMFI's figure (nav_restore_log, kept for good), and the
          splits found are recorded. A fund that no longer passes is rolled back and marked.

A fund passes when every NAV reads, split-adjusted, as it did before -- to the rounding the
normaliser stored (4 places) -- except rows AMFI itself corrected by under 2% after the
fact, or a zero placeholder AMFI has since filled, which now read AMFI's figure. Anything
else (a split the detector would leave for review, a difference that is no clean factor) fails
the fund, for a person to look at; so does a staged row whose stored figure changed after the
fetch, which is never overwritten unseen (fetch those days again).

Run inside the backend container:  python -m app.sync.nav_restore fetch|check|apply|status
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime
import json
import logging
import math
import threading
from typing import Any, Dict, List, Optional

from app.amfi_client import AmfiClient
from app.db import queries as db
from app.db.connection import WRITE_LOCK, get_connection
from app.sync.nav_history import NAV_HISTORY_START, DayFetchFailed, fetch_day, settled_through

logger = logging.getLogger("nav_restore")

#: Requests to AMFI at once. The Dagster history pool allows 5; this leaves it room.
FETCH_WORKERS = 3
#: AMFI's figure and the stored one are the same number (stored as parsed, as a double).
SAME_TOLERANCE = 1e-9
#: A difference this small is AMFI correcting a figure after publishing it (the nightly
#: restatement's own threshold, amfi_sync.NAV_RESTATEMENT_TOLERANCE).
CORRECTION_TOLERANCE = 0.02
#: A split-adjusted NAV reads "as before" within the rounding the old normaliser stored:
#: round(nav * factor, 4) per run, so a few 0.00005s for a fund rewritten more than once.
READ_ABS_TOLERANCE = 0.0003
READ_REL_TOLERANCE = 2e-6
_SAMPLE = 20


def _same(a: float, b: float) -> bool:
    return abs(a - b) <= SAME_TOLERANCE * max(1.0, abs(b))


def _kind(stored: Optional[float], amfi: float) -> str:
    """'split_scaled', 'corrected', 'filled' or 'other' for a staged row."""
    if stored is not None and stored <= 0 < amfi:
        return "filled"  # a zero placeholder AMFI has since replaced with the real figure
    if stored is None or amfi <= 0 or stored <= 0:
        return "other"
    if abs(stored - amfi) / amfi <= CORRECTION_TOLERANCE:
        return "corrected"
    return "split_scaled" if db._is_clean_split_ratio(stored / amfi) else "other"


# --- fetch ---------------------------------------------------------------------------------


def _days_to_fetch(start: datetime.date, through: datetime.date) -> List[datetime.date]:
    con = get_connection()
    try:
        done = {r[0] for r in con.execute(
            "SELECT day FROM nav_restore_days WHERE status IN ('done', 'no_data')").fetchall()}
    finally:
        con.close()
    span = (through - start).days + 1
    return [d for d in (start + datetime.timedelta(days=i) for i in range(span)) if d not in done]


def _fetch_one(day: datetime.date, local: threading.local) -> Dict[str, Any]:
    client = getattr(local, "client", None) or AmfiClient()
    local.client = client
    try:
        got = fetch_day(client, day, log=logger)
    except DayFetchFailed as e:
        _record_day(day, "failed", error=str(e))
        return {"day": day, "status": "failed"}
    if got.no_data:
        _record_day(day, "no_data", amfi_rows=0, differing=0, missing=0)
        return {"day": day, "status": "no_data"}

    amfi: Dict[int, float] = {}
    for _meta, rec in client.parse_amfi_nav_lines(got.text):
        if rec["nav_date"] == day and rec.get("nav") is not None and math.isfinite(rec["nav"]):
            amfi[int(rec["scheme_code"])] = float(rec["nav"])
    con = get_connection()
    try:
        stored = {int(c): (float(n) if n is not None else None) for c, n in con.execute(
            "SELECT scheme_code, nav FROM nav_history WHERE nav_date = %s", (day,)).fetchall()}
        staged = [(code, day, stored[code], nav) for code, nav in amfi.items()
                  if stored.get(code) is not None and not _same(stored[code], nav)]
        # Not stored, or stored without a figure: a gap, which the history backfill fills.
        missing = sum(1 for code in amfi if stored.get(code) is None)
        con.begin()
        # A day fetched again replaces its earlier staging (AMFI may have corrected it since).
        con.execute("DELETE FROM nav_restore_staging WHERE nav_date = %s", (day,))
        if staged:
            con.executemany(
                "INSERT INTO nav_restore_staging (scheme_code, nav_date, stored_nav, amfi_nav) VALUES (%s, %s, %s, %s)",
                staged)
        con.execute(
            """INSERT INTO nav_restore_days (day, status, amfi_rows, differing, missing, error, fetched_at)
               VALUES (%s, 'done', %s, %s, %s, NULL, now())
               ON CONFLICT (day) DO UPDATE SET status = 'done', amfi_rows = EXCLUDED.amfi_rows,
                   differing = EXCLUDED.differing, missing = EXCLUDED.missing, error = NULL, fetched_at = now()""",
            (day, len(amfi), len(staged), missing))
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()
    return {"day": day, "status": "done", "differing": len(staged)}


def _record_day(day: datetime.date, status: str, *, amfi_rows: Optional[int] = None, differing: Optional[int] = None,
                missing: Optional[int] = None, error: Optional[str] = None) -> None:
    con = get_connection()
    try:
        con.execute(
            """INSERT INTO nav_restore_days (day, status, amfi_rows, differing, missing, error, fetched_at)
               VALUES (%s, %s, %s, %s, %s, %s, now())
               ON CONFLICT (day) DO UPDATE SET status = EXCLUDED.status, amfi_rows = EXCLUDED.amfi_rows,
                   differing = EXCLUDED.differing, missing = EXCLUDED.missing, error = EXCLUDED.error,
                   fetched_at = now()""",
            (day, status, amfi_rows, differing, missing, error))
    finally:
        con.close()


def fetch(start: datetime.date = NAV_HISTORY_START, through: Optional[datetime.date] = None,
          workers: int = FETCH_WORKERS, limit: Optional[int] = None) -> Dict[str, int]:
    """Fetches every day from `start` to `through` not yet done, oldest first. Never writes
    nav_history."""
    through = through or settled_through(datetime.date.today())
    days = _days_to_fetch(start, through)
    days = days[:limit] if limit else days
    logger.info(f"NAV restore: {len(days):,} day(s) to fetch, through {through}.")
    counts = {"done": 0, "no_data": 0, "failed": 0, "differing": 0}
    local = threading.local()
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        for i, res in enumerate(pool.map(lambda d: _fetch_one(d, local), days), 1):
            counts[res["status"]] += 1
            counts["differing"] += res.get("differing", 0)
            if i % 50 == 0 or i == len(days):
                logger.info(f"NAV restore: {i:,} of {len(days):,} days ({counts}).")
    return counts


# --- check and apply -----------------------------------------------------------------------


def _restore_scheme(code: int, commit: bool, accept_changes: bool = False) -> Dict[str, Any]:
    """Restores one fund in one transaction, and rolls it back unless `commit` and it passes.
    `accept_changes` commits a fund whose reading changes too: one whose differences have been
    explained as damage the restore repairs (see apply). Never one with a row changed since
    the fetch."""
    con = get_connection()
    try:
        con.begin()
        before = {d: n for d, n in con.execute(
            "SELECT nav_date, nav FROM nav_adjusted WHERE scheme_code = %s", (code,)).fetchall()}
        staged = {d: (s, a) for d, s, a in con.execute(
            "SELECT nav_date, stored_nav, amfi_nav FROM nav_restore_staging WHERE scheme_code = %s", (code,)).fetchall()}
        kinds = {d: _kind(s, a) for d, (s, a) in staged.items()}
        # Only a row still holding the figure that was staged: one changed since the fetch (the
        # nightly re-check corrected it, say) is left alone, and the check below then fails the
        # fund if leaving it breaks the series, rather than overwriting something unseen.
        replaced = {d: (old, new) for d, old, new in con.execute(
            """UPDATE nav_history n SET nav = s.amfi_nav FROM nav_restore_staging s
               WHERE s.scheme_code = %s AND n.scheme_code = s.scheme_code AND n.nav_date = s.nav_date
                 AND n.nav IS NOT DISTINCT FROM s.stored_nav
               RETURNING n.nav_date, s.stored_nav, n.nav""", (code,)).fetchall()}
        changed_since_fetch = len(staged) - len(replaced)
        found = db.find_nav_split_events(con, scheme_codes=[code])
        db.insert_nav_split_events(con, found, source="restore")
        after = {d: n for d, n in con.execute(
            "SELECT nav_date, nav FROM nav_adjusted WHERE scheme_code = %s", (code,)).fetchall()}

        mismatches = []
        for d, was in before.items():
            now = after.get(d)
            if was is None or now is None:
                ok = was is None and now is None
            else:
                ok = abs(now - was) <= max(READ_ABS_TOLERANCE, READ_REL_TOLERANCE * abs(was))
            if not ok and d in replaced and kinds.get(d) in ("corrected", "filled"):
                ok = True  # AMFI's own later correction, or a placeholder it filled: now reads as AMFI has it
            if not ok:
                mismatches.append({"date": d.isoformat(), "read_before": was, "read_after": now,
                                   "stored": staged.get(d, (None, None))[0], "amfi": staged.get(d, (None, None))[1]})
        verdict = {
            "scheme_code": code, "rows_staged": len(staged),
            "split_scaled": sum(1 for k in kinds.values() if k == "split_scaled"),
            "corrected": sum(1 for k in kinds.values() if k in ("corrected", "filled")),
            "other": sum(1 for k in kinds.values() if k == "other"),
            "splits_found": sum(1 for e in found if e["status"] == "applied"),
            "mismatches": len(mismatches),
            "sample": ([{"changed_since_fetch": changed_since_fetch}] if changed_since_fetch else []) + mismatches[:_SAMPLE],
        }
        passed = not mismatches and not changed_since_fetch
        if commit and (passed or (accept_changes and not changed_since_fetch)):
            # What each row held when it was overwritten, beside AMFI's figure: kept for good.
            con.executemany(
                "INSERT INTO nav_restore_log (scheme_code, nav_date, stored_nav, amfi_nav) VALUES (%s, %s, %s, %s)",
                [(code, d, old, new) for d, (old, new) in replaced.items()])
            con.execute("DELETE FROM nav_restore_staging WHERE scheme_code = %s", (code,))
            con.commit()
            verdict["status"] = "applied"
        else:
            con.rollback()
            verdict["status"] = "ready" if passed else "mismatch"
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()
    _record_verdict(verdict)
    return verdict


def _record_verdict(v: Dict[str, Any]) -> None:
    con = get_connection()
    try:
        con.execute(
            """INSERT INTO nav_restore_schemes (scheme_code, status, rows_staged, split_scaled, corrected, other,
                                               splits_found, mismatches, sample, checked_at, applied_at)
               VALUES (%(scheme_code)s, %(status)s, %(rows_staged)s, %(split_scaled)s, %(corrected)s, %(other)s,
                       %(splits_found)s, %(mismatches)s, %(sample)s, now(),
                       CASE WHEN %(status)s = 'applied' THEN now() END)
               ON CONFLICT (scheme_code) DO UPDATE SET status = EXCLUDED.status, rows_staged = EXCLUDED.rows_staged,
                   split_scaled = EXCLUDED.split_scaled, corrected = EXCLUDED.corrected, other = EXCLUDED.other,
                   splits_found = EXCLUDED.splits_found, mismatches = EXCLUDED.mismatches, sample = EXCLUDED.sample,
                   checked_at = now(), applied_at = COALESCE(EXCLUDED.applied_at, nav_restore_schemes.applied_at)""",
            {**v, "sample": json.dumps(v["sample"])})
    finally:
        con.close()


def _staged_schemes() -> List[int]:
    con = get_connection()
    try:
        return [int(r[0]) for r in con.execute(
            "SELECT DISTINCT scheme_code FROM nav_restore_staging ORDER BY 1").fetchall()]
    finally:
        con.close()


def check() -> Dict[str, int]:
    """The report: every staged fund restored and rolled back. Writes only the verdicts."""
    counts = {"ready": 0, "mismatch": 0}
    # The write lock per fund, not for the whole run, so a sync never waits behind all of it.
    for code in _staged_schemes():
        with WRITE_LOCK:
            counts[_restore_scheme(code, commit=False)["status"]] += 1
    return counts


def apply(scheme_codes: Optional[List[int]] = None, accept: Optional[List[int]] = None) -> Dict[str, int]:
    """Restores every staged fund that passes (or only `scheme_codes`), one transaction each,
    then rebuilds the performance table once. Funds in `accept` are restored even though
    their reading changes: each one's difference has been explained (report()) as damage the
    old normaliser did, which AMFI's figures and the split rules repair."""
    accepted = {int(c) for c in accept or []}
    counts = {"applied": 0, "mismatch": 0}
    for code in scheme_codes or _staged_schemes():
        with WRITE_LOCK:
            res = _restore_scheme(int(code), commit=True, accept_changes=int(code) in accepted)
        counts["applied" if res["status"] == "applied" else "mismatch"] += 1
    if counts["applied"]:
        from app import amfi_sync

        db.refresh_summary_table()
        # All history: restored funds read as before, but the whole index is cheap to confirm.
        amfi_sync.refresh_asset_class_index()
    return counts


def status() -> Dict[str, Any]:
    con = get_connection()
    try:
        days = dict(con.execute("SELECT status, count(*) FROM nav_restore_days GROUP BY 1").fetchall())
        staged = con.execute("SELECT count(*), count(DISTINCT scheme_code) FROM nav_restore_staging").fetchone()
        schemes = dict(con.execute("SELECT status, count(*) FROM nav_restore_schemes GROUP BY 1").fetchall())
        logged = con.execute("SELECT count(*), count(DISTINCT scheme_code) FROM nav_restore_log").fetchone()
    finally:
        con.close()
    through = settled_through(datetime.date.today())
    return {"days": {k: int(v) for k, v in days.items()},
            "days_total": (through - NAV_HISTORY_START).days + 1,
            "staged_rows": int(staged[0]), "staged_schemes": int(staged[1]),
            "schemes": {k: int(v) for k, v in schemes.items()},
            "restored_rows": int(logged[0]), "restored_schemes": int(logged[1])}


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--limit", type=int, default=None, help="fetch at most this many days")
    f.add_argument("--workers", type=int, default=FETCH_WORKERS)
    sub.add_parser("check")
    a = sub.add_parser("apply")
    a.add_argument("codes", nargs="*", type=int, help="only these funds")
    a.add_argument("--accept-file", help="a file of scheme codes, one a line, to restore though their reading changes")
    sub.add_parser("status")
    args = p.parse_args()
    if args.cmd == "fetch":
        print(fetch(workers=args.workers, limit=args.limit))
    elif args.cmd == "check":
        print(check())
    elif args.cmd == "apply":
        accept = [int(x) for x in open(args.accept_file).read().split()] if args.accept_file else None
        print(apply(args.codes or None, accept=accept))
    else:
        print(json.dumps(status(), indent=2))


if __name__ == "__main__":
    main()
