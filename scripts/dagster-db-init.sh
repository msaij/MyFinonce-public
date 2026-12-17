#!/bin/sh
# Creates or updates Dagster's own login and database on the app's Postgres server, from
# the values in .env. Run by the one-shot dagster-db-init service (docker-compose.yml,
# profile "dagster") before the Dagster containers start, so it applies to a new database
# and an existing one alike; every step is safe to repeat.
#
# Dagster keeps its run history, logs, schedules and sensor state in the `dagster`
# database under DAGSTER_DB_USER. That login is not a superuser and is given nothing on
# the app's database: the jobs reach the app's tables as the app's own role (DATABASE_URL),
# never as Dagster's.
#
# A separate script from postgres-init/10-app-role.sh, run from a separate container, so
# that adding Dagster never changes the postgres service's settings (which would recreate
# the database container).
set -eu
: "${PGHOST:?}" "${PGUSER:?}" "${PGPASSWORD:?set POSTGRES_PASSWORD in .env}"
: "${DAGSTER_DB_USER:=dagster}" "${DAGSTER_DB_PASSWORD:?set DAGSTER_DB_PASSWORD in .env (see .env.example)}"

psql -v ON_ERROR_STOP=1 --no-psqlrc -q -At --dbname postgres \
  -v dag="$DAGSTER_DB_USER" -v dag_pw="$DAGSTER_DB_PASSWORD" <<'SQL'
SELECT format('CREATE ROLE %I', :'dag') WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'dag')
\gexec
SELECT format('ALTER ROLE %I LOGIN NOSUPERUSER NOCREATEROLE NOCREATEDB NOREPLICATION NOBYPASSRLS PASSWORD %L', :'dag', :'dag_pw')
\gexec
SELECT format('CREATE DATABASE dagster OWNER %I', :'dag') WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'dagster')
\gexec
-- Only Dagster's login (and the superuser) may connect to its database.
REVOKE CONNECT ON DATABASE dagster FROM PUBLIC;
-- UTC, whatever the server's own zone (Asia/Kolkata here, from TZ). Dagster's timestamp
-- columns carry no zone and are read back as UTC: written in IST, every one sat 5.5 hours
-- ahead, and the Overview timeline, which finds finished runs by when they were last
-- updated, filed them all in the future and showed none (until 2026-11-23).
ALTER DATABASE dagster SET timezone TO 'UTC';
SELECT format('GRANT CONNECT, TEMPORARY ON DATABASE dagster TO %I', :'dag')
\gexec
SQL
echo "Dagster database ready (role $DAGSTER_DB_USER)."
