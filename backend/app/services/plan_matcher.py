"""Direct vs Regular Plan Matcher Service.

Pairs a Regular plan with the Direct plan of the same fund: same fund house (AMC),
category and option (Growth vs IDCW), and the same fund name once the plan and option
words are taken out. A Regular plan with no such Direct plan stays unpaired -- a wrong
twin puts another fund's expense ratio into fee drag and into the Holdings "Regular plans
cost more than Direct" insight, which is worse than saying nothing.

Until Nov 2026 a Regular plan was also paired with the only Direct plan in its (AMC,
category, option) group, or failing that with whichever Direct plan shared the most name
words. On live data that paired every HDFC and Edelweiss ETF (which have no Direct plan)
with one unrelated Direct ETF, and fixed-maturity series with other series.
"""

from __future__ import annotations

import re
import threading
from typing import Any, Dict, FrozenSet, List, Optional, Tuple

import numpy as np

from app.core.cache import cached
from app.db.connection import get_connection, fetchdf


# Plan and option words only. Words that tell two schemes of one fund apart -- bonus,
# unclaimed, segregated portfolio, institutional -- stay in the name, so a Regular plan is
# never paired with a Direct segregated portfolio or an unclaimed-dividend plan.
_PLAN_NOISE_RE = re.compile(
    r"\b(direct|regular|plan|option|options|growth|idcw|dividend|div|payout|reinvestment|reinvest|transfer|sweep|"
    r"income\s+distribution\s+cum\s+capital\s+withdrawal)\b",
    re.IGNORECASE,
)
_SPECIAL_CHARS_RE = re.compile(r"[-_/\\(),:;&+–—−₹$]+")
_MULTI_SPACE_RE = re.compile(r"\s+")
_IDCW_WORD_RE = re.compile(r"\b(idcw|dividend|payout|reinvestment|income\s+distribution|div)\b", re.IGNORECASE)
_GROWTH_WORD_RE = re.compile(r"\b(growth)\b", re.IGNORECASE)
_DIVIDEND_YIELD_RE = re.compile(r"\bdividend\s+yield\b", re.IGNORECASE)
_AMC_SUFFIX_RE = re.compile(
    r"\b(mutual fund|mf|amc|asset management company|asset management co|asset management|co|corp|corporation|ltd|limited|trustee)\b",
    re.IGNORECASE,
)
#: Filler AMFI spells inconsistently between the plans of one fund ("X Fund - Direct" beside
#: "X - Regular"). Ignored only by the second, looser pass; the first pass needs every word.
_FILLER_TOKENS = frozenset({"fund", "scheme", "the", "of", "and"})


def normalize_fund_house(fund_house: Optional[str]) -> str:
    """Normalizes AMC/fund house names for robust matching."""
    if not fund_house:
        return ""
    name = fund_house.strip().lower()
    # Normalize common AMC and corporate suffixes
    name = _AMC_SUFFIX_RE.sub("", name)
    name = _SPECIAL_CHARS_RE.sub(" ", name)
    name = re.sub(r"\.+", " ", name)
    name = _MULTI_SPACE_RE.sub(" ", name).strip().strip(".")
    return name


def normalize_category(category: Optional[str]) -> str:
    """Normalizes scheme category strings."""
    if not category:
        return ""
    cat = category.strip().lower()
    cat = re.sub(r"^(equity scheme|debt scheme|hybrid scheme|solution oriented scheme|other scheme)\s*-\s*", "", cat, flags=re.IGNORECASE)
    cat = _SPECIAL_CHARS_RE.sub(" ", cat)
    return _MULTI_SPACE_RE.sub(" ", cat).strip()


def _stated_option(option_type: Any) -> Optional[str]:
    """'growth' or 'idcw' when the option_type column says so, else None."""
    if isinstance(option_type, str):
        opt_lower = option_type.strip().lower()
        if opt_lower == "growth" or _GROWTH_WORD_RE.search(opt_lower):
            return "growth"
        if opt_lower == "idcw" or _IDCW_WORD_RE.search(opt_lower):
            return "idcw"
    return None


def extract_option_type(scheme_name: str, option_type: Optional[str] = None) -> str:
    """Deterministically identifies the option type: 'growth' vs 'idcw' vs 'other'.

    Prioritizes explicit option_type when provided and valid ('growth' or 'idcw').
    Uses word-boundary regexes, safely distinguishing 'diversified' and 'dividend yield'.
    """
    stated = _stated_option(option_type)
    if stated:
        return stated

    name_lower = (scheme_name or "").lower()
    # Mask out "dividend yield" to avoid false positive IDCW classification on growth funds
    clean_name = _DIVIDEND_YIELD_RE.sub(" ", name_lower)

    has_growth = bool(_GROWTH_WORD_RE.search(clean_name))
    has_idcw = bool(_IDCW_WORD_RE.search(clean_name))

    if has_growth and not has_idcw:
        return "growth"
    if has_idcw and not has_growth:
        return "idcw"
    if has_growth and has_idcw:
        growth_matches = list(_GROWTH_WORD_RE.finditer(clean_name))
        idcw_matches = list(_IDCW_WORD_RE.finditer(clean_name))
        if growth_matches and idcw_matches:
            if growth_matches[-1].start() > idcw_matches[-1].start():
                return "growth"
            return "idcw"

    if isinstance(option_type, str):
        ot = option_type.strip().lower()
        if ot:
            return ot
    return "growth"


def extract_plan_type(scheme_name: str, plan_type: Optional[str] = None) -> str:
    """Classifies a scheme as 'direct', 'regular' or 'unknown'.

    isinstance, not truthiness: these values come from pandas, where a NULL plan is float
    NaN -- truthy, so it reached .strip() and raised. Since the parser stopped guessing
    "Regular" for the ~40% of AMFI rows that state no plan, NULL is common; such a scheme is
    'unknown' here rather than assumed Regular, and is paired only on an exact name match."""
    if isinstance(plan_type, str):
        pt = plan_type.strip().lower()
        if pt in ("direct", "regular"):
            return pt

    name_lower = (scheme_name or "").lower()
    if re.search(r"\bdirect\b", name_lower):
        return "direct"
    if re.search(r"\bregular\b", name_lower):
        return "regular"
    return "unknown"


def clean_base_fund_name(scheme_name: str) -> str:
    """Strips plan and option words and punctuation to isolate the core fund name."""
    clean = _SPECIAL_CHARS_RE.sub(" ", scheme_name.lower()).replace(".", " ")
    clean = _PLAN_NOISE_RE.sub(" ", clean)
    clean = _MULTI_SPACE_RE.sub(" ", clean).strip()
    return clean


def _distinctive_tokens(base_name: str, amc: str) -> FrozenSet[str]:
    """The fund name's own words: without the fund house's name and without filler."""
    return frozenset(base_name.split()) - frozenset(amc.split()) - _FILLER_TOKENS


def _is_active(scheme: Dict[str, Any]) -> bool:
    """True only when the record says the scheme still publishes NAVs (summary_table's
    is_active, when the records come from the database). NULL or NaN is not active."""
    v = scheme.get("is_active")
    # A real boolean only: pandas may hand back None, NaN or pd.NA for a scheme missing from
    # summary_table, and bool(pd.NA) raises.
    return isinstance(v, (bool, np.bool_)) and bool(v)


def _pair(schemes: List[Dict[str, Any]]) -> Tuple[Dict[int, int], Dict[int, int]]:
    """Regular -> Direct pairs, and Direct -> Regular for looking a twin up from the Direct
    side. Several codes can match one name: AMFI lists a fund's IDCW variants (daily, weekly,
    payout, reinvestment) under one name, and old plans that stopped publishing sit beside
    the live ones. Each side picks, in order: a scheme still publishing NAVs, a Regular plan
    the data states (over one whose plan is unknown), an option the data states (over one
    assumed), then the lowest code -- so the choice never depends on row order. On live data
    the active-first rule left 4 active Direct plans with a dead twin, against 35 for code
    order alone."""
    if not schemes:
        return {}, {}

    exact: Dict[Tuple[str, str, str, str], List[Tuple[Any, ...]]] = {}
    loose: Dict[Tuple[str, str, str, FrozenSet[str]], List[Tuple[Any, ...]]] = {}
    candidates: List[Tuple[int, str, str, str, str, str, Tuple[Any, ...]]] = []

    for s in schemes:
        try:
            code = int(s["scheme_code"])
        except (KeyError, TypeError, ValueError):
            continue

        raw_name = str(s.get("scheme_name", "") or "").strip()
        if not raw_name:
            continue

        amc = normalize_fund_house(str(s.get("fund_house", s.get("amc", "")) or ""))
        cat = normalize_category(str(s.get("category", "") or ""))
        opt = extract_option_type(raw_name, s.get("option_type"))
        plan = extract_plan_type(raw_name, s.get("plan_type"))
        base_name = clean_base_fund_name(raw_name)
        inactive = 0 if _is_active(s) else 1
        unstated_option = 0 if _stated_option(s.get("option_type")) else 1

        if plan == "direct":
            rank = (inactive, unstated_option, code)
            exact.setdefault((amc, cat, opt, base_name), []).append(rank)
            tokens = _distinctive_tokens(base_name, amc)
            if tokens:
                loose.setdefault((amc, cat, opt, tokens), []).append(rank)
        else:
            rank = (inactive, 0 if plan == "regular" else 1, unstated_option, code)
            candidates.append((code, amc, cat, opt, base_name, plan, rank))

    pairs: Dict[int, int] = {}
    best_regular: Dict[int, Tuple[Any, ...]] = {}
    for code, amc, cat, opt, base_name, plan, rank in candidates:
        hit = exact.get((amc, cat, opt, base_name))
        if not hit and plan == "regular":
            # Only a plan the data calls Regular gets the looser pass, and only filler words,
            # word order and punctuation may differ: a different word (a series number, a
            # duration, "Institutional", another index) is a different scheme.
            tokens = _distinctive_tokens(base_name, amc)
            hit = loose.get((amc, cat, opt, tokens)) if tokens else None
        if hit:
            direct = min(hit)[-1]
            pairs[code] = direct
            if direct not in best_regular or rank < best_regular[direct]:
                best_regular[direct] = rank
    reverse = {direct: rank[-1] for direct, rank in best_regular.items()}
    return pairs, reverse


def _compute_pairs_for_schemes(schemes: List[Dict[str, Any]]) -> Dict[int, int]:
    return _pair(schemes)[0]


def _load_scheme_records(con: Any) -> List[Dict[str, Any]]:
    """Every scheme, with whether it still publishes NAVs (summary_table) for choosing among
    candidate twins. A database without summary_table yet (before its first rebuild) is read
    without it: every scheme then counts as inactive, which only removes that preference.

    The plan variant joins the name compared (see _PLAN_NOISE_RE): AMFI's daily file names an
    unclaimed or bonus plan by the fund's base name alone, so without it a Regular plan's
    twin could be the Direct unclaimed plan."""
    name = "s.scheme_name || COALESCE(' ' || s.plan_variant, '') AS scheme_name"
    try:
        sql = f"""
            SELECT s.scheme_code, {name}, s.fund_house, s.category, s.plan_type, s.option_type,
                   st.is_active
            FROM schemes s LEFT JOIN summary_table st ON st.scheme_code = s.scheme_code
            WHERE s.isin IS NOT NULL OR s.scheme_name IS NOT NULL;
        """
        return fetchdf(con.execute(sql)).to_dict(orient="records")
    except Exception:
        sql = f"""
            SELECT s.scheme_code, {name}, s.fund_house, s.category, s.plan_type, s.option_type
            FROM schemes s
            WHERE s.isin IS NOT NULL OR s.scheme_name IS NOT NULL;
        """
        return fetchdf(con.execute(sql)).to_dict(orient="records")


def _pairs_both_ways(records: List[Dict[str, Any]]) -> Tuple[Dict[int, int], Dict[int, int]]:
    return _pair(records)


@cached(ttl=3600)
def _database_pairs() -> Tuple[Dict[int, int], Dict[int, int]]:
    """Every pair in the database, both ways. Cached like the rest of the market data, so a
    sync that changes the schemes (bump_data_version) is picked up at once."""
    con = get_connection()
    try:
        return _pairs_both_ways(_load_scheme_records(con))
    finally:
        con.close()


def pair_direct_and_regular_schemes(
    schemes: Optional[List[Dict[str, Any]]] = None,
    conn: Any = None,
) -> Dict[int, int]:
    """Matches Regular mutual fund schemes to their Direct counterpart.

    Args:
        schemes: Optional list of scheme dictionaries. If None, queries the database.
                 Expected keys per scheme: 'scheme_code', 'scheme_name', and optionally
                 'fund_house' / 'amc', 'category', 'plan_type', 'option_type'.
        conn: Optional database connection to read the schemes with (uncached).

    Returns:
        Dict[int, int]: Mapping from regular_scheme_code -> direct_scheme_code.
    """
    if schemes is not None:
        return _compute_pairs_for_schemes(schemes)
    if conn is not None:
        return _compute_pairs_for_schemes(_load_scheme_records(conn))
    return _database_pairs()[0]


def find_paired_scheme(scheme_code: int, conn: Any = None) -> Optional[int]:
    """The Direct twin of a Regular scheme, or the Regular twin of a Direct scheme.

    Returns:
        paired_scheme_code if found, else None.
    """
    if conn is not None:
        pairs, reverse = _pairs_both_ways(_load_scheme_records(conn))
    else:
        pairs, reverse = _database_pairs()
    if scheme_code in pairs:
        return pairs[scheme_code]
    return reverse.get(scheme_code)


def _warmup_plan_matcher() -> None:
    try:
        _database_pairs()
    except Exception:
        pass


threading.Thread(target=_warmup_plan_matcher, daemon=True, name="plan_matcher_warmup").start()
