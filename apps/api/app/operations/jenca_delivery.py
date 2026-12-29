"""Look up prior vertical renders across designs and save only on managed Drive."""
import asyncio
from hashlib import sha256
import re

import httpx
from app.providers.google import drive_io
from app.modules.muse_bridge import video_storage as storage
from app.modules.muse_bridge.jenca_story import BOUNDS

AUTO_BOUNDS = (5.5, 15.5)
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


async def _query(client, query, fields="incompleteSearch,nextPageToken,files(id,appProperties,videoMediaMetadata,mimeType)"):
    result = await drive_io.get(client, "https://www.googleapis.com/drive/v3/files", params={
        "q": "trashed = false and " + query, "pageSize": "100",
        "fields": fields,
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


def _folder_matches_artwork(tags, artwork):
    if not (isinstance(artwork, str) and re.fullmatch(r"[0-9a-f]{64}", artwork)):
        return True
    folder_art = (tags or {}).get("cam_design_sha")
    if isinstance(folder_art, str) and re.fullmatch(r"[0-9a-f]{64}", folder_art):
        return folder_art == artwork
    return True


async def available(tenant, listing, *, artwork="", garment_code="C1717"):
    sku = str(garment_code or "C1717").strip().upper()
    _check(re.fullmatch(r"[0-9]{5,20}", listing) and sku in ("C1717", "G180", "G185", "G500"))
    vfolder = "video_ugc" if sku == "C1717" else f"video_ugc_{sku.lower()}"
    provider, folder = storage.provider_and_folder()
    _check(folder == storage.ROOT_FOLDER_ID)
    await storage.verify_private_drive_destination(provider, folder)
    async with httpx.AsyncClient(headers={"Authorization": "Bearer " + await provider.get_access_token()},
            transport=drive_io.transport(), timeout=25) as client:
        folders = await _query(client, f"name='{vfolder}' and mimeType='application/vnd.google-apps.folder' "
            "and appProperties has { key='cam_listing' and value='" + listing + "' }")
        for item in folders:
            tags = item["appProperties"]
            _check(tags["cam_tenant"] == tenant and tags["cam_listing"] == listing
                   and tags["cam_imagegen_node"] == "video-ugc-v1" and re.fullmatch("[A-Za-z0-9_-]{10,128}", item["id"])
                   and (sku == "C1717" or tags.get("cam_target") in (None, sku)))
            if not _folder_matches_artwork(tags, artwork):
                continue
            rows = await _query(client, "'" + item["id"] + "' in parents")
            if any(blocks_start(row.get("videoMediaMetadata") or {}) for row in rows
                   if row["mimeType"].startswith("video/") or row["mimeType"] == "application/octet-stream"):
                return False
        return True


async def existing_vertical_receipt(tenant, listing, artwork, *, garment_code="C1717"):
    sku = str(garment_code or "C1717").strip().upper()
    if not (re.fullmatch(r"[0-9]{5,20}", str(listing or ""))
            and isinstance(artwork, str) and re.fullmatch(r"[0-9a-f]{64}", artwork)
            and sku in ("C1717", "G180", "G185", "G500")):
        return None
    vfolder = "video_ugc" if sku == "C1717" else f"video_ugc_{sku.lower()}"
    provider, folder = storage.provider_and_folder()
    _check(folder == storage.ROOT_FOLDER_ID)
    await storage.verify_private_drive_destination(provider, folder)
    minimum, maximum = AUTO_BOUNDS
    async with httpx.AsyncClient(headers={"Authorization": "Bearer " + await provider.get_access_token()},
            transport=drive_io.transport(), timeout=25) as client:
        folders = await _query(
            client,
            f"name='{vfolder}' and mimeType='application/vnd.google-apps.folder' "
            "and appProperties has { key='cam_listing' and value='" + listing + "' }",
            fields="incompleteSearch,nextPageToken,files(id,parents,appProperties)",
        )
        candidates = []
        for item in folders:
            tags = item.get("appProperties") or {}
            if (tags.get("cam_tenant") != tenant or tags.get("cam_listing") != listing
                    or tags.get("cam_imagegen_node") != "video-ugc-v1"
                    or tags.get("cam_design_sha") != artwork
                    or not re.fullmatch("[A-Za-z0-9_-]{10,128}", str(item.get("id") or ""))):
                continue
            placement = "front"
            listing_folder_id = ""
            design_parents = item.get("parents") or []
            if design_parents and re.fullmatch("[A-Za-z0-9_-]{10,128}", str(design_parents[0])):
                pr = await drive_io.get(
                    client,
                    f"https://www.googleapis.com/drive/v3/files/{design_parents[0]}",
                    params={"fields": "id,name,parents,appProperties", "supportsAllDrives": "true"},
                )
                if pr.status_code == 200:
                    pdata = pr.json()
                    p_props = pdata.get("appProperties") or {}
                    if p_props.get("cam_placement") in ("front", "back", "left_chest", "right_chest"):
                        placement = p_props["cam_placement"]
                    l_parents = pdata.get("parents") or []
                    if l_parents and re.fullmatch("[A-Za-z0-9_-]{10,128}", str(l_parents[0])):
                        listing_folder_id = str(l_parents[0])
            rows = await _query(
                client,
                "'" + item["id"] + "' in parents",
                fields="incompleteSearch,nextPageToken,files(id,name,mimeType,size,sha256Checksum,createdTime,appProperties,videoMediaMetadata)",
            )
            for row in rows:
                if row.get("mimeType") != "video/mp4":
                    continue
                fid = str(row.get("id") or "")
                sha = str(row.get("sha256Checksum") or "").lower()
                fprops = row.get("appProperties") or {}
                content_hash = str(fprops.get("cam_content_hash") or "").lower()
                if (not re.fullmatch("[A-Za-z0-9_-]{10,128}", fid)
                        or not re.fullmatch(r"[0-9a-f]{64}", sha)
                        or (content_hash and content_hash != sha)
                        or (fprops.get("cam_tenant_id") and fprops.get("cam_tenant_id") != tenant)):
                    continue
                try:
                    size_b = int(row.get("size") or 0)
                    meta = row.get("videoMediaMetadata") or {}
                    w = int(meta.get("width") or 0)
                    h = int(meta.get("height") or 0)
                    dur_ms = int(meta.get("durationMillis") or 0)
                except (TypeError, ValueError):
                    continue
                dur_s = round(dur_ms / 1000.0, 3)
                if (not storage.MIN_VIDEO_BYTES <= size_b <= storage.MAX_VIDEO_BYTES
                        or not (h > w > 0 and abs(w / h - 9 / 16) <= 0.07)
                        or not (minimum <= dur_s <= maximum)):
                    continue
                receipt = {
                    "aspectRatio": "9:16",
                    "sha256": sha,
                    "bytes": size_b,
                    "contentType": "video/mp4",
                    "storage_provider": "google_drive_managed",
                    "drive_file_id": fid,
                    "drive_folder_id": item["id"],
                    "relativeFolder": f"listing_{listing}/design_{artwork[:16]}_{placement}/{vfolder}",
                    **({"garmentCode": sku} if sku != "C1717" else {}),
                    "storageVerified": True,
                    "qaStatus": "pending_review",
                    "mediaProcessing": "none",
                    "nativeBytesPreserved": True,
                    "storageRevision": sha[:32],
                    "width": w,
                    "height": h,
                    "durationSeconds": dur_s,
                }
                if listing_folder_id:
                    receipt["listingFolderId"] = listing_folder_id
                candidates.append((str(row.get("createdTime") or ""), receipt))
        if not candidates:
            return None
        candidates.sort(key=lambda pair: pair[0], reverse=True)
        return candidates[0][1]


async def save(tenant, approval, mp4):
    from . import jenca_auto as auto
    digest = sha256(mp4).hexdigest()
    revision = digest[:32]
    sku = str(getattr(approval, "garment_code", "C1717") or "C1717").strip().upper()
    bounds = AUTO_BOUNDS if getattr(approval, "campaign", "") == auto.CAMPAIGN else BOUNDS
    saved = await storage.store_muse_video(tenant_id=tenant, listing_id=approval.listing,
        artwork_sha256=approval.artwork, aspect="vertical", mp4=mp4, required_duration_seconds=bounds,
        storage_revision=revision, drive_only=True,
        **({"garment_code": sku} if sku != "C1717" else {}))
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
