"""Database-free contract for coalescing source metadata and seen markers."""
import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.domain.providers.contracts import ExternalAssetCandidate, SourceChange, SourceChangePage
from app.modules.assets.model import SourceAssetModel
from app.modules.assets.repository import AssetRegistryRepository
from app.modules.source_sync.service import SourceSyncService


def existing_asset():
    return SourceAssetModel(id="asset-db", tenant_id="tenant-a",
        external_source_id="source-db", external_asset_id="external-a",
        filename="old", mime_type="image/png", source_metadata={"is_folder": False},
        last_seen_generation=2, last_seen_at=datetime(2026, 1, 1, tzinfo=timezone.utc))


@pytest.mark.parametrize("new", [False, True])
def test_metadata_and_seen_marker_share_single_flush(new):
    session = MagicMock()
    old = existing_asset()
    added = []
    session.add.side_effect = added.append
    before = datetime.now(timezone.utc)
    def assert_flush():
        row = added[0] if new else old
        assert row.filename == "new"
        assert row.last_seen_generation == 17
        assert before <= row.last_seen_at <= datetime.now(timezone.utc)
        assert row.deleted_at is None
    session.flush.side_effect = assert_flush
    result = AssetRegistryRepository(session).upsert_source_asset(
        tenant_id="tenant-a", external_source_id="source-db", external_asset_id="external-a",
        filename="new", mime_type="image/png", source_metadata={"is_folder": False},
        existing_source_asset=None if new else old, seen_generation=17,
    )
    session.flush.assert_called_once()
    assert result is (added[0] if new else old)
    assert session.add.call_count == int(new)


def test_ordinary_upsert_preserves_generation_and_seen_timestamp():
    session = MagicMock()
    row = existing_asset()
    stamp = row.last_seen_at
    AssetRegistryRepository(session).upsert_source_asset(
        tenant_id="tenant-a", external_source_id="source-db", external_asset_id="external-a",
        filename="new", existing_source_asset=row,
    )
    assert row.last_seen_generation == 2 and row.last_seen_at == stamp
    session.flush.assert_called_once()


@pytest.mark.parametrize("reconciliation,generation", [(True, 17), (False, 19), (False, None)])
def test_page_uses_one_upsert_flush_and_preserves_cursor(reconciliation, generation):
    session = MagicMock()
    repo = MagicMock()
    repo.session = session
    repo.assets = AssetRegistryRepository(session)
    repo.get_source.return_value = NS(id="source-db", source_type="google_drive", source_metadata={})
    old = existing_asset()
    repo.get_source_assets_by_external_ids.return_value = {"external-a": old}
    repo.active_full_generation.return_value = generation
    run = NS(id="run-17", generation=generation, checkpoint_cursor="previous")
    repo.start_or_resume_full_run.return_value = run
    repo.get_cursor.return_value = "incremental-before"
    processing = MagicMock()
    processing.session = session
    processing.existing_job_keys.return_value = set()
    candidate = ExternalAssetCandidate(source_type="google_drive", source_id="source-db",
        external_asset_id="external-a", filename="folder", mime_type="application/vnd.google-apps.folder",
        source_metadata={"is_folder": True, "parents": ["root"]})
    provider = NS(list_changes=AsyncMock(return_value=SourceChangePage(
        (SourceChange("updated", "external-a", candidate),), "next-page", True)))
    # Keep the existing production method implementation; only external DB,
    # enqueue and cache interfaces are stubbed. Do not create a database.
    repo.assets.find_linked_asset = MagicMock(return_value=None)
    repo.assets.save_sync_cursor = MagicMock()
    with patch("app.modules.source_sync.service.AssetPipelineRepository") as pipelines, \
         patch("app.modules.source_sync.service._invalidate_viewer_folder_hierarchy") as invalidate:
        pipelines.return_value.existing_origin_ids.return_value = {old.id}
        result = asyncio.run(SourceSyncService(repo, processing, enabled=True).sync_source(
            tenant_id="tenant-a", source_id="source-db", provider=provider,
            reconciliation=reconciliation, max_pages=1))
    session.flush.assert_called_once()
    repo.mark_seen.assert_not_called()
    assert old.last_seen_generation == (2 if generation is None else generation)
    assert result.has_more and result.pages == 1 and result.changes == 1 and result.jobs_created == 0
    assert result.cursor == "next-page"
    assert session.commit.call_count == (2 if reconciliation else 1)
    if reconciliation:
        repo.checkpoint_run.assert_called_once_with(run, cursor="next-page", items=1, jobs=0)
    else:
        repo.assets.save_sync_cursor.assert_called_once_with(tenant_id="tenant-a", external_source_id="source-db",
            cursor_key="changes", cursor_value="next-page")
    invalidate.assert_called_once_with(tenant_id="tenant-a", external_source_id="source-db")
    processing.create_job_once.assert_not_called()
    repo.complete_full_run.assert_not_called()


def test_full_run_page_flush_failure_does_not_advance_cursor_or_sweep():
    session = MagicMock()
    repo = MagicMock()
    repo.session = session
    repo.assets = AssetRegistryRepository(session)
    repo.get_source.return_value = NS(id="source-db", source_type="google_drive", source_metadata={})
    repo.get_source_assets_by_external_ids.return_value = {"external-a": existing_asset()}
    run = NS(id="run-17", generation=17, checkpoint_cursor="previous")
    repo.start_or_resume_full_run.return_value = run
    processing = MagicMock()
    processing.session = session
    processing.existing_job_keys.return_value = set()
    candidate = ExternalAssetCandidate(source_type="google_drive", source_id="source-db",
        external_asset_id="external-a", filename="folder", mime_type="application/vnd.google-apps.folder",
        source_metadata={"is_folder": True})
    provider = NS(list_changes=AsyncMock(return_value=SourceChangePage(
        (SourceChange("updated", "external-a", candidate),), "next-page", False)))
    session.flush.side_effect = RuntimeError("fixture flush failure")
    with patch("app.modules.source_sync.service.AssetPipelineRepository") as pipelines, \
         patch("app.modules.source_sync.service._invalidate_viewer_folder_hierarchy") as invalidate:
        pipelines.return_value.existing_origin_ids.return_value = set()
        with pytest.raises(RuntimeError, match="fixture flush failure"):
            asyncio.run(SourceSyncService(repo, processing, enabled=True).sync_source(
                tenant_id="tenant-a", source_id="source-db", provider=provider, reconciliation=True))
    session.rollback.assert_called_once()
    repo.checkpoint_run.assert_not_called()
    repo.complete_full_run.assert_not_called()
    repo.fail_run.assert_called_once_with("run-17", "RuntimeError")
    invalidate.assert_not_called()
