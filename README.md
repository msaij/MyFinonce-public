# myFinonce

A self-hosted dashboard for Indian mutual funds, built on official AMFI data. Screen and compare funds, backtest SIPs, analyse risk, and track your own portfolios. It also covers live NSE IPOs and everyday financial calculators.

> Analysis software, not investment advice. myFinonce is not a SEBI-registered adviser.

## What's inside

The left menu is grouped the same way as this list. Pages carry no title of their own; the menu shows where you are.

A bar across the top of every page holds the **market holiday tile**: a dot for the stock market right now (green trading, grey closed, red holiday, amber when the market trades but banks and settlement are shut, which is not a mutual-fund business day) and the next holiday on NSE's calendar. Hover over it for the next few closures.

### Tools
| Route | What it does |
|---|---|
| `/calculator` | **Calculator** — order of operations, brackets, powers and roots, phone-style percent, memory, and quick percentages and GST. A **Notes** box beside it saves itself in your browser as you type, with ten steps of undo and redo.<br>**Loans** — up to eight loans of nine kinds (home, car, two-wheeler, education, personal, gold, loan against property, card EMI, other), each with its EMI, total interest, charts and full schedule by calendar or financial year, with CSV export. A loan can be paid out in stages, with pre-EMI interest or a moratorium; quoted at a flat rate (shown at its reducing-balance equivalent); interest-only; or floating, with rate changes that move the EMI or the end date. Prepayments can be monthly, yearly, a yearly EMI step-up or one-time, each reducing the tenure or the EMI. Fees, GST and no-cost EMIs fold into an all-in rate. A loan already running shows where it stands today, and the financial-year view adds the old-regime tax deductions (24(b) and 80C for a home loan, 80E for an education loan). **All loans** adds them up: what is due this month and owed in all, EMIs against take-home pay, and a payoff plan that puts extra money into the highest-rate or smallest loan first.<br>**News** — a financial news feed beside the calculator, from 20 public RSS feeds across 16 sources (RBI, SEBI, the Federal Reserve, ECB, Bank of England, BIS, Livemint, the Economic Times, CNBC, BBC and others), filterable by category and searchable, with each source's freshness shown.<br>The page's top bar also shows the USD → INR rate and IBJA's Gold 999 and Silver 999 rates. |

### Stock Market
| Route | What it does |
|---|---|
| `/nse-ipo` | **NSE IPO** — current and upcoming public issues, live from nseindia.com. Each issue has full issue information, bid details (NSE only and all exchanges), demand graph and demand data. A "take a chance?" read of bidding demand covers subscription by investor category, issue size, fresh issue vs offer for sale, minimum application and timing. An SME issue, for which NSE publishes no institution or HNI figures, is read on its overall subscription against higher bars (100x strong, 25x healthy), and its minimum application is the two lots an individual must bid. **Nothing from NSE is stored** anywhere. |

### Mutual Funds
| Route | What it does |
|---|---|
| `/` | **Overview** — market pulse by asset class, fund houses scored against their peers, category matrix, alpha leaders and laggards, a risk-reward quadrant, category rotation, an **All Funds** table of every scheme, and **Compare & Simulate**: up to eight funds side by side, plus SIP and lumpsum backtests (XIRR, CAGR, Sharpe, max drawdown). |
| `/holdings` | **Holdings** — your own portfolios, entered transaction by transaction. Shows value, total gain (with how long the money behind it has been invested, and what the same money would have made in each fund's category average), what the money is earning now, XIRR, the 1-day change and the last 2, 7 and 10 business days against peers, a month-by-month record, allocation, risk, stress tests, SIPs and goals. |
| `/screener` | **Scheme Screener** — filter and rank the whole scheme universe, with CSV export. |
| `/quant` | **Quantitative MF Analysis** — one fund over the date window, in four tabs. **Summary**: where it stands among its peers (the Overview's ranking) and the key numbers. **Risk**: ratios, the worst fall and its recovery, daily loss thresholds, and how it came through past crises. **Versus benchmark**: beta, alpha, capture and, for equity funds, style tilts. **Costs**: expense ratio and Direct against Regular fee drag. IDCW plans are flagged, with a link to the Growth plan. |
| `/admin` | **Data Management** — one page: health at a glance (NAV freshness, NAV history, last full refresh, data audit, database size); the jobs, each with its last run, result and Run button (and, once Dagster runs the schedule, a link to its runs there), with the last full refresh step by step; the NAV history as Dagster records it (days stored, missing or failed, a running backfill, and a button that fetches the missing days); coverage of live schemes; the row-level data audit; and, folded away, the scheduler setting, the TER history as Dagster records it (months stored, and a button that fetches any missing) and the factor proxy funds. Run logs are in Dagster. |
| `/scheme/[code]` | Single-fund page, reached from search and tables. |

The date range and the plan (Direct/Regular) and option (Growth/IDCW) filters are shared across the mutual-fund pages and kept in the URL.

## Data sources

- **AMFI** — daily NAVs and full NAV history (every day since April 2006), Total Expense Ratios from AMFI's TER disclosure (each month downloaded whole from the portal's own export and checked against its API before use), and fund-performance data (AUM, official benchmark returns, riskometer, and the Direct/Regular NAVs that identify a scheme's plan).
- **NSE** — public-issue data, fetched live when you open the NSE IPO page and never saved. Also the market holiday calendar (trading and settlement holidays), which the backend holds in memory for 12 hours and never writes to disk.
- **IBJA** — the Tools page's Gold 999 and Silver 999 benchmark rates, read by the backend from ibjarates.com and held in memory for 15 minutes.
- **News feeds** — 20 public RSS feeds from 16 sources, read by the backend every 20 minutes; articles are kept for 30 days.
- **You** — Holdings transactions, stored only in your local database.
- **USD → INR rate** — the Tools page's rate tile is fetched by your browser, not the backend: from Coinbase (`api.coinbase.com`), falling back to ExchangeRate-API (`open.er-api.com`), about once a minute while the page is visible. Only the currency pair is requested, but like any website those providers see your IP address and browser.

## Keeping the data correct

The background sync keeps the database current on its own:

| When | What |
|---|---|
| 00:05 | **Full refresh** (about 3 minutes): today's NAVs, any missed days, a re-check of the last 30 days of NAVs against AMFI's history report (one request per day, about 1.5 minutes, mostly waiting on AMFI), unit-split detection, plan/option/riskometer/AUM from AMFI's fund-performance feed, the performance-table rebuild (about 45 seconds), the asset-class index (all history, about 3 minutes; the 10:30 and 23:30 syncs rebuild only their recent window) and the data audit. Then **official TER** as its own job (about 2 minutes, most of it AMFI's portal). In Dagster the two are one run of about 5 minutes. |
| 10:30 | NAVs. |
| 23:30 | Today's NAVs. |
| 06:00 | **NAV history**: the day that settled three days earlier (Dagster, below). |
| 07:00 on the 4th | **TER history**: the month that has just ended, once the nightly TER sync has stopped re-fetching it for late disclosures (Dagster, below). |
| Hourly, and at start | Catch-up for any run that was missed (a machine asleep at 00:05 still gets its refresh). |
| Every 20 minutes | News feeds. |
| Every 2 minutes | **Holdings ledger backup**, when the ledger has changed (see below). |

Everything downloaded is checked before it is stored, and a check that fails stores nothing rather than something wrong:

- **Downloads** must arrive whole, within a deadline, and be the report asked for (AMFI sometimes serves an HTML page instead).
- **Daily NAVs**: a file whose NAVs move implausibly en masse against the stored ones (the mark of a misread file) is refused whole. A file listing far fewer schemes than usual is stored, since merging can't remove anything, but reported as a failure so it is fetched again.
- **NAV history**: one day per request, every kind of scheme at once (Dagster, below). AMFI's answer is sorted into a report (checked for being cut off), its "No data found" page (believed only when said twice), or a refusal (asked again); rows dated outside the day are dropped; and a history report never overwrites what is stored about a scheme (its names carry the plan and option, unlike the daily file's), it only adds schemes and fills blanks. The one exception: an option stored as "Other" (an old parser's "could not tell") becomes IDCW when the report carries a real reinvestment ISIN of the scheme's own, which only an IDCW option is issued.
- **NAV corrections**: the nightly re-check writes only small corrections (under 2%). Larger differences are listed for a person to look at.
- **NAVs are stored exactly as AMFI publishes them.** Nothing the app computes is written back into them. A **unit split** or face-value change (a 10:1 ETF split, Rs 10 units consolidated into Rs 1000) steps the NAV by that factor overnight with no gain or loss, so it is recorded instead, in `nav_split_events`, and applied when NAVs are read: every return is computed from the `nav_adjusted` view, AMFI's NAV times the ratios of the splits after it. A jump is a candidate when it is a clean factor (2, 10, 100, ...) from the previous positive NAV, zero placeholders skipped. Each is decided by evidence, and only a change of unit size is applied: an error AMFI corrects the next day, a segregated portfolio's payout, a jump across more than 31 days without a NAV (or a small one across more than 10), and a halving or doubling in a debt fund that is not exactly a unit change (a credit write-down such as DHFL's in June 2019) are recorded as rejected, and AMFI's figures stand. **Unit splits** on Data Management lists every one with AMFI's NAVs either side and the reason; any can be applied or rejected by hand, and that decision is never overwritten.
- **Restoring AMFI's figures**: until 24 Nov 2026 splits were written into the stored NAVs. `python -m app.sync.nav_restore fetch|check|apply|status` (in the backend container) re-reads AMFI's history one day at a time, stages only the rows that differ, reports per fund, and restores a fund only when its split-adjusted series reads exactly as before; every value it replaces is kept in `nav_restore_log`.
- **TER**: each month's export must match the API's row count and every row of its first page, field by field. Every TER write is measured first: one that would rewrite an implausible share of the stored figures is refused, and one that would delete stored days only merges. Every write is logged and journaled, so the latest can be undone (`POST /api/admin/ter/undo-last-write`; the log is at `GET /api/admin/ter/writes`).
- **Fund-performance feed**: a day where any request failed is not used, and the AUM snapshot is never replaced by one much smaller than the one stored. A failed day shows as a failed step of the refresh on Data Management, and the coverage card counts riskometers lagging a week or more.
- **Data audit**: after every full refresh and TER sync, row-level checks name the rows that contradict themselves (an option against its ISIN, a Direct plan dearer than its Regular twin, history for a scheme that does not exist, a current TER that disagrees with its own TER history, a live plan whose NAV has not moved in 30 days, and more). Each run is kept, so "was this already wrong last week?" has an answer.

**Backups.** The Holdings ledger, the one thing AMFI can't give back, is backed up automatically. The backend checks every 2 minutes and, whenever the ledger has changed, writes a verified JSON copy into `HOLDINGS_BACKUP_DIR` (default `./holdings-backups`, which git ignores), keeping the newest 60. It never writes an empty ledger, so a wiped database can't crowd out the copies that would restore it. The Holdings page shows when the last copy was taken, and warns only if one fails. To restore, load a copy on the Holdings page of an empty ledger. Everything else in the database can be fetched from AMFI again; there is no database backup.

## How the numbers are calculated

The conventions every page shares, so two pages never disagree about the same fund. Each was checked against an independent recomputation from the raw NAVs.

- **Trailing returns** (1D to 10Y): from the fund's last NAV on or before the start date, AMFI's rule. 7D, 30D and 90D count days; **1Y, 3Y, 5Y and 10Y go back to the same calendar date**, so a leap day never moves the start. 3Y, 5Y and 10Y are cumulative in tables (and say so); the fund page shows the annualised rate beside them, and Compare shows 3Y annualised.
- **A window on the Overview or in Compare** starts from the last NAV on or before its first day, within an ordinary closure (10 days). A window opening on a weekend or holiday therefore includes the first trading day's move, and the Overview's tiles, Funds vs their peers, Categories and market trend give the same return as Compare.
- **Ranked over a window** (the Overview's tiles, Funds vs their peers, Categories) are only funds priced across all of it: from within 5 days of its first NAV date to within 5 days of its last, with no stretch of over 31 days without a NAV. A fund that launched, closed or went quiet inside the window has no return over it, and is counted as left out.
- **The asset-class lines** (Overview, Market) are a stored daily index per class, rebuilt after each sync: every fund counts from its first month-start, closed funds included; each month every fund is weighted equally by its NAV relative to the month's start, held through the month, and months chain on, so a window is the ratio of two levels. A fund-month moving over 10x either way is a figure AMFI got wrong (one published 102410.0 for a Rs 10 plan) and is left out. Checked against each class's funds' own 5-year returns: within 2 percentage points.
- **XIRR and CAGR** use a 365-day year, as Excel, CAMS/KFintech and AMC statements do, so a lump sum's CAGR equals its XIRR.
- **Peers**: a fund is ranked against its peer group (its SEBI category, made finer for index funds and ETFs by the index they track, and for thematic and overseas funds), its plan and its asset class, the same group on Funds vs their peers and in Compare. Category averages use Direct-Growth schemes only.
- **Unclaimed, bonus and legacy plans** are not peers. AMFI lists, beside a fund's own plans, plans holding unclaimed dividends and redemptions (often at a fixed NAV of 1000 or 10), bonus options, and the Retail and Institutional plans closed in 2012. Its daily file names them only by the fund's base name, so each is recognised from AMFI's Plan and Option columns or the history report's full name, and kept. They are left out of every ranking, median, peer average, the Screener and Overview, and stay findable in the full fund list with their label ("Invesco India Liquid Fund - Unclaimed plan").
- **Screener's Max TER** filters on the total TER the column shows.
- **Holdings 1-day change**: each fund's own latest NAV move, on the units held before it (units allotted at the latest NAV have not moved yet; units sold at it were held through it), plus any dividend paid inside that move, since the NAV falls by the dividend on the ex-date (record dividends on their ex-dividend date). Funds publish on different calendars, so on a weekend the tile adds equity funds' Thursday-to-Friday move to liquid funds' weekend accrual, and shows the dates it spans; a fund whose move covers more than one market session is marked "N market days". Nothing dated after today is used: liquid funds publish weekend NAVs on Friday, and they are not Friday's value.
- **Holdings risk**: your own time-weighted record, from the first day the portfolio held 5% of today's value (the page says so when that trims the start). Until there are 60 days of it, and for the factor regression when your days and the factor proxies' have too few in common, today's fund mix is replayed over the funds' own NAVs and labelled hypothetical.
- **Stress tests** (Holdings and the Quant page): the deepest fall from a running peak inside each crisis window, the peak counted from before the window, so a fund that rises through a crisis still shows its dips.
- **Query cost** is measured, not guessed: Postgres keeps per-statement totals in `pg_stat_statements` (read as the `mf` superuser: `SELECT * FROM pg_stat_statements ORDER BY total_exec_time DESC`).

## Privacy

Everything runs on your machine. The backend and frontend listen on `127.0.0.1` only, because the Holdings ledger is personal financial data and there is no login. The database lives in a local Docker volume. The backend's own requests (AMFI, NSE, IBJA and the news feeds) ask only for public data, but those sites see your IP address. NSE IPO data and the basic calculator's history stay in memory in your browser tab; the holiday calendar and bullion rates stay in the backend's memory. The Loans calculator's inputs (every loan entered, and the optional take-home pay) are kept in your browser's localStorage (`mf.calculator.loans.v2`, no expiry; the old EMI calculator's `mf.calculator.emi.v1` is read once to carry its loan over) so a refresh keeps them; they never leave the browser, but any other app served from the same address and port can read them.

## Stack

- **PostgreSQL 16**, in the Docker volume `indian-mutual-funds_pgdata`
- **FastAPI** backend at `http://localhost:8000`
- **Next.js 14** frontend at `http://localhost:3000`
- **Dagster**, UI at `http://localhost:3001`: runs the NAV and TER histories and, once the schedule is moved to it, the scheduled syncs, each run in a container of its own that is removed when it ends and is capped at 1.5 GB (the full refresh peaks near 800 MB, a NAV-history run near 300 MB). Its run history lives in its own `dagster` database on the same Postgres server, set to UTC: Dagster reads its timestamps as UTC, and written in the server's IST they sat 5.5 hours ahead, which hid every finished run from the Overview timeline.
- **Docker Compose**, with the project name pinned to `indian-mutual-funds` so the volume stays attached if the folder moves

## Run (Windows)

Docker Desktop must be running. The passwords and the admin token live in `.env` beside `docker-compose.yml`, never in the repository. Copy `.env.example` to `.env` and replace each `change-me` with a long random value; compose refuses to start without them.

```powershell
.\start.ps1
# or
docker compose up -d
```

Day-to-day jobs go through one script:

```powershell
.\scripts\dev.ps1 frontend       # after frontend changes: check, build, restart (~25s warm)
.\scripts\dev.ps1 backend        # after backend changes: restart, wait until healthy
.\scripts\dev.ps1 backend-image  # only when backend/requirements.txt changes
.\scripts\dev.ps1 db-role        # after changing a password in .env, or to rotate one
.\scripts\dev.ps1 backup         # just the Holdings ledger, as JSON, into Documents\MyFinonce-backups
.\scripts\dev.ps1 dagster        # build and (re)start the Dagster containers (needs DAGSTER_DB_PASSWORD in .env)
```

- The frontend's source is baked into its image. The image can't be built unless the type-check, lint and unit tests pass, because they run as a stage of the Docker build, in parallel with the compile. Each stage keeps its cache between builds, so only what changed is redone.
- The backend's source is mounted into its container, so a code change needs a restart, not a rebuild.
- `backend` and `backend-image` refuse to restart while a sync job is running, because that would kill it mid-write. Pass `-Force` to override.
- Dagster's code is baked into its own image (`backend/Dockerfile.dagster`). `dagster` has no such guard: a run in progress keeps its own container and the code it started with. The Dagster UI has no login and can start any job, so it listens on `127.0.0.1` only; its containers hold the Docker socket to start run containers.
- Writers of the app's data take turns through a Postgres advisory lock (`WRITE_LOCK`), so the backend and Dagster runs in other containers never write at the same time. A change written by a Dagster run reaches the API through a shared data version in the database: the API checks it every 5 seconds and drops its caches when it moves.

**NAV history in Dagster.** One asset, `nav_history`, partitioned by day from 1 April 2006: each day is one request to AMFI with no scheme type, which returns every open-ended, close-ended and interval scheme's NAV for that day (checked against the three per-type reports on ten days from 2006 to 2026: identical). A refused request is asked again after a growing pause, four times at most; "No data found" is believed only when AMFI says it twice in a row (weekends in the early years, holidays), and counted. A day's rows dated outside it are dropped.
- The `nav_history_recent` schedule fetches, at 06:00 IST each day, the day that settled three days earlier. Days still missing are fetched by a backfill: **Fetch the missing days** on Data Management, or Backfill on the `nav_history_day` job's page (both put the runs under that job's name on the Overview timeline; one launched from the asset's page shows as "Jobless asset materializations"). A backfill gives each run 15 days in one container. The catch-up's missed days and the nightly 30-day re-check fetch the same way, one day per request.
- A run of days stores every day that arrived and fails naming the ones that did not, so the range shows red; re-running it fetches them (re-fetching a stored day changes nothing). A run that fails is tried once more after a minute.
- At most five runs download at once (the `amfi_history` pool; change it live on the UI's Concurrency page), of six runs in all, so a nightly sync never waits behind a backfill. Storing takes turns through the write lock.
- When a backfill has finished and nothing has arrived for 15 minutes, `nav_history_finalize_sensor` records unit splits from the oldest changed day on, then rebuilds the performance table and the asset-class index from that day's month. Changes only to the last 30 days (the 06:00 settled day among them) start nothing: the nightly full refresh repairs and rebuilds those.

**TER history in Dagster.** One asset, `ter_history`, partitioned by month from June 2018, when AMFI's TER portal starts: each month is fetched whole from the portal's export, checked against its API, and stored through the same TER write guard and journal as the nightly sync. The `ter_history_settled` schedule stores, at 07:00 IST on the 4th, the month that has just ended. Missing or failed months are fetched by **Fetch the missing months** under Settings on Data Management, or Backfill on the `ter_history_month` job's page.
- One month per run, one run at a time: the `amfi_ter` pool is limited to 1 because the portal throttles, and the job's writes tag keeps it from running beside the nightly TER sync.
- A month the portal refused, or one that arrived with pages missing, fails, so it shows red; re-running it fetches it again (what arrived is kept, as a merge removes nothing).

**Scheduled syncs: the backend or Dagster.** The 00:05 full refresh, the 23:30 NAV sync and the hourly catch-up are defined in both, and exactly one runs them: whichever owns the schedule, a single setting switched under Settings on Data Management (or `POST /api/admin/sync/schedule-owner`). The other skips every tick, so moving the jobs, or moving them back, takes effect at the next slot with no deploy. In Dagster they are the jobs `full_refresh`, `nav_sync`, `ter_sync` and `catch_up`, the schedules `nightly_full_refresh` and `evening_nav_sync`, and the sensor `sync_catch_up` (hourly, and as soon as the daemon starts, so a machine that slept through 00:05 catches up when it wakes); its catch-up also retries a failed nightly TER fetch every 3 hours, and leaves tonight's NAVs to the 23:30 pass between 23:00 and 23:50. On waking, Dagster also runs each schedule's latest missed slot, so each automatic run asks again as it starts whether its work is still to do: a full refresh that has succeeded since 00:05, or any NAV-reading job since a NAV pass's slot, makes the late one end at once, as does AMFI's name not resolving within 2 minutes of the start (nothing is recorded, and the next hourly look tries again). Runs started by hand always run. `rebuild_performance_table` is there to run by hand, like the page's Rebuild button. The data audit has no job of its own: every full refresh and TER sync runs it, and so does the page's **Run audit now**. Once Dagster owns the schedule, the page's Run buttons (and Rebuild) start these Dagster jobs too, so every run is in one history there.
- Both run the same code (`app/sync/jobs.py`), so a job's progress, its record and the page's view of it are the same wherever it runs. To watch a run: in Dagster, its log shows a line as each step starts (with how long the last one took) and what AMFI's files held and what was stored; Data Management shows the current step, and each step's time once it ends. The backend's own log is `docker logs mf_backend`. Only one sync job runs at a time across both: the claim is a database lock held for the job's length, released by Postgres if the process running it dies, and the page shows a job running in Dagster as such.
- Page warming after a sync happens in the backend, which serves the pages: after a change made in Dagster, once no job is running.

**First run:** a fresh clone starts with an empty database. Open **Data Management** (`/admin`) and run the NAV and TER sync from its Jobs table, then start Dagster (`.\scripts\dev.ps1 dagster`) and click **Fetch the missing days** under NAV history and **Fetch the missing months** under Settings > TER history (about two minutes a month, one at a time). Admin actions need the `X-Admin-Token` header: paste `ADMIN_TOKEN` from `.env` into the box at the top of that page.

The backend logs in as `mf_app`, which owns the app's tables but is not a superuser. On a new volume, Postgres creates that role on its first start (`scripts/postgres-init/10-app-role.sh`).

> `docker compose down -v` deletes the database volume, including your Holdings ledger. Its automatic copies in `HOLDINGS_BACKUP_DIR` are outside the volume and stay.

## Tests

```powershell
.\scripts\dev.ps1 check                                   # frontend checks + backend pytest, deploys nothing
.\scripts\dev.ps1 test tests/test_holdings_planning.py    # some backend tests
```

## Layout

```
backend/app/         FastAPI app: routers/, services/, sync/ (scheduler, jobs), db/ (SQL, migrations),
                     AMFI, NSE and IBJA clients
backend/tests/       pytest suite (runs against a separate test database)
frontend/app/        Next.js pages, one folder per route
frontend/components/ page components (holdings/, calculator/, nse-ipo/, overview/, shared/ ...)
frontend/lib/        API clients and pure logic, with vitest tests beside them
scripts/             dev.ps1 (day-to-day jobs), postgres-init/
```
