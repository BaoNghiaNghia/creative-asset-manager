"""One exact operator-confirmed cancellation; default read-only. No gallery deletion."""
import argparse
import copy
import json
import os
from datetime import datetime
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from app.modules.image_orchestrator import worker_driven as wd
from app.modules.processing.model import ProcessingJobModel as Job

JOB = "e72ee453-7978-4ad4-b63e-7552ca491b81"
LISTING = "1858728807"
OWNER = "muse-image-02"
EPOCH = 2
EXPIRY = datetime.fromisoformat("2026-11-30T16:39:37+07:00")
ROLES = [2, 3, 4, 5, 6, 8]
OPERATION = "CAM_MUSE_IMAGE_DOC_HUDSON_CANCEL_20261130"


def repair(db, tenant, apply=False):
    if apply:
        wd.lock_tenant(db, tenant)
    q = wd.jobs(tenant).where(Job.id == JOB)
    if apply:
        q = q.with_for_update().execution_options(populate_existing=True)
    job = db.scalar(q)
    wd.check(job is not None, "repair_job_not_found", 404)
    d = job.payload_json
    wd.check(job.entity_id == LISTING and job.claimed_by == OWNER
             and d.get("protocol") == wd.PROTOCOL and d.get("epoch") == EPOCH,
             "repair_identity_changed")
    saved, retired, _ = wd.receipt_state(db, job)
    pending = set(d.get("intents", {})) - set(saved) - set(retired)
    expiry = wd.aware(job.lease_expires_at)
    now = wd.utc()
    busy = sorted(int(k) for k in pending
                  if d["intents"][k].get("busyUntil", 0) > int(now.timestamp()))
    before = dict(jobId=job.id, listingId=job.entity_id, workerId=job.claimed_by,
                  status=job.status, epoch=d["epoch"], attempts=job.attempt_count,
                  cancellationRequested=job.cancellation_requested,
                  leaseExpiresAt=expiry.isoformat() if expiry else None,
                  lastErrorCode=job.last_error_code,
                  completedRoles=sorted(map(int, saved)),
                  pendingUploads=sorted(map(int, pending)), busyUploads=busy)
    if job.status in {"failed", "completed"} and expiry is None:
        return dict(outcome="already_terminal", before=before)
    eligible = (job.status == "processing" and expiry is not None and expiry <= now
                and int(expiry.timestamp()) == int(EXPIRY.timestamp())
                and before["completedRoles"] == ROLES and not busy)
    if not apply:
        return dict(outcome="preflight", eligible=eligible, before=before)
    wd.check(eligible, "repair_evidence_changed_or_upload_busy")
    history = {key: copy.deepcopy(d.get(key)) for key in
               ("receipts", "intents", "deletedReceipts", "claimRequests")}
    job.cancellation_requested = True
    job.cancel_requested_at = job.cancel_requested_at or now
    job.cancel_requested_by = job.cancel_requested_by or OPERATION
    job.cancellation_reason = job.cancellation_reason or "Operator confirmed permanent cancellation."
    job.status = "failed"
    job.completed_at = now
    job.lease_expires_at = None
    job.last_error_code = "operation_cancelled"
    wd.set_data(job, leaseHash=None, activeClaimRequest=None, progress="quarantined",
                operatorCancellation=dict(operation=OPERATION, at=now.isoformat(),
                    previousLeaseExpiresAt=before["leaseExpiresAt"],
                    epoch=EPOCH, savedRoles=before["completedRoles"],
                    pendingUploadRoles=before["pendingUploads"]))
    db.flush()
    wd.check(all(job.payload_json.get(k) == v for k, v in history.items()),
             "repair_history_changed")
    wd.check(wd.receipt_state(db, job)[0] == saved, "repair_receipt_changed")
    return dict(outcome="cancelled", before=before,
                after=dict(status=job.status, cancellationRequested=True,
                           leaseExpiresAt=None, lastErrorCode=job.last_error_code,
                           completedRoles=before["completedRoles"],
                           pendingUploads=before["pendingUploads"], historyPreserved=True))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if os.environ.get("APP_ENV", "").lower() not in {"prod", "production"}:
        raise SystemExit("production environment required")
    tenant = os.environ.get("CAM_MUSE_TENANT_ID")
    url = os.environ.get("DATABASE_URL")
    if not tenant or not url:
        raise SystemExit("authorized application environment required")
    engine = create_engine(url, pool_pre_ping=True)
    try:
        if engine.dialect.name != "postgresql":
            raise SystemExit("PostgreSQL required")
        with Session(engine) as db:
            if args.apply:
                with db.begin():
                    result = repair(db, tenant, apply=True)
            else:
                result = repair(db, tenant)
            print(json.dumps(result, sort_keys=True))
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
