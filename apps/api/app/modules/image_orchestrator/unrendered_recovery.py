"""Operator-reviewed closure of an explicitly unrendered V6.1 dispatch.

This is not a QA verdict, renderer failure inferred from expiry, or worker
self-authorization. The authenticated CAM operator must have inspected the
original worker journals and independently confirmed the exact call was
never dispatched and the dedicated renderer is idle. The API binds and
journals that attestation; a SHA alone does not prove provider state.
No attempt refund, new render grant, gallery projection or lease renewal.
"""
from __future__ import annotations

from sqlalchemy import select
from app.modules.render_resources import service as res
from . import policy as p, repository as repo
from .adaptive_v61 import qa_reservation, require_upload_binding
from .model import ImageCommand, ImagePack, ImageUploadIntent, ImageQAApproval
from .qa_submission import ImageQARecordSubmission, record_hash
from .live_runtime import WORKER, RESOURCE

PROTOCOL="CAM_V61_OPERATOR_UNRENDERED_V1"


def reconcile(db, tenant, evidence, evidence_sha, review_sha, now, *,
              test_sqlite=False):
    """Call only from an authenticated operator route after evidence review."""
    flags={"test_sqlite":test_sqlite}
    repo._transaction(db,**flags)
    p.require(isinstance(evidence,dict)
        and set(evidence)=={"protocol","listingId","packId","commandId",
            "planSha256","epoch","role","attemptId","batchId","callId",
            "manifestSha256","workerId","providerDispatch","outboxCandidate",
            "rendererIdle","dispatchDisposition","executionStopped",
            "workerJournalSha256","outboxJournalSha256",
            "idleEvidenceSha256","observedAtEpoch"}
        and evidence["protocol"]==PROTOCOL
        and evidence["workerId"]==WORKER
        and isinstance(evidence["listingId"],str)
        and p._LISTING.fullmatch(evidence["listingId"]) is not None
        and all(isinstance(evidence[key],str) and p._ID.fullmatch(evidence[key])
                for key in ("commandId","attemptId","batchId","callId"))
        and evidence["providerDispatch"]=="not_sent"
        and evidence["dispatchDisposition"]=="abandoned_before_send"
        and evidence["executionStopped"] is True
        and evidence["outboxCandidate"]=="absent"
        and evidence["rendererIdle"] is True
        and all(p.valid_sha(evidence[key]) for key in ("packId","planSha256",
            "manifestSha256","workerJournalSha256","outboxJournalSha256",
            "idleEvidenceSha256"))
        and p.valid_sha(review_sha) and p.valid_sha(evidence_sha)
        and p.canonical_sha(evidence)==evidence_sha
        and type(evidence["role"]) is int and 1<=evidence["role"]<=13
        and type(evidence["epoch"]) is int and evidence["epoch"]>=1
        and type(evidence["observedAtEpoch"]) is int
        and 0<=evidence["observedAtEpoch"]<=now,
        "unrendered_operator_evidence_invalid")
    role=evidence["role"];epoch=evidence["epoch"];attempt=evidence["attemptId"]
    pid=evidence["packId"];cid=evidence["commandId"];bid=evidence["batchId"]
    envelope={"role":role,"dispatchReconciliation":{
        "decision":"operator_confirmed_unrendered",
        "evidence":evidence,"evidenceSha256":evidence_sha,
        "operatorReviewEvidenceSha256":review_sha}}
    envelope_sha=record_hash(envelope,role)
    row=db.get(ImagePack,(tenant,pid))
    p.require(row is not None and row.listing_key==evidence["listingId"]
        and row.plan_sha256==evidence["planSha256"]
        and row.garment_sku=="C1717","unrendered_pack_mismatch")
    rid=p.canonical_sha(["CAM_IMAGE_V61_QA_RESERVATION",tenant,pid,
                         epoch,role,attempt,row.plan_sha256])
    old=db.get(ImageQARecordSubmission,(tenant,rid))
    if old is not None:
        p.require(old.record_sha256==envelope_sha and old.record==envelope
            and old.epoch==epoch and old.attempt_id==attempt and old.batch_id==bid
            and old.worker_id==WORKER and old.pack_id==pid and old.role==role,
            "unrendered_evidence_conflict")
        return {"status":"already_reconciled","receiptId":rid,"role":role,
                "attemptId":attempt,"epoch":epoch}
    # Operator review must be fresh when closing an active reservation. A
    # historic report alone is not evidence that the resource is idle NOW.
    p.require(now-evidence["observedAtEpoch"]<=600,
              "unrendered_idle_evidence_stale")
    resource=res._lock(db,tenant,RESOURCE,test_sqlite)
    repo.lock_flow(db,tenant,**flags)

    def apply(pack,_):
        cmd=db.scalar(select(ImageCommand).where(
            ImageCommand.tenant_id==tenant,ImageCommand.command_id==cid,
            ImageCommand.pack_id==pid).with_for_update()
            .execution_options(populate_existing=True))
        lease=pack.lease
        p.require(cmd is not None and cmd.status=="claimed" and cmd.started
            and cmd.image_granted and cmd.claim_epoch==epoch==pack.epoch
            and lease is not None and lease.epoch==epoch and lease.wave==cmd.wave
            and pack.owner==lease.owner==WORKER and role in p.WAVES[cmd.wave]
            and cmd.resource_id==RESOURCE and cmd.resource_epoch==resource.epoch
            and resource.integration_verified and not resource.shared_with_video
            and resource.expires_at==lease.expires_at,
            "unrendered_fence_mismatch")
        res._owned(resource,"image",WORKER,cid,resource.epoch)
        journal=lease.adaptive_batches
        batch=journal.get("batches",{}).get(bid,{})
        call=batch.get("calls",{}).get(evidence["callId"])
        p.require(journal.get("active")==bid and batch.get("sha")==evidence["manifestSha256"]
            and call=={"callId":evidence["callId"],"role":role,
                       "attempt":attempt,"method":"native_imagegen"},
            "unrendered_manifest_mismatch")
        rr=pack.roles[role]
        p.require(rr.status=="dispatch_uncertain" and rr.attempt_id==attempt
            and rr.attempts>=1 and attempt in pack.used_attempt_ids
            and rr.receipt is None and not any(
                n!=role and r.status in ("dispatch_uncertain","upload_pending","reconcile_required")
                for n,r in pack.roles.items()),"unrendered_attempt_not_exclusive")
        p.require(rid==qa_reservation(pack,role,attempt,row.plan_sha256),
                  "unrendered_reservation_mismatch")
        require_upload_binding(pack,lease,role=role,attempt=attempt,batch_id=bid,
            output_index=0,method="native_imagegen",qa_id=rid,
            qa_record_sha=evidence_sha,plan_sha=row.plan_sha256)
        p.require(db.get(ImageQARecordSubmission,(tenant,rid)) is None
            and db.get(ImageQAApproval,(tenant,rid)) is None
            and db.get(ImageUploadIntent,(tenant,pid,role,attempt)) is None
            and db.scalar(select(ImageUploadIntent.attempt_id).where(
                ImageUploadIntent.tenant_id==tenant,ImageUploadIntent.pack_id==pid,
                ImageUploadIntent.status.in_(("pending","reconcile_required"))).limit(1)) is None,
            "unrendered_upload_or_review_exists")
        # Immutable operator-reviewed dispatch resolution, explicitly not QA.
        db.add(ImageQARecordSubmission(tenant_id=tenant,receipt_id=rid,
            pack_id=pid,role=role,attempt_id=attempt,epoch=epoch,worker_id=WORKER,
            plan_sha256=row.plan_sha256,batch_id=bid,
            record_sha256=envelope_sha,record=envelope,received_at=now))
        p.confirmed_failure(pack,role,attempt,"operator_confirmed_unrendered",
            terminal=False,proof_of_no_usable_result=True)
        p.require(not pack.uncertain,"unrendered_other_dispatch_pending")
        # Close only this exact command after the trusted operator's idle
        # review. The previous grant cannot authorize a late render/upload.
        baseline=lease.verified_at_claim
        verified=sum(pack.roles[n].status=="verified" for n in p.WAVES[cmd.wave])
        if type(baseline) is int and 0<=baseline<verified:
            p.require(pack.wave_claims[cmd.wave]>0,"wave_claim_state_invalid")
            pack.wave_claims[cmd.wave]-=1
        pack.lease=None
        cmd.status=("completed" if pack.wave_complete(cmd.wave) else
            "pending" if pack.wave_claims[cmd.wave]<p.MAX_WAVE_CLAIMS
            and any(p.role_can_start(pack,n) for n in p.WAVES[cmd.wave]) else "hold")
        cmd.image_granted=False
        res.release(db,tenant,RESOURCE,"image",WORKER,cid,resource.epoch,
                    verified_idle=True,**flags)
        return {"status":"reconciled_unrendered","receiptId":rid,
                "role":role,"attemptId":attempt,"epoch":epoch,
                "attemptCount":p.attempt_stats(rr.status,rr.attempts,
                    pack.repair_grant,role)["attemptCount"],
                "roleStatus":rr.status,"commandStatus":cmd.status,
                "wave":cmd.wave,"resourceReleased":True}
    result=repo.transition(db,tenant,row.batch_id,pid,row.garment_sku,apply,**flags)
    if result["wave"]==1:
        repo.release_barrier(db,tenant,row.batch_id,now,**flags)
    return result
