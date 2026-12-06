"""Bounded immutable in-process JPEG staging for verified revision reads.

No disk paths, public URLs, durable receipts or DB writes. The intended
caller is an admitted server-side recovery operation, not an HTTP client.
"""
from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from io import BytesIO

from PIL import Image, ImageFile, UnidentifiedImageError

from app.modules.pipeline.revision_evidence import RevisionEvidenceError, RevisionReceipt

MAX_STAGE_BYTES = 25_000_000
# Conservative per-image cap for the initial JPEG recovery cohort. A later
# worker must separately bound aggregate concurrent memory and decoder work.
MAX_STAGE_PIXELS = 40_000_000


async def bounded_capture(body: AsyncIterator[bytes], target: bytearray,
                          limit: int) -> AsyncIterator[bytes]:
    """Capture only the same bounded chunks the verifier consumes."""
    if not isinstance(target, bytearray) or target or type(limit) is not int or not 0 < limit <= MAX_STAGE_BYTES:
        raise RevisionEvidenceError("invalid staging buffer")
    async for chunk in body:
        if not isinstance(chunk, bytes):
            raise RevisionEvidenceError("invalid revision byte stream")
        if len(target) + len(chunk) > limit:
            raise RevisionEvidenceError("staged revision exceeds byte limit")
        target.extend(chunk)
        yield chunk


@dataclass(frozen=True, slots=True)
class VerifiedRevisionBytes:
    """Immutable same-read bytes; not an authorization or durable receipt."""
    receipt: RevisionReceipt
    content: bytes = field(repr=False)
    width: int
    height: int

    def __post_init__(self) -> None:
        if (
            not isinstance(self.receipt, RevisionReceipt)
            or type(self.content) is not bytes
            or not 0 < len(self.content) <= MAX_STAGE_BYTES
            or len(self.content) != self.receipt.size_bytes
            or len(self.content) != self.receipt.snapshot.size_bytes
            or hashlib.sha256(self.content).hexdigest() != self.receipt.content_sha256
            or type(self.width) is not int or type(self.height) is not int
            or self.width <= 0 or self.height <= 0
            or self.width * self.height > MAX_STAGE_PIXELS
        ):
            raise RevisionEvidenceError("staged byte identity or dimensions invalid")

    @classmethod
    def from_jpeg(cls, receipt: RevisionReceipt, content: bytes, *,
                  max_pixels: int = MAX_STAGE_PIXELS) -> VerifiedRevisionBytes:
        if type(max_pixels) is not int or not 0 < max_pixels <= MAX_STAGE_PIXELS:
            raise RevisionEvidenceError("invalid staging pixel limit")
        if (
            not isinstance(receipt, RevisionReceipt)
            or type(content) is not bytes
            or not 0 < len(content) <= MAX_STAGE_BYTES
            or len(content) != receipt.size_bytes
            or len(content) != receipt.snapshot.size_bytes
            or hashlib.sha256(content).hexdigest() != receipt.content_sha256
        ):
            raise RevisionEvidenceError("staged bytes do not match verified receipt")
        # Do not change Pillow's process-wide settings. If another caller
        # relaxed truncated-image handling, fail closed rather than claiming
        # complete decode validation. Only JPEG is eligible in this draft.
        if ImageFile.LOAD_TRUNCATED_IMAGES:
            raise RevisionEvidenceError("strict image decode unavailable")
        try:
            with Image.open(BytesIO(content), formats=["JPEG"]) as decoded:
                width, height = decoded.size
                if decoded.format != "JPEG" or getattr(decoded, "n_frames", 1) != 1:
                    raise RevisionEvidenceError("single JPEG required")
                if width <= 0 or height <= 0 or width * height > max_pixels:
                    raise RevisionEvidenceError("JPEG exceeds staging pixel limit")
                decoded.verify()
            # JPEG verify() alone does not guarantee all scan data decodes.
            with Image.open(BytesIO(content), formats=["JPEG"]) as decoded:
                if decoded.size != (width, height):
                    raise RevisionEvidenceError("JPEG dimensions changed")
                decoded.load()
        except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError) as exc:
            raise RevisionEvidenceError("strict JPEG decode failed") from exc
        return cls(receipt, content, width, height)

    @property
    def mime_type(self) -> str:
        return "image/jpeg"

    async def chunks(self, chunk_size: int = 64 * 1024) -> AsyncIterator[bytes]:
        if type(chunk_size) is not int or not 0 < chunk_size <= MAX_STAGE_BYTES:
            raise RevisionEvidenceError("invalid staged chunk size")
        # Immutable bytes allow a later admitted handoff to hash and consume
        # the same object without reopening a mutable provider path.
        for offset in range(0, len(self.content), chunk_size):
            yield self.content[offset:offset + chunk_size]
