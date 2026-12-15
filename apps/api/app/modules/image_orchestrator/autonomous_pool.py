"""Small bounded CAM-side recovery sweep, no rendering or speculative release.

Only proven-unused grants and reconciled terminal failures are released
automatically. Long-expired used grants with an independently consistent
receipt ledger are isolated, never transferred, until their owner reconciles.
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


UNUSED_INITIAL = ("unused_grant_expired", "unused_grant_stalled")
UNUSED_CHAIN = ("unused_recovered_grant_expired", "unused_recovered_grant_stalled")


def unused_after_reconciled_failure(job, now):
    """Continue a CAM-written unused-grant chain; never infer idle from expiry.

    A prior server recovery marker is durable evidence of the preceding fenced
    grant. Its owner can differ from the current owner after pool handoff.
    The original anchor remains immutable throughout the bounded chain.
    """
    d=job.payload_json
    epoch=d.get("epoch")
    recovery=d.get("poolAutoRecovery")
    if not (type(epoch) is int and epoch>1 and job.attempt_count==epoch
            and isinstance(recovery,dict) and not d.get("providerHold")
            and isinstance(job.claimed_by,str) and wd.WORKER.fullmatch(job.claimed_by)
            and job.claimed_by==d.get("lastOwner")
            and type(recovery.get("epoch")) is int and 0<recovery["epoch"]<epoch
            and isinstance(recovery.get("previousWorker"),str)
            and wd.WORKER.fullmatch(recovery["previousWorker"])
            and recovery.get("completedRoles")==[]):
        return False
    recovered=wd.parse_stamp(recovery.get("at"))
    claimed=wd.aware(job.claimed_at)
    if not (recovered and claimed and recovered<=claimed<=now):
        return False
    if recovery.get("reason")=="worker_reconciled_failure":
        closure=d.get("poolClosedReconciled")
        if not (isinstance(closure,dict) and closure.get("epoch")==recovery["epoch"]
                and closure.get("workerId")==recovery["previousWorker"]
                and closure.get("completedRoles")==[]):
            return False
        closed=wd.parse_stamp(closure.get("at"))
        if not (closed and closed<=recovered):
            return False
    elif recovery.get("reason") not in UNUSED_INITIAL or recovery["epoch"]!=1:
        return False
    unused=d.get("poolUnusedRecovery")
    if unused is None:
        return recovery["epoch"]==epoch-1
    if not isinstance(unused,dict):
        return False
    stamp=wd.parse_stamp(unused.get("at"))
    return bool(unused.get("epoch")==epoch-1 and recovery["epoch"]<epoch-1
        and unused.get("reason") in UNUSED_CHAIN
        and isinstance(unused.get("previousWorker"),str)
        and wd.WORKER.fullmatch(unused["previousWorker"])
        and unused.get("completedRoles")==[]
        and stamp and recovered<=stamp<=claimed)


def finalize_isolated_complete(db,job,now):
    """Finalize durable media only; do not attest the local renderer is idle."""
    d=job.payload_json
    mark=d.get("poolStaleReservation")
    if not (job.status=="failed" and job.last_error_code=="image_reconciliation_required"
            and job.lease_expires_at is None and d.get("leaseHash") is None
            and not job.cancellation_requested and not d.get("providerHold")
            and d.get("providerCooldown") is not True
            and isinstance(mark,dict) and mark.get("workerId")==job.claimed_by==d.get("lastOwner")
            and mark.get("epoch")==d.get("epoch") and mark.get("completedRoles")==list(range(1,14))
            and isinstance(job.claimed_by,str) and wd.WORKER.fullmatch(job.claimed_by)):
        return False
    try:
        wd.source(db,job)
        saved,retired,tombstones=wd.receipt_state(db,job)
    except HTTPException as exc:
        if exc.status_code not in (404,409):raise
        return False
    intents=d.get("intents",{})
    if (retired or tombstones or set(map(int,saved))!=wd.ROLE_IDS
            or set(intents)!=set(saved)
            or any(v.get("busyUntil")!=0 or v.get("imageSha256")!=saved[k].get("imageSha256")
                   for k,v in intents.items())):
        return False
    job.status="completed";job.completed_at=now;job.last_error_code=None
    wd.set_data(job,progress="complete",activeClaimRequest=None,
        camReceiptCompletion={"at":now.isoformat(),"epoch":d.get("epoch"),
            "workerId":job.claimed_by,"completedRoles":list(range(1,14)),
            "localReconciliationPending":True})
    return True


def sweep(db, tenant, now=None):
    now=now or wd.utc()
    out={"requeued":[],"parked":[],"skipped":False}
    if not wd.pool_enabled():
        return {**out,"skipped":True}
    roster=wd.read_roster()
    if not roster or roster["tenantId"]!=tenant or not roster["enabled"]:
        return {**out,"skipped":True}
    wd.lock_tenant(db,tenant)
    if not wd.claim_enabled(db,ImageIdentity(tenant,next(iter(roster["workers"])),"muse"),lock=True):
        return {**out,"skipped":True}
    Job=wd.Job
    # Bound scans of unused grants, long-expired used grants and positively
    # reconciled terminal failures.
    rows=list(db.scalars(wd.jobs(tenant).where(
        Job.cancellation_requested.is_(False),
        or_(
            (Job.status=="processing") &
            (Job.claimed_at<=now-timedelta(seconds=wd.PROGRESS_TIMEOUT_SECONDS)) &
            (Job.payload_json["leaseUseObserved"].as_boolean().is_(False)) &
            or_(Job.attempt_count==1,
                Job.payload_json["poolAutoRecovery"]["reason"].as_string().in_(
                    ("worker_reconciled_failure",)+UNUSED_INITIAL)),
            (Job.status=="processing") &
            (Job.lease_expires_at<=now) &
            (Job.payload_json["leaseUseObserved"].as_boolean().is_(False)) &
            or_(Job.attempt_count==1,
                Job.payload_json["poolAutoRecovery"]["reason"].as_string().in_(
                    ("worker_reconciled_failure",)+UNUSED_INITIAL)),
            (Job.status=="failed") &
            (Job.last_error_code=="image_reconciliation_required") &
            (Job.lease_expires_at.is_(None)) &
            (Job.payload_json["receipts"]["13"]["storageVerified"].as_boolean().is_(True)),
            (Job.status=="processing") &
            (Job.lease_expires_at<=now-timedelta(seconds=wd.POOL_EXPIRED_ISOLATION_SECONDS)) &
            or_(
                Job.payload_json["leaseUseObserved"].as_boolean().is_(True),
                (Job.payload_json["leaseUseObserved"].as_boolean().is_(False)) &
                (Job.attempt_count>1) &
                or_(*(Job.payload_json["receipts"][str(role)]["storageVerified"].as_boolean().is_(True)
                      for role in wd.ROLE_IDS))
            ),
            (Job.status=="retry") & (Job.attempt_count>=wd.MAX_CLAIMS) &
            (Job.lease_expires_at.is_(None)) & (Job.next_attempt_at<=now) &
            (Job.payload_json["progress"].as_string()=="deferred") &
            (Job.payload_json["leaseUseObserved"].as_boolean().is_(False)),
            (Job.status=="failed") & (Job.attempt_count<wd.MAX_CLAIMS) & (Job.lease_expires_at.is_(None)) &
            (Job.completed_at<=now-timedelta(seconds=wd.POOL_RECOVERY_GRACE_SECONDS)) &
            (Job.payload_json["poolClosedReconciled"]["at"].as_string().is_not(None)) &
            or_(Job.payload_json["poolAutoRecovery"]["at"].as_string().is_(None),
                Job.payload_json["poolAutoRecovery"]["epoch"].as_integer()<Job.attempt_count)
        )).order_by(Job.created_at,Job.id).limit(MAX_RECOVERIES)
        .with_for_update().execution_options(populate_existing=True)))
    for job in rows:
        d=job.payload_json
        if d.get("protocol")!=wd.PROTOCOL or d.get("providerCooldown") is True or d.get("providerHold"):
            continue
        if job.status=="failed" and job.last_error_code=="image_reconciliation_required":
            if finalize_isolated_complete(db,job,now):
                out["requeued"].append({"jobId":job.id,"listingId":job.entity_id,
                    "previousWorker":job.claimed_by,"completedRoles":list(range(1,14)),
                    "status":"completed","reason":"cam_verified_receipt_completion"})
            continue
        # Legacy final deferral could remain owned forever despite having
        # no lease. Fence it without granting extra attempts or assuming
        # local closure. Keep all receipt and reconciliation evidence.
        if (job.status=="retry" and job.attempt_count>=wd.MAX_CLAIMS
                and job.attempt_count==d.get("epoch") and job.lease_expires_at is None
                and d.get("leaseHash") is None and d.get("progress")=="deferred"
                and d.get("leaseUseObserved") is False and d.get("lastHeartbeatAt") is None
                and d.get("progressSeq")==0 and job.claimed_by==d.get("lastOwner")
                and isinstance(job.claimed_by,str) and wd.WORKER.fullmatch(job.claimed_by)
                and job.last_error_code in wd.POOL_TRANSIENT_ERRORS
                and not d.get("poolStaleReservation") and wd.aware(job.next_attempt_at)<=now):
            try:
                wd.source(db,job)
                saved,retired,tombstones=wd.receipt_state(db,job)
            except HTTPException as exc:
                if exc.status_code not in (404,409):raise
                continue
            intents=d.get("intents",{})
            if (retired or tombstones or set(intents)!=set(saved)
                    or any(v.get("busyUntil")!=0 for v in intents.values())):
                continue
            record={"at":now.isoformat(),"epoch":d.get("epoch"),"workerId":job.claimed_by,
                    "leaseExpiresAt":None,"completedRoles":sorted(map(int,saved)),
                    "rendererIdleVerified":False,"outboxResolvedByWorker":False,
                    "reason":"exhausted_closed_unused_partial_grant_isolated"}
            job.status="failed";job.completed_at=now
            job.last_error_code="image_reconciliation_required"
            wd.set_data(job,leaseHash=None,activeClaimRequest=None,
                        progress="awaiting_reconciliation",poolStaleReservation=record)
            out["parked"].append({"jobId":job.id,"listingId":job.entity_id,"previousWorker":job.claimed_by,
                "completedRoles":record["completedRoles"],"status":job.status,"reason":record["reason"]})
            continue
        unused_partial = (d.get("leaseUseObserved") is False
            and job.attempt_count>1 and job.attempt_count==d.get("epoch")
            and d.get("lastHeartbeatAt") is None and d.get("progressSeq")==0
            and d.get("progress")=="claimed" and bool(d.get("receipts")))
        if job.status=="processing" and (d.get("leaseUseObserved") is True or unused_partial):
            # Neither a used grant nor a later unused partial grant proves
            # prior local renderer/outbox closure. Isolate without transfer.
            expiry=wd.aware(job.lease_expires_at)
            last=wd.parse_stamp(d.get("lastHeartbeatAt"))
            if not (expiry and expiry<=now-timedelta(seconds=wd.POOL_EXPIRED_ISOLATION_SECONDS)
                    and (unused_partial or (last and last<=expiry))
                    and job.claimed_by==d.get("lastOwner")
                    and not d.get("poolStaleReservation")):
                continue
            if unused_partial:
                try:
                    wd.source(db,job)
                except HTTPException as exc:
                    if exc.status_code not in (404,409):raise
                    continue
            try:
                saved,retired,tombstones=wd.receipt_state(db,job)
            except HTTPException as exc:
                if exc.status_code not in (404,409):raise
                continue
            intents=d.get("intents",{})
            if retired or tombstones or set(intents)!=set(saved) or any(v.get("busyUntil")!=0 for v in intents.values()):
                continue
            record={"at":now.isoformat(),"epoch":d.get("epoch"),"workerId":job.claimed_by,
                    "leaseExpiresAt":expiry.isoformat(),"completedRoles":sorted(map(int,saved)),
                    "rendererIdleVerified":False,"outboxResolvedByWorker":False,
                    "reason":("expired_unused_partial_grant_isolated" if unused_partial
                              else "expired_used_grant_isolated")}
            if unused_partial and not saved:
                continue
            job.status="failed";job.lease_expires_at=None;job.completed_at=now
            job.last_error_code="image_reconciliation_required"
            wd.set_data(job,leaseHash=None,activeClaimRequest=None,
                        progress="awaiting_reconciliation",poolStaleReservation=record)
            out["parked"].append({"jobId":job.id,"listingId":job.entity_id,"previousWorker":job.claimed_by,
                                 "completedRoles":record["completedRoles"],"status":job.status,
                                 "reason":record["reason"]})
            continue
        if job.status=="processing":
            if not (d.get("leaseUseObserved") is False
                    and d.get("lastHeartbeatAt") is None and d.get("progressSeq")==0
                    and d.get("progress")=="claimed" and not d.get("receipts") and not d.get("intents")
                    and wd.aware(job.lease_expires_at) is not None
                    and wd.aware(job.claimed_at) is not None):
                continue
            expired=wd.aware(job.lease_expires_at)<=now
            last=wd.parse_stamp(d.get("lastProgressAt"))
            stalled=bool(last and wd.aware(job.claimed_at)<=last<=now-timedelta(
                seconds=wd.PROGRESS_TIMEOUT_SECONDS))
            if not (expired or stalled):
                continue
            if job.attempt_count==1 and d.get("epoch")==1:
                reason="unused_grant_expired" if expired else "unused_grant_stalled"
            elif unused_after_reconciled_failure(job,now):
                reason="unused_recovered_grant_expired" if expired else "unused_recovered_grant_stalled"
            else:
                continue
        else:
            marker=d.get("poolClosedReconciled") or {}
            prior=d.get("poolAutoRecovery")
            epoch=d.get("epoch")
            if not (job.last_error_code in wd.POOL_TRANSIENT_ERRORS and d.get("leaseHash") is None
                    and job.claimed_by==d.get("lastOwner")
                    and marker.get("workerId")==job.claimed_by and marker.get("epoch")==epoch
                    and type(epoch) is int and epoch==job.attempt_count
                    and d.get("dailyAuditRecovery") is None
                    and not d.get("poolStaleReservation")
                    and not (d.get("camReceiptCompletion") or {}).get("localReconciliationPending")):
                continue
            if prior is not None:
                # Never requeue the same closure twice. Only a genuinely
                # later authenticated renderer/outbox closure may continue
                # within the existing remaining claim budget.
                stamp=wd.parse_stamp(marker.get("at"))
                claimed=wd.aware(job.claimed_at)
                ended=wd.aware(job.completed_at)
                prev_epoch=prior.get("epoch") if isinstance(prior,dict) else None
                if not (type(prev_epoch) is int and 0<prev_epoch<epoch
                        and claimed and stamp and ended and claimed<=stamp<=ended<=now):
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
        exhausted=job.attempt_count>=wd.MAX_CLAIMS and len(saved)!=13
        job.completed_at=now if len(saved)==13 or exhausted else None
        job.last_error_code="image_job_attempt_limit" if exhausted else None
        job.status="completed" if len(saved)==13 else ("failed" if exhausted else "retry")
        if job.status=="retry":
            job.claimed_by=None
            job.next_attempt_at=now
        record={"at":now.isoformat(),"epoch":d.get("epoch"),"reason":reason,
                "previousWorker":previous,"completedRoles":sorted(map(int,saved))}
        # Preserve the prior closure and first recovery; track the latest
        # provably unused later grant without resetting the attempt budget.
        marker="poolUnusedRecovery" if reason in UNUSED_CHAIN else "poolAutoRecovery"
        history={}
        if reason=="worker_reconciled_failure" and d.get("poolAutoRecovery"):
            entries=list(d.get("poolAutoRecoveryHistory",[]))
            entries.append({"recovery":d["poolAutoRecovery"],
                            "unused":d.get("poolUnusedRecovery")})
            history={"poolAutoRecoveryHistory":entries[-wd.MAX_CLAIMS:],
                     "poolUnusedRecovery":None}
        wd.set_data(job,leaseHash=None,activeClaimRequest=None,providerCooldown=False,
            progress="complete" if job.status=="completed" else ("quarantined" if exhausted else "pool_requeued"),
            **history, **{marker:record})
        out["requeued"].append({"jobId":job.id,"listingId":job.entity_id,"previousWorker":previous,
                               "completedRoles":sorted(map(int,saved)),"status":job.status,"reason":reason})
    db.flush()
    return out


AUTO_READY_TARGET = 20
AUTO_SCAN_LIMIT = 500
AUTO_PARTIAL_GRACE = timedelta(minutes=15)
AUTO_EMPTY_GRACE = timedelta(hours=1)


def verified_terminal_candidate(db,job,now,*,handoff=False):
    """Authorize one bounded repair using only current-epoch closure evidence."""
    from . import full_refresh as fr, slot_rerun as sr
    from app.modules.etsy_spy.sms_listing_idea_lifecycle import render_blocked
    from sqlalchemy import select
    d=job.payload_json or {}
    owner=job.claimed_by
    epoch=d.get("epoch")
    closed_at=wd.aware(job.completed_at)
    claimed_at=wd.aware(job.claimed_at)
    limit=wd.MAX_CLAIMS+1 if handoff and wd.auto_missing_limit(job) else wd.MAX_CLAIMS
    if not (job.status=="failed" and job.attempt_count==epoch==limit
            and job.max_attempts==limit and not d.get("pickedFleetV2")
            and d.get("protocol")==wd.PROTOCOL
            and isinstance(owner,str) and wd.WORKER.fullmatch(owner)
            and owner==d.get("lastOwner")
            and closed_at and claimed_at and claimed_at<=closed_at<=now
            and job.last_error_code in (wd.POOL_TRANSIENT_ERRORS|{"image_job_attempt_limit"})
            and not job.cancellation_requested and job.lease_expires_at is None
            and d.get("leaseHash") is None and not d.get("providerHold")
            and d.get("providerCooldown") is not True
            and (not d.get(wd.AUTO_MISSING_KEY) or limit>wd.MAX_CLAIMS) and not d.get("finalInfographicRepair")
            and not d.get(fr.KEY) and not d.get(fr.SUPERSEDED)
            and not d.get("poolStaleReservation")
            and not (d.get("camReceiptCompletion") or {}).get("localReconciliationPending")
            and db.get(wd.Picked,(job.tenant_id,job.entity_id)) is not None
            and not render_blocked(db,job.tenant_id,job.entity_id)):
        return None
    recorded=d.get("receipts",{})
    intents=d.get("intents",{})
    if not isinstance(recorded,dict) or not isinstance(intents,dict):
        return None
    if not set(recorded)<=set(map(str,wd.ROLE_IDS)) or set(intents)!=set(recorded):
        return None
    roles=sorted(map(int,recorded))
    if len(roles)>=13 or closed_at>now-(AUTO_PARTIAL_GRACE if roles else AUTO_EMPTY_GRACE):
        return None
    if any(not isinstance(v,dict) or not isinstance(recorded[k],dict)
           or v.get("busyUntil")!=0 or v.get("imageSha256")!=recorded[k].get("imageSha256")
           or recorded[k].get("storageVerified") is not True
           or not wd.p.valid_sha(recorded[k].get("imageSha256"))
           for k,v in intents.items()):
        return None
    release=d.get("poolRelease") or {}
    evidence=release.get("evidence") or {}
    stamp=wd.parse_stamp(release.get("at"))
    delay=evidence.get("retryAfterSeconds",0)
    cooldown=evidence.get("providerCooldownSeconds",0)
    if (release.get("workerId")==owner and evidence.get("epoch")==epoch
            and evidence.get("completedRoles")==roles and not evidence.get("holdReason")
            and stamp and claimed_at<=stamp<=closed_at
            and type(delay) is int and 0<=delay<=86400
            and type(cooldown) is int and 0<=cooldown<=86400
            and now>=stamp+timedelta(seconds=max(delay,cooldown))):
        kind="release_reconciled"
    else:
        mark=d.get("poolClosedReconciled") or {}
        stamp=wd.parse_stamp(mark.get("at"))
        if not (mark.get("workerId")==owner and mark.get("epoch")==epoch
                and mark.get("completedRoles")==roles
                and stamp and claimed_at<=stamp<=closed_at):
            return None
        kind="complete_reconciled"
    # Preserve the exact pack and exclude another transport or rerun owner.
    Job=wd.Job
    if db.scalar(wd.jobs(job.tenant_id).with_only_columns(Job.id).where(
            Job.entity_id==job.entity_id,Job.id!=job.id).limit(1)) is not None:
        return None
    if db.scalar(select(Job.id).where(Job.tenant_id==job.tenant_id,
            Job.entity_id==job.entity_id,Job.job_type==wd.LITE_TYPE).limit(1)) is not None:
        return None
    if db.scalar(sr.query(job.tenant_id).with_only_columns(Job.id).where(
            Job.entity_id==job.entity_id,Job.status.in_(sr.ACTIVE)).limit(1)) is not None:
        return None
    try:
        wd.source(db,job)
        saved,retired,tombstones=wd.receipt_state(db,job)
    except HTTPException as exc:
        if exc.status_code not in (404,409):raise
        return None
    if retired or tombstones or set(saved)!=set(recorded):
        return None
    return {"protocol":wd.AUTO_MISSING_RECOVERY,"priorEpoch":epoch,
            "previousWorker":owner,"priorError":job.last_error_code,
            "priorCompletedAt":closed_at.isoformat(),"closureKind":kind,
            "closureAt":stamp.isoformat(),"completedRoles":roles,
            "priorReceiptShas":{key:rec["imageSha256"] for key,rec in saved.items()},
            "at":now.isoformat(),"additionalClaims":1}


def refill_missing(db,tenant,now=None,*,apply=True):
    """Use the existing pool watchdog; no independent queue or scheduler."""
    now=now or wd.utc()
    out={"ready":0,"eligible":0,"eligiblePartial":0,"eligibleEmpty":0,
         "requeued":[],"skipped":False}
    if not wd.pool_enabled() or not wd.auto_missing_enabled():
        return {**out,"skipped":True}
    roster=wd.read_roster()
    if not roster or roster["tenantId"]!=tenant or not roster["enabled"] or not roster["workers"]:
        return {**out,"skipped":True}
    if apply:wd.lock_tenant(db,tenant)
    if not wd.claim_enabled(db,ImageIdentity(tenant,next(iter(roster["workers"])),"muse"),lock=apply):
        return {**out,"skipped":True}
    from sqlalchemy import func, exists
    from app.modules.etsy_spy.sms_listing_idea_lifecycle import render_allowed
    Job=wd.Job
    ready=wd.jobs(tenant).with_only_columns(func.count()).where(
        Job.status=="retry",Job.claimed_by.is_(None),Job.cancellation_requested.is_(False),
        Job.payload_json["pickedFleetV2"]["plan"].as_string().is_(None),
        Job.lease_expires_at.is_(None),Job.next_attempt_at<=now,
        render_allowed(tenant,Job.entity_id),
        exists(wd.select(wd.Picked.listing_key).where(
            wd.Picked.tenant_id==tenant,wd.Picked.listing_key==Job.entity_id)),
        Job.attempt_count==wd.MAX_CLAIMS,Job.max_attempts==wd.MAX_CLAIMS+1,
        Job.payload_json[wd.AUTO_MISSING_KEY]["protocol"].as_string()==wd.AUTO_MISSING_RECOVERY)
    out["ready"]=int(db.scalar(ready) or 0)
    capacity=max(0,AUTO_READY_TARGET-out["ready"])
    if apply and not capacity:return out
    query=wd.jobs(tenant).where(Job.status=="failed",
        Job.attempt_count==wd.MAX_CLAIMS,Job.max_attempts==wd.MAX_CLAIMS,
        Job.cancellation_requested.is_(False),Job.lease_expires_at.is_(None),
        Job.completed_at<=now-AUTO_PARTIAL_GRACE,
        Job.last_error_code.in_(tuple(wd.POOL_TRANSIENT_ERRORS|{"image_job_attempt_limit"})))
    query=query.order_by(Job.completed_at,Job.id).limit(AUTO_SCAN_LIMIT)
    if apply:query=query.with_for_update().execution_options(populate_existing=True)
    rows=list(db.scalars(query))
    rows.sort(key=lambda j:(-len(j.payload_json.get("receipts",{})),wd.aware(j.completed_at),j.id))
    for job in rows:
        marker=verified_terminal_candidate(db,job,now)
        if marker is None:continue
        roles=marker["completedRoles"]
        out["eligible"]+=1
        out["eligiblePartial" if roles else "eligibleEmpty"]+=1
        if not apply:continue
        wd.set_data(job,**{wd.AUTO_MISSING_KEY:marker},activeClaimRequest=None,
                    leaseHash=None,providerCooldown=False,progress="auto_missing_recovery_queued")
        job.max_attempts=wd.MAX_CLAIMS+1
        job.status="retry";job.claimed_by=None;job.next_attempt_at=now
        job.completed_at=None;job.last_error_code=None
        out["requeued"].append({"jobId":job.id,"listingId":job.entity_id,
            "previousWorker":marker["previousWorker"],"completedRoles":roles,
            "status":"retry","reason":wd.AUTO_MISSING_RECOVERY})
        if len(out["requeued"])>=capacity:break
    if apply:db.flush()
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
        if not result.get("skipped"):
            refill=refill_missing(db,tenant)
            result["requeued"].extend(refill["requeued"])
            result["autoMissingReady"]=refill["ready"]+len(refill["requeued"])
        db.commit()
    for item in result["requeued"]+result["parked"]:
        LOGGER.info("Muse image pool recovery listing=%s prior_worker=%s roles=%s status=%s reason=%s",
                    item["listingId"],item["previousWorker"],len(item["completedRoles"]),item["status"],item["reason"])
    return result