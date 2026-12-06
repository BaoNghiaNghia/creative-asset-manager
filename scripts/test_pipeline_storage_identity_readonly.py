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
from app.modules.storage.byte_identity import verify_remote_content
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


def test_stage_passes_complete_source_to_private_upload_verifier():
    f = source_stage()
    async def store(input, provider):
        assert b"".join([part async for part in input.body]) == DATA
        assert input.content_hash == SHA and provider is f.provider
    svc = NS(store=AsyncMock(side_effect=store))
    with patch("app.modules.pipeline.stages.ManagedAssetStorageService", return_value=svc) as ctor:
        execute(f)
    ctor.assert_called_once()
    assert ctor.call_args.kwargs["verify_pipeline_bytes"] is True
    f.resolver.open.assert_called_once()
    svc.store.assert_awaited_once()
    f.close.assert_awaited_once()


@pytest.mark.parametrize("size", [None, 25000001, 0])
def test_stage_rejects_unbounded_source_before_network(size):
    f = source_stage(size=size)
    with pytest.raises(StorageProviderError) as err:
        execute(f)
    assert err.value.code == "managed_storage_source_identity_unverified"
    f.resolver.open.assert_not_called()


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
                remote_file_id="file-a" if status == "stored" else None, remote_folder_id="root-a", web_url=None,
                attempt_count=0, last_error_code=None)
    assets = NS(session=db)
    storage = MagicMock(session=db)
    storage.get_or_create.return_value = record
    async def store_verified(input):
        assert b"".join([chunk async for chunk in input.body]) == DATA
        return remote()
    provider = NS(provider_name="google_drive_managed", store_asset=AsyncMock(side_effect=store_verified),
                  verify_stored_content=AsyncMock(side_effect=StorageProviderError(
                      "remote mismatch", retryable=False, code="managed_storage_remote_identity_mismatch"
                  ) if fail else None))
    svc = ManagedAssetStorageService(assets, storage, enabled=True, verify_pipeline_bytes=strict)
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
    f.storage.mark_failure.assert_not_called()
    f.db.rollback.assert_called_once()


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
    "managed_storage_receipt_identity_mismatch", "managed_storage_reconciliation_required",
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
    if code.endswith("identity_mismatch") or code == "managed_storage_reconciliation_required":
        assert result == "terminal"
        fallback.assert_not_called()
        assert failed.call_args.kwargs["retryable"] is False
        assert failed.call_args.kwargs["error_code"] == code
    else:
        assert result == "fallback"
        failed.assert_not_called()

# Reconciliation gate: an incomplete lookup must not produce a second upload.
def drive_lookup(pages):
    calls = []
    async def handler(request):
        calls.append(request)
        assert request.method == "GET", "no upload may start on an uncertain lookup"
        assert request.url.path == "/drive/v3/files"
        fields = request.url.params["fields"]
        assert "nextPageToken" in fields and "incompleteSearch" in fields
        index = len(calls) - 1
        assert index < len(pages)
        if index:
            assert request.url.params["pageToken"] == pages[index - 1]["nextPageToken"]
        return httpx.Response(200, json=pages[index])
    return GoogleDriveAssetStorage("synthetic-token", root_folder_id="root-a",
                                   transport=httpx.MockTransport(handler)), calls


def test_drive_lookup_follows_empty_page_and_reuses_unique_remote():
    provider, calls = drive_lookup([
        {"files": [], "nextPageToken": "next"},
        {"files": [drive_metadata()]},
    ])
    result = asyncio.run(provider.store_asset(input_for()))
    assert result.remote_file_id == "file-a"
    assert len(calls) == 2


@pytest.mark.parametrize("pages,code,retryable", [
    ([{"files": [], "incompleteSearch": True}], "managed_storage_lookup_incomplete", True),
    ([{"files": [drive_metadata()], "incompleteSearch": True}], "managed_storage_lookup_incomplete", True),
    ([{"files": [drive_metadata()], "nextPageToken": "next"},
      {"files": [drive_metadata(id="file-b")]}], "managed_storage_remote_identity_mismatch", False),
    ([{"files": [drive_metadata(), drive_metadata(id="file-b")]}],
     "managed_storage_remote_identity_mismatch", False),
    ([{"files": [], "nextPageToken": "repeat"},
      {"files": [], "nextPageToken": "repeat"}], "managed_storage_lookup_incomplete", True),
    ([{"files": [], "nextPageToken": str(i)} for i in range(5)], "managed_storage_lookup_incomplete", True),
    ([{"files": None}], "managed_storage_lookup_incomplete", True),
    ([{"files": [{"name": "missing-id"}]}], "managed_storage_lookup_incomplete", True),
    ([{"files": [], "nextPageToken": 123}], "managed_storage_lookup_incomplete", True),
])
def test_uncertain_drive_lookup_never_posts_upload(pages, code, retryable):
    provider, calls = drive_lookup(pages)
    with pytest.raises(StorageProviderError) as err:
        asyncio.run(provider.store_asset(input_for()))
    assert err.value.code == code
    assert err.value.retryable is retryable
    assert len(calls) == len(pages)

# Durable uploading reservations are fail-closed, not a signal to retry a write.
from app.modules.storage.repository import (
    ManagedStorageRepository, PREUPLOAD_RETRY, RECONCILIATION_REQUIRED,
    require_verified_upload_candidate,
)


@pytest.mark.parametrize("status,attempt,code,remote_id,allowed", [
    ("pending", 0, None, None, True),
    ("retry", 1, PREUPLOAD_RETRY, None, True),
    ("pending", 1, None, None, False),
    ("uploading", 1, None, None, False),
    ("uploading", 2, PREUPLOAD_RETRY, None, False),
    ("retry", 1, "StorageProviderError", None, False),
    ("failed", 7, "StorageProviderError", None, False),
    ("failed", 5, PREUPLOAD_RETRY, None, False),
    ("pending", 0, None, "remote-a", False),
    ("retry", 1, PREUPLOAD_RETRY, "remote-a", False),
])
def test_new_write_requires_proven_preprovider_state(status, attempt, code, remote_id, allowed):
    row = NS(status=status, attempt_count=attempt, last_error_code=code, remote_file_id=remote_id)
    if allowed:
        require_verified_upload_candidate(row)
    else:
        with pytest.raises(StorageProviderError) as err:
            require_verified_upload_candidate(row)
        assert err.value.code == RECONCILIATION_REQUIRED
        assert not err.value.retryable


def test_candidate_lock_refreshes_before_deciding():
    db = MagicMock()
    row = NS(status="pending", attempt_count=0, last_error_code=None, remote_file_id=None)
    db.get_bind.return_value.dialect.name = "postgresql"
    def refresh(*args, **kwargs):
        row.status = "uploading"
        row.attempt_count = 1
    db.refresh.side_effect = refresh
    with pytest.raises(StorageProviderError):
        ManagedStorageRepository(db).fence_verified_candidate(row, remote_folder_id="root-a", maximum_bytes=1)
    assert db.method_calls[-2][0] == "execute"
    db.refresh.assert_called_once_with(row, with_for_update=True)


@pytest.mark.parametrize("status,attempt,allowed", [
    ("uploading", 2, True), ("uploading", 3, False),
    ("stored", 2, False), ("retry", 2, False),
])
def test_attempt_generation_fence(status, attempt, allowed):
    db = MagicMock()
    row = NS(status=status, attempt_count=attempt)
    repo = ManagedStorageRepository(db)
    if allowed:
        repo.fence_verified_attempt(row, attempt=2)
    else:
        with pytest.raises(StorageProviderError) as err:
            repo.fence_verified_attempt(row, attempt=2)
        assert err.value.code == RECONCILIATION_REQUIRED
    db.refresh.assert_called_once_with(row, with_for_update=True)


def test_ambiguous_reservation_never_opens_mutable_source():
    f = source_stage(data=b"changed")
    f.db.scalar.return_value = NS(status="uploading", attempt_count=1,
                                  last_error_code=None, remote_file_id=None)
    with pytest.raises(StorageProviderError) as err:
        execute(f)
    assert err.value.code == RECONCILIATION_REQUIRED
    f.resolver.open.assert_not_called()


def test_ambiguous_provider_timeout_preserves_reservation():
    f = service_fixture()
    f.provider.store_asset.side_effect = StorageProviderError("timeout", retryable=True)
    with pytest.raises(StorageProviderError) as err:
        asyncio.run(f.svc.store(input_for(), f.provider))
    assert err.value.code == RECONCILIATION_REQUIRED
    assert not err.value.retryable
    f.storage.mark_failure.assert_not_called()
    f.storage.mark_stored.assert_not_called()
    f.db.rollback.assert_called_once()


def test_stale_reservation_cannot_publish_receipt():
    f = service_fixture()
    f.storage.fence_verified_attempt.side_effect = StorageProviderError(
        "generation changed", retryable=False, code=RECONCILIATION_REQUIRED)
    with pytest.raises(StorageProviderError) as err:
        asyncio.run(f.svc.store(input_for(), f.provider))
    assert err.value.code == RECONCILIATION_REQUIRED
    f.storage.mark_stored.assert_not_called()
    f.storage.mark_failure.assert_not_called()


@pytest.mark.parametrize("after_provider", [False, True])
def test_cancel_preserves_uncertain_remote_but_releases_own_preupload_attempt(after_provider):
    f = service_fixture()
    async def cancel_before():
        raise asyncio.CancelledError
        yield b""
    if after_provider:
        f.provider.store_asset.side_effect = asyncio.CancelledError
        value = input_for()
    else:
        value = replace(input_for(), body=cancel_before())
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(f.svc.store(value, f.provider))
    f.storage.mark_stored.assert_not_called()
    if after_provider:
        f.storage.mark_failure.assert_not_called()
    else:
        f.provider.store_asset.assert_not_awaited()
        f.storage.fence_verified_attempt.assert_called_once()
        assert f.storage.mark_failure.call_args.kwargs["error_code"] == PREUPLOAD_RETRY
