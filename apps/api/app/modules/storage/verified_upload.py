"""Verify pipeline source bytes before any managed-storage provider write.

This opt-in path is bounded to the existing download stage's default
25 MB source limit. Uses a private temporary file (not a durable receipt).
It neither reopens the source nor authorizes any remote object deletion.
"""
from __future__ import annotations

import asyncio
import hashlib
import re
import tempfile
from contextlib import asynccontextmanager
from dataclasses import replace

from app.domain.providers.contracts import StorageProviderError, StoreAssetInput

MAX_VERIFIED_UPLOAD_BYTES = 25_000_000
VERIFY_TIMEOUT_SECONDS = 120.0
_SHA256 = re.compile(r"[0-9a-f]{64}")


def _identity_error(message: str, code: str = "managed_storage_source_identity_mismatch"):
    return StorageProviderError(message, retryable=False, code=code)


@asynccontextmanager
async def verified_upload_input(input: StoreAssetInput, *, expected_size: int | None):
    if not isinstance(input.content_hash, str) or not _SHA256.fullmatch(input.content_hash):
        raise _identity_error("invalid expected asset SHA-256")
    if type(expected_size) is not int or not 0 < expected_size <= MAX_VERIFIED_UPLOAD_BYTES:
        raise _identity_error("asset size outside verified pipeline upload bounds",
                              "managed_storage_source_size_unverified")
    if input.size_bytes is not None and (
        type(input.size_bytes) is not int or input.size_bytes != expected_size
    ):
        raise _identity_error("upload size conflicts with asset identity")

    # Anonymous/private tempfile where supported, always scoped to this call.
    # No user path, named artifact reuse or cleanup of unrelated files.
    with tempfile.TemporaryFile(mode="w+b") as staged:
        async def capture():
            size = 0
            sha = hashlib.sha256()
            async for chunk in input.body:
                if type(chunk) is not bytes:
                    raise _identity_error("invalid source byte stream")
                size += len(chunk)
                if size > expected_size:
                    raise _identity_error("source size exceeds asset identity")
                if staged.write(chunk) != len(chunk):
                    raise OSError("short temporary storage write")
                sha.update(chunk)
            if size != expected_size or sha.hexdigest() != input.content_hash:
                raise _identity_error("source bytes do not match asset SHA-256 and size")
            staged.flush()
            staged.seek(0)

        try:
            await asyncio.wait_for(capture(), timeout=VERIFY_TIMEOUT_SECONDS)
        except TimeoutError as exc:
            raise StorageProviderError(
                "source verification timed out", retryable=True,
                code="managed_storage_source_verification_timeout",
            ) from exc

        async def verified_body():
            while chunk := staged.read(64 * 1024):
                yield chunk

        yield replace(input, body=verified_body(), size_bytes=expected_size)
