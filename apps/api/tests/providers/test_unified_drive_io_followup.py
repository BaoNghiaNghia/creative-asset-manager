"""Unified Drive I/O follow-up: DB single flight, FIFO and durable media resume."""
import asyncio
import hashlib
import json
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.database import Base
from app.domain.providers.contracts import StoreAssetInput, StorageProviderError
from app.modules.auth_persistence.encryption import TokenCipher
from app.modules.auth_persistence.repository import AuthPersistenceRepository
from app.modules.storage import managed_oauth as oauth
from app.providers.google import drive_io
from app.providers.google.storage import GoogleDriveAssetStorage


@pytest.fixture
def state(tmp_path, monkeypatch):
    p = tmp_path / "drive"
    monkeypatch.setenv("CAM_DRIVE_IO_STATE_DIRECTORY", str(p))
    monkeypatch.setenv("CAM_DRIVE_IO_ENABLED", "1")
    return p


def test_encrypted_db_oauth_single_flight(tmp_path, monkeypatch):
    engine = create_engine("sqlite:///" + str(tmp_path / "auth.db"))
    Base.metadata.create_all(engine)
    cipher = TokenCipher({"test": b"k" * 32}, "test")
    settings = SimpleNamespace(GOOGLE_MANAGED_STORAGE_ROOT_FOLDER_ID="folder-active",
        GOOGLE_CLIENT_ID="fixture-client", GOOGLE_CLIENT_SECRET="fixture-secret",
        AUTH_REFRESH_LEASE_SECONDS=30)
    @contextmanager
    def repository():
        with Session(engine) as session:
            repo = AuthPersistenceRepository(session, cipher)
            yield repo
            session.commit()
    monkeypatch.setattr(oauth, "auth_repository", repository)
    with repository() as repo:
        row = repo.upsert_connection(tenant_id="fixture", provider=oauth.MANAGED_STORAGE_OAUTH_PROVIDER,
            provider_account_id="account", connection_purpose="managed_storage",
            account_email="example@example.com", access_token="expired",
            refresh_token="fixture-refresh", expires_at=datetime.now(timezone.utc)-timedelta(seconds=10),
            scopes=["drive"], token_type="Bearer", provider_metadata={"root_folder_id":"folder-active"})
        cid = row.id
    calls = 0
    async def handler(request):
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.1)
        return httpx.Response(200, json={"access_token":"fresh-token","expires_in":3600})
    monkeypatch.setattr(drive_io, "transport", lambda: httpx.MockTransport(handler))
    async def run():
        values = await asyncio.gather(*(oauth.get_managed_storage_access_token(settings,cid,"fixture-refresh")
                                        for _ in range(8)))
        assert values == ["fresh-token"] * 8
        assert calls == 1
        assert await oauth.get_managed_storage_access_token(settings,cid,"fixture-refresh") == "fresh-token"
        assert calls == 1
        with pytest.raises(StorageProviderError) as exc:
            await oauth.get_managed_storage_access_token(settings,cid,"wrong-refresh")
        assert not exc.value.retryable
    try:
        asyncio.run(run())
        with repository() as repo:
            stored = repo.load_connection(provider=oauth.MANAGED_STORAGE_OAUTH_PROVIDER, connection_id=cid)
            assert stored.access_token == "fresh-token"
            from app.modules.auth_persistence.model import OAuthConnectionModel
            row = repo.session.get(OAuthConnectionModel,cid)
            assert row.refresh_claimed_by is None
            assert "fresh-token" not in row.access_token_ciphertext
    finally:
        engine.dispose()


def test_fifo_admission_and_limit_reduction(state, monkeypatch):
    monkeypatch.setattr(drive_io, "INITIAL_SLOTS", 1)
    async def run():
        order=[]
        async def writer(n):
            async with drive_io.upload_slot():
                order.append(n)
                await asyncio.sleep(.03)
        async with drive_io.upload_slot():
            tasks=[]
            for n in range(5):
                tasks.append(asyncio.create_task(writer(n)))
                await asyncio.sleep(.06)
            assert drive_io.health()["active"] == 1
            assert drive_io.health()["waiting"] == 5
        await asyncio.gather(*tasks)
        assert order == list(range(5))
        assert drive_io.health()["active"] == drive_io.health()["waiting"] == 0
    asyncio.run(run())


def test_mp4_resumes_encrypted_session_after_interruption(state, monkeypatch):
    raw = b"x" * (9 * 1024 * 1024 + 19)
    size = len(raw)
    sha = hashlib.sha256(raw).hexdigest()
    folder = "video_folder_1234"
    fid = "generated_123456789"
    url = "https://www.googleapis.com/upload/session?upload_id=private-fixture-session"
    props={"cam_tenant_id":"t","cam_asset_id":"v","cam_content_hash":sha}
    saved={"id":fid,"parents":[folder],"size":str(size),"appProperties":props}
    cipher=TokenCipher({"test":b"k"*32},"test")
    monkeypatch.setattr(GoogleDriveAssetStorage,"_session_cipher",staticmethod(lambda:cipher))
    calls=[]
    uploaded=0
    interruption=True
    async def handler(req):
        nonlocal uploaded, interruption
        calls.append((req.method,req.url.path,req.headers.get("content-range")))
        if req.url.path.endswith("/generateIds"):
            return httpx.Response(200,json={"ids":[fid]})
        if req.method=="GET" and req.url.path.endswith("/files/"+fid):
            return httpx.Response(404)
        if req.method=="GET":
            return httpx.Response(200,json={"files":[]})
        if req.method=="POST":
            assert json.loads(req.content)["id"]==fid
            assert req.headers["X-Upload-Content-Type"]=="video/mp4"
            return httpx.Response(200,headers={"location":url})
        if req.headers["content-range"]==f"bytes */{size}":
            return httpx.Response(308,headers={"range":f"bytes=0-{uploaded-1}"})
        if uploaded and interruption:
            interruption=False
            raise asyncio.CancelledError()
        assert req.content==raw[uploaded:uploaded+len(req.content)]
        uploaded+=len(req.content)
        if uploaded==size:
            return httpx.Response(200,json=saved)
        assert uploaded==8*1024*1024
        return httpx.Response(308,headers={"range":f"bytes=0-{uploaded-1}"})
    async def body():
        yield raw
    def inp():
        return StoreAssetInput(tenant_id="t",asset_id="v",content_hash=sha,filename="video.mp4",
            destination_folder_id=folder,size_bytes=size,content_type="video/mp4",body=body(),replay_bytes=raw)
    async def run():
        first=GoogleDriveAssetStorage("fixture",root_folder_id=folder,transport=httpx.MockTransport(handler))
        with pytest.raises(asyncio.CancelledError):
            await first.store_asset(inp())
        assert uploaded==8*1024*1024
        j=list(state.glob("asset-*.json"))
        assert j and "private-fixture-session" not in j[0].read_text()
        second=GoogleDriveAssetStorage("fixture",root_folder_id=folder,transport=httpx.MockTransport(handler))
        result=await second.store_asset(inp())
        assert result.remote_file_id==fid and uploaded==size
        assert sum(method=="POST" for method,path,rng in calls)==1
        assert any(rng==f"bytes */{size}" for method,path,rng in calls)
        assert "session" not in next(iter(json.loads(j[0].read_text()).values()))
    asyncio.run(run())


def test_folder_metadata_cache_scoped_and_readback_bypasses(state):
    from app.modules.etsy_spy import listing_drive_folders as folders
    folders.invalidate_folder_metadata()
    count=0
    props={"cam_tenant":"tenant-a","cam_listing":"123456"}
    parent="parent_folder_1234"
    child="child_folder_12345"
    def handler(req):
        nonlocal count
        count+=1
        return httpx.Response(200,json={"files":[{"id":child,"name":"listing_123456",
            "parents":[parent],"mimeType":folders._FOLDER_MIME,"appProperties":props}]})
    async def run():
        async with httpx.AsyncClient(headers={"Authorization":"Bearer fixture"},
                                     transport=httpx.MockTransport(handler)) as client:
            assert await folders._ensure_child(client,parent,"listing_123456",props)==child
            assert await folders._ensure_child(client,parent,"listing_123456",props)==child
            assert count==1
            assert await folders._ensure_child(client,parent,"listing_123456",props,create=False)==child
            assert count==2
        async with httpx.AsyncClient(headers={"Authorization":"Bearer rotated"},
                                     transport=httpx.MockTransport(handler)) as client:
            assert await folders._ensure_child(client,parent,"listing_123456",props)==child
            assert count==3
    try:
        asyncio.run(run())
    finally:
        folders.invalidate_folder_metadata()
