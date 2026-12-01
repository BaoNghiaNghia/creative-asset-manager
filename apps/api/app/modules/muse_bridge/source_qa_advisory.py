"""Operator-enabled waiver for obsolete source-garment scope, not a QA PASS.

No rendering, provider-refusal bypass, attempt reset, media mutation, or
admission of unsupported print placements.
"""
from . import source_qa_recheck as recheck, workflow_contract as workflow
from . import latest_artwork, skip_reconciliation as skips


def candidate(job, history, native):
    if recheck.check_candidate(job,history,native,admission=recheck.FRONT_SCOPE_ADMISSION):
        return True
    # Older runs used confidence for the missing *source garment tag*, not
    # the design. That tag is explicitly irrelevant under current scope.
    if (job.status!="qa_hold" or job.source_state!="qa_hold" or job.attempts!=0
            or job.lease_hash is not None or job.lease_expires_at is not None
            or not job.product_image_url or job.artwork_asset_path
            or native is None or native.position!="front" or len(history)!=1):
        return False
    receipts=job.output_receipts or {}
    if set(receipts)!={"visual_qa"}:
        return False
    qa=receipts.get("visual_qa") or {}
    prior=history[0];d=prior.details or {}
    notes=str(qa.get("notes") or ""); prior_notes=str(d.get("notes") or "")
    if (qa.get("verdict")!="fail" or qa.get("reviewer")!="muse"
            or qa.get("review_scope_policy")==workflow.QA_SCOPE
            or qa.get("artwork_sha256")!=job.artwork_sha256
            or not isinstance(qa.get("checks"),dict)
            or not all(qa["checks"].get(k) is True for k in workflow.CHECKS)
            or not isinstance(qa.get("confidence"),(int,float)) or not .8<=qa["confidence"]<=1
            or qa.get("placement_review") is not None
            or prior.status!="failed" or prior.phase!="review_artwork"
            or prior.action not in ("review_artwork","create_video")
            or prior.artwork_sha256!=job.artwork_sha256 or prior.attempts!=1
            or prior.lease_hash is not None or prior.lease_expires_at is not None
            or "GARMENT_UNVERIFIED_HOLD" not in prior_notes
            or "tag" not in notes.lower() or "comfort colors" not in notes.lower()
            or any(d.get(k) for k in ("softHold","videoCapabilityHold","renderRetry",
                      "lastRendererTransientFailure","lastCooldown"))):
        return False
    deny=("provider_refused","provider refusal","provider refused","safety refusal",
          "content policy","content_policy","rights denied","permission denied",
          "manual hold","operator hold","do not retry","integrity_check_failed",
          "renderer_capability_blocked","print_surface_qa_hold","fabric_surface_tracking_blocked",
          "placement fail","lettering mismatch")
    return not any(v in (notes+" "+prior_notes).lower() for v in deny)


def admit(job, history, native, now):
    if not candidate(job,history,native):
        return False
    receipts=job.output_receipts
    qa=receipts["visual_qa"]
    path="/api/v1/etsy-spy/image-agents/designs/"+native.job_id+"/"+native.asset_id+"/original"
    job.output_receipts={**receipts,workflow.ADVISORY_KEY:{
        "policy":workflow.ADVISORY_POLICY,"reason":"obsolete_source_garment_or_tag_gate",
        "artworkSha256":job.artwork_sha256,"reviewSha256":workflow.review_fingerprint(qa),
        "sourceImageFingerprint":workflow.review_fingerprint(job.product_image_url),
        "artworkAssetPath":path,"priorCommandId":history[0].command_id,
        "originalVerdict":"fail","independentVisualQaPassed":False,
        "admittedAtUtc":now.isoformat()}}
    job.artwork_asset_path=path
    job.source_state="ready_for_muse"
    job.status="pending"
    job.updated_at=now
    return True


def sweep(db,tenant,jobs,now,queue,muse,cap=12):
    if not workflow.advisory_enabled():
        return []
    admitted=[]
    for j in jobs:
        if len(admitted)>=cap:
            break
        if j.status!="qa_hold" or not muse._qa_record(j) or recheck.marker(j):
            continue
        if not latest_artwork.current(db,tenant,j) or skips.active(j,now):
            continue
        row=queue._lock_job(db,tenant,j.listing_key)
        if row is None or not latest_artwork.current(db,tenant,row,fresh=True) or skips.active(row,now):
            continue
        history=queue._history(db,tenant,row.listing_key)
        native=muse._review_native_asset(db,tenant,row)
        if admit(row,history,native,now):
            admitted.append(row.listing_key)
    return admitted
