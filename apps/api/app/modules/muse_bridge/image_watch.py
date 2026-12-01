"""Read-only image progress incidents for the existing Muse watchdog.

Heartbeat and lease renewal alone are not progress. Never revoke a lease,
start rendering, change QA results, or read credentials in this observer.
"""
from collections import Counter
from datetime import datetime, timezone, timedelta
import re

from sqlalchemy import exists, func, select
from app.modules.processing.model import ProcessingJobModel as Job
from app.modules.etsy_spy.model import EtsySpyPicked as Picked
from app.modules.etsy_spy.extraction import EXTRACTION_JOB_TYPE

WD_TYPE = "cam_muse_image_worker_driven"
WARN_SECONDS = 900
CRITICAL_SECONDS = 1800
QUEUE_GRACE_SECONDS = 1800


def stamp(value):
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except (ValueError, TypeError):
            return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value
    return None


def latest(*values):
    return max((d for v in values if (d := stamp(v)) is not None), default=None)


def age(now, value):
    d = stamp(value)
    return max(0, int((now-d).total_seconds())) if d is not None else None


def safe_id(value):
    return value if isinstance(value,str) and re.fullmatch(r"[a-z0-9-]{1,48}",value) else "unknown"


def incident(key,severity,message):
    return {"id":key,"severity":severity,"message":message}


def active_job_incident(job,now):
    if job.status!="processing" or job.cancellation_requested:
        return None
    d=job.payload_json if isinstance(job.payload_json,dict) else {}
    receipts=d.get("receipts") if isinstance(d.get("receipts"),dict) else {}
    verified=[v for v in receipts.values() if isinstance(v,dict) and v.get("storageVerified") is True]
    is_wd=job.job_type==WD_TYPE
    if is_wd:
        last_receipt=latest(job.claimed_at,*(r.get("savedAt") for r in verified))
        no_receipt=age(now,last_receipt)
        progress=age(now,latest(last_receipt,d.get("lastProgressAt")))
        worker=safe_id(job.claimed_by)
        label=f"{worker} listing {safe_id(job.entity_id)} ({len(verified)}/13 verified)"
        prefix="image-muse:"
        if no_receipt is not None and no_receipt>=CRITICAL_SECONDS:
            return incident(prefix+safe_id(job.id),"error",
                f"{label}: no new verified receipt for {no_receipt//60} min. Reconcile renderer/outbox before retry.")
    else:
        progress=age(now,job.claimed_at)
        label=f"Image Extension listing {safe_id(job.entity_id)}"
        prefix="image-extract:"
    if progress is None:
        return incident(prefix+safe_id(job.id),"error",label+": processing without a progress timestamp.")
    warn_seconds=600 if not is_wd else WARN_SECONDS
    if progress>=warn_seconds:
        return incident(prefix+safe_id(job.id),
            "error" if progress>=CRITICAL_SECONDS else "warning",
            f"{label}: no observed progress for {progress//60} min; heartbeat is not completion. Check safe recovery.")
    expiry=stamp(job.lease_expires_at)
    if expiry is None or expiry<=now:
        return incident(prefix+safe_id(job.id),"warning",label+": lease missing or expired; reconcile before retry.")
    return None


def collect(db,tenant,now=None):
    """Bounded, tenant-scoped read. Candidate scan only when WD is idle."""
    now=now or datetime.now(timezone.utc)
    from app.modules.image_orchestrator import worker_driven as wd, candidate_discovery as cd
    from app.modules.image_orchestrator.model import ImageFlowControl

    active=list(db.scalars(select(Job).where(Job.tenant_id==tenant,
        Job.job_type.in_((WD_TYPE,EXTRACTION_JOB_TYPE)),Job.status=="processing",
        Job.cancellation_requested.is_(False)).order_by(Job.claimed_at,Job.id).limit(100)))
    alerts=[a for j in active if (a:=active_job_incident(j,now)) is not None]
    extract_active=sum(j.job_type==EXTRACTION_JOB_TYPE for j in active)
    wd_active=sum(j.job_type==WD_TYPE for j in active)
    picked=exists(select(Picked.listing_key).where(Picked.tenant_id==tenant,
        Picked.listing_key==Job.entity_id))
    base=(Job.tenant_id==tenant,Job.job_type==EXTRACTION_JOB_TYPE,
          Job.entity_type=="etsy_listing",Job.cancellation_requested.is_(False),picked)
    due,oldest=db.execute(select(func.count(Job.id),func.min(Job.next_attempt_at)).where(
        *base,Job.status.in_(("pending","retry")),Job.next_attempt_at<=now,
        Job.attempt_count<Job.max_attempts)).one()
    last_extract=db.scalar(select(func.max(Job.completed_at)).where(*base,Job.status=="completed"))
    if due and (age(now,oldest) or 0)>=QUEUE_GRACE_SECONDS and (
            last_extract is None or (age(now,last_extract) or 0)>=QUEUE_GRACE_SECONDS):
        alerts.append(incident("image-extract:queue","warning",
            f"{due} ready Picked extraction jobs waiting; no completed Picked extraction in 30 min. Check Image Extension."))

    wd_base=(Job.tenant_id==tenant,Job.job_type==WD_TYPE,Job.cancellation_requested.is_(False))
    running=bool(wd.enabled(tenant) and db.scalar(select(ImageFlowControl.running).where(
        ImageFlowControl.tenant_id==tenant)))
    retries,retry_oldest=db.execute(select(func.count(Job.id),func.min(Job.next_attempt_at)).where(
        *wd_base,Job.status.in_(("pending","retry")),Job.claimed_by.is_(None),
        Job.next_attempt_at<=now,Job.attempt_count<wd.MAX_CLAIMS)).one()
    last_done=db.scalar(select(func.max(Job.completed_at)).where(*wd_base,Job.status=="completed"))
    last_claim=db.scalar(select(func.max(Job.claimed_at)).where(*wd_base))
    reasons=Counter()
    ready=0
    if running and not wd_active:
        if retries and (age(now,retry_oldest) or 0)>=WARN_SECONDS:
            alerts.append(incident("image-muse:ready-queue","warning",
                f"{retries} due image retries without an active worker claim for 15 min. Check policy, cooldown and runner."))
        elif not retries:
            keys=wd.candidate_keys(db,tenant,"")[:100]
            for key in keys:
                item=cd.inspect_worker_listing(db,tenant,key)
                reasons[item["reason"]]+=1
            ready=reasons.get("NEW_PACK_AWAITING_SOURCE_PLAN_AND_FENCE",0)
            if keys:
                oldest_pick=db.scalar(select(func.min(Picked.picked_at)).where(
                    Picked.tenant_id==tenant,Picked.listing_key.in_(keys)))
                idle_for=age(now,latest(oldest_pick,last_done,last_claim))
                if ready and idle_for is not None and idle_for>=WARN_SECONDS:
                    alerts.append(incident("image-muse:ready-queue","warning",
                        f"{ready} sampled Picked listings ready, but no image worker claim for {idle_for//60} min. Check runner/cooldown."))
                elif not ready and idle_for is not None and idle_for>=QUEUE_GRACE_SECONDS:
                    alerts.append(incident("image-muse:source-starved","warning",
                        f"Image workers idle; {len(keys)} sampled new Picked listings have no claimable source. Check Native Master and placement."))

    if running:
        closed=list(db.scalars(select(Job).where(*wd_base,Job.status.in_(("failed","completed")),
            Job.completed_at>=now-timedelta(hours=2)).order_by(Job.completed_at.desc()).limit(100)))
        failures=Counter()
        recovered=set()
        for job in closed:
            wid=safe_id(job.claimed_by)
            if wid=="unknown" or wid in recovered:
                continue
            if job.status=="completed":
                recovered.add(wid)
                continue
            d=job.payload_json if isinstance(job.payload_json,dict) else {}
            if not d.get("receipts") and job.last_error_code!="operation_cancelled":
                failures[wid]+=1
        for wid,count in failures.items():
            if count>=2:
                alerts.append(incident("image-qa:"+wid,"warning",
                    f"{wid}: {count} recent zero-receipt pack failures. Correct prompt/QA before consuming more attempts."))

    return {"policy":"CAM_IMAGE_PROGRESS_WATCH_V2","readOnly":True,
        "warnSeconds":WARN_SECONDS,"criticalSeconds":CRITICAL_SECONDS,
        "extensionActive":extract_active,"extractionReady":int(due),
        "workerDrivenActive":wd_active,"workerDrivenDue":int(retries),
        "workerDrivenRunning":running,"sampledFreshCandidates":sum(reasons.values()),
        "sampledReadyCandidates":ready,"candidateReasons":dict(reasons),"alerts":alerts}


def safe_collect(db,tenant,now=None):
    # A missing image table or a bad worker registry must not break Video alerts.
    try:
        with db.begin_nested():
            return collect(db,tenant,now)
    except Exception:
        return {"policy":"CAM_IMAGE_PROGRESS_WATCH_V2","readOnly":True,
                "status":"UNAVAILABLE","alerts":[incident("image-monitor:read-failed","warning",
                    "CAM image progress monitor could not read current state. Check server diagnostics.")]}
