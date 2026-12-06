"""Draft source revision identity and verified byte-read contract.

No network, database, provider authority, or durable writes are granted here.
Only trusted server-side adapters/operators may supply read evidence.
This module is not yet wired into the download or link-handoff path.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field

_DOMAIN = "cam.source-revision.v1"
_MARKER_KINDS = {
    "onedrive": frozenset(("graph_etag", "graph_ctag", "graph_version_id")),
    "sharepoint": frozenset(("graph_etag", "graph_ctag", "graph_version_id")),
    "google_drive": frozenset(("drive_head_revision_id", "drive_blob_revision_id")),
}
_PINNED_KINDS = frozenset(("graph_version_id", "drive_blob_revision_id"))
_SHA256 = re.compile(r"[0-9a-f]{64}")


class RevisionEvidenceError(ValueError):
    """Revision evidence is incomplete or inconsistent; no receipt is valid."""


def _opaque(value: str, limit: int) -> None:
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or len(value.encode("utf-8")) > limit
        or any(ord(c) < 32 or ord(c) == 127 for c in value)
    ):
        raise RevisionEvidenceError("invalid revision identity field")


def _positive(value: int) -> None:
    if type(value) is not int or value <= 0:
        raise RevisionEvidenceError("invalid revision byte size")


@dataclass(frozen=True, slots=True)
class RevisionIdentity:
    tenant_id: str = field(repr=False)
    external_source_id: str = field(repr=False)
    source_asset_id: str = field(repr=False)
    external_asset_id: str = field(repr=False)
    provider: str
    marker_kind: str
    marker: str = field(repr=False)

    def __post_init__(self) -> None:
        for value, limit in (
            (self.tenant_id, 255), (self.external_source_id, 255),
            (self.source_asset_id, 255), (self.external_asset_id, 1024),
            (self.marker, 1024),
        ):
            _opaque(value, limit)
        if (
            not isinstance(self.provider, str)
            or not isinstance(self.marker_kind, str)
            or self.marker_kind not in _MARKER_KINDS.get(self.provider, ())
        ):
            raise RevisionEvidenceError("unsupported revision selector")

    @property
    def origin_id(self) -> str:
        """Deterministic scheduling identity, NOT the SHA-256 of the asset."""
        parts = [
            _DOMAIN, self.tenant_id, self.external_source_id, self.source_asset_id,
            self.external_asset_id, self.provider, self.marker_kind, self.marker,
        ]
        return hashlib.sha256(
            json.dumps(parts, ensure_ascii=True, separators=(",", ":")).encode("ascii")
        ).hexdigest()


@dataclass(frozen=True, slots=True)
class RevisionSnapshot:
    identity: RevisionIdentity
    size_bytes: int
    opaque_checksum: str | None = field(default=None, repr=False)
    active: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.identity, RevisionIdentity) or type(self.active) is not bool:
            raise RevisionEvidenceError("invalid revision snapshot")
        _positive(self.size_bytes)
        if self.opaque_checksum is not None:
            _opaque(self.opaque_checksum, 1024)


@dataclass(frozen=True, slots=True)
class PinnedReadEvidence:
    """Only a trusted adapter may attest an actual version-addressed read.

    An ETag, cTag, headRevisionId, or equal before/after metadata alone is
    not an attestation that a content stream was bound to a version.
    """
    identity: RevisionIdentity

    def __post_init__(self) -> None:
        if (
            not isinstance(self.identity, RevisionIdentity)
            or self.identity.marker_kind not in _PINNED_KINDS
        ):
            raise RevisionEvidenceError("not an immutable content selector")


@dataclass(frozen=True, slots=True)
class ApprovedDigestEvidence:
    """Expected SHA-256 from a separately reviewed source of truth.

    Never construct this from opaque provider_checksum solely because it
    looks like a SHA-256. The trusted integration must establish provenance.
    """
    identity: RevisionIdentity
    expected_sha256: str = field(repr=False)

    def __post_init__(self) -> None:
        if (
            not isinstance(self.identity, RevisionIdentity)
            or not isinstance(self.expected_sha256, str)
            or not _SHA256.fullmatch(self.expected_sha256)
        ):
            raise RevisionEvidenceError("invalid expected raw SHA-256")


@dataclass(frozen=True, slots=True)
class RevisionReceipt:
    snapshot: RevisionSnapshot
    content_sha256: str
    size_bytes: int
    proof_kind: str


def require_same_active_snapshot(expected: RevisionSnapshot, observed: RevisionSnapshot) -> None:
    if (
        not isinstance(expected, RevisionSnapshot)
        or not isinstance(observed, RevisionSnapshot)
        or not expected.active
        or not observed.active
        or observed != expected
    ):
        raise RevisionEvidenceError("revision snapshot changed or unavailable")


async def verify_revision_stream(
    *, expected: RevisionSnapshot, before: RevisionSnapshot,
    chunks: AsyncIterator[bytes],
    read_after: Callable[[], Awaitable[RevisionSnapshot]],
    authority: PinnedReadEvidence | ApprovedDigestEvidence,
    max_bytes: int, status_code: int,
) -> RevisionReceipt:
    """Produce a receipt only for the complete, bounded and verified bytes.

    Caller owns stream lifetime, deadline, MIME validation and staging.
    No content is retained here. Provider/current metadata and database
    row locks must be rechecked by the future atomic handoff integration.
    """
    require_same_active_snapshot(expected, before)
    _positive(max_bytes)
    if type(status_code) is not int or status_code != 200:
        raise RevisionEvidenceError("complete revision response required")
    if expected.size_bytes > max_bytes:
        raise RevisionEvidenceError("revision exceeds byte limit")
    if not isinstance(authority, (PinnedReadEvidence, ApprovedDigestEvidence)):
        raise RevisionEvidenceError("trusted byte-read evidence required")
    if authority.identity != expected.identity:
        raise RevisionEvidenceError("read identity does not match target")

    sha = hashlib.sha256()
    size = 0
    async for chunk in chunks:
        if not isinstance(chunk, bytes):
            raise RevisionEvidenceError("invalid byte stream")
        size += len(chunk)
        if size > max_bytes or size > expected.size_bytes:
            raise RevisionEvidenceError("revision exceeds declared size or byte limit")
        sha.update(chunk)
    if size != expected.size_bytes:
        raise RevisionEvidenceError("incomplete revision byte stream")
    content_sha256 = sha.hexdigest()
    if isinstance(authority, ApprovedDigestEvidence):
        if content_sha256 != authority.expected_sha256:
            raise RevisionEvidenceError("revision content SHA-256 mismatch")
        proof = "approved_sha256"
    else:
        proof = "provider_bound_revision"

    require_same_active_snapshot(expected, await read_after())
    return RevisionReceipt(expected, content_sha256, size, proof)


def require_handoff_snapshot(
    receipt: RevisionReceipt, current: RevisionSnapshot,
    *, expected_previous_asset_id: str | None, current_asset_id: str | None,
) -> None:
    """Pure precondition for a future transaction holding the source row lock.

    This does not authorize or perform a relink, and is not a substitute
    for verifying the persisted receipt, staging bytes and owned lease.
    """
    require_same_active_snapshot(receipt.snapshot, current)
    if (
        receipt.size_bytes != current.size_bytes
        or not isinstance(receipt.content_sha256, str)
        or not _SHA256.fullmatch(receipt.content_sha256)
        or receipt.proof_kind not in ("approved_sha256", "provider_bound_revision")
        or (receipt.proof_kind == "provider_bound_revision"
            and current.identity.marker_kind not in _PINNED_KINDS)
    ):
        raise RevisionEvidenceError("invalid revision receipt")
    if expected_previous_asset_id != current_asset_id:
        raise RevisionEvidenceError("current source link changed")
