"""No-provider/no-DB staged JPEG contracts and mocked reader integration."""
import asyncio
import hashlib
from dataclasses import replace
from io import BytesIO
from unittest.mock import patch

import pytest
from PIL import Image

from app.modules.pipeline.revision_evidence import ApprovedDigestEvidence, RevisionEvidenceError, RevisionReceipt
from app.modules.pipeline.revision_staging import MAX_STAGE_BYTES, MAX_STAGE_PIXELS, VerifiedRevisionBytes, bounded_capture
from test_current_revision_reader_readonly import fixture


def jpeg():
    buf = BytesIO()
    Image.new("RGB", (24, 18), (200, 20, 40)).save(buf, format="JPEG")
    return buf.getvalue()


def target_for(data):
    f = fixture()
    sha = hashlib.sha256(data).hexdigest()
    f.target = replace(f.target, size_bytes=len(data))
    f.asset.size_bytes = len(data)
    f.metadata["size"] = len(data)
    f.metadata["file"]["mimeType"] = "image/jpeg"
    f.approved = ApprovedDigestEvidence(f.target.identity, sha)
    async def chunks():
        for offset in range(0, len(data), 37):
            yield data[offset:offset + 37]
    f.adapter.open_download_stream.return_value.body = chunks()
    f.adapter.open_download_stream.return_value.content_type = "image/jpeg"
    return f


def stage(f, **kwargs):
    return asyncio.run(f.reader.stage_jpeg(f.target, approved_digest=f.approved, **kwargs))


def receipt_for(data):
    f = target_for(data)
    return RevisionReceipt(f.target, hashlib.sha256(data).hexdigest(), len(data), "approved_sha256")


async def collect(iterator):
    return b"".join([chunk async for chunk in iterator])


def test_exact_same_read_jpeg_staged_without_second_provider_request():
    data = jpeg()
    f = target_for(data)
    result = stage(f)
    assert result.content == data
    assert result.receipt.content_sha256 == hashlib.sha256(data).hexdigest()
    assert result.mime_type == "image/jpeg" and (result.width, result.height) == (24, 18)
    assert asyncio.run(collect(result.chunks(31))) == data
    assert asyncio.run(collect(result.chunks())) == data
    f.adapter.open_download_stream.assert_awaited_once()
    f.close.assert_awaited_once()
    assert f.adapter.client._get.await_count == 2
    f.db.commit.assert_not_called()


def test_capture_limit_does_not_append_overflow_chunk():
    target = bytearray()
    async def body():
        yield b"ab"
        yield b"cdef"
    with pytest.raises(RevisionEvidenceError, match="byte limit"):
        asyncio.run(collect(bounded_capture(body(), target, 5)))
    assert target == b"ab"


def test_digest_mismatch_not_returned_as_stage():
    f = target_for(jpeg())
    f.approved = ApprovedDigestEvidence(f.target.identity, "e" * 64)
    with pytest.raises(RevisionEvidenceError, match="SHA-256 mismatch"):
        stage(f)
    f.close.assert_awaited_once()


def test_after_metadata_drift_not_returned_as_stage():
    f = target_for(jpeg())
    f.adapter.client._get.side_effect = [f.metadata, {**f.metadata, "eTag": "rev-b"}]
    with pytest.raises(RevisionEvidenceError):
        stage(f)
    f.close.assert_awaited_once()


def test_same_size_corruption_cannot_reuse_receipt():
    data = jpeg()
    altered = data[:-1] + bytes([data[-1] ^ 1])
    with pytest.raises(RevisionEvidenceError, match="do not match"):
        VerifiedRevisionBytes.from_jpeg(receipt_for(data), altered)


def test_stage_rejects_non_jpeg_even_when_digest_matches():
    buf = BytesIO()
    Image.new("RGB", (24, 18)).save(buf, format="PNG")
    f = target_for(buf.getvalue())
    with pytest.raises(RevisionEvidenceError, match="strict JPEG"):
        stage(f)
    f.close.assert_awaited_once()


def test_stage_rejects_truncated_jpeg_even_when_digest_matches():
    data = jpeg()[:-12]
    f = target_for(data)
    with pytest.raises(RevisionEvidenceError, match="strict JPEG"):
        stage(f)
    f.close.assert_awaited_once()


def test_pixel_limit_rejects_before_decode():
    f = target_for(jpeg())
    with pytest.raises(RevisionEvidenceError, match="pixel limit"):
        stage(f, max_pixels=431)
    f.close.assert_awaited_once()


@pytest.mark.parametrize("params", [
    {"max_bytes": MAX_STAGE_BYTES + 1}, {"max_bytes": 0},
    {"max_bytes": True}, {"max_pixels": MAX_STAGE_PIXELS + 1},
    {"max_pixels": 0}, {"max_pixels": True},
])
def test_hard_staging_caps_cannot_be_relaxed_by_caller(params):
    f = target_for(jpeg())
    with pytest.raises(RevisionEvidenceError, match="invalid staging"):
        stage(f, **params)
    f.db.execute.assert_not_called()
    f.adapter.open_download_stream.assert_not_awaited()


def test_loose_decoder_configuration_rejected_without_global_change():
    data = jpeg()
    with patch("PIL.ImageFile.LOAD_TRUNCATED_IMAGES", True):
        with pytest.raises(RevisionEvidenceError, match="strict image decode unavailable"):
            VerifiedRevisionBytes.from_jpeg(receipt_for(data), data)
        from PIL import ImageFile
        assert ImageFile.LOAD_TRUNCATED_IMAGES is True


def test_staged_content_is_immutable_not_printed_and_chunk_size_is_checked():
    data = jpeg()
    result = VerifiedRevisionBytes.from_jpeg(receipt_for(data), data)
    assert isinstance(result.content, bytes)
    assert "content=" not in repr(result)
    with pytest.raises((AttributeError, TypeError)):
        result.content = b"new"
    with pytest.raises(RevisionEvidenceError, match="chunk size"):
        asyncio.run(collect(result.chunks(0)))


def test_deadline_closes_reader_on_staging_timeout():
    f = target_for(jpeg())
    async def delayed():
        yield b"abc"
        await asyncio.sleep(10)
    f.adapter.open_download_stream.return_value.body = delayed()
    with pytest.raises(TimeoutError):
        stage(f, timeout_seconds=0.01)
    f.close.assert_awaited_once()


def test_direct_constructor_cannot_bypass_decode_or_fabricate_dimensions():
    data = b"not a JPEG"
    with pytest.raises(RevisionEvidenceError, match="strict JPEG"):
        VerifiedRevisionBytes(receipt_for(data), data)
    data = jpeg()
    with pytest.raises(TypeError):
        VerifiedRevisionBytes(receipt_for(data), data, width=1, height=1)
    result = VerifiedRevisionBytes(receipt_for(data), data)
    assert (result.width, result.height) == (24, 18)
