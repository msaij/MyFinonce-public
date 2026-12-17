"""What a scheme IS: its SEBI category without AMFI's labelling noise, and the asset class
its money is actually in.

One module so the Holdings page and the market-wide Overview classify a fund the same way.
Before this lived in the Holdings services, the Overview grouped on the raw AMFI columns
instead, and the two pages disagreed about the very same fund.
"""

from __future__ import annotations

import re
from typing import Optional

# --- SEBI category ------------------------------------------------------------------
#
# AMFI's NAV file files one SEBI category under two families of labels, both live at once:
# "Debt Scheme - <name>" and "Income/Debt Oriented Schemes - <name>". Where the name is the
# same in both (Liquid, Gilt, Corporate Bond...) dropping the section prefix is enough. Most
# debt categories carry a DIFFERENT name in each family, though: Aditya Birla Sun Life Short
# Term Fund is "Debt Scheme - Short Duration Fund" while Axis Short Term Fund is "Income/Debt
# Oriented Schemes - Short Term Fund". AMFI's own fund-performance feed files both under
# "Short Term", against the same NIFTY Short Duration Debt index, so they are one category.
# Grouping on the raw name split each such category in two, each half with its own "peer
# median" (27 short-duration schemes ranked apart from 179). Every name below was matched to
# its twin by the benchmark AMFI's feed gives the category. The target is the name AMFI's
# fund-performance feed uses today; a label not listed here is kept as it is, never guessed.
_CATEGORY_PREFIX = re.compile(
    r"^(?:equity scheme|debt scheme|hybrid scheme|other scheme|solution oriented scheme|"
    r"income/debt oriented schemes)\s*-\s*", re.I)
_CATEGORY_ALIASES = {
    # Debt categories AMFI names differently in its two label families.
    "ultra short duration fund": "Ultra Short Term Fund",
    "low duration fund": "Ultra Short to Short Term Fund",
    "short duration fund": "Short Term Fund",
    "medium duration fund": "Medium Term Fund",
    "medium to long duration fund": "Medium to Long Term Fund",
    "long duration fund": "Long Term Fund",
    "dynamic bond": "Dynamic Term Fund",
    "floater fund": "Floating Interest Rates Fund",
    "gilt fund with 10 year constant duration": "10-year Constant Maturity Gilt Fund",
    "banking and psu fund": "Banking and PSU Debt Fund",
    # Bare labels from AMFI's older files.
    "liquid": "Liquid Fund",
    "money market": "Money Market Fund",
    "gilt": "Gilt Fund",
    "gold etfs": "Gold ETF",
    "fund of funds - overseas": "FoF Overseas",
    "fund of funds - domestic": "FoF Domestic",
}


def sebi_category(category: Optional[str]) -> Optional[str]:
    """The scheme's SEBI category without AMFI's section prefix, legacy labels folded in."""
    if not isinstance(category, str) or not category.strip():
        return None
    short = _CATEGORY_PREFIX.sub("", category.strip())
    return _CATEGORY_ALIASES.get(short.lower(), short)


# --- Asset classes -------------------------------------------------------------------
#
# A *total* classification: every scheme lands in exactly one class.
# summary_table.broad_category alone is not enough: its "Other / Index / ETF" bucket mixes
# Nifty index funds, gilt ETFs, gold ETFs and Nasdaq FoFs. Hybrid funds stay "Hybrid" --
# splitting them into their equity and debt legs needs monthly portfolio disclosures this
# app does not ingest.

ASSET_CLASSES = ["Equity", "International Equity", "Hybrid", "Debt", "Cash & Liquid", "Gold & Commodities", "Other"]


def broad_category_of(category: Optional[str]) -> str:
    """summary_table.broad_category, derived from the AMFI category label with the same rules
    as the summary build (db/queries.py), for callers that only have `schemes.category`."""
    cat = (category or "").strip()
    low = cat.lower()
    if low.startswith("equity scheme"):
        return "Equity"
    if low.startswith("debt scheme") or low.startswith("income/debt oriented schemes") or cat == "Income":
        return "Debt"
    if low.startswith("hybrid scheme"):
        return "Hybrid"
    if low.startswith("solution oriented"):
        return "Solution Oriented"
    return "Other / Index / ETF"

_INTL = re.compile(r"nasdaq|s&p ?500|sp ?500|nyse|fang|global|international|overseas|world|hang seng|"
                   r"us (equity|bluechip|opportunities|total|specific)|u\.s\.|japan|china|taiwan|europe|greater china|"
                   r"emerging market", re.I)
_GOLD = re.compile(r"\bgold\b|\bsilver\b|commodit", re.I)
_CASH = re.compile(r"liquid fund|overnight fund|money market", re.I)
# "PSU" alone is not debt: Nifty PSU Bank, BSE PSU and Railways PSU are equity indices, and 27
# such index funds and ETFs read as Debt while it was (2026-11-24). Debt says "PSU Bond" or
# "Banking & PSU".
_DEBT_NAME = re.compile(r"gilt|g-?sec|\bsdl\b|bond|debt|crisil ibx|nifty .*(psu bond|aaa|sdl|g-sec)|target maturity|"
                        r"treasury|t-?bill|corporate|banking (?:and|&) psu|bharat bond|liquid|money market|overnight|income", re.I)


def classify(category: Optional[str], broad_category: Optional[str], scheme_name: Optional[str]) -> str:
    cat = category or ""
    broad = broad_category or ""
    name = scheme_name or ""
    # Not for an equity scheme: "ICICI Prudential Commodities Fund" is a thematic EQUITY fund
    # that owns metal and cement companies, not the metals themselves.
    if (_GOLD.search(name) and broad != "Equity") or "Gold ETF" in cat:
        return "Gold & Commodities"
    if "FoF Overseas" in cat or _INTL.search(name):
        return "International Equity"
    # On the normalised category too, so the bare legacy labels ("Liquid", "Money Market")
    # land where their modern names do rather than in "Other".
    if _CASH.search(cat) or _CASH.search(sebi_category(cat) or "") or "Arbitrage Fund" in cat:
        # Arbitrage funds are "Hybrid" in SEBI's taxonomy but hedged, market-neutral
        # carry trades: they behave like cash, so they're treated as cash equivalents.
        return "Cash & Liquid"
    if broad == "Debt":
        return "Debt"
    if broad == "Hybrid":
        return "Hybrid"
    if broad == "Equity":
        return "Equity"
    if "Index Funds" in cat or "ETF" in cat:
        return "Debt" if _DEBT_NAME.search(name) else "Equity"
    if broad == "Solution Oriented":
        # Retirement/children's funds: their SEBI category leaves the equity/debt mix to
        # the scheme, so the scheme name is the only honest signal we have here.
        return "Debt" if _DEBT_NAME.search(name) else "Hybrid"
    if "FoF Domestic" in cat:
        return "Debt" if _DEBT_NAME.search(name) else "Hybrid"
    return "Other"


# --- Peer groups ------------------------------------------------------------------------
#
# The SEBI category is the right peer group for an actively managed diversified fund: every
# large-cap fund fishes in the same pond. It is the wrong one for the catch-all categories,
# whose members share a label and little else. Measured on 2026-11-09, they were 47% of the
# funds Leaders ranked and 44 of its top 50 "beat their peers":
#   * Index Funds, Other ETFs, Gold ETF: a small-cap index fund and a Nifty 50 index fund
#     were "peers", so whichever index rose most "beat its peers". A tracker's real peers
#     track the SAME index; between them the gap is tracking difference and cost, which is
#     a choice an investor actually makes.
#   * Sectoral/ Thematic: a pharma fund against an IT fund measures the sector, not the
#     manager. Grouped by the theme its name states.
#   * FoF Overseas, FoF Domestic: by the index, metal or region the name states.
# A name that matches no rule keeps its SEBI category, so nothing is ranked against an
# invented group. The group is used for RANKING only; filters, the category matrix and
# rotation still group by SEBI category.

_INDEX_CATEGORIES = {"Index Funds", "Other ETFs", "Gold ETF"}
_FOF_CATEGORIES = {"FoF Overseas", "FoF Domestic"}

#: Where a tracker's index name starts. Searched for, not anchored, so the AMC brand in
#: front ("Motilal Oswal ...", "Nippon India ETF ...") never becomes part of the index.
_INDEX_START = re.compile(r"\b(?:nifty|sensex|bse|crisil|s&p|nasdaq|msci|hang ?seng|nyse|bharat bond|bharat 22|cpse|"
                          r"gold|silver|sdl|g-?sec)", re.I)
#: Where it ends: the wrapper words around it, a bracket, or AMFI's " - Direct Plan" suffix.
#: Not "growth": "Nifty Growth Sectors 15" is an index. AMFI's plan/option suffix always
#: follows " - " or a bracket, which end the name anyway.
#: The feeder words too ("Axis NASDAQ 100 US Specific Equity Passive FOF"), or one index read
#: as several.
_INDEX_END = re.compile(r"\b(?:index|etf|etfs|fund|fof|exchange traded|bees|junior|tri|plan|direct|regular|"
                        r"passive|active|omni|equity|offshore|off-shore|overseas|us specific)\b"
                        r"|\(|\s-\s|$", re.I)
#: Whole month names only: a bare prefix match turned "Capital Markets" into "Capital Mar".
_MONTHS = re.compile(r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|"
                     r"sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b")
_YEAR = re.compile(r"\b(20\d\d)\b")
_DEBT_INDEX = re.compile(r"\b(?:sdl|g-sec|gilt|bharat bond|crisil|psu bond|aaa)\b")
_ACRONYMS = {"bse": "BSE", "sdl": "SDL", "psu": "PSU", "it": "IT", "aaa": "AAA", "crisil": "CRISIL", "ibx": "IBX",
             "cpse": "CPSE", "esg": "ESG", "fmcg": "FMCG", "mnc": "MNC", "reits": "REITs", "nyse": "NYSE", "msci": "MSCI",
             "fang+": "FANG+", "s&p": "S&P", "g-sec": "G-Sec", "us": "US", "yr": "yr",
             "largemidcap": "LargeMidcap", "midsmallcap": "MidSmallcap"}


def tracked_index(scheme_name: Optional[str]) -> Optional[str]:
    """The index (or metal) a tracker's name says it follows, normalised so the spellings AMCs
    use for one index agree: "Nifty50", "NIFTY 50" and "Nifty 50 BeES" are all "Nifty 50";
    "S&P BSE Sensex" and "Sensex" are "BSE Sensex". A target-maturity debt index keeps its
    maturity, because a 2027 and a 2032 gilt index are not peers. None if no index is named."""
    low = (scheme_name or "").lower()
    m = _INDEX_START.search(low)
    if not m:
        return None
    rest = low[m.start():]
    # From position 1: the index word itself is never where the name ends. `$` always matches.
    head = rest[:_INDEX_END.search(rest, 1).start()].strip(" -:+,")
    if head.startswith(("gold", "silver")):
        # A gold-MINING fund owns mining companies, not the metal: it is no gold tracker.
        if re.search(r"\bmin(?:ing|ers?)\b", low):
            return None
        return "Gold" if head.startswith("gold") else "Silver"
    s = head.replace("crisil-ibx", "crisil ibx").replace("crisil - ibx", "crisil ibx")
    s = re.sub(r"\bs&p (?=bse)", "", s)
    s = re.sub(r"^sensex", "bse sensex", s)
    s = re.sub(r"\bniftyit\b", "nifty it", s)
    s = re.sub(r"\bnasdaq-?\s?(\d)", r"nasdaq \1", s)
    s = re.sub(r"\blarge ?mid ?cap", "largemidcap", s)
    s = re.sub(r"\bmid ?small ?cap", "midsmallcap", s)
    s = re.sub(r"\bmid ?cap\b", "midcap", s)
    s = re.sub(r"\bsmall ?cap\b", "smallcap", s)
    # "Nifty50", "Nifty200", "Midcap150", "Smallcap250": the number belongs to the index name.
    s = re.sub(r"\b(nifty|midcap|smallcap|largemidcap|midsmallcap|microcap)(\d)", r"\1 \2", s)
    s = re.sub(r"(\d)\s*yrs?\b", r"\1 yr", s)
    s = _MONTHS.sub(lambda mm: mm.group(1)[:3], s)
    if "nyse fang" in s:
        s = "nyse fang+"
    s = re.sub(r"\s+", " ", s).strip(" -:,")
    if _DEBT_INDEX.search(s) and not _YEAR.search(s):
        year = _YEAR.search(low)
        if year:
            s = f"{s} {year.group(1)}"
    if not s:
        return None
    words = []
    for w in s.split(" "):
        words.append(_ACRONYMS.get(w, w if any(c.isdigit() for c in w) else w[:1].upper() + w[1:]))
    return " ".join(words)


#: Sector and theme, read off the scheme name. ORDERED: the first match wins, so a phrase
#: inside a longer one is listed after it ("Financial Services" before "Services", every
#: named theme before the generic "Opportunities").
_THEMES = [
    ("Transportation & Logistics", re.compile(r"transport|logistic|automotive|\bauto\b")),
    ("Banking & Financial Services", re.compile(r"banking|financial|\bbfsi\b|capital market")),
    ("Healthcare & Pharma", re.compile(r"pharma|health")),
    ("Technology", re.compile(r"technology|\btech\b|\bteck\b|digital")),
    ("Energy & Commodities", re.compile(r"energy|natural resources|resources|commodit|\bcomma\b")),
    ("PSU", re.compile(r"\bpsu\b")),
    ("Infrastructure", re.compile(r"infra|build india|t\.\s*i\.\s*g\.\s*e\.\s*r")),
    ("Manufacturing", re.compile(r"manufactur")),
    ("Consumption", re.compile(r"consum|fmcg|rural")),
    ("MNC", re.compile(r"\bmnc\b")),
    ("Housing", re.compile(r"housing|realty|real estate")),
    ("Defence", re.compile(r"defen[cs]e")),
    ("Business Cycle & Rotation", re.compile(r"business cycle|rotation")),
    ("Innovation", re.compile(r"innovati|pioneer")),
    ("ESG & Ethical", re.compile(r"\besg\b|ethical|shariah")),
    ("Momentum", re.compile(r"momentum")),
    ("Quant & Factor", re.compile(r"\bquant fund\b|quantamental|multi[- ]factor|minimum variance|\bquality\b|low volatility")),
    ("Services & Exports", re.compile(r"services|export")),
    ("Conglomerates", re.compile(r"conglomerate")),
    ("Special Situations", re.compile(r"opportunit|special situation")),
]

_REGIONS = [
    ("US", re.compile(r"\bus\b|u\.\s?s\.|america|nasdaq|s&p ?500|nyse|fang")),
    ("Latin America", re.compile(r"brazil|latin")),
    ("Japan", re.compile(r"japan")),
    ("Taiwan", re.compile(r"taiwan")),
    ("China & Hong Kong", re.compile(r"china|hang ?seng|hong kong")),
    ("Europe", re.compile(r"europe")),
    ("Emerging Markets", re.compile(r"emerging")),
    ("Asia", re.compile(r"asia|asean")),
    ("Global", re.compile(r"global|world|international|overseas|developed")),
]

#: What an overseas fund holds, where its name says, ahead of where: a US Treasury FoF is
#: not a peer of US equity funds, nor a global REIT FoF of global equity ones.
_OVERSEAS_THEMES = [
    ("Debt", re.compile(r"treasury|\bbonds?\b|\bdebt\b")),
    ("Real Estate & REITs", re.compile(r"\breits?\b|real estate")),
    ("Mining, Metals & Energy", re.compile(r"mining|metal|energy|resources|commodit")),
    ("Technology & Innovation", re.compile(r"technolog|innovation|artificial intelligence|electric|autonomous|\btech\b")),
]
#: "Asia Pacific (Ex Japan)" and "Developed Market Ex US" name the market they leave OUT.
_EXCLUDED_MARKET = re.compile(r"\bex[- ]?(?:japan|us|u\.\s?s\.)\b")


def _international_group(name: str) -> Optional[str]:
    theme = _first(_OVERSEAS_THEMES, name)
    if theme:
        return f"International: {theme}"
    region = _first(_REGIONS, _EXCLUDED_MARKET.sub(" ", name))
    return f"International: {region}" if region else None


#: A domestic fund of funds by what its name says it holds, when it tracks no single index.
_FOF_TYPES = [
    ("Income Plus Arbitrage", re.compile(r"income plus arbitrage")),
    ("Multi Asset", re.compile(r"multi[- ]?asset")),
    ("Aggressive Hybrid", re.compile(r"aggressive hybrid")),
    ("Conservative Hybrid", re.compile(r"conservative hybrid")),
    ("Dynamic Asset Allocation", re.compile(r"dynamic asset|balanced advantage")),
]


def _first(rules, text: str) -> Optional[str]:
    return next((label for label, rx in rules if rx.search(text)), None)


def shares_peer_groups_across_categories(sebi_cat: Optional[str]) -> bool:
    """Whether a SEBI category's schemes can share a peer group with another category's: an
    index fund, an ETF and a fund of funds can all "Track Nifty 50", and an overseas fund is
    "International: ..." whether filed as an index fund, an FoF or Sectoral/Thematic. A
    caller gathering a fund's peers by category must gather all of these together, or it
    ranks against part of the group (Compare did: a Nifty 50 index fund 12th of 26, the same
    fund 16th of 30 on the Leaders page, which ranks against the whole group)."""
    if not sebi_cat:
        return False
    return (sebi_cat in _INDEX_CATEGORIES or sebi_cat in _FOF_CATEGORIES
            or sebi_cat.replace(" ", "").lower() == "sectoral/thematic")


def peer_group(category: Optional[str], scheme_name: Optional[str]) -> Optional[str]:
    """The group a scheme is RANKED against: its SEBI category, made finer for the catch-all
    categories (see the section comment above). Peers are also split by asset class and plan
    by the ranking itself (peer_ranking.peer_keys)."""
    base = sebi_category(category)
    if base is None:
        return None
    name = (scheme_name or "").lower()
    if base.replace(" ", "").lower() == "sectoral/thematic":
        if _INTL.search(name):
            return _international_group(name) or base
        theme = _first(_THEMES, name)
        return f"Thematic: {theme}" if theme else base
    if base in _INDEX_CATEGORIES or base in _FOF_CATEGORIES:
        index = tracked_index(scheme_name)
        if index:
            return f"Tracks {index}"
        if base == "FoF Overseas" or _INTL.search(name):
            return _international_group(name) or base
        if base == "FoF Domestic":
            kind = _first(_FOF_TYPES, name)
            return f"FoF: {kind}" if kind else base
    return base


# --- Selling: STT and where a fund is sold ------------------------------------------------
#
# STT on a redemption (0.001%, paid by the seller) applies only to units of an
# "equity-oriented" fund -- one with at least 65% in domestic equity. The SEBI category
# decides it for nearly every scheme: equity schemes always are; of the hybrids, the ones
# whose mandate keeps them above 65% (arbitrage, aggressive hybrid, balanced advantage,
# equity savings) are; a balanced or conservative hybrid is not. Multi-asset and solution-
# oriented funds depend on the scheme's own allocation and are treated as not equity-oriented
# -- an approximation worth at most 0.001% of the value. An index fund or ETF is equity-
# oriented only when it tracks a domestic equity index.

_EQUITY_ORIENTED_HYBRID = re.compile(r"arbitrage|aggressive hybrid|balanced advantage|dynamic asset allocation|equity savings", re.I)


def is_equity_oriented(category: Optional[str], broad_category: Optional[str], scheme_name: Optional[str]) -> bool:
    cat = (category or "").strip()
    low = cat.lower()
    if low.startswith("equity scheme"):
        return True
    if low.startswith("hybrid scheme"):
        return bool(_EQUITY_ORIENTED_HYBRID.search(cat))
    if "Index Funds" in cat or "ETF" in cat:
        return classify(category, broad_category, scheme_name) == "Equity"
    return False


# ETFs and closed-ended schemes (FMPs, interval funds) are sold on the stock exchange at the
# market price, with brokerage and exchange charges -- not redeemed with the fund at its NAV,
# so a NAV-based "if sold now" would not be what the owner receives. Matched on the category
# where AMFI gives one ("Gold ETF", "Other ETFs", "Fixed Term Plan"), else on the name. Not a
# bare "ETF" in the name: "... ETF Fund of Fund" schemes are ordinary funds redeemed at NAV.
_EXCHANGE_TRADED_NAME = re.compile(r"fixed maturity|\bfmp\b|interval (fund|plan|scheme)|close[d]?[- ]ended|capital protection", re.I)


def is_exchange_traded(category: Optional[str], scheme_name: Optional[str]) -> bool:
    cat = category or ""
    return "ETF" in cat or "Fixed Term Plan" in cat or bool(_EXCHANGE_TRADED_NAME.search(scheme_name or ""))


# --- IDCW ---------------------------------------------------------------------------

_IDCW_NAME = re.compile(r"idcw|dividend(?!\s*yield)", re.I)


def is_idcw(option_type: Optional[str], scheme_name: Optional[str]) -> bool:
    """An IDCW scheme's NAV drops by exactly what it pays out, so any return measured on its
    NAV counts the payout as a loss. Matching the name as well as the column catches the live
    schemes AMFI labels "Growth" while naming them IDCW -- but not a Growth "Dividend Yield"
    fund, whose name is about the stocks it picks."""
    if isinstance(option_type, str) and option_type.strip().upper() == "IDCW":
        return True
    return bool(_IDCW_NAME.search(scheme_name or ""))
