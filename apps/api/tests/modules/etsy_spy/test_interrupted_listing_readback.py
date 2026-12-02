"""Readback is read-only and bound to the exact original/thumbnail identities."""
import asyncio
import hashlib
import io
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from PIL import Image
from fastapi import HTTPException
from app.modules.etsy_spy import imagegen_drive as drive
from app.modules.etsy_spy.listing_drive_folders import ROOT_FOLDER_ID


@pytest.mark.parametrize("case", ["ok", "missing", "ambiguous", "paged",
    "wrong_sha", "wrong_tenant", "wrong_parent", "wrong_thumb", "wrong_bytes"])
def test_interrupted_listing_readback_is_exact_and_read_only(monkeypatch, case):
    tenant, pack, role = "fixture-tenant", "sp-"+"a"*40, 9
    folder, small_folder = "fixture_garment_folder", "fixture_thumbnail_folder"
    orig_id, thumb_id = "fixture_original_file", "fixture_thumbnail_file"
    buf = io.BytesIO()
    Image.new("RGB", (1600, 1600), (12, 45, 98)).save(buf, "PNG")
    png = buf.getvalue()
    thumb, _ = drive._listing_output_thumbnail(png)
    sha = hashlib.sha256(png).hexdigest()
    if case == "wrong_thumb":
        buf = io.BytesIO()
        Image.new("RGBA", (192, 192), (9, 9, 9, 255)).save(buf, "PNG")
        thumb = buf.getvalue()
    thumb_sha = hashlib.sha256(thumb).hexdigest()
    original_asset = f"{pack}:listing-{role:02d}:original"
    thumbnail_asset = f"{pack}:listing-{role:02d}:thumbnail"
    files = {
        orig_id: {"id": orig_id, "parents": [folder], "trashed": False,
            "appProperties": {"cam_tenant_id": tenant, "cam_asset_id": original_asset,
                              "cam_content_hash": sha}},
        thumb_id: {"id": thumb_id, "parents": [small_folder], "trashed": False,
            "appProperties": {"cam_tenant_id": tenant, "cam_asset_id": thumbnail_asset,
                              "cam_content_hash": thumb_sha}},
    }
    if case == "wrong_sha":
        files[orig_id]["appProperties"]["cam_content_hash"] = "b"*64
    if case == "wrong_tenant":
        files[orig_id]["appProperties"]["cam_tenant_id"] = "other-tenant"
    if case == "wrong_parent":
        files[orig_id]["parents"] = ["other_folder_id"]
    requests = []
    def handler(request):
        requests.append(request)
        assert request.method == "GET"
        assert request.url.host == "www.googleapis.com"
        if request.url.path.endswith("/files"):
            query = request.url.params["q"]
            is_orig = original_asset in query
            asset = original_asset if is_orig else thumbnail_asset
            parent = folder if is_orig else small_folder
            assert asset in query and f"'{parent}' in parents" in query
            f = files[orig_id if is_orig else thumb_id]
            if is_orig and case == "missing":
                return httpx.Response(200, json={"files": []})
            if is_orig and case == "ambiguous":
                return httpx.Response(200, json={"files": [f, f]})
            if is_orig and case == "paged":
                return httpx.Response(200, json={"files": [f], "nextPageToken": "more"})
            return httpx.Response(200, json={"files": [f]})
        return httpx.Response(200, json=files[request.url.path.split("/")[-1]])
    client = httpx.AsyncClient
    monkeypatch.setattr(drive.httpx, "AsyncClient",
        lambda **kw: client(**{**kw, "transport": httpx.MockTransport(handler)}))
    provider = SimpleNamespace(get_access_token=AsyncMock(return_value="fixture"))
    monkeypatch.setattr(drive, "provider_and_folder", lambda: (provider, ROOT_FOLDER_ID))
    monkeypatch.setattr(drive, "verify_private_drive_destination", AsyncMock())
    async def read(**kw):
        assert kw["tenant_id"] == tenant
        if kw["remote_id"] == orig_id:
            assert kw["asset_id"] == original_asset and kw["sha256"] == sha
            return png + b"bad" if case == "wrong_bytes" else png
        assert kw["remote_id"] == thumb_id and kw["sha256"] == thumb_sha
        assert kw["asset_id"] == thumbnail_asset
        return thumb
    monkeypatch.setattr(drive, "read_design_from_drive", read)
    async def check():
        return await drive.readback_interrupted_listing_output(
            tenant_id=tenant, pack_id=pack, slot=role, digest=sha,
            garment_folder_id=folder, thumbnail_folder_id=small_folder, max_bytes=8*1024*1024)
    if case == "ok":
        proof = asyncio.run(check())
        assert proof["png"] == png and proof["thumbnail_sha256"] == thumb_sha
        assert proof["drive_file_id"] == orig_id and proof["drive_thumbnail_id"] == thumb_id
        assert proof["native_width"] == proof["native_height"] == 1600
    elif case == "missing":
        assert asyncio.run(check()) is None
    else:
        with pytest.raises(HTTPException):
            asyncio.run(check())
    assert requests
