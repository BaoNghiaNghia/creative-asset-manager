"""Database-free contracts for legacy source revision no-op guard."""
import copy
from types import SimpleNamespace as NS
from unittest.mock import MagicMock, patch

import pytest

from app.domain.processing.handlers import ClaimedJob, JobOutcome
from app.modules.pipeline.handlers import SourceAssetDownloadJobHandler
from app.modules.pipeline.source_revision_guard import (
    current_revision_size_drift, legacy_download_revision_required,
)


def evidence(**overrides):
    return {
        "source_asset_id": "source-a", "job_key": "source-asset-download:source-a:checksum-new",
        "checksum": "checksum-new", "version": "version-new",
        "hashed_checksum": "checksum-old", "hashed_version": "version-old",
        "source_size": 201, "asset_size": 100, **overrides,
    }


def job(**overrides):
    return ClaimedJob(**{
        "id": "job-a", "tenant_id": "tenant-a", "job_type": "source_asset_download",
        "entity_type": "source_asset", "entity_id": "source-a",
        "payload": {"source_asset_id": "source-a"}, "attempt_count": 1,
        "lease_owner": "worker-a", **overrides,
    })


def pipeline(**overrides):
    return NS(**{
        "id": "pipeline-a", "tenant_id": "tenant-a", "origin_type": "source_asset",
        "origin_id": "source-a", "source_asset_id": "source-a", "asset_id": "asset-a",
        "content_hash": "a" * 64, "state": "analysis_failed", **overrides,
    })


def session_with_row(row=("checksum-new", "version-new", "checksum-old", "version-old",
                          201, 100, "source-asset-download:source-a:checksum-new")):
    db = MagicMock()
    db.execute.return_value.one_or_none.return_value = row
    return db


def test_current_marker_with_size_drift():
    assert current_revision_size_drift(**evidence())


def test_version_only_marker():
    assert current_revision_size_drift(**evidence(
        checksum=None, hashed_checksum=None,
        job_key="source-asset-download:source-a:version-new",
    ))


@pytest.mark.parametrize("overrides", [
    {"job_key": "source-asset-download:source-a:initial-import-v2"},
    {"job_key": "source-asset-download:source-a:checksum-old"},
    {"job_key": "source-asset-download:source-b:checksum-new"},
    {"checksum": None, "version": None},
    {"checksum": "initial-import-v2", "job_key": "source-asset-download:source-a:initial-import-v2"},
    {"hashed_checksum": "checksum-new"},
    {"source_size": 100},
    {"source_size": None},
    {"asset_size": None},
    {"source_size": 0},
    {"asset_size": -1},
    {"source_size": True},
])
def test_unknown_or_non_current_evidence_is_not_classified(overrides):
    assert not current_revision_size_drift(**evidence(**overrides))


@pytest.mark.parametrize("job_overrides,pipeline_overrides", [
    ({"entity_type": "ingestion_item"}, {}),
    ({"job_type": "asset_analyze"}, {}),
    ({"payload": {"source_asset_id": "source-a", "pipeline_id": "pipeline-a"}}, {}),
    ({"payload": {"source_asset_id": "source-b"}}, {}),
    ({}, {"tenant_id": "tenant-b"}),
    ({}, {"origin_type": "ingestion_item"}),
    ({}, {"origin_id": "source-b"}),
    ({}, {"source_asset_id": "source-b"}),
    ({}, {"asset_id": None}),
    ({}, {"content_hash": None}),
])
def test_other_identities_do_not_query_database(job_overrides, pipeline_overrides):
    db = session_with_row()
    assert not legacy_download_revision_required(db, job(**job_overrides),
                                                pipeline(**pipeline_overrides))
    db.execute.assert_not_called()


def test_read_only_query_binds_tenant_asset_source_job_owner_and_attempt():
    db = session_with_row()
    assert legacy_download_revision_required(db, job(), pipeline())
    stmt = db.execute.call_args.args[0]
    compiled = stmt.compile()
    sql = str(compiled)
    for column in (
        "source_assets.tenant_id", "source_assets.deleted_at IS NULL",
        "assets.tenant_id", "assets.content_hash",
        "processing_jobs.tenant_id", "processing_jobs.entity_id", "processing_jobs.id",
        "processing_jobs.claimed_by", "processing_jobs.attempt_count",
        "processing_jobs.lease_expires_at", "processing_jobs.cancellation_requested",
    ):
        assert column in sql
    for value in ("tenant-a", "source-a", "asset-a", "job-a", "worker-a", 1, "a" * 64):
        assert value in compiled.params.values()
    assert "processing_jobs.status" in sql
    db.commit.assert_not_called()
    db.flush.assert_not_called()


def test_missing_owned_job_is_not_classified():
    db = session_with_row(None)
    assert not legacy_download_revision_required(db, job(), pipeline())


@pytest.mark.parametrize("state", ["completed", "analysis_failed", "analysis_pending", "storage_failed"])
def test_handler_does_not_report_false_success_or_mutate_history(state):
    db, repo, old = session_with_row(), MagicMock(), pipeline(state=state)
    before = copy.deepcopy(vars(old))
    stage = MagicMock()
    ctx = NS(job=job(), dependencies=NS(resources={"pipeline_download_stage": stage}))
    settings = NS(UNIFIED_ASSET_INGESTION_ENABLED=True, CONTENT_DEDUP_ENABLED=True)
    handler = SourceAssetDownloadJobHandler(settings)
    with patch.object(handler, "_load", return_value=(db, repo, old)):
        result = handler(ctx)
    assert result.outcome == JobOutcome.NON_RETRYABLE_FAILURE
    assert result.error_code == "source_revision_ingestion_required"
    assert vars(old) == before
    repo.transition.assert_not_called()
    repo.record_failure.assert_not_called()
    stage.execute.assert_not_called()
    db.commit.assert_not_called()
    db.close.assert_called_once()


def test_handler_preserves_ordinary_replay():
    db, repo, old = session_with_row(("checksum-new", "version-new", "checksum-new",
                                     "version-new", 100, 100,
                                     "source-asset-download:source-a:checksum-new")), MagicMock(), pipeline()
    stage = MagicMock()
    ctx = NS(job=job(), dependencies=NS(resources={"pipeline_download_stage": stage}))
    settings = NS(UNIFIED_ASSET_INGESTION_ENABLED=True, CONTENT_DEDUP_ENABLED=True)
    handler = SourceAssetDownloadJobHandler(settings)
    with patch.object(handler, "_load", return_value=(db, repo, old)):
        result = handler(ctx)
    assert result.outcome == JobOutcome.COMPLETED
    stage.execute.assert_not_called()
    db.commit.assert_not_called()
