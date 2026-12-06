"""Read-only current-revision verification using existing CAM provider access.

This server-only integration is deliberately not a worker or public route.
It can stage a bounded immutable JPEG in memory. It does not enqueue work
or mutate asset/link/pipeline state.
TenantSourceResolver may refresh an existing OAuth credential as usual.
"""
from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from typing import Any

from sqlalchemy import select

from app.domain.providers.contracts import OpenSourceAssetInput
from app.modules.assets.model import ExternalSourceModel, SourceAssetModel
from app.modules.assets.source_credentials import source_credential_contract
from app.modules.explorer.tenant_source import TenantSourceResolver
from app.modules.pipeline.revision_evidence import (
    ApprovedDigestEvidence, RevisionEvidenceError, RevisionIdentity,
    RevisionReceipt, RevisionSnapshot, require_same_active_snapshot,
    verify_revision_stream,
)
from app.modules.pipeline.revision_staging import MAX_STAGE_BYTES, MAX_STAGE_PIXELS, VerifiedRevisionBytes, bounded_capture
from app.providers.microsoft.onedrive_mapper import make_item_id, parse_item_id
from app.providers.source_factory import create_source_provider


# Reject ambiguous path segments before calling the existing clients.
# Unsupported opaque IDs are a review case, not a reason to relax this gate.
_SEGMENT = re.compile(r"[A-Za-z0-9_!.-]{1,1024}")
_SHA256 = re.compile(r"[0-9A-Fa-f]{64}")


def _segment(value: Any) -> str:
    if not isinstance(value, str) or not _SEGMENT.fullmatch(value) or value in (".", ".."):
        raise RevisionEvidenceError("unsupported source item identifier")
    return value


def _size(value: Any) -> int:
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,19}", value):
        value = int(value)
    if type(value) is not int or not 0 < value <= 2**63 - 1:
        raise RevisionEvidenceError("source size unavailable")
    return value


def _checksum(*values: Any) -> str | None:
    value = next((v for v in values if v), None)
    if value is not None and not isinstance(value, str):
        raise RevisionEvidenceError("malformed provider checksum")
    return value


class CurrentRevisionReader:
    """Verify current bytes for a single server-authorized source snapshot.

    Caller must already authorize the exact tenant/source and approved digest.
    No user-facing route accepts these objects. The result is a read receipt,
    not durable authorization for a link handoff or re-ingestion.
    """

    def __init__(self, session_factory: Callable, *,
                 provider_factory: Callable = create_source_provider,
                 access_resolver_factory: Callable = TenantSourceResolver):
        self.session_factory = session_factory
        self.provider_factory = provider_factory
        self.access_resolver_factory = access_resolver_factory

    def _binding(self, expected: RevisionSnapshot) -> str:
        identity = expected.identity
        with self.session_factory() as session:
            row = session.execute(
                select(SourceAssetModel, ExternalSourceModel)
                .join(ExternalSourceModel,
                      (ExternalSourceModel.tenant_id == SourceAssetModel.tenant_id)
                      & (ExternalSourceModel.id == SourceAssetModel.external_source_id))
                .where(
                    SourceAssetModel.tenant_id == identity.tenant_id,
                    SourceAssetModel.id == identity.source_asset_id,
                    SourceAssetModel.external_source_id == identity.external_source_id,
                    SourceAssetModel.external_asset_id == identity.external_asset_id,
                    SourceAssetModel.deleted_at.is_(None),
                    SourceAssetModel.is_folder.is_(False),
                    ExternalSourceModel.tenant_id == identity.tenant_id,
                    ExternalSourceModel.id == identity.external_source_id,
                    ExternalSourceModel.source_type == identity.provider,
                    ExternalSourceModel.status == "active",
                )
            ).one_or_none()
            if row is None:
                raise RevisionEvidenceError("current source binding unavailable")
            asset, source = row
            if (asset.provider_version != identity.marker
                or asset.size_bytes != expected.size_bytes
                or asset.provider_checksum != expected.opaque_checksum
                or not source.oauth_connection_id):
                raise RevisionEvidenceError("persisted source snapshot changed")
            return source.oauth_connection_id

    @staticmethod
    async def _metadata(provider, expected: RevisionSnapshot):
        identity = expected.identity
        if identity.provider == "google_drive":
            file_id = _segment(identity.external_asset_id)
            # Existing authenticated GoogleDriveClient; no new URL or token path.
            data = await provider.client._get(
                f"/files/{file_id}",
                {"fields": "id,headRevisionId,size,trashed,mimeType,sha256Checksum,sha1Checksum,md5Checksum",
                 "supportsAllDrives": "true"},
            )
            if (not isinstance(data, dict) or data.get("id") != file_id
                or data.get("trashed") is not False
                or not isinstance(data.get("mimeType"), str)
                or not data["mimeType"].startswith("image/")):
                raise RevisionEvidenceError("Drive source unavailable or not an image")
            marker = data.get("headRevisionId")
            checksum = _checksum(data.get("sha256Checksum"), data.get("sha1Checksum"),
                                 data.get("md5Checksum"))
            # Only the explicitly named, fresh SHA-256 field has this meaning.
            digest = data.get("sha256Checksum")
            if digest is not None and (not isinstance(digest, str) or not _SHA256.fullmatch(digest)):
                raise RevisionEvidenceError("invalid Drive SHA-256 metadata")
            digest = digest.lower() if digest is not None else None
        elif identity.provider == "onedrive":
            try:
                drive_id, item_id = parse_item_id(identity.external_asset_id)
            except ValueError as exc:
                raise RevisionEvidenceError("invalid OneDrive source identity") from exc
            _segment(drive_id)
            _segment(item_id)
            # Same delegated /me/drive scope as the existing media opener.
            data = await provider.client._get(
                f"/me/drive/items/{item_id}",
                {"$select": "id,parentReference,eTag,cTag,size,file,folder,deleted"},
            )
            if not isinstance(data, dict) or data.get("id") != item_id:
                raise RevisionEvidenceError("OneDrive item identity changed")
            parent = data.get("parentReference")
            file_data = data.get("file")
            if (not isinstance(parent, dict) or not isinstance(parent.get("driveId"), str)
                or make_item_id(parent["driveId"], item_id) != identity.external_asset_id
                or not isinstance(file_data, dict) or "folder" in data or "deleted" in data
                or not isinstance(file_data.get("mimeType"), str)
                or not file_data["mimeType"].startswith("image/")):
                raise RevisionEvidenceError("OneDrive source unavailable or wrong drive")
            marker = data.get("eTag") if identity.marker_kind == "graph_etag" else data.get("cTag")
            hashes = file_data.get("hashes") or {}
            if not isinstance(hashes, dict):
                raise RevisionEvidenceError("malformed OneDrive checksum metadata")
            checksum = _checksum(hashes.get("sha256Hash"), hashes.get("sha1Hash"))
            # Graph sha256Hash is not officially supported. Shape is not proof.
            digest = None
        else:
            raise RevisionEvidenceError("unsupported current revision provider")

        observed_identity = RevisionIdentity(
            tenant_id=identity.tenant_id, external_source_id=identity.external_source_id,
            source_asset_id=identity.source_asset_id, external_asset_id=identity.external_asset_id,
            provider=identity.provider, marker_kind=identity.marker_kind, marker=marker,
        )
        return RevisionSnapshot(observed_identity, _size(data.get("size")), checksum), digest

    async def verify(self, expected: RevisionSnapshot, *,
                     approved_digest: ApprovedDigestEvidence | None = None,
                     max_bytes: int = 25_000_000,
                     timeout_seconds: float = 120.0) -> RevisionReceipt:
        return await self._verify(
            expected, approved_digest=approved_digest, max_bytes=max_bytes,
            timeout_seconds=timeout_seconds,
        )

    async def stage_jpeg(self, expected: RevisionSnapshot, *,
                         approved_digest: ApprovedDigestEvidence | None = None,
                         max_bytes: int = MAX_STAGE_BYTES,
                         max_pixels: int = MAX_STAGE_PIXELS,
                         timeout_seconds: float = 120.0) -> VerifiedRevisionBytes:
        """Stage exact bytes from this verified read, never a second URL read.

        Bounded in-process draft, not durable storage or a handoff grant.
        Only a server-owned, admitted caller may retain the returned bytes.
        """
        if type(max_bytes) is not int or not 0 < max_bytes <= MAX_STAGE_BYTES:
            raise RevisionEvidenceError("invalid staging byte limit")
        if type(max_pixels) is not int or not 0 < max_pixels <= MAX_STAGE_PIXELS:
            raise RevisionEvidenceError("invalid staging pixel limit")
        captured = bytearray()
        try:
            receipt = await self._verify(
                expected, approved_digest=approved_digest, max_bytes=max_bytes,
                timeout_seconds=timeout_seconds, captured=captured,
            )
            # The immutable copy remains identical to the receipt. Clear the
            # mutable buffer before image decoding to reduce peak memory.
            data = bytes(captured)
            captured.clear()
            return VerifiedRevisionBytes.from_jpeg(receipt, data, max_pixels=max_pixels)
        finally:
            captured.clear()

    async def _verify(self, expected: RevisionSnapshot, *,
                      approved_digest: ApprovedDigestEvidence | None,
                      max_bytes: int, timeout_seconds: float,
                      captured: bytearray | None = None) -> RevisionReceipt:
        if not isinstance(expected, RevisionSnapshot) or not expected.active:
            raise RevisionEvidenceError("active source snapshot required")
        identity = expected.identity
        allowed = {
            "google_drive": ("drive_head_revision_id",),
            "onedrive": ("graph_etag", "graph_ctag"),
        }
        if identity.marker_kind not in allowed.get(identity.provider, ()):
            raise RevisionEvidenceError("current revision selector required")
        if type(max_bytes) is not int or max_bytes <= 0 or expected.size_bytes > max_bytes:
            raise RevisionEvidenceError("revision exceeds byte limit")
        if type(timeout_seconds) not in (int, float) or not 0 < timeout_seconds <= 120:
            raise RevisionEvidenceError("invalid revision deadline")
        if approved_digest is not None and (
            not isinstance(approved_digest, ApprovedDigestEvidence)
            or approved_digest.identity != identity
        ):
            raise RevisionEvidenceError("approved digest identity mismatch")
        if identity.provider == "onedrive" and approved_digest is None:
            raise RevisionEvidenceError("OneDrive requires independently approved SHA-256")

        async def run():
            connection = self._binding(expected)
            contract = source_credential_contract(identity.provider)
            with self.session_factory() as session:
                access = await self.access_resolver_factory(session).resolve(
                    tenant_id=identity.tenant_id,
                    external_source_id=identity.external_source_id,
                )
            if (
                access.external_source_id != identity.external_source_id
                or access.source_type != identity.provider
                or access.oauth_connection_id != connection
                or access.provider != contract.provider
                or access.connection_purpose != contract.connection_purpose
            ):
                raise RevisionEvidenceError("source access binding changed")
            async with self.provider_factory(contract.adapter_key, access.access_token) as provider:
                if provider.source_type != identity.provider:
                    raise RevisionEvidenceError("provider type mismatch")
                before, digest = await self._metadata(provider, expected)
                require_same_active_snapshot(expected, before)
                if approved_digest is None:
                    if digest is None:
                        raise RevisionEvidenceError("trusted Drive SHA-256 unavailable")
                    authority = ApprovedDigestEvidence(identity, digest)
                else:
                    authority = approved_digest
                    if digest is not None and digest != authority.expected_sha256:
                        raise RevisionEvidenceError("approved SHA-256 conflicts with Drive metadata")
                stream = await provider.open_download_stream(OpenSourceAssetInput(
                    source_id=identity.external_source_id,
                    external_asset_id=identity.external_asset_id,
                ))
                try:
                    async def after():
                        observed, after_digest = await self._metadata(provider, expected)
                        if after_digest != digest or self._binding(expected) != connection:
                            raise RevisionEvidenceError("source verification binding changed")
                        return observed

                    chunks = stream.body if captured is None else bounded_capture(
                        stream.body, captured, min(expected.size_bytes, max_bytes)
                    )
                    return await verify_revision_stream(
                        expected=expected, before=before, chunks=chunks,
                        read_after=after, authority=authority, max_bytes=max_bytes,
                        status_code=stream.status_code,
                    )
                finally:
                    await stream.close()

        return await asyncio.wait_for(run(), timeout=timeout_seconds)
