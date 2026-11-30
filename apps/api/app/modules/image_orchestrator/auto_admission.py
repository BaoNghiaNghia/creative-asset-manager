"""Opt-in CAM scheduler for fresh V6.1 packs. No new worker API.

The protected operator configuration grants scheduling authority separately
from historical single-pack grants. Existing capability/backup/source QA
checks remain authoritative. Default disabled.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from datetime import datetime
from types import SimpleNamespace
from sqlalchemy import select
from fastapi import HTTPException
from . import policy as p, approvals, live_runtime, auto_plan
from .model import ImageFlowControl, ImagePlanApproval, ImagePack
from .identity import ImageIdentity
from .single_product_queue import another_working_pack

INTERVAL=120
LOG=logging.getLogger("uvicorn.error")

def enabled(tenant=None):
    configured=os.getenv("CAM_MUSE_TENANT_ID","")
    return bool(configured and tenant in (None,configured)
        and os.getenv("CAM_MUSE_V61_AUTO_ADMISSION_ENABLED","false").lower() in ("1","true"))

def automation_context(db,tenant,*,allow_busy=False):
    """Check explicit deployment opt-in and live state. Previous approval is
    evidence of native capability only, not a grant for another product.
    """
    if not enabled(tenant):
        return None
    from .adaptive_v61 import REGISTRY, BUNDLE_SHA256
    from .lite_api import image_worker_configured
    if (not image_worker_configured() or REGISTRY.get("bundleBytesVerifiedByCAM") is not True
        or os.getenv("CAM_MUSE_V61_AUTO_BUNDLE_SHA256")!=BUNDLE_SHA256):
        return None
    identity=ImageIdentity(tenant,live_runtime.WORKER,"muse")
    cap,resource=live_runtime.resource_state(db,identity)
    flow=db.get(ImageFlowControl,tenant)
    if (cap is None or resource is None or flow is None or not flow.running
        or not cap.claim_allowed or cap.cooldown_until>int(time.time())
        or resource.shared_with_video
        or (resource.owner_flow is not None and (not allow_busy
            or resource.owner_flow!="image" or resource.owner_worker!=identity.worker))):
        return None
    anchor=os.getenv("CAM_MUSE_V61_AUTO_CAPABILITY_PACK","")
    if not p.valid_sha(anchor):
        return None
    approved=db.get(ImagePlanApproval,(tenant,anchor))
    pack=db.get(ImagePack,(tenant,anchor))
    if (approved is None or pack is None or approved.revoked
        or approved.approved_by!="cam-operator-image-v61"
        or approved.plan_sha256!=pack.plan_sha256
        or pack.garment_sku!="C1717" or not isinstance(pack.approved_plan,dict)
        or "v7Output" in pack.approved_plan or "nativeFirst" in pack.approved_plan
        or not approvals._plan_evidence(pack,approved.evidence)):
        return None
    evidence=approved.evidence.get("executionEvidence",{})
    if not approvals.execution_evidence_valid(evidence):
        return None
    return dict(evidence)

class Sweep:
    def __init__(self):
        self.after=""
        self.retry_after=0

    async def once(self,tenant):
        from app.core.database import SessionLocal
        from .candidate_discovery import discover
        from .live_preflight import preflight, PreflightIncomplete
        from .operator_admission import Admit, admit_pack, backup_receipt, legacy_proof
        if not enabled(tenant) or time.time()<self.retry_after:
            return {"status":"disabled_or_cooldown"}
        with SessionLocal() as db:
            authority=automation_context(db,tenant,allow_busy=True)
            if authority is None:
                return {"status":"stopped_or_unverified"}
            from .maintenance import resume_one
            identity=ImageIdentity(tenant,live_runtime.WORKER,"muse")
            maintenance=resume_one(db,tenant,int(time.time()),identity=identity,
                                   resource_id=live_runtime.RESOURCE)
            action=maintenance["action"]
            if action!="idle":
                db.commit()
                return {"status":action,"listingId":maintenance.get("listingId")}
            # New Picked products use the worker-driven lane when enabled.
            # Keep maintenance above for already admitted historical packs.
            from .worker_driven import enabled as worker_driven_enabled
            if worker_driven_enabled(tenant):
                return {"status":"legacy_drain_only"}
            if another_working_pack(db,tenant):
                return {"status":"busy_or_stopped"}
            try:
                backup_receipt()
            except p.Conflict:
                return {"status":"backup_required"}
            page=discover(db,tenant,self.after,50)
            chosen=next((x for x in page["candidateItems"]
                if x["reason"]=="NEW_PACK_AWAITING_SOURCE_PLAN_AND_FENCE"),None)
            if chosen is None:
                self.after=page["nextAfter"] or ""
                return {"status":"no_candidate","scanned":page["scanned"]}
            listing=chosen["listingId"]
            self.after=listing
            try:
                legacy_proof(db,tenant,SimpleNamespace(listingId=listing,
                    serverOnlyLegacyFence=True,legacyCutoverEvidenceSha256=None))
            except p.Conflict:
                return {"status":"legacy_active"}
            db.rollback()
            try:
                proof=await preflight(db,tenant,listing,chosen["artworkSha256"])
                plan=auto_plan.build(proof)
                body=Admit(listingId=listing,plan=plan,
                    resourceEvidenceSha256=authority["resourceEvidenceSha256"],
                    cronNativeEvidenceSha256=authority["cronNativeEvidenceSha256"],
                    nativeOutputPx=authority["nativeOutputPx"],
                    backupOnlyCanary=True,serverOnlyLegacyFence=True,
                    previewOnlyCanary=False,activate=True)
                result=await admit_pack(body,tenant,db,server_proof=proof,automatic=True)
                return {"status":result["status"],"listingId":listing,
                        "packId":result["packId"],"publicationMinimumPx":1600}
            except PreflightIncomplete as exc:
                retry=exc.detail.get("retryAtUtc")
                if isinstance(retry,str):
                    try:self.retry_after=max(time.time()+INTERVAL,datetime.fromisoformat(retry).timestamp())
                    except (ValueError,TypeError):self.retry_after=time.time()+INTERVAL
                return {"status":"preflight_incomplete","listingId":listing}
            except (p.Conflict,HTTPException,ValueError,KeyError,TypeError):
                return {"status":"candidate_deferred","listingId":listing}

async def run():
    sweep=Sweep()
    tenant=os.getenv("CAM_MUSE_TENANT_ID","")
    LOG.info("Muse V6.1 admission scheduler started interval_seconds=%s",INTERVAL)
    last=None
    ticks=0
    await asyncio.sleep(INTERVAL)
    while enabled(tenant):
        try:
            result=await sweep.once(tenant)
            state=(result["status"],result.get("listingId"))
            ticks+=1
            if state!=last or ticks%5==0:
                LOG.info("Muse V6.1 admission status=%s listing=%s",*state)
                last=state
        except asyncio.CancelledError:
            raise
        except Exception:
            LOG.error("Muse V6.1 admission sweep failed")
        await asyncio.sleep(INTERVAL)