"""Immutable V6.1 runner QA submissions; not independent approval.

The worker provides the combined QA record, not proof that the PNG passed
review. Only the trusted CAM reviewer may create an ImageQAApproval.
"""
from __future__ import annotations

import json
from sqlalchemy import (BigInteger, CheckConstraint, ForeignKeyConstraint,
                        Integer, JSON, String, UniqueConstraint, select)
from sqlalchemy.orm import Mapped, mapped_column
from app.core.database import Base
from . import policy as p


class ImageQARecordSubmission(Base):
    __tablename__ = "cam_image_qa_record_submissions"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id","pack_id","role"],
            ["cam_image_roles.tenant_id","cam_image_roles.pack_id","cam_image_roles.role"],
            name="fk_cam_image_qa_record_role"),
        UniqueConstraint("tenant_id","pack_id","role","attempt_id",
            name="uq_cam_image_qa_record_attempt"),
        CheckConstraint("role BETWEEN 1 AND 13",name="ck_cam_image_qa_record_role"),
        CheckConstraint("epoch >= 1",name="ck_cam_image_qa_record_epoch"),
    )
    tenant_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    receipt_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    pack_id: Mapped[str] = mapped_column(String(64), nullable=False)
    role: Mapped[int] = mapped_column(Integer, nullable=False)
    attempt_id: Mapped[str] = mapped_column(String(128), nullable=False)
    epoch: Mapped[int] = mapped_column(Integer, nullable=False)
    worker_id: Mapped[str] = mapped_column(String(128), nullable=False)
    plan_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    batch_id: Mapped[str] = mapped_column(String(32), nullable=False)
    record_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    record: Mapped[dict] = mapped_column(JSON, nullable=False)
    received_at: Mapped[int] = mapped_column(BigInteger, nullable=False)


def record_hash(record, role):
    p.require(isinstance(record, dict) and record and type(record.get("role")) is int
              and record["role"] == role, "qa_record_role_mismatch")
    try:
        raw = json.dumps(record, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (ValueError,TypeError,RecursionError):
        raise p.Conflict("qa_record_invalid") from None
    p.require(len(raw.encode()) <= 65536,"qa_record_too_large")
    return p.digest(raw)


def require_submission(db, pack, role, attempt, epoch, receipt_id, sha, batch_id=None):
    row=db.scalar(select(ImageQARecordSubmission).where(
        ImageQARecordSubmission.tenant_id==pack.tenant_id,
        ImageQARecordSubmission.receipt_id==receipt_id).with_for_update())
    p.require(row is not None and row.pack_id==pack.pack_id and row.role==role
        and row.attempt_id==attempt and row.epoch==epoch and row.worker_id==pack.owner
        and row.plan_sha256==pack.plan_sha256 and row.record_sha256==sha
        and record_hash(row.record,role)==sha
        and (batch_id is None or row.batch_id==batch_id),"qa_record_not_received")
    return row


def receive(svc, sc, ts, *, role, epoch, token, attempt, batch_id, sha, record):
    """Call only within the existing fenced command transition."""
    from .adaptive_v61 import qa_reservation, require_upload_binding
    p.require(p.valid_sha(sha) and record_hash(record,role)==sha and
              "localRejection" not in record and "dispatchReconciliation" not in record,
              "qa_record_sha_mismatch")
    row,resource,_=svc._lock_existing(sc)
    def apply(pack,_):
        cmd=svc._command(sc);svc._fence(cmd,resource,epoch,ts)
        lease=p.authorized(pack,svc.worker,epoch,token,ts)
        p.require(cmd.image_granted and lease.adaptive_batches
                  and pack.roles[role].status in ("dispatch_uncertain","upload_pending"),
                  "qa_record_attempt_not_active")
        svc.db.refresh(row)
        p.require(svc.runtime.authorize_plan(svc.db,svc.identity,row),"image_plan_unverified")
        rid=qa_reservation(pack,role,attempt,row.plan_sha256)
        require_upload_binding(pack,lease,role=role,attempt=attempt,batch_id=batch_id,
            output_index=0,method="native_imagegen",qa_id=rid,qa_record_sha=sha,
            plan_sha=row.plan_sha256)
        old=svc.db.get(ImageQARecordSubmission,(svc.tenant,rid))
        if old is not None:
            require_submission(svc.db,row,role,attempt,epoch,rid,sha,batch_id)
        else:
            svc.db.add(ImageQARecordSubmission(tenant_id=svc.tenant,receipt_id=rid,
                pack_id=sc.pack_id,role=role,attempt_id=attempt,epoch=epoch,
                worker_id=svc.worker,plan_sha256=row.plan_sha256,batch_id=batch_id,
                record_sha256=sha,record=record,received_at=ts))
            svc.db.flush()
        return {"status":"qa_record_received","qaRecordSha256":sha}
    return svc._transition(sc,row,apply)


def storage_receipt_id(pack, row):
    """Stable identifier for a persisted, independently verified receipt.

    Caller must first verify the stored receipt with central_read_api._receipt.
    No storage receipt is issued from a QA record or HTTP upload ack alone.
    """
    p.require(row.status=="verified" and isinstance(row.receipt_state,dict)
              and row.receipt_state.get("storage_verified") is True
              and isinstance(row.attempt_id,str),"storage_receipt_unverified")
    return p.canonical_sha(["CAM_IMAGE_STORAGE_RECEIPT_V1",pack.tenant_id,
                            pack.pack_id,row.role,row.attempt_id,row.receipt_state])

def _rejection_lease(svc, row, pack, cmd, resource, epoch, token, ts):
    """Negative evidence only, not a late authorization to execute.

    An expired grant remains a binding to the original dispatch until
    routine recovery resolves it. An authenticated dedicated Muse worker
    may irrevocably decline its own candidate under the explicit CAM
    auto-admission opt-in. This exception is private to reject_local;
    all claim, heartbeat, start, review, upload and complete gates retain
    their ordinary unexpired lease requirement.
    """
    import hmac
    from . import auto_admission, live_runtime
    from app.modules.render_resources import service as res
    lease=pack.lease
    if lease is None or lease.expires_at>ts:
        svc._fence(cmd,resource,epoch,ts)
        return p.authorized(pack,svc.worker,epoch,token,ts)
    p.require(auto_admission.enabled(svc.tenant)
        and svc.identity.kind=="muse" and svc.worker==live_runtime.WORKER
        and resource.resource_id==live_runtime.RESOURCE
        and resource.integration_verified and not resource.shared_with_video
        and cmd.status=="claimed" and cmd.started and cmd.image_granted
        and cmd.claim_epoch==epoch==pack.epoch==lease.epoch
        and cmd.wave==lease.wave and cmd.resource_id==resource.resource_id
        and cmd.resource_epoch==resource.epoch
        and pack.owner==lease.owner==svc.worker
        and resource.expires_at is not None
        and resource.expires_at==lease.expires_at<=ts
        and bool(lease.adaptive_batches)
        and isinstance(token,str) and hmac.compare_digest(lease.image_hash,p.digest(token))
        and isinstance(row.approved_plan,dict)
        and p.canonical_sha(row.approved_plan)==row.plan_sha256,
        "late_rejection_fence_mismatch")
    res._owned(resource,"image",svc.worker,cmd.command_id,resource.epoch)
    # This still requires the approved runtime, not an arbitrary worker
    # assertion. No lease time/credential, role counter, or grant is changed.
    p.require(svc.runtime.authorize_plan(svc.db,svc.identity,row),
              "image_plan_unverified")
    return lease


def reject_local(svc,sc,ts,*,role,epoch,token,attempt,batch_id,candidate_sha,qa_sha,qa_record,reason):
    """Irrevocably discard a specific worker candidate, not an outage.

    The authenticated owner may decline to submit its own PNG. This is
    not independent visual QA or proof of renderer failure. Journal the
    exact negative QA record and candidate digest; allow another attempt
    only if the current start already consumed one and no upload/review
    has been prepared. Replays are immutable, with no attempt refund.
    """
    import math
    from .adaptive_v61 import qa_reservation,require_upload_binding
    from .model import ImageUploadIntent,ImageQAApproval
    p.require(p.valid_sha(candidate_sha) and p.valid_sha(qa_sha)
              and record_hash(qa_record,role)==qa_sha
              and "localRejection" not in qa_record and "dispatchReconciliation" not in qa_record,
              "local_rejection_evidence_invalid")
    strings=("artworkFidelity","readability","inkContrast")
    bools=("garmentCorrect","roleCorrect","printScaleConsistent")
    gap=qa_record.get("collarGapApproxMm")
    defects=qa_record.get("majorDefects")
    # Corrected macro/infographic records use null instead of inventing
    # a measurement. Preserve exact historical numeric negative records.
    gap_applicable=role not in (2,13) or gap is not None
    p.require(all(qa_record.get(k) in ("pass","fail") for k in strings)
        and all(type(qa_record.get(k)) is bool for k in bools)
        and "collarGapApproxMm" in qa_record
        and (not gap_applicable or (type(gap) in (int,float) and math.isfinite(gap)))
        and isinstance(defects,list),"local_rejection_evidence_invalid")
    failed=any(qa_record[k]=="fail" for k in strings) or any(
        not qa_record[k] for k in bools) or (gap_applicable and not 120<=gap<=180) or bool(defects)
    p.require(failed and reason==("qa_failed_fidelity" if
        qa_record["artworkFidelity"]=="fail" else "qa_failed_other"),
        "local_rejection_not_a_negative_qa")
    envelope={"role":role,"localRejection":{"candidateSha256":candidate_sha,
        "qaRecordSha256":qa_sha,"reason":reason,"record":qa_record}}
    envelope_sha=record_hash(envelope,role)
    row,resource,_=svc._lock_existing(sc)
    def apply(pack,_):
        cmd=svc._command(sc)
        lease=_rejection_lease(svc,row,pack,cmd,resource,epoch,token,ts)
        p.require(cmd.image_granted and role in p.WAVES[lease.wave] and
                  lease.adaptive_batches,"local_rejection_attempt_not_active")
        rid=qa_reservation(pack,role,attempt,row.plan_sha256)
        require_upload_binding(pack,lease,role=role,attempt=attempt,batch_id=batch_id,
            output_index=0,method="native_imagegen",qa_id=rid,qa_record_sha=qa_sha,
            plan_sha=row.plan_sha256)
        rr=pack.roles[role]
        p.require(rr.attempt_id==attempt and rr.attempts>=1 and
            svc.db.get(ImageUploadIntent,(svc.tenant,sc.pack_id,role,attempt)) is None and
            svc.db.get(ImageQAApproval,(svc.tenant,rid)) is None,
            "local_rejection_upload_or_approval_exists")
        old=svc.db.get(ImageQARecordSubmission,(svc.tenant,rid))
        if old is not None:
            require_submission(svc.db,row,role,attempt,epoch,rid,envelope_sha,batch_id)
            p.require(rr.status in ("pending","hold") and
                      rr.failure_code=="local_"+reason,"local_rejection_state_conflict")
        else:
            p.require(rr.status=="dispatch_uncertain","local_rejection_attempt_not_active")
            # This explicitly abandons the candidate; timeout alone may never
            # consume a new attempt. There is no prepared storage to reconcile.
            svc.db.add(ImageQARecordSubmission(tenant_id=svc.tenant,receipt_id=rid,
                pack_id=sc.pack_id,role=role,attempt_id=attempt,epoch=epoch,
                worker_id=svc.worker,plan_sha256=row.plan_sha256,batch_id=batch_id,
                record_sha256=envelope_sha,record=envelope,received_at=ts))
            p.confirmed_failure(pack,role,attempt,"local_"+reason,terminal=False,
                                proof_of_no_usable_result=True)
            svc.db.flush()
        return {"status":"local_rejection_recorded","role":role,"attemptId":attempt,
            "batchId":batch_id,"candidateSha256":candidate_sha,"qaRecordSha256":qa_sha,
            "rejectionSha256":envelope_sha,"roleStatus":rr.status,
            **p.attempt_stats(rr.status,rr.attempts,pack.repair_grant,role),
            "storageWritePerformed":False}
    return svc._transition(sc,row,apply)