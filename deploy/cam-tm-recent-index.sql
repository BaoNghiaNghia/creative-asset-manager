-- Online, optional accelerator for the cross-tenant TM discovery pass.
-- Run as the table owner, outside a transaction. No application rows change.
-- Rollback: DROP INDEX CONCURRENTLY public.ix_cam_tm_recent_extractions;
SET lock_timeout='45s';
SET statement_timeout='180s';
SET max_parallel_maintenance_workers=0;
SET maintenance_work_mem='48MB';
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_cam_tm_recent_extractions
 ON public.processing_jobs (updated_at DESC, created_at DESC, id DESC)
 WHERE job_type='etsy_design_extract' AND status='completed' AND cancellation_requested IS FALSE;
SELECT c.relname,i.indisvalid,i.indisready,pg_size_pretty(pg_relation_size(c.oid))
 FROM pg_class c JOIN pg_index i ON c.oid=i.indexrelid
 WHERE c.oid='public.ix_cam_tm_recent_extractions'::regclass;
