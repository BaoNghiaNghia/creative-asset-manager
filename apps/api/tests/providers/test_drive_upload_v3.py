"""Drive upload V3: preserve immutable bytes, ownership and shared admission."""
import asyncio
import hashlib
import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException

from app.domain.providers.contracts import StoreAssetInput, StorageProviderError
from app.modules.etsy_spy import listing_drive_folders as folders
from app.modules.image_orchestrator import worker_driven as wd
from app.providers.google import drive_io
from app.providers.google.storage import GoogleDriveAssetStorage


@pytest.fixture
def state(tmp_path, monkeypatch):
    root = tmp_path / "drive"
    monkeypatch.setenv("CAM_DRIVE_IO_STATE_DIRECTORY", str(root))
    monkeypatch.setenv("CAM_DRIVE_IO_ENABLED", "1")
    return root


def test_large_write_does_not_block_short_lane(state, monkeypatch):
    monkeypatch.setattr(drive_io, "INITIAL_SLOTS", 2)
    async def run():
        order = []
        async def writer(large, name):
            async with drive_io.upload_slot(large=large):
                order.append(name)
        async with drive_io.upload_slot(large=True):
            pending = asyncio.create_task(writer(True, "large"))
            try:
                for _ in range(100):
                    if drive_io.health()["waitingLarge"] == 1:
                        break
                    await asyncio.sleep(.01)
                assert drive_io.health()["activeLarge"] == 1
                assert drive_io.health()["waitingLarge"] == 1
                await asyncio.wait_for(writer(False, "small"), 2)
                assert order == ["small"]
            finally:
                # Release the held slot before awaiting the other large write.
                pass
        await asyncio.wait_for(pending, 2)
        assert order == ["small", "large"]
        assert drive_io.health()["activeLarge"] == 0
    asyncio.run(run())


@pytest.mark.parametrize("checksum,size,expected", [
    ("a"*64, "100", True), (None, "100", False),
    ("a"*64, None, False), ("b"*64, "100", "reject"),
    ("a"*64, "99", "reject"),
])
def test_google_checksum_never_replaced_with_cam_metadata(checksum, size, expected):
    file_id, folder = "file_0123456789", "folder_0123456789"
    async def token():
        return "fixture"
    provider = SimpleNamespace(get_access_token=token)
    data = {"id":file_id,"parents":[folder],"trashed":False,
            "appProperties":{"cam_tenant_id":"t","cam_asset_id":"a","cam_content_hash":"a"*64}}
    if checksum is not None:
        data["sha256Checksum"] = checksum
    if size is not None:
        data["size"] = size
    args = dict(provider=provider,remote_file_id=file_id,folder_id=folder,
                tenant_id="t",asset_id="a",sha256="a"*64,expected_size=100,
                transport=httpx.MockTransport(lambda request:httpx.Response(200,json=data)))
    if expected == "reject":
        with pytest.raises(HTTPException) as err:
            asyncio.run(folders.verify_listing_file_provenance(**args))
        assert err.value.status_code == 409
    else:
        assert asyncio.run(folders.verify_listing_file_provenance(**args)) is expected


def test_401_reconciles_generated_id_without_duplicate_write(state, monkeypatch):
    raw=b"immutable-png-fixture"
    sha=hashlib.sha256(raw).hexdigest()
    fid="generated_123456789"
    folder="folder_123456789"
    props={"cam_tenant_id":"t","cam_asset_id":"a","cam_content_hash":sha}
    saved={"id":fid,"parents":[folder],"appProperties":props,"size":str(len(raw)),"sha256Checksum":sha}
    calls=[]
    committed=False
    async def refresh(rejected):
        assert rejected=="old-fixture"
        calls.append("refresh")
        return "new-fixture"
    async def handler(req):
        nonlocal committed
        calls.append(req.method)
        if req.url.path.endswith("/generateIds"):
            return httpx.Response(200,json={"ids":[fid]})
        if req.method=="GET" and req.url.path.endswith("/files/"+fid):
            assert req.headers["authorization"]=="Bearer new-fixture"
            return httpx.Response(200,json=saved) if committed else httpx.Response(404)
        if req.method=="GET":
            return httpx.Response(200,json={"files":[]})
        if req.method=="POST":
            assert json.loads(req.content)["id"]==fid
            return httpx.Response(200,headers={"location":"https://www.googleapis.com/upload/session"})
        assert req.method=="PUT"
        assert req.content==raw
        committed=True
        return httpx.Response(401)
    async def body():
        yield raw
    provider=GoogleDriveAssetStorage("old-fixture",root_folder_id=folder,
              refresh_rejected=refresh,transport=httpx.MockTransport(handler))
    async def run():
        result=await provider.store_asset(StoreAssetInput(tenant_id="t",asset_id="a",
            content_hash=sha,filename="a.png",content_type="image/png",size_bytes=len(raw),
            destination_folder_id=folder,body=body(),replay_bytes=raw))
        assert result.remote_file_id==fid
    asyncio.run(run())
    assert calls.count("refresh")==calls.count("POST")==calls.count("PUT")==1


@pytest.mark.parametrize("code,delay", [
    ("drive_admission_busy",45),("managed_storage_refresh_busy",45),
    ("drive_upload_retry_same_sha",90),("managed_storage_refresh_rejected",600),
    ("drive_identity_conflict",600),
])
def test_retry_reason_keeps_same_bytes_and_ambiguous_fence(code, delay):
    inner=StorageProviderError("fixture",retryable=True,code=code)
    outer=HTTPException(503,"fixture")
    outer.__cause__=inner
    assert wd.storage_retry_policy(outer)==(delay,code)


def test_reconcile_only_verified_same_identity_in_pending_stripe(state):
    folder = "folder_0123456789"
    original = drive_io.asset_identity(folder, "tenant", "target")
    path, target = drive_io._journal_path(state, original)
    candidates = []
    for i in range(100000):
        identity = drive_io.asset_identity(folder, "tenant", f"asset-{i}")
        candidate_path, key = drive_io._journal_path(state, identity)
        if candidate_path == path:
            candidates.append((identity,key,f"asset-{i}"))
            if len(candidates) == 96:
                break
    assert len(candidates) == 96
    import time
    old = time.time() - 900
    sha = "a"*64
    entries = {key: {"id":f"file_{i:012d}","sha":sha,"verified":False,"updated":old+i*.01}
               for i, (_,key,_) in enumerate(candidates)}
    assert drive_io.directory() == state
    path.write_text(json.dumps(entries))
    first, second = candidates[:2]
    requested = []
    def handler(req):
        requested.append(req.method)
        file_id = req.url.path.rsplit("/",1)[-1]
        index = int(file_id.split("_")[1])
        _, _, asset = candidates[index]
        return httpx.Response(200,json={"id":file_id,"parents":[folder],"trashed":False,
            "sha256Checksum":sha if index == 0 else "b"*64,
            "appProperties":{"cam_tenant_id":"tenant","cam_asset_id":asset,"cam_content_hash":sha}})
    provider = GoogleDriveAssetStorage("fixture", root_folder_id=folder)
    async def run():
        async with drive_io.identity_lock("asset", original):
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                await provider._reconcile_pending_stripe(client, original, folder)
    asyncio.run(run())
    assert requested == ["GET", "GET"]
    result = json.loads(path.read_text())
    assert result[first[1]]["verified"] is True
    assert result[second[1]]["verified"] is False
    assert len(result) == 96
    health = drive_io.journal_health(state)
    assert health["journalVerified"] == 1
    assert health["journalPending"] == 95
    assert health["journalMaxStripe"] == 96
    assert "file_" not in str(health)
    # A missing or mismatched oldest entry must not starve later entries.
    # Keep its immutable evidence and advance using persisted attempt stamps.
    with_next = [pair[1] for pair in candidates[2:4]]
    async def next_pass():
        async with drive_io.identity_lock("asset", original):
            return drive_io.pending_reconcile_candidates(original)
    assert [key for key, _ in asyncio.run(next_pass())] == with_next
    after = json.loads(path.read_text())
    assert after[second[1]]["id"] == result[second[1]]["id"]
    assert after[second[1]]["sha"] == sha
    assert after[second[1]]["verified"] is False
    assert after[second[1]]["updated"] == result[second[1]]["updated"]
    assert len(after) == 96


def test_file_proof_refresh_once_then_verify():
    file_id, folder = "file_0123456789", "folder_0123456789"
    calls = []
    async def token():
        return "old-fixture"
    async def refresh(rejected):
        assert rejected == "old-fixture"
        calls.append("refresh")
        return "new-fixture"
    def handler(request):
        auth = request.headers["authorization"]
        calls.append(auth)
        if auth == "Bearer old-fixture":
            return httpx.Response(401)
        return httpx.Response(200,json={"id":file_id,"parents":[folder],"trashed":False,
            "size":"100","sha256Checksum":"a"*64,
            "appProperties":{"cam_tenant_id":"t","cam_asset_id":"a","cam_content_hash":"a"*64}})
    result = asyncio.run(folders.verify_listing_file_provenance(
        provider=SimpleNamespace(get_access_token=token,refresh_rejected_access_token=refresh),
        remote_file_id=file_id,folder_id=folder,tenant_id="t",asset_id="a",sha256="a"*64,
        expected_size=100,transport=httpx.MockTransport(handler)))
    assert result is True
    assert calls == ["Bearer old-fixture", "refresh", "Bearer new-fixture"]
