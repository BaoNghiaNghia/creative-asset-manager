"""Look up prior vertical renders across designs and save only on managed Drive."""
import asyncio
from hashlib import sha256
import re

import httpx
from app.providers.google import drive_io
from app.modules.muse_bridge import video_storage as storage
from app.modules.muse_bridge.jenca_story import BOUNDS
from app.modules.etsy_spy.imagegen_drive import read_design_from_drive
from .jenca_portrait import _check


async def original(tenant, pack, remote, digest):
    if isinstance(remote, str) and remote.startswith("https://"):
        import io
        from PIL import Image, ImageOps
        from app.modules.etsy_spy.service import verified_image_url
        url = verified_image_url(remote)
        _check(bool(url))
        max_bytes = 24 * 1024 * 1024
        async with httpx.AsyncClient(timeout=25.0, follow_redirects=False) as client:
            resp = await client.get(url)
            _check(resp.status_code == 200)
            raw = resp.content
        _check(0 < len(raw) <= max_bytes and sha256(raw).hexdigest() == digest)
        with Image.open(io.BytesIO(raw)) as img:
            normalized = ImageOps.exif_transpose(img).convert("RGB")
            out = io.BytesIO()
            normalized.save(out, format="PNG")
            return out.getvalue()
    data = await read_design_from_drive(tenant_id=tenant, asset_id=f"{pack}:listing-04:original",
        remote_id=remote, sha256=digest, max_bytes=24*1024*1024)
    _check(sha256(data).hexdigest() == digest)
    return data


async def _query(client, query):
    result = await drive_io.get(client, "https://www.googleapis.com/drive/v3/files", params={
        "q": "trashed = false and " + query, "pageSize": "100",
        "fields": "incompleteSearch,nextPageToken,files(id,appProperties,videoMediaMetadata,mimeType)",
        "supportsAllDrives": "true", "includeItemsFromAllDrives": "true"})
    result.raise_for_status()
    data = result.json()
    _check(not data.get("nextPageToken") and not data.get("incompleteSearch")
           and isinstance(data.get("files"), list))
    return data["files"]


def blocks_start(meta):
    w, h = meta.get("width"), meta.get("height")
    # Pending Drive indexing, missing dimensions and portraits must never allow a second charge.
    return not (type(w) is int and type(h) is int and w > h > 0)


async def available(tenant, listing):
    _check(re.fullmatch(r"[0-9]{5,20}", listing))
    provider, folder = storage.provider_and_folder()
    _check(folder == storage.ROOT_FOLDER_ID)
    await storage.verify_private_drive_destination(provider, folder)
    async with httpx.AsyncClient(headers={"Authorization": "Bearer " + await provider.get_access_token()},
            transport=drive_io.transport(), timeout=25) as client:
        folders = await _query(client, "name='video_ugc' and mimeType='application/vnd.google-apps.folder' "
            "and appProperties has { key='cam_listing' and value='" + listing + "' }")
        for item in folders:
            tags = item["appProperties"]
            _check(tags["cam_tenant"] == tenant and tags["cam_listing"] == listing
                   and tags["cam_imagegen_node"] == "video-ugc-v1" and re.fullmatch("[A-Za-z0-9_-]{10,128}", item["id"]))
            rows = await _query(client, "'" + item["id"] + "' in parents")
            if any(blocks_start(row.get("videoMediaMetadata") or {}) for row in rows
                   if row["mimeType"].startswith("video/") or row["mimeType"] == "application/octet-stream"):
                return False
        return True


async def save(tenant, approval, mp4):
    digest = sha256(mp4).hexdigest()
    revision = digest[:32]
    saved = await storage.store_muse_video(tenant_id=tenant, listing_id=approval.listing,
        artwork_sha256=approval.artwork, aspect="vertical", mp4=mp4, required_duration_seconds=BOUNDS,
        storage_revision=revision, drive_only=True)
    _check(saved["storageVerified"] is True and saved["sha256"] == digest
           and saved["bytes"] == len(mp4) and saved["qaStatus"] == "pending_review")
    return saved


async def stage_cache(tenant, digest, mp4):
    try:
        from app.modules.muse_bridge.ugc_media_cache import config_for_tenant, stage_uploaded
        await asyncio.wait_for(
            stage_uploaded(config_for_tenant(tenant), tenant=tenant, sha=digest, mp4=mp4),
            timeout=45,
        )
    except Exception:
        pass
