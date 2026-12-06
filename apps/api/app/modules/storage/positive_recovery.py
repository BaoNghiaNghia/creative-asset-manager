"""Positive-only publication of a verified, generation-fenced Drive receipt.

No historical failed row is automatically retried. The reservation was
created by the verified upload path and its generation and identity must
remain unchanged across remote I/O. Never hold DB locks over that I/O.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

from app.domain.processing.handlers import ClaimedJob
from app.domain.providers.contracts import StoreAssetInput, StoredAsset, StorageProviderError
from app.modules.assets.model import AssetModel
from app.modules.pipeline.repository import AssetPipelineRepository
from app.modules.processing.storage_claim import fence_storage_claim
from app.modules.storage.byte_identity import validate_expected_identity
from app.modules.storage.repository import (
    ManagedStorageRepository, RECONCILIATION_REQUIRED, VERIFIED_UPLOAD_INFLIGHT,
)
from app.providers.google.storage import GoogleDriveAssetStorage


def _hold():
    return StorageProviderError(
        "Managed storage reservation requires positive reconciliation evidence.",
        retryable=False, code=RECONCILIATION_REQUIRED,
    )


@dataclass(frozen=True, slots=True)
class ReservationSnapshot:
    id: str
    tenant_id: str
    asset_id: str
    content_hash: str
    size_bytes: int
    content_type: str | None
    folder_id: str
    attempt_count: int
    updated_at: datetime


def capture_reservation(record, asset, *, tenant_id: str, asset_id: str,
                        content_hash: str, folder_id: str) -> ReservationSnapshot:
    if (
        not folder_id or record is None or asset is None
        or asset.id != asset_id or asset.tenant_id != tenant_id
        or asset.content_hash != content_hash
        or record.tenant_id != tenant_id or record.asset_id != asset_id
        or record.content_hash != content_hash
        or record.storage_provider != "google_drive_managed"
        or record.storage_class != "staging"
        or record.status != "uploading"
        or record.last_error_code != VERIFIED_UPLOAD_INFLIGHT
        or record.remote_file_id is not None
        or record.remote_folder_id != folder_id
        or type(record.attempt_count) is not int or record.attempt_count < 1
        or record.updated_at is None
    ):
        raise _hold()
    validate_expected_identity(content_hash, asset.size_bytes)
    return ReservationSnapshot(
        record.id, tenant_id, asset_id, content_hash, asset.size_bytes,
        asset.mime_type, folder_id, record.attempt_count, record.updated_at,
    )


def validate_receipt(snapshot: ReservationSnapshot, receipt: StoredAsset) -> None:
    if (
        receipt.content_hash != snapshot.content_hash
        or type(receipt.size_bytes) is not int or receipt.size_bytes != snapshot.size_bytes
        or receipt.storage_provider != "google_drive_managed"
        or receipt.remote_folder_id != snapshot.folder_id
        or not isinstance(receipt.remote_file_id, str)
        or not re.fullmatch(r"[A-Za-z0-9_-]{1,1024}", receipt.remote_file_id)
        or receipt.storage_key != f"google_drive_managed:{receipt.remote_file_id}"
    ):
        raise StorageProviderError(
            "Positive storage receipt identity conflicts with reservation.",
            retryable=False, code="managed_storage_remote_identity_mismatch",
        )


def _load_locked(session, claim, asset_id, content_hash, folder_id):
    # The pipeline handler already uses pipeline -> job order. A storage
    # reservation lock comes last, matching the verified publication path.
    pipeline = AssetPipelineRepository(session).get(
        claim.tenant_id, claim.entity_id, for_update=True,
    )
    if (
        pipeline is None or pipeline.asset_id != asset_id
        or pipeline.content_hash != content_hash
        or pipeline.state not in {"storage_pending", "storage_failed"}
    ):
        raise _hold()
    fence_storage_claim(session, claim)
    asset = session.get(AssetModel, asset_id, populate_existing=True)
    repo = ManagedStorageRepository(session)
    record = repo.get(claim.tenant_id, asset_id, "google_drive_managed")
    if record is not None:
        session.refresh(record, with_for_update=True)
    return capture_reservation(
        record, asset, tenant_id=claim.tenant_id, asset_id=asset_id,
        content_hash=content_hash, folder_id=folder_id,
    ), repo, record


async def _no_source():
    raise AssertionError("Positive reconciliation never reads source bytes.")
    yield b""


async def reconcile_claimed_reservation(
    session_factory, provider: GoogleDriveAssetStorage, *, claim: ClaimedJob,
    asset_id: str, content_hash: str, folder_id: str,
) -> StoredAsset:
    if not isinstance(provider, GoogleDriveAssetStorage):
        raise _hold()
    with session_factory() as session:
        before, _, _ = _load_locked(session, claim, asset_id, content_hash, folder_id)
    receipt = await provider.probe_existing_asset(StoreAssetInput(
        tenant_id=before.tenant_id, asset_id=before.asset_id,
        content_hash=before.content_hash, body=_no_source(),
        content_type=before.content_type, size_bytes=before.size_bytes,
        destination_folder_id=before.folder_id,
    ))
    validate_receipt(before, receipt)
    with session_factory() as session:
        after, repo, record = _load_locked(session, claim, asset_id, content_hash, folder_id)
        if before != after:
            raise _hold()
        # Recheck the clock after waiting for the reservation lock. The
        # locked claim cannot be reclaimed or cancelled before this commit.
        fence_storage_claim(session, claim)
        repo.mark_stored(
            record, remote_file_id=receipt.remote_file_id,
            remote_folder_id=receipt.remote_folder_id, web_url=None,
        )
        session.commit()
    return receipt
