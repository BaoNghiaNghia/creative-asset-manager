"""Database-free contracts for revision receipt persistence and draft DDL."""
import importlib.util
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import MagicMock, patch

import pytest

from app.domain.processing.handlers import ClaimedJob
from app.modules.pipeline.revision_evidence import RevisionEvidenceError
from app.modules.pipeline.revision_receipt import RECEIPT_KEY, record_verified_read
from app.modules.pipeline.revision_staging import VerifiedRevisionBytes
from test_revision_staging_readonly import jpeg, receipt_for


def fixture():
    data = jpeg()
    staged = VerifiedRevisionBytes.from_jpeg(receipt_for(data), data)
    identity = staged.receipt.snapshot.identity
    job = ClaimedJob(
        id="job-a", tenant_id=identity.tenant_id, job_type="source_revision_ingest",
        entity_type="asset_pipeline", entity_id="pipeline-a", payload={},
        attempt_count=1, lease_owner="worker-a",
    )
    owned = NS(
        idempotency_key=f"source-revision-ingest:{identity.origin_id}",
        payload_json={
            "revision_origin_id": identity.origin_id, "source_asset_id": identity.source_asset_id,
            "expected_previous_asset_id": "old-asset", "oauth_connection_id": "connection-a",
        },
    )
    pipeline = NS(status_data_json={"existing": "preserved"})
    source = NS(provider_version=identity.marker, size_bytes=len(data),
                provider_checksum=staged.receipt.snapshot.opaque_checksum)
    external = NS(oauth_connection_id="connection-a")
    link = NS(asset_id="old-asset")
    db = MagicMock()
    db.execute.return_value.one_or_none.return_value = (source, external)
    db.scalar.side_effect = [owned, pipeline, link, owned]
    return NS(db=db, staged=staged, job=job, owned=owned, pipeline=pipeline,
              source=source, external=external, link=link)


def record(f):
    return record_verified_read(f.db, job=f.job, staged=f.staged)


def test_persist_only_verified_metadata_and_keep_history():
    f = fixture()
    assert record(f) is True
    assert f.pipeline.status_data_json["existing"] == "preserved"
    evidence = f.pipeline.status_data_json[RECEIPT_KEY]
    assert evidence["content_sha256"] == f.staged.receipt.content_sha256
    assert evidence["origin_id"] == f.staged.receipt.snapshot.identity.origin_id
    assert evidence["job_id"] == f.job.id
    assert evidence["expected_previous_asset_id"] == f.link.asset_id
    assert evidence["size_bytes"] == len(f.staged.content)
    assert evidence["width"] == 24 and evidence["height"] == 18
    assert "content" not in evidence
    assert "marker" not in evidence
    f.db.flush.assert_called_once()
    f.db.commit.assert_not_called()
    f.db.delete.assert_not_called()
    f.db.add.assert_not_called()
    assert f.link.asset_id == "old-asset"


def test_query_locks_exact_tenant_job_pipeline_source_and_link():
    f = fixture()
    assert record(f)
    j, p, l, again = [c.args[0] for c in f.db.scalar.call_args_list]
    s = f.db.execute.call_args.args[0]
    for stmt in (j, p, s, l, again):
        assert stmt._for_update_arg is not None and stmt._for_update_arg.nowait
        assert stmt.get_execution_options()["populate_existing"] is True
    sql = str(j.compile())
    for field in ("processing_jobs.tenant_id", "processing_jobs.claimed_by",
                  "processing_jobs.attempt_count", "processing_jobs.cancellation_requested",
                  "processing_jobs.lease_expires_at > clock_timestamp()"):
        assert field in sql
    assert "worker-a" in j.compile().params.values()
    assert "source_revision" in p.compile().params.values()
    assert "asset_pipelines.asset_id IS NULL" in str(p.compile())
    assert "asset_pipelines.content_hash IS NULL" in str(p.compile())
    assert "source_assets.deleted_at IS NULL" in str(s.compile())
    assert "external_sources.oauth_connection_id" in str(s.compile())
    assert "asset_source_links.tenant_id" in str(l.compile())


def test_exact_replay_does_not_flush_or_replace_original_receipt():
    f = fixture()
    assert record(f)
    old = f.pipeline.status_data_json
    f.db.reset_mock()
    f.db.scalar.side_effect = [f.owned, f.pipeline, f.link, f.owned]
    assert record(f) is False
    assert f.pipeline.status_data_json is old
    f.db.flush.assert_not_called()
    f.db.commit.assert_not_called()


def test_conflicting_replay_is_rejected():
    f = fixture()
    assert record(f)
    f.pipeline.status_data_json[RECEIPT_KEY]["content_sha256"] = "a" * 64
    f.db.reset_mock()
    f.db.scalar.side_effect = [f.owned, f.pipeline, f.link]
    with pytest.raises(RevisionEvidenceError, match="immutable"):
        record(f)
    f.db.flush.assert_not_called()


@pytest.mark.parametrize("overrides", [
    {"tenant_id": "other"}, {"job_type": "asset_analyze"},
    {"entity_type": "source_asset"}, {"attempt_count": 0}, {"lease_owner": ""},
])
def test_claim_identity_rejected_before_database(overrides):
    f = fixture()
    f.job = replace(f.job, **overrides)
    with pytest.raises(RevisionEvidenceError, match="claim identity"):
        record(f)
    f.db.scalar.assert_not_called()


@pytest.mark.parametrize("field,bad", [
    ("revision_origin_id", "other"), ("source_asset_id", "other"),
    ("oauth_connection_id", None), ("expected_previous_asset_id", 42),
])
def test_job_payload_cannot_rebind_revision(field, bad):
    f = fixture()
    f.owned.payload_json[field] = bad
    with pytest.raises(RevisionEvidenceError):
        record(f)
    f.db.flush.assert_not_called()


@pytest.mark.parametrize("stage", ["job", "pipeline", "source", "final_lease"])
def test_missing_locked_row_or_expired_lease_never_persists(stage):
    f = fixture()
    if stage == "job":
        f.db.scalar.side_effect = [None]
    elif stage == "pipeline":
        f.db.scalar.side_effect = [f.owned, None]
    elif stage == "source":
        f.db.execute.return_value.one_or_none.return_value = None
    else:
        f.db.scalar.side_effect = [f.owned, f.pipeline, f.link, None]
    with pytest.raises(RevisionEvidenceError):
        record(f)
    assert RECEIPT_KEY not in f.pipeline.status_data_json
    f.db.flush.assert_not_called()


@pytest.mark.parametrize("field,value", [
    ("provider_version", "later"), ("size_bytes", 1), ("provider_checksum", "other"),
])
def test_source_drift_rejected_under_lock(field, value):
    f = fixture()
    setattr(f.source, field, value)
    with pytest.raises(RevisionEvidenceError):
        record(f)
    f.db.flush.assert_not_called()


def test_previous_link_change_rejected_under_lock():
    f = fixture()
    f.link.asset_id = "new"
    with pytest.raises(RevisionEvidenceError, match="link changed"):
        record(f)
    f.db.flush.assert_not_called()


def test_missing_previous_link_contract_rejected():
    f = fixture()
    del f.owned.payload_json["expected_previous_asset_id"]
    with pytest.raises(RevisionEvidenceError):
        record(f)
    f.db.flush.assert_not_called()


def test_null_expected_and_current_link_allowed():
    f = fixture()
    f.owned.payload_json["expected_previous_asset_id"] = None
    f.db.scalar.side_effect = [f.owned, f.pipeline, None, f.owned]
    assert record(f)
    assert f.pipeline.status_data_json[RECEIPT_KEY]["expected_previous_asset_id"] is None


def load_migration():
    path = Path(__file__).resolve().parents[1] / "database/migrations/versions/0226_source_revision_origin.py"
    spec = importlib.util.spec_from_file_location("revision_origin_migration_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_migration_expands_model_constraint_in_bounded_transaction():
    from app.modules.pipeline.model import AssetPipelineModel
    m = load_migration()
    op = MagicMock()
    op.get_bind.return_value.dialect.name = "postgresql"
    op.get_context.return_value.impl.transactional_ddl = True
    with patch.object(m, "op", op):
        m.upgrade()
    expected = next(c for c in AssetPipelineModel.__table__.constraints if c.name == m.NAME)
    assert str(expected.sqltext) == m.EXPANDED
    assert m.down_revision == "0225_deferred_error_lookup"
    assert [c.args[0] for c in op.execute.call_args_list] == [
        "SET LOCAL lock_timeout = '750ms'", "SET LOCAL statement_timeout = '15s'",
        "LOCK TABLE public.asset_pipelines IN ACCESS EXCLUSIVE MODE",
    ]
    op.create_check_constraint.assert_called_once_with(m.NAME, m.TABLE, m.EXPANDED, schema="public")
    op.get_context.return_value.autocommit_block.assert_not_called()


def test_downgrade_refuses_existing_revision_history():
    m = load_migration()
    op = MagicMock()
    op.get_bind.return_value.dialect.name = "postgresql"
    op.get_context.return_value.impl.transactional_ddl = True
    op.get_bind.return_value.execute.return_value.scalar_one_or_none.return_value = 1
    with patch.object(m, "op", op), pytest.raises(RuntimeError, match="history exists"):
        m.downgrade()
    op.drop_constraint.assert_not_called()
    op.create_check_constraint.assert_not_called()


def test_empty_revision_downgrade_restores_legacy_check():
    m = load_migration()
    op = MagicMock()
    op.get_bind.return_value.dialect.name = "postgresql"
    op.get_context.return_value.impl.transactional_ddl = True
    op.get_bind.return_value.execute.return_value.scalar_one_or_none.return_value = None
    with patch.object(m, "op", op):
        m.downgrade()
    op.create_check_constraint.assert_called_once_with(m.NAME, m.TABLE, m.LEGACY, schema="public")


def test_migration_requires_transactional_postgres():
    m = load_migration()
    op = MagicMock()
    op.get_bind.return_value.dialect.name = "sqlite"
    with patch.object(m, "op", op), pytest.raises(RuntimeError, match="transactional PostgreSQL"):
        m.upgrade()
    op.execute.assert_not_called()
