"""Synthetic lease/reservation reconciliation tests. No DB or provider network."""
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.dialects import postgresql

from app.domain.processing.handlers import ClaimedJob
from app.domain.providers.contracts import StorageProviderError, StoredAsset
from app.modules.processing.repository import JobOwnershipError
from app.modules.processing.storage_claim import fence_storage_claim, validate_storage_claim
from app.modules.storage import positive_recovery as recovery
from app.modules.storage.repository import ManagedStorageRepository, PREUPLOAD_RETRY, VERIFIED_UPLOAD_INFLIGHT
from app.providers.google.storage import GoogleDriveAssetStorage

NOW = datetime(2026, 12, 6, tzinfo=timezone.utc)
SHA = "a" * 64
CLAIM = ClaimedJob("job-a", "tenant-a", "asset_store", "asset_pipeline", "pipeline-a",
                   {"pipeline_id": "pipeline-a"}, 3, "worker-a")


def job_row(**changes):
    return NS(**{"id": CLAIM.id, "tenant_id": CLAIM.tenant_id, "job_type": CLAIM.job_type,
        "entity_type": CLAIM.entity_type, "entity_id": CLAIM.entity_id,
        "payload_json": dict(CLAIM.payload), "attempt_count": CLAIM.attempt_count,
        "claimed_by": CLAIM.lease_owner, "status": "processing",
        "lease_expires_at": NOW + timedelta(seconds=10), "cancellation_requested": False, **changes})


def test_current_lease_is_accepted():
    validate_storage_claim(job_row(), CLAIM, NOW)


@pytest.mark.parametrize("changes", [
    {"attempt_count": 4}, {"claimed_by": "worker-b"}, {"status": "retry"},
    {"tenant_id": "other"}, {"entity_id": "other"}, {"payload_json": {"pipeline_id": "other"}},
    {"lease_expires_at": NOW}, {"lease_expires_at": NOW - timedelta(seconds=1)},
    {"lease_expires_at": None}, {"cancellation_requested": True},
])
def test_wrong_or_expired_claim_never_publishes(changes):
    with pytest.raises(JobOwnershipError):
        validate_storage_claim(job_row(**changes), CLAIM, NOW)


def test_cancelled_claim_can_heartbeat_but_not_publish():
    row = job_row(cancellation_requested=True)
    validate_storage_claim(row, CLAIM, NOW, allow_cancelled=True)
    with pytest.raises(JobOwnershipError):
        validate_storage_claim(row, CLAIM, NOW)


def test_lock_and_database_clock_used_after_lock():
    session = MagicMock()
    session.get_bind.return_value.dialect.name = "postgresql"
    session.scalar.side_effect = [job_row(), NOW]
    fence_storage_claim(session, CLAIM)
    lock, clock = [call.args[0] for call in session.scalar.call_args_list]
    assert "FOR UPDATE" in str(lock.compile(dialect=postgresql.dialect()))
    assert lock.get_execution_options()["populate_existing"] is True
    assert "clock_timestamp" in str(clock)


def storage_row(**changes):
    return NS(**{"id": "storage-a", "tenant_id": CLAIM.tenant_id, "asset_id": "asset-a",
        "content_hash": SHA, "storage_provider": "google_drive_managed",
        "storage_class": "staging", "status": "uploading", "last_error_code": VERIFIED_UPLOAD_INFLIGHT,
        "remote_file_id": None, "remote_folder_id": "folder-a", "attempt_count": 1, "updated_at": NOW, **changes})


def asset(**changes):
    return NS(**{"id": "asset-a", "tenant_id": CLAIM.tenant_id, "content_hash": SHA,
        "size_bytes": 3, "mime_type": "image/png", **changes})


def snapshot(row=None, a=None):
    return recovery.capture_reservation(storage_row() if row is None else row, asset() if a is None else a,
        tenant_id=CLAIM.tenant_id, asset_id="asset-a", content_hash=SHA, folder_id="folder-a")


def test_snapshot_contains_exact_generation():
    snap = snapshot()
    assert snap.attempt_count == 1 and snap.updated_at == NOW and snap.size_bytes == 3


@pytest.mark.parametrize("changes", [
    {"status": "failed"}, {"last_error_code": None}, {"last_error_code": PREUPLOAD_RETRY},
    {"storage_class": "durable"}, {"remote_folder_id": "other"}, {"remote_file_id": "existing"},
    {"attempt_count": 0}, {"content_hash": "b"*64}, {"tenant_id": "other"},
    {"asset_id": "other"}, {"storage_provider": "other"},
])
def test_historical_or_conflicting_reservation_is_held(changes):
    with pytest.raises(StorageProviderError):
        snapshot(storage_row(**changes))


@pytest.mark.parametrize("code", [VERIFIED_UPLOAD_INFLIGHT, PREUPLOAD_RETRY])
def test_legacy_caller_cannot_overwrite_verified_reservation(code):
    session = MagicMock()
    session.get_bind.return_value.dialect.name = "postgresql"
    row = storage_row(last_error_code=code)
    with pytest.raises(StorageProviderError):
        ManagedStorageRepository(session).fence_legacy_candidate(
            row, remote_folder_id="folder-a", maximum_bytes=100)
    session.refresh.assert_called_once_with(row, with_for_update=True)


def test_new_reservation_has_durable_verified_marker():
    session = MagicMock()
    row = storage_row(last_error_code=None)
    ManagedStorageRepository(session).mark_verified_inflight(row)
    assert row.last_error_code == VERIFIED_UPLOAD_INFLIGHT
    session.flush.assert_called_once()


def receipt(**changes):
    return StoredAsset(**{"storage_key": "google_drive_managed:remote-a",
        "content_hash": SHA, "size_bytes": 3, "storage_provider": "google_drive_managed",
        "remote_file_id": "remote-a", "remote_folder_id": "folder-a", **changes})


@pytest.mark.parametrize("changes", [
    {"remote_folder_id": "other"}, {"remote_file_id": "../invalid"}, {"size_bytes": True},
    {"content_hash": "b"*64}, {"storage_provider": "other"}, {"storage_key": "bad"},
])
def test_invalid_positive_receipt_is_rejected(changes):
    with pytest.raises(StorageProviderError):
        recovery.validate_receipt(snapshot(), receipt(**changes))


def reconcile_case(*, after=None, found=None, lose_lease=False):
    before = snapshot()
    row = storage_row()
    repo = MagicMock()
    first, second = MagicMock(), MagicMock()
    first.__enter__.return_value = first
    second.__enter__.return_value = second
    factory = MagicMock(side_effect=[first, second])
    provider = GoogleDriveAssetStorage("synthetic", root_folder_id="folder-a")
    async def probe(value):
        assert first.__exit__.called
        assert not first.commit.called and not second.commit.called
        assert value.destination_folder_id == "folder-a"
        assert value.content_hash == SHA
        if isinstance(found, Exception):
            raise found
        return found if found is not None else receipt()
    provider.probe_existing_asset = AsyncMock(side_effect=probe)
    provider.store_asset = AsyncMock()
    provider.delete_asset = AsyncMock()
    with patch.object(recovery, "_load_locked", side_effect=[
        (before, repo, row), (after if after is not None else before, repo, row),
    ]), patch.object(recovery, "fence_storage_claim", side_effect=JobOwnershipError("lost") if lose_lease else None):
        error = None
        try:
            asyncio.run(recovery.reconcile_claimed_reservation(factory, provider, claim=CLAIM,
                asset_id="asset-a", content_hash=SHA, folder_id="folder-a"))
        except (StorageProviderError, JobOwnershipError) as exc:
            error = exc
    provider.store_asset.assert_not_awaited()
    provider.delete_asset.assert_not_awaited()
    return NS(error=error, repo=repo, row=row, first=first, second=second, factory=factory)


def test_positive_receipt_commits_only_after_snapshot_and_lease_match():
    f = reconcile_case()
    assert f.error is None
    f.repo.mark_stored.assert_called_once_with(f.row, remote_file_id="remote-a",
        remote_folder_id="folder-a", web_url=None)
    f.first.commit.assert_not_called()
    f.second.commit.assert_called_once()


@pytest.mark.parametrize("changes", [{"attempt_count": 2}, {"updated_at": NOW + timedelta(seconds=1)},
    {"content_hash": "b"*64}, {"id": "new-row"}])
def test_changed_reservation_does_not_publish(changes):
    f = reconcile_case(after=replace(snapshot(), **changes))
    assert isinstance(f.error, StorageProviderError)
    f.repo.mark_stored.assert_not_called()
    f.second.commit.assert_not_called()


def test_lost_claim_does_not_publish():
    f = reconcile_case(lose_lease=True)
    assert isinstance(f.error, JobOwnershipError)
    f.repo.mark_stored.assert_not_called()
    f.second.commit.assert_not_called()


def test_negative_or_ambiguous_probe_does_not_start_write_transaction():
    f = reconcile_case(found=StorageProviderError("not proven", retryable=False,
        code="managed_storage_reconciliation_required"))
    assert isinstance(f.error, StorageProviderError)
    assert f.factory.call_count == 1
    f.repo.mark_stored.assert_not_called()
