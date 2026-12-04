-- Read-only, bounded metadata audit; no row contents, credentials or raw SQL text.
\set ON_ERROR_STOP on
\pset pager off
BEGIN READ ONLY;
SET LOCAL statement_timeout = '5s';
SET LOCAL lock_timeout = '1s';

SELECT now() AS captured_at, current_database() AS database_name,
       stats_reset, numbackends, deadlocks, temp_files, temp_bytes,
       pg_size_pretty(temp_bytes) AS cumulative_temp_data
FROM pg_stat_database WHERE datname = current_database();

SELECT state, wait_event_type, count(*) AS sessions
FROM pg_stat_activity
WHERE datname = current_database() AND backend_type = 'client backend'
  AND pid <> pg_backend_pid()
GROUP BY state, wait_event_type ORDER BY sessions DESC;

SELECT count(*) AS blocked_sessions FROM pg_stat_activity
WHERE datname = current_database() AND cardinality(pg_blocking_pids(pid)) > 0;

SELECT name, setting, unit FROM pg_settings
WHERE name IN ('shared_buffers','work_mem','max_connections',
               'max_parallel_workers_per_gather','log_lock_waits','deadlock_timeout',
               'track_io_timing','shared_preload_libraries') ORDER BY name;

SELECT relname, pg_size_pretty(pg_total_relation_size(relid)) AS total_size,
       n_live_tup, n_dead_tup, seq_scan, seq_tup_read, idx_scan,
       last_autovacuum, last_autoanalyze
FROM pg_stat_user_tables
ORDER BY seq_tup_read DESC LIMIT 20;

SELECT extname FROM pg_extension WHERE extname = 'pg_stat_statements';
ROLLBACK;
