"""Idempotent, owner-scoped Google Drive folder hierarchy for ImageGen packs.

Root CAM ImageGen Designs -> listing_<ID> -> design_<SHA16>_<placement>
 -> <C1717|G500|G180|G185> -> thumbnails.

All operations use CAM's verified managed-OAuth token. Never make the output
gallery public; a browser reads images exclusively through authenticated CAM.
"""
from __future__ import annotations

import re
import hashlib
import json
import time
from collections import OrderedDict
from threading import Lock
import httpx
from fastapi import HTTPException
from app.domain.providers.contracts import StorageProviderError
from app.providers.google import drive_io

ROOT_FOLDER_ID = "1JdCzemUBcLhfro5IbOq5jPze7rdDIJMl"
_DRIVE = re.compile(r"^[A-Za-z0-9_-]{10,128}$")
_SHA = re.compile(r"^[0-9a-f]{64}$")
_LISTING = re.compile(r"^[0-9]{5,20}$")
_PLACEMENT = re.compile(r"^[a-z][a-z0-9_]{1,40}$")
_GARMENTS = {"C1717", "G500", "G180", "G185"}
_FOLDER_MIME = "application/vnd.google-apps.folder"
_API = "https://www.googleapis.com/drive/v3/files"
# Positive metadata only, scoped to the current OAuth bearer and complete
# immutable folder provenance. Recovery/read-only discovery always bypasses it.
_FOLDER_TTL = 90.0
_FOLDER_CACHE = OrderedDict()
_FOLDER_LOCK = Lock()


def invalidate_folder_metadata():
    with _FOLDER_LOCK:
        _FOLDER_CACHE.clear()


def _folder_cache_key(client, parent, name, props):
    token = client.headers.get("Authorization", "")
    return hashlib.sha256(json.dumps([token, parent, name, props],
                                    sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _cached_folder(key):
    with _FOLDER_LOCK:
        item = _FOLDER_CACHE.get(key)
        if item is None:
            return None
        if item[0] <= time.monotonic():
            _FOLDER_CACHE.pop(key, None)
            return None
        _FOLDER_CACHE.move_to_end(key)
        return item[1]


def _remember_folder(key, child):
    with _FOLDER_LOCK:
        _FOLDER_CACHE[key] = (time.monotonic() + _FOLDER_TTL, child)
        _FOLDER_CACHE.move_to_end(key)
        while len(_FOLDER_CACHE) > 512:
            _FOLDER_CACHE.popitem(last=False)


def _validate_inputs(root, listing, design_sha, placement, garment):
    if (root != ROOT_FOLDER_ID or not _LISTING.fullmatch(listing) or
        not _SHA.fullmatch(design_sha) or
        not _PLACEMENT.fullmatch(placement) or garment not in _GARMENTS):
        raise HTTPException(422, "Invalid ImageGen listing/design/target garment identity")


async def _ensure_child(client: httpx.AsyncClient, parent: str, name: str,
                        props: dict[str, str], *, create=True) -> str:
    try:
        async with drive_io.identity_lock("folder", parent + ":" + name):
            cache_key = _folder_cache_key(client, parent, name, props) if create and drive_io.directory() is not None else None
            if cache_key is not None:
                cached = _cached_folder(cache_key)
                if cached is not None:
                    return cached
            child = await _ensure_child_locked(client, parent, name, props, create=create)
            if cache_key is not None:
                _remember_folder(cache_key, child)
            return child
    except (StorageProviderError, HTTPException) as exc:
        invalidate_folder_metadata()
        if isinstance(exc, HTTPException):
            raise
        raise HTTPException(503 if exc.retryable else 409, "ImageGen Drive folder admission unavailable") from exc


async def _ensure_child_locked(client, parent, name, props, *, create):
    if not _DRIVE.fullmatch(parent) or not re.fullmatch(r"[A-Za-z0-9_-]{2,100}", name):
        raise HTTPException(422, "Invalid ImageGen Drive child identity")
    # All inputs are validated to safe fixed alphabets; Drive q needs no user
    # interpolation beyond these exact names and IDs.
    query = (
        f"'{parent}' in parents and trashed = false and "
        f"mimeType = '{_FOLDER_MIME}' and name = '{name}'"
    )
    params = {
        "q": query, "pageSize": "3",
        "fields": "nextPageToken,files(id,name,parents,mimeType,appProperties)",
        "supportsAllDrives": "true", "includeItemsFromAllDrives": "true",
    }
    try:
        response = await drive_io.get(client, _API, params=params)
        response.raise_for_status()
        payload = response.json()
        found = payload.get("files") or []
        if len(found) > 1 or payload.get("nextPageToken"):
            raise HTTPException(409, "Ambiguous ImageGen Drive folder identity")
        if found:
            child = found[0]
        else:
            if not create:
                raise HTTPException(404, "ImageGen Drive folder not yet present")
            async with drive_io.upload_slot():
                created = await client.post(_API, params={
                    "fields": "id,name,parents,mimeType,appProperties",
                    "supportsAllDrives": "true",
                }, json={"name": name, "mimeType": _FOLDER_MIME,
                         "parents": [parent], "appProperties": props})
                if drive_io.retryable_response(created):
                    await drive_io.note("transient")
                created.raise_for_status()
                child = created.json()
    except HTTPException:
        raise
    except (httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
        raise HTTPException(503, "ImageGen Drive subfolder unavailable") from exc
    child_id = str(child.get("id") or "")
    child_props = child.get("appProperties") or {}
    if (not _DRIVE.fullmatch(child_id) or child.get("name") != name or
        child.get("mimeType") != _FOLDER_MIME or
        parent not in (child.get("parents") or []) or
        not isinstance(child_props, dict) or
        any(child_props.get(k) != v for k, v in props.items())):
        raise HTTPException(409, "ImageGen Drive folder provenance mismatch")
    return child_id



async def verify_listing_file_provenance(
    *, provider, remote_file_id: str, folder_id: str, tenant_id: str,
    asset_id: str, sha256: str, transport: httpx.AsyncBaseTransport | None = None,
    expected_size: int | None = None,
) -> bool:
    """Read back exact SHA, parent, tenant and asset identity after upload.

    The generic managed provider discovers saved files by asset ID, so a
    corrupted or conflicting re-upload must never silently inherit old bytes.
    """
    if (not _DRIVE.fullmatch(remote_file_id) or
        not _DRIVE.fullmatch(folder_id) or not _SHA.fullmatch(sha256)):
        raise HTTPException(422, "Invalid saved Drive file proof")
    try:
        token = await provider.get_access_token()
    except StorageProviderError as exc:
        invalidate_folder_metadata()
        raise HTTPException(503 if exc.retryable else 502, "Managed Drive OAuth unavailable") from exc
    async with httpx.AsyncClient(
        headers={"Authorization": f"Bearer {token}"},
        timeout=httpx.Timeout(25, connect=8), transport=transport if transport is not None else drive_io.transport(),
    ) as client:
        try:
            params = {
                "supportsAllDrives": "true",
                "fields": "id,parents,trashed,appProperties,size,sha256Checksum",
            }
            response = await drive_io.get(client, f"{_API}/{remote_file_id}", params=params)
            refresh = getattr(provider, "refresh_rejected_access_token", None)
            if response.status_code == 401 and refresh is not None:
                client.headers["Authorization"] = "Bearer " + await refresh(token)
                response = await drive_io.get(client, f"{_API}/{remote_file_id}", params=params)
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError, TypeError) as exc:
            invalidate_folder_metadata()
            raise HTTPException(503, "ImageGen Drive saved file proof unavailable") from exc
    props = data.get("appProperties") or {}
    if (data.get("id") != remote_file_id or data.get("trashed") or
        folder_id not in (data.get("parents") or []) or
        props.get("cam_tenant_id") != tenant_id or
        props.get("cam_asset_id") != asset_id or
        props.get("cam_content_hash") != sha256):
        invalidate_folder_metadata()
        raise HTTPException(409, "Drive output SHA, tenant or folder proof mismatch")
    # Only Google's output-only checksum, plus exact size and provenance,
    # qualifies to replace the existing full-media SHA256 readback.
    checksum = data.get("sha256Checksum")
    if (checksum is not None and checksum != sha256) or (
            expected_size is not None and data.get("size") is not None and
            str(data["size"]) != str(expected_size)):
        invalidate_folder_metadata()
        raise HTTPException(409, "Drive content checksum or size mismatch")
    return bool(expected_size is not None and checksum == sha256 and
                data.get("trashed") is False and
                str(data.get("size")) == str(expected_size))

async def ensure_listing_output_folders(
    *, provider, root_folder_id: str, tenant_id: str,
    listing_id: str, design_sha256: str, placement: str,
    garment_code: str, transport: httpx.AsyncBaseTransport | None = None,
    preview_pack_id: str | None = None, create: bool = True,
) -> dict[str, str]:
    """Return stable private Drive folders after exact folder provenance checks.

    Caller must first verify the managed OAuth owner and root folder sharing.
    """
    _validate_inputs(root_folder_id, listing_id, design_sha256,
                     placement, garment_code)
    if not tenant_id or len(tenant_id) > 255:
        raise HTTPException(422, "ImageGen tenant identity required")
    if preview_pack_id is not None and (not isinstance(preview_pack_id,str) or not re.fullmatch(r'sp-[a-f0-9]{40}',preview_pack_id)):
        raise HTTPException(422,"Invalid preview pack identity")
    try:
        token = await provider.get_access_token()
    except StorageProviderError as exc:
        invalidate_folder_metadata()
        raise HTTPException(503 if exc.retryable else 502, "Managed Drive OAuth unavailable") from exc
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(
        headers=headers, timeout=httpx.Timeout(30, connect=8),
        transport=transport if transport is not None else drive_io.transport(),
    ) as client:
        listing = await _ensure_child(
            client, root_folder_id, "listing_" + listing_id,
            {"cam_imagegen_node": "listing-v1", "cam_tenant": tenant_id,
             "cam_listing": listing_id}, create=create,
        )
        design = await _ensure_child(
            client, listing,
            "design_" + design_sha256[:16] + "_" + placement,
            {"cam_imagegen_node": "design-v1", "cam_tenant": tenant_id,
             "cam_listing": listing_id, "cam_design_sha": design_sha256,
             "cam_placement": placement}, create=create,
        )
        name=garment_code if preview_pack_id is None else garment_code+'-preview-'+preview_pack_id
        garment_props={"cam_imagegen_node":"garment-v1" if preview_pack_id is None else "preview-pack-v1",
            "cam_tenant":tenant_id,"cam_listing":listing_id,"cam_design_sha":design_sha256,
            "cam_target":garment_code}
        if preview_pack_id is not None:
            garment_props["cam_preview_pack"]=preview_pack_id
        garment = await _ensure_child(client,design,name,garment_props,create=create)
        thumbnails = await _ensure_child(
            client, garment, "thumbnails",
            {"cam_imagegen_node": "thumbnail-v1", "cam_tenant": tenant_id,
             "cam_listing": listing_id, "cam_design_sha": design_sha256,
             "cam_target": garment_code}, create=create,
        )
    return {"listing_folder_id": listing, "design_folder_id": design,
            "garment_folder_id": garment, "thumbnail_folder_id": thumbnails,
            "relative_path": (
                f"listing_{listing_id}/design_{design_sha256[:16]}_{placement}/"
                f"{name}"
            )}

async def ensure_listing_video_folder(
    *, provider, root_folder_id: str, tenant_id: str,
    listing_id: str, design_sha256: str,
    garment_code: str = "C1717",
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, str]:
    """Keep Muse MP4 output alongside the correct ImageGen listing/design.

    Root -> listing_ID -> design_SHA16_front -> video_ugc (or video_ugc_<sku>).
    Do not create one folder per attempt and do not put MP4s at Drive root.
    """
    sku = str(garment_code or "C1717").strip().upper()
    if (root_folder_id != ROOT_FOLDER_ID or
        not _LISTING.fullmatch(listing_id) or not _SHA.fullmatch(design_sha256)
        or not tenant_id or len(tenant_id) > 255 or sku not in _GARMENTS):
        raise HTTPException(422, "Invalid Muse video destination identity")
    vfolder = "video_ugc" if sku == "C1717" else f"video_ugc_{sku.lower()}"
    vprops = {
        "cam_imagegen_node": "video-ugc-v1",
        "cam_tenant": tenant_id,
        "cam_listing": listing_id,
        "cam_design_sha": design_sha256,
        **({"cam_target": sku} if sku != "C1717" else {}),
    }
    try:
        token = await provider.get_access_token()
    except StorageProviderError as exc:
        invalidate_folder_metadata()
        raise HTTPException(503 if exc.retryable else 502, "Managed Drive OAuth unavailable") from exc
    async with httpx.AsyncClient(
        headers={"Authorization": f"Bearer {token}"},
        timeout=httpx.Timeout(30, connect=8), transport=transport if transport is not None else drive_io.transport(),
    ) as client:
        listing_folder = await _ensure_child(
            client, root_folder_id, "listing_" + listing_id,
            {"cam_imagegen_node": "listing-v1", "cam_tenant": tenant_id,
             "cam_listing": listing_id},
        )
        design_folder = await _ensure_child(
            client, listing_folder, "design_" + design_sha256[:16] + "_front",
            {"cam_imagegen_node": "design-v1", "cam_tenant": tenant_id,
             "cam_listing": listing_id, "cam_design_sha": design_sha256,
             "cam_placement": "front"},
        )
        video_folder = await _ensure_child(
            client, design_folder, vfolder, vprops,
        )
    return {
        "listing_folder_id": listing_folder, "design_folder_id": design_folder,
        "video_folder_id": video_folder,
        "relative_path": (
            f"listing_{listing_id}/design_{design_sha256[:16]}_front/{vfolder}"
        ),
    }