"""App-wide settings, read from environment variables.

DATABASE_URL points at this backend's own PostgreSQL database -- the
application's sole database. It replaced DB_PATH (a local SQLite file) on
2026-09-12; see docker-compose.yml's postgres service for the measured reasons
that switch happened, and db/connection.py for what changed in the code. The
lineage before that was DuckDB, then SQLite; both are gone, see git history.

ENABLE_SYNC_DAEMON defaulted to False through Phase 8 of the migration --
not because of any cross-process contention (this backend has always been
the only writer of its own database) but for a different, practical reason
found the hard way: the daemon's startup catch-up
(app.sync.scheduler.catch_up(), possibly a real, long-running
historical backfill against the live AMFI servers) runs unconditionally on
every app startup -- actively disruptive during iterative development,
where the container gets rebuilt many times an hour: it made the whole
backend unresponsive (even /api/health timing out) for minutes after an
ordinary rebuild.

**Now defaults to True** -- normal usage no longer means "rebuild the
container every few minutes" the way active migration development did, so
the disruption this was guarding against no longer applies day-to-day.
Override to False in docker-compose.yml for a throwaway read-only
exploration session if needed.

AMFI_* URLs and TZ still reuse the same env var NAMES docker-compose.yml
already defines -- pydantic-settings matches field names to env vars
case-insensitively by default, so `tz` already reads `TZ` with no extra
aliasing needed.
"""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore", case_sensitive=False)

    # Compose sets DATABASE_URL from .env (the app's own role and its password). The
    # default names the compose host and that role but carries no password, so a run
    # without DATABASE_URL fails at the first connect instead of guessing one.
    database_url: str = "postgresql://mf_app@postgres:5432/mutual_funds"
    tz: str = "Asia/Kolkata"
    amfi_download_page: str = "https://www.amfiindia.com/net-asset-value/nav-download"
    amfi_history_url: str = "https://portal.amfiindia.com/DownloadNAVHistoryReport_Po.aspx"
    amfi_daily_url: str = "https://portal.amfiindia.com/spages/NAVAll.txt"
    enable_sync_daemon: bool = True
    enable_news_daemon: bool = True
    # The API's watcher for data changed by another process (a Dagster run): it clears the
    # API's caches when it sees one (db/connection.py, "Data version"). Off only in tests.
    enable_data_version_watcher: bool = True
    # Automatic holdings ledger backups (services/holdings_autobackup.py): the folder as the
    # backend sees it (compose bind-mounts HOLDINGS_BACKUP_DIR from the host there), the same
    # folder as the owner sees it (shown on the Holdings page), how often a change is looked
    # for, and how many copies are kept. Off only in tests.
    enable_holdings_autobackup: bool = True
    holdings_backup_dir: str = "/holdings-backups"
    holdings_backup_host_dir: str = ""
    holdings_backup_every_s: int = 120
    holdings_backup_keep: int = 60
    # Dagster (app/services/dagster.py): its GraphQL API as the API reaches it inside Docker,
    # and its UI as the browser reaches it, for Data Management's links.
    dagster_graphql_url: str = "http://dagster-webserver:3000/graphql"
    dagster_ui_url: str = "http://localhost:3001"
    amfi_ssl_insecure: bool = False
    admin_token_optional: bool = False
    admin_token: str = ""
    # Hostnames the API answers to (core/request_guard.py), comma-separated: the browser's
    # two spellings of this machine, and the compose name the Next proxy and healthchecks use.
    allowed_hosts: str = "localhost,127.0.0.1,backend"

    @property
    def admin_auth_required(self) -> bool:
        return not self.admin_token_optional

    @property
    def admin_token_configured(self) -> bool:
        return bool(self.admin_token)


settings = Settings()


def product_flags() -> dict:
    """Public flag map for /api/meta/status. Never includes ADMIN_TOKEN."""
    return {
        "admin_auth_required": bool(settings.admin_auth_required),
        "admin_token_configured": bool(settings.admin_token_configured),
        "amfi_ssl_insecure": bool(settings.amfi_ssl_insecure),
    }


def amfi_ssl_context():
    import ssl

    ctx = ssl.create_default_context()
    if settings.amfi_ssl_insecure:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx
