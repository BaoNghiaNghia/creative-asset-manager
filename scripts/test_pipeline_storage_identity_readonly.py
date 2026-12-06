"""Source pipeline storage identity tests: synthetic bytes, mocked DB and HTTP."""
import asyncio
import hashlib
from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.domain.providers.contracts import (
    AssetDownloadStream, StorageProviderError, StoreAssetInput, StoredAsset, StoredAssetReadStream,
)
from app.modules.pipeline.handlers import AssetStoreJobHandler
from app.modules.pipeline.stages import ProviderStorageStage
from app.modules.storage.byte_identity import collect_verified_bytes, verify_remote_content
from app.modules.storage.service import ManagedAssetStorageService
from app.providers.google.storage import GoogleDriveAssetStorage

DATA = b"verified source"
SHA = hashlib.sha256(DATA).hexdigest()


async def chunks(*items):
    for item in items:
        yield item


def input_for():
    return StoreAssetInput(tenant_id="tenant-a", asset_id="asset-a", content_hash=SHA,
                           body=chunks(DATA), size_bytes=len(DATA), content_type="image/jpeg")


def remote():
    return StoredAsset(storage_key="google-drive:file-a", content_hash=SHA,
                       remote_file_id="file-a", remote_folder_id="root-a")


def source_stage(*, data=DATA, status=200, size=len(DATA), content_hash=SHA):
    db = MagicMock()
    db.__enter__.return_value = db
    db.get.return_value = NS(tenant_id="tenant-a", content_hash=SHA, size_bytes=size, mime_type="image/jpeg")
    db.scalar.return_value = None
    sessions = MagicMock(return_value=db)
    close = AsyncMock()
    @asynccontextmanager
    async def opened(**kwargs):
        yield AssetDownloadStream(body=chunks(data), close=close, status_code=status, content_type="image/jpeg")
    resolver = NS(open=MagicMock(side_effect=opened))
    provider = NS()
    pipeline = NS(tenant_id="tenant-a", asset_id="asset-a", content_hash=content_hash)
    stage = ProviderStorageStage(sessions, resolver, provider)
    return NS(stage=stage, db=db, close=close, resolver=resolver, pipeline=pipeline, provider=provider)


def execute(f):
    return asyncio.run(f.stage.execute(tenant_id="tenant-a", pipeline=f.pipeline))


def test_stage_verifies_same_bytes_before_storage_and_sets_strict_mode():
    f = source_stage()
    async def store(input, provider):
        f.close.assert_awaited_once()
        assert b"".join([part async for part in input.body]) == DATA
        assert input.size_bytes == len(DATA)
        assert input.content_hash == SHA
        assert provider is f.provider
    svc = NS(store=AsyncMock(side_effect=store))
    with patch("app.modules.pipeline.stages.ManagedAssetStorageService", return_value=svc) as ctor:
        execute(f)
    ctor.assert_called_once()
    assert ctor.call_args.kwargs["verify_pipeline_content"] is True
    f.resolver.open.assert_called_once()
    svc.store.assert_awaited_once()


@pytest.mark.parametrize("kwargs,code", [
    ({"data": b"x" * len(DATA)}, "managed_storage_source_identity_mismatch"),
    ({"data": DATA[:-1]}, "managed_storage_source_identity_mismatch"),
    ({"data": DATA + b"x"}, "managed_storage_source_identity_mismatch"),
    ({"status": 206}, "managed_storage_source_incomplete"),
    ({"size": 25000001}, "managed_storage_source_identity_unverified"),
    ({"size": None}, "managed_storage_source_identity_unverified"),
])
def test_unverified_source_never_reaches_storage(kwargs, code):
    f = source_stage(**kwargs)
    with patch("app.modules.pipeline.stages.ManagedAssetStorageService") as svc:
        with pytest.raises(StorageProviderError) as err:
            execute(f)
    assert err.value.code == code
    svc.assert_not_called()
    f.db.commit.assert_not_called()


@pytest.mark.parametrize("kind", ["tenant", "missing", "hash"])
def test_asset_identity_checked_before_provider_read(kind):
    f = source_stage()
    if kind == "tenant":
        f.db.get.return_value.tenant_id = "other"
    elif kind == "missing":
        f.db.get.return_value = None
    else:
        f.db.get.return_value.content_hash = "b" * 64
    with pytest.raises(Exception, match="identity changed"):
        execute(f)
    f.resolver.open.assert_not_called()


@pytest.mark.parametrize("fail", [False, True])
def test_stage_reuses_existing_verified_remote_without_mutable_source(fail):
    f = source_stage(data=b"changed")
    f.db.scalar.return_value = NS(status="stored", content_hash=SHA, storage_class="staging",
        storage_provider="google_drive_managed", remote_file_id="file-a", remote_folder_id="root-a", web_url=None)
    f.provider.verify_stored_content = AsyncMock(side_effect=StorageProviderError(
        "remote mismatch", retryable=False, code="managed_storage_remote_identity_mismatch"
    ) if fail else None)
    with patch("app.modules.pipeline.stages.ManagedAssetStorageService") as svc:
        if fail:
            with pytest.raises(StorageProviderError):
                execute(f)
        else:
            execute(f)
    f.resolver.open.assert_not_called()
    svc.assert_not_called()
    f.provider.verify_stored_content.assert_awaited_once()
    f.db.commit.assert_not_called()


def test_verified_body_rejects_nonbytes():
    with pytest.raises(StorageProviderError):
        asyncio.run(collect_verified_bytes(chunks("not bytes"), expected_sha256=SHA, expected_size=len(DATA)))


def drive_metadata(**overrides):
    return {
        "id": "file-a", "parents": ["root-a"], "trashed": False,
        "size": str(len(DATA)), "sha256Checksum": SHA,
        "appProperties": {"cam_tenant_id": "tenant-a", "cam_asset_id": "asset-a", "cam_content_hash": SHA},
        **overrides,
    }


def check_drive(data, stored=None):
    async def handler(request):
        assert request.method == "GET"
        assert request.url.path == "/drive/v3/files/file-a"
        assert "sha256Checksum" in request.url.params["fields"]
        return httpx.Response(200, json=data)
    provider = GoogleDriveAssetStorage("synthetic-token", root_folder_id="root-a",
                                     transport=httpx.MockTransport(handler))
    asyncio.run(verify_remote_content(provider, input_for(), stored or remote()))


def test_drive_typed_sha256_and_exact_scope_verified():
    check_drive(drive_metadata(sha256Checksum=SHA.upper()))


@pytest.mark.parametrize("changes,code", [
    ({"sha256Checksum": "a" * 64}, "managed_storage_remote_identity_mismatch"),
    ({"size": "1"}, "managed_storage_remote_identity_mismatch"),
    ({"id": "other"}, "managed_storage_remote_identity_mismatch"),
    ({"parents": ["other"]}, "managed_storage_remote_identity_mismatch"),
    ({"trashed": True}, "managed_storage_remote_identity_mismatch"),
    ({"appProperties": {"cam_tenant_id": "other"}}, "managed_storage_remote_identity_mismatch"),
    ({"sha256Checksum": None}, "managed_storage_checksum_unavailable"),
    ({"sha256Checksum": "x" * 64}, "managed_storage_checksum_unavailable"),
])
def test_drive_echoed_hash_does_not_substitute_for_verified_remote(changes, code):
    with pytest.raises(StorageProviderError) as err:
        check_drive(drive_metadata(**changes))
    assert err.value.code == code


def test_remote_path_or_folder_mismatch_rejected():
    for stored in (replace(remote(), remote_file_id="../file"), replace(remote(), remote_folder_id="other")):
        with pytest.raises(StorageProviderError, match="file or folder"):
            check_drive(drive_metadata(), stored)


@pytest.mark.parametrize("data", [DATA, b"x" * len(DATA)])
def test_generic_adapter_readback(data):
    close = AsyncMock()
    provider = NS(open_asset=AsyncMock(return_value=StoredAssetReadStream(body=chunks(data), close=close)))
    if data == DATA:
        asyncio.run(verify_remote_content(provider, input_for(), remote()))
    else:
        with pytest.raises(StorageProviderError, match="readback identity"):
            asyncio.run(verify_remote_content(provider, input_for(), remote()))
    close.assert_awaited_once()


def service_fixture(status="pending", fail=False, strict=True):
    db = MagicMock()
    db.get.return_value = NS(tenant_id="tenant-a", content_hash=SHA, size_bytes=len(DATA))
    record = NS(status=status, content_hash=SHA, storage_provider="google_drive_managed",
                remote_file_id="file-a", remote_folder_id="root-a", web_url=None)
    assets = NS(session=db)
    storage = MagicMock(session=db)
    storage.get_or_create.return_value = record
    provider = NS(provider_name="google_drive_managed", store_asset=AsyncMock(return_value=remote()),
                  verify_stored_content=AsyncMock(side_effect=StorageProviderError(
                      "remote mismatch", retryable=False, code="managed_storage_remote_identity_mismatch"
                  ) if fail else None))
    svc = ManagedAssetStorageService(assets, storage, enabled=True, verify_pipeline_content=strict)
    return NS(svc=svc, storage=storage, db=db, provider=provider)


def test_new_storage_verified_before_mark_stored():
    f = service_fixture()
    async def verify(*args):
        f.storage.mark_stored.assert_not_called()
    f.provider.verify_stored_content.side_effect = verify
    asyncio.run(f.svc.store(input_for(), f.provider))
    f.provider.store_asset.assert_awaited_once()
    f.provider.verify_stored_content.assert_awaited_once()
    f.storage.mark_stored.assert_called_once()


def test_bad_remote_result_never_marked_stored():
    f = service_fixture(fail=True)
    with pytest.raises(StorageProviderError):
        asyncio.run(f.svc.store(input_for(), f.provider))
    f.storage.mark_stored.assert_not_called()
    f.storage.mark_failure.assert_called_once()


@pytest.mark.parametrize("fail", [False, True])
def test_existing_row_verified_without_reupload_or_rewrite(fail):
    f = service_fixture(status="stored", fail=fail)
    if fail:
        with pytest.raises(StorageProviderError):
            asyncio.run(f.svc.store(input_for(), f.provider))
    else:
        assert asyncio.run(f.svc.store(input_for(), f.provider)).remote_file_id == "file-a"
    f.provider.verify_stored_content.assert_awaited_once()
    f.provider.store_asset.assert_not_awaited()
    f.storage.mark_stored.assert_not_called()
    f.storage.mark_failure.assert_not_called()


def test_other_storage_flows_keep_existing_contract():
    f = service_fixture(strict=False)
    asyncio.run(f.svc.store(replace(input_for(), size_bytes=None), f.provider))
    f.provider.verify_stored_content.assert_not_awaited()
    f.storage.mark_stored.assert_called_once()


@pytest.mark.parametrize("code", [
    "managed_storage_source_identity_mismatch", "managed_storage_remote_identity_mismatch",
    "managed_storage_source_identity_unverified", "ordinary_storage_failure",
])
def test_confirmed_identity_mismatch_is_not_ordinary_source_fallback(code):
    settings = NS(MANAGED_ASSET_STORAGE_ENABLED=True, AI_ANALYSIS_SOURCE_FALLBACK_ENABLED=True)
    handler = AssetStoreJobHandler(settings)
    session, repository = MagicMock(), MagicMock()
    pipeline = NS(state="storage_pending")
    ctx = NS(job=NS(tenant_id="tenant-a"), dependencies=NS(resources={
        "pipeline_storage_stage": NS(execute=MagicMock(return_value=None))
    }))
    exc = StorageProviderError("synthetic", retryable=False, code=code)
    with patch.object(handler, "_load", return_value=(session, repository, pipeline)), \
         patch("app.modules.pipeline.handlers._run_worker_async", side_effect=exc), \
         patch.object(handler, "_failed", return_value="terminal") as failed, \
         patch.object(handler, "_continue_from_source", return_value="fallback") as fallback:
        result = handler(ctx)
    if code.endswith("identity_mismatch"):
        assert result == "terminal"
        fallback.assert_not_called()
        assert failed.call_args.kwargs["retryable"] is False
        assert failed.call_args.kwargs["error_code"] == code
    else:
        assert result == "fallback"
        failed.assert_not_called()
