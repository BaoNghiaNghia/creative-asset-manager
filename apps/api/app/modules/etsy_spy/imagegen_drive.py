"""Owner-verified Google Drive storage for Etsy Picked Design PNGs.

The VPS never persists new mapped Design image bytes. Uploads are memory-only,
idempotent by immutable CAM job/asset/SHA, and fail closed when Drive OAuth
is not configured. Existing historical local assets remain readable.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import os
import re
from threading import Lock, BoundedSemaphore
from typing import AsyncIterator

import httpx

from fastapi import HTTPException
from PIL import Image, UnidentifiedImageError

from app.core.config import get_settings
from app.domain.providers.contracts import OpenStoredAssetInput, StoreAssetInput, StorageProviderError
from app.modules.storage.provider_factory import build_managed_storage_provider
from app.modules.storage.managed_oauth import managed_storage_oauth_status
from app.providers.google import drive_io
from app.providers.google.storage import GoogleDriveAssetStorage
from .thumbnail_memory_cache import ThumbnailMemoryCache
from .request_metrics import ETSY_PERFORMANCE

# Explicitly authorized link-viewer exception for this single CAM output root.
LINK_VIEWER_ROOT_ID = "1JdCzemUBcLhfro5IbOq5jPze7rdDIJMl"
LINK_VIEWER_POLICY = "CAM_IMAGEGEN_LINK_VIEWER_V1"


def root_link_viewer_enabled():
    return os.getenv("CAM_ETSY_IMAGEGEN_DRIVE_FOLDER_ID", "").strip() == LINK_VIEWER_ROOT_ID


def link_viewer_permission(permission):
    return (isinstance(permission, dict) and permission.get("type") == "anyone"
            and permission.get("role") == "reader"
            and permission.get("allowFileDiscovery") is False)


_DRIVE_ID = re.compile(r"^[A-Za-z0-9_-]{10,128}$")
_MAX_PNG = 80 * 1024 * 1024
_THUMBNAIL_CACHE = ThumbnailMemoryCache()  # Per-process 16 MiB maximum; never originals.
_COLORMATCH_SLOTS = BoundedSemaphore(1)  # One tiny 192px analysis at a time.
_THUMBNAIL_FLIGHTS_LOCK = Lock()
_THUMBNAIL_FLIGHTS: dict[tuple[asyncio.AbstractEventLoop, str, str, str, int],
                         asyncio.Task[bytes]] = {}
# Cap metadata for simultaneous unique Drive requests; do not retain entries
# after task completion. Untracked overflow still works via ordinary fetching.
_MAX_TRACKED_FLIGHTS = 128


def provider_and_folder():
    """Use CAM-managed Google OAuth, never user-supplied bearer credentials."""
    folder = os.getenv("CAM_ETSY_IMAGEGEN_DRIVE_FOLDER_ID", "").strip()
    if not _DRIVE_ID.fullmatch(folder):
        raise HTTPException(503, "ImageGen Google Drive folder is not configured")
    expected_email = os.getenv("CAM_ETSY_IMAGEGEN_DRIVE_OWNER_EMAIL", "").strip().lower()
    if not expected_email or "@" not in expected_email:
        raise HTTPException(503, "ImageGen Google Drive owner identity is not configured")
    # The managed OAuth repository keys connections by root_folder_id.
    # Bind this provider ONLY to the ImageGen folder so connecting its
    # Google account never replaces CAM's unrelated Managed Storage OAuth.
    settings = get_settings().model_copy(update={
        "GOOGLE_MANAGED_STORAGE_ROOT_FOLDER_ID": folder,
    })
    connection = managed_storage_oauth_status(settings)
    # OAuth status intentionally masks account_email. Never compare the
    # masked UI value to an unmasked address; verify the real Drive identity
    # against Google's /about response using the access token below.
    if (connection.get("connected") is not True or
        connection.get("reconnect_required") is True):
        raise HTTPException(503, "Connect CAM Google Drive using the target folder owner account")
    provider = build_managed_storage_provider(settings)
    if not isinstance(provider, GoogleDriveAssetStorage):
        raise HTTPException(503, "CAM Google Drive managed storage must be connected")
    return provider, folder


async def verify_private_drive_destination(provider: GoogleDriveAssetStorage, folder: str, *, verified_parent: str | None = None) -> str:
    """Require owner/write access and the scoped storage sharing policy."""
    try:
        token = await provider.get_access_token()
    except StorageProviderError as exc:
        raise HTTPException(503, "ImageGen Drive credentials require reconnection") from exc
    try:
        return await verify_imagegen_oauth_token(token, folder, verified_parent=verified_parent, return_sharing_status=True)
    except HTTPException as exc:
        cause = exc.__cause__
        refresh = getattr(provider, "refresh_rejected_access_token", None)
        if (not isinstance(cause, StorageProviderError) or
                cause.code != "managed_storage_unauthorized" or refresh is None):
            raise
        try:
            replacement = await refresh(token)
        except StorageProviderError as refresh_error:
            raise HTTPException(503, "ImageGen Drive OAuth refresh unavailable") from refresh_error
        return await verify_imagegen_oauth_token(replacement, folder, verified_parent=verified_parent, return_sharing_status=True)


async def verify_imagegen_oauth_token(
    token: str, folder: str, *, restrict_public_sharing: bool = False,
    allow_public_sharing: bool = False, verified_parent: str | None = None,
    return_sharing_status: bool = False,
) -> bool | str:
    """Validate a scoped OAuth grant before it is saved or used for uploads.

    The Drive folder's public link permissions are never sufficient proof
    that CAM's OAuth account is the right account for design ownership.
    """
    expected_email = os.environ["CAM_ETSY_IMAGEGEN_DRIVE_OWNER_EMAIL"].strip().lower()
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(15, connect=5), transport=drive_io.transport()) as client:
            headers = {"Authorization": f"Bearer {token}"}
            identity_response = await drive_io.get(client,
                "https://www.googleapis.com/drive/v3/about",
                headers=headers, params={"fields": "user(emailAddress)"},
            )
            response = await drive_io.get(client,
                f"https://www.googleapis.com/drive/v3/files/{folder}",
                headers=headers,
                params={"supportsAllDrives": "true",
                        "fields": ("id,mimeType,owners(emailAddress),"
                                   "parents,permissions(id,type,role,allowFileDiscovery),capabilities(canAddChildren)")},
            )
        if identity_response.status_code == 401 or response.status_code == 401:
            raise HTTPException(503, "ImageGen Drive access token rejected") from StorageProviderError(
                "Drive access token rejected", code="managed_storage_unauthorized", retryable=False)
        if identity_response.status_code != 200:
            raise HTTPException(503, "Cannot verify CAM Google Drive OAuth identity")
        identity = identity_response.json()
        if str((identity.get("user") or {}).get("emailAddress") or "").lower() != expected_email:
            raise HTTPException(503, "CAM OAuth is connected to another Google account")
        if response.status_code != 200:
            raise HTTPException(503, "ImageGen Google Drive destination is not accessible")
        data = response.json()
    except HTTPException:
        raise
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        raise HTTPException(503, "ImageGen Google Drive destination validation failed") from exc
    if (data.get("id") != folder or
        data.get("mimeType") != "application/vnd.google-apps.folder" or
        data.get("capabilities", {}).get("canAddChildren") is not True or
        not any(str(item.get("emailAddress") or "").lower() == expected_email
                for item in data.get("owners", []))):
        raise HTTPException(503, "ImageGen Drive folder owner or write access differs")
    permissions = data.get("permissions")
    if not isinstance(permissions, list) or any(not isinstance(p, dict) for p in permissions):
        raise HTTPException(503, "Cannot inspect ImageGen Drive folder sharing")
    public = [permission for permission in permissions
              if permission.get("type") in {"anyone", "domain"}]
    if not public:
        return "restricted" if return_sharing_status else True
    # Only the configured, exact output root (or an explicitly proven child)
    # may use inherited/public viewer links. Never accept public writes, domain
    # grants, discoverable sharing, or unknown permission metadata.
    scoped = root_link_viewer_enabled() and (
        folder == LINK_VIEWER_ROOT_ID or
        (verified_parent == LINK_VIEWER_ROOT_ID and data.get("parents") == [LINK_VIEWER_ROOT_ID]))
    if scoped and len(public) == 1 and link_viewer_permission(public[0]):
        # Preserve a valid Viewer grant even during OAuth reconnect.
        return "link_viewer" if return_sharing_status else True
    if scoped:
        if allow_public_sharing:
            return False
        raise HTTPException(503, "ImageGen Drive sharing must be Restricted or Anyone with the link - Viewer")
    if not restrict_public_sharing:
        if allow_public_sharing:
            return False
        raise HTTPException(503, "Set ImageGen Drive folder sharing to Restricted")
    # The OAuth initiator explicitly chose ImageGen's write-enabled connection.
    # With the verified folder-owner grant, remove ONLY public/domain grants,
    # never named collaborators or owner privileges.
    if any(not re.fullmatch(r"[A-Za-z0-9_-]{3,128}",
                            str(permission.get("id") or ""))
           for permission in public):
        if allow_public_sharing:
            return False
        raise HTTPException(503, "Cannot identify public Google Drive permissions")
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(15, connect=5), transport=drive_io.transport()) as client:
            for permission in public:
                result = await client.delete(
                    f"https://www.googleapis.com/drive/v3/files/{folder}"
                    f"/permissions/{permission['id']}",
                    headers={"Authorization": f"Bearer {token}"},
                    params={"supportsAllDrives": "true"},
                )
                if result.status_code not in {200, 204}:
                    # A Google permissions.delete failure must not discard
                    # otherwise valid owner OAuth, but images stay blocked.
                    if allow_public_sharing:
                        return False
                    raise HTTPException(503, "Could not set ImageGen Drive sharing to Restricted")
            checked = await drive_io.get(client,
                f"https://www.googleapis.com/drive/v3/files/{folder}",
                headers={"Authorization": f"Bearer {token}"},
                params={"supportsAllDrives": "true",
                        "fields": "id,permissions(id,type,role)"},
            )
        if checked.status_code != 200:
            if allow_public_sharing:
                return False
            raise HTTPException(503, "Could not verify restricted Drive sharing")
        updated = checked.json()
    except HTTPException:
        raise
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        if allow_public_sharing:
            return False
        raise HTTPException(503, "Could not verify restricted Drive sharing") from exc
    if updated.get("id") != folder or not isinstance(updated.get("permissions"), list) or any(
        permission.get("type") in {"anyone", "domain"}
        for permission in updated["permissions"]
    ):
        if allow_public_sharing:
            return False
        raise HTTPException(503, "Drive sharing is still public; reconnect after restricting it")
    return "restricted" if return_sharing_status else True


async def _body(payload: bytes) -> AsyncIterator[bytes]:
    for offset in range(0, len(payload), 1024 * 1024):
        yield payload[offset:offset + 1024 * 1024]


def _thumbnail(png: bytes, *, native_master: bool = False,
               with_analysis: bool = False, ink_fit: dict | None = None):
    """Validate a master before creating its small, alpha-preserving preview.

    Native master pixels are never resized or re-encoded for storage. Only the
    separate thumbnail is resampled; the full native PNG stays byte-identical.
    """
    try:
        with Image.open(io.BytesIO(png)) as image:
            width, height = image.size
            if image.format != "PNG":
                raise ValueError("image must be PNG")
            if native_master:
                if (image.mode != "RGBA" or width < 256 or height < 256 or
                    width > 4096 or height > 4096 or width * height > 12_000_000):
                    raise ValueError("invalid native master dimensions or mode")
            elif (image.size != (4500, 5400) or
                  image.mode not in ("RGBA", "RGB", "P")):
                raise ValueError("invalid print artwork")
            image.load()
            reduced = image.convert("RGBA")
            if native_master:
                extrema = reduced.getchannel("A").getextrema()
                if extrema is None or extrema[0] != 0 or extrema[1] == 0:
                    raise ValueError("native master lacks genuine transparency")
                if ink_fit is not None and not image.is_animated:
                    from app.common.utils.ink_bounds import visible_ink_bounds
                    box = visible_ink_bounds(reduced.getchannel("A"))
                    if box:
                        ink_fit.update(version=1, box=list(box), width=box[2] - box[0],
                                       height=box[3] - box[1])
            analysis_png = None
            if with_analysis:
                reduced.thumbnail((512, 512), Image.Resampling.LANCZOS)
                medium = io.BytesIO()
                reduced.save(medium, "PNG", optimize=True)
                analysis_png = medium.getvalue()
            # Preserve the original analysis input. Only the separate UI preview
            # follows the native ink rectangle used for print and video.
            if ink_fit:
                reduced = image.crop(tuple(ink_fit["box"]))
            reduced.thumbnail((192, 192), Image.Resampling.LANCZOS)
            buffer = io.BytesIO()
            reduced.save(buffer, "PNG", optimize=True)
            if with_analysis:
                return buffer.getvalue(), (width, height), analysis_png
            return buffer.getvalue(), (width, height)
    except (OSError, UnidentifiedImageError, ValueError) as exc:
        raise HTTPException(422, "ImageGen design thumbnail cannot be decoded") from exc


def _thumbnail_with_colormatch(png: bytes, *, digest: str, native_master: bool,
                               ink_fit: dict | None = None):
    """Generate the pre-existing small preview and metadata off the API loop."""
    from .color_match import recommend_garment_colors
    with _COLORMATCH_SLOTS:
        preview, dimensions, analysis_png = _thumbnail(
            png, native_master=native_master, with_analysis=True, ink_fit=ink_fit)
        try:
            colors = recommend_garment_colors(preview, digest, analysis_png=analysis_png)
        except Exception:
            # Recommendation failure must never block a genuine artwork.
            colors = None
        return preview, dimensions, colors


async def store_design_to_drive(
    *, tenant_id: str, job_id: str, asset_id: str, digest: str, png: bytes,
    native_master: bool = False,
) -> dict:
    """Upload immutable master + small thumbnail; no VPS PNG persistence.

    Existing print PNGs continue through the original path. Native master
    uploads require an explicit opt-in and preserve original RGBA pixels.
    """
    limit = 20 * 1024 * 1024 if native_master else _MAX_PNG
    if len(png) < 57 or len(png) > limit:
        raise HTTPException(422, "Invalid design PNG size")
    if hashlib.sha256(png).hexdigest() != digest:
        raise HTTPException(422, "ImageGen PNG SHA256 mismatch")
    if native_master and (png[:8] != b"\x89PNG\r\n\x1a\n" or
                          png[24:26] != b"\x08\x06"):
        raise HTTPException(422, "Native master requires 8-bit RGBA PNG")
    # Validate before any external write, including for malformed PNGs.
    ink_fit: dict = {}
    preview, (width, height), color_match = await asyncio.to_thread(
        _thumbnail_with_colormatch, png, digest=digest,
        native_master=native_master, ink_fit=ink_fit,
    )
    provider, folder = provider_and_folder()
    await verify_private_drive_destination(provider, folder)
    thumb_hash = hashlib.sha256(preview).hexdigest()
    async def put(label: str, payload: bytes, sha: str):
        stored = await provider.store_asset(StoreAssetInput(
            tenant_id=tenant_id, asset_id=job_id + ":" + asset_id + ":" + label,
            content_hash=sha, filename=job_id + "-" + asset_id + "-" + label + ".png",
            destination_folder_id=folder, content_type="image/png",
            size_bytes=len(payload), body=_body(payload), replay_bytes=payload,
        ))
        file_id = str(stored.remote_file_id or "")
        if not _DRIVE_ID.fullmatch(file_id):
            raise HTTPException(502, "Google Drive did not confirm file identity")
        return file_id
    try:
        remote_id = await put("original", png, digest)
        preview_id = await put("thumbnail", preview, thumb_hash)
    except StorageProviderError as exc:
        raise HTTPException(503 if exc.retryable else 502,
                            "Google Drive upload is unavailable") from exc
    return {
        "storage_provider": "google_drive_managed", "drive_file_id": remote_id,
        "drive_thumbnail_id": preview_id, "storage_size_bytes": len(png),
        "thumbnail_sha256": thumb_hash, "storage_folder_id": folder,
        "artwork_kind": "native_master_v2" if native_master else "print_png_v1",
        "native_width": width if native_master else None,
        "native_height": height if native_master else None,
        **({"ink_fit": {**ink_fit, "source_sha256": digest}} if ink_fit else {}),
        "color_match": color_match,
    }


def _listing_output_thumbnail(png: bytes) -> tuple[bytes, tuple[int, int]]:
    """Unlike print artwork, garment listing photos are square and may be opaque."""
    try:
        with Image.open(io.BytesIO(png)) as image:
            width, height = image.size
            if (image.format != "PNG" or image.mode not in {"RGBA", "RGB", "P"}
                or width != height or not 512 <= width <= 4096
                or width * height > 16_000_000):
                raise ValueError("invalid listing output dimensions")
            image.load()
            preview = image.convert("RGBA")
            preview.thumbnail((192, 192), Image.Resampling.LANCZOS)
            buffer = io.BytesIO()
            preview.save(buffer, "PNG", optimize=True)
            return buffer.getvalue(), (width, height)
    except (OSError, UnidentifiedImageError, ValueError) as exc:
        raise HTTPException(422, "ImageGen listing photo is not a saved square PNG") from exc


_ROLE_FILES = {
    1: "01-main.png", 2: "02-detail.png", 3: "03-benefit.png",
    4: "04-fit.png", 5: "05-variant-1.png", 6: "06-variant-2.png",
    7: "07-variant-3.png", 8: "08-variant-4.png",
    9: "09-variant-5.png", 10: "10-variant-6.png",
}
_ROLE_FILES_V13 = {
    1: "01-folded-main.png", 2: "02-printed-ink-macro.png",
    3: "03-medium-print-detail.png", 4: "04-base-worn-shirt.png",
    **{slot: f"{slot:02d}-colorway-{slot - 4}.png"
       for slot in range(5, 13)},
    13: "13-benefit-infographic.png",
}


# Central V13 filenames are revision-scoped; preserve all legacy paths.
_CENTRAL_ROLE_CONTRACT = "CAM_ROLE_01_WORN_04_FOLDED_PROPS_V1"
_CENTRAL_ROLE_FILES = {**_ROLE_FILES_V13, 1: "01-base-worn-hero.png",
                       4: "04-folded-editorial-props.png"}


async def store_listing_output_to_drive(
    *, tenant_id: str, pack_id: str, slot: int, digest: str, png: bytes,
    listing_id: str, design_sha256: str, placement: str, garment_code: str,
    main_revision_number: int = 0, expected_slots: int = 10,
    role_contract: str | None = None,
    preview_pack_id: str | None = None,
    replacement_revision_id: str | None = None,
) -> dict:
    """Store a verified output below listing/design/target-garment hierarchy.

    Root is the operator-selected CAM ImageGen Designs folder; never
    reclassify a source listing by its blank type or upload into flat root.
    """
    if role_contract is not None and (role_contract != _CENTRAL_ROLE_CONTRACT or
                                      expected_slots != 13 or main_revision_number != 0):
        raise HTTPException(422, "Invalid central image role contract")
    if preview_pack_id is not None and (role_contract != _CENTRAL_ROLE_CONTRACT or preview_pack_id != pack_id):
        raise HTTPException(422,"Invalid preview pack scope")
    if replacement_revision_id is not None and (not re.fullmatch(r"[a-f0-9]{32}", replacement_revision_id)
            or role_contract != _CENTRAL_ROLE_CONTRACT or main_revision_number or preview_pack_id):
        raise HTTPException(422, "Invalid single-slot replacement identity")
    role_files = (_CENTRAL_ROLE_FILES if role_contract == _CENTRAL_ROLE_CONTRACT else
                  _ROLE_FILES_V13 if expected_slots == 13 else _ROLE_FILES)
    if (expected_slots not in (10, 13) or not 1 <= slot <= expected_slots or
        slot not in role_files or len(png) < 57 or len(png) > _MAX_PNG or
        hashlib.sha256(png).hexdigest() != digest):
        raise HTTPException(422, "Invalid saved ImageGen photo identity")
    if (not isinstance(main_revision_number, int) or
        isinstance(main_revision_number, bool) or
        main_revision_number < 0 or main_revision_number > 10000 or
        (main_revision_number != 0 and (slot != 1 or garment_code not in ("C1717", "G180", "G185", "G500")))):
        raise HTTPException(422, "Invalid saved Main revision identity")
    thumbnail, dimensions = await asyncio.to_thread(_listing_output_thumbnail, png)
    thumb_sha = hashlib.sha256(thumbnail).hexdigest()
    provider, folder = provider_and_folder()
    from .listing_drive_folders import (
        ROOT_FOLDER_ID, ensure_listing_output_folders, verify_listing_file_provenance,
    )
    if folder != ROOT_FOLDER_ID:
        raise HTTPException(503, "CAM ImageGen Designs Drive folder ID mismatch")
    await verify_private_drive_destination(provider, folder)
    hierarchy = await ensure_listing_output_folders(
        provider=provider, root_folder_id=folder, tenant_id=tenant_id,
        listing_id=listing_id, design_sha256=design_sha256,
        placement=placement, garment_code=garment_code,
        **({'preview_pack_id':preview_pack_id} if preview_pack_id is not None else {}),
    )

    revision_suffix = (f":rerun-{replacement_revision_id}" if replacement_revision_id else
                       f":rev-{main_revision_number:04d}" if main_revision_number else "")
    verified_checksums = {}
    async def put(label: str, body: bytes, sha: str,
                  destination: str, filename: str):
        asset_id = f"{pack_id}:listing-{slot:02d}:{label}{revision_suffix}"
        try:
            stored = await provider.store_asset(StoreAssetInput(
                tenant_id=tenant_id,
                asset_id=asset_id,
                content_hash=sha, filename=filename,
                destination_folder_id=destination,
                content_type="image/png", size_bytes=len(body),
                body=_body(body), replay_bytes=body,
            ))
        except StorageProviderError as exc:
            from .listing_drive_folders import invalidate_folder_metadata
            invalidate_folder_metadata()
            raise HTTPException(503 if exc.retryable else 502,
                                "ImageGen Drive listing upload unavailable") from exc
        remote_id = str(stored.remote_file_id or "")
        if (not _DRIVE_ID.fullmatch(remote_id) or
            stored.remote_folder_id != destination):
            raise HTTPException(502, "ImageGen output Drive file location mismatch")
        checksum_ok = await verify_listing_file_provenance(
            provider=provider, remote_file_id=remote_id,
            folder_id=destination, tenant_id=tenant_id,
            asset_id=asset_id, sha256=sha, expected_size=len(body),
        )
        verified_checksums[label] = checksum_ok is True
        return remote_id

    if role_contract == _CENTRAL_ROLE_CONTRACT:
        filename = f"{pack_id}-{role_files[slot]}"
        if replacement_revision_id:
            filename = filename.replace(".png", f"-rerun-{replacement_revision_id}.png")
    else:
        # Keep deployed noncentral filenames for slots 01-10. V13 adds
        # three slots; use its validated role map for those new filenames.
        filename = (role_files[slot].replace(".png",
                    f"-rev-{main_revision_number:04d}.png")
                    if main_revision_number else _ROLE_FILES.get(slot, role_files[slot]))
    remote = await put("original", png, digest,
                       hierarchy["garment_folder_id"], filename)
    small = await put("thumbnail", thumbnail, thumb_sha,
                      hierarchy["thumbnail_folder_id"],
                      filename.replace(".png", "-thumb.png"))
    # The Drive-uploaded thumbnail bytes are already verified and available
    # here. Warm only the existing bounded private memory cache, never the
    # full PNG: the first UI view need not download this exact image again.
    _THUMBNAIL_CACHE.put((tenant_id, small, thumb_sha), thumbnail)
    return {"drive_file_id": remote, "drive_thumbnail_id": small,
            "drive_folder_id": hierarchy["garment_folder_id"],
            "drive_thumbnail_folder_id": hierarchy["thumbnail_folder_id"],
            "drive_relative_path": hierarchy["relative_path"],
            "drive_checksum_verified": verified_checksums,
            "thumbnail_sha256": thumb_sha, "native_width": dimensions[0],
            "native_height": dimensions[1]}


async def readback_interrupted_listing_output(*, tenant_id: str, pack_id: str,
        slot: int, digest: str, garment_folder_id: str | None, thumbnail_folder_id: str | None,
        max_bytes: int, listing_id: str | None = None, design_sha256: str | None = None) -> dict | None:
    """Read-only, exact private Drive proof for an interrupted upload.
    Never creates a folder, rewrites bytes, or resolves ambiguous matches.
    Existing folder identities must come from the same verified CAM pack.
    """
    from .listing_drive_folders import (ROOT_FOLDER_ID, verify_listing_file_provenance,
                                        ensure_listing_output_folders)
    discover = garment_folder_id is None and thumbnail_folder_id is None
    if (not re.fullmatch(r"sp-[a-f0-9]{40}", pack_id)
            or type(slot) is not int or not 1 <= slot <= 13
            or not re.fullmatch(r"[a-f0-9]{64}", digest)
            or (not discover and (not all(isinstance(x, str) and _DRIVE_ID.fullmatch(x)
                     for x in (garment_folder_id, thumbnail_folder_id))
                     or garment_folder_id == thumbnail_folder_id))
            or (discover and (slot != 1 or not listing_id or not design_sha256))):
        raise HTTPException(409, "ImageGen readback identity invalid")
    provider, root = provider_and_folder()
    if root != ROOT_FOLDER_ID:
        raise HTTPException(503, "ImageGen Drive root mismatch")
    await verify_private_drive_destination(provider, root)
    if discover:
        try:
            hierarchy = await ensure_listing_output_folders(provider=provider,
                root_folder_id=root, tenant_id=tenant_id, listing_id=listing_id,
                design_sha256=design_sha256, placement="front", garment_code="C1717",
                create=False)
        except HTTPException as exc:
            if exc.status_code == 404:
                return None
            raise
        garment_folder_id = hierarchy["garment_folder_id"]
        thumbnail_folder_id = hierarchy["thumbnail_folder_id"]
        if garment_folder_id == thumbnail_folder_id:
            raise HTTPException(409, "Interrupted listing folder identity mismatch")
    token = await provider.get_access_token()
    outputs = {}
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"},
            timeout=httpx.Timeout(15, connect=5), follow_redirects=False, transport=drive_io.transport()) as client:
        for label, parent in (("original", garment_folder_id), ("thumbnail", thumbnail_folder_id)):
            asset = f"{pack_id}:listing-{slot:02d}:{label}"
            query = (f"'{parent}' in parents and trashed = false and "
                     f"appProperties has {{ key='cam_asset_id' and value='{asset}' }}")
            response = await drive_io.get(client, "https://www.googleapis.com/drive/v3/files", params={
                "q": query, "pageSize": "3", "fields": "nextPageToken,files(id,parents,appProperties)",
                "supportsAllDrives": "true", "includeItemsFromAllDrives": "true"})
            response.raise_for_status()
            body = response.json()
            files = body.get("files") or []
            if not files and not body.get("nextPageToken"):
                return None
            if len(files) != 1 or body.get("nextPageToken"):
                raise HTTPException(409, "Ambiguous interrupted listing output")
            file = files[0]
            sha = (file.get("appProperties") or {}).get("cam_content_hash")
            if (not isinstance(sha, str) or not re.fullmatch(r"[a-f0-9]{64}", sha)
                    or label == "original" and sha != digest):
                raise HTTPException(409, "Interrupted listing output SHA mismatch")
            await verify_listing_file_provenance(provider=provider, remote_file_id=file["id"],
                folder_id=parent, tenant_id=tenant_id, asset_id=asset, sha256=sha)
            raw = await read_design_from_drive(tenant_id=tenant_id, asset_id=asset,
                remote_id=file["id"], sha256=sha,
                max_bytes=max_bytes if label == "original" else 2 * 1024 * 1024)
            if hashlib.sha256(raw).hexdigest() != sha:
                raise HTTPException(409, "Interrupted listing readback mismatch")
            outputs[label] = (file["id"], sha, raw)
    original, small = outputs["original"], outputs["thumbnail"]
    generated, dimensions = await asyncio.to_thread(_listing_output_thumbnail, original[2])
    if hashlib.sha256(generated).hexdigest() != small[1]:
        raise HTTPException(409, "Interrupted listing thumbnail mismatch")
    return {"png": original[2], "drive_file_id": original[0], "drive_thumbnail_id": small[0],
        "drive_folder_id": garment_folder_id, "drive_thumbnail_folder_id": thumbnail_folder_id,
        "thumbnail_sha256": small[1], "native_width": dimensions[0], "native_height": dimensions[1],
        **({"discovered_listing_id": listing_id, "discovered_design_sha256": design_sha256}
           if discover else {})}


async def delete_listing_output_files_from_drive(
    *, tenant_id: str, pack_id: str, slot: int,
    drive_file_id: str, drive_thumbnail_id: str,
    drive_folder_id: str, drive_thumbnail_folder_id: str,
    output_sha256: str, thumbnail_sha256: str,
) -> dict[str, bool]:
    """Permanently delete only the SHA/tenant-bound PNG and its thumbnail.

    The generic managed provider's delete_asset requires a *direct* child of
    its root folder. ImageGen uses nested listing/garment subfolders, so
    deleting through that generic method would reject a valid file. Verify
    both exact nested parents + appProperties before ANY deletion, use the
    CAM-managed OAuth account, then delete by the verified IDs. A prior
    partial success (Google 404) is safe to retry while DB still holds the
    immutable IDs. No folders, source designs or other slots are touched.
    """
    from .listing_drive_folders import ROOT_FOLDER_ID
    if (not pack_id.startswith("sp-") or not
        re.fullmatch(r"sp-[0-9a-f]{40}", pack_id) or
        type(slot) is not int or not 1 <= slot <= 13 or
        not isinstance(tenant_id, str) or not tenant_id or
        any(not _DRIVE_ID.fullmatch(x) for x in (
            drive_file_id, drive_thumbnail_id,
            drive_folder_id, drive_thumbnail_folder_id)) or
        drive_file_id == drive_thumbnail_id or
        any(not re.fullmatch(r"[0-9a-f]{64}", h) for h in (
            output_sha256, thumbnail_sha256))):
        raise HTTPException(422, "Invalid ImageGen Drive deletion identity")
    provider, root = provider_and_folder()
    if root != ROOT_FOLDER_ID:
        raise HTTPException(503, "ImageGen Drive folder identity changed")
    await verify_private_drive_destination(provider, root)
    try:
        token = await provider.get_access_token()
    except StorageProviderError as exc:
        raise HTTPException(503, "ImageGen Drive connection unavailable") from exc

    targets = (
        ("original", drive_file_id, drive_folder_id, output_sha256),
        ("thumbnail", drive_thumbnail_id, drive_thumbnail_folder_id,
         thumbnail_sha256),
    )
    url = "https://www.googleapis.com/drive/v3/files/"
    existing: list[tuple[str, str]] = []
    verified_assets: list[str] = []
    try:
        async with httpx.AsyncClient(
            headers={"Authorization": f"Bearer {token}"},
            timeout=httpx.Timeout(30, connect=8),
        ) as client:
            for label, file_id, expected_parent, expected_sha in targets:
                response = await drive_io.get(client,
                    url + file_id, params={
                        "supportsAllDrives": "true",
                        "fields": "id,parents,trashed,appProperties",
                    },
                )
                if response.status_code == 404:
                    # A retry after a partial Drive delete is idempotent.
                    continue
                if response.status_code != 200:
                    raise HTTPException(503, "Google Drive image proof unavailable")
                data = response.json()
                props = data.get("appProperties") or {}
                base = f"{pack_id}:listing-{slot:02d}:{label}"
                asset_id = str(props.get("cam_asset_id") or "")
                suffix = asset_id[len(base):] if asset_id.startswith(base) else None
                if (data.get("id") != file_id or data.get("trashed") or
                    expected_parent not in (data.get("parents") or []) or
                    not isinstance(props, dict) or
                    props.get("cam_tenant_id") != tenant_id or
                    props.get("cam_content_hash") != expected_sha or
                    suffix is None or
                    (suffix and not re.fullmatch(r":rerun-[a-f0-9]{32}", suffix) and
                     (slot != 1 or not re.fullmatch(r":rev-[0-9]{4}", suffix)))):
                    raise HTTPException(
                        409, "Drive image identity or ownership mismatch")
                existing.append((label, file_id))
                verified_assets.append(asset_id)
            # A revised Main must have the same revision suffix for original
            # and thumbnail, or this could select unrelated Drive files.
            if len(verified_assets) == 2:
                bases = [f"{pack_id}:listing-{slot:02d}:{label}"
                         for label in ("original", "thumbnail")]
                if (verified_assets[0][len(bases[0]):] !=
                    verified_assets[1][len(bases[1]):]):
                    raise HTTPException(409, "Drive Main revision identity differs")
            for label, file_id in existing:
                response = await client.delete(
                    url + file_id, params={"supportsAllDrives": "true"})
                if response.status_code not in (200, 204, 404):
                    raise HTTPException(503, "Google Drive image deletion failed")
    except (httpx.TimeoutException, httpx.NetworkError, ValueError) as exc:
        raise HTTPException(503, "ImageGen Drive deletion unavailable; retry safely") from exc

    return {"original_deleted": True, "thumbnail_deleted": True}


async def store_listing_pack_manifest_to_drive(
    *, tenant_id: str, listing_id: str, pack_id: str,
    garment_code: str, placement: str, design_sha256: str,
    source_sha256: str, images: list[dict],
    expected_drive_folder_id: str, main_sha256: str | None = None,
    expected_slots: int = 10,
) -> str:
    """Write immutable SHA-versioned 10/13-role manifest, without altering previews."""
    if expected_slots not in (10, 13) or len(images) != expected_slots or \
       sorted(row["slot"] for row in images) != list(range(1, expected_slots + 1)):
        raise HTTPException(409, "Cannot publish incomplete ImageGen pack manifest")
    from .listing_drive_folders import (
        ROOT_FOLDER_ID, ensure_listing_output_folders, verify_listing_file_provenance,
    )
    provider, root = provider_and_folder()
    if root != ROOT_FOLDER_ID:
        raise HTTPException(503, "CAM ImageGen Designs Drive folder ID mismatch")
    await verify_private_drive_destination(provider, root)
    hierarchy = await ensure_listing_output_folders(
        provider=provider, root_folder_id=root, tenant_id=tenant_id,
        listing_id=listing_id, design_sha256=design_sha256,
        placement=placement, garment_code=garment_code,
    )
    if hierarchy["garment_folder_id"] != expected_drive_folder_id:
        raise HTTPException(409, "Existing pack images are outside the design folder")
    role_files = _ROLE_FILES_V13 if expected_slots == 13 else _ROLE_FILES
    items = [
        {"slot": row["slot"], "filename": role_files[row["slot"]],
         "sha256": row["output_sha256"],
         "drive_file_id": row["drive_file_id"],
         "width": row["native_width"], "height": row["native_height"]}
        for row in sorted(images, key=lambda item: item["slot"])
    ]
    import json
    body = (json.dumps({
        "schema": "cam-imagegen-skill-pack-drive-v3" if expected_slots == 13
                  else "cam-imagegen-skill-pack-drive-v2",
        "listing_id": listing_id, "pack_id": pack_id,
        "design_sha256": design_sha256, "source_sha256": source_sha256,
        "placement": placement, "target_garment": garment_code,
        "skill_name": "print-variant-model-10-image",
        "drive_root_folder_id": ROOT_FOLDER_ID, "image_count": expected_slots,
        "images": items,
    }, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    digest = hashlib.sha256(body).hexdigest()
    main_token = (main_sha256[:16] if isinstance(main_sha256, str)
                  and re.fullmatch(r"[0-9a-f]{64}", main_sha256) else None)
    version = "v3" if expected_slots == 13 else "v2"
    manifest_asset = (f"{pack_id}:manifest:{version}:main-{main_token}"
                      if main_token else f"{pack_id}:manifest:{version}")
    manifest_file = (f"manifest-main-{main_token}.json"
                     if main_token else "manifest.json")
    try:
        stored = await provider.store_asset(StoreAssetInput(
            tenant_id=tenant_id, asset_id=manifest_asset,
            content_hash=digest, filename=manifest_file,
            destination_folder_id=hierarchy["garment_folder_id"],
            content_type="application/json", size_bytes=len(body),
            body=_body(body), replay_bytes=body,
        ))
    except StorageProviderError as exc:
        raise HTTPException(503 if exc.retryable else 502,
                            "ImageGen Drive manifest upload unavailable") from exc
    remote_id = str(stored.remote_file_id or "")
    if (not _DRIVE_ID.fullmatch(remote_id) or
        stored.remote_folder_id != hierarchy["garment_folder_id"]):
        raise HTTPException(502, "ImageGen Drive manifest folder mismatch")
    return remote_id


async def read_design_from_drive(*, tenant_id: str, asset_id: str, remote_id: str,
                                  sha256: str, max_bytes: int) -> bytes:
    if not _DRIVE_ID.fullmatch(remote_id):
        raise HTTPException(404, "Design Drive identity invalid")
    if not re.fullmatch(r"[0-9a-f]{64}", str(sha256)):
        raise HTTPException(404, "Design SHA256 invalid")
    # Preserve fail-closed Drive connection/ownership validation on *every*
    # request, including memory-cache hits. ACL is checked by the router.
    provider, _ = provider_and_folder()
    is_thumbnail = asset_id.endswith(":thumbnail") and max_bytes <= 2 * 1024 * 1024
    cache_key = (tenant_id, remote_id, sha256)
    if is_thumbnail:
        cached = _THUMBNAIL_CACHE.get(cache_key)
        if cached is not None:
            if len(cached) > max_bytes:
                raise HTTPException(413, "Drive Design image too large")
            ETSY_PERFORMANCE.cache(True, label=(
                "listing_thumbnail" if ":listing-" in asset_id else "design_thumbnail"))
            return cached

    async def download_and_verify() -> bytes:
        # A concurrent request may have finished after the caller's miss.
        if is_thumbnail:
            cached_now = _THUMBNAIL_CACHE.get(cache_key)
            if cached_now is not None and len(cached_now) <= max_bytes:
                return cached_now
        try:
            streamed = await provider.open_asset(OpenStoredAssetInput(
                tenant_id=tenant_id, asset_id=asset_id,
                remote_file_id=remote_id, content_type="image/png",
            ))
            data = bytearray()
            try:
                async for part in streamed.body:
                    data.extend(part)
                    if len(data) > max_bytes:
                        raise HTTPException(413, "Drive Design image too large")
            finally:
                await streamed.close()
        except StorageProviderError as exc:
            raise HTTPException(503, "Design unavailable on Google Drive") from exc
        image = bytes(data)
        if hashlib.sha256(image).hexdigest() != sha256:
            raise HTTPException(502, "Google Drive Design checksum mismatch")
        if is_thumbnail:
            _THUMBNAIL_CACHE.put(cache_key, image)
        return image

    if not is_thumbnail:
        # Never cache or share the full Native Master response.
        return await download_and_verify()

    loop = asyncio.get_running_loop()
    flight_key = (loop, tenant_id, remote_id, sha256, max_bytes)
    with _THUMBNAIL_FLIGHTS_LOCK:
        task = _THUMBNAIL_FLIGHTS.get(flight_key)
        joined = task is not None and not task.done()
        if not joined:
            task = asyncio.create_task(download_and_verify())
            if len(_THUMBNAIL_FLIGHTS) < _MAX_TRACKED_FLIGHTS:
                _THUMBNAIL_FLIGHTS[flight_key] = task

                def forget(completed: asyncio.Task[bytes]) -> None:
                    with _THUMBNAIL_FLIGHTS_LOCK:
                        if _THUMBNAIL_FLIGHTS.get(flight_key) is completed:
                            _THUMBNAIL_FLIGHTS.pop(flight_key, None)

                task.add_done_callback(forget)
    ETSY_PERFORMANCE.cache(False, coalesced=joined, label=(
        "listing_thumbnail" if ":listing-" in asset_id else "design_thumbnail"))
    # A browser disconnect should not cancel a verified fetch used by other
    # Picked thumbnails. No negative/error results are cached.
    return await asyncio.shield(task)