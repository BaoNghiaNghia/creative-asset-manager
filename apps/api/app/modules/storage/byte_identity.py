"""Bounded source-pipeline storage identity verification.

No durable storage, database access or provider selection here. The 25 MB
limit matches the source download stage, not generated video or direct
provider uploads. Callers must bound aggregate worker concurrency.
"""
from __future__ import annotations

import asyncio
import hashlib
import re
from collections.abc import AsyncIterator

from app.domain.providers.contracts import (
    OpenStoredAssetInput, StorageProviderError, StoreAssetInput, StoredAsset,
)

MAX_PIPELINE_STORAGE_BYTES = 25_000_000


def validate_expected_identity(expected_sha256: str, expected_size: int) -> None:
    if (not isinstance(expected_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_sha256)
        or type(expected_size) is not int or not 0 < expected_size <= MAX_PIPELINE_STORAGE_BYTES):
        raise StorageProviderError(
            "Source storage requires a bounded known SHA-256 and byte size.",
            retryable=False, code="managed_storage_source_identity_unverified",
        )


async def collect_verified_bytes(body: AsyncIterator[bytes], *, expected_sha256: str,
                                 expected_size: int) -> bytes:
    validate_expected_identity(expected_sha256, expected_size)
    captured = bytearray()
    digest = hashlib.sha256()
    try:
        async for chunk in body:
            if not isinstance(chunk, bytes) or len(captured) + len(chunk) > expected_size:
                raise StorageProviderError(
                    "Source stream size or identity changed.",
                    retryable=False, code="managed_storage_source_identity_mismatch",
                )
            captured.extend(chunk)
            digest.update(chunk)
        if len(captured) != expected_size or digest.hexdigest() != expected_sha256:
            raise StorageProviderError(
                "Source stream SHA-256 or byte size changed.",
                retryable=False, code="managed_storage_source_identity_mismatch",
            )
        return bytes(captured)
    finally:
        captured.clear()


async def verify_remote_content(provider, input: StoreAssetInput, stored: StoredAsset) -> None:
    validate_expected_identity(input.content_hash, input.size_bytes)
    if (stored.content_hash != input.content_hash or not stored.remote_file_id
        or not stored.remote_folder_id):
        raise StorageProviderError(
            "Managed storage receipt identity mismatch.",
            retryable=False, code="managed_storage_remote_identity_mismatch",
        )

    async def verify():
        verifier = getattr(provider, "verify_stored_content", None)
        if callable(verifier):
            await verifier(input, stored)
            return
        # Other adapters can prove bytes by a complete bounded readback.
        stream = await provider.open_asset(OpenStoredAssetInput(
            tenant_id=input.tenant_id, asset_id=input.asset_id,
            remote_file_id=stored.remote_file_id, content_type=input.content_type,
            size_bytes=input.size_bytes,
        ))
        try:
            try:
                await collect_verified_bytes(
                    stream.body, expected_sha256=input.content_hash, expected_size=input.size_bytes,
                )
            except StorageProviderError as exc:
                raise StorageProviderError(
                    "Managed storage readback identity mismatch.",
                    retryable=False, code="managed_storage_remote_identity_mismatch",
                ) from exc
        finally:
            await stream.close()

    try:
        await asyncio.wait_for(verify(), timeout=120)
    except TimeoutError as exc:
        raise StorageProviderError(
            "Managed storage content verification timed out.",
            retryable=True, code="managed_storage_verification_timeout",
        ) from exc
