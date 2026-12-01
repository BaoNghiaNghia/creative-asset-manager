"""Retire incompatible historical two-take contracts for unfinished video work.

Only quiescent listings, exact current sources, verified saved siblings and a
recorded contract conflict qualify. No renderer calls, receipt rewrites,
provider refusal overrides or active lease changes.
"""
from datetime import timedelta
import os

from sqlalchemy import select
from .model import CamMuseCommand
from . import latest_artwork, production_recovery as continuity, skip_reconciliation as skips, workflow_contract

POLICY="CAM_MUSE_NATIVE_CONTINUATION_V1"
KEY="nativeContinuation"


def enabled():
    return os.getenv("CAM_MUSE_NATIVE_CONTINUATION_ENABLED","true").strip().lower()=="true"


def conflict(command, required):
    d=command.details or {}
    note=str(d.get("notes") or "").lower()
    return bool(command.status=="failed" and command.attempts>0
        and command.phase=="create_video"
        and (d.get("requiredVideoAspectRatios") in (["9:16"],["16:9"]))
        and set(d["requiredVideoAspectRatios"]) & required
        and "cam_story_12s_two_take_v1" in note
        and "native video direct" in note
        and ("lease_or_contract" in note or d.get("failureCategory")=="lease_or_contract")
        and ("no video rendered" in note or "nothing uploaded" in note)
        and not continuity.hard_failure(note,d.get("failureCategory")))


def plan(db,tenant,job,history,now,muse,q):
    if (not enabled() or not muse._story_lite_enabled()
            or not muse._story_v33_allowed_for_job(job)
            or job.status!="pending" or job.source_state!="ready_for_muse"
            or job.lease_hash or job.lease_expires_at
            or job.attempts>=continuity.HARD_JOB_CLAIMS
            or not workflow_contract.source_dispatch_allowed(job)
            or skips.active(job,now)
            or not latest_artwork.current(db,tenant,job,fresh=True)):
        return None
    r=job.output_receipts or {}
    pin=muse._pinned_story_v33(job)
    if (not pin or muse._story_lite_pin(pin) or r.get(KEY)
            or r.get("story_action_v1") or r.get("videoCapabilityHold")
            or r.get("videoRegeneration") or r.get("heroRepairByAspect")
            or r.get("bankedVideoRepair") or muse._automation_soft_hold_active(r)
            or muse._render_retry_wait_seconds(r,now=now)):
        return None
    # A deliberate fabric pilot must not be converted by generic maintenance.
    if muse._v4_fabric_pilot_enabled() and job.listing_key in muse._story_v33_pilot_listings():
        return None
    saved=muse._verified_video_ratios(job)
    uploads=r.get("drive_uploads") or {}
    if not isinstance(uploads,dict) or set(uploads)!=saved:
        return None
    # Legacy receipt-only video lists are not equivalent to verified uploads.
    if r.get("videos"):
        return None
    required=set(muse._job_required_aspects(job))-saved
    if not required:
        return None
    current=[c for c in history if c.artwork_sha256==job.artwork_sha256]
    if (continuity.hard_history(current) or any(
            c.status=="claimed" or c.lease_hash or c.lease_expires_at for c in history)):
        return None
    # The newest actual outcome must be this specific obsolete contract
    # conflict, not a refusal or an unrelated newer failure.
    relevant=[c for c in current if continuity.relevant_failure(c,required)]
    if not relevant or not conflict(relevant[0],required):
        return None
    native=muse._stored_native_asset(db,tenant,job.listing_key,job.artwork_sha256)
    if not native or job.artwork_asset_path!=f"/api/v1/etsy-spy/image-agents/designs/{native[0]}/{native[1]}/original":
        return None
    plans=pin.get("heroGenerationPlans")
    if not isinstance(plans,dict) or any(
            not isinstance(plans.get(ratio),dict) or
            not {"heroRequestId","heroSeed","storyId"}<=set(plans[ratio])
            for ratio in muse.VIDEO_ASPECTS):
        return None
    prior=continuity.marker(job)
    used=sum(c.phase=="create_video" and (c.details or {}).get("origin")==q.POLICY
             and ((c.details or {}).get("requiredVideoAspectRatios") not in (["9:16"],["16:9"])
                  or bool(set(c.details["requiredVideoAspectRatios"]) & required))
             for c in current)
    return {"policy":POLICY,"artworkSha256":job.artwork_sha256,"atUtc":now.isoformat(),
        "previousStoryContract":pin,"previousWorkScope":r.get("videoWorkScope"),
        "priorFailureCommandId":relevant[0].command_id,"savedAspects":sorted(saved),
        "missingAspects":sorted(required),"attemptCountersPreserved":True,
        "mediaPreserved":True}, {
        "policy":continuity.POLICY,"artworkSha256":job.artwork_sha256,"atUtc":now.isoformat(),
        "baselineJobAttempts":job.attempts,
        "jobClaimLimit":min(continuity.HARD_JOB_CLAIMS,max(continuity.job_limit(job),job.attempts+3)),
        "phaseRecoveryLimit":min(continuity.HARD_JOB_CLAIMS,max(continuity.phase_limit(job),used+3)),
        "requiredAspectRatiosAtAdmission":sorted(required),
        "priorFailureCommandId":relevant[0].command_id,
        "reason":"obsolete_two_take_contract_replaced",
        "releaseWorkerHold":False,
        "priorRecovery":({k:v for k,v in prior.items() if k!="priorRecovery"} if prior else None),
        "attemptCountersPreserved":True,"mediaPreserved":True}


def sweep(db,tenant,jobs,now,muse,q):
    if not enabled() or not continuity.enabled() or not muse._story_lite_enabled():
        return []
    updated=[]
    for candidate in jobs:
        if candidate.status!="pending" or not muse._pinned_story_v33(candidate):
            continue
        if muse._story_lite_pin(muse._pinned_story_v33(candidate)):
            continue
        if not plan(db,tenant,candidate,q._history(db,tenant,candidate.listing_key),now,muse,q):
            continue
        statement=select(CamMuseCommand).where(
            CamMuseCommand.tenant_id==tenant,CamMuseCommand.listing_key==candidate.listing_key,
            CamMuseCommand.status.in_(("pending","claimed"))).order_by(CamMuseCommand.command_id)
        active=list(db.scalars(statement.with_for_update(skip_locked=True).execution_options(populate_existing=True)))
        job=q._lock_job(db,tenant,candidate.listing_key)
        if job is None or {c.command_id for c in active}!={c.command_id for c in db.scalars(statement)}:
            continue
        proposal=plan(db,tenant,job,q._history(db,tenant,job.listing_key),now,muse,q)
        if not proposal:
            continue
        record,budget=proposal
        r=dict(job.output_receipts)
        old=record["previousStoryContract"]
        r[KEY]=record
        r[continuity.KEY]=budget
        r["story_contract_v33"]={
            "storyVersion":muse.STORY_VERSION,"storyOutputContract":muse.LITE_OUTPUT,
            "storySourceContract":muse.LITE_SOURCE,"creativePolicy":muse.LITE_POLICY,
            "garmentSku":"C1717","artworkSha256":job.artwork_sha256,
            "targetDurationSeconds":muse.LITE_TARGET_SECONDS,
            "assemblyMode":"one_native_clip_preferred",
            "sharedVideoPolicy":muse.shared_video_policy.active(),
            "heroGenerationPlans":old["heroGenerationPlans"],
        }
        job.output_receipts=r
        job.updated_at=now
        # Existing unclaimed command discovers the new live contract. No
        # new renderer job or claim is performed by CAM.
        updated.append(job.listing_key)
    db.flush()
    return updated


def superseded_conflict(job,command):
    record=(job.output_receipts or {}).get(KEY)
    return bool(isinstance(record,dict) and record.get("policy")==POLICY
        and record.get("artworkSha256")==job.artwork_sha256
        and record.get("priorFailureCommandId")==command.command_id
        and conflict(command,set(record.get("missingAspects",[]))))


def contract():
    return {"policy":POLICY,"enabled":enabled(),"nativeSingleTakePreferred":True,
        "durationFlexible":True,"twoTakeAssemblyRequired":False,
        "preserveSavedAspectBytes":True,"preserveActiveLeases":True,
        "creativeDecisionOwner":"muse",
        "instructions":"Use the current per-listing native flexible claim contract. Reuse an appropriate verified hero or valid banked native take, or prepare a new suitable one at worker discretion. CAM does not require a two-take splice, calibrated geometry, or exact creative duration for Native Flex. Upload the original native MP4 with the required ratio and exact lease; keep source, garment, print, technical, storage and provider-policy safeguards. Minor aesthetic issues are advisory. Continue the next eligible listing after completion."}
