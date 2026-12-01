"""Small bounded CAM-side recovery sweep, no rendering or speculative release.

Only never-used first grants after actual expiry, and positively reconciled
terminal failures from the worker-driven V2 contract, are automatically
requeued. A used or ambiguous grant stays owned until the worker reconciles.
"""
from datetime import timedelta
import logging

from fastapi import HTTPException
from sqlalchemy import or_
from app.core.database import SessionLocal
from . import worker_driven as wd
from .identity import ImageIdentity

LOGGER = logging.getLogger("uvicorn.error")
MAX_RECOVERIES = 20


def sweep(db, tenant, now=None):
    now=now or wd.utc()
    out={"requeued":[],"skipped":False}
    if not wd.pool_enabled():
        return {**out,"skipped":True}
    roster=wd.read_roster()
    if not roster or roster["tenantId"]!=tenant or not roster["enabled"]:
        return {**out,"skipped":True}
    wd.lock_tenant(db,tenant)
    if not wd.claim_enabled(db,ImageIdentity(tenant,next(iter(roster["workers"])),"muse"),lock=True):
        return {**out,"skipped":True}
    Job=wd.Job
    # SQL filters exclude used expired jobs before the bounded scan.
    rows=list(db.scalars(wd.jobs(tenant).where(
        Job.cancellation_requested.is_(False),Job.attempt_count<wd.MAX_CLAIMS,
        or_(
            (Job.status=="processing") & (Job.attempt_count==1) &
            (Job.lease_expires_at<=now) &
            (Job.payload_json["leaseUseObserved"].as_boolean().is_(False)),
            (Job.status=="failed") & (Job.lease_expires_at.is_(None)) &
            (Job.completed_at<=now-timedelta(seconds=wd.POOL_RECOVERY_GRACE_SECONDS)) &
            (Job.payload_json["poolClosedReconciled"]["at"].as_string().is_not(None)) &
            (Job.payload_json["poolAutoRecovery"]["at"].as_string().is_(None))
        )).order_by(Job.created_at,Job.id).limit(MAX_RECOVERIES)
        .with_for_update().execution_options(populate_existing=True)))
    for job in rows:
        d=job.payload_json
        if d.get("protocol")!=wd.PROTOCOL or d.get("providerCooldown") is True:
            continue
        if job.status=="processing":
            if not (job.attempt_count==1 and d.get("epoch")==1 and d.get("leaseUseObserved") is False
                    and d.get("lastHeartbeatAt") is None and d.get("progressSeq")==0
                    and d.get("progress")=="claimed" and not d.get("receipts") and not d.get("intents")
                    and wd.aware(job.lease_expires_at)<=now):
                continue
            reason="unused_grant_expired"
        else:
            marker=d.get("poolClosedReconciled") or {}
            if not (job.last_error_code in wd.POOL_TRANSIENT_ERRORS and d.get("leaseHash") is None
                    and marker.get("workerId")==job.claimed_by and marker.get("epoch")==d.get("epoch")
                    and d.get("poolAutoRecovery") is None and d.get("dailyAuditRecovery") is None):
                continue
            reason="worker_reconciled_failure"
        try:
            wd.source(db,job)
            saved,retired,tombstones=wd.receipt_state(db,job)
        except HTTPException as exc:
            if exc.status_code not in (404,409):
                raise
            continue
        intents=d.get("intents",{})
        if retired or tombstones or set(intents)!=set(saved) or any(v.get("busyUntil")!=0 for v in intents.values()):
            continue
        if job.status=="failed" and sorted(map(int,saved))!=marker.get("completedRoles"):
            continue
        # A terminal closure attestation already proves idle/resolved.
        # Complete 13 verified roles without re-rendering; otherwise release
        # to the shared queue using the same pack and bounded claim budget.
        previous=job.claimed_by
        job.lease_expires_at=None
        job.completed_at=now if len(saved)==13 else None
        job.last_error_code=None
        job.status="completed" if len(saved)==13 else "retry"
        if job.status=="retry":
            job.claimed_by=None
            job.next_attempt_at=now
        wd.set_data(job,leaseHash=None,activeClaimRequest=None,providerCooldown=False,
            progress="complete" if job.status=="completed" else "pool_requeued",
            poolAutoRecovery={"at":now.isoformat(),"epoch":d.get("epoch"),"reason":reason,
                              "previousWorker":previous,"completedRoles":sorted(map(int,saved))})
        out["requeued"].append({"jobId":job.id,"listingId":job.entity_id,"previousWorker":previous,
                               "completedRoles":sorted(map(int,saved)),"status":job.status,"reason":reason})
    db.flush()
    return out


def run_configured():
    if not wd.pool_enabled():
        return None
    import os
    tenant=os.getenv("CAM_MUSE_TENANT_ID","")
    if not tenant:
        return None
    with SessionLocal() as db:
        result=sweep(db,tenant)
        db.commit()
    for item in result["requeued"]:
        LOGGER.info("Muse image pool recovery listing=%s prior_worker=%s roles=%s status=%s reason=%s",
                    item["listingId"],item["previousWorker"],len(item["completedRoles"]),item["status"],item["reason"])
    return result
