from __future__ import annotations

import asyncio
from dataclasses import replace

from app.domain.providers.contracts import (
    AssetStorageProvider,
    StorageProviderError,
    StoreAssetInput,
    StoredAsset,
)
from app.domain.processing.handlers import ClaimedJob
from app.modules.processing.repository import JobOwnershipError
from app.modules.processing.storage_claim import fence_storage_claim
from app.modules.assets.model import AssetModel
from app.modules.assets.repository import AssetRegistryRepository
from app.modules.storage.repository import (
    ManagedStorageRepository, PREUPLOAD_RETRY, RECONCILIATION_REQUIRED,
)
from app.modules.storage.verified_upload import verified_upload_input
from app.modules.storage.byte_identity import validate_expected_identity, verify_remote_content


class ManagedAssetStorageService:
    def __init__(
        self,
        assets: AssetRegistryRepository,
        storage: ManagedStorageRepository,
        *,
        enabled: bool = False,
        max_attempts: int = 5,
        staging_folder_id: str | None = None,
        staging_max_bytes: int = 0,
        storage_class: str = "staging",
        verify_pipeline_bytes: bool = False,
        claim: ClaimedJob | None = None,
    ):
        if assets.session is not storage.session:
            raise ValueError("asset and storage repositories must share one session")
        self.assets = assets
        self.storage = storage
        self.enabled = enabled
        self.max_attempts = max_attempts
        self.staging_folder_id = str(staging_folder_id or "").strip() or None
        self.staging_max_bytes = max(0, int(staging_max_bytes))
        self.storage_class = storage_class
        self.verify_pipeline_bytes = verify_pipeline_bytes
        if claim is not None and not verify_pipeline_bytes:
            raise ValueError("storage job claim is restricted to verified pipeline storage")
        self.claim = claim

    def _fence_claim(self, tenant_id: str) -> None:
        if self.claim is not None:
            if self.claim.tenant_id != tenant_id:
                raise JobOwnershipError("Storage claim tenant changed.")
            fence_storage_claim(self.storage.session, self.claim)

    async def store(
        self, input: StoreAssetInput, provider: AssetStorageProvider
    ) -> StoredAsset:
        if not self.enabled:
            raise RuntimeError("managed asset storage is disabled")
        asset = self.assets.session.get(AssetModel, input.asset_id)
        if asset is None or asset.tenant_id != input.tenant_id:
            raise LookupError(input.asset_id)
        if asset.content_hash != input.content_hash:
            raise ValueError("input content hash does not match internal asset")
        self._fence_claim(input.tenant_id)
        provider_name = getattr(provider, "provider_name", provider.__class__.__name__)
        record = self.storage.get_or_create(
            tenant_id=input.tenant_id,
            asset_id=input.asset_id,
            content_hash=input.content_hash,
            storage_provider=provider_name,
            storage_class=self.storage_class,
        )
        if record.status == "stored":
            existing = StoredAsset(
                storage_key=f"google-drive:{record.remote_file_id}",
                content_hash=record.content_hash,
                storage_provider=record.storage_provider,
                remote_file_id=record.remote_file_id,
                remote_folder_id=record.remote_folder_id,
                web_url=record.web_url,
            )
            if self.verify_pipeline_bytes:
                size = asset.size_bytes
                validate_expected_identity(input.content_hash, size)
                if input.size_bytes is not None and (
                    type(input.size_bytes) is not int or input.size_bytes != size
                ):
                    raise StorageProviderError(
                        "Stored object size conflicts with asset identity.",
                        retryable=False, code="managed_storage_source_identity_mismatch",
                    )
                # Existing receipt is not byte evidence; do not read source.
                self.storage.session.commit()
                await verify_remote_content(provider, replace(input, size_bytes=size), existing)
            return existing
        if self.verify_pipeline_bytes:
            self.storage.fence_verified_candidate(
                record, remote_folder_id=self.staging_folder_id,
                maximum_bytes=self.staging_max_bytes,
            )
        else:
            self.storage.fence_legacy_candidate(
                record, remote_folder_id=self.staging_folder_id,
                maximum_bytes=self.staging_max_bytes,
            )
        if self.staging_folder_id:
            self.storage.reserve_staging_upload(
                record,
                remote_folder_id=self.staging_folder_id,
                bytes_required=asset.size_bytes or input.size_bytes or 0,
                maximum_bytes=self.staging_max_bytes,
            )
        else:
            self.storage.mark_uploading(record)
        if self.verify_pipeline_bytes:
            self.storage.mark_verified_inflight(record)
        expected_size = asset.size_bytes
        attempt = record.attempt_count if self.verify_pipeline_bytes else None
        self.storage.session.commit()
        provider_started = False
        try:
            if self.verify_pipeline_bytes:
                async with verified_upload_input(input, expected_size=expected_size) as verified:
                    # Once the provider adapter is entered, a timeout, failure,
                    # or cancellation cannot prove a remote file was not created.
                    if self.claim is not None:
                        self._fence_claim(input.tenant_id)
                        self.storage.fence_verified_attempt(record, attempt=attempt)
                        self.storage.session.commit()
                    provider_started = True
                    result = await provider.store_asset(verified)
                if result.content_hash != input.content_hash or (
                    result.size_bytes is not None and result.size_bytes != expected_size
                ):
                    raise StorageProviderError(
                        "storage receipt conflicts with verified upload identity",
                        retryable=False, code="managed_storage_receipt_identity_mismatch",
                    )
            else:
                result = await provider.store_asset(input)
            if not result.remote_file_id or not result.remote_folder_id:
                raise StorageProviderError("storage provider returned incomplete identity", retryable=True)
            if self.verify_pipeline_bytes:
                await verify_remote_content(provider, replace(input, size_bytes=expected_size), result)
                self._fence_claim(input.tenant_id)
                self.storage.fence_verified_attempt(record, attempt=attempt)
                self._fence_claim(input.tenant_id)
            self.storage.mark_stored(
                record,
                remote_file_id=result.remote_file_id,
                remote_folder_id=result.remote_folder_id,
                web_url=result.web_url,
            )
            self.storage.session.commit()
            return result
        except asyncio.CancelledError:
            if self.verify_pipeline_bytes and not provider_started:
                # Only release our own generation and only before provider entry.
                try:
                    self._fence_claim(input.tenant_id)
                    self.storage.fence_verified_attempt(record, attempt=attempt)
                    self._fence_claim(input.tenant_id)
                    self.storage.mark_failure(
                        record, retryable=True, error_code=PREUPLOAD_RETRY,
                        error_message="Source capture interrupted before provider upload.",
                        max_attempts=self.max_attempts,
                    )
                    self.storage.session.commit()
                except Exception:
                    self.storage.session.rollback()
            # Once provider entry occurred, keep the durable reservation.
            raise
        except JobOwnershipError:
            self.storage.session.rollback()
            raise
        except StorageProviderError as exc:
            if self.verify_pipeline_bytes and provider_started:
                self.storage.session.rollback()
                if exc.code in {
                    "managed_storage_remote_identity_mismatch",
                    "managed_storage_receipt_identity_mismatch",
                    RECONCILIATION_REQUIRED,
                }:
                    raise
                raise StorageProviderError(
                    "Managed storage provider outcome requires reconciliation.",
                    retryable=self.claim is not None and exc.retryable,
                    code=RECONCILIATION_REQUIRED,
                ) from exc
            if self.verify_pipeline_bytes:
                self._fence_claim(input.tenant_id)
                self.storage.fence_verified_attempt(record, attempt=attempt)
                self._fence_claim(input.tenant_id)
            self.storage.mark_failure(
                record,
                retryable=exc.retryable,
                error_code=(PREUPLOAD_RETRY if exc.retryable else exc.code)
                    if self.verify_pipeline_bytes else type(exc).__name__,
                error_message=str(exc),
                max_attempts=self.max_attempts,
            )
            self.storage.session.commit()
            raise
        except Exception as exc:
            if self.verify_pipeline_bytes and provider_started:
                self.storage.session.rollback()
                raise StorageProviderError(
                    "Managed storage provider outcome requires reconciliation.",
                    retryable=self.claim is not None,
                    code=RECONCILIATION_REQUIRED,
                ) from exc
            if self.verify_pipeline_bytes:
                self._fence_claim(input.tenant_id)
                self.storage.fence_verified_attempt(record, attempt=attempt)
                self._fence_claim(input.tenant_id)
            self.storage.mark_failure(
                record,
                retryable=True,
                error_code=PREUPLOAD_RETRY if self.verify_pipeline_bytes else type(exc).__name__,
                error_message=str(exc),
                max_attempts=self.max_attempts,
            )
            self.storage.session.commit()
            raise
