"""Strict remote content identity for source-pipeline managed storage.

Pre-upload staging is implemented by verified_upload_input. Readback
hashes bounded chunks without buffering the whole object in RAM.
"""
from __future__ import annotations

import asyncio
import hashlib
import re

from app.domain.providers.contracts import (
    OpenStoredAssetInput, StorageProviderError, StoreAssetInput, StoredAsset,
)
from app.modules.storage.verified_upload import MAX_VERIFIED_UPLOAD_BYTES


def validate_expected_identity(expected_sha256: str, expected_size: int) -> None:
    if (not isinstance(expected_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_sha256)
        or type(expected_size) is not int or not 0 < expected_size <= MAX_VERIFIED_UPLOAD_BYTES):
        raise StorageProviderError(
            "Source storage requires a bounded known SHA-256 and byte size.",
            retryable=False, code="managed_storage_source_identity_unverified",
        )


def _remote_mismatch():
    return StorageProviderError(
        "Managed storage readback identity mismatch.",
        retryable=False, code="managed_storage_remote_identity_mismatch",
    )


async def verify_remote_content(provider, input: StoreAssetInput, stored: StoredAsset) -> None:
    validate_expected_identity(input.content_hash, input.size_bytes)
    if (stored.content_hash != input.content_hash or not stored.remote_file_id
        or not stored.remote_folder_id):
        raise _remote_mismatch()

    async def verify():
        verifier = getattr(provider, "verify_stored_content", None)
        if callable(verifier):
            await verifier(input, stored)
            return
        # Other trusted adapters can prove bytes by complete bounded readback.
        stream = await provider.open_asset(OpenStoredAssetInput(
            tenant_id=input.tenant_id, asset_id=input.asset_id,
            remote_file_id=stored.remote_file_id, content_type=input.content_type,
            size_bytes=input.size_bytes,
        ))
        try:
            size = 0
            digest = hashlib.sha256()
            async for chunk in stream.body:
                if type(chunk) is not bytes or size + len(chunk) > input.size_bytes:
                    raise _remote_mismatch()
                size += len(chunk)
                digest.update(chunk)
            if size != input.size_bytes or digest.hexdigest() != input.content_hash:
                raise _remote_mismatch()
        finally:
            await stream.close()

    try:
        await asyncio.wait_for(verify(), timeout=120)
    except TimeoutError as exc:
        raise StorageProviderError(
            "Managed storage content verification timed out.",
            retryable=True, code="managed_storage_verification_timeout",
        ) from exc
