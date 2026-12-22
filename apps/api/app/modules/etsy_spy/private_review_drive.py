"""Private PNG storage through the CAM-managed ImageGen account.

Independent owner-only folder, never the link-viewer output tree.
"""
import hashlib
import os
import re

import httpx
from fastapi import HTTPException

from app.domain.providers.contracts import StoreAssetInput, StorageProviderError
from app.providers.google import drive_io
from . import imagegen_drive as drive
from .listing_drive_folders import _ensure_child

API = "https://www.googleapis.com/drive/v3/files"
MIME = "application/vnd.google-apps.folder"
LIMIT = 20 * 1024 * 1024
TENANT = "creative-assets-prod"


def require(ok):
    if not ok:
        raise HTTPException(409, "CAM private image identity or access mismatch")


def owner_only(data, identity):
    owner = os.environ["CAM_ETSY_IMAGEGEN_DRIVE_OWNER_EMAIL"].strip().lower()
    permissions = data.get("permissions") or []
    require(owner and data.get("id") == identity and data.get("trashed") is False
            and data.get("ownedByMe") is True and len(permissions) == 1
            and permissions[0].get("type") == "user" and permissions[0].get("role") == "owner"
            and permissions[0].get("emailAddress", "").lower() == owner)


async def metadata(client, identity):
    require(identity == "root" or drive._DRIVE_ID.fullmatch(identity))
    res = await drive_io.get(client, f"{API}/{identity}", params={"fields": (
        "id,trashed,ownedByMe,mimeType,parents,permissions(type,role,emailAddress),"
        "capabilities(canAddChildren),appProperties,sha256Checksum,size")})
    res.raise_for_status()
    return res.json()


async def destination(provider, tenant, *, create=False):
    require(tenant == TENANT)
    token = await provider.get_access_token()
    async with httpx.AsyncClient(headers={"Authorization": "Bearer " + token},
            transport=drive_io.transport(), timeout=20) as client:
        root = await metadata(client, "root")
        parent = root["id"]
        owner_only(root, parent)
        require(root["mimeType"] == MIME and root["capabilities"]["canAddChildren"] is True)
        props = {"cam_tenant_id": tenant, "cam_kind": "private-png-v1"}
        folder = await _ensure_child(client, parent, "CAM-Private-Reviews", props, create=create)
        data = await metadata(client, folder)
        owner_only(data, folder)
        require(data["parents"] == [parent] and data["mimeType"] == MIME
                and data["capabilities"]["canAddChildren"] is True
                and all(data.get("appProperties", {}).get(k) == v for k,v in props.items()))
        return folder


def asset(key, sha):
    require(isinstance(key, str) and key and re.fullmatch("[0-9a-f]{64}", sha))
    return "private-" + hashlib.sha256((key + ":" + sha).encode()).hexdigest()


async def put(tenant, key, sha, raw):
    require(tenant == TENANT and 0 < len(raw) <= LIMIT and raw.startswith(b"\x89PNG\r\n\x1a\n")
            and hashlib.sha256(raw).hexdigest() == sha)
    name = asset(key, sha)
    try:
        provider, _ = drive.provider_and_folder()
        folder = await destination(provider, tenant, create=True)
        stored = await provider.store_asset(StoreAssetInput(tenant_id=tenant, asset_id=name,
            content_hash=sha, filename=name + ".png", destination_folder_id=folder,
            content_type="image/png", size_bytes=len(raw), body=drive._body(raw), replay_bytes=raw))
        identity = stored.remote_file_id
        require(stored.remote_folder_id == folder and drive._DRIVE_ID.fullmatch(identity or ""))
        token = await provider.get_access_token()
        async with httpx.AsyncClient(headers={"Authorization": "Bearer " + token},
                transport=drive_io.transport(), timeout=20) as client:
            data = await metadata(client, identity)
        owner_only(data, identity)
        props = data.get("appProperties") or {}
        require(data.get("mimeType") == "image/png" and data.get("parents") == [folder]
                and data.get("sha256Checksum") == sha and data.get("size") == str(len(raw))
                and props.get("cam_tenant_id") == tenant and props.get("cam_asset_id") == name
                and props.get("cam_content_hash") == sha)
        ref = dict(sha=sha, remote=identity, asset=name, folder=folder, size=len(raw))
        require(await read(tenant, key, sha, ref) == raw)
        return ref
    except (StorageProviderError, httpx.HTTPError, KeyError, ValueError, TypeError) as exc:
        raise HTTPException(503, "CAM private Drive unavailable") from exc


async def read(tenant, key, sha, ref):
    require(tenant == TENANT and ref.get("sha") == sha and ref.get("asset") == asset(key, sha))
    image = await drive.read_design_from_drive(tenant_id=tenant, asset_id=ref["asset"],
        remote_id=ref["remote"], sha256=sha, max_bytes=LIMIT)
    require(len(image) == ref["size"] and hashlib.sha256(image).hexdigest() == sha)
    return image
