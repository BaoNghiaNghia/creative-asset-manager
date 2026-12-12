import asyncio
import hashlib
import json
import os
import subprocess
import sys

import httpx
import pytest

from app.domain.providers.contracts import StoreAssetInput, StorageProviderError
from app.providers.google import drive_io
from app.providers.google.storage import GoogleDriveAssetStorage


@pytest.fixture
def state(tmp_path, monkeypatch):
    directory = tmp_path / "drive"
    monkeypatch.setenv("CAM_DRIVE_IO_STATE_DIRECTORY", str(directory))
    monkeypatch.setenv("CAM_DRIVE_IO_ENABLED", "1")
    return directory


def test_twelve_process_writers_share_three_slots(state):
    code = """
import asyncio, time
from app.providers.google import drive_io
async def run():
    async with drive_io.upload_slot():
        start = time.monotonic()
        await asyncio.sleep(0.3)
        end = time.monotonic()
        print(start, end, flush=True)
asyncio.run(run())
"""
    processes = [subprocess.Popen([sys.executable, "-B", "-c", code],
                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                 for _ in range(12)]
    spans = []
    try:
        for process in processes:
            stdout, stderr = process.communicate(timeout=25)
            assert process.returncode == 0, stderr
            spans.append(tuple(map(float, stdout.strip().split())))
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.wait()
    events = sorted([(start, 1) for start, end in spans] +
                    [(end, -1) for start, end in spans])
    active = peak = 0
    for _, change in events:
        active += change
        peak = max(peak, active)
    assert len(spans) == 12 and peak == 3


def test_shared_backoff_and_adaptive_limit(state):
    async def run():
        assert drive_io.health()["limit"] == 3
        await drive_io.record("transient")
        health = drive_io.health()
        assert health["limit"] == 1 and health["until"] > 0
        await drive_io.record("ok")
        assert drive_io.health()["ok"] == 1
    asyncio.run(run())


def test_retry_resume_and_idempotent_duplicate(state, monkeypatch):
    raw = b"fixture-image-bytes"
    sha = hashlib.sha256(raw).hexdigest()
    fid = "generated_123456789"
    folder = "folder_123456789"
    props = {"cam_tenant_id": "t", "cam_asset_id": "a", "cam_content_hash": sha}
    saved = {"id": fid, "parents": [folder], "appProperties": props, "size": str(len(raw))}
    calls = []
    committed = False
    async def no_wait(attempt, response=None):
        return None
    monkeypatch.setattr(drive_io, "backoff", no_wait)
    def handler(req):
        nonlocal committed
        calls.append((req.method, req.url.path, req.headers.get("content-range")))
        if req.url.path.endswith("/generateIds"):
            return httpx.Response(200, json={"ids": [fid]})
        if req.method == "GET" and req.url.path.endswith("/files/" + fid):
            return httpx.Response(200, json=saved) if committed else httpx.Response(404)
        if req.method == "GET":
            return httpx.Response(200, json={"files": []})
        if req.method == "POST":
            assert json.loads(req.content)["id"] == fid
            return httpx.Response(200, headers={"location": "https://www.googleapis.com/upload/session"})
        if req.headers.get("content-range") == f"bytes 0-{len(raw)-1}/{len(raw)}":
            return httpx.Response(503)
        if req.headers.get("content-range") == f"bytes */{len(raw)}":
            return httpx.Response(308, headers={"range": "bytes=0-4"})
        assert req.content == raw[5:]
        committed = True
        return httpx.Response(200, json=saved)
    async def body():
        yield raw
    async def run():
        provider = GoogleDriveAssetStorage(root_folder_id=folder, storage_access_token="mock",
                                           transport=httpx.MockTransport(handler))
        def inp():
            return StoreAssetInput(tenant_id="t", asset_id="a", content_hash=sha,
                filename="test.png", content_type="image/png", size_bytes=len(raw),
                destination_folder_id=folder, body=body())
        first = await provider.store_asset(inp())
        second = await provider.store_asset(inp())
        assert first.remote_file_id == second.remote_file_id == fid
        assert sum(method == "POST" for method, _, _ in calls) == 1
        assert sum(path.endswith("/generateIds") for _, path, _ in calls) == 1
    asyncio.run(run())


def test_journal_keeps_id_after_ambiguous_commit(state, monkeypatch):
    raw = b"fixture"
    sha = hashlib.sha256(raw).hexdigest()
    fid = "generated_987654321"
    folder = "folder_123456789"
    saved = {"id": fid, "parents": [folder], "size": str(len(raw)),
             "appProperties": {"cam_tenant_id": "t", "cam_asset_id": "b", "cam_content_hash": sha}}
    counts = {"generate": 0, "create": 0}
    committed = False
    async def no_wait(attempt, response=None):
        return None
    monkeypatch.setattr(drive_io, "backoff", no_wait)
    def handler(req):
        nonlocal committed
        if req.url.path.endswith("/generateIds"):
            counts["generate"] += 1
            return httpx.Response(200, json={"ids": [fid]})
        if req.method == "GET" and req.url.path.endswith("/files/" + fid):
            return httpx.Response(200, json=saved) if committed else httpx.Response(404)
        if req.method == "GET":
            return httpx.Response(200, json={"files": []})
        if req.method == "POST":
            counts["create"] += 1
            return httpx.Response(200, headers={"location": "https://www.googleapis.com/upload/session"})
        committed = True
        raise httpx.ReadTimeout("lost acknowledgement")
    async def body():
        yield raw
    async def run():
        provider = GoogleDriveAssetStorage(root_folder_id=folder, storage_access_token="mock",
                                           transport=httpx.MockTransport(handler))
        result = await provider.store_asset(StoreAssetInput(tenant_id="t", asset_id="b",
            content_hash=sha, filename="b.png", content_type="image/png", size_bytes=len(raw),
            destination_folder_id=folder, body=body()))
        assert result.remote_file_id == fid
        assert counts == {"generate": 1, "create": 1}
    asyncio.run(run())


def test_different_sha_cannot_reuse_pending_identity(state):
    async def run():
        identity = drive_io.asset_identity("folder", "tenant", "asset")
        async with drive_io.identity_lock("asset", identity):
            drive_io.journal_save(identity, "a" * 64, "file_123456789")
            with pytest.raises(StorageProviderError) as err:
                drive_io.journal_entry(identity, "b" * 64)
            assert not err.value.retryable
    asyncio.run(run())
