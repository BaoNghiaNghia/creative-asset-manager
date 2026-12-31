"""Tenant-isolated ImageGen listing output gallery.

Device uploads come ONLY from a paired Image Agent, after local PNG SHA
verification. The bytes are stored privately in the existing ImageGen
managed Drive destination. Browser users receive only authenticated CAM
image URLs, never a Windows path, Google Drive ID or device credential.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import re
from collections import defaultdict

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy import select, func, case, update, or_, literal, union_all, exists, null, cast, String, Integer
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.modules.authorization.principal import CurrentPrincipal, require_permission
from app.modules.processing.model import ProcessingJobModel
from .model import (
    EtsySpyListingImage as ListingImage,
    EtsySpyListingImageDeletion as DeletedListingImage,
    EtsySpyPicked as Picked,
)
from .service import authenticate_agent

listing_image_router = APIRouter(tags=["etsy-listing-images"])
# Separate intent lane; never make an unnegotiated rerun a normal 13-role job.
from app.modules.image_orchestrator.slot_rerun import router as slot_rerun_router
listing_image_router.include_router(slot_rerun_router)
READ = require_permission("etsy_spy.read")
MANAGE = require_permission("etsy_spy.manage")
_LISTING = re.compile(r"^[0-9]{5,20}$")
_PACK = re.compile(r"^sp-[0-9a-f]{40}$")
_SHA = re.compile(r"^[0-9a-f]{64}$")
_PLACEMENT = re.compile(r"^[a-z][a-z0-9_]{1,40}$")
_DRIVE_ROOT = "1JdCzemUBcLhfro5IbOq5jPze7rdDIJMl"
_GARMENTS = frozenset({"C1717", "G500", "G180", "G185"})
_MAX_BODY = 112 * 1024 * 1024
_MAX_PNG = 80 * 1024 * 1024
_SUPPORTED_SLOT_COUNTS = frozenset({10})


def listing_preview_requires_review(width: int | None, height: int | None) -> bool:
    """Native output below 2000px is an internal preview, not final listing QA."""
    return width is None or height is None or width < 2000 or height < 2000


def verified_identity(listing_key: str, pack_id: str, slot: int,
                      garment: str | None = None, *, expected_slots: int = 10):
    if (expected_slots not in _SUPPORTED_SLOT_COUNTS or
        not _LISTING.fullmatch(str(listing_key)) or
        not _PACK.fullmatch(str(pack_id)) or
        not isinstance(slot, int) or isinstance(slot, bool) or
        not 1 <= slot <= expected_slots):
        raise HTTPException(422, "Invalid ImageGen listing output identity")
    if garment is not None and garment not in _GARMENTS:
        raise HTTPException(422, "Invalid garment model")


async def _json_payload(request: Request):
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > _MAX_BODY:
            raise HTTPException(413, "ImageGen listing output exceeds size limit")
    try:
        import json
        value = json.loads(data)
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(422, "Invalid ImageGen listing output receipt") from None
    if not isinstance(value, dict):
        raise HTTPException(422, "ImageGen listing output object required")
    return value


async def _ensure_pack_manifest(
    db: Session, tenant: str, listing: str, pack: str, garment: str,
    design_sha: str, source_sha: str, placement: str,
    *, main_revision: bool = False, expected_slots: int = 10,
) -> str | None:
    """Manifest requires the ten current slots.

    Retries, including a lost ACK after the last upload, recreate neither
    images nor a manifest; they only reconcile the original immutable pack.
    """
    rows = db.scalars(select(ListingImage).where(
        ListingImage.tenant_id == tenant,
        ListingImage.listing_key == listing,
        ListingImage.pack_id == pack,
    ).order_by(ListingImage.slot)).all()
    if len(rows) < expected_slots:
        return None
    if len(rows) != expected_slots or [r.slot for r in rows] != list(range(1, expected_slots + 1)):
        raise HTTPException(409, "Incomplete or ambiguous ImageGen pack slots")
    if any(
        r.garment_code != garment or r.design_sha256 != design_sha or
        r.source_sha256 != source_sha or r.placement != placement
        for r in rows
    ):
        raise HTTPException(409, "ImageGen pack source identity changed")
    # Completed 10-role generation is not equivalent to a listing-approved pack.
    # Save individual native previews for internal review, but do not write a
    # final Drive pack manifest if any role remains below native 2000px.
    if any(listing_preview_requires_review(r.native_width, r.native_height)
           for r in rows):
        return None
    remote_ids = {r.drive_manifest_id for r in rows if r.drive_manifest_id}
    if len(remote_ids) > 1:
        raise HTTPException(409, "Conflicting ImageGen Drive manifest identities")
    if len(remote_ids) == 1:
        return remote_ids.pop()
    folder_ids = {r.drive_folder_id for r in rows}
    if len(folder_ids) != 1:
        raise HTTPException(409, "Pack PNGs are scattered across multiple Drive folders")
    expected_folder_id = folder_ids.pop()
    saved = [
        {"slot": r.slot, "output_sha256": r.output_sha256,
         "drive_file_id": r.drive_file_id,
         "native_width": r.native_width, "native_height": r.native_height}
        for r in rows
    ]
    # Do not hold an open read transaction across Google Drive requests.
    db.rollback()
    from .imagegen_drive import store_listing_pack_manifest_to_drive
    remote = await store_listing_pack_manifest_to_drive(
        tenant_id=tenant, listing_id=listing, pack_id=pack,
        garment_code=garment, design_sha256=design_sha,
        source_sha256=source_sha, placement=placement, images=saved,
        expected_drive_folder_id=expected_folder_id,
        expected_slots=expected_slots,
        main_sha256=rows[0].output_sha256 if main_revision else None,
    )
    db.execute(update(ListingImage).where(
        ListingImage.tenant_id == tenant,
        ListingImage.listing_key == listing,
        ListingImage.pack_id == pack,
        ListingImage.design_sha256 == design_sha,
    ).values(drive_manifest_id=remote))
    db.commit()
    return remote


def _maybe_schedule_pack_sanitization(db: Session, background_tasks: BackgroundTasks, tenant_id: str, listing_key: str, pack_id: str, expected_slots: int) -> None:
    if db.get_bind().dialect.name != 'postgresql':
        return
    cnt = db.scalar(select(func.count()).select_from(ListingImage).where(ListingImage.tenant_id == tenant_id, ListingImage.listing_key == listing_key, ListingImage.pack_id == pack_id))
    if cnt == expected_slots:
        background_tasks.add_task(_background_sanitize_completed_pack, tenant_id, listing_key, pack_id)


async def _background_sanitize_completed_pack(tenant_id: str, listing_key: str, pack_id: str) -> None:
    """Automatically strip EXIF/C2PA and stamp PTS/Canva metadata once all 10 slots exist."""
    from app.core.database import SessionLocal
    from .listing_image_exif_sanitizer import ensure_pack_sms_clean_exports

    try:
        with SessionLocal() as bg_db:
            cnt = bg_db.scalar(
                select(func.count())
                .select_from(ListingImage)
                .where(
                    ListingImage.tenant_id == tenant_id,
                    ListingImage.listing_key == listing_key,
                    ListingImage.pack_id == pack_id,
                )
            )
            if cnt == 10:
                await ensure_pack_sms_clean_exports(
                    bg_db,
                    tenant_id=tenant_id,
                    listing_key=listing_key,
                    pack_id=pack_id,
                )
    except Exception:
        return


@listing_image_router.post("/image-agents/{agent_id}/listing-outputs")
async def save_listing_output(
    agent_id: str, request: Request,
    background_tasks: BackgroundTasks,
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    """Idempotent per pack/slot; queued roles are never counted as outputs."""
    agent = authenticate_agent(db, agent_id, authorization, image_only=True)
    payload = await _json_payload(request)
    listing = str(payload.get("listing_id") or "")
    pack = str(payload.get("pack_id") or "")
    garment = str(payload.get("garment_code") or "").upper()
    slot = payload.get("slot")
    expected_slots = payload.get("expected_slots", 10)
    if type(expected_slots) is not int or expected_slots != 10:
        raise HTTPException(422, "Listing Images requires exactly 10 slots")
    verified_identity(listing, pack, slot, garment, expected_slots=expected_slots)
    sha = str(payload.get("sha256") or "")
    design_sha = str(payload.get("design_sha256") or "")
    source_sha = str(payload.get("source_sha256") or "")
    placement = str(payload.get("placement") or "")
    if (not _SHA.fullmatch(sha) or not _SHA.fullmatch(design_sha) or
        not _SHA.fullmatch(source_sha) or not _PLACEMENT.fullmatch(placement) or
        payload.get("drive_root_folder_id") != _DRIVE_ROOT):
        raise HTTPException(422, "SHA-bound design and Drive root identity required")
    if db.get(Picked, (agent.tenant_id, listing)) is None:
        raise HTTPException(409, "Listing is not currently Picked")
    from .sms_mockup_sync import input_metadata
    try:
        color_meta = input_metadata(payload.get("color_metadata"), sku=garment, slot=slot,
                                    design_sha=design_sha, image_sha=sha, expected_slots=expected_slots)
    except (ValueError, TypeError):
        raise HTTPException(422, "Invalid SHA-bound listing image color metadata") from None
    # Main-only revision is explicit compare-and-swap, never a normal resend.
    replace_sha = payload.get("replace_slot_sha256")
    revision_number = payload.get("main_revision_number")
    if replace_sha is not None:
        if (slot != 1 or garment != "C1717" or
            not isinstance(replace_sha, str) or not _SHA.fullmatch(replace_sha) or
            replace_sha == sha or not isinstance(revision_number, int) or
            isinstance(revision_number, bool) or
            not 1 <= revision_number <= 10000):
            raise HTTPException(422, "Invalid C1717 Main replacement receipt")
    elif revision_number is not None:
        raise HTTPException(422, "Main revision number requires previous SHA")
    # Only a verified, listing-exclusive Muse pilot reservation fences this listing.
    from app.modules.image_orchestrator.lite_api import reservation_blocks_legacy
    from .picked_fleet import upload_check
    fleet = upload_check(db, agent, payload, final=False)
    if not fleet and reservation_blocks_legacy(db, agent.tenant_id, listing):
        raise HTTPException(409, "Listing reserved for Muse Image pilot")
    key = (agent.tenant_id, listing, pack, slot)
    # A previously deleted PNG is never re-imported from local receipts.
    # A genuinely new image for this missing slot (new SHA) is permitted
    # only through a later, explicit regeneration workflow.
    if db.get(DeletedListingImage, (*key, sha)) is not None:
        raise HTTPException(409, "Deleted Listing Image cannot be re-synced")
    previous = db.get(ListingImage, key)
    if previous is not None:
        if (previous.garment_code != garment or
            previous.design_sha256 != design_sha or
            previous.source_sha256 != source_sha or previous.placement != placement):
            raise HTTPException(409, "Immutable ImageGen pack source changed")
        if previous.output_sha256 != sha:
            if replace_sha is None or previous.output_sha256 != replace_sha:
                raise HTTPException(409, "Immutable ImageGen output slot changed")
        else:
            # Replays cannot alter an existing color claim. Legacy rows remain
            # unknown until the operator explicitly reconciles them.
            from .sms_color_v3 import base_metadata
            if color_meta is not None and base_metadata(previous.sms_color_metadata) != color_meta:
                raise HTTPException(409, "Listing image color metadata requires reconciliation")
            manifest = await _ensure_pack_manifest(
                db, agent.tenant_id, listing, pack, garment,
                design_sha, source_sha, placement,
                main_revision=bool(replace_sha), expected_slots=expected_slots)
            _maybe_schedule_pack_sanitization(db, background_tasks, agent.tenant_id, listing, pack, expected_slots)
            return {"ok": True, "already_saved": True, "listing_id": listing,
                    "garment_code": garment, "pack_id": pack, "slot": slot,
                    "sha256": sha, "design_sha256": design_sha,
                    "placement": placement, "storage_root_folder_id": _DRIVE_ROOT,
                    "preview_only": listing_preview_requires_review(
                        previous.native_width, previous.native_height),
                    "drive_manifest_id": manifest}
    elif replace_sha is not None:
        raise HTTPException(409, "Main replacement requires existing slot")
    encoded = payload.get("png_base64")
    if not isinstance(encoded, str) or len(encoded) > (_MAX_PNG * 4 // 3 + 16):
        raise HTTPException(413, "ImageGen PNG receipt exceeds limit")
    try:
        png = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        raise HTTPException(422, "Invalid ImageGen output PNG") from None
    if not 57 <= len(png) <= _MAX_PNG or hashlib.sha256(png).hexdigest() != sha:
        raise HTTPException(422, "Saved ImageGen PNG does not match SHA256")
    if png[:8] != b"\x89PNG\r\n\x1a\n":
        raise HTTPException(422, "ImageGen PNG required")
    width = int.from_bytes(png[16:20], "big")
    height = int.from_bytes(png[20:24], "big")
    if not 256 <= width <= 8192 or not 256 <= height <= 8192:
        raise HTTPException(422, "Invalid ImageGen output dimensions")
    review_only = listing_preview_requires_review(width, height)
    declared_review = payload.get("preview_only")
    if declared_review is not None and type(declared_review) is not bool:
        raise HTTPException(422, "Invalid Listing Image preview-only flag")
    if declared_review is True and not review_only:
        raise HTTPException(422, "Preview-only PNG must retain actual native dimensions")
    source_job = str(payload.get("source_job_id") or "")
    if source_job and not re.fullmatch(r"[A-Za-z0-9_-]{4,128}", source_job):
        raise HTTPException(422, "Invalid source ImageGen job ID")
    # Compatibility for the installed Extension's flat color declaration.
    # An untrusted or old declaration never blocks delivery of a valid PNG.
    if color_meta is None and payload.get("image_metadata_schema"):
        from .extension_color_evidence import claim
        try:
            color_meta = claim(payload, sku=garment, slot=slot, image_sha=sha,
                design_sha=design_sha, source_sha=source_sha, source_job=source_job,
                expected_slots=expected_slots)
        except (ValueError, TypeError):
            color_meta = None
    # The Drive helper makes a small private thumbnail, verifies the
    # configured account/folder, and stores the original by content SHA.
    from .imagegen_drive import store_listing_output_to_drive
    remote = await store_listing_output_to_drive(
        tenant_id=agent.tenant_id, pack_id=pack, slot=slot,
        digest=sha, png=png, listing_id=listing,
        design_sha256=design_sha, placement=placement,
        garment_code=garment, expected_slots=expected_slots,
        **({"main_revision_number": revision_number} if replace_sha else {}))
    from .garment_color_observation import safe_observe
    observation = await asyncio.to_thread(safe_observe, png, sku=garment, slot=slot, image_sha=sha)
    # Recheck Picked after I/O to prevent a late unpick from authorizing
    # a new visible gallery entry. Re-pick can restore its previous history.
    if db.get(Picked, (agent.tenant_id, listing)) is None:
        raise HTTPException(409, "Listing was unpicked during upload")
    # A reservation may have been established during Drive I/O. Serialize the
    # final image-only receipt with Lite admission/claim; never lock video rows.
    if db.get_bind().dialect.name == "postgresql":
        from app.modules.image_orchestrator.lite_api import lock_tenant
        lock_tenant(db, agent.tenant_id)
    from .picked_fleet import upload_check
    fleet = upload_check(db, agent, payload, final=True, native_size=(width, height))
    if not fleet and reservation_blocks_legacy(db, agent.tenant_id, listing):
        raise HTTPException(409, "Listing reserved for Muse Image pilot")
    # Recheck after remote upload in case the operator deleted this exact
    # PNG while the upload was in flight.
    if db.get(DeletedListingImage, (*key, sha)) is not None:
        raise HTTPException(409, "Deleted Listing Image cannot be re-synced")
    if replace_sha:
        changed = db.execute(update(ListingImage).where(
            ListingImage.tenant_id == agent.tenant_id,
            ListingImage.listing_key == listing,
            ListingImage.pack_id == pack,
            ListingImage.slot == 1,
            ListingImage.output_sha256 == replace_sha,
        ).values(
            output_sha256=sha,
            thumbnail_sha256=remote["thumbnail_sha256"],
            drive_file_id=remote["drive_file_id"],
            drive_thumbnail_id=remote["drive_thumbnail_id"],
            drive_folder_id=remote["drive_folder_id"],
            drive_thumbnail_folder_id=remote["drive_thumbnail_folder_id"],
            native_width=width, native_height=height,
            source_job_id=source_job or None,
            sms_color_metadata=color_meta,
            garment_color_observation=observation,
        ))
        if changed.rowcount != 1:
            db.rollback()
            raise HTTPException(409, "Main changed while uploading replacement")
        # A new 10-role Drive manifest is written without altering 02-10.
        db.execute(update(ListingImage).where(
            ListingImage.tenant_id == agent.tenant_id,
            ListingImage.listing_key == listing,
            ListingImage.pack_id == pack,
        ).values(drive_manifest_id=None))
    else:
        row = ListingImage(
            tenant_id=agent.tenant_id, listing_key=listing, pack_id=pack, slot=slot,
            garment_code=garment, design_sha256=design_sha,
            source_sha256=source_sha, placement=placement,
            drive_folder_id=remote["drive_folder_id"],
            drive_thumbnail_folder_id=remote["drive_thumbnail_folder_id"],
            output_sha256=sha,
            thumbnail_sha256=remote["thumbnail_sha256"],
            drive_file_id=remote["drive_file_id"],
            drive_thumbnail_id=remote["drive_thumbnail_id"],
            native_width=width, native_height=height,
            source_job_id=source_job or None, sms_color_metadata=color_meta,
            garment_color_observation=observation)
        if fleet:
            from .garment_bundles import plan_entity_id
            from .picked_fleet import tracked, colors10
            db.flush()  # tracked() refreshes the plan, including this transaction's QA receipt.
            colors10.attach(row, tracked(db, agent.tenant_id, plan_entity_id(listing, garment)).payload_json)
        db.add(row)
    db.commit()
    manifest = await _ensure_pack_manifest(
        db, agent.tenant_id, listing, pack, garment,
        design_sha, source_sha, placement,
        main_revision=bool(replace_sha), expected_slots=expected_slots)
    _maybe_schedule_pack_sanitization(db, background_tasks, agent.tenant_id, listing, pack, expected_slots)
    return {"ok": True, "already_saved": False,
            "main_replaced": bool(replace_sha), "listing_id": listing,
            "garment_code": garment, "pack_id": pack, "slot": slot,
            "sha256": sha, "design_sha256": design_sha,
            "placement": placement, "storage_root_folder_id": _DRIVE_ROOT,
            "preview_only": review_only,
            "drive_manifest_id": manifest}


@listing_image_router.post("/image-agents/{agent_id}/listing-color-metadata")
async def recover_extension_colors(agent_id: str, request: Request,
        authorization: str | None = Header(default=None), db: Session = Depends(get_db)):
    """Bounded, exact-receipt metadata repair. No media or SMS writes.

    A paired Image Agent can report its own saved plan, not certify dye color.
    Every item is checked against the current Picked, SHA and Extension job.
    Existing operator assignments and canonical Muse plans remain immutable.
    """
    import json
    from .extension_color_evidence import claim, merge, JOB
    agent = authenticate_agent(db, agent_id, authorization, image_only=True)
    tenant = agent.tenant_id
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        raise HTTPException(415, "JSON required")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 65536:
            raise HTTPException(413, "Color repair batch too large")
        raw.extend(chunk)
    try:
        body = json.loads(raw)
    except (ValueError, TypeError, RecursionError):
        raise HTTPException(422, "Invalid color repair request") from None
    if (not isinstance(body, dict) or set(body) != {"items", "apply"} or
        type(body["apply"]) is not bool or not isinstance(body["items"], list) or
        not 1 <= len(body["items"]) <= 40):
        raise HTTPException(422, "Expected bounded color repair batch")
    if body["apply"] and db.get_bind().dialect.name == "postgresql":
        from app.modules.image_orchestrator.lite_api import lock_tenant
        lock_tenant(db, tenant)
    seen = set()
    results = []
    for i, item in enumerate(body["items"]):
        result = {"index": i, "status": "invalid"}
        if not isinstance(item, dict):
            results.append(result)
            continue
        listing, pack, slot = item.get("listing_id"), item.get("pack_id"), item.get("slot")
        sku, expected = item.get("garment_code"), item.get("expected_slots")
        sha, design_sha, source_sha = (item.get(k) for k in ("sha256","design_sha256","source_sha256"))
        job, placement = item.get("source_job_id"), item.get("placement")
        try:
            if type(expected) is not int or expected not in _SUPPORTED_SLOT_COUNTS or type(slot) is not int:
                raise ValueError("invalid_slot")
            verified_identity(listing, pack, slot, sku, expected_slots=expected)
            if (not isinstance(listing, str) or not isinstance(pack, str) or
                not all(isinstance(s, str) and _SHA.fullmatch(s) for s in (sha,design_sha,source_sha)) or
                not isinstance(job,str) or not JOB.fullmatch(job) or
                not isinstance(placement,str) or not _PLACEMENT.fullmatch(placement) or
                item.get("saved_sidecar_verified") is not True):
                raise ValueError("receipt_identity_invalid")
            key = (listing, pack, slot)
            if key in seen:
                raise ValueError("duplicate_batch_identity")
            seen.add(key)
            incoming = claim(item, sku=sku, slot=slot, image_sha=sha, design_sha=design_sha,
                source_sha=source_sha, source_job=job, expected_slots=expected)
        except (ValueError, TypeError, KeyError, HTTPException):
            results.append(result)
            continue
        # Identical tenant, Picked listing, media SHA, source job and role.
        if db.get(Picked, (tenant, listing)) is None or db.get(DeletedListingImage, (tenant,listing,pack,slot,sha)) is not None:
            results.append({**result, "status": "missing_or_deleted"})
            continue
        query = select(ListingImage).where(ListingImage.tenant_id == tenant,
            ListingImage.listing_key == listing, ListingImage.pack_id == pack, ListingImage.slot == slot)
        if body["apply"]:
            query = query.with_for_update()
        row = db.scalar(query)
        if (row is None or row.output_sha256 != sha or row.design_sha256 != design_sha or
            row.source_sha256 != source_sha or row.source_job_id != job or
            row.garment_code != sku or row.placement != placement):
            results.append({**result, "status": "missing_or_stale"})
            continue
        try:
            # A legacy flat repair must never replace a bound ten-role contract.
            from .garment_bundles import plan_entity_id
            from .picked_fleet import tracked
            owner = tracked(db, tenant, plan_entity_id(listing, sku))
            if owner and owner.payload_json.get("pack") == pack:
                raise ValueError("use_picked_color_receipt")
            updated = merge(row, incoming)
        except (ValueError, TypeError):
            results.append({**result, "status": "conflict"})
            continue
        if updated == row.sms_color_metadata:
            result["status"] = "already_saved"
        elif not body["apply"]:
            result["status"] = "would_save"
        else:
            row.sms_color_metadata = updated
            result["status"] = "saved"
        results.append(result)
    if body["apply"]:
        db.commit()
    else:
        db.rollback()
    return {"ok": True, "applied": body["apply"], "results": results, "sms_written": False}


@listing_image_router.get("/image-agents/{agent_id}/listing-image-coverage")
def read_agent_listing_image_coverage(
    agent_id: str, authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    """Read-only, tenant-scoped proof of which Picked listings already have an image.

    The Image Agent needs this before creating new Skill jobs. No URLs, Drive
    identifiers or other tenants' listings are returned. Fail closed on an
    unavailable endpoint rather than generating duplicate listing art.
    """
    agent = authenticate_agent(db, agent_id, authorization, image_only=True)
    keys = db.scalars(select(ListingImage.listing_key).join(
        Picked, (Picked.tenant_id == ListingImage.tenant_id) &
                (Picked.listing_key == ListingImage.listing_key)
    ).where(ListingImage.tenant_id == agent.tenant_id).distinct().limit(10001)).all()
    if len(keys) > 10000:
        raise HTTPException(409, "Listing Image coverage exceeds safe bound")
    from app.modules.image_orchestrator.worker_driven import reserved_ids
    reserved = reserved_ids(db, agent.tenant_id)
    if len(reserved) > 10000:
        raise HTTPException(409, "Muse reservation coverage exceeds safe bound")
    return {"protocol": "cam-picked-listing-image-coverage-v1",
            "museReservedListingIds": sorted(reserved),
            "complete": True, "coveredListingIds": sorted(set(keys)),
            "total": len(set(keys))}


@listing_image_router.get("/image-agents/{agent_id}/listing-image-slot-coverage")
def _coverage_response(
    agent_id: str, authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    # The receipt is already a validated JSON primitive tree. Build bytes
    # in this synchronous worker instead of walking it on the ASGI loop.
    from fastapi.responses import JSONResponse
    tenant, excluded = _coverage_scope(db, agent_id, authorization)
    return _inflight_coverage(
        (tenant, frozenset(excluded)),
        lambda: JSONResponse(_coverage_data(db, tenant, excluded),
                             headers={"Cache-Control": "private, no-store"}),
    )


from fastapi.responses import Response
from concurrent.futures import Future
from threading import Lock
_coverage_lock = Lock()
_coverage_active = {}


def _inflight_coverage(scope, build):
    # Share simultaneous reads only after independent authentication and
    # identical scheduling scope checks. Never retain receipts between polls.
    with _coverage_lock:
        work = _coverage_active.get(scope)
        owner = work is None
        if owner:
            work = _coverage_active[scope] = Future()
    if not owner:
        result = work.result()
        return Response(result.body, media_type="application/json",
                        headers={"Cache-Control": "private, no-store"})
    try:
        result = build()
        work.set_result(result)
        return result
    except BaseException as exc:
        work.set_exception(exc)
        raise
    finally:
        with _coverage_lock:
            del _coverage_active[scope]


def read_agent_listing_image_slot_coverage(
    agent_id: str, authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    """Complete snapshot of Picked slots inside this agent’s legacy scheduling scope.

    Upload receipts, not queued jobs or inferred counts, are the evidence.
    Pending deletions are the latest tombstone per slot without a newer
    saved PNG. A single SQL statement makes the three sets consistent even
    when an upload or deletion commits concurrently. Never truncate a set.
    """
    return _coverage_data(db, *_coverage_scope(db, agent_id, authorization))


def _coverage_scope(db, agent_id, authorization):
    agent = authenticate_agent(db, agent_id, authorization, image_only=True)
    tenant = agent.tenant_id
    # A worker which explicitly handed off *unsent* parents must not
    # schedule them again. V1 uses this endpoint as its live grant list.
    from .picked_fleet import legacy_exclusions
    relinquished = legacy_exclusions(db,tenant,agent.id)
    return tenant, relinquished


def _coverage_data(db, tenant, relinquished):
    picked = select(Picked.listing_key.label("listing_key")).where(
        Picked.tenant_id == tenant, Picked.listing_key.not_in(relinquished)
    ).order_by(Picked.listing_key).limit(10001).cte("picked_slot_coverage")
    images = select(
        ListingImage.listing_key.label("listing_key"),
        ListingImage.pack_id.label("pack_id"),
        ListingImage.slot.label("slot"),
        ListingImage.garment_code.label("garment_code"),
        ListingImage.design_sha256.label("design_sha256"),
        ListingImage.source_sha256.label("source_sha256"),
        ListingImage.placement.label("placement"),
        ListingImage.output_sha256.label("sha"),
        ListingImage.native_width.label("native_width"),
        ListingImage.native_height.label("native_height"),
    ).join(picked, picked.c.listing_key == ListingImage.listing_key).where(
        ListingImage.tenant_id == tenant
    ).limit(30001).cte("saved_slot_coverage")
    occupied = exists(select(1).where(
        ListingImage.tenant_id == tenant,
        ListingImage.listing_key == DeletedListingImage.listing_key,
        ListingImage.pack_id == DeletedListingImage.pack_id,
        ListingImage.slot == DeletedListingImage.slot,
    ))
    ranked = select(
        DeletedListingImage.listing_key.label("listing_key"),
        DeletedListingImage.pack_id.label("pack_id"),
        DeletedListingImage.slot.label("slot"),
        DeletedListingImage.output_sha256.label("sha"),
        func.row_number().over(
            partition_by=(DeletedListingImage.listing_key,
                          DeletedListingImage.pack_id, DeletedListingImage.slot),
            order_by=(DeletedListingImage.deleted_at.desc(),
                      DeletedListingImage.output_sha256.desc()),
        ).label("rank"),
    ).join(picked, picked.c.listing_key == DeletedListingImage.listing_key).where(
        DeletedListingImage.tenant_id == tenant, ~occupied
    ).cte("ranked_slot_deletions")
    deletions = select(ranked.c.listing_key, ranked.c.pack_id,
                       ranked.c.slot, ranked.c.sha).where(
        ranked.c.rank == 1
    ).limit(30001).cte("pending_slot_deletions")
    # PostgreSQL cannot infer two different types for one shared NULL bind.
    # Cast SQL NULL literals (no bind parameter) to the matching UNION columns.
    null_text = cast(null(), String())
    null_int = cast(null(), Integer())
    statement = union_all(
        select(literal("image").label("kind"), images.c.listing_key,
               images.c.pack_id, images.c.slot, images.c.garment_code,
               images.c.design_sha256, images.c.source_sha256,
               images.c.placement, images.c.sha, images.c.native_width,
               images.c.native_height),
        select(literal("deletion"), deletions.c.listing_key, deletions.c.pack_id,
               deletions.c.slot, null_text, null_text, null_text, null_text,
               deletions.c.sha, null_int, null_int),
        select(literal("picked"), picked.c.listing_key, null_text, null_int,
               null_text, null_text, null_text, null_text, null_text, null_int, null_int),
    )
    picked_ids, receipts, pending = [], [], []
    seen_images, seen_deletions = set(), set()
    for row in db.execute(statement):
        if not _LISTING.fullmatch(row.listing_key or ""):
            raise HTTPException(409, "Invalid Picked listing identity in slot coverage")
        if row.kind == "picked":
            picked_ids.append(row.listing_key)
            continue
        if (not _PACK.fullmatch(row.pack_id or "") or
            type(row.slot) is not int or not 1 <= row.slot <= 13 or
            not _SHA.fullmatch(row.sha or "")):
            raise HTTPException(409, "Invalid saved slot identity in coverage")
        key = (row.listing_key, row.pack_id, row.slot)
        identity = {"listing_id": row.listing_key, "pack_id": row.pack_id, "slot": row.slot}
        if row.kind == "image":
            if (key in seen_images or row.garment_code not in _GARMENTS or
                not _SHA.fullmatch(row.design_sha256 or "") or
                not _SHA.fullmatch(row.source_sha256 or "") or
                not _PLACEMENT.fullmatch(row.placement or "")):
                raise HTTPException(409, "Invalid ImageGen upload receipt in slot coverage")
            seen_images.add(key)
            receipts.append({
                **identity, "garment_code": row.garment_code,
                "design_sha256": row.design_sha256,
                "source_sha256": row.source_sha256,
                "placement": row.placement, "sha256": row.sha,
                "preview_only": listing_preview_requires_review(
                    row.native_width, row.native_height),
            })
        else:
            if key in seen_deletions:
                raise HTTPException(409, "Duplicate deletion receipt in slot coverage")
            seen_deletions.add(key)
            pending.append({**identity, "deleted_sha256": row.sha})
    picked_set = set(picked_ids)
    if (len(picked_ids) != len(picked_set) or len(picked_ids) > 10000 or
        len(receipts) > 30000 or len(pending) > 30000 or
        seen_images & seen_deletions or
        any(key[0] not in picked_set for key in seen_images | seen_deletions)):
        raise HTTPException(409, "Listing Image slot coverage exceeds safe bounds or is inconsistent")
    sort_key = lambda row: (row["listing_id"], row["pack_id"], row["slot"])
    from app.modules.image_orchestrator.worker_driven import reserved_ids
    reserved = reserved_ids(db, tenant)
    if len(reserved) > 10000:
        raise HTTPException(409, "Muse reservation coverage exceeds safe bound")
    return {
        **({"scope":"legacy_agent","transferred_count":len(relinquished)} if relinquished else {}),
        "muse_reserved_listing_ids": sorted(set(reserved) & picked_set),
        "protocol": "cam-picked-listing-slot-coverage-v1", "complete": True,
        "storage_evidence": "cam_upload_receipts", "source_sha256_included": True,
        "picked_listing_ids": sorted(picked_ids), "picked_total": len(picked_ids),
        "images": sorted(receipts, key=sort_key), "image_total": len(receipts),
        "pending_deletions": sorted(pending, key=sort_key), "deletion_total": len(pending),
    }


@listing_image_router.get("/image-agents/{agent_id}/listing-image-regeneration-pending")
def read_pending_listing_image_regeneration(
    agent_id: str, authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    """Read-only list of explicit user-deleted slots, for a future refill pass.

    No automatic ImageGen job is started by deletion. A slot is pending only
    if it is still Picked and no newly regenerated output occupies that slot.
    """
    agent = authenticate_agent(db, agent_id, authorization, image_only=True)
    rows = db.scalars(select(DeletedListingImage).join(
        Picked, (Picked.tenant_id == DeletedListingImage.tenant_id) &
                (Picked.listing_key == DeletedListingImage.listing_key)
    ).where(DeletedListingImage.tenant_id == agent.tenant_id)
      .order_by(DeletedListingImage.deleted_at.desc()).limit(1001)).all()
    if len(rows) > 1000:
        raise HTTPException(409, "Too many pending Listing Image deletions")
    pending = []
    seen = set()
    for row in rows:
        key = (row.tenant_id, row.listing_key, row.pack_id, row.slot)
        if key in seen or db.get(ListingImage, key) is not None:
            continue
        seen.add(key)
        pending.append({
            "listing_id": row.listing_key, "pack_id": row.pack_id,
            "slot": row.slot, "deleted_sha256": row.output_sha256,
        })
    return {"protocol": "cam-listing-image-regeneration-pending-v1",
            "auto_queued": False, "total": len(pending), "slots": pending}


@listing_image_router.delete("/listings/{listing_key}/listing-images/{pack_id}/{slot}")
async def delete_listing_image(
    listing_key: str, pack_id: str, slot: int, sha256: str,
    principal: CurrentPrincipal = Depends(MANAGE),
    db: Session = Depends(get_db),
):
    """Delete exactly ONE selected image (both Drive PNG and thumbnail).

    Never delete entire designs or folders. Only a user with Etsy Spy manage
    rights in the active tenant can act. Compare-and-swap by output SHA
    prevents a stale modal from deleting a newer regenerated image. Only
    after remote deletion succeeds is the gallery row removed; old SHA
    receipts are durably tombstoned for a later regeneration pass.
    """
    verified_identity(listing_key, pack_id, slot, expected_slots=10)
    if not _SHA.fullmatch(sha256):
        raise HTTPException(422, "Selected Listing Image SHA required")
    tenant = principal.active_tenant_id
    if db.get_bind().dialect.name == "postgresql":
        from app.modules.image_orchestrator.lite_api import lock_tenant
        lock_tenant(db, tenant)
    if db.get(Picked, (tenant, listing_key)) is None:
        raise HTTPException(404, "Picked listing not found")
    row = db.scalar(select(ListingImage).where(
        ListingImage.tenant_id == tenant,
        ListingImage.listing_key == listing_key,
        ListingImage.pack_id == pack_id,
        ListingImage.slot == slot,
    ).with_for_update())
    if row is None:
        raise HTTPException(404, "Listing Image no longer exists")
    if row.output_sha256 != sha256:
        raise HTTPException(409, "Listing Image changed; refresh before deleting")
    if db.get(DeletedListingImage, (tenant, listing_key, pack_id,
                                    slot, sha256)) is not None:
        raise HTTPException(409, "Listing Image already marked deleted")
    # A provider may deduplicate content by its tracked asset ID. Never
    # remove a Drive file referenced by another output or tenant.
    target_ids = (row.drive_file_id, row.drive_thumbnail_id)
    if not all(isinstance(value, str) and value for value in target_ids):
        raise HTTPException(409, "Listing Image Drive file IDs missing")
    references = db.scalar(select(func.count()).select_from(ListingImage).where(
        or_(ListingImage.drive_file_id.in_(target_ids),
            ListingImage.drive_thumbnail_id.in_(target_ids))))
    if references != 1:
        raise HTTPException(409, "Drive files have shared Listing Image references")

    from .imagegen_drive import delete_listing_output_files_from_drive
    try:
        remote_result = await delete_listing_output_files_from_drive(
            tenant_id=tenant, pack_id=pack_id, slot=slot,
            drive_file_id=row.drive_file_id,
            drive_thumbnail_id=row.drive_thumbnail_id,
            drive_folder_id=row.drive_folder_id,
            drive_thumbnail_folder_id=row.drive_thumbnail_folder_id,
            output_sha256=row.output_sha256,
            thumbnail_sha256=row.thumbnail_sha256,
        )
        if not isinstance(remote_result, dict) or (
            remote_result.get("original_deleted") is not True or
            remote_result.get("thumbnail_deleted") is not True
        ):
            raise HTTPException(503, "Drive deletion was not fully confirmed")
    except Exception:
        db.rollback()  # Never hide a local row when Drive failed.
        raise
    db.add(DeletedListingImage(
        tenant_id=tenant, listing_key=listing_key, pack_id=pack_id,
        slot=slot, output_sha256=sha256,
    ))
    db.delete(row)
    # All other photos stay intact, but their old 10/13-role manifest can
    # no longer describe a complete pack. Invalidate its DB pointer.
    db.execute(update(ListingImage).where(
        ListingImage.tenant_id == tenant,
        ListingImage.listing_key == listing_key,
        ListingImage.pack_id == pack_id,
    ).values(drive_manifest_id=None))
    picked_for_evict = db.scalar(
        select(Picked)
        .where(Picked.tenant_id == tenant, Picked.listing_key == listing_key)
        .with_for_update()
    )
    if picked_for_evict is not None:
        from .listing_image_exif_sanitizer import evict_clean_export_slot

        evicted_draft = evict_clean_export_slot(
            picked_for_evict.listing_idea_draft
            if isinstance(picked_for_evict.listing_idea_draft, dict)
            else None,
            pack_id=pack_id,
            slot=slot,
        )
        if evicted_draft is not None:
            picked_for_evict.listing_idea_draft = evicted_draft
    db.commit()
    return {
        "ok": True, "deleted": True, "drive_deleted": True,
        "packId": pack_id, "slot": slot, "sha256": sha256,
        "regeneration": "pending_manual_or_later_queue",
        "auto_regenerated": False,
    }


_LEGACY_LITE_JOB_ID = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)


def _image_generation_source(source_job_id, color_metadata, *, legacy_muse=False):
    """Classify the producer from saved receipts, not from slot or appearance."""
    color_source = color_metadata.get("color_source") if isinstance(color_metadata, dict) else None
    if (color_source == "verified_muse_plan" or legacy_muse or
            (source_job_id or "").startswith("cam-image-")):
        return "muse"
    if color_source == "generation_plan":
        return "extension"
    # Historical Lite Muse rows stored only their processing-job UUID.
    # An unresolvable UUID is ambiguous (the job may have been pruned).
    if source_job_id and _LEGACY_LITE_JOB_ID.fullmatch(source_job_id):
        return "unknown"
    # Before Muse, the paired Extension upload was the only gallery writer.
    # Both Muse writers always persist a source job ID.
    return "extension"


def image_generation_source_expression():
    """SQL equivalent of the gallery's receipt classifier for paginated sorts."""
    job_id = ListingImage.source_job_id
    color_source = ListingImage.sms_color_metadata["color_source"].as_string()
    uuid_like = func.lower(job_id).regexp_match(_LEGACY_LITE_JOB_ID.pattern)
    legacy_muse = exists(select(literal(1)).where(
        ProcessingJobModel.tenant_id == ListingImage.tenant_id,
        ProcessingJobModel.entity_id == ListingImage.listing_key,
        ProcessingJobModel.id == job_id,
        ProcessingJobModel.job_type == "cam_muse_image_lite",
        ProcessingJobModel.entity_type == "cam_muse_image",
    ).correlate(ListingImage))
    return case(
        (or_(color_source == "verified_muse_plan",
             func.substr(job_id, 1, 10) == "cam-image-"), "muse"),
        (color_source == "generation_plan", "extension"),
        (uuid_like & legacy_muse, "muse"),
        (uuid_like, "unknown"),
        else_="extension",
    )


def _legacy_muse_jobs(db: Session, tenant_id: str, rows):
    """Resolve ambiguous historical Lite receipts in one tenant-scoped batch."""
    ids = {job_id for listing_key, job_id, metadata in rows
           if job_id and _image_generation_source(job_id, metadata) == "unknown"}
    if not ids:
        return set()
    jobs = db.execute(select(ProcessingJobModel.entity_id, ProcessingJobModel.id).where(
        ProcessingJobModel.tenant_id == tenant_id,
        ProcessingJobModel.job_type == "cam_muse_image_lite",
        ProcessingJobModel.entity_type == "cam_muse_image",
        ProcessingJobModel.id.in_(ids)))
    return {tuple(row) for row in jobs}


def _native_worker_outputs(db: Session, tenant_id: str, rows):
    """Recognize saved native Muse images from matching CAM receipts only.

    This is a gallery display classification, not a manifest, SMS readiness
    or independent creative QA approval. Extension previews retain their
    historical 2000px review rule.
    """
    prefix = "cam-image-wd-"
    candidates = [row for row in rows
        if row.native_width == 1600 and row.native_height == 1600
        and (row.source_job_id or "").startswith(prefix)
        and _LEGACY_LITE_JOB_ID.fullmatch(row.source_job_id[len(prefix):])]
    rerun_prefix = "cam-image-rerun-"
    rerun_rows = [r for r in rows if r.native_width == 1600 and r.native_height == 1600
                  and (r.source_job_id or "").startswith(rerun_prefix)]
    if not candidates and not rerun_rows:
        return set()
    jobs = {job.id: job for job in db.scalars(select(ProcessingJobModel).where(
        ProcessingJobModel.tenant_id == tenant_id,
        ProcessingJobModel.job_type == "cam_muse_image_worker_driven",
        ProcessingJobModel.entity_type == "cam_muse_image",
        ProcessingJobModel.id.in_({row.source_job_id[len(prefix):] for row in candidates}),
    ))}
    verified = set()
    for row in candidates:
        job = jobs.get(row.source_job_id[len(prefix):])
        data = (job.payload_json or {}) if job else {}
        receipt = (data.get("receipts") or {}).get(str(row.slot)) or {}
        if (job is not None and job.entity_id == row.listing_key
                and data.get("packId") == row.pack_id
                and data.get("artworkSha256") == row.design_sha256
                and data.get("sourceSha256") == row.source_sha256
                and receipt.get("role") == row.slot
                and receipt.get("storageVerified") is True
                and receipt.get("imageSha256") == row.output_sha256
                and receipt.get("width") == row.native_width
                and receipt.get("height") == row.native_height):
            verified.add((row.listing_key, row.pack_id, row.slot, row.output_sha256))
    if rerun_rows:
        from app.modules.image_orchestrator import slot_rerun as sr
        replacements = {j.id:j for j in db.scalars(sr.query(tenant_id).where(
            ProcessingJobModel.id.in_({r.source_job_id[len(rerun_prefix):] for r in rerun_rows}),
            ProcessingJobModel.status=="completed"))}
        for row in rerun_rows:
            job = replacements.get(row.source_job_id[len(rerun_prefix):])
            d = job.payload_json if job else {}
            rec = d.get("stagedReceipt") or {}
            spec = d.get("renderSpec") or {}
            if (job and job.entity_id==row.listing_key and d.get("packId")==row.pack_id
                    and d.get("slot")==row.slot and spec.get("artworkSha256")==row.design_sha256
                    and spec.get("sourceSha256")==row.source_sha256 and rec.get("role")==row.slot
                    and rec.get("imageSha256")==row.output_sha256 and rec.get("width")==row.native_width
                    and rec.get("height")==row.native_height and rec.get("storageVerified") is True
                    and rec.get("published") is True):
                verified.add((row.listing_key,row.pack_id,row.slot,row.output_sha256))
    return verified


def _native_output_key(row):
    return (row.listing_key, row.pack_id, row.slot, row.output_sha256)


def _display_rows(db, tenant, images):
    """Keep the previous gallery visible until the first replacement arrives."""
    from . import picked_fleet as pf
    keys = {r.listing_key for r in images}
    if not keys:
        return images
    previous = set(db.execute(pf.rows(tenant, pf.HISTORY).with_only_columns(
        pf.Job.payload_json["listing"].as_string(), pf.Job.entity_id
    ).where(pf.Job.payload_json["listing"].as_string().in_(keys))))
    replaced = {i.listing_key for i in images if (i.listing_key, i.pack_id) not in previous}
    return [i for i in images if i.listing_key not in replaced or (i.listing_key, i.pack_id) not in previous]


def listing_badges(db: Session, tenant_id: str, listing_keys: set[str]):
    """Batch gallery projections from saved rows, not generated-job totals."""
    if not listing_keys:
        return {}
    saved = list(db.scalars(select(ListingImage).where(
        ListingImage.tenant_id == tenant_id,
        ListingImage.listing_key.in_(listing_keys),
    ).order_by(ListingImage.created_at.desc(), ListingImage.pack_id.desc(),
               ListingImage.slot.asc())))
    saved = _display_rows(db, tenant_id, saved)
    counts = defaultdict(dict)
    legacy_muse = _legacy_muse_jobs(db, tenant_id,
        ((row.listing_key, row.source_job_id, row.sms_color_metadata) for row in saved))
    from .picked_native_approval import approved_keys
    approved = approved_keys(db, tenant_id, listing_keys)
    native_outputs = _native_worker_outputs(db, tenant_id, saved)
    from .garment_color_observation import row_observation
    from .sms_color_v3 import display
    for row in saved:
        garment, pack_id, slot = row.garment_code, row.pack_id, row.slot
        thumbnail_sha = row.thumbnail_sha256
        if (not _PACK.fullmatch(pack_id) or not _SHA.fullmatch(thumbnail_sha)
                or not isinstance(slot, int) or not 1 <= slot <= 13):
            raise HTTPException(409, "Invalid saved Listing Image preview identity")
        badge = counts[row.listing_key].setdefault(garment, {
            "garmentCode": garment, "count": 0, "reviewCount": 0,
            "generationCounts": {"extension": 0, "muse": 0, "unknown": 0}})
        badge["count"] += 1
        native = _native_output_key(row) in native_outputs
        if native:
            badge["nativeMuseCount"] = badge.get("nativeMuseCount", 0) + 1
        elif _native_output_key(row) not in approved and listing_preview_requires_review(row.native_width, row.native_height):
            badge["reviewCount"] += 1
        url = (f"/api/v1/etsy-spy/listing-images/{pack_id}/{slot}/thumbnail"
               f"?v={thumbnail_sha[:12]}")
        generation_source = _image_generation_source(row.source_job_id, row.sms_color_metadata,
            legacy_muse=(row.listing_key, row.source_job_id) in legacy_muse)
        badge["generationCounts"][generation_source] += 1
        observation = row_observation(row)
        color_display = display(row)
        if "previewThumbnailUrl" not in badge:
            badge["previewThumbnailUrl"] = url
            badge["previewGenerationSource"] = generation_source
            badge["previewColorDisplay"] = color_display
            if observation is not None:
                badge["previewColorObservation"] = observation
            badge["previewPackId"] = pack_id
            badge["previewSlot"] = slot
        if slot == 1 and "mainThumbnailUrl" not in badge:
            badge["mainThumbnailUrl"] = url
            badge["mainGenerationSource"] = generation_source
            badge["mainColorDisplay"] = color_display
            if observation is not None:
                badge["mainColorObservation"] = observation
            badge["mainPackId"] = pack_id
    return {key: [group[garment] for garment in sorted(
                group, key=lambda code: (code != "C1717", code))]
            for key, group in counts.items()}


@listing_image_router.get("/listing-image-colors/{garment}")
def listing_image_colors(garment:str,response:Response,principal:CurrentPrincipal=Depends(READ)):
    from .sms_color_v3 import palette
    if garment not in _GARMENTS:
        raise HTTPException(422,"Unsupported garment")
    response.headers["Cache-Control"]="private, no-store"
    return {"garmentCode":garment,"colors":palette(garment),"source":"SMS"}


@listing_image_router.post("/listings/{listing_key}/listing-images/{pack_id}/{slot}/color")
async def assign_listing_color(listing_key:str,pack_id:str,slot:int,request:Request,response:Response,
        principal:CurrentPrincipal=Depends(MANAGE),db:Session=Depends(get_db)):
    """Operator-confirmed name only, compare-and-swap against image and color revision."""
    from .sms_color_v3 import display,revision,set_assignment
    from app.modules.auth_persistence.model import AuthAuditEventModel
    import json
    verified_identity(listing_key,pack_id,slot,expected_slots=10)
    if slot==3:
        raise HTTPException(422,"Infographic has no single color")
    if request.headers.get("content-type","").split(";")[0].strip().lower()!="application/json" or request.headers.get("sec-fetch-site","").lower()=="cross-site":
        raise HTTPException(415,"Same-site JSON required")
    raw=bytearray()
    async for chunk in request.stream():
        if len(raw)+len(chunk)>4096:raise HTTPException(413,"Color request too large")
        raw.extend(chunk)
    try:body=json.loads(raw)
    except (ValueError,TypeError,RecursionError):raise HTTPException(422,"Invalid color request") from None
    if (not isinstance(body,dict) or set(body)!={"confirm","output_sha256","expected_color_revision","color_name"}
            or body["confirm"] is not True
            or not all(isinstance(body[k],str) and _SHA.fullmatch(body[k]) for k in ("output_sha256","expected_color_revision"))
            or not isinstance(body["color_name"],str) or not 1<=len(body["color_name"])<=80):
        raise HTTPException(422,"Exact image and color revision required")
    tenant=principal.active_tenant_id
    if db.get_bind().dialect.name=="postgresql":
        from app.modules.image_orchestrator.lite_api import lock_tenant
        lock_tenant(db,tenant)
    picked=db.scalar(select(Picked).where(Picked.tenant_id==tenant,Picked.listing_key==listing_key).with_for_update())
    if picked is None:raise HTTPException(404,"Picked listing not found")
    row=db.scalar(select(ListingImage).where(ListingImage.tenant_id==tenant,
        ListingImage.listing_key==listing_key,ListingImage.pack_id==pack_id,
        ListingImage.slot==slot).with_for_update())
    if row is None:raise HTTPException(404,"Listing image not found")
    if row.output_sha256!=body["output_sha256"] or revision(row)!=body["expected_color_revision"]:
        raise HTTPException(409,"Image or color changed; refresh gallery")
    before=display(row)
    try:set_assignment(row,body["color_name"])
    except (ValueError,TypeError):raise HTTPException(422,"Color not configured for garment") from None
    after=display(row)
    db.add(AuthAuditEventModel(tenant_id=tenant,actor_id=principal.user_id,
        action="listing_image_color_assigned",detail_json={"listing_key":listing_key,"pack_id":pack_id,
            "slot":slot,"output_sha256":row.output_sha256,"previous":before["name"],
            "color_name":after["name"],"source":"operator_verified"}))
    db.commit()
    response.headers["Cache-Control"]="private, no-store"
    return {"colorDisplay":after,"sms_written":False}


@listing_image_router.get("/listings/{listing_key}/listing-images")
def read_listing_gallery(
    listing_key: str, principal: CurrentPrincipal = Depends(READ),
    db: Session = Depends(get_db),
):
    if not _LISTING.fullmatch(listing_key):
        raise HTTPException(422, "Invalid Etsy Listing ID")
    tenant = principal.active_tenant_id
    galleries = _read_galleries(db, tenant, [listing_key])
    if not galleries:
        raise HTTPException(404, "Picked listing not found")
    return galleries[0]


@listing_image_router.get("/listing-galleries")
def read_listing_galleries(
    keys: str, response: Response, principal: CurrentPrincipal = Depends(READ),
    db: Session = Depends(get_db),
):
    """Batch nearby rows. Unknown and out-of-tenant Picked IDs are both omitted."""
    requested = keys.split(",")
    if (len(requested) > 12 or len(set(requested)) != len(requested)
            or not all(_LISTING.fullmatch(key) for key in requested)):
        raise HTTPException(422, "Invalid listing gallery batch")
    response.headers["Cache-Control"] = "private, no-store"
    return {"items": _read_galleries(db, principal.active_tenant_id, requested)}


def _read_galleries(db: Session, tenant: str, requested: list[str]) -> list[dict]:
    allowed = set(db.scalars(select(Picked.listing_key).where(
        Picked.tenant_id == tenant, Picked.listing_key.in_(requested))))
    if not allowed:
        return []
    rows = db.scalars(select(ListingImage).where(
        ListingImage.tenant_id == tenant, ListingImage.listing_key.in_(allowed)
    ).order_by(ListingImage.listing_key, ListingImage.garment_code, ListingImage.created_at,
               ListingImage.pack_id, ListingImage.slot)).all()
    rows = _display_rows(db, tenant, rows)
    legacy_muse = _legacy_muse_jobs(db, tenant,
        ((row.listing_key, row.source_job_id, row.sms_color_metadata) for row in rows))
    from .garment_color_observation import row_observation
    from .sms_color_v3 import display
    groups = {key: defaultdict(list) for key in allowed}
    from app.modules.image_orchestrator import slot_rerun as sr
    # Preserve the existing 200 most recent reruns per listing in a single read.
    job = ProcessingJobModel
    ranked = sr.query(tenant).where(job.entity_id.in_(allowed)).with_only_columns(
        job.id, func.row_number().over(partition_by=job.entity_id,
            order_by=(job.created_at.desc(), job.id.desc())).label("n")).subquery()
    reruns = {}
    for item in db.scalars(select(job).join(ranked, ranked.c.id == job.id).where(
            job.tenant_id == tenant, ranked.c.n <= 200).order_by(ranked.c.n)):
        payload = item.payload_json or {}
        reruns.setdefault((item.entity_id, payload.get("packId"), payload.get("slot"),
                           payload.get("previousSha256")), sr.request_view(item))
    from .picked_native_approval import approved_keys
    approved = approved_keys(db, tenant, allowed)
    native_outputs = _native_worker_outputs(db, tenant, rows)
    for row in rows:
        native = _native_output_key(row) in native_outputs
        image = {
            "generationSource": _image_generation_source(
                row.source_job_id, row.sms_color_metadata,
                legacy_muse=(row.listing_key, row.source_job_id) in legacy_muse),
            "packId": row.pack_id, "slot": row.slot,
            "rerun": reruns.get((row.listing_key, row.pack_id, row.slot, row.output_sha256)),
            "sha256": row.output_sha256,
            "designSha256": row.design_sha256, "placement": row.placement,
            "manifestReady": bool(row.drive_manifest_id) and not
                listing_preview_requires_review(row.native_width, row.native_height),
            "previewOnly": not native and _native_output_key(row) not in approved and listing_preview_requires_review(
                row.native_width, row.native_height),
            "nativeMuseOutput": native,
            "width": row.native_width, "height": row.native_height,
            "savedAt": row.created_at,
            "colorMetadata": row.sms_color_metadata,
            "colorDisplay": display(row),
            "colorObservation": row_observation(row),
            "thumbnailUrl": f"/api/v1/etsy-spy/listing-images/{row.pack_id}/{row.slot}/thumbnail?v={row.thumbnail_sha256[:12]}",
            "previewUrl": f"/api/v1/etsy-spy/listing-images/{row.pack_id}/{row.slot}/preview?v={row.output_sha256[:12]}-w720v1",
            "originalUrl": f"/api/v1/etsy-spy/listing-images/{row.pack_id}/{row.slot}/original?v={row.output_sha256[:12]}",
        }
        groups[row.listing_key][row.garment_code].append(image)
    return [{"listingKey": key, "total": sum(map(len, groups[key].values())),
             "groups": [{"garmentCode": name, "count": len(images), "images": images}
                        for name, images in sorted(groups[key].items(),
                            key=lambda item: (item[0] != "C1717", item[0]))]}
            for key in requested if key in allowed]


def _listing_image_matches_etag(if_none_match: str | None, etag: str) -> bool:
    if not if_none_match:
        return False
    return any(
        tag.strip() in (etag, "W/" + etag, "*")
        for tag in if_none_match.split(",")[:32]
    )


@listing_image_router.get("/listing-images/{pack_id}/{slot}/{quality}")
async def read_listing_output_image(
    pack_id: str, slot: int, quality: str, background_tasks: BackgroundTasks,
    principal: CurrentPrincipal = Depends(READ), db: Session = Depends(get_db),
    if_none_match: str | None = Header(default=None),
):
    if (not _PACK.fullmatch(pack_id) or not 1 <= slot <= 13
            or quality not in {"thumbnail", "preview", "original"}):
        raise HTTPException(404, "ImageGen listing output not found")
    tenant = principal.active_tenant_id
    # IMPORTANT: check the principal, tenant and current Picked ACL BEFORE
    # a 304/cache response, so cross-tenant or unpicked objects never validate.
    row = db.scalar(select(ListingImage).where(
        ListingImage.tenant_id == tenant, ListingImage.pack_id == pack_id,
        ListingImage.slot == slot,
        select(Picked.listing_key).where(
            Picked.tenant_id == tenant,
            Picked.listing_key == ListingImage.listing_key).exists(),
    ))
    if row is None:
        raise HTTPException(404, "ImageGen listing output not found")
    from .listing_image_preview import PREVIEW_VERSION
    sha = row.thumbnail_sha256 if quality == "thumbnail" else row.output_sha256
    fingerprint = hashlib.sha256(
        (sha + ":" + (PREVIEW_VERSION if quality == "preview" else quality)).encode("ascii")
    ).hexdigest()
    etag = '"' + fingerprint + '"'
    headers = {
        "Cache-Control": "private, no-cache, must-revalidate",
        "Vary": "Cookie, Authorization",
        "X-Content-Type-Options": "nosniff",
        "ETag": etag,
    }
    if _listing_image_matches_etag(if_none_match, etag):
        return Response(status_code=304, headers=headers)

    drive_id = row.drive_thumbnail_id if quality == "thumbnail" else row.drive_file_id
    # CDN mode is completely opt-in and never applies to original PNGs.
    # Every ticket is issued only AFTER the same principal/tenant/Picked ACL.
    from .listing_image_cdn import cdn_config, available_cdn_url, stage_derivative
    cdn = cdn_config(tenant_id=tenant) if quality in {"thumbnail", "preview"} else None
    from .listing_image_shared_r2 import (
        config_for_tenant as shared_r2_config,
        read_derivative as read_shared_derivative,
        object_key as shared_object_key,
        signed_worker_url as shared_worker_url,
        worker_ready as shared_worker_ready,
        stage_derivative as stage_shared_derivative,
    )
    shared = (shared_r2_config(tenant)
              if quality in {"thumbnail", "preview"} and cdn is None else None)
    if cdn is not None:
        # Release the SELECT transaction before even a fast Worker HEAD probe.
        db.rollback()
        cdn_url = await available_cdn_url(
            cdn, tenant_id=tenant, pack_id=pack_id,
            slot=slot, quality=quality, sha256=sha)
        if cdn_url:
            return RedirectResponse(
                cdn_url, status_code=302,
                headers={"Cache-Control": "private, no-store",
                         "Vary": "Cookie, Authorization",
                         "Referrer-Policy": "no-referrer",
                         "X-Content-Type-Options": "nosniff"})

    # Release SELECT transaction before private R2/Drive network I/O.
    db.rollback()
    if shared is not None:
        # Reuse CAM's EXISTING private R2 bucket via its own image namespace.
        # The currently deployed video Worker is video-only, so edge delivery
        # remains a separate gate until signed image routes are verified.
        cached = await read_shared_derivative(
            shared, tenant_id=tenant, pack_id=pack_id, slot=slot,
            quality=quality, sha256=sha)
        if cached is not None:
            signed = (shared_worker_url(
                shared, shared_object_key(
                    shared, tenant_id=tenant, pack_id=pack_id,
                    slot=slot, quality=quality, sha256=sha))
                if await shared_worker_ready(shared) else None)
            if signed:
                return RedirectResponse(signed, status_code=302, headers={
                    "Cache-Control": "private, no-store",
                    "Vary": "Cookie, Authorization",
                    "Referrer-Policy": "no-referrer",
                    "X-Content-Type-Options": "nosniff",
                })
            return Response(
                cached,
                media_type="image/webp" if quality == "preview" else "image/png",
                headers={**headers, "X-CAM-Image-Cache": "R2-HIT"})
    if quality == "preview":
        from .listing_image_preview import get_listing_preview
        webp = await get_listing_preview(
            tenant_id=tenant, pack_id=pack_id, slot=slot,
            remote_id=drive_id, sha256=sha)
        if cdn is not None:
            background_tasks.add_task(
                stage_derivative, cdn, tenant_id=tenant, pack_id=pack_id,
                slot=slot, quality=quality, sha256=sha, data=webp)
        if shared is not None:
            background_tasks.add_task(
                stage_shared_derivative, shared, tenant_id=tenant, pack_id=pack_id,
                slot=slot, quality=quality, sha256=sha, data=webp)
        return Response(webp, media_type="image/webp", headers=headers)
    from .imagegen_drive import read_design_from_drive
    png = await read_design_from_drive(
        tenant_id=tenant, asset_id=f"{pack_id}:listing-{slot:02d}:{quality}",
        remote_id=drive_id, sha256=sha,
        max_bytes=2 * 1024 * 1024 if quality == "thumbnail" else _MAX_PNG)
    if cdn is not None:
        background_tasks.add_task(
            stage_derivative, cdn, tenant_id=tenant, pack_id=pack_id,
            slot=slot, quality=quality, sha256=sha, data=png)
    if shared is not None:
        background_tasks.add_task(
            stage_shared_derivative, shared, tenant_id=tenant, pack_id=pack_id,
            slot=slot, quality=quality, sha256=sha, data=png)
    return Response(png, media_type="image/png", headers=headers)