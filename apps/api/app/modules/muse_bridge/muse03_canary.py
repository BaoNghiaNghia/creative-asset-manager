"""Muse-03 enrollment only. A media check never authorizes job operations."""
from __future__ import annotations

import asyncio
import hashlib
import os
import re
import time

import httpx
from fastapi import HTTPException

from app.domain.providers.contracts import StorageProviderError, StoreAssetInput
from app.modules.etsy_spy.listing_drive_folders import _ensure_child
from app.providers.google import drive_io
from . import renderer_canary as drive
from .native_mp4 import MAX_VIDEO_BYTES, MIN_VIDEO_BYTES
from .story_lite import LITE_DURATION_BOUNDS
from .video_storage import validate_mp4
from .worker_accounts import (WorkerAccountConfigError, authorize_pending_gateway_worker,
                              read_registration)

WORKER = "muse-03"
PATH = drive.PATH.replace("muse-02", WORKER)
POLICY = "CAM_MUSE_03_RENDERER_CANARY_V1"
_RUN = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}")
_SHA = re.compile(r"[a-f0-9]{64}")
_LOCK = asyncio.Lock()
_TRANSPORT_LIMIT = 4 * 1024 * 1024


def _grant(tenant):
    # Only the fingerprint-only operator registry can pin an exact Drive transfer.
    # The worker cannot select the destination, issue a grant or renew it.
    record = read_registration(os.environ) or {}
    member = record.get("workers", {}).get(WORKER, {})
    pin = record.get("muse03RendererCanary")
    if (not isinstance(pin, dict) or set(pin) != {
            "tenantId", "workerId", "credentialSha256", "runId", "sha256", "bytes", "expiresAt"}
            or member.get("status") != "pending_activation"
            or pin["tenantId"] != tenant or pin["workerId"] != WORKER
            or not isinstance(pin["credentialSha256"], str)
            or not _SHA.fullmatch(pin["credentialSha256"])
            or pin["credentialSha256"] != member.get("token_sha256")
            or type(pin["expiresAt"]) is not int or time.time() >= pin["expiresAt"]
            or type(pin["bytes"]) is not int or not MIN_VIDEO_BYTES <= pin["bytes"] <= MAX_VIDEO_BYTES
            or not isinstance(pin["runId"], str) or not _RUN.fullmatch(pin["runId"])
            or not isinstance(pin["sha256"], str) or not _SHA.fullmatch(pin["sha256"])):
        return None
    return {k: pin[k] for k in ("runId", "sha256", "bytes", "expiresAt")}


def contract(tenant):
    pin = _grant(tenant)
    return {"policyVersion": POLICY, "method": "POST", "uploadPath": PATH,
            "modeHeader": "X-CAM-Canary-Mode", "defaultMode": "verify",
            "runIdHeader": "X-CAM-Canary-Run-Id", "sha256Header": "X-CAM-Canary-Sha256",
            "contentType": "video/mp4", "aspectRatio": "9:16",
            "minBytes": MIN_VIDEO_BYTES, "maxBytes": MAX_VIDEO_BYTES,
            "minWidth": 720, "durationSecondsRange": list(LITE_DURATION_BOUNDS),
            "storageAllowed": pin is not None, "approvedSample": pin,
            "transportOnly": {"mode": "transport", "width": 1280, "height": 720,
                              "durationSeconds": 10, "maxBytes": _TRANSPORT_LIMIT,
                              "storageAllowed": False, "rendererProof": False},
            "productionClaimAllowedByCanary": False}


def _authenticate(request, tenant, token):
    from app.modules.image_orchestrator.worker_driven import read_roster

    auth = request.headers.getlist("authorization")
    try:
        identity = authorize_pending_gateway_worker(
            auth[0] if len(auth) == 1 else None, environ=os.environ, legacy_token=token)
        if not identity or identity.id != WORKER:
            raise HTTPException(401, "Pending Muse-03 video authentication required")
        # An Image registry is optional. If present, retain its tenant and
        # cross-credential collision checks, including disabled credentials.
        images = read_roster(include_pending=True)
        if images is not None and images.get("tenantId") != tenant:
            raise HTTPException(503, "Image registry tenant mismatch")
    except WorkerAccountConfigError:
        raise HTTPException(503, "Muse registry unavailable") from None
    request.state.muse_worker_id = WORKER
    request.state.muse_tenant_id = tenant


def _check_request(headers, tenant):
    def single(key, default=""):
        values = headers.getlist(key)
        if len(values) > 1:
            raise HTTPException(400, "Duplicate canary header")
        return values[0] if values else default

    mode = single("x-cam-canary-mode", "verify")
    run = single("x-cam-canary-run-id")
    sha = single("x-cam-canary-sha256")
    if mode not in ("verify", "store", "transport") or not _RUN.fullmatch(run) or not _SHA.fullmatch(sha):
        raise HTTPException(422, "Invalid canary mode, run UUID or SHA-256")
    if (single("content-type").lower() != "video/mp4"
            or single("content-encoding", "identity").lower() != "identity"):
        raise HTTPException(415, "Native video/mp4 required")
    length = single("content-length")
    if not re.fullmatch(r"[1-9][0-9]{0,8}", length):
        raise HTTPException(411, "Exact Content-Length required")
    size = int(length)
    limit = _TRANSPORT_LIMIT if mode == "transport" else MAX_VIDEO_BYTES
    if not MIN_VIDEO_BYTES <= size <= limit:
        raise HTTPException(413, "Canary size outside allowed range")
    if mode == "store":
        pin = _grant(tenant)
        if not pin or (run, sha, size) != (pin["runId"], pin["sha256"], pin["bytes"]):
            raise HTTPException(409, "No matching approved canary transfer")
    return mode, run, sha, size


async def _read(request, size):
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > size:
            raise HTTPException(413, "Canary exceeds declared size")
        data.extend(chunk)
    return bytes(data)


async def _folder(provider, tenant):
    root = drive.ROOT_FOLDER_ID
    await drive.verify_private_drive_destination(provider, root)
    token = await provider.get_access_token()
    async with httpx.AsyncClient(
        headers={"Authorization": "Bearer " + token}, transport=drive_io.transport(),
        timeout=httpx.Timeout(25, connect=8),
    ) as client:
        folder = await _ensure_child(client, root, "muse_03_renderer_canary", {
            "cam_imagegen_node": "muse-renderer-canary-v1", "cam_tenant": tenant,
            "cam_worker": WORKER})
    if await drive.verify_private_drive_destination(provider, folder, verified_parent=root) != "restricted":
        raise HTTPException(409, "Canary folder must be restricted")
    return folder


async def _store(tenant, run, sha, raw, recheck):
    provider, root = drive.provider_and_folder()
    if root != drive.ROOT_FOLDER_ID:
        raise HTTPException(503, "Canary storage root mismatch")
    folder = await _folder(provider, tenant)
    asset = f"m03-canary:{run.replace('-', '')}:{sha}"

    async def chunks():
        for start in range(0, len(raw), 1024 * 1024):
            yield raw[start:start + 1024 * 1024]

    recheck()
    result = await provider.store_asset(StoreAssetInput(
        tenant_id=tenant, asset_id=asset, content_hash=sha,
        destination_folder_id=folder, filename=f"native-{run}.mp4",
        content_type="video/mp4", size_bytes=len(raw), body=chunks()))
    file_id = str(result.remote_file_id or "")
    if not drive._DRIVE.fullmatch(file_id) or result.remote_folder_id != folder:
        raise HTTPException(502, "Unexpected canary destination")
    await drive.verify_listing_file_provenance(
        provider=provider, remote_file_id=file_id, folder_id=folder,
        tenant_id=tenant, asset_id=asset, sha256=sha, expected_size=len(raw))
    await drive._readback(provider, tenant, asset, file_id, folder=folder,
                          size=len(raw), sha=sha, strict=True)
    return file_id


async def ingest(request, tenant, token):
    def recheck():
        _authenticate(request, tenant, token)
        try:
            return _check_request(request.headers, tenant)
        except WorkerAccountConfigError:
            raise HTTPException(503, "Canary registry unavailable") from None

    mode, run, sha, size = recheck()
    if _LOCK.locked():
        raise HTTPException(409, "Canary busy", headers={"Retry-After": "15"})
    async with _LOCK:
        try:
            raw = await asyncio.wait_for(_read(request, size), timeout=60)
        except TimeoutError:
            raise HTTPException(408, "Canary upload timed out") from None
        if len(raw) != size or hashlib.sha256(raw).hexdigest() != sha:
            raise HTTPException(422, "Canary SHA-256 or size mismatch")
        if mode == "transport":
            # Diagnostic loopback only. A historical clip can never satisfy
            # native output verification or enter the approved Drive path.
            meta = validate_mp4(raw, "horizontal")
            if (meta.get("width"), meta.get("height"), meta.get("durationSeconds")) != (1280, 720, 10):
                raise HTTPException(422, "Transport requires original 1280x720 10s sample")
            recheck()
            return {"ok": True, "mode": mode, "workerId": WORKER, "runId": run,
                    "sha256": sha, "bytes": size, "transportVerified": True,
                    "containerVerified": False, "storageVerified": False,
                    "rendererVerified": False, "productionClaimChanged": False,
                    "readinessRegistryChanged": False, **meta}
        meta = validate_mp4(raw, "vertical")
        w, h = meta.get("width", 0), meta.get("height", 0)
        if (not 720 <= w <= 4320 or w * 16 != h * 9
                or not LITE_DURATION_BOUNDS[0] <= meta.get("durationSeconds", 0) <= LITE_DURATION_BOUNDS[1]):
            raise HTTPException(422, "Canary requires native vertical dimensions and duration")
        recheck()
        saved = {}
        if mode == "store":
            try:
                file_id = await _store(tenant, run, sha, raw, recheck)
            except StorageProviderError as exc:
                raise HTTPException(503 if exc.retryable else 502, "Canary storage unavailable") from None
            saved = {"driveFileId": file_id}
        return {"ok": True, "policyVersion": POLICY, "workerId": WORKER,
                "runId": run, "sha256": sha, "bytes": size, "mode": mode,
                "containerVerified": True, "storageVerified": bool(saved),
                "providerOriginIndependentlyVerified": False,
                "motionVisualQa": "pending_independent_review",
                "productionListingReceiptVerified": False, "productionClaimChanged": False,
                "readinessRegistryChanged": False, **meta, **saved}
