"""Exact-slot rerun requests for the worker-driven Muse lane.

This module deliberately separates user intent from renderer admission. A request
is not a saved image or a lease. The existing V1 pack worker must not consume it
as a thirteen-image job. No migration; the immutable request uses processing_jobs.
"""
from __future__ import annotations

from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.modules.authorization.principal import CurrentPrincipal, require_permission
from app.modules.auth_persistence.model import AuthAuditEventModel
from app.modules.etsy_spy.model import EtsySpyPicked as Picked, EtsySpyListingImage as Gallery
from app.modules.etsy_spy.sms_color_v3 import display
from app.modules.processing.model import ProcessingJobModel as Job
from . import policy

TYPE = "cam_muse_image_slot_rerun"
ENTITY = "cam_muse_image_rerun"
PROTOCOL = "CAM_MUSE_IMAGE_SLOT_RERUN_V1"
PRIORITY = 2_147_483_647
READ = require_permission("etsy_spy.read")
MANAGE = require_permission("etsy_spy.manage")
ACTIVE = ("pending", "retry", "processing")
SHA = r"^[0-9a-f]{64}$"
ROLES = {1: "hero", 2: "macro", 3: "worn_closeup", 4: "folded_editorial",
         **{i: "colorway" for i in range(5, 13)}, 13: "infographic"}

router = APIRouter(tags=["etsy-listing-image-rerun"])


class RequestBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    confirm: Literal[True]
    output_sha256: str = Field(pattern=SHA)


def query(tenant):
    return select(Job).where(Job.tenant_id == tenant, Job.job_type == TYPE,
                             Job.entity_type == ENTITY)


def identity_key(listing, pack, slot, sha):
    return f"cam-image-rerun:{listing}:{pack}:{slot}:{sha}"


def request_view(job):
    d = job.payload_json
    return {
        "jobId": job.id, "listingKey": job.entity_id, "packId": d["packId"],
        "slot": d["slot"], "outputSha256": d["previousSha256"],
        "protocol": PROTOCOL, "priority": "highest", "status": job.status,
        # A real worker acceptance is mandatory before reporting rendering.
        "workerContractReady": bool(d.get("workerAcceptedAt")),
        "state": ("waiting_worker_contract" if job.status == "pending" and
                  not d.get("workerAcceptedAt") else job.status),
        "errorCode": job.last_error_code,
    }


def target(db, tenant, listing, pack, slot, sha, *, lock=False):
    from app.modules.etsy_spy.listing_images import verified_identity
    # A rerun targets an existing gallery position. Its limit comes from
    # the gallery, independently of the older Muse rendering role contract.
    verified_identity(listing, pack, slot)
    if db.get(Picked, (tenant, listing)) is None:
        raise HTTPException(404, "Picked listing not found")
    q = select(Gallery).where(
        Gallery.tenant_id == tenant, Gallery.listing_key == listing,
        Gallery.pack_id == pack, Gallery.slot == slot)
    if lock:
        q = q.with_for_update().execution_options(populate_existing=True)
    row = db.scalar(q)
    if row is None:
        raise HTTPException(404, "Selected Listing Image no longer exists")
    if row.output_sha256 != sha:
        raise HTTPException(409, "Selected image changed; refresh the gallery")
    return row


def exact_render_spec(db, row):
    """Use the current master, recorded role and CAM color, never the thumbnail.

    V1 Muse supports C1717 front. Old Extension contracts differ at roles 3+;
    refuse ambiguous roles rather than render the wrong image.
    """
    if row.garment_code != "C1717" or row.placement not in ("front", "front_center"):
        raise HTTPException(409, "This garment/placement needs an updated Muse contract")
    from app.modules.etsy_spy.sms_mockup_sync import row_metadata
    from app.modules.etsy_spy.extension_color_evidence import row_plan
    meta = row_metadata(row) or {}
    ext = row_plan(row) or {}
    v13 = (meta.get("role_contract") == policy.ROLE_CONTRACT or
           ext.get("role_contract") == policy.ROLE_CONTRACT)
    if row.slot >= 3 and not v13:
        raise HTTPException(409, "Legacy slot role is ambiguous; rerun requires V13 role metadata")
    color = display(row)
    if row.slot != 13 and (not color["name"] or color["status"] not in ("planned", "verified")):
        raise HTTPException(409, "Resolve the selected image color in CAM first")
    from . import candidate_discovery
    source = candidate_discovery.inspect_listing(
        db, row.tenant_id, row.listing_key, allow_reviewed_unknown=True)
    if (source.get("sourceMetadataVerified") is not True or
            source.get("artworkSha256") != row.design_sha256 or
            source.get("sourceSha256") != row.source_sha256):
        raise HTTPException(409, "Current Native Master does not match the selected image")
    return {
        "role": ROLES[row.slot], "slot": row.slot, "garmentSku": row.garment_code,
        "placement": row.placement, "colorName": color["name"],
        "colorRevision": color["revision"], "artworkSha256": row.design_sha256,
        "sourceSha256": row.source_sha256, "sourceJobId": source["sourceJobId"],
        "sourceAssetId": source["sourceAssetId"], "roleContract": policy.ROLE_CONTRACT,
    }


def queue_request(db, principal, listing, pack, slot, sha):
    tenant = principal.active_tenant_id
    from .lite_api import lock_tenant
    lock_tenant(db, tenant)
    from app.modules.etsy_spy.sms_listing_idea_lifecycle import render_blocked, RENDER_HOLD_REASON
    if render_blocked(db, tenant, listing):
        raise HTTPException(409, RENDER_HOLD_REASON)
    row = target(db, tenant, listing, pack, slot, sha, lock=True)
    key = identity_key(listing, pack, slot, sha)
    old = db.scalar(query(tenant).where(Job.idempotency_key == key).with_for_update())
    if old is not None:
        return request_view(old)
    spec = exact_render_spec(db, row)
    job = Job(
        id=str(uuid4()), tenant_id=tenant, job_type=TYPE, entity_type=ENTITY,
        entity_id=listing, idempotency_key=key, priority=PRIORITY, status="pending",
        max_attempts=5, provider_scope="external", provider_key="muse_image_worker_driven",
        concurrency_accounted=False,
        payload_json={
            "protocol": PROTOCOL, "packId": pack, "previousSha256": sha,
            "previousSourceJobId": row.source_job_id,
            "renderSpec": spec, "slot": slot, "requestedBy": principal.user_id,
            "requiredRoles": [slot], "dispatchState": "waiting_worker_contract",
        },
    )
    db.add(job)
    db.add(AuthAuditEventModel(
        tenant_id=tenant, actor_id=principal.user_id, action="listing_image_rerun_requested",
        detail_json={"jobId": job.id, "listingKey": listing, "packId": pack,
                     "slot": slot, "previousSha256": sha, "priority": PRIORITY},
    ))
    db.flush()
    return request_view(job)


def ordered_pending(db, tenant, now, *, limit=20, lock=True, only=None):
    """The explicit rerun lane sorts before ordinary eligible pack work.

    Only a Muse client which negotiates the single-slot protocol may consume
    this list. This is a read/selection primitive, not a renderer grant.
    """
    from app.modules.etsy_spy.sms_listing_idea_lifecycle import render_allowed
    q=query(tenant).where(
        render_allowed(tenant, Job.entity_id),
        Job.status.in_(("pending", "retry")), Job.claimed_by.is_(None),
        Job.cancellation_requested.is_(False), Job.next_attempt_at <= now,
        Job.attempt_count < Job.max_attempts)
    if only is not None:q=q.where(Job.id==only)
    q=q.order_by(Job.priority.desc(),Job.created_at,Job.id).limit(limit)
    return list(db.scalars(q.with_for_update() if lock else q))


@router.post("/listings/{listing_key}/listing-images/{pack_id}/{slot}/rerun")
def request_rerun(listing_key: str, pack_id: str, slot: int, body: RequestBody,
                  request: Request, response: Response,
                  principal: CurrentPrincipal = Depends(MANAGE),
                  db: Session = Depends(get_db)):
    if (request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json"
            or request.headers.get("sec-fetch-site", "").lower() == "cross-site"):
        raise HTTPException(415, "Same-site JSON required")
    result = queue_request(db, principal, listing_key, pack_id, slot, body.output_sha256)
    db.commit()
    response.headers["Cache-Control"] = "private, no-store"
    return result


@router.get("/listings/{listing_key}/listing-images/reruns")
def listing_reruns(listing_key: str, response: Response,
                   principal: CurrentPrincipal = Depends(READ),
                   db: Session = Depends(get_db)):
    tenant = principal.active_tenant_id
    if db.get(Picked, (tenant, listing_key)) is None:
        raise HTTPException(404, "Picked listing not found")
    rows = list(db.scalars(query(tenant).where(Job.entity_id == listing_key)
                           .order_by(Job.created_at.desc(), Job.id).limit(100)))
    response.headers["Cache-Control"] = "private, no-store"
    return {"items": [request_view(j) for j in rows], "protocol": PROTOCOL}
