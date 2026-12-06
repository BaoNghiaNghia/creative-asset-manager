"""Expand pipeline origin identity for reviewed revision ingestion.

Revision ID: 0226_source_revision_origin
Revises: 0225_deferred_error_lookup

Development migration: do not activate revision workers until all origin
consumers and source-link handoff have been reviewed. No data rewrite.
"""
from alembic import op
import sqlalchemy as sa

revision = "0226_source_revision_origin"
down_revision = "0225_deferred_error_lookup"
branch_labels = None
depends_on = None

TABLE = "asset_pipelines"
NAME = "ck_asset_pipelines_origin_type"
LEGACY = "origin_type IN ('source_asset', 'ingestion_item')"
EXPANDED = "origin_type IN ('source_asset', 'ingestion_item', 'source_revision') AND (origin_type <> 'source_revision' OR (source_asset_id IS NOT NULL AND length(origin_id) = 64))"


def _bounded_table_lock():
    bind = op.get_bind()
    if bind.dialect.name != "postgresql" or not op.get_context().impl.transactional_ddl:
        raise RuntimeError("revision origin migration requires transactional PostgreSQL DDL")
    # Fail rather than queue a long ACCESS EXCLUSIVE lock on production.
    # Validation scans the existing rows; no autocommit or data migration.
    op.execute("SET LOCAL lock_timeout = '750ms'")
    op.execute("SET LOCAL statement_timeout = '15s'")
    op.execute("LOCK TABLE public.asset_pipelines IN ACCESS EXCLUSIVE MODE")
    return bind


def upgrade():
    _bounded_table_lock()
    op.drop_constraint(NAME, TABLE, type_="check", schema="public")
    op.create_check_constraint(NAME, TABLE, EXPANDED, schema="public")


def downgrade():
    bind = _bounded_table_lock()
    if bind.execute(sa.text(
        "SELECT 1 FROM public.asset_pipelines WHERE origin_type = 'source_revision' LIMIT 1"
    )).scalar_one_or_none() is not None:
        raise RuntimeError("revision history exists; downgrade would invalidate durable identities")
    op.drop_constraint(NAME, TABLE, type_="check", schema="public")
    op.create_check_constraint(NAME, TABLE, LEGACY, schema="public")
