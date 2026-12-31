-- Non-transactional online indexes. Run as owner, outside an Alembic transaction.
-- Revert only these new indexes with DROP INDEX CONCURRENTLY, separately.
SET lock_timeout='45s';
SET statement_timeout='150s';
SET max_parallel_maintenance_workers=0;
SET maintenance_work_mem='48MB';
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_cam_etsy_extract_last_claim
 ON public.processing_jobs (tenant_id,provider_key,claimed_at DESC,id DESC)
 WHERE job_type='etsy_design_extract' AND claimed_at IS NOT NULL;
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_cam_etsy_keyword_children
 ON public.etsy_spy_keywords (tenant_id,agent_id,source_session_id,parent_id)
 WHERE parent_id IS NOT NULL;
SELECT c.relname, i.indisvalid, i.indisready, pg_size_pretty(pg_relation_size(c.oid))
FROM pg_class c JOIN pg_index i ON c.oid=i.indexrelid
WHERE c.relname IN ('ix_cam_etsy_extract_last_claim','ix_cam_etsy_keyword_children');
