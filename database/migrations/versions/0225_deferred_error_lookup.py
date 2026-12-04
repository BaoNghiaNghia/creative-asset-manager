"""Adopt or create the online Gemini failover deferred-error lookup index.

Revision ID: 0225_deferred_error_lookup
Revises: 0224_pod_production_rbac

Production may already have the index from an authorized concurrent build.
Do not silently accept an invalid or differently defined relation.
"""
from alembic import op
import sqlalchemy as sa

revision = "0225_deferred_error_lookup"
down_revision = "0224_pod_production_rbac"
branch_labels = None
depends_on = None

INDEX = "ix_processing_jobs_deferred_error_lookup"
EXPECTED = (
    "CREATE INDEX " + INDEX + " ON public.processing_jobs USING btree "
    "(tenant_id, status, last_error_code) WHERE (last_error_code IS NOT NULL)"
)
CREATE = (
    "CREATE INDEX CONCURRENTLY " + INDEX +
    " ON public.processing_jobs (tenant_id, status, last_error_code) "
    "WHERE last_error_code IS NOT NULL"
)
CATALOG = sa.text("""
SELECT c.relkind, i.indisvalid, i.indisready, i.indislive,
       CASE WHEN i.indexrelid IS NOT NULL THEN pg_get_indexdef(c.oid) END AS definition,
       i.indrelid = 'public.processing_jobs'::regclass AS correct_table
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
LEFT JOIN pg_index i ON i.indexrelid = c.oid
WHERE n.nspname = 'public' AND c.relname = :name
""")
LIMITS = {
    "statement_timeout": "25s",
    "lock_timeout": "750ms",
    "maintenance_work_mem": "32MB",
    "max_parallel_maintenance_workers": "0",
}


def _catalog(bind):
    return bind.execute(CATALOG, {"name": INDEX}).mappings().one_or_none()


def _require_valid(row):
    if not (
        row is not None and row["relkind"] == "i"
        and row["indisvalid"] is True and row["indisready"] is True
        and row["indislive"] is True and row["correct_table"] is True
        and row["definition"] == EXPECTED
    ):
        raise RuntimeError("Deferred-error lookup index invalid or definition mismatch; inspect catalog")


def upgrade():
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    # Existing live index adoption performs no DDL, and avoids a commit boundary.
    row = _catalog(bind)
    if row is not None:
        _require_valid(row)
        return
    with op.get_context().autocommit_block():
        bind = op.get_bind()
        # Recheck after the transaction boundary. Never drop a conflicting object.
        row = _catalog(bind)
        if row is not None:
            _require_valid(row)
            return
        previous = {}
        try:
            for key, value in LIMITS.items():
                previous[key] = bind.execute(
                    sa.text("SELECT current_setting(:key)"), {"key": key}
                ).scalar_one()
                bind.execute(
                    sa.text("SELECT set_config(:key, :value, false)"),
                    {"key": key, "value": value},
                )
            op.execute(CREATE)
            _require_valid(_catalog(bind))
        finally:
            for key, value in previous.items():
                bind.execute(
                    sa.text("SELECT set_config(:key, :value, false)"),
                    {"key": key, "value": value},
                )


def downgrade():
    # Additive, compatible with older releases. Keep the already adopted
    # online index on application/schema rollback; a separate reviewed
    # concurrent drop is required if it ever needs to be removed.
    pass
