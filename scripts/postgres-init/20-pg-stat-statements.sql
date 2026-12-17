-- Per-query cost statistics (docker-compose.yml loads the library with
-- shared_preload_libraries). Run by the image on an empty volume; on an existing one it was
-- created by hand on 2026-11-23. Read-only bookkeeping: it stores query texts and totals,
-- never row data.
CREATE EXTENSION IF NOT EXISTS pg_stat_statements;
