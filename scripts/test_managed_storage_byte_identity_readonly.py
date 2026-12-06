"""Mocked pipeline upload identity contracts; no DB or provider network."""
import asyncio
import hashlib
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.domain.providers.contracts import AssetDownloadStream, StorageProviderError, StoreAssetInput, StoredAsset
from app.modules.pipeline.stages import _complete_storage_body
from app.modules.storage.service import ManagedAssetStorageService
from app.modules.storage.verified_upload import MAX_VERIFIED_UPLOAD_BYTES, verified_upload_input

DATA = b"source bytes"
SHA = hashlib.sha256(DATA).hexdigest()


async def chunks(*values):
    for value in values:
        yield value


def input_for(*values, **changes):
    return StoreAssetInput(**{
        "tenant_id": "tenant-a", "asset_id": "asset-a",
        "content_hash": SHA, "body": chunks(*values),
        "content_type": "image/jpeg", **changes,
    })


async def read_all(body):
    return b"".join([part async for part in body])


def collect(input, size=len(DATA)):
    async def run():
        async with verified_upload_input(input, expected_size=size) as verified:
            return await read_all(verified.body), verified
    return asyncio.run(run())


def test_verified_input_preserves_exact_bytes_and_metadata():
    original = input_for(DATA[:3], b"", DATA[3:], filename="image.jpg", destination_folder_id="folder-a")
    value, verified = collect(original)
    assert value == DATA
    assert verified.size_bytes == len(DATA)
    assert verified.tenant_id == original.tenant_id
    assert verified.content_hash == SHA
    assert verified.content_type == original.content_type
    assert verified.destination_folder_id == original.destination_folder_id
    assert verified.filename == original.filename
    assert verified.body is not original.body


@pytest.mark.parametrize("values", [
    (b"other bytes!",), (DATA[:-1],), (DATA, b"x"), (), (bytearray(DATA),),
])
def test_mismatched_or_incomplete_bytes_never_yield_verified_input(values):
    with pytest.raises(StorageProviderError) as exc:
        collect(input_for(*values))
    assert not exc.value.retryable
    assert exc.value.code == "managed_storage_source_identity_mismatch"


@pytest.mark.parametrize("size", [None, 0, -1, True, MAX_VERIFIED_UPLOAD_BYTES + 1])
def test_invalid_asset_size_rejected(size):
    with pytest.raises(StorageProviderError, match="outside verified"):
        collect(input_for(DATA), size)


@pytest.mark.parametrize("kwargs", [{"content_hash": "x" * 64}, {"size_bytes": 1}, {"size_bytes": True}])
def test_invalid_input_identity(kwargs):
    with pytest.raises(StorageProviderError):
        collect(input_for(DATA, **kwargs))


@pytest.mark.parametrize("status", [206, 304, 404, 500])
def test_partial_or_error_source_never_verified(status):
    stream = AssetDownloadStream(chunks(DATA), AsyncMock(), status_code=status)
    with pytest.raises(StorageProviderError, match="complete source response"):
        collect(input_for(body=_complete_storage_body(stream)))


def fixture(*, stored=False, enabled=True, verify=True):
    session = MagicMock()
    asset = NS(tenant_id="tenant-a", content_hash=SHA, size_bytes=len(DATA))
    session.get.return_value = asset
    assets = NS(session=session)
    storage = MagicMock()
    storage.session = session
    record = NS(status="stored" if stored else "pending", remote_file_id="old" if stored else None,
                attempt_count=0, last_error_code=None,
                remote_folder_id="folder-a", content_hash=SHA,
                storage_provider="google_drive_managed", web_url=None)
    storage.get_or_create.return_value = record
    provider = NS(provider_name="google_drive_managed")
    async def store(input):
        assert session.commit.call_count == 1
        assert await read_all(input.body) == DATA
        if verify:
            assert input.size_bytes == len(DATA)
        return StoredAsset("key", SHA, size_bytes=len(DATA), remote_file_id="new",
                           remote_folder_id="folder-a")
    provider.store_asset = AsyncMock(side_effect=store)
    provider.verify_stored_content = AsyncMock()
    service = ManagedAssetStorageService(assets, storage, enabled=enabled,
        staging_folder_id="folder-a", staging_max_bytes=1000, verify_pipeline_bytes=verify)
    return NS(service=service, session=session, storage=storage, record=record,
              provider=provider, asset=asset)


def test_pipeline_upload_verifies_before_provider_and_preserves_capacity_reservation():
    f = fixture()
    result = asyncio.run(f.service.store(input_for(DATA), f.provider))
    assert result.remote_file_id == "new"
    f.provider.store_asset.assert_awaited_once()
    f.storage.reserve_staging_upload.assert_called_once_with(
        f.record, remote_folder_id="folder-a", bytes_required=len(DATA), maximum_bytes=1000)
    f.storage.mark_stored.assert_called_once()
    f.provider.verify_stored_content.assert_awaited_once()
    assert f.session.commit.call_count == 2


def test_pipeline_mismatch_never_uploads_or_marks_stored():
    f = fixture()
    with pytest.raises(StorageProviderError, match="SHA-256"):
        asyncio.run(f.service.store(input_for(b"other bytes!"), f.provider))
    f.provider.store_asset.assert_not_awaited()
    f.storage.mark_stored.assert_not_called()
    assert f.storage.mark_failure.call_args.kwargs["retryable"] is False
    assert f.session.commit.call_count == 2


@pytest.mark.parametrize("changes", [{"content_hash": "0"*64}, {"size_bytes": 1}])
def test_conflicting_provider_receipt_does_not_mark_stored(changes):
    f = fixture()
    f.provider.store_asset = AsyncMock(return_value=StoredAsset(**{
        "storage_key": "key", "content_hash": SHA, "size_bytes": len(DATA),
        "remote_file_id": "new", "remote_folder_id": "folder-a", **changes,
    }))
    with pytest.raises(StorageProviderError, match="receipt conflicts"):
        asyncio.run(f.service.store(input_for(DATA), f.provider))
    f.storage.mark_stored.assert_not_called()
    f.storage.mark_failure.assert_not_called()
    f.session.rollback.assert_called_once()


def test_existing_stored_receipt_fast_path_does_not_consume_source():
    f = fixture(stored=True)
    async def unavailable():
        raise AssertionError("must not read source")
        yield b""
    result = asyncio.run(f.service.store(input_for(body=unavailable()), f.provider))
    assert result.remote_file_id == "old"
    f.provider.store_asset.assert_not_awaited()
    f.storage.reserve_staging_upload.assert_not_called()
    f.session.commit.assert_called_once()
    f.provider.verify_stored_content.assert_awaited_once()


def test_legacy_non_pipeline_storage_remains_unchanged():
    f = fixture(verify=False)
    result = asyncio.run(f.service.store(input_for(DATA), f.provider))
    assert result.remote_file_id == "new"
    f.storage.mark_stored.assert_called_once()
    f.provider.verify_stored_content.assert_not_awaited()


def test_cross_tenant_rejected_before_provider():
    f = fixture()
    f.asset.tenant_id = "other"
    with pytest.raises(LookupError):
        asyncio.run(f.service.store(input_for(DATA), f.provider))
    f.provider.store_asset.assert_not_awaited()
    f.storage.get_or_create.assert_not_called()


def test_timeout_closes_private_stage_without_provider_call():
    f = fixture()
    async def stall():
        yield DATA[:1]
        await asyncio.Event().wait()
    with patch("app.modules.storage.verified_upload.VERIFY_TIMEOUT_SECONDS", 0.02):
        with pytest.raises(StorageProviderError) as exc:
            asyncio.run(f.service.store(input_for(body=stall()), f.provider))
    assert exc.value.retryable
    assert exc.value.code == "managed_storage_source_verification_timeout"
    f.provider.store_asset.assert_not_awaited()
    f.storage.mark_stored.assert_not_called()


def test_cancelled_capture_closes_stage():
    import tempfile
    owned = tempfile.TemporaryFile(mode="w+b")
    async def run():
        entered = asyncio.Event()
        async def stall():
            yield DATA[:1]
            entered.set()
            await asyncio.Event().wait()
        async def capture():
            async with verified_upload_input(input_for(body=stall()), expected_size=len(DATA)):
                raise AssertionError("cancelled capture cannot yield")
        task = asyncio.create_task(capture())
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    with patch("app.modules.storage.verified_upload.tempfile.TemporaryFile", return_value=owned):
        asyncio.run(run())
    assert owned.closed
