"""Ordered schema migrations for durable tables (Alembic-compatible version table).

summary_table is a rebuildable cache and is NOT versioned here.
"""

from __future__ import annotations

import logging

from app import plan_variant
from app.db.connection import get_connection

logger = logging.getLogger(__name__)

BASELINE_SQL = """
CREATE TABLE IF NOT EXISTS schemes (
    scheme_code BIGINT PRIMARY KEY,
    scheme_name TEXT,
    fund_house TEXT,
    category TEXT,
    plan_type TEXT,
    option_type TEXT,
    isin TEXT,
    -- AMFI's second ISIN column. Only a scheme with a dividend option is issued one, so
    -- its presence is the structural evidence that option_type is IDCW -- which matters
    -- because AMFI's own Option field is hand-typed free text and sometimes says
    -- "Growth" for a scheme that has one (152965 is published exactly that way).
    isin_reinvestment TEXT,
    -- Where plan_type / option_type came from: 'amfi' (AMFI's Plan/Option column), 'isin'
    -- (option read off the reinvestment ISIN), 'name' (inferred from the scheme name),
    -- 'nav_match' (amfi_sync.resolve_plan_options). NULL = written before provenance was
    -- recorded. Without it a value AMFI stated and one an old parser guessed look identical.
    plan_source TEXT,
    option_source TEXT,
    -- SEBI's riskometer label (Low ... Very High) from AMFI's fund-performance feed, and the
    -- feed's NAV date it was read on. The fund's own official risk classification, so it
    -- outranks anything the app infers from NAV volatility.
    riskometer TEXT,
    riskometer_as_of DATE,
    expense_ratio DOUBLE PRECISION,
    ter_status TEXT,
    ter_source TEXT,
    ter_source_url TEXT,
    ter_as_of_date DATE,
    ter_base_expense_ratio DOUBLE PRECISION,
    ter_brokerage_cost_pct DOUBLE PRECISION,
    ter_transaction_cost_pct DOUBLE PRECISION,
    ter_statutory_levies_pct DOUBLE PRECISION,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS nav_history (
    scheme_code BIGINT,
    nav_date DATE,
    nav DOUBLE PRECISION,
    PRIMARY KEY (scheme_code, nav_date)
);
-- One row per *change* in a scheme's disclosed TER, not per calendar day. AMFI republishes
-- the same figures daily, so the dense form stored ~236k rows per month to say the same
-- thing 30 times over. `ter_date` is the first date these figures were seen and `valid_to`
-- the last, so a row asserts "this TER held from ter_date through valid_to".
--
-- valid_to is what keeps a wound-up fund honest: without it the final row of a scheme that
-- stopped publishing in 2019 would read as "and it still charges this today".
CREATE TABLE IF NOT EXISTS ter_history (
    scheme_code BIGINT,
    ter_date DATE,
    valid_to DATE,
    base_expense_ratio_pct DOUBLE PRECISION,
    brokerage_cost_pct DOUBLE PRECISION,
    transaction_cost_pct DOUBLE PRECISION,
    statutory_levies_pct DOUBLE PRECISION,
    total_ter_pct DOUBLE PRECISION,
    source_url TEXT,
    PRIMARY KEY (scheme_code, ter_date)
);
CREATE TABLE IF NOT EXISTS sync_meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS sync_checkpoint (
    job TEXT NOT NULL,
    unit TEXT NOT NULL,
    state TEXT NOT NULL,
    rows_written BIGINT DEFAULT 0,
    detail TEXT,
    updated_at TIMESTAMPTZ DEFAULT now(),
    PRIMARY KEY (job, unit)
);
CREATE INDEX IF NOT EXISTS idx_schemes_house ON schemes(fund_house);
CREATE INDEX IF NOT EXISTS idx_schemes_cat ON schemes(category);
CREATE INDEX IF NOT EXISTS idx_ter_history_code ON ter_history(scheme_code);
CREATE INDEX IF NOT EXISTS idx_nav_history_date ON nav_history(nav_date);
CREATE INDEX IF NOT EXISTS idx_nav_history_cov ON nav_history (scheme_code, nav_date) INCLUDE (nav);
"""

# Holdings ledger: the owner's own portfolios and hand-entered transactions.
# Unlike every table above, nothing here can be re-downloaded from AMFI -- see the
# pgdata volume comment in docker-compose.yml before ever running `down -v`.
#
# Money and units are NUMERIC, not DOUBLE PRECISION: this is a ledger that has to
# reconcile to the paisa and to an AMC statement's 3-4 decimal units, and binary
# floats cannot represent 0.1 exactly. nav_history stays DOUBLE (it is market
# data, and the refactor design explicitly leaves its schema alone).
#
# Portfolios and transactions are never hard-deleted by the app (archive / soft
# delete), so ON DELETE RESTRICT on both foreign keys is a guard, not a workflow.
# schemes rows are only ever upserted by the AMFI merge, never deleted.
HOLDINGS_CORE_SQL = """
CREATE TABLE IF NOT EXISTS portfolios (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    owner_label TEXT,
    benchmark_scheme_code BIGINT,
    color TEXT,
    notes TEXT,
    archived BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_portfolios_active_name
    ON portfolios (lower(name)) WHERE NOT archived;
CREATE TABLE IF NOT EXISTS holding_transactions (
    id BIGSERIAL PRIMARY KEY,
    portfolio_id INTEGER NOT NULL REFERENCES portfolios(id) ON DELETE RESTRICT,
    scheme_code BIGINT NOT NULL REFERENCES schemes(scheme_code) ON DELETE RESTRICT,
    txn_type TEXT NOT NULL CHECK (txn_type IN (
        'BUY', 'SIP', 'REDEEM', 'SWITCH_IN', 'SWITCH_OUT',
        'DIVIDEND_REINVEST', 'DIVIDEND_PAYOUT')),
    trade_date DATE NOT NULL,
    amount NUMERIC(18, 2) NOT NULL CHECK (amount >= 0),
    units NUMERIC(20, 6) NOT NULL CHECK (units >= 0),
    nav NUMERIC(14, 4) NOT NULL CHECK (nav > 0),
    nav_source TEXT NOT NULL DEFAULT 'amfi_auto' CHECK (nav_source IN ('amfi_auto', 'user')),
    stamp_duty NUMERIC(12, 2) NOT NULL DEFAULT 0 CHECK (stamp_duty >= 0),
    switch_group UUID,
    sip_mandate_id BIGINT,
    source TEXT NOT NULL DEFAULT 'manual',
    notes TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    deleted_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_htxn_portfolio_date
    ON holding_transactions (portfolio_id, trade_date) WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_htxn_portfolio_scheme
    ON holding_transactions (portfolio_id, scheme_code);
CREATE INDEX IF NOT EXISTS idx_htxn_switch_group
    ON holding_transactions (switch_group) WHERE switch_group IS NOT NULL;
"""

# Per-portfolio target allocation by asset class (holdings_analytics.ASSET_CLASSES).
# Percentages, not fractions, because that is what the owner types.
HOLDINGS_TARGETS_SQL = """
CREATE TABLE IF NOT EXISTS portfolio_targets (
    portfolio_id INTEGER NOT NULL REFERENCES portfolios(id) ON DELETE RESTRICT,
    asset_class TEXT NOT NULL,
    target_pct NUMERIC(6, 3) NOT NULL CHECK (target_pct >= 0 AND target_pct <= 100),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (portfolio_id, asset_class)
);
"""

# Phase 4: SIP mandates (a schedule that *generates* ledger rows on request --
# never silently), goals spanning portfolios, and in-app alerts.
# day_of_month is capped at 28 so every month has the date.
# holding_alerts.dedupe_key makes evaluation idempotent: re-running it after
# every sync fires each condition once per period, not once per sync.
HOLDINGS_PLANNING_SQL = """
CREATE TABLE IF NOT EXISTS sip_mandates (
    id BIGSERIAL PRIMARY KEY,
    portfolio_id INTEGER NOT NULL REFERENCES portfolios(id) ON DELETE RESTRICT,
    scheme_code BIGINT NOT NULL REFERENCES schemes(scheme_code) ON DELETE RESTRICT,
    amount NUMERIC(18, 2) NOT NULL CHECK (amount > 0),
    day_of_month SMALLINT NOT NULL CHECK (day_of_month BETWEEN 1 AND 28),
    start_date DATE NOT NULL,
    end_date DATE,
    step_up_pct NUMERIC(6, 3) NOT NULL DEFAULT 0 CHECK (step_up_pct >= 0 AND step_up_pct <= 100),
    active BOOLEAN NOT NULL DEFAULT TRUE,
    notes TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (end_date IS NULL OR end_date >= start_date)
);
CREATE INDEX IF NOT EXISTS idx_sip_mandates_portfolio ON sip_mandates (portfolio_id);
CREATE INDEX IF NOT EXISTS idx_htxn_sip_mandate
    ON holding_transactions (sip_mandate_id) WHERE sip_mandate_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS goals (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    target_amount NUMERIC(18, 2) NOT NULL CHECK (target_amount > 0),
    target_date DATE NOT NULL,
    inflation_pct NUMERIC(6, 3) NOT NULL DEFAULT 6 CHECK (inflation_pct >= 0 AND inflation_pct <= 30),
    notes TEXT,
    archived BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS goal_portfolios (
    goal_id INTEGER NOT NULL REFERENCES goals(id) ON DELETE CASCADE,
    portfolio_id INTEGER NOT NULL REFERENCES portfolios(id) ON DELETE RESTRICT,
    PRIMARY KEY (goal_id, portfolio_id)
);
CREATE TABLE IF NOT EXISTS holding_alert_rules (
    id SERIAL PRIMARY KEY,
    portfolio_id INTEGER REFERENCES portfolios(id) ON DELETE RESTRICT,
    kind TEXT NOT NULL CHECK (kind IN ('drift', 'drawdown', 'stale_nav', 'regular_plan')),
    threshold NUMERIC(8, 3),
    active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS holding_alerts (
    id BIGSERIAL PRIMARY KEY,
    rule_id INTEGER NOT NULL REFERENCES holding_alert_rules(id) ON DELETE CASCADE,
    dedupe_key TEXT NOT NULL,
    severity TEXT NOT NULL DEFAULT 'warning',
    message TEXT NOT NULL,
    fired_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    ack_at TIMESTAMPTZ,
    UNIQUE (rule_id, dedupe_key)
);
"""

# Collapses the dense daily TER grid into one row per change. AMFI republishes identical
# figures every calendar day, so ~82% of the rows restated the previous day's numbers.
#
# Re-running this must be a no-op, which is why the run's end is max(COALESCE(valid_to,
# ter_date)) rather than max(ter_date): on already-compacted data each group is a single
# row, and taking max(ter_date) would silently reset every valid_to back to its start and
# throw away the interval.
#
# A run breaks on any gap in the calendar, not only on a change in value. AMFI publishes
# every day of the month for a live scheme, so a missing day means the scheme genuinely had
# no disclosure -- it had not launched, was suspended, or the fetch lost pages. Bridging
# those days would invent disclosures that never happened: measured over the 6 months held
# at the time of writing, bridging silently added 27,433 days across 1,641 schemes and moved
# their duration-weighted mean TER by up to 0.85 percentage points. Breaking instead makes
# the compaction exactly lossless -- expanding the runs reproduces the daily grid row for
# row -- and costs almost nothing, since gaps are rare.
TER_CHANGE_POINTS_SQL = """
ALTER TABLE ter_history ADD COLUMN IF NOT EXISTS valid_to DATE;
UPDATE ter_history SET valid_to = ter_date WHERE valid_to IS NULL;

CREATE TEMP TABLE _ter_runs ON COMMIT DROP AS
WITH marked AS (
    SELECT scheme_code, ter_date, valid_to, base_expense_ratio_pct, brokerage_cost_pct,
           transaction_cost_pct, statutory_levies_pct, total_ter_pct, source_url,
           CASE WHEN (base_expense_ratio_pct, brokerage_cost_pct, transaction_cost_pct,
                      statutory_levies_pct, total_ter_pct)
                     IS DISTINCT FROM
                     LAG((base_expense_ratio_pct, brokerage_cost_pct, transaction_cost_pct,
                          statutory_levies_pct, total_ter_pct))
                       OVER (PARTITION BY scheme_code ORDER BY ter_date)
                  OR LAG(COALESCE(valid_to, ter_date))
                       OVER (PARTITION BY scheme_code ORDER BY ter_date) IS DISTINCT FROM ter_date - 1
                THEN 1 ELSE 0 END AS starts_run
    FROM ter_history
), grouped AS (
    SELECT *, SUM(starts_run) OVER (PARTITION BY scheme_code ORDER BY ter_date
                                    ROWS UNBOUNDED PRECEDING) AS run_id
    FROM marked
)
SELECT scheme_code,
       min(ter_date) AS ter_date,
       max(COALESCE(valid_to, ter_date)) AS valid_to,
       min(base_expense_ratio_pct) AS base_expense_ratio_pct,
       min(brokerage_cost_pct)     AS brokerage_cost_pct,
       min(transaction_cost_pct)   AS transaction_cost_pct,
       min(statutory_levies_pct)   AS statutory_levies_pct,
       min(total_ter_pct)          AS total_ter_pct,
       min(source_url)             AS source_url
FROM grouped
GROUP BY scheme_code, run_id;

DELETE FROM ter_history;
INSERT INTO ter_history (scheme_code, ter_date, valid_to, base_expense_ratio_pct,
                         brokerage_cost_pct, transaction_cost_pct, statutory_levies_pct,
                         total_ter_pct, source_url)
SELECT scheme_code, ter_date, valid_to, base_expense_ratio_pct, brokerage_cost_pct,
       transaction_cost_pct, statutory_levies_pct, total_ter_pct, source_url
FROM _ter_runs;

CREATE INDEX IF NOT EXISTS idx_ter_history_asof ON ter_history (scheme_code, ter_date DESC);
"""

# Adds the column to databases created before the baseline carried it. The next NAV sync
# fills it in; nothing back-fills it here, because the value only exists in AMFI's daily
# file and re-deriving it from what is already stored would defeat the point of keeping it.
SCHEME_REINVESTMENT_ISIN_SQL = """
ALTER TABLE schemes ADD COLUMN IF NOT EXISTS isin_reinvestment TEXT;
"""

# Provenance for plan_type / option_type (see the baseline's comment on the columns).
# Existing rows are deliberately left NULL rather than back-filled: which signal produced a
# stored value was never recorded, and guessing it now would manufacture exactly the false
# certainty these columns exist to expose. The next NAV sync stamps every scheme AMFI's
# file speaks for; what stays NULL afterwards is the genuinely unexplained remainder.
SCHEME_FIELD_PROVENANCE_SQL = """
ALTER TABLE schemes ADD COLUMN IF NOT EXISTS plan_source TEXT;
ALTER TABLE schemes ADD COLUMN IF NOT EXISTS option_source TEXT;
"""

# Filled by the nightly plan/option resolution, which already downloads the feed that
# carries it; nothing is back-filled here because the value only exists in that feed.
SCHEME_RISKOMETER_SQL = """
ALTER TABLE schemes ADD COLUMN IF NOT EXISTS riskometer TEXT;
ALTER TABLE schemes ADD COLUMN IF NOT EXISTS riskometer_as_of DATE;
"""

# One row per FUND (not per plan/option scheme) as AMFI's fund-performance feed last
# published it: its assets, its official SEBI benchmark, and the returns AMFI itself
# computes for the Direct plan, the Regular plan and that benchmark. The nightly plan/option
# resolution already downloads this feed and used to throw all of it away. Kept at fund
# level on purpose: AUM is reported once per fund, so summing it over the four plan/option
# schemes of a fund would count the same money four times. `scheme_codes` are our schemes
# matched to the fund; `fund_house` is read off them, since the feed does not name the AMC.
# Replaced wholesale on each successful fetch, so it is always one consistent day's picture.
AMFI_FUND_SNAPSHOT_SQL = """
CREATE TABLE IF NOT EXISTS amfi_fund_snapshot (
    fund_name TEXT NOT NULL,
    sub_category TEXT NOT NULL,
    category_id INTEGER,
    fund_house TEXT,
    scheme_codes BIGINT[] NOT NULL DEFAULT '{}',
    aum_cr DOUBLE PRECISION,
    benchmark TEXT,
    riskometer TEXT,
    return_1y_direct DOUBLE PRECISION,
    return_1y_regular DOUBLE PRECISION,
    return_1y_benchmark DOUBLE PRECISION,
    return_3y_direct DOUBLE PRECISION,
    return_3y_regular DOUBLE PRECISION,
    return_3y_benchmark DOUBLE PRECISION,
    return_5y_direct DOUBLE PRECISION,
    return_5y_regular DOUBLE PRECISION,
    return_5y_benchmark DOUBLE PRECISION,
    as_of DATE NOT NULL,
    PRIMARY KEY (fund_name, sub_category)
);
CREATE INDEX IF NOT EXISTS idx_amfi_fund_snapshot_codes ON amfi_fund_snapshot USING GIN (scheme_codes);
"""

# goals.amount_as_of: the day the target amount was stated "in today's money". Inflation runs
# from that day to the target date, so the target in rupees of that date stays fixed. Measured
# from each day the page is opened instead, the inflated target shrank as the date approached
# (a goal a few months out lost about 2% of its amount by its last month). Existing goals take
# the day they were created.
#
# sip_mandate_pauses: when a mandate was paused and resumed. Instalments falling inside a
# pause were never debited, so they are never offered for the ledger; before this, resuming a
# mandate offered every month it had been paused. A mandate already paused is taken to have
# been paused since its last update.
GOAL_AS_OF_AND_SIP_PAUSES_SQL = """
ALTER TABLE goals ADD COLUMN IF NOT EXISTS amount_as_of DATE;
UPDATE goals SET amount_as_of = (created_at AT TIME ZONE 'Asia/Kolkata')::date WHERE amount_as_of IS NULL;
ALTER TABLE goals ALTER COLUMN amount_as_of SET DEFAULT CURRENT_DATE;
ALTER TABLE goals ALTER COLUMN amount_as_of SET NOT NULL;
CREATE TABLE IF NOT EXISTS sip_mandate_pauses (
    id BIGSERIAL PRIMARY KEY,
    mandate_id BIGINT NOT NULL REFERENCES sip_mandates(id) ON DELETE CASCADE,
    paused_from DATE NOT NULL,
    resumed_on DATE,
    CHECK (resumed_on IS NULL OR resumed_on >= paused_from)
);
CREATE INDEX IF NOT EXISTS idx_sip_mandate_pauses_mandate ON sip_mandate_pauses (mandate_id);
INSERT INTO sip_mandate_pauses (mandate_id, paused_from)
SELECT m.id, (m.updated_at AT TIME ZONE 'Asia/Kolkata')::date FROM sip_mandates m
WHERE NOT m.active AND NOT EXISTS (SELECT 1 FROM sip_mandate_pauses p WHERE p.mandate_id = m.id);
"""

NEWS_ARTICLES_SQL = """
CREATE TABLE IF NOT EXISTS news_articles (
    id VARCHAR(32) PRIMARY KEY,
    title TEXT NOT NULL,
    summary TEXT,
    source VARCHAR(64) NOT NULL,
    url TEXT NOT NULL,
    category VARCHAR(32) NOT NULL,
    region VARCHAR(16) NOT NULL,
    published_at TIMESTAMPTZ NOT NULL,
    sentiment VARCHAR(16) NOT NULL DEFAULT 'neutral',
    keywords TEXT[] DEFAULT '{}',
    title_signature VARCHAR(16),
    fetched_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_news_published ON news_articles (published_at DESC);
CREATE INDEX IF NOT EXISTS idx_news_category_pub ON news_articles (category, published_at DESC);
CREATE INDEX IF NOT EXISTS idx_news_title_sig ON news_articles (title_signature, published_at DESC);
"""

# The news ingest's rules (grill report 2026-10-15), applied to the rows stored before
# them. Targeted, not a TRUNCATE: rows the new rules would still accept are kept, and the
# app relabels them on its next sweep (classifier_version 0 is "never classified by the
# current rules"). Touches news_articles only.
NEWS_RULES_CLEANUP_SQL = r"""
ALTER TABLE news_articles ADD COLUMN IF NOT EXISTS cluster_id VARCHAR(32);
ALTER TABLE news_articles ADD COLUMN IF NOT EXISTS feed VARCHAR(64);
ALTER TABLE news_articles ADD COLUMN IF NOT EXISTS date_only BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE news_articles ADD COLUMN IF NOT EXISTS classifier_version SMALLINT NOT NULL DEFAULT 0;
CREATE INDEX IF NOT EXISTS idx_news_cluster ON news_articles (cluster_id);

-- Google News: redirect links through Google, misattributed to "Google News", other
-- outlets' headlines as summaries, India edition. Both feeds are gone.
DELETE FROM news_articles
WHERE url LIKE 'https://news.google.com/%' OR source IN ('Google News', 'Google News India');

-- Sources no longer configured: Moneycontrol (frozen since April 2024) and the Financial
-- Times (hard paywall). The Fed's press_all feed is replaced by press_monetary plus
-- speeches; its non-monetary releases (enforcement actions, merger orders) go with it.
DELETE FROM news_articles WHERE source IN ('Moneycontrol', 'Financial Times');
DELETE FROM news_articles
WHERE source = 'Federal Reserve'
  AND url LIKE '%/newsevents/pressreleases/%'
  AND url NOT LIKE '%/newsevents/pressreleases/monetary%';

-- RBI routine operations, which the feed's exclusion list now drops (a snapshot of
-- news_service.RBI_ROUTINE_TITLE_PATTERNS as of this migration).
DELETE FROM news_articles
WHERE source = 'Reserve Bank of India'
  AND title ~* '^Money Market Operations|Auction Result|^Result of |^Detailed Result|^RBI to conduct |T-Bill|Treasury Bills?|Redemption Price|^Premature Redemption|^Conversion/Switch|^Auction of |^Underwriting Auction|^(Weekly Statistical Supplement|Reserve Money|Money Supply)|Monetary Penalty|Certificate of Registration|Section 35 ?A|^Lending and Deposit Rates';

-- RBI sends naive IST times, which the old parser read as UTC: every RBI row is 5h30m
-- ahead of the truth. Shifted before the future-date rule below, so they are corrected
-- rather than deleted. `feed IS NULL` marks a row this migration has not finished with
-- (it sets feed last), so a re-run cannot shift a row twice.
UPDATE news_articles SET published_at = published_at - interval '5 hours 30 minutes'
WHERE source = 'Reserve Bank of India' AND feed IS NULL;

-- Dated more than the clock-skew tolerance after we fetched it: a wrong date.
DELETE FROM news_articles WHERE published_at > fetched_at + interval '10 minutes';

-- The owner's 30-day window.
DELETE FROM news_articles WHERE published_at < now() - interval '30 days';

-- What the new columns mean for the rows that remain: each is a story of its own, and
-- came from the one feed its source had.
UPDATE news_articles SET cluster_id = id WHERE cluster_id IS NULL;
UPDATE news_articles SET feed = CASE source
    WHEN 'Federal Reserve' THEN 'Fed: Monetary policy'
    WHEN 'Reserve Bank of India' THEN 'RBI: Press releases'
    WHEN 'Livemint' THEN 'Livemint: Markets'
    WHEN 'MarketWatch' THEN 'MarketWatch: Top stories'
END
WHERE feed IS NULL;
"""

# holding_transactions.scheduled_date: the instalment date a SIP-mandate row records (its
# trade date is the NAV date, which a holiday or a NAV gap can push days later). Pending
# instalments used to be matched by trade date within a week of the schedule, so a NAV gap
# longer than that re-offered an instalment after every confirm, and nothing in the database
# stopped two confirms writing the same month twice. Rows generated before this carry the date
# in their note ("SIP mandate #N, scheduled YYYY-MM-DD"); the first such row per (mandate,
# date) takes it, so the unique index can always be built even where a month was already
# written twice (the later copy stays visible, untouched, for the owner to delete).
SIP_SCHEDULED_DATE_SQL = """
ALTER TABLE holding_transactions ADD COLUMN IF NOT EXISTS scheduled_date DATE;
DO $$
DECLARE
    r RECORD;
    d DATE;
BEGIN
    FOR r IN
        SELECT id, sip_mandate_id, substring(notes from 'scheduled ([0-9]{4}-[0-9]{2}-[0-9]{2})') AS s
        FROM holding_transactions
        WHERE sip_mandate_id IS NOT NULL AND deleted_at IS NULL AND scheduled_date IS NULL
        ORDER BY id
    LOOP
        CONTINUE WHEN r.s IS NULL;
        BEGIN
            d := r.s::date;
        EXCEPTION WHEN others THEN
            CONTINUE;
        END;
        IF NOT EXISTS (SELECT 1 FROM holding_transactions
                       WHERE sip_mandate_id = r.sip_mandate_id AND scheduled_date = d AND deleted_at IS NULL) THEN
            UPDATE holding_transactions SET scheduled_date = d WHERE id = r.id;
        END IF;
    END LOOP;
END $$;
CREATE UNIQUE INDEX IF NOT EXISTS uq_htxn_mandate_instalment
    ON holding_transactions (sip_mandate_id, scheduled_date)
    WHERE deleted_at IS NULL AND sip_mandate_id IS NOT NULL AND scheduled_date IS NOT NULL;
"""

# Every TER write is logged and journaled, so one that went wrong can be put back exactly.
# Before this, a TER write that replaced a month (an "authoritative" one) deleted every
# stored day the incoming batch did not repeat, with no record of what was there: a short
# or misread download would have erased good history beyond recovery, and on 2026-11-22
# there was no database backup either. See queries.write_ter_history.
#
# ter_write_log keeps one row per write for good (it is small): what was asked, what the
# guard measured, what was done. The journals hold the rows themselves and are pruned to
# the most recent writes; journal_kept says whether a write can still be undone.
TER_WRITE_JOURNAL_SQL = """
CREATE TABLE IF NOT EXISTS ter_write_log (
    write_id BIGSERIAL PRIMARY KEY,
    written_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    label TEXT,
    -- 'authoritative' (replace the days the batch spans) or 'merge' (add and correct only).
    requested_mode TEXT NOT NULL,
    -- What actually happened: 'authoritative', 'merge' (incl. a downgraded authoritative),
    -- or 'refused' (nothing written).
    applied_mode TEXT NOT NULL,
    schemes INTEGER,
    incoming_days INTEGER,
    stored_days INTEGER,
    added_days INTEGER,
    changed_days INTEGER,
    -- Stored days the batch does not repeat: deleted by an authoritative write, kept by a merge.
    unrepeated_days INTEGER,
    removed_days INTEGER,
    max_removed_per_scheme INTEGER,
    rows_written INTEGER,
    reason TEXT,
    journal_kept BOOLEAN NOT NULL DEFAULT true,
    undone_at TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS ter_history_journal (
    write_id BIGINT NOT NULL REFERENCES ter_write_log (write_id) ON DELETE CASCADE,
    -- 'removed': a row the write deleted. 'inserted': a row the write put in its place.
    kind TEXT NOT NULL CHECK (kind IN ('removed', 'inserted')),
    scheme_code BIGINT NOT NULL,
    ter_date DATE NOT NULL,
    valid_to DATE,
    base_expense_ratio_pct DOUBLE PRECISION,
    brokerage_cost_pct DOUBLE PRECISION,
    transaction_cost_pct DOUBLE PRECISION,
    statutory_levies_pct DOUBLE PRECISION,
    total_ter_pct DOUBLE PRECISION,
    source_url TEXT
);
CREATE INDEX IF NOT EXISTS idx_ter_history_journal_write ON ter_history_journal (write_id, kind);
-- A scheme's current-TER fields as they were before a write promoted newer ones.
CREATE TABLE IF NOT EXISTS ter_current_journal (
    write_id BIGINT NOT NULL REFERENCES ter_write_log (write_id) ON DELETE CASCADE,
    scheme_code BIGINT NOT NULL,
    expense_ratio DOUBLE PRECISION,
    ter_base_expense_ratio DOUBLE PRECISION,
    ter_brokerage_cost_pct DOUBLE PRECISION,
    ter_transaction_cost_pct DOUBLE PRECISION,
    ter_statutory_levies_pct DOUBLE PRECISION,
    ter_status TEXT,
    ter_source TEXT,
    ter_source_url TEXT,
    ter_as_of_date DATE
);
CREATE INDEX IF NOT EXISTS idx_ter_current_journal_write ON ter_current_journal (write_id);
"""

# Schemes still labelled with an old parser's "Other" although they hold a real reinvestment
# ISIN of their own: the parser's strongest evidence of IDCW (see amfi_sync's
# _HISTORY_PROVES_IDCW, which now applies it as history arrives). On 2026-11-23 this was five
# closed UTI FTIF Series XVII-VI dividend options (126630, 126631, 126634, 126635, 126636);
# no live scheme matched. A repeated main ISIN or a placeholder is not evidence, so
# PineBridge's two Bonus options keep "Other".
OTHER_WITH_REINVESTMENT_ISIN_SQL = r"""
UPDATE schemes SET option_type = 'IDCW', option_source = 'isin'
WHERE option_type = 'Other'
  AND isin_reinvestment ~ '^INF[A-Z0-9]{9}$'
  AND isin_reinvestment IS DISTINCT FROM isin;
"""

# The API's backfill checkpoints, "this month / chunk is done" markers for its own TER and NAV
# backfills. Both histories are Dagster partitions now (app/orchestration/), whose status is
# the record, so nothing reads or writes this table. On 2026-11-23 it held 101 TER months, all
# done (registered in Dagster as stored before this ran), and 53 rows of the NAV chunk backfill
# Dagster replaced on 22 Nov. Bookkeeping only: no NAV, TER or scheme data was in it.
DROP_SYNC_CHECKPOINT_SQL = """
DROP TABLE IF EXISTS sync_checkpoint;
"""

# Unclaimed, bonus and legacy (Retail/Institutional) plans, which are not peers of the fund
# they belong to (app/plan_variant.py). Labelled here only where the stored name already says
# so -- 58 unclaimed plans kept AMFI's old full names. The rest learn it from the next file
# that names them: the history report's full name (the 06:00 NAV-history run) or
# amfi_sync.backfill_plan_variants for plans that have since closed.
SCHEME_PLAN_VARIANT_SQL = (
    "ALTER TABLE schemes ADD COLUMN IF NOT EXISTS plan_variant TEXT;\n"
    "UPDATE schemes SET plan_variant = CASE\n"
    + "".join(f"    WHEN scheme_name ~* '{rx}' THEN '{v}'\n" for v, rx in plan_variant.SQL_RULES)
    + "  END\nWHERE plan_variant IS NULL AND ("
    + " OR ".join(f"scheme_name ~* '{rx}'" for _, rx in plan_variant.SQL_RULES)
    + ");\n"
)

# Unit splits and face-value changes as RECORDS, with nav_history kept exactly as AMFI
# publishes it. Until now the split normaliser rewrote every NAV before a split in place, so
# the stored history of every fund that ever split stopped matching AMFI's (23 to 262 funds on
# any one day, measured 2026-11-24), and a wrong detection multiplied years of real NAVs with
# no record of the original. Now:
#   * nav_split_events -- one row per split: the two NAVs either side, the measured ratio,
#     and whether it is applied. 'review' is a jump that looks like a split but is not clean
#     enough to apply on its own (a long silence, a segregated portfolio's payout); a person
#     decides. A decided row is never overwritten by detection.
#   * nav_split_factors -- per fund, each stretch of dates and the factor that puts its NAVs
#     on today's unit basis: the product of the ratios of every applied split after it.
#   * nav_adjusted -- nav_history with that factor applied: what every return is computed
#     from. raw_nav beside it is AMFI's figure.
# `ratio` is the measured one (new NAV / previous positive NAV), the convention the
# normaliser used, so a fund's adjusted series reads exactly as its rewritten one did.
NAV_SPLIT_EVENTS_SQL = """
CREATE TABLE IF NOT EXISTS nav_split_events (
    scheme_code BIGINT NOT NULL,
    -- The first NAV on the new unit basis.
    split_date DATE NOT NULL,
    prev_nav_date DATE NOT NULL,
    prev_nav DOUBLE PRECISION NOT NULL CHECK (prev_nav > 0),
    nav DOUBLE PRECISION NOT NULL CHECK (nav > 0),
    -- nav / prev_nav: what every earlier NAV is multiplied by.
    ratio DOUBLE PRECISION NOT NULL CHECK (ratio > 0),
    -- The clean factor (10, 1/100, ...) the ratio matched.
    nominal_factor DOUBLE PRECISION,
    status TEXT NOT NULL CHECK (status IN ('applied', 'review', 'rejected')),
    source TEXT NOT NULL DEFAULT 'auto' CHECK (source IN ('auto', 'manual', 'restore')),
    reason TEXT,
    detected_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    decided_at TIMESTAMPTZ,
    PRIMARY KEY (scheme_code, split_date)
);
CREATE OR REPLACE VIEW nav_split_factors AS
SELECT scheme_code,
       COALESCE(lag(split_date) OVER (PARTITION BY scheme_code ORDER BY split_date), '-infinity'::date) AS valid_from,
       split_date AS valid_to,
       exp(sum(ln(ratio)) OVER (PARTITION BY scheme_code ORDER BY split_date DESC
                                ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)) AS factor
FROM nav_split_events
WHERE status = 'applied';
CREATE OR REPLACE VIEW nav_adjusted AS
SELECT n.scheme_code, n.nav_date, n.nav AS raw_nav,
       CASE WHEN f.factor IS NULL THEN n.nav ELSE n.nav * f.factor END AS nav
FROM nav_history n
LEFT JOIN nav_split_factors f
  ON f.scheme_code = n.scheme_code AND n.nav_date >= f.valid_from AND n.nav_date < f.valid_to;
"""

# Putting AMFI's own figures back where the old split normaliser rewrote them in place
# (app/sync/nav_restore.py). AMFI's history is read one day at a time; only rows whose stored
# NAV differs from AMFI's are staged. Each fund is then restored in one transaction that must
# leave its split-adjusted series exactly as it read before, or it rolls back and waits for a
# person. Every value overwritten is kept in nav_restore_log, beside AMFI's, for good.
NAV_RESTORE_SQL = """
CREATE TABLE IF NOT EXISTS nav_restore_days (
    day DATE PRIMARY KEY,
    status TEXT NOT NULL CHECK (status IN ('done', 'no_data', 'failed')),
    amfi_rows INTEGER,
    -- Stored, and different from AMFI's figure: staged.
    differing INTEGER,
    -- In AMFI's report, not stored: counted only; filling gaps is the history backfill's job.
    missing INTEGER,
    error TEXT,
    fetched_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS nav_restore_staging (
    scheme_code BIGINT NOT NULL,
    nav_date DATE NOT NULL,
    stored_nav DOUBLE PRECISION,
    amfi_nav DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (scheme_code, nav_date)
);
CREATE TABLE IF NOT EXISTS nav_restore_schemes (
    scheme_code BIGINT PRIMARY KEY,
    status TEXT NOT NULL CHECK (status IN ('ready', 'mismatch', 'applied')),
    rows_staged INTEGER NOT NULL,
    -- Differences by kind: a clean split factor (the normaliser's rewrite), a small one
    -- (AMFI corrected the figure later), anything else.
    split_scaled INTEGER NOT NULL,
    corrected INTEGER NOT NULL,
    other INTEGER NOT NULL,
    splits_found INTEGER NOT NULL,
    -- Rows whose split-adjusted NAV would read differently after the restore.
    mismatches INTEGER NOT NULL,
    sample JSONB,
    checked_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    applied_at TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS nav_restore_log (
    scheme_code BIGINT NOT NULL,
    nav_date DATE NOT NULL,
    stored_nav DOUBLE PRECISION,
    amfi_nav DOUBLE PRECISION NOT NULL,
    restored_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (scheme_code, nav_date, restored_at)
);
"""

# The Overview's asset-class lines as one stored daily index per class (app/db/asset_class_index.py),
# rebuilt after each sync: every fund counts from its first month, equal-weighted at the start of
# each month and chain-linked, so any window is a ratio of two levels. Derived entirely from
# nav_adjusted; dropping every row loses nothing but the time to rebuild it.
ASSET_CLASS_INDEX_SQL = """
CREATE TABLE IF NOT EXISTS asset_class_index (
    plan_key TEXT NOT NULL,
    option_key TEXT NOT NULL,
    asset_class TEXT NOT NULL,
    nav_date DATE NOT NULL,
    level DOUBLE PRECISION NOT NULL,
    -- Funds that published a NAV that day, of the month's basket.
    funds_priced INTEGER NOT NULL,
    basket INTEGER NOT NULL,
    PRIMARY KEY (plan_key, option_key, asset_class, nav_date)
);
"""

# The Categories tab's leadership chart: each category's index, built the same way as the asset
# classes' (app/db/asset_class_index.py), kept at month ends only -- the chart compares whole
# months, quarters and years. `level` is at the month's last NAV (to date for the current one).
CATEGORY_INDEX_SQL = """
CREATE TABLE IF NOT EXISTS category_index_monthly (
    plan_key TEXT NOT NULL,
    option_key TEXT NOT NULL,
    asset_class TEXT NOT NULL,
    category TEXT NOT NULL,
    month DATE NOT NULL,
    level DOUBLE PRECISION NOT NULL,
    -- Funds in the month's basket.
    funds INTEGER NOT NULL,
    PRIMARY KEY (plan_key, option_key, asset_class, category, month)
);
"""

MIGRATIONS = [
    ("0001_baseline", BASELINE_SQL),
    ("0002_holdings_core", HOLDINGS_CORE_SQL),
    ("0003_holdings_targets", HOLDINGS_TARGETS_SQL),
    ("0004_holdings_planning", HOLDINGS_PLANNING_SQL),
    ("0005_ter_change_points", TER_CHANGE_POINTS_SQL),
    ("0006_scheme_reinvestment_isin", SCHEME_REINVESTMENT_ISIN_SQL),
    ("0007_scheme_field_provenance", SCHEME_FIELD_PROVENANCE_SQL),
    ("0008_scheme_riskometer", SCHEME_RISKOMETER_SQL),
    ("0009_amfi_fund_snapshot", AMFI_FUND_SNAPSHOT_SQL),
    ("0010_goal_as_of_sip_pauses", GOAL_AS_OF_AND_SIP_PAUSES_SQL),
    ("0011_news_articles", NEWS_ARTICLES_SQL),
    ("0012_news_rules_cleanup", NEWS_RULES_CLEANUP_SQL),
    ("0013_sip_scheduled_date", SIP_SCHEDULED_DATE_SQL),
    ("0014_ter_write_journal", TER_WRITE_JOURNAL_SQL),
    ("0015_other_to_idcw_by_isin", OTHER_WITH_REINVESTMENT_ISIN_SQL),
    ("0016_drop_sync_checkpoint", DROP_SYNC_CHECKPOINT_SQL),
    ("0017_scheme_plan_variant", SCHEME_PLAN_VARIANT_SQL),
    ("0018_nav_split_events", NAV_SPLIT_EVENTS_SQL),
    ("0019_nav_restore", NAV_RESTORE_SQL),
    ("0020_asset_class_index", ASSET_CLASS_INDEX_SQL),
    ("0021_category_index", CATEGORY_INDEX_SQL),
]


def _applied_versions(recorded: set) -> set:
    """Every version up to and including the recorded head counts as applied.

    alembic_version holds a single row -- the head -- so before a second
    migration existed, "applied" was just {head}, and every migration *below*
    head looked unapplied and re-ran on each startup. That only went unnoticed
    because the baseline is all IF NOT EXISTS. MIGRATIONS is ordered, so the
    head's position defines the applied prefix."""
    order = [v for v, _ in MIGRATIONS]
    heads = [order.index(v) for v in recorded if v in order]
    if not heads:
        if recorded:
            # A head this code does not know: the database is newer than the code (an
            # entry was removed, renamed, or the checkout is older). Treating that as
            # "nothing applied" would re-run every migration against live data,
            # including 0005's rewrite of ter_history. Refuse instead.
            raise RuntimeError(
                f"Unknown schema head {sorted(recorded)}: not in this code's MIGRATIONS. "
                "Restore the missing migration entry rather than re-running every migration."
            )
        return set()
    return set(order[: max(heads) + 1])


def run_migrations() -> None:
    con = get_connection()
    try:
        con.execute(
            "CREATE TABLE IF NOT EXISTS alembic_version (version_num VARCHAR(32) PRIMARY KEY)"
        )
        recorded = {r[0] for r in con.execute("SELECT version_num FROM alembic_version").fetchall()}
        applied = _applied_versions(recorded)
        for version, sql in MIGRATIONS:
            if version in applied:
                continue
            # One transaction per migration, recording its version inside it: a migration
            # either lands whole with its version or not at all, and one that fails leaves
            # the earlier ones recorded instead of re-running them on the next start.
            con.begin()
            try:
                con.execute(sql)
                con.execute("DELETE FROM alembic_version")
                con.execute("INSERT INTO alembic_version (version_num) VALUES (%s)", (version,))
                con.commit()
            except Exception:
                con.rollback()
                raise
            logger.info("Applied schema migration %s", version)
        con.execute("DROP TABLE IF EXISTS data_quality_snapshot")
        # Normally the loop has already recorded the head (or nothing was due). Only an old
        # multi-row table needs collapsing to the single head row -- and that rewrite is one
        # transaction: this used to run DELETE then INSERT on every start, outside any
        # transaction, so a crash between the two left the table empty and the next start
        # re-ran every migration, 0005's rewrite of ter_history included.
        head = MIGRATIONS[-1][0]
        recorded = {r[0] for r in con.execute("SELECT version_num FROM alembic_version").fetchall()}
        if recorded != {head}:
            con.begin()
            try:
                con.execute("DELETE FROM alembic_version")
                con.execute("INSERT INTO alembic_version (version_num) VALUES (%s)", (head,))
                con.commit()
            except Exception:
                con.rollback()
                raise
    finally:
        con.close()
