import datetime
import hashlib
import json
import logging
import math
import re
import threading
import time
from collections import Counter
from typing import Tuple, Optional, List, Dict, Any, Callable

import pandas as pd

from app.amfi_client import AmfiClient
from app.amfi_ter_client import AmfiTerClient, TER_PORTAL_PAGE_URL, canonical_row
from app.db import bulk
from app.db import queries as db
from app import costs_data
from app.sync import staleness
from app.sync.nav_history import DayFetchFailed, fetch_day

logger = logging.getLogger("amfi_sync")
logger.setLevel(logging.INFO)

# --- The one AMFI merge path ------------------------------------------------
# Every AMFI feed (daily NAVAll.txt, a historical backfill chunk, a single AMC's
# 90-day history) parses into the same shape -- scheme metadata plus NAV points --
# so all three share one merge, rather than the three byte-identical copies of a
# staging-table merge they each used to carry.

SCHEME_COLUMNS = [
    "scheme_code", "scheme_name", "fund_house", "category", "plan_type",
    "plan_source", "option_type", "option_source", "isin", "isin_reinvestment",
    "expense_ratio", "ter_status", "ter_source", "ter_source_url", "ter_as_of_date",
    "plan_variant",
]

# How an existing scheme row is reconciled with a freshly-downloaded one. Two
# rules matter here and both are load-bearing:
#   * AMFI's per-file headers don't always carry fund_house/category (a chunk
#     download can omit the AMC banner lines), so a blank incoming value must
#     not erase a good stored one.
#   * An 'official' TER comes from AMFI's dated Regulation 66 disclosure portal.
#     Official must never be overwritten by the NAV-merge fallback.
# Expressed as ON CONFLICT DO UPDATE expressions, this handles insert-or-update
# in one statement -- replacing the old UPDATE-then-INSERT-what's-missing pair.
#: Share of a TER month's pages that may be dropped before the sync calls itself failed
#: rather than merely noting the gap. Above this, the month is materially incomplete and
#: the next scheduled run should fetch it again.
TER_INCOMPLETE_FRACTION = 0.10
#: Through this day of a month, the daily TER sync fetches the previous month as well, so
#: the old month's last disclosures are not lost once the new month has rows.
TER_PREVIOUS_MONTH_DAYS = 3
#: Whether a complete TER fetch may *replace* the days it spans (deleting stored days it
#: does not repeat) rather than merge into them. Off since 2026-11-22, while the whole-month
#: export is new: a merge adds and corrects but cannot delete, so no download -- however
#: wrong -- can remove stored history. Every write still measures what a replace would have
#: deleted (ter_write_log.unrepeated_days); turn this back on once two weeks of nightly
#: writes show that number at or near zero. The write guard (queries.write_ter_history)
#: applies either way.
TER_AUTHORITATIVE_WRITES = False

SCHEME_UPDATE = {
    "scheme_name": "excluded.scheme_name",
    "fund_house": "CASE WHEN excluded.fund_house IS NOT NULL AND excluded.fund_house != ''"
                  " THEN excluded.fund_house ELSE schemes.fund_house END",
    "category": "CASE WHEN excluded.category IS NOT NULL AND excluded.category != ''"
                " THEN excluded.category ELSE schemes.category END",
    # COALESCE, not a plain overwrite: AMFI states the plan for only ~60% of rows, and
    # resolve_plan_options() works out most of the rest from the published Direct/Regular
    # NAVs. A plain overwrite would blank those hard-won values on the very next NAV sync
    # (the 23:30 run would leave 355 schemes unlabelled until the next morning's chain).
    # A value AMFI does state still wins -- it is the authority when it speaks.
    "plan_type": "COALESCE(excluded.plan_type, schemes.plan_type)",
    "option_type": "COALESCE(excluded.option_type, schemes.option_type)",
    # A source travels with its value and never on its own: it is taken from whichever
    # side the COALESCE above took the value from. Keyed on the *value* being NULL, not the
    # source, so a caller that states a value without a source records "unknown" rather
    # than leaving an older source beside a value it no longer explains.
    "plan_source": "CASE WHEN excluded.plan_type IS NULL"
                   " THEN schemes.plan_source ELSE excluded.plan_source END",
    "option_source": "CASE WHEN excluded.option_type IS NULL"
                     " THEN schemes.option_source ELSE excluded.option_source END",
    "isin": "COALESCE(excluded.isin, schemes.isin)",
    # COALESCE here is the rule for a feed that did NOT carry the reinvestment column: its
    # NULL means "unknown", so the stored evidence is kept. A feed that did carry it merges
    # through SCHEME_UPDATE_REINVESTMENT_REPORTED instead, where NULL means "AMFI says
    # none" and clears the value -- see _merge_amfi_payload.
    "isin_reinvestment": "COALESCE(excluded.isin_reinvestment, schemes.isin_reinvestment)",
    # Set by any row that names the variant, never cleared by one that does not: the daily
    # file's base name and bare "Growth" option are silence, not "an ordinary plan"
    # (app/plan_variant.py).
    "plan_variant": "COALESCE(excluded.plan_variant, schemes.plan_variant)",
    "expense_ratio": "CASE WHEN schemes.ter_status = 'official'"
                     " THEN schemes.expense_ratio ELSE excluded.expense_ratio END",
    "ter_status": "CASE WHEN schemes.ter_status = 'official'"
                  " THEN schemes.ter_status ELSE excluded.ter_status END",
    "ter_source": "CASE WHEN schemes.ter_status = 'official'"
                  " THEN schemes.ter_source ELSE excluded.ter_source END",
    "ter_source_url": "CASE WHEN schemes.ter_status = 'official'"
                      " THEN schemes.ter_source_url ELSE excluded.ter_source_url END",
    "ter_as_of_date": "CASE WHEN schemes.ter_status = 'official'"
                      " THEN schemes.ter_as_of_date ELSE excluded.ter_as_of_date END",
}

# The same rules for rows whose file carried the "ISIN Div Reinvestment" column: there the
# incoming value is AMFI's complete answer -- a real ISIN, or NULL for a placeholder -- so it
# replaces what is stored. Without this a scheme that loses its dividend option would keep
# the stale ISIN (and read as IDCW on the strength of it) forever.
#
# Why a second rule set rather than a sentinel value in one column: the "clear" vs "keep"
# distinction has to reach ON CONFLICT, but whatever the staging row carries is also what a
# brand-new scheme gets INSERTed with, so a sentinel string would land in fresh rows. Routing
# each row through the rule its file earned keeps the stored value to NULL-or-a-real-ISIN on
# both the insert and the update path, with no change to db/bulk.py.
def _stored_first(column: str) -> str:
    return (f"CASE WHEN schemes.{column} IS NOT NULL AND schemes.{column}::text <> ''"
            f" THEN schemes.{column} ELSE excluded.{column} END")


# For AMFI's *history* report (backfills, missed-day fills): what it says about a scheme is
# as old as the range it covers, so it may introduce a scheme and fill a blank, but never
# overwrite what is stored. With SCHEME_UPDATE, a 2010 window rewrote today's name, plan,
# ISIN and SEBI category with 2010's ("Open Ended Schemes ( Income )"): live schemes were
# put back by the next daily file, closed ones kept whichever old name came last, and the
# 22 Nov audit's two errors were names rewritten that evening. A source travels with its
# value, so it is filled only together with it; the TER fields move as one set.
#
# One exception to "never overwrite": a stored option of "Other" (an old parser's "could not
# tell") becomes IDCW when the report carries a real reinvestment ISIN of the scheme's own --
# the same evidence the parser itself ranks above every other (amfi_client). The 23 Nov
# backfill filled such ISINs in for five closed UTI FTIF dividend options and left them
# "Other", which the data audit then rightly called errors. Only a well-formed ISIN that
# differs from the scheme's main one counts: AMFI's old files put "Redeemed" or "NA" in the
# column, or repeat the main ISIN there (PineBridge's Bonus options), and neither is a
# registrar issuing a reinvestment ISIN.
_HISTORY_PROVES_IDCW = (
    "schemes.option_type = 'Other'"
    " AND excluded.isin_reinvestment ~ '^INF[A-Z0-9]{9}$'"
    " AND excluded.isin_reinvestment IS DISTINCT FROM excluded.isin"
)
SCHEME_UPDATE_HISTORICAL = {
    "scheme_name": _stored_first("scheme_name"),
    "fund_house": _stored_first("fund_house"),
    "category": _stored_first("category"),
    "plan_type": "COALESCE(schemes.plan_type, excluded.plan_type)",
    "option_type": f"CASE WHEN {_HISTORY_PROVES_IDCW} THEN 'IDCW'"
                   " ELSE COALESCE(schemes.option_type, excluded.option_type) END",
    "plan_source": "CASE WHEN schemes.plan_type IS NULL THEN excluded.plan_source ELSE schemes.plan_source END",
    "option_source": f"CASE WHEN {_HISTORY_PROVES_IDCW} THEN 'isin'"
                     " WHEN schemes.option_type IS NULL THEN excluded.option_source ELSE schemes.option_source END",
    "isin": _stored_first("isin"),
    "isin_reinvestment": "COALESCE(schemes.isin_reinvestment, excluded.isin_reinvestment)",
    # The history report carries the full name, so it is where most variants are learned.
    "plan_variant": "COALESCE(schemes.plan_variant, excluded.plan_variant)",
    **{col: f"CASE WHEN schemes.ter_status IS NOT NULL THEN schemes.{col} ELSE excluded.{col} END"
       for col in ("expense_ratio", "ter_status", "ter_source", "ter_source_url", "ter_as_of_date")},
}


SCHEME_UPDATE_REINVESTMENT_REPORTED = {
    **SCHEME_UPDATE,
    "isin_reinvestment": "excluded.isin_reinvestment",
}


def _scheme_rows(schemes_dict: Dict[int, dict]) -> List[tuple]:
    """Flattens parsed scheme metadata into SCHEME_COLUMNS order, merging in
    cost fields from get_scheme_cost_specs. Plain tuples for executemany."""
    rows = []
    for s in schemes_dict.values():
        specs = costs_data.get_scheme_cost_specs(
            s["scheme_code"], s["scheme_name"], s["category"], s["plan_type"]
        )
        rows.append((
            s["scheme_code"], s["scheme_name"], s["fund_house"], s["category"],
            s["plan_type"], s.get("plan_source"), s["option_type"], s.get("option_source"),
            s["isin"], s.get("isin_reinvestment"),
            specs.get("expense_ratio"), specs.get("ter_status"),
            specs.get("ter_source"), specs.get("ter_source_url"),
            specs.get("ter_as_of_date"),
            s.get("plan_variant"),
        ))
    return rows


def _dedupe_nav(nav_rows: List[tuple]) -> List[tuple]:
    """Collapses duplicate (scheme_code, nav_date) points -- last one wins, matching
    the previous drop_duplicates() -- and returns them sorted by primary key.

    The sort is not cosmetic: rows arrive grouped by AMC, so NAV points for one
    scheme are scattered across the file by date. Feeding them to the upsert in
    primary-key order turns what would be random probes all over the nav_history
    B-tree into a near-sequential walk, so the pages a batch touches stay hot in
    the page cache instead of being faulted in and out one row at a time. Costs a
    fraction of a second in Python; saves far more than that in page churn on a
    table heading for millions of rows."""
    deduped = {(code, date): (code, date, nav) for code, date, nav in nav_rows}
    return sorted(deduped.values())


def _merge_amfi_payload(
    schemes_dict: Dict[int, dict],
    nav_rows: List[tuple],
    label: str,
    should_stop: Optional[Any] = None,
    reinvestment_clears: bool = True,
    historical: bool = False,
    stats: Optional[Dict[str, Any]] = None,
) -> Tuple[int, int]:
    """Merges one parsed AMFI payload into schemes + nav_history.

    Two primary-key upserts, no staging tables, no joins -- see db/bulk.py for
    why the staging-table merge this replaced was quadratic. Returns
    (schemes written, NAV rows written), both counting rows *submitted*. `stats`, when
    given, also gets `nav_changed`: the NAV rows actually inserted or corrected, which is
    what a message to the owner should report (see BulkResult.rows_changed).

    `historical=True` is for AMFI's history report (backfill chunks, missed-day catch-up),
    whose figures are raw while the stored ones may be split-normalised: it merges NAVs
    under HISTORICAL_NAV_UPDATE_WHERE / HISTORICAL_NAV_SOURCE_WHERE instead of overwriting.
    The daily file only ever carries each scheme's newest NAV, which no split has scaled,
    so it keeps the plain overwrite -- and with it a same-day correction of any size.

    Schemes are split by whether their row's file reported the reinvestment-ISIN column
    (see SCHEME_UPDATE_REINVESTMENT_REPORTED); a dict without the flag -- any caller that
    predates it -- falls in the keep-what-is-stored group, the safe side.
    `reinvestment_clears=False` puts every row there: the historical backfill passes it,
    because a blank in a 2015 report says the scheme had no reinvestment ISIN *then*,
    which is no grounds for deleting the one it carries today."""
    reported: Dict[int, dict] = {}
    unreported: Dict[int, dict] = {}
    for code, s in schemes_dict.items():
        (reported if reinvestment_clears and s.get("isin_reinvestment_reported") else unreported)[code] = s
    nav_final = _dedupe_nav(nav_rows)

    con = db.get_connection()
    try:
        sch_written = 0
        # History never overwrites what is stored about a scheme (SCHEME_UPDATE_HISTORICAL).
        for group, rules, group_label in (
            (unreported, SCHEME_UPDATE_HISTORICAL if historical else SCHEME_UPDATE, "schemes"),
            (reported, SCHEME_UPDATE_HISTORICAL if historical else SCHEME_UPDATE_REINVESTMENT_REPORTED,
             "schemes (reinvestment column reported)"),
        ):
            if not group:
                continue
            sch_written += bulk.upsert(
                con,
                table="schemes",
                columns=SCHEME_COLUMNS,
                conflict_columns=["scheme_code"],
                rows=_scheme_rows(group),
                update=rules,
                label=f"{label} {group_label}",
            ).rows_written
        nav = bulk.upsert(
            con,
            table="nav_history",
            columns=["scheme_code", "nav_date", "nav"],
            conflict_columns=["scheme_code", "nav_date"],
            rows=nav_final,
            # A re-downloaded NAV point should reflect AMFI's current value (they
            # do restate), but re-writing an identical value would still dirty the
            # page and grow the WAL -- so skip the no-op case. IS DISTINCT FROM
            # correctly handles NULLs and is valid PostgreSQL syntax.
            update={"nav": "excluded.nav"},
            update_where=(HISTORICAL_NAV_UPDATE_WHERE if historical
                          else "nav_history.nav IS DISTINCT FROM excluded.nav"),
            source_where=HISTORICAL_NAV_SOURCE_WHERE if historical else None,
            label=f"{label} nav",
            should_stop=should_stop,
        )
        if stats is not None:
            stats["nav_changed"] = nav.rows_changed
        return sch_written, nav.rows_written
    finally:
        con.close()

# --- SYNC HEALTH HISTORY (surfaced on the Data Management page) ---
_SYNC_HISTORY_LOCK = threading.Lock()
_SYNC_HISTORY: Dict[str, Any] = {
    "last_attempt_at": None,
    "last_attempt_trigger": None,
    "last_success_at": None,
    "last_success_msg": None,
    "last_failure_at": None,
    "last_error": None,
    "total_syncs": 0,
    "total_failures": 0,
}

def _now_ist() -> datetime.datetime:
    return datetime.datetime.utcnow() + datetime.timedelta(hours=5, minutes=30)

def get_sync_history() -> Dict[str, Any]:
    """Last-attempt/last-success/last-failure timestamps across every sync trigger (scheduled,
    hourly heartbeat, or manual UI click) — they all funnel through sync_daily_nav()."""
    with _SYNC_HISTORY_LOCK:
        return dict(_SYNC_HISTORY)

def _record_sync_result(success: bool, msg: str, trigger: str = "manual") -> None:
    with _SYNC_HISTORY_LOCK:
        now = _now_ist()
        _SYNC_HISTORY["last_attempt_at"] = now
        _SYNC_HISTORY["last_attempt_trigger"] = trigger
        _SYNC_HISTORY["total_syncs"] += 1
        if success:
            _SYNC_HISTORY["last_success_at"] = now
            _SYNC_HISTORY["last_success_msg"] = msg
        else:
            _SYNC_HISTORY["last_failure_at"] = now
            _SYNC_HISTORY["last_error"] = msg
            _SYNC_HISTORY["total_failures"] += 1


# --- OFFICIAL TER SYNC HEALTH HISTORY (separate from NAV sync — different cadence/source) ---
_TER_SYNC_HISTORY_LOCK = threading.Lock()
_TER_SYNC_HISTORY: Dict[str, Any] = {
    "last_attempt_at": None,
    "last_attempt_trigger": None,
    "last_success_at": None,
    "last_success_msg": None,
    "last_failure_at": None,
    "last_error": None,
    "total_syncs": 0,
    "total_failures": 0,
}

#: The trigger TER-history months pass (app/orchestration/ter_history.py): they stay out of
#: the TER sync health record, which is about the current month.
TER_BACKFILL_TRIGGER = "backfill"
#: Serializes fetches against AMFI's TER portal across every caller (see _sync_official_ter_impl).
_TER_PORTAL_LOCK = threading.Lock()


def get_ter_sync_history() -> Dict[str, Any]:
    """Last-attempt/last-success/last-failure timestamps for the official AMFI TER-portal
    sync — tracked separately from get_sync_history() (daily NAV sync) since it runs on
    its own cadence against a different AMFI feed."""
    with _TER_SYNC_HISTORY_LOCK:
        return dict(_TER_SYNC_HISTORY)

def _ter_prefix_for(our_row: Any) -> Optional[str]:
    """Which of AMFI's TER column sets ("d_" Direct / "r_" Regular) a scheme of ours reads."""
    raw_plan = str(our_row["plan_type"] or "").strip().lower()
    raw_name = str(our_row["scheme_name"] or "").strip().lower()
    if "direct" in raw_plan or "direct" in raw_name:
        return "d_"
    if "regular" in raw_plan or "regular" in raw_name:
        return "r_"
    return None


def _full_scheme_name(name: Any) -> str:
    """A scheme name with only case and punctuation set aside -- unlike
    costs_data.normalize_scheme_name, it keeps "Growth", "IDCW" and the plan words."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(name or "").lower()).split())


def _ter_keys_for_our_schemes(our_matches: pd.DataFrame, keys: List[str],
                              key_name: Dict[str, str]) -> Optional[Dict[int, List[str]]]:
    """Which of AMFI's codes each of our schemes sharing one normalized name reads.

    One code: every one of them reads it. Several: each scheme is tied to the one code whose
    latest name is exactly its own name, case and punctuation aside -- SBI publishes its
    Growth and IDCW liquid ETFs as separate codes named "... - Growth" and "... - IDCW",
    which the normalized name cannot tell apart. None when any of our schemes cannot be
    tied to exactly one code that way."""
    if len(keys) == 1:
        return {int(r["scheme_code"]): list(keys) for _, r in our_matches.iterrows()}
    by_full: Dict[str, List[str]] = {}
    for k in keys:
        by_full.setdefault(_full_scheme_name(key_name[k]), []).append(k)
    out: Dict[int, List[str]] = {}
    for _, r in our_matches.iterrows():
        hit = by_full.get(_full_scheme_name(r["scheme_name"]))
        if not hit or len(hit) != 1:
            return None
        out[int(r["scheme_code"])] = hit
    return out


def _is_etf(scheme_name: Any) -> bool:
    """An exchange-traded fund, by its name: one unit class, so no Direct or Regular plan."""
    return bool(re.search(r"\bETF\b|exchange\s+traded", str(scheme_name or ""), re.I))


def _stamp_single_plan(codes: set) -> int:
    """Records why these ETFs carry the plan they do. AMFI's TER disclosure fills one plan's
    columns for them, which is what an ETF's single unit class looks like; the app labels such
    a scheme "Regular" (see _ter_columns_for). Before this, 233 live ETFs counted as plans "of
    unknown origin" on Data Management. A label is never changed, only an empty one filled,
    and a source only recorded where none was."""
    if not codes:
        return 0
    with db.WRITE_LOCK:
        con = db.get_connection()
        try:
            stamped = con.execute(
                "UPDATE schemes SET plan_source = 'single_plan' WHERE scheme_code = ANY(%s)"
                " AND COALESCE(plan_type, '') <> '' AND plan_source IS NULL", (sorted(codes),)).rowcount or 0
            filled = con.execute(
                "UPDATE schemes SET plan_type = 'Regular', plan_source = 'single_plan' WHERE scheme_code = ANY(%s)"
                " AND COALESCE(plan_type, '') = ''", (sorted(codes),)).rowcount or 0
        finally:
            con.close()
    if stamped or filled:
        logger.info(f"AMFI TER sync: recorded {stamped + filled} ETF(s) as single-plan "
                    f"({filled} had no plan label and were given the single-plan convention, Regular).")
    return stamped + filled


def _only_plan_published(date_rows: List[Dict[str, Any]]) -> Optional[str]:
    """"d_" or "r_" when, on every one of these days, AMFI filled in that plan's figures and
    left the other plan's at zero; None otherwise."""
    def filled(row: Dict[str, Any], p: str) -> bool:
        return any(float(row.get(f"{p}{k}") or 0.0) != 0.0
                   for k in ("ber", "brokerage", "transaction", "statutory", "ter"))
    found = set()
    for row in date_rows:
        d, r = filled(row, "d_"), filled(row, "r_")
        if d == r:
            return None
        found.add("d_" if d else "r_")
    return found.pop() if len(found) == 1 else None


def _ter_columns_for(row: Dict[str, Any], prefix: str, plans_we_hold: set) -> str:
    """The column set to read for a scheme whose plan says `prefix`.

    A single-plan scheme (every ETF) is disclosed by AMFI under ONE set of columns -- the
    Direct ones -- with the other set published as 0.0000 in every field. We label such a
    scheme "Regular", so reading "its" columns gave 108 live ETFs a TER of exactly 0.0000
    (Nippon Gold BeES: AMFI publishes 0.8100). All-zero columns mean "this plan does not
    exist", not "this plan is free": when they are all zero, the other plan's are not, and
    we hold no scheme of that other plan, the published set is the one that applies."""
    other = "r_" if prefix == "d_" else "d_"
    own_empty = all(float(row.get(f"{prefix}{k}") or 0.0) == 0.0
                    for k in ("ber", "brokerage", "transaction", "statutory", "ter"))
    if own_empty and float(row.get(f"{other}ter") or 0.0) > 0.0 and other not in plans_we_hold:
        return other
    return prefix


def _record_ter_sync_result(success: bool, msg: str, trigger: str = "manual") -> None:
    with _TER_SYNC_HISTORY_LOCK:
        now = _now_ist()
        _TER_SYNC_HISTORY["last_attempt_at"] = now
        _TER_SYNC_HISTORY["last_attempt_trigger"] = trigger
        _TER_SYNC_HISTORY["total_syncs"] += 1
        if success:
            _TER_SYNC_HISTORY["last_success_at"] = now
            _TER_SYNC_HISTORY["last_success_msg"] = msg
        else:
            _TER_SYNC_HISTORY["last_failure_at"] = now
            _TER_SYNC_HISTORY["last_error"] = msg
            _TER_SYNC_HISTORY["total_failures"] += 1

def sync_daily_nav(_trigger: str = "manual", refresh_summary: bool = True,
                   split_scan_since: Optional[datetime.date] = None) -> Tuple[bool, str]:
    """Its writes are serialized via db.WRITE_LOCK, so they never interleave with the
    backfill worker's or another sync's; the download before them is not, so a slow AMFI
    response holds up no other writer (see _sync_daily_nav_impl).
    Every call (scheduled, heartbeat, or manual) records its outcome via get_sync_history().

    `refresh_summary=False` leaves the summary-table rebuild to the caller -- sync_all()
    runs three writers back to back and rebuilds once at the end instead of three times.
    With True (the 23:30 sync, the button, a catch-up) the recent window's splits are
    adjusted before the rebuild; `split_scan_since` widens that window for a catch-up that
    filled older days."""
    splits_ok = True
    try:
        success, msg = _sync_daily_nav_impl(refresh_summary=False)
        if success and refresh_summary:
            splits_ok, msg = _repair_recent_splits_and_rebuild(msg, split_scan_since)
    except Exception as e:
        _record_sync_result(False, str(e), _trigger)
        raise
    _record_sync_result(success, msg, _trigger)
    # Only once the data is final: with refresh_summary=False the caller (sync_all) still has
    # split normalisation and the summary rebuild to run, and alerts judged before those
    # would read yesterday's prices beside today's -- or an unadjusted split as a -90% fall,
    # which the monthly dedupe would then keep on screen. sync_all evaluates at its end.
    if success and refresh_summary and splits_ok:
        _evaluate_holdings_alerts()
    return success, msg


def refresh_asset_class_index(since: Optional[datetime.date] = None) -> Dict[str, Any]:
    """The Overview's stored asset-class index (app/db/asset_class_index.py), from `since`'s
    month on, or all of it. After the performance table, from the same NAVs. Guarded: the
    NAVs and the table are stored whatever happens here, and the next sync rebuilds it."""
    from app.db import asset_class_index

    try:
        return {"ok": True, **asset_class_index.rebuild(since=since)}
    except Exception as e:  # noqa: BLE001
        logger.exception("Asset-class index rebuild failed")
        return {"ok": False, "reason": str(e)}


def _repair_recent_splits_and_rebuild(msg: str, since: Optional[datetime.date] = None) -> Tuple[bool, str]:
    """The standalone NAV sync's tail: the recent window's split detection, then the rebuild.

    This path used to rebuild and evaluate the owner's alerts with no split handling at all,
    so an ETF that split that day was valued at a tenth of its price until the 00:05 chain
    ran -- and the drawdown alert it tripped was kept by the monthly dedupe. Only the window,
    never the weekly full-history scan: that one belongs to the nightly chain, and holding
    WRITE_LOCK for up to 15 minutes at 23:30 would stall every other writer.
    Returns (whether the window is scanned, the message with any failure appended)."""
    window_start = _now_ist().date() - datetime.timedelta(days=NAV_SPLIT_SCAN_DAYS)
    scan_from = min(since, window_start) if since else window_start
    splits_ok = True
    try:
        found = db.record_nav_split_events(since=scan_from)
        if found["applied"]:
            msg += f" Recorded {found['applied']} unit split(s)."
        if found["review"]:
            msg += f" {found['review']} possible split(s) need a look on Data Management."
    except Exception as e:  # noqa: BLE001 -- the NAVs landed; say what did not
        logger.exception("Split detection after the NAV sync failed")
        splits_ok = False
        msg += f" Unit-split detection failed ({e}), so holdings alerts were not checked."
    db.refresh_summary_table()
    index = refresh_asset_class_index(since=scan_from)
    if not index["ok"]:
        msg += f" The asset-class index was not rebuilt ({index['reason']}); the next sync rebuilds it."
    return splits_ok, msg


def _evaluate_holdings_alerts() -> None:
    """New NAVs can trip the owner's holdings alert rules (drift, drawdown, stale
    NAV). Runs after WRITE_LOCK is released, and can never fail or change the
    reported outcome of the market-data sync itself."""
    try:
        from app.services import holdings_insights

        holdings_insights.evaluate_all()
    except Exception:
        logger.exception("Holdings alert evaluation after NAV sync failed")

def _sync_daily_nav_impl(refresh_summary: bool = True) -> Tuple[bool, str]:
    """
    Fetches the latest official AMFI NAVAll.txt and upserts new daily NAV records into DuckDB.
    Uses high-speed DataFrame staging bulk operations instead of slow row-by-row loops.
    """
    client = AmfiClient()
    logger.info("Fetching daily NAV file from AMFI portal...")

    raw_text = client.download_daily_report()
    if not raw_text or len(raw_text) < 100:
        return False, "Failed to download daily NAV file from AMFI."

    schemes_dict = {}
    nav_rows = []

    for scheme_meta, nav_record in client.parse_amfi_nav_lines(raw_text):
        code = scheme_meta["scheme_code"]
        if code not in schemes_dict:
            schemes_dict[code] = scheme_meta
        nav_rows.append((nav_record["scheme_code"], nav_record["nav_date"], nav_record["nav"]))

    if not nav_rows:
        return False, "No valid NAV rows parsed from AMFI daily feed."

    refusal, shortfall = _check_daily_nav_file(nav_rows)
    if refusal:
        logger.error(f"Daily NAV file not stored: {refusal}")
        return False, f"AMFI's daily NAV file was not stored: {refusal}"

    # Only the writes hold WRITE_LOCK. The download above used to sit inside it too, so a
    # slow AMFI response stalled every other writer -- a backfill chunk, a manual rebuild --
    # for as long as the download took.
    merge_stats: Dict[str, Any] = {}
    with db.WRITE_LOCK:
        try:
            _merge_amfi_payload(schemes_dict, nav_rows, label="daily", stats=merge_stats)
        except Exception as e:
            logger.error(f"Error updating database: {e}")
            return False, str(e)

        # Refresh materialized summary table
        if refresh_summary:
            db.refresh_summary_table()
    msg = _daily_nav_message(len(schemes_dict), merge_stats.get("nav_changed", 0),
                             [row[1] for row in nav_rows])
    if shortfall:
        # Stored all the same -- the merge only adds and corrects, so a short file cannot
        # remove anything -- but reported as a failure, so it is visible and fetched again.
        msg = f"{msg} But the file looks incomplete: {shortfall}"
        logger.warning(msg)
        return False, msg
    logger.info(msg)
    return True, msg


#: The daily file is refused when more than this share of the schemes it prices (and at
#: least NAV_IMPLAUSIBLE_FLOOR of them) moved by more than NAV_IMPLAUSIBLE_RATIO either way
#: against their last stored NAV. A real day moves a handful that far (unit splits, which
#: the normaliser adjusts afterwards); a file read with its columns misplaced moves nearly
#: all of them, and the plain overwrite the daily file uses would have stored every one.
NAV_IMPLAUSIBLE_RATIO = 1.5
NAV_IMPLAUSIBLE_MAX_FRACTION = 0.02
NAV_IMPLAUSIBLE_FLOOR = 25
#: The file lists every scheme with its latest NAV. Fewer than this share of the schemes we
#: hold priced in the past week means AMFI served part of it.
NAV_FILE_MIN_COVERAGE = 0.80
NAV_ACTIVE_WINDOW_DAYS = 7


def _check_daily_nav_file(nav_rows: List[tuple]) -> Tuple[Optional[str], Optional[str]]:
    """(refusal, shortfall) for a parsed daily file, read against what is stored. A refusal
    means nothing may be written; a shortfall means the file is short but harmless to merge.
    Both None on an empty database, which has nothing to compare against."""
    latest = {}
    for code, date, nav in nav_rows:
        if code not in latest or date > latest[code][0]:
            latest[code] = (date, nav)
    main_date = Counter(d for d, _ in latest.values()).most_common(1)[0][0]
    window_start = main_date - datetime.timedelta(days=NAV_ACTIVE_WINDOW_DAYS)
    recent = {code: dn for code, dn in latest.items() if dn[0] >= window_start and dn[1] > 0}
    con = db.get_connection()
    try:
        stored_active = con.execute(
            "SELECT count(DISTINCT scheme_code) FROM nav_history WHERE nav_date BETWEEN %s AND %s",
            (window_start, main_date)).fetchone()[0] or 0
        codes = list(recent)
        compared = con.execute("""
            SELECT i.code, i.nav, p.nav
            FROM unnest(%s::bigint[], %s::date[], %s::float8[]) AS i(code, d, nav)
            CROSS JOIN LATERAL (
                SELECT h.nav FROM nav_history h
                WHERE h.scheme_code = i.code AND h.nav_date <= i.d AND h.nav > 0
                ORDER BY h.nav_date DESC LIMIT 1) p
        """, (codes, [recent[c][0] for c in codes], [float(recent[c][1]) for c in codes])).fetchall()
    finally:
        con.close()
    jumps = [(code, new, old) for code, new, old in compared
             if max(new / old, old / new) > NAV_IMPLAUSIBLE_RATIO]
    limit = max(NAV_IMPLAUSIBLE_FLOOR, NAV_IMPLAUSIBLE_MAX_FRACTION * len(compared))
    if len(jumps) > limit:
        sample = ", ".join(f"{c}: {o:g} -> {n:g}" for c, n, o in jumps[:3])
        return (f"{len(jumps):,} of the {len(compared):,} schemes it prices moved more than "
                f"{NAV_IMPLAUSIBLE_RATIO:g}x against their last stored NAV (limit {int(limit):,}; e.g. {sample}). "
                f"That is a misread or broken file, not a market day, so the stored NAVs were kept."), None
    if stored_active and len(recent) < NAV_FILE_MIN_COVERAGE * stored_active:
        return None, (f"it prices {len(recent):,} schemes in the week to {main_date:%d %b %Y}, against "
                      f"{stored_active:,} stored for that week.")
    return None, None


def _daily_nav_message(schemes_in_file: int, nav_changed: int, nav_dates: List[Any]) -> str:
    """What a daily NAV sync did, in the owner's terms.

    It used to say "Successfully synced 14,441 NAV records across 14,441 schemes!" on every
    run. Both numbers were the size of AMFI's file: about a third of its schemes stopped
    pricing years ago (some in 2008) and are listed with their last NAV, and the nightly
    refresh re-reads at 00:05 the same file the 23:30 sync stored, so it stored nothing
    while reporting 14,441. This reports what changed, and the date most of the file
    carries, which tells you whether AMFI had published the day's NAVs yet."""
    counts = Counter(nav_dates)
    main_date = counts.most_common(1)[0][0] if counts else None
    dated = f", most dated {main_date:%d %b %Y}" if isinstance(main_date, datetime.date) else ""
    if nav_changed:
        return (f"Stored {nav_changed:,} new or corrected NAVs. AMFI's file listed "
                f"{schemes_in_file:,} schemes{dated}; the rest were already stored.")
    return f"No new NAVs: everything in AMFI's file ({schemes_in_file:,} schemes{dated}) was already stored."


def sync_official_ter(_trigger: str = "manual", months: Optional[List[str]] = None,
                      stats: Optional[Dict[str, Any]] = None,
                      progress: Optional[Callable[[str], None]] = None) -> Tuple[bool, str]:
    """Fetches AMFI's official, dated TER-portal disclosure (SEBI Regulation 66) and promotes
    matched schemes' current TER to 'official' status, run on the same daily cadence as
    sync_daily_nav().

    Unlike sync_daily_nav(), this does NOT hold db.WRITE_LOCK for its whole duration: the
    AMFI TER API caps pageSize at 100, so covering one calendar month can take hundreds of
    sequential HTTP requests (multiple minutes by month-end) — holding WRITE_LOCK across all
    of that would block every other writer (a manual "Sync Now" click) for the whole fetch.
    Only the two actual DB-mutating calls inside (db.upsert_ter_history,
    db.apply_latest_official_ter) take WRITE_LOCK, and only for their own brief duration.

    `stats`, when given, is filled in with the row and scheme counts this run produced. The
    backfill needs them for its progress display and its checkpoint ledger, and the counts
    were otherwise reachable only by scraping them back out of the human-readable message.

    `progress`, when given, is told how far the download has got after every page.
    """
    # A historical backfill month is not the current-TER sync: recording it here made the
    # health card report a 2019 month's outcome as the daily sync's, green or red.
    record = _trigger != TER_BACKFILL_TRIGGER
    try:
        success, msg = _sync_official_ter_impl(months, stats, progress, trigger=_trigger)
    except Exception as e:
        if record:
            _record_ter_sync_result(False, str(e), _trigger)
        raise
    if record:
        _record_ter_sync_result(success, msg, _trigger)
    return success, msg

#: sync_meta key holding the TER probe log, and how many fetches it keeps (two a day, two
#: months each early in a month: well over a fortnight).
TER_PROBE_META_KEY = "ter_month_probe"
TER_PROBE_KEEP = 120


class _MonthDigest:
    """A fingerprint of a month's rows that ignores the order they arrived in (the pages come
    back in whatever order the parallel fetch finishes): the sum of each row's hash. Kept as
    it goes, so a ~39,000-row month is never held in memory to be sorted."""

    _MASK = (1 << 160) - 1

    def __init__(self) -> None:
        self.rows = 0
        self._sum = 0

    def add(self, raw_row: Any) -> None:
        # Over what the row says, not how it was spelled: the export and the JSON pages send
        # the same row as "1.78" and "1.7800", and only the pages carry TER_Year and MF_ID.
        # (Digests recorded before 2026-11-22 hashed the raw JSON and do not compare.)
        canonical = canonical_row(raw_row) if isinstance(raw_row, dict) else None
        line = json.dumps(canonical if canonical is not None else raw_row,
                          sort_keys=True, default=str).encode("utf-8")
        self._sum = (self._sum + int.from_bytes(hashlib.sha1(line).digest(), "big")) & self._MASK
        self.rows += 1

    def hexdigest(self) -> str:
        return f"{self._sum:040x}"


def _ter_probe_entry(client: AmfiTerClient, month: str, digest: _MonthDigest) -> Dict[str, Any]:
    """One month's fetch as evidence for skipping unchanged months: page 1's metadata beside
    a fingerprint of everything the month held. The daily sync downloads all ~390 pages of
    the month each time, 90% of a full refresh; if page 1 alone shows when the contents
    changed, unchanged months need not be downloaded. Undecided until this log says so."""
    m = client.month_pages.get(month) or {}
    return {
        "at": round(time.time()),
        "month": month,
        "meta": client.first_page_meta.get(month),
        "pages": m.get("total"),
        "pages_failed": m.get("failed"),
        "rows": digest.rows,
        "digest": digest.hexdigest(),
    }


def _record_ter_probe(entries: List[Dict[str, Any]]) -> None:
    """Appends to the probe log in sync_meta; never fails the sync."""
    try:
        raw = db.get_sync_meta_values([TER_PROBE_META_KEY]).get(TER_PROBE_META_KEY)
        log = json.loads(raw) if raw else []
        log = (log if isinstance(log, list) else []) + entries
        db.set_sync_meta_value(TER_PROBE_META_KEY, json.dumps(log[-TER_PROBE_KEEP:], default=str))
    except Exception:  # noqa: BLE001 -- evidence gathering, not the sync
        logger.warning("Could not record the TER probe entry", exc_info=True)


def _sync_official_ter_impl(months: Optional[List[str]] = None,
                            stats: Optional[Dict[str, Any]] = None,
                            progress: Optional[Callable[[str], None]] = None,
                            trigger: str = "manual") -> Tuple[bool, str]:
    client = AmfiTerClient(progress=progress)
    recent = AmfiTerClient.recent_months(2)
    if months is None:
        con = db.get_connection()
        try:
            # Must test the end of the interval, not its start. ter_date is now the date a
            # TER *took effect*, so a fund whose fee has not moved in a year carries a row
            # dated a year ago however fresh the data is -- testing that would have reported
            # every scheme stale and pulled two months on every single daily sync.
            has_recent_ter = con.execute(
                "SELECT 1 FROM ter_history "
                "WHERE COALESCE(valid_to, ter_date) >= (CURRENT_DATE - INTERVAL '60 days') LIMIT 1;"
            ).fetchone() is not None
        except Exception:
            has_recent_ter = False
        finally:
            con.close()
        # Both months early in a month as well. The previous month is only reached by the
        # fallback below when the new month has no rows at all, so once AMFI publishes
        # anything for the 1st, disclosures for the old month's last days were never fetched.
        early_in_month = datetime.date.today().day <= TER_PREVIOUS_MONTH_DAYS
        months_to_try = [recent[0]] if has_recent_ter and not early_in_month else recent
    else:
        months_to_try = months

    # 1. Fetch and validate every row across the requested months. One fetch at a time
    # against the portal: the nightly refresh's TER step and a TER backfill used to run side
    # by side, doubling the concurrent requests on a portal that already answers four with
    # 429s. The other waits for the fetch, never for the database work after it.
    parsed_rows: List[Dict[str, Any]] = []
    months_fetched: List[str] = []
    if progress is not None and _TER_PORTAL_LOCK.locked():
        progress("waiting for the TER backfill to finish downloading its month")
    probes: List[Dict[str, Any]] = []
    with _TER_PORTAL_LOCK:
        for month in months_to_try:
            month_count = 0
            digest = _MonthDigest()
            for raw_row in client.fetch_month(month):
                digest.add(raw_row)
                parsed = AmfiTerClient.parse_row(raw_row)
                if parsed:
                    parsed_rows.append(parsed)
                    month_count += 1
            logger.info(f"AMFI TER portal: fetched {month_count:,} valid rows for {month}.")
            if month_count > 0:
                months_fetched.append(month)
            if months is None:  # the daily sync's months, not a backfill's
                probes.append(_ter_probe_entry(client, month, digest))

        # Fallback to the previous month only when the current month was fetched cleanly and
        # is simply empty. A current month whose first page never came used to fall back
        # too, and then 1 lost page out of the old month's 124 passed as a near-complete
        # fetch: green, with the month the sync exists for missing entirely.
        if (not parsed_rows and months is None and len(months_to_try) == 1
                and client.month_is_clean(months_to_try[0])):
            fallback_month = recent[1]
            logger.info(f"Current month {months_to_try[0]} had no disclosures; falling back to {fallback_month}...")
            for raw_row in client.fetch_month(fallback_month):
                parsed = AmfiTerClient.parse_row(raw_row)
                if parsed:
                    parsed_rows.append(parsed)
            if parsed_rows:
                months_fetched.append(fallback_month)

    if probes:
        _record_ter_probe(probes)

    shortfalls = client.month_shortfalls(TER_INCOMPLETE_FRACTION)
    if not parsed_rows:
        detail = "; ".join(s["text"] for s in shortfalls)
        return False, ("AMFI TER portal returned no usable data"
                       + (f": {detail}." if detail else " (fetch failed, or empty response)."))

    # 2. Group by underlying scheme: use NSDL code when present, or normalized scheme name
    # when missing (June 2018 - Oct 2024 historical disclosures lacked NSDL codes).
    by_scheme_key: Dict[str, List[Dict[str, Any]]] = {}
    for row in parsed_rows:
        nsdl = (row.get("nsdl_scheme_code") or "").strip()
        if nsdl:
            key = f"NSDL:{nsdl}"
        else:
            norm_name = costs_data.normalize_scheme_name(row["scheme_name"])
            key = f"NAME:{norm_name}"
        by_scheme_key.setdefault(key, []).append(row)

    # A code is filed under the name it carries on its latest day. A fund renamed during the
    # month carries both, and which row happened to come first used to decide: the export,
    # sorted by name, always put the old name first, so three Zerodha funds renamed on
    # 5 Nov 2026 ("Zerodha BSE SENSEX Index Fund" -> "Zerodha CASE BSE SENSEX Index Fund")
    # stopped matching our schemes, which carry the new name; on the JSON pages it depended
    # on which page finished first.
    key_name = {key: max(rows, key=lambda r: (r["ter_date"], r["scheme_name"]))["scheme_name"]
                for key, rows in by_scheme_key.items()}
    name_to_keys: Dict[str, List[str]] = {}
    for key in sorted(by_scheme_key):
        name = costs_data.normalize_scheme_name(key_name[key])
        if name:
            name_to_keys.setdefault(name, []).append(key)
    complete_fetch = not client.failed_pages

    # Accept unambiguous names, as well as names where multiple option codes (e.g. Growth & IDCW)
    # report identical/consistent TER disclosures, or historical transitions from name to NSDL code.
    unambiguous_names = set()
    for name, keys in name_to_keys.items():
        if len(keys) == 1:
            unambiguous_names.add(name)
        else:
            # Check for conflict across keys on any shared/overlapping dates
            date_to_ters: Dict[datetime.date, Tuple[float, float]] = {}
            is_consistent = True
            for k in keys:
                for r in by_scheme_key[k]:
                    dt = r["ter_date"]
                    cur_ters = (r.get("d_ter", 0.0), r.get("r_ter", 0.0))
                    if dt in date_to_ters:
                        prev_ters = date_to_ters[dt]
                        if abs(prev_ters[0] - cur_ters[0]) > 0.005 or abs(prev_ters[1] - cur_ters[1]) > 0.005:
                            is_consistent = False
                            break
                    else:
                        date_to_ters[dt] = cur_ters
                if not is_consistent:
                    break
            if is_consistent:
                unambiguous_names.add(name)

    # 3. Match against our own scheme universe by the same normalized name.
    identity = db.get_scheme_identity_map()
    if identity.empty:
        return False, "No local schemes to match against."
    identity = identity.copy()
    identity["_norm"] = identity["scheme_name"].apply(costs_data.normalize_scheme_name)
    our_groups = {name: sub for name, sub in identity.groupby("_norm")}

    history_rows: List[Dict[str, Any]] = []
    latest_by_scheme: Dict[int, Dict[str, Any]] = {}
    matched_scheme_codes = set()
    skipped_names: List[str] = []
    date_rows_for: Dict[Tuple[str, ...], List[Dict[str, Any]]] = {}
    # ETFs AMFI discloses under one plan only: evidence that their plan label is the single-
    # plan convention, recorded on the scheme after the write (see _stamp_single_plan).
    single_plan_codes: set = set()

    for name in sorted(name_to_keys):
        our_matches = our_groups.get(name)
        if our_matches is None or our_matches.empty:
            continue
        keys = name_to_keys[name]
        assignment = _ter_keys_for_our_schemes(our_matches, keys, key_name)
        if assignment is None:
            # The normalized name hides a real difference (it strips "Growth"/"IDCW"), and
            # our schemes cannot each be tied to one of AMFI's codes by full name. The codes
            # are merged only when their figures agree -- and that can only be judged on a
            # complete fetch. On 2026-11-21 a fetch missing pages hid that SBI's Growth and
            # IDCW liquid ETFs (0.29% and 0.36%) disagree, and both schemes got a mix.
            if name not in unambiguous_names or not complete_fetch:
                skipped_names.append(name)
                continue
            assignment = {int(r["scheme_code"]): keys for _, r in our_matches.iterrows()}
        plans_we_hold = {_ter_prefix_for(r) for _, r in our_matches.iterrows()}

        for _, our_row in our_matches.iterrows():
            scheme_code = int(our_row["scheme_code"])
            own_keys = tuple(assignment[scheme_code])
            if own_keys not in date_rows_for:
                merged_by_date = {}
                for key in own_keys:  # sorted, so agreeing codes merge the same way every run
                    for dr in by_scheme_key[key]:
                        merged_by_date[dr["ter_date"]] = dr
                date_rows_for[own_keys] = sorted(merged_by_date.values(), key=lambda r: r["ter_date"])
            date_rows = date_rows_for[own_keys]

            only_plan = _only_plan_published(date_rows) if _is_etf(our_row["scheme_name"]) else None
            if only_plan is not None:
                single_plan_codes.add(scheme_code)
            prefix = _ter_prefix_for(our_row)
            if prefix is None:
                # No plan stated for the scheme. Which column applies is still not a guess for an
                # ETF -- one unit class, no Direct/Regular -- when AMFI fills only one set, on every
                # day: Groww Nifty Cements ETF, unlabelled, was left at the 0.0% an old version
                # stored, and shown as its official TER, while AMFI published 0.89% (Nov 2026) in
                # its Direct columns. ETFs only: a new fund house publishes zeros for a plan that
                # has not started yet (JioBlackRock's Regular plans, for months), and an unlabelled
                # plan of such a fund would be handed the other plan's figure.
                prefix = only_plan
                if prefix is None:
                    continue  # Not an ETF, or both sets filled: never guess which one applies.
            matched_scheme_codes.add(scheme_code)
            for dr in date_rows:
                p = _ter_columns_for(dr, prefix, plans_we_hold)
                history_rows.append({
                    "scheme_code": scheme_code,
                    "ter_date": dr["ter_date"],
                    "base_expense_ratio_pct": dr[f"{p}ber"],
                    "brokerage_cost_pct": dr[f"{p}brokerage"],
                    "transaction_cost_pct": dr[f"{p}transaction"],
                    "statutory_levies_pct": dr[f"{p}statutory"],
                    "total_ter_pct": dr[f"{p}ter"],
                    "source_url": TER_PORTAL_PAGE_URL,
                })

            latest = date_rows[-1]
            lp = _ter_columns_for(latest, prefix, plans_we_hold)
            existing = latest_by_scheme.get(scheme_code)
            if existing is None or latest["ter_date"] >= existing["ter_date"]:
                latest_by_scheme[scheme_code] = {
                    "scheme_code": scheme_code,
                    "ter_date": latest["ter_date"],
                    "base_expense_ratio_pct": latest[f"{lp}ber"],
                    "brokerage_cost_pct": latest[f"{lp}brokerage"],
                    "transaction_cost_pct": latest[f"{lp}transaction"],
                    "statutory_levies_pct": latest[f"{lp}statutory"],
                    "total_ter_pct": latest[f"{lp}ter"],
                    "source_url": TER_PORTAL_PAGE_URL,
                    "ter_source": "AMFI Total Expense Ratio Disclosure (Regulation 66, auto-synced)",
                }

    if skipped_names:
        logger.info(f"AMFI TER sync: skipping {len(skipped_names)} of our scheme name(s) AMFI publishes under "
                    f"more than one code with conflicting figures"
                    + ("" if complete_fetch else ", or that cannot be checked on an incomplete fetch")
                    + f": {', '.join(skipped_names[:5])}{' ...' if len(skipped_names) > 5 else ''}")

    if not history_rows:
        return False, "AMFI TER portal data fetched, but no schemes matched unambiguously by name."

    df_history = pd.DataFrame(history_rows).drop_duplicates(subset=["scheme_code", "ter_date"])
    # A month fetched without losing a single page is the portal's complete word on those
    # days, so it may replace what is stored rather than merge into it: that is what lets a
    # deliberate re-fetch remove a day that should never have been there. When pages did drop,
    # the merge is what keeps the days they failed to re-deliver. Replacing is held off for
    # now (TER_AUTHORITATIVE_WRITES), and the write guard checks every write either way.
    sources = {m: client.month_source.get(m, "pages") for m in dict.fromkeys(list(months_to_try) + months_fetched)}
    write_label = (f"TER sync ({trigger}): "
                   + ", ".join(f"{m} via {sources.get(m, 'pages')}" for m in months_fetched))
    if stats is not None:
        stats["fetch_sources"] = sources
        stats["pages_failed"] = len(client.failed_pages)
        stats["pages_total"] = client.total_pages
    try:
        write = db.write_ter_history(df_history, authoritative=complete_fetch and TER_AUTHORITATIVE_WRITES,
                                     label=write_label)
    except db.TerWriteRefused as refused:
        msg = (f"AMFI TER data for {', '.join(months_fetched)} was fetched but not stored: the write was "
               f"{refused.report['reason']}")
        logger.error(f"AMFI TER sync: {msg}")
        if stats is not None:
            stats["rows_written"] = 0
            stats["write_mode"] = "refused"
        return False, msg
    n_history = write["rows_written"]

    df_latest = pd.DataFrame(latest_by_scheme.values())
    result = db.apply_latest_official_ter(df_latest, write_id=write["write_id"])
    single_plan_stamped = _stamp_single_plan(single_plan_codes)

    if stats is not None:
        stats["rows_written"] = n_history
        stats["schemes_matched"] = len(matched_scheme_codes)
        stats["schemes_current_ter_updated"] = result["updated"]
        stats["months_fetched"] = list(months_fetched)
        stats["write_id"] = write["write_id"]
        stats["write_mode"] = write["applied_mode"]

    how = "; ".join(
        f"{m} as one verified download" + (f" ({client.export_notes[m]})" if m in client.export_notes else "")
        if sources.get(m) == "export" else
        f"{m} page by page" + (f" (whole-month download not used: {client.export_rejections[m]})"
                               if m in client.export_rejections else "")
        for m in months_fetched)
    msg = (
        f"Matched {len(matched_scheme_codes):,} schemes across {len(months_fetched)} month(s) "
        f"({', '.join(months_fetched)}); stored {n_history:,} dated TER records; "
        f"refreshed current TER for {result['updated']:,} schemes. Fetched {how}. "
        f"Write #{write['write_id']}: {write['changed_days']:,} stored day(s) corrected, "
        f"{write['added_days']:,} added, {write['removed_days']:,} removed."
    )
    if write.get("reason"):
        msg += f" Note: {write['reason']}"
    # A page the portal rate-limited away is missing data, not a clean fetch. Reporting
    # success regardless is how a third of 09-2026 went missing on 2026-09-23 while the
    # health card stayed green. A few dropped pages are noted; a materially incomplete
    # month -- judged month by month -- is reported as a failure so it is fetched again.
    if shortfalls:
        msg += " Incomplete: " + "; ".join(s["text"] for s in shortfalls) + "."
        if any(s["blocking"] for s in shortfalls):
            logger.warning(f"AMFI TER sync incomplete: {msg}")
            return False, msg
    logger.info(f"AMFI TER sync: {msg}")
    return True, msg


# --- NAV RESTATEMENT ------------------------------------------------------------------
#
# The daily file only ever carries today, so a NAV AMFI later corrects would otherwise
# stay wrong forever once stored. This re-reads a trailing window and reconciles it.
#
# The hazard it is built around: until 2026-11-24 nav_history was split-normalised IN
# PLACE, and until a fund is restored from AMFI (app/sync/nav_restore.py) every NAV before
# its split sits on the new basis, legitimately a clean factor off AMFI's raw figure.
# Writing AMFI's raw value back over some such rows and not others plants an artificial
# "split" at the edge, which the split detector would record and nav_adjusted would apply
# to everything before it. Hence: only small differences are ever written; large ones are
# only reported. The restore is the one path that writes them, a whole fund at a time.

NAV_RESTATEMENT_WINDOW_DAYS = 30
#: One day of every scheme type is ~1-1.5 MB and arrives in a few seconds; past this it is
#: trickling, and is better retried in the second pass than waited on.
NAV_RESTATEMENT_PART_DEADLINE_SECONDS = 90.0
#: Pause before the failed days get their second try. The portal's form page and its cut-off
#: bodies came back on an immediate retry; they are transient over tens of seconds.
NAV_RESTATEMENT_RETRY_COOLDOWN_SECONDS = 20.0
#: A genuine restatement is a small correction. Anything larger is either a split-scaled
#: row (which must not be touched) or something a person should look at.
NAV_RESTATEMENT_TOLERANCE = 0.02
#: How close stored/AMFI must be to a clean factor to be explained as split scaling. Far
#: tighter than the normaliser's 5%: that one measures across a trading day (a real price
#: move rides on top of the ratio), this one compares the same day's NAV with itself.
NAV_RESTATEMENT_SPLIT_TOLERANCE = 0.005
_RESTATEMENT_SPLIT_FACTORS = sorted({float(f) for f in (2, 3, 4, 5, 10, 20, 100)}
                                    | {1.0 / f for f in (2, 3, 4, 5, 10, 20, 100)})
#: The same hazard, for the merges that write AMFI's *history* report in bulk (a backfill
#: chunk, the catch-up's missed days). They used to overwrite every stored NAV that
#: differed, so re-running a backfill put raw pre-split figures back over normalised ones:
#: every 10-chunk summary rebuild then published the -90% split cliffs again until the
#: run's closing normalisation, which itself erased a real day's return where the
#: re-downloaded range met older history. Now a stored NAV is corrected only by a
#: restatement-sized amount; a larger difference is left alone (within its 30-day window,
#: restate_recent_navs counts and samples such differences for a person to look at).
HISTORICAL_NAV_UPDATE_WHERE = (
    "nav_history.nav IS DISTINCT FROM excluded.nav AND (nav_history.nav IS NULL OR "
    f"abs(nav_history.nav - excluded.nav) <= {NAV_RESTATEMENT_TOLERANCE} * abs(excluded.nav))"
)
#: A day-on-day NAV ratio beyond this factor either way is a split boundary or a bad
#: figure, never a market move. Looser than the normaliser's 5% band around clean factors
#: on purpose: a missing day next to a volatile one can land outside that band and would
#: then plant a cliff the normaliser never sees.
HISTORICAL_GAP_JUMP = 1.5
#: Which incoming history rows reach nav_history at all. A day already stored goes on to
#: the update rule above. A missing day is refused only when its raw figure sits more than
#: HISTORICAL_GAP_JUMP away from the stored NAV on *both* sides -- the shape of a gap inside
#: a normalised (pre-split) stretch, where inserting it would make the normaliser rescale
#: all earlier history by the product of two artificial "splits". A jump on one side only is
#: let through, because from the stored neighbour alone it cannot be told apart from a real
#: split at the edge of what is stored -- the case a backfill walking back past a split
#: produces on an empty table, where refusing it would drop the whole pre-split history.
#: Known cost: extending history *earlier* than a split fund's oldest stored (normalised)
#: day plants one boundary the normaliser then adjusts, flattening that one day's return.
#: Nested CASEs, not AND/OR, because PostgreSQL does not promise to evaluate those left to
#: right, and every arm skipped is an index probe saved on a million-row chunk.
HISTORICAL_NAV_SOURCE_WHERE = f"""CASE
    WHEN EXISTS (SELECT 1 FROM nav_history h WHERE h.scheme_code = incoming.scheme_code
                 AND h.nav_date = incoming.nav_date AND h.nav IS NOT NULL) THEN true
    WHEN incoming.nav IS NULL OR incoming.nav <= 0 THEN true
    WHEN COALESCE((SELECT abs(ln(incoming.nav / h.nav)) FROM nav_history h
                   WHERE h.scheme_code = incoming.scheme_code AND h.nav_date < incoming.nav_date
                     AND h.nav > 0
                   ORDER BY h.nav_date DESC LIMIT 1) > {math.log(HISTORICAL_GAP_JUMP)!r}, false)
        THEN NOT COALESCE((SELECT abs(ln(h.nav / incoming.nav)) FROM nav_history h
                           WHERE h.scheme_code = incoming.scheme_code AND h.nav_date > incoming.nav_date
                             AND h.nav > 0
                           ORDER BY h.nav_date ASC LIMIT 1) > {math.log(HISTORICAL_GAP_JUMP)!r}, false)
    ELSE true
END"""
#: Read by the data audit -- keep the payload shape stable.
NAV_RESTATEMENT_META_KEY = "nav_restatement_last"
_RESTATEMENT_SUSPECT_SAMPLE = 50


def _classify_restatement(stored: float, amfi: float) -> str:
    """'same', 'restate', 'split_scaled' or 'suspect' for one stored NAV against AMFI's
    figure for the same scheme and day. Relative difference is measured against AMFI's
    value, since that is the reference being reconciled to."""
    diff = abs(stored - amfi) / amfi
    if diff <= 1e-9:
        return "same"
    if diff <= NAV_RESTATEMENT_TOLERANCE:
        return "restate"
    ratio = stored / amfi
    if any(abs(ratio - f) / f <= NAV_RESTATEMENT_SPLIT_TOLERANCE for f in _RESTATEMENT_SPLIT_FACTORS):
        return "split_scaled"
    return "suspect"


def _gap_fill_is_safe(value: float, prev_nav: Optional[float], next_nav: Optional[float]) -> bool:
    """Whether inserting AMFI's raw `value` between its stored neighbours would leave a
    ratio the split normaliser acts on.

    A missing day inside an already-normalised stretch (the pre-split side of a split the
    window straddles) is on the raw basis while its neighbours are not; inserting it would
    create two artificial "splits" whose product is not exactly 1, and the normaliser would
    rescale all earlier history by it. Tested with the normaliser's own predicate, so the
    answer is exactly "would it react". A refused day is not lost: once history is
    consistent around it, a later run fills it."""
    if prev_nav and prev_nav > 0 and db._is_clean_split_ratio(value / prev_nav):
        return False
    if next_nav and next_nav > 0 and db._is_clean_split_ratio(next_nav / value):
        return False
    return True


def restate_recent_navs(dry_run: bool = False, window_days: int = NAV_RESTATEMENT_WINDOW_DAYS,
                        today: Optional[datetime.date] = None) -> Dict[str, Any]:
    """Re-downloads the trailing `window_days` of AMFI's NAV history and reconciles it
    with what is stored: small differences are corrected, missing days are filled, and
    large differences are counted and sampled but never written (see the section note).

    `dry_run=True` computes the same counts and writes nothing -- not even the summary in
    sync_meta, which the data audit reads as the record of the last real run."""
    to_date = today or _now_ist().date()
    from_date = to_date - datetime.timedelta(days=window_days)
    empty = {"checked": 0, "restated": 0, "gap_filled": 0, "gap_skipped": 0,
             "split_scaled": 0, "suspect_count": 0}

    client = AmfiClient()
    amfi: Dict[Tuple[int, datetime.date], float] = {}
    # One request per day, every scheme type at once -- the way NAV history is fetched
    # everywhere (app/sync/nav_history.py): the smallest report AMFI serves, so the least
    # likely to be refused. (Until 2026-11-23: a week per scheme type.) A day that fails waits
    # for a second pass after a cool-down; AMFI's "No data found" (a day nobody published)
    # simply adds nothing.
    days = [from_date + datetime.timedelta(days=i) for i in range((to_date - from_date).days + 1)]

    def fetch(day: datetime.date) -> bool:
        raw_text = client.download_history_day(day, NAV_RESTATEMENT_PART_DEADLINE_SECONDS)
        if raw_text is None:
            return False
        for _meta, rec in client.parse_amfi_nav_lines(raw_text):
            if rec["nav_date"] == day and rec["nav"] > 0:
                amfi[(rec["scheme_code"], rec["nav_date"])] = rec["nav"]
        return True

    failed_days = [d for d in days if not fetch(d)]
    if failed_days:
        logger.info(f"NAV restatement: retrying {len(failed_days)} day(s) after a "
                    f"{NAV_RESTATEMENT_RETRY_COOLDOWN_SECONDS:g}s cool-down.")
        time.sleep(NAV_RESTATEMENT_RETRY_COOLDOWN_SECONDS)
        failed_days = [d for d in failed_days if not fetch(d)]
    failed_ranges = [d.isoformat() for d in failed_days]

    # A sub-range that failed is simply not compared: every verdict below is about a row
    # AMFI did send, so a partial download under-reports but can never mis-correct.
    if failed_ranges and not amfi:
        return {"ok": False, "dry_run": dry_run, "window_days": window_days,
                "reason": "AMFI did not return a usable NAV history report for the window.",
                "failed_ranges": failed_ranges, **empty}

    con = db.get_connection()
    try:
        # A NULL NAV is left out, so the day reads as missing and goes through the gap
        # path (with its split guard) rather than being compared as a number.
        stored = {(int(c), d): float(n) for c, d, n in con.execute(
            "SELECT scheme_code, nav_date, nav FROM nav_history"
            " WHERE nav_date BETWEEN %s AND %s AND nav IS NOT NULL",
            (from_date, to_date),
        ).fetchall()}
        known_schemes = {int(r[0]) for r in con.execute("SELECT scheme_code FROM schemes").fetchall()}
    finally:
        con.close()

    counts = dict(empty)
    writes: List[tuple] = []
    suspects: List[dict] = []
    gaps: List[Tuple[int, datetime.date, float]] = []
    for (code, nav_date), amfi_nav in amfi.items():
        have = stored.get((code, nav_date))
        if have is None:
            # A scheme the schemes table has never seen is the daily sync's to introduce,
            # with its metadata; filling NAVs for it here would leave orphan history.
            if code in known_schemes:
                gaps.append((code, nav_date, amfi_nav))
            continue
        counts["checked"] += 1
        verdict = "suspect" if have <= 0 else _classify_restatement(have, amfi_nav)
        if verdict == "restate":
            counts["restated"] += 1
            writes.append((code, nav_date, amfi_nav))
        elif verdict == "split_scaled":
            counts["split_scaled"] += 1
        elif verdict == "suspect":
            counts["suspect_count"] += 1
            suspects.append({"scheme_code": code, "nav_date": nav_date.isoformat(),
                             "stored": have, "amfi": amfi_nav, "ratio": round(have / amfi_nav, 6)})

    if gaps:
        con = db.get_connection()
        try:
            neighbours = con.execute(
                """SELECT g.code, g.d,
                          (SELECT n.nav FROM nav_history n WHERE n.scheme_code = g.code
                             AND n.nav_date < g.d AND n.nav IS NOT NULL
                           ORDER BY n.nav_date DESC LIMIT 1),
                          (SELECT n.nav FROM nav_history n WHERE n.scheme_code = g.code
                             AND n.nav_date > g.d AND n.nav IS NOT NULL
                           ORDER BY n.nav_date ASC LIMIT 1)
                   FROM unnest(%s::bigint[], %s::date[]) AS g(code, d)""",
                ([g[0] for g in gaps], [g[1] for g in gaps]),
            ).fetchall()
        finally:
            con.close()
        around = {(int(c), d): (p, n) for c, d, p, n in neighbours}
        for code, nav_date, amfi_nav in gaps:
            prev_nav, next_nav = around.get((code, nav_date), (None, None))
            if _gap_fill_is_safe(amfi_nav, prev_nav, next_nav):
                counts["gap_filled"] += 1
                writes.append((code, nav_date, amfi_nav))
            else:
                counts["gap_skipped"] += 1

    if writes and not dry_run:
        with db.WRITE_LOCK:
            con = db.get_connection()
            try:
                bulk.upsert(
                    con,
                    table="nav_history",
                    columns=["scheme_code", "nav_date", "nav"],
                    conflict_columns=["scheme_code", "nav_date"],
                    rows=sorted(writes),
                    update={"nav": "excluded.nav"},
                    # Every verdict above was reached outside WRITE_LOCK. A backfill's split
                    # normalisation can rescale a scheme between that read and this write,
                    # and a plain overwrite would then put AMFI's raw figure over a rescaled
                    # row -- the corruption this whole section exists to prevent. The
                    # backfill's own rules re-check each row against what is stored now,
                    # under the lock: only a small correction or a gap with no cliff lands.
                    update_where=HISTORICAL_NAV_UPDATE_WHERE,
                    source_where=HISTORICAL_NAV_SOURCE_WHERE,
                    label="nav restatement",
                )
            finally:
                con.close()
        db.invalidate_database_stats_cache()

    # Worst first: the sample is for a person to act on, and the largest unexplained
    # differences are the ones most likely to be real corruption.
    suspects.sort(key=lambda s: -abs(math.log(s["ratio"])) if s["ratio"] > 0 else float("-inf"))
    ran_at = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    if not dry_run:
        db.set_sync_meta_value(NAV_RESTATEMENT_META_KEY, json.dumps({
            "ran_at": ran_at,
            "window_days": window_days,
            "checked": counts["checked"],
            "restated": counts["restated"],
            "gap_filled": counts["gap_filled"],
            "split_scaled": counts["split_scaled"],
            "suspect_count": counts["suspect_count"],
            "suspect": suspects[:_RESTATEMENT_SUSPECT_SAMPLE],
        }))

    logger.info(
        f"NAV restatement{' (dry run)' if dry_run else ''} {from_date}..{to_date}: "
        f"checked {counts['checked']:,}, restated {counts['restated']:,}, gap-filled "
        f"{counts['gap_filled']:,} (skipped {counts['gap_skipped']:,}), split-scaled "
        f"{counts['split_scaled']:,}, suspect {counts['suspect_count']:,}"
        + (f"; could not fetch {', '.join(failed_ranges)}." if failed_ranges else ".")
    )
    return {"ok": True, "dry_run": dry_run, "ran_at": ran_at, "window_days": window_days,
            "from_date": from_date.isoformat(), "to_date": to_date.isoformat(), **counts,
            "failed_ranges": failed_ranges, "suspect": suspects[:_RESTATEMENT_SUSPECT_SAMPLE]}


def _run_audit(trigger: str) -> Dict[str, Any]:
    """The data audit, as a step's result. Last in a job, so it judges the data every page is
    about to show rather than a half-written state; a failure is recorded, never raised -- a
    broken check must not make a successful sync read as failed."""
    try:
        from app import data_audit
        audit = data_audit.run_data_audit(trigger=trigger)
        return {"ok": True, "run_id": audit.get("run_id"), "summary": audit.get("summary")}
    except Exception as e:  # noqa: BLE001
        logger.exception("Post-sync data audit failed")
        return {"ok": False, "reason": str(e)}


def _fill_missing_days(step: Any, current_max: Optional[datetime.date],
                       expected: Optional[datetime.date]) -> Tuple[int, List[str]]:
    """Fills the days between the newest stored NAV and the expected one from AMFI's history
    API (the daily file carries one day only). Returns (NAV rows actually stored, the date
    ranges that could not be fetched).

    Starts at the newest stored day itself, not the day after: that day can be partial (a
    weekend day carries only the liquid funds' NAVs). A failed range has to be reported:
    once today's file lands, the newest stored date moves past the hole, nothing sees it as
    stale again, and only the 30-day re-check would ever come back for it."""
    if not current_max or not expected or (expected - current_max).days <= 1:
        return 0, []

    client = AmfiClient()
    written = 0
    failed: List[str] = []
    day = current_max
    # One day at a time, every scheme type at once, with the same checks as the NAV-history
    # backfill (fetch_day); the expected day itself comes from today's file, after this.
    while day < expected:
        step("Filling missing days", f"{day.isoformat()} (to {(expected - datetime.timedelta(days=1)).isoformat()})")
        try:
            fetched = fetch_day(client, day)
            stats: Dict[str, Any] = {}
            _, navs = ingest_history_report(fetched.text, label=f"missed day {day}", stats=stats,
                                            client=client, date_range=(day, day))
            changed = int(stats.get("nav_changed", 0))
            written += changed
            logger.info(f"Missed day {day}: {navs:,} NAVs read, {changed:,} new or corrected.")
        except DayFetchFailed as e:  # the daily sync below still runs; the day is reported
            logger.error(str(e))
            failed.append(day.isoformat())
        day += datetime.timedelta(days=1)
    return written, failed


#: How far back the nightly split scan looks: the restatement window (whose gap fills can
#: land a split-adjacent day 30 days back) with a margin. Scanning all history every night
#: is what kept hitting the statement timeout.
NAV_SPLIT_SCAN_DAYS = 60
#: A full-history scan still runs at least this often, so an event no window covers (a
#: night that failed, history loaded some other way) is never left unadjusted for long.
NAV_SPLIT_FULL_SCAN_EVERY_SECONDS = 7 * 86400
NAV_SPLIT_FULL_SCAN_META_KEY = "nav_split_full_scan_at"


def record_splits(since: Optional[datetime.date] = None, full: bool = False) -> Dict[str, Any]:
    """Split detection, scoped: all history when `full` or when the last full scan is over
    a week old, otherwise NAVs from the trailing NAV_SPLIT_SCAN_DAYS (or from `since`, if
    that is earlier -- a catch-up that filled older missed days passes it). Records events
    in nav_split_events (db.record_nav_split_events); never writes a NAV.

    `recent_ok` in the result says whether the recent window is scanned, which is what
    anything judging today's prices (the holdings alerts) needs; `ok` also covers the full
    scan. A read error on the schedule raises rather than reading as "never scanned" --
    which would start a 15-minute full scan on the strength of a failed query."""
    now = time.time()
    if not full:
        raw = db.get_sync_meta_values([NAV_SPLIT_FULL_SCAN_META_KEY], strict=True).get(NAV_SPLIT_FULL_SCAN_META_KEY)
        try:
            last_full = float(raw) if raw else None
        except ValueError:
            last_full = None
        full = last_full is None or now - last_full >= NAV_SPLIT_FULL_SCAN_EVERY_SECONDS
    window_start = _now_ist().date() - datetime.timedelta(days=NAV_SPLIT_SCAN_DAYS)
    scan_from = min(since, window_start) if since else window_start
    if full:
        try:
            found = db.record_nav_split_events()
        except Exception as e:  # noqa: BLE001 -- the window below must still be scanned
            # When the full scan fails, the recent window is still scanned, and with the meta
            # key unwritten the next night tries the full scan again.
            logger.exception("Full-history split scan failed; scanning the recent window instead")
            found = db.record_nav_split_events(since=scan_from)
            return {"ok": False, "recent_ok": True, **found, "scope": f"since {scan_from.isoformat()}",
                    "reason": f"Full-history scan failed ({e}); NAVs since {scan_from.isoformat()} "
                              f"were scanned instead: {found['applied']} split(s) recorded."}
        db.set_sync_meta_value(NAV_SPLIT_FULL_SCAN_META_KEY, str(now))
        return {"ok": True, "recent_ok": True, **found, "scope": "full history"}
    found = db.record_nav_split_events(since=scan_from)
    return {"ok": True, "recent_ok": True, **found, "scope": f"since {scan_from.isoformat()}"}


def sync_all(_trigger: str = "manual", progress: Optional[Any] = None,
             split_scan_since: Optional[datetime.date] = None, stored_before: bool = False) -> Dict[str, Any]:
    """NAVs, then a re-check of recent NAVs, then split normalisation, then plan/option
    resolution, then one summary rebuild and the audit. TER follows as its own job
    (run_full_refresh), so the new NAVs reach the pages without waiting on AMFI's TER portal.

    The order is a dependency chain, not a preference: the resolution needs today's NAVs to
    compare against AMFI's published Direct/Regular pair, and TER matching reads the plan to
    decide which of the two disclosed expense ratios belongs to a scheme. Running TER first
    (as the old separate 00:20 job effectively did) hands a Direct plan the Regular figure;
    running it after this chain keeps that order.

    Each source keeps its own health history -- they fail independently, and a TER outage
    must not read as "the data is stale", which is what a single merged verdict would imply.
    A resolution failure therefore never fails the NAV sync that already succeeded."""
    started = time.time()
    result: Dict[str, Any] = {"trigger": _trigger, "nav": None, "restatement": None, "splits": None,
                              "resolve": None, "index": None}
    say = progress if callable(progress) else (lambda _name, _detail="": None)

    say("Syncing today's NAVs")
    nav_ok, nav_msg = sync_daily_nav(_trigger=_trigger, refresh_summary=False)
    result["nav"] = {"ok": nav_ok, "message": nav_msg}

    if nav_ok:
        # Before the split normaliser, so any day this fills in is normalised along with
        # everything else in the same run rather than sitting unadjusted until tomorrow.
        # It never writes a split-sized difference itself (see restate_recent_navs), which
        # is what makes running the normaliser straight after it safe.
        say("Re-checking recent NAVs")
        try:
            restated = restate_recent_navs()
            result["restatement"] = {k: restated.get(k) for k in (
                "ok", "reason", "window_days", "checked", "restated", "gap_filled", "gap_skipped",
                "split_scaled", "suspect_count", "failed_ranges") if k in restated}
        except Exception as e:  # noqa: BLE001 -- a verification pass must not fail the sync
            logger.exception("NAV restatement failed")
            result["restatement"] = {"ok": False, "reason": str(e)}

        # Before anything reads those NAVs. A fund that redenominates its units (a Rs 1000
        # liquid fund rebasing to Rs 100, an ETF splitting 10:1) leaves a raw ratio that every
        # return spanning the date would read as a ~-90% collapse -- DSP Gold ETF's 10:1 split
        # on 2026-08-28 was published across the app as the market's worst performer at
        # -90.6%. The split is recorded and nav_adjusted applies it; the NAVs stay AMFI's.
        say("Recording unit splits")
        try:
            result["splits"] = record_splits(since=split_scan_since)
        except Exception as e:  # noqa: BLE001 -- a repair pass must not fail the sync
            logger.exception("NAV split detection failed")
            result["splits"] = {"ok": False, "recent_ok": False, "reason": str(e), "applied": 0, "review": 0}

        say("Identifying Direct/Regular plans")
        try:
            result["resolve"] = resolve_plan_options()
        except Exception as e:  # noqa: BLE001 -- an enrichment must never fail the sync
            logger.exception("Plan/option resolution failed")
            result["resolve"] = {"ok": False, "reason": str(e), "resolved": 0, "plan_changed": 0, "option_changed": 0}
    else:
        result["restatement"] = {"ok": False, "reason": "Skipped: NAV sync failed."}
        # Recorded rather than left out, so the page shows the step as skipped instead of
        # dropping it from the list.
        result["splits"] = {"ok": False, "recent_ok": False, "reason": "Skipped: NAV sync failed.", "applied": 0, "review": 0}
        result["resolve"] = {"ok": False, "reason": "Skipped: NAV sync failed, so there is nothing new to match against.",
                             "resolved": 0, "plan_changed": 0, "option_changed": 0}

    rebuilt = False
    # `stored_before`: the caller stored NAVs ahead of this chain (a catch-up's missed days),
    # which the pages must see even when today's file then fails.
    if nav_ok or stored_before:
        say("Rebuilding the performance table")
        # One rebuild, after every writer above, so the pages (which all read summary_table)
        # show the new NAVs and the corrected plans at the same moment.
        # Guarded: an exception here used to replace the whole step-by-step record with one
        # error line and mark the run failed, so the chain ran again three hours later although
        # every step had landed.
        try:
            db.refresh_summary_table()
            rebuilt = True
        except Exception as e:  # noqa: BLE001
            logger.exception("Summary rebuild after the full refresh failed")
            result["rebuild"] = {"ok": False, "reason": str(e)}
    else:
        # Nothing wrote: the NAV download failed and every step after it was skipped.
        # Rebuilding anyway cost six minutes of an unchanged table and index (2026-12-05 03:31,
        # AMFI unreachable just after a wake); the next run that lands NAVs rebuilds both.
        result["rebuild"] = {"ok": False, "reason": "Skipped: NAV sync failed, so nothing changed."}
    if rebuilt:
        say("Rebuilding the asset-class index")
        # All history, every night (about 3 minutes): anything a day's window would not reach --
        # a split decided by hand, a relabelled category, history a backfill wrote -- is in the
        # index by the next morning. The daytime NAV syncs rebuild only their own window.
        result["index"] = refresh_asset_class_index()
    if nav_ok and rebuilt and (result["splits"] or {}).get("recent_ok"):
        # After the rebuild and the split normalisation, so the owner's alerts judge the
        # prices every page is about to show (see sync_daily_nav). Not when the recent
        # window's split repair failed: an unadjusted split reads as a -90% fall, and the
        # monthly dedupe would keep that alert on screen.
        _evaluate_holdings_alerts()

    # The upserts above only ever say "stored what AMFI sent"; this is the step that asks
    # whether what is stored now contradicts itself. The TER job that follows audits again
    # once its figures are in.
    say("Auditing the stored data")
    result["audit"] = _run_audit(_trigger)

    result["elapsed_seconds"] = round(time.time() - started, 1)
    result["ok"] = nav_ok
    logger.info(f"Full refresh ({_trigger}) finished in {result['elapsed_seconds']}s: "
                f"NAV {'ok' if nav_ok else 'FAILED'}.")
    return result


def verify_sync() -> Dict[str, Any]:
    """Post-sync reconciliation: what the database actually holds, and which of those
    numbers deserve attention. Checks are stated as findings rather than a single score --
    "13,905 schemes have no plan" and "NAVs are 1 day behind" are different problems."""
    con = db.get_connection()
    try:
        nav = con.execute(
            "SELECT count(*), count(DISTINCT scheme_code), min(nav_date), max(nav_date) FROM nav_history"
        ).fetchone()
        schemes_total = con.execute("SELECT count(*) FROM schemes").fetchone()[0]
        unknown_plan, unknown_option = con.execute(
            """SELECT count(*) FILTER (WHERE plan_type IS NULL OR plan_type = ''),
                      count(*) FILTER (WHERE option_type IS NULL OR option_type IN ('', 'Other'))
               FROM schemes WHERE scheme_code IN (SELECT scheme_code FROM summary_table WHERE is_active)"""
        ).fetchone()
        active = con.execute("SELECT count(*) FROM summary_table WHERE is_active").fetchone()[0]
        ter_official = con.execute("SELECT count(*) FROM schemes WHERE ter_status = 'official'").fetchone()[0]
        # A scheme AMFI still publishes daily but whose own last NAV trails the file's
        # newest date is the shape a half-finished ingest leaves behind.
        stale = con.execute(
            """SELECT count(*) FROM (
                   SELECT scheme_code, max(nav_date) d FROM nav_history GROUP BY scheme_code
               ) x WHERE x.d < (SELECT max(nav_date) - 7 FROM nav_history)"""
        ).fetchone()[0]
    finally:
        con.close()

    nav_rows, nav_schemes, nav_min, nav_max = nav
    _, _, expected = staleness.is_database_stale()
    lag_days = (expected - nav_max).days if (expected and nav_max) else None

    findings: List[Dict[str, str]] = []
    if lag_days and lag_days > 1:
        findings.append({"level": "warning", "text": f"Newest NAV is {nav_max}, {lag_days} days behind the expected {expected}."})
    if unknown_plan:
        findings.append({"level": "info", "text": f"{unknown_plan:,} of {active:,} active schemes have no plan AMFI could confirm."})
    if unknown_option:
        findings.append({"level": "info", "text": f"{unknown_option:,} of {active:,} active schemes have no confirmed option."})
    if active and ter_official / max(active, 1) < 0.5:
        findings.append({"level": "info", "text": f"Official TER covers {ter_official:,} schemes, under half the active universe."})
    if stale:
        findings.append({"level": "info", "text": f"{stale:,} schemes have published nothing for over a week (merged, wound up, or renamed)."})

    return {
        "checked_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "nav": {"rows": int(nav_rows), "schemes": int(nav_schemes),
                "first_date": nav_min.isoformat() if nav_min else None,
                "last_date": nav_max.isoformat() if nav_max else None,
                "expected_date": expected.isoformat() if expected else None, "lag_days": lag_days},
        "schemes": {"total": int(schemes_total), "active": int(active),
                    "unknown_plan": int(unknown_plan), "unknown_option": int(unknown_option),
                    "ter_official": int(ter_official)},
        "findings": findings,
    }


# --- PLAN / OPTION RESOLUTION -------------------------------------------------------
#
# AMFI's NAV file leaves Plan and Option blank for ~40% of its rows. The parser no longer
# guesses (see amfi_client.parse_amfi_nav_lines); this settles those rows from AMFI's own
# fund-performance feed, which publishes each fund's Direct and Regular NAV side by side.
# If our scheme's NAV on that date equals the fund's Direct NAV, the scheme IS the Direct
# plan -- arithmetic, not inference.


def _plan_from_navs(nav: float, direct: Optional[float], regular: Optional[float]) -> Optional[str]:
    """Which plan a NAV identifies, or None when it identifies neither or both.

    Both: a fund whose two plans still report the same NAV (seen right after launch,
    before the expense difference has had time to separate them) proves nothing."""
    if direct is not None and regular is not None and round(direct, 4) == round(regular, 4):
        return None
    if direct is not None and round(nav, 4) == round(direct, 4):
        return "Direct"
    if regular is not None and round(nav, 4) == round(regular, 4):
        return "Regular"
    return None


_SNAPSHOT_RETURNS = {
    f"return_{span}_{leg}": f"return{feed}{leg_feed}"
    for span, feed in (("1y", "1Year"), ("3y", "3Year"), ("5y", "5Year"))
    for leg, leg_feed in (("direct", "Direct"), ("regular", "Regular"), ("benchmark", "Benchmark"))
}
_SNAPSHOT_COLUMNS = ["fund_name", "sub_category", "category_id", "fund_house", "scheme_codes", "aum_cr",
                     "benchmark", "riskometer", *_SNAPSHOT_RETURNS, "as_of"]


def _feed_number(raw: Any) -> Optional[float]:
    if raw in (None, "", "-"):
        return None
    try:
        v = float(str(raw).replace(",", ""))
    except ValueError:
        return None
    return v if v == v else None


def _brand_prefixes(fund_houses: List[str]) -> List[Tuple[str, str]]:
    """(lower-case brand, fund house), longest brand first: "ICICI Prudential Mutual Fund"
    brands its schemes "ICICI Prudential ...". Longest first so "Aditya Birla Sun Life"
    wins over a shorter brand that happens to be its prefix."""
    out = []
    first_words: Dict[str, set] = {}
    for house in set(fund_houses):
        brand = re.sub(r"\s+mutual fund\s*$", "", house.strip(), flags=re.I).strip()
        if brand:
            out.append((brand.lower(), house))
            first_words.setdefault(brand.split()[0].lower(), set()).add(house)
    # "Kotak Mahindra Mutual Fund" names its schemes just "Kotak ...": the brand's first word
    # also places a fund, but only where no other AMC shares that word.
    known = {b for b, _ in out}
    out += [(w, next(iter(h))) for w, h in first_words.items() if len(h) == 1 and w not in known]
    return sorted(out, key=lambda b: -len(b[0]))


def _house_by_brand(fund_name: str, brands: List[Tuple[str, str]]) -> Optional[str]:
    low = fund_name.lower()
    for brand, house in brands:
        if low == brand or low.startswith(brand + " "):
            return house
    return None


#: New fund offers price at these round numbers, so many new funds share them on one date:
#: an exact NAV match there identifies nothing.
_NFO_NAVS = (10.0, 100.0, 1000.0)


def _fund_name_by_nav(names_by_nav: Dict[Tuple[datetime.date, str, float], set], nav_date: datetime.date,
                      house: Optional[str], direct: Optional[float], regular: Optional[float]) -> Optional[str]:
    """Our fund-name key for a feed fund the NAME did not match, from its published NAVs: the
    one fund of the same house priced at exactly that NAV (4 dp) that day. None unless every
    published NAV points to the same single fund, and never on an NFO-price NAV."""
    if not house:
        return None
    found: set = set()
    for nav in (direct, regular):
        if nav is None:
            continue
        nav4 = round(float(nav), 4)
        if any(abs(nav4 - p) < 0.01 for p in _NFO_NAVS):
            return None
        keys = names_by_nav.get((nav_date, house, nav4), set())
        if len(keys) != 1:
            if keys:
                return None  # two of our funds share this NAV today: ambiguous
            continue
        found |= keys
    return next(iter(found)) if len(found) == 1 else None


def _fund_snapshot_row(fund: Dict[str, Any], nav_date: Optional[datetime.date], candidates: List[dict],
                       houses: Optional[Dict[str, int]], brands: Optional[List[Tuple[str, str]]] = None
                       ) -> Optional[Dict[str, Any]]:
    """One feed fund as an amfi_fund_snapshot row, or None if it cannot be keyed."""
    from app.amfi_perf_client import parse_nav_date

    name = (fund.get("schemeName") or "").strip()
    as_of = nav_date or parse_nav_date(fund.get("reportDate"))
    if not name or as_of is None:
        return None
    aum = _feed_number(fund.get("dailyAUM"))
    # The house most of the same-named schemes carry; a name shared across AMCs would be a
    # data error, and the majority is the least surprising answer to it. A fund whose feed
    # name no longer matches ours (renamed since: "ICICI Prudential Bluechip" is now "Large
    # Cap") is placed by its brand prefix instead, which every Indian scheme name carries.
    house = max(houses.items(), key=lambda kv: kv[1])[0] if houses else None
    if house is None and brands:
        house = _house_by_brand(name, brands)
    return {
        "fund_name": name,
        "sub_category": (fund.get("_sub_category") or "").strip(),
        "category_id": fund.get("_category_id"),
        "fund_house": house,
        "scheme_codes": sorted({c["scheme_code"] for c in candidates}),
        # AMFI reports AUM in Rs crore; a zero is a fund reporting nothing, not an empty fund.
        "aum_cr": aum if aum and aum > 0 else None,
        "benchmark": (fund.get("benchmark") or "").strip() or None,
        "riskometer": (fund.get("riskometerScheme") or "").strip() or None,
        **{col: _feed_number(fund.get(key)) for col, key in _SNAPSHOT_RETURNS.items()},
        "as_of": as_of,
    }


#: A new fund snapshot smaller than this share of the stored one is not written. The feed
#: lists ~2,000 open-ended funds and they come and go a few at a time; a picture 10% smaller
#: overnight is a fetch that lost part of the feed, and replacing the snapshot with it would
#: drop those funds' AUM and riskometer until the next good night.
FUND_SNAPSHOT_MIN_KEEP_FRACTION = 0.90
#: Below this many stored funds there is no "whole day" to compare against (a fresh
#: database, a test), and a fund leaving the feed is a large share of a handful.
FUND_SNAPSHOT_GUARD_MIN_STORED = 100


class SnapshotRefused(Exception):
    pass


def _write_fund_snapshot(rows: List[Dict[str, Any]]) -> int:
    """Replaces the snapshot with this fetch's picture in one transaction, so a reader never
    sees half of yesterday and half of today. SnapshotRefused, writing nothing, when the new
    picture is much smaller than the stored one (FUND_SNAPSHOT_MIN_KEEP_FRACTION)."""
    placeholders = ", ".join(["%s"] * len(_SNAPSHOT_COLUMNS))
    with db.WRITE_LOCK:
        con = db.get_connection()
        try:
            con.begin()
            try:
                stored = con.execute("SELECT count(*) FROM amfi_fund_snapshot").fetchone()[0] or 0
                if stored >= FUND_SNAPSHOT_GUARD_MIN_STORED and len(rows) < FUND_SNAPSHOT_MIN_KEEP_FRACTION * stored:
                    raise SnapshotRefused(
                        f"the new fund snapshot has {len(rows):,} funds against {stored:,} stored, "
                        f"too few to be a whole day, so the stored one was kept")
                con.execute("DELETE FROM amfi_fund_snapshot")
                con.executemany(
                    f"INSERT INTO amfi_fund_snapshot ({', '.join(_SNAPSHOT_COLUMNS)}) VALUES ({placeholders})",
                    [tuple(r[c] for c in _SNAPSHOT_COLUMNS) for r in rows],
                )
                con.commit()
            except Exception:
                con.rollback()
                raise
        finally:
            con.close()
    return len(rows)


#: plan_source values meaning AMFI's own NAV file said it: its Plan column, or the scheme
#: name. The NAV merge writes these back on every sync, so the resolution must not overwrite
#: them -- it fills in plans AMFI leaves blank, and it may still correct a legacy value of
#: unknown origin (plan_source NULL), which is where the old "Regular for every blank" guess lives.
AMFI_STATED_PLAN_SOURCES = ("amfi", "name")


def _snapshot_as_of() -> Optional[datetime.date]:
    """The date of the stored fund snapshot, or None when there is none (or it cannot be read:
    this only words a failure message, so it must not raise one of its own)."""
    try:
        con = db.get_connection()
        try:
            return con.execute("SELECT max(as_of) FROM amfi_fund_snapshot").fetchone()[0]
        finally:
            con.close()
    except Exception:  # noqa: BLE001
        return None


def resolve_plan_options(dry_run: bool = False) -> Dict[str, Any]:
    """Fills in plan (and, where unambiguous, option) for schemes AMFI's NAV file does not
    label. Returns a summary; writes only the schemes whose label actually changes.

    `dry_run=True` computes everything and writes nothing, so a correction set can be
    inspected before it lands -- this rewrites identity fields that the TER matcher and
    every fund label depend on."""
    from app.amfi_perf_client import AmfiPerfClient, IncompleteFeed, parse_nav_date, to_nav

    client = AmfiPerfClient()
    # Not the feed's own latest date as-is: over a weekend or holiday that date lists a
    # hundred funds, and the snapshot below is replaced whole.
    try:
        _report_date, funds = client.fetch_latest_full()
    except IncompleteFeed as e:
        # The portal failed (an outage, a 503), which is not the same as the feed having no
        # full day: say which, with the error, and that nothing stored was touched.
        kept = _snapshot_as_of()
        return {"ok": False,
                "reason": f"AMFI's fund-performance service did not answer in full: {e}. Nothing was "
                          f"changed; the stored plan labels"
                          + (f" and the {kept:%d %b %Y} fund snapshot" if kept else "") + " are kept.",
                "resolved": 0, "plan_changed": 0, "option_changed": 0}
    if not funds:
        return {"ok": False, "reason": "AMFI fund-performance feed has no full trading day in the last week.",
                "resolved": 0, "plan_changed": 0, "option_changed": 0}

    dates = {parse_nav_date(f.get("navDate")) for f in funds}
    dates.discard(None)
    if not dates:
        return {"ok": False, "reason": "Feed carried no usable NAV date.", "resolved": 0,
                "plan_changed": 0, "option_changed": 0}

    con = db.get_connection()
    try:
        rows = con.execute(
            """SELECT s.scheme_code, s.scheme_name, s.plan_type, s.option_type, n.nav_date, n.nav, s.fund_house,
                      s.plan_source, s.option_source
               FROM schemes s JOIN nav_history n ON n.scheme_code = s.scheme_code
               WHERE n.nav_date = ANY(%s)""",
            (sorted(dates),),
        ).fetchall()
        # For the fund snapshot: which AMC a feed fund belongs to (the feed does not say),
        # read off our schemes of the same name whatever date they last priced on.
        house_rows = con.execute(
            "SELECT scheme_name, fund_house FROM schemes WHERE fund_house IS NOT NULL AND fund_house <> ''"
        ).fetchall()
    finally:
        con.close()
    house_by_name: Dict[str, Dict[str, int]] = {}
    for name, house in house_rows:
        key = costs_data.normalize_scheme_name(name or "")
        if key:
            counts = house_by_name.setdefault(key, {})
            counts[house] = counts.get(house, 0) + 1
    brands = _brand_prefixes([h for _, h in house_rows])

    ours: Dict[str, List[dict]] = {}
    # (date, fund house, NAV to 4 dp) -> our fund-name keys priced exactly there that day.
    names_by_nav: Dict[Tuple[datetime.date, str, float], set] = {}
    for code, name, plan, option, nav_date, nav, house, plan_source, option_source in rows:
        key = costs_data.normalize_scheme_name(name or "")
        if key:
            ours.setdefault(key, []).append({
                "scheme_code": int(code), "plan": plan, "option": option, "plan_source": plan_source,
                "option_source": option_source, "nav_date": nav_date, "nav": round(float(nav), 4),
            })
            if house:
                names_by_nav.setdefault((nav_date, house, round(float(nav), 4)), set()).add(key)

    plan_updates: Dict[int, str] = {}
    # Schemes whose plan AMFI's NAV file states (its Plan column, or the scheme name) but
    # whose NAVs say otherwise. Left as stated and reported. Overwriting them is what made
    # "68 plan(s) corrected" a nightly figure: the 23:30 sync wrote AMFI's label back, the
    # 00:05 resolution overwrote it again, and every page flipped between the two.
    plan_conflicts: Dict[int, Dict[str, Any]] = {}
    option_updates: Dict[int, str] = {}
    # Labels the NAVs confirm as they stand, whose source nothing had recorded.
    plan_confirms: Dict[int, str] = {}
    option_confirms: Dict[int, str] = {}
    riskometer_updates: Dict[int, Tuple[str, datetime.date]] = {}
    snapshot: Dict[Tuple[str, str], Dict[str, Any]] = {}
    resolved = 0
    unmatched_funds = 0

    for fund in funds:
        nav_date = parse_nav_date(fund.get("navDate"))
        direct, regular = to_nav(fund.get("navDirect")), to_nav(fund.get("navRegular"))
        name_key = costs_data.normalize_scheme_name(fund.get("schemeName") or "")
        candidates = [c for c in ours.get(name_key, []) if c["nav_date"] == nav_date]
        if not candidates and nav_date is not None:
            # The name did not match (renamed since, or the feed spells it differently:
            # "ICICI Prudential Large Cap Fund" vs our "... Bluechip Fund"). The feed's own
            # Direct/Regular NAVs identify the fund instead, within the brand's fund house.
            matched_key = _fund_name_by_nav(names_by_nav, nav_date, _house_by_brand(fund.get("schemeName") or "", brands),
                                            direct, regular)
            if matched_key:
                name_key = matched_key
                candidates = [c for c in ours.get(name_key, []) if c["nav_date"] == nav_date]
        row = _fund_snapshot_row(fund, nav_date, candidates, house_by_name.get(name_key), brands)
        if row is not None:
            snapshot[(row["fund_name"], row["sub_category"])] = row
        if not candidates or nav_date is None:
            unmatched_funds += 1
            continue
        # How many of this fund's schemes share each NAV. A value carried by more than one
        # of them (a fund whose Growth and IDCW have not diverged yet) still identifies the
        # PLAN for all of them, but cannot single out which one is the Growth option.
        nav_counts: Dict[float, int] = {}
        for c in candidates:
            nav_counts[c["nav"]] = nav_counts.get(c["nav"], 0) + 1

        # The riskometer belongs to the FUND, not to a plan or option -- SEBI classifies the
        # portfolio, which every Direct/Regular and Growth/IDCW variant shares. So it goes on
        # every scheme matched by name and date, including ones whose plan the NAVs cannot
        # settle (the "both NAVs equal" case below still identifies the fund).
        level = (fund.get("riskometerScheme") or "").strip()
        if level:
            for c in candidates:
                riskometer_updates[c["scheme_code"]] = (level, nav_date)

        for c in candidates:
            plan = _plan_from_navs(c["nav"], direct, regular)
            if plan is None:
                continue
            resolved += 1
            if c["plan"] != plan:
                if c["plan_source"] in AMFI_STATED_PLAN_SOURCES:
                    plan_conflicts[c["scheme_code"]] = {"scheme_code": c["scheme_code"], "stated": c["plan"],
                                                        "stated_by": c["plan_source"], "navs_say": plan}
                else:
                    plan_updates[c["scheme_code"]] = plan
            elif c["plan_source"] is None:
                # The NAVs agree with a label nothing had recorded a source for. This used to
                # be written only when the label changed, so a confirmed plan still read as
                # "origin unknown" on Data Management (417 live plans on 2026-11-22).
                plan_confirms[c["scheme_code"]] = plan
            # Only ever fills an option in, never overwrites one AMFI stated: an IDCW
            # scheme priced identically to its Growth twin is exactly the case above.
            if not c["option"] or c["option"] == "Other":
                if nav_counts[c["nav"]] == 1:
                    option_updates[c["scheme_code"]] = "Growth"
            elif c["option"] == "Growth" and c["option_source"] is None and nav_counts[c["nav"]] == 1:
                # The same evidence that fills Growth in above, confirming one already there.
                option_confirms[c["scheme_code"]] = "Growth"

    if (plan_confirms or option_confirms) and not dry_run:
        with db.WRITE_LOCK:
            con = db.get_connection()
            try:
                # Conditional on the value and the missing source, so a label changed in the
                # meantime (by the 23:30 sync, say) is never stamped as confirmed.
                if plan_confirms:
                    con.executemany("UPDATE schemes SET plan_source = 'nav_match' WHERE scheme_code = %s"
                                    " AND plan_type = %s AND plan_source IS NULL",
                                    [(c, p) for c, p in plan_confirms.items()])
                if option_confirms:
                    con.executemany("UPDATE schemes SET option_source = 'nav_match' WHERE scheme_code = %s"
                                    " AND option_type = %s AND option_source IS NULL",
                                    [(c, o) for c, o in option_confirms.items()])
            finally:
                con.close()

    if (plan_updates or option_updates) and not dry_run:
        with db.WRITE_LOCK:
            con = db.get_connection()
            try:
                # The source is written in the same statement as the value, so the two can
                # never disagree about who set it.
                if plan_updates:
                    con.executemany("UPDATE schemes SET plan_type = %s, plan_source = 'nav_match'"
                                    " WHERE scheme_code = %s",
                                    [(p, c) for c, p in plan_updates.items()])
                if option_updates:
                    con.executemany("UPDATE schemes SET option_type = %s, option_source = 'nav_match'"
                                    " WHERE scheme_code = %s",
                                    [(o, c) for c, o in option_updates.items()])
            finally:
                con.close()

    riskometer_changed = 0
    if riskometer_updates and not dry_run:
        with db.WRITE_LOCK:
            con = db.get_connection()
            try:
                # riskometer_as_of moves every night the feed confirms a label: it is "last
                # confirmed", which is how Data Management's coverage card counts labels lagging
                # a week behind. So every matched row is written each night, in ONE statement
                # (it was ~8,500 single-row UPDATEs inside the write lock). riskometer_changed
                # counts labels that actually moved: it counted the date refresh too, so the
                # page reported ~8,500 "riskometers changed" a night when none had.
                codes = list(riskometer_updates)
                levels = [riskometer_updates[c][0] for c in codes]
                dates = [riskometer_updates[c][1] for c in codes]
                con.begin()
                riskometer_changed = con.execute(
                    """SELECT count(*) FROM schemes s
                       JOIN unnest(%s::bigint[], %s::text[]) AS u(code, level) ON s.scheme_code = u.code
                       WHERE s.riskometer IS DISTINCT FROM u.level""", (codes, levels)).fetchone()[0]
                con.execute(
                    """UPDATE schemes s SET riskometer = u.level, riskometer_as_of = u.as_of
                       FROM unnest(%s::bigint[], %s::text[], %s::date[]) AS u(code, level, as_of)
                       WHERE s.scheme_code = u.code
                         AND (s.riskometer IS DISTINCT FROM u.level OR s.riskometer_as_of IS DISTINCT FROM u.as_of)""",
                    (codes, levels, dates))
                con.commit()
            except Exception:
                con.rollback()
                raise
            finally:
                con.close()

    snapshot_written = 0
    snapshot_refused = None
    if snapshot and not dry_run:
        try:
            snapshot_written = _write_fund_snapshot(list(snapshot.values()))
        except SnapshotRefused as e:
            snapshot_refused = str(e)
            logger.warning(f"Fund snapshot not replaced: {e}")

    summary = {
        "ok": True,
        "dry_run": dry_run,
        "funds_in_feed": len(funds),
        "funds_not_matched": unmatched_funds,
        "snapshot_funds": len(snapshot),
        "snapshot_written": snapshot_written,
        "snapshot_refused": snapshot_refused,
        "snapshot_with_house": sum(1 for r in snapshot.values() if r["fund_house"]),
        "resolved": resolved,
        "plan_changed": len(plan_updates),
        "plan_conflicts": len(plan_conflicts),
        "sample_plan_conflicts": list(plan_conflicts.values())[:10],
        "option_changed": len(option_updates),
        "plan_confirmed": len(plan_confirms),
        "option_confirmed": len(option_confirms),
        "riskometer_found": len(riskometer_updates),
        "riskometer_changed": riskometer_changed,
        "report_dates": sorted(d.isoformat() for d in dates),
        # A sample rather than thousands of rows: enough to eyeball a correction set
        # without turning an API response into a data dump.
        "sample_plan_changes": [{"scheme_code": c, "plan_type": p} for c, p in list(plan_updates.items())[:10]],
    }
    logger.info(
        f"Plan/option resolution{' (dry run)' if dry_run else ''}: {resolved:,} schemes identified "
        f"from {len(funds):,} funds; {len(plan_updates):,} plan(s) and {len(option_updates):,} option(s) "
        f"{'would change' if dry_run else 'corrected'}"
        + (f"; {len(plan_conflicts):,} plan(s) AMFI states were left as stated though the NAVs disagree." if plan_conflicts else ".")
    )
    return summary


# --- NAV HISTORY REPORTS -----------------------------------------------------------------
#
# The NAV history since 2006 is fetched by Dagster, one day per partition
# (app/orchestration/nav_history.py, app/sync/nav_history.py); the catch-up fills missed days
# the same way. Both store what they fetch through ingest_history_report.

def backfill_plan_variants(days: List[datetime.date], deadline_seconds: float = 90.0) -> Dict[str, Any]:
    """Labels unclaimed, bonus and legacy plans (app/plan_variant.py) from the full names in
    AMFI's history report for `days`, filling only schemes with no variant yet. Nothing else
    is written: no NAV, no name.

    For the schemes the daily file had already renamed to their fund's base name before the
    variant was kept. The 06:00 NAV-history run labels every scheme alive on its day as it
    ingests it; this reaches the ones that closed since (one sampled day a month finds any
    plan that lived a month). A day AMFI does not answer is reported and skipped."""
    client = AmfiClient()
    found: Dict[int, str] = {}
    failed: List[str] = []
    for day in days:
        text = client.download_history_day(day, deadline_seconds)
        rows = 0
        for meta, _nav in client.parse_amfi_nav_lines(text or ""):
            rows += 1
            if meta.get("plan_variant"):
                found.setdefault(int(meta["scheme_code"]), meta["plan_variant"])
        if not rows:
            failed.append(day.isoformat())
    labelled = 0
    if found:
        codes, variants = zip(*found.items())
        with db.WRITE_LOCK, db.get_connection() as con:
            labelled = con.execute(
                """UPDATE schemes SET plan_variant = v.variant
                   FROM unnest(%s::bigint[], %s::text[]) AS v(code, variant)
                   WHERE schemes.scheme_code = v.code AND schemes.plan_variant IS NULL""",
                (list(codes), list(variants))).rowcount
    logger.info(f"Plan variants: {len(found):,} named across {len(days) - len(failed)} report(s), "
                f"{labelled:,} newly labelled; no report for {failed or 'none'}.")
    return {"named": len(found), "labelled": labelled, "days_without_report": failed}


def ingest_history_report(raw_text: str, label: str, should_stop: Optional[Any] = None,
                          stats: Optional[Dict[str, Any]] = None,
                          client: Optional["AmfiClient"] = None,
                          date_range: Optional[Tuple[datetime.date, datetime.date]] = None) -> Tuple[int, int]:
    """Parses one AMFI NAV-history report (any range, any scheme types) and merges it into
    schemes + nav_history under db.WRITE_LOCK, as history: raw figures never overwrite a
    split-normalised NAV, and a blank reinvestment ISIN clears nothing. Returns (schemes,
    NAV rows) submitted; `stats` gets `nav_changed`, the rows actually inserted or corrected.

    Shared by Dagster's NAV-history partitions and the catch-up's missed days, so both store
    a report exactly the same way. The caller has already checked it is a report.

    `date_range`, the range that was asked for: rows dated outside it are not stored (a
    report for other dates than asked would otherwise mark the asked range done with its own
    days missing), and are counted in stats["outside_range"]. stats also gets the first and
    last date and the number of distinct dates the report did carry, so a short report shows."""
    client = client or AmfiClient()
    # Step-by-step timing: kept from the investigation that found the quadratic staging
    # merge (see db/bulk.py). A chunk's date range hung twice with zero log output past
    # the download, and per-step timing is what localized it -- worth keeping permanently
    # so the next regression here is one log read away instead of another investigation.
    _t_parse_start = time.time()
    schemes_dict = {}
    nav_rows = []
    outside = 0
    for scheme_meta, nav_record in client.parse_amfi_nav_lines(raw_text):
        nav_date = nav_record["nav_date"]
        if date_range is not None and nav_date is not None and not (date_range[0] <= nav_date <= date_range[1]):
            outside += 1
            continue
        code = scheme_meta["scheme_code"]
        if code not in schemes_dict:
            schemes_dict[code] = scheme_meta
        nav_rows.append((nav_record["scheme_code"], nav_date, nav_record["nav"]))
    logger.info(f"{label}: line parsing done in {time.time() - _t_parse_start:.1f}s -- {len(schemes_dict):,} unique schemes, {len(nav_rows):,} NAV rows.")
    dates = {d for _, d, _ in nav_rows if d is not None}
    if stats is not None:
        stats.update(outside_range=outside, distinct_dates=len(dates),
                     first_date=min(dates).isoformat() if dates else None,
                     last_date=max(dates).isoformat() if dates else None)
    if outside:
        logger.warning(f"{label}: {outside:,} rows dated outside {date_range[0]}..{date_range[1]} were not stored.")

    # A *valid* report that happens to carry no rows (a range older than AMFI's own
    # history) is genuinely complete, so this returns rather than raising: the range is
    # recorded as done and never re-downloaded. Only an unusable response raises, earlier.
    if not nav_rows:
        logger.info(f"{label}: valid report, no NAV rows in range -- nothing to ingest.")
        if stats is not None:
            stats.setdefault("nav_changed", 0)
        return 0, 0

    _t_merge_start = time.time()
    with db.WRITE_LOCK:
        sch_cnt, nav_cnt = _merge_amfi_payload(
            schemes_dict, nav_rows,
            label=label,
            # Polled between committed batches: a stop request lands within one batch
            # instead of after the whole report, and every batch already committed stays.
            should_stop=should_stop,
            reinvestment_clears=False,
            historical=True,
            stats=stats,
        )
    logger.info(f"{label}: merged {nav_cnt:,} NAVs / {sch_cnt:,} schemes in {time.time() - _t_merge_start:.1f}s.")
    return sch_cnt, nav_cnt
