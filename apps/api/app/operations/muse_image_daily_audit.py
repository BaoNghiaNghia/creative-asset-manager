"""Bounded daily Picked audit and safe resume of partial worker-driven packs.

No render, gallery write, lease revocation, source promotion, or video mutation.
"""
import argparse
from collections import Counter
import json

from fastapi import HTTPException
from sqlalchemy import select
from app.core.database import SessionLocal
from app.modules.etsy_spy.model import EtsySpyPicked as Picked, EtsySpyListingImage as Gallery
from app.modules.image_orchestrator import worker_driven as wd, candidate_discovery as cd
from app.modules.image_orchestrator.identity import ImageIdentity

RETRY_ERRORS={"worker_retry","worker_stall","worker_upload_retry"}
MAX_REQUEUE=20


def audit(db,tenant,*,apply=False):
    """Report all Picked rows; requeue only closed, reconciled, partial WD jobs."""
    roster=wd.read_roster()
    if not roster or roster["tenantId"]!=tenant:
        raise ValueError("image audit tenant unavailable")
    workers=list(roster["workers"])
    running=bool(workers and wd.claim_enabled(db,ImageIdentity(tenant,workers[0],"muse")))
    keys=list(db.scalars(select(Picked.listing_key).where(Picked.tenant_id==tenant).order_by(Picked.listing_key)))
    from app.modules.etsy_spy.picked_fleet import active_image
    gallery={}
    for listing,slot in db.execute(select(Gallery.listing_key,Gallery.slot).where(
            Gallery.tenant_id==tenant,Gallery.garment_code=="C1717",active_image(tenant))):
        if type(slot) is int and slot in wd.ROLE_IDS:
            gallery.setdefault(listing,set()).add(slot)
    out={"tenantId":tenant,"picked":len(keys),"slotCoverage":dict(Counter(
        len(gallery.get(k,set())) for k in keys)),"candidateReasons":{},"workerDrivenStatus":{},
        "partialRetryCandidates":[],"requeued":[],"stalled":[],"running":running}
    for key in keys:
        item=cd.inspect_worker_listing(db,tenant,key)
        reason=item["reason"]
        out["candidateReasons"][reason]=out["candidateReasons"].get(reason,0)+1
    jobs=list(db.scalars(wd.jobs(tenant).order_by(wd.Job.created_at)))
    out["workerDrivenStatus"]=dict(Counter(j.status for j in jobs))
    for job in jobs:
        d=job.payload_json
        if wd.progress_watchdog(job)["stalled"]:
            out["stalled"].append({"listingId":job.entity_id,"workerId":job.claimed_by,
                "jobId":job.id,**wd.progress_watchdog(job)})
    # Do not hold the tenant lock across the full read-only inventory scan.
    if apply:
        wd.lock_tenant(db,tenant)
        running=bool(workers and wd.claim_enabled(db,ImageIdentity(tenant,workers[0],"muse"),lock=True))
        out["running"]=running
    jobs=list(db.scalars(wd.jobs(tenant).where(wd.Job.status=="failed")
             .order_by(wd.Job.created_at).with_for_update().execution_options(populate_existing=True))) if apply else [j for j in jobs if j.status=="failed"]
    for job in jobs:
        d=job.payload_json
        if (job.status!="failed" or job.cancellation_requested
                or job.lease_expires_at is not None or d.get("leaseHash") is not None
                or job.last_error_code not in RETRY_ERRORS or not 0<job.attempt_count<wd.MAX_CLAIMS
                or d.get("dailyAuditRecovery") is not None or job.entity_id not in keys
                or d.get("providerCooldown") is True):
            continue
        try:
            wd.source(db,job)
            saved,retired,tombstones=wd.receipt_state(db,job)
        except HTTPException as exc:
            if exc.status_code not in (404,409):raise
            continue
        intents=d.get("intents",{})
        if not (0<len(saved)<13 and not retired and not tombstones
                and set(intents)==set(saved) and all(v.get("busyUntil")==0 for v in intents.values())):
            continue
        candidate={"listingId":job.entity_id,"jobId":job.id,
                   "completedRoles":sorted(map(int,saved)),
                   "missingRoles":sorted(wd.ROLE_IDS-set(map(int,saved)))}
        out["partialRetryCandidates"].append(candidate)
        if not apply or not running or len(out["requeued"])>=MAX_REQUEUE:
            continue
        now=wd.utc()
        wd.set_data(job,dailyAuditRecovery={"at":now.isoformat(),"priorError":job.last_error_code,
            "priorCompletedAt":wd.aware(job.completed_at).isoformat() if job.completed_at else None,
            "epoch":d.get("epoch"),"savedRoles":candidate["completedRoles"]},
            progress="daily_audit_retry",leaseHash=None,activeClaimRequest=None,providerCooldown=False)
        job.status="retry";job.claimed_by=None;job.next_attempt_at=now
        job.completed_at=None;job.last_error_code=None
        out["requeued"].append(candidate)
    db.flush()
    return out


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--apply",action="store_true")
    args=parser.parse_args()
    roster=wd.read_roster()
    if roster is None:
        raise RuntimeError("image worker registry missing")
    with SessionLocal() as db:
        result=audit(db,roster["tenantId"],apply=args.apply)
        if args.apply:db.commit()
        else:db.rollback()
    print(json.dumps(result,sort_keys=True),flush=True)


if __name__=="__main__":
    main()
