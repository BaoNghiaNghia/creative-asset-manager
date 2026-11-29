"""V7 trusted exact-byte result processing.

The wire adapter must supply a server-authorized current V7 claim and
private staged bytes. Only a configured trusted origin verifier may attest
provider/composition provenance. Worker JSON is never an approval.
Reuses the central QA ledger, durable upload intent, Drive readback and
role receipt transaction. No network I/O in locked DB transactions.
"""
from __future__ import annotations

import time
from copy import deepcopy
from dataclasses import dataclass
from . import policy as p, v7_output as v7, v7_binary_stage as binary
from . import approvals, admission, live_review
from .commands import gallery_pack_id
from .model import ImageQAApproval
from .storage import SavedOutput, store_central_output

PROTOCOL="CAM_MUSE_IMAGE_V7_RESULT_FLOW_V1"

def claim_id(command_id,pack_id,epoch,plan_sha):
    return p.canonical_sha([PROTOCOL,command_id,pack_id,epoch,plan_sha])

def expected_scope(row,cmd,profile,role,attempt,epoch):
    return {"listingId":row.listing_key,"packId":row.pack_id,
        "commandId":cmd.command_id,"v7ClaimId":claim_id(cmd.command_id,row.pack_id,epoch,row.plan_sha256),
        "epoch":epoch,"role":role,"attemptId":attempt,"artworkSha256":row.artwork_sha256,
        "placementLockSha256":row.placement_sha256,"creativePlanSha256":profile.creative_plan_sha,
        "bundleSha256":profile.runner_bundle_sha,"method":profile.method(role)}

@dataclass(frozen=True)
class TrustedOrigin:
    """Return value of a trusted CAM-owned origin verifier, not HTTP input."""
    origin: dict
    stage_evidence_sha: str

def verify_origin_binding(trusted,manifest,stage_proof,identity):
    p.require(isinstance(trusted,TrustedOrigin) and
              trusted.stage_evidence_sha==stage_proof["stageEvidenceSha256"],
              "v7_trusted_origin_required")
    o=trusted.origin;s=manifest["scope"];role=s["role"];method=s["method"]
    a={n:x["sha256"] for n,x in manifest["artifacts"].items()}
    width,height=manifest["outputDimensions"]
    v7.validate_origin(method,role,o,a["output.png"],width,height,identity)
    if method==v7.NATIVE:
        p.require(o["providerReceiptSha256"]==a["provider-receipt.json"],
                  "v7_origin_stage_mismatch")
    elif method==v7.HYBRID:
        p.require(o["blankSha256"]==a["blank.png"]
                  and o["blankProviderReceiptSha256"]==a["provider-receipt.json"]
                  and o["safeMaskSha256"]==a["safe-mask.png"]
                  and o["geometryEvidenceSha256"]==a["geometry.json"]
                  and o["compositionReceiptSha256"]==a["composition-receipt.json"]
                  and o["fullCompositeSha256"]==a.get("full-composite.png",a["output.png"])
                  and o["blankNativeDimensions"]==manifest["blankNativeDimensions"]
                  and o["crop"]==manifest["crop"],"v7_origin_stage_mismatch")
    # The trusted verifier supplies an independently retained proof hash.
    # Bind that proof to *this complete binary manifest* before recording QA,
    # including non-image evidence and the candidate receipt SHA.
    return {**o,"verifiedOriginEvidenceSha256":p.canonical_sha([
        PROTOCOL,stage_proof["stageEvidenceSha256"],o["verifiedOriginEvidenceSha256"]])}

def _transaction(svc,fn):
    try:
        value=fn()
        svc.db.commit()
        return value
    except Exception:
        svc.db.rollback()
        raise

def _fenced(svc,scope,epoch,token,manifest,stage_proof,now,action):
    row,resource,_=svc._lock_existing(scope)
    role=manifest["scope"]["role"];attempt=manifest["scope"]["attemptId"]
    def apply(pack,_):
        cmd=svc._command(scope);svc._fence(cmd,resource,epoch,now)
        lease=p.authorized(pack,svc.worker,epoch,token,now)
        svc.db.refresh(row)
        profile=v7.profile_from_plan(row.approved_plan)
        p.require(profile is not None and not lease.adaptive_batches
                  and cmd.image_granted and role in p.WAVES[lease.wave]
                  and svc.runtime.authorize_plan(svc.db,svc.identity,row),
                  "v7_execution_scope_unverified")
        p.require(not approvals.preview_canary(svc.db,row),"v7_production_plan_required")
        auth=expected_scope(row,cmd,profile,role,attempt,epoch)
        p.require(binary.validate_manifest(manifest,auth)==stage_proof["stageSha256"]
                  and stage_proof["allDeclaredBytesVerified"] is True,
                  "v7_stage_scope_mismatch")
        r=pack.roles[role]
        p.require(r.attempt_id==attempt and r.status in
                  ("dispatch_uncertain","upload_pending","verified","reconcile_required","hold","pending"),
                  "v7_attempt_scope_invalid")
        image_sha=manifest["artifacts"]["output.png"]["sha256"]
        qa_id=p.canonical_sha(["CAM_IMAGE_QA_APPROVAL_V1",svc.tenant,row.pack_id,role,attempt,
                               epoch,row.plan_sha256,image_sha])
        qa=svc.db.get(ImageQAApproval,(svc.tenant,qa_id))
        refs=[]
        for n in (v7.DEPENDENCIES if role==13 else ((1,) if role>1 else ())):
            ref=pack.roles[n]
            if ref.status!="verified" or ref.receipt is None:
                p.require(role!=13,"v7_infographic_dependencies_missing")
                continue
            receipt=ref.receipt
            p.require(receipt.publication_ready and receipt.placement_sha==row.placement_sha256,
                      "v7_reference_receipt_unverified")
            refs.append((n,receipt.drive_file_id,receipt.image_sha,gallery_pack_id(row.pack_id)))
        source=admission.inspect_current(svc.db,svc.tenant,row)
        ctx=live_review.ReviewContext(svc.tenant,row.pack_id,row.listing_key,row.garment_sku,
            row.pack_revision,role,epoch,attempt,svc.worker,row.plan_sha256,row.artwork_sha256,
            row.source_sha256,row.placement_sha256,row.skill_sha256,image_sha,
            *manifest["outputDimensions"],qa_id,stage_proof["stageEvidenceSha256"],row.approved_plan,
            source["jobId"],source["assetId"],tuple(refs))
        return action(pack,row,r,qa,ctx,profile)
    return svc._transition(scope,row,apply)

def _receipt_response(r,ctx,qa_id):
    p.require(r.status=="verified" and r.receipt is not None
              and r.receipt.image_sha==ctx.image_sha and r.receipt.publication_ready,
              "v7_storage_receipt_unverified")
    return {"protocol":v7.PROTOCOL,"status":"verified","role":ctx.role,
            "imageSha256":ctx.image_sha,"qaApprovalId":qa_id,
            "storageReceiptId":p.canonical_sha([PROTOCOL,ctx.pack_id,ctx.role,ctx.attempt,ctx.image_sha,r.receipt.drive_file_id]),
            "storageVerified":True}

async def process(svc,scope,epoch,token,manifest,files,*,verify_origin,
                  review=live_review.review_v7_visual,store=store_central_output,
                  clock=lambda:int(time.time()),qa_only=False,commit_only=False):
    """Candidate bytes -> trusted origin -> independent QA -> durable storage.

    qa_only and commit_only separate the wire phases. A commit cannot invent
    a missing QA approval. verify_origin is a configured trusted CAM adapter,
    not a request value. On replay it must read its existing proof, not render.
    """
    p.require(not (qa_only and commit_only),"v7_result_phase_invalid")
    p.require(callable(verify_origin),"v7_trusted_origin_required")
    # Freeze caller metadata across awaited provider/storage operations.
    manifest=deepcopy(manifest);files=dict(files)
    stage_proof=binary.verify_complete_stage(manifest,manifest["scope"],files)
    def capture(pack,row,r,qa,ctx,profile):
        if r.status=="verified":
            p.require(qa is not None and approvals.authorize_qa(svc.db,svc.identity,row,
                      ctx.role,ctx.image_sha,ctx.qa_id),"v7_qa_unverified")
            return ("stored",(ctx,dict(qa.evidence["origin"]),_receipt_response(r,ctx,qa.receipt_id)))
        if r.status in ("upload_pending","reconcile_required"):
            return ("reconcile",{"protocol":v7.PROTOCOL,"status":"RECONCILIATION_REQUIRED",
                    "role":ctx.role,"imageSha256":ctx.image_sha,"storageVerified":False})
        if r.status in ("hold","pending"):
            p.require(qa is not None and not qa.revoked and qa.verdict=="hold"
                      and approvals._bound_qa(row,ctx.role,ctx.attempt,ctx.image_sha,
                          "hold",qa.evidence,qa.reviewed_by),"v7_attempt_scope_invalid")
            return ("rejected",(ctx,dict(qa.evidence["origin"])))
        if qa is not None:
            p.require(approvals.authorize_qa(svc.db,svc.identity,row,ctx.role,ctx.image_sha,
                      ctx.qa_id),"v7_qa_unverified")
            return ("approved",(ctx,dict(qa.evidence["origin"])))
        return ("review",ctx)
    def fenced(fn):
        return _transaction(svc,lambda:_fenced(svc,scope,epoch,token,manifest,stage_proof,clock(),fn))
    status,value=fenced(capture)
    if status=="reconcile":return value
    if status=="stored":
        ctx,previous_origin,stored=value
    elif status in ("approved","rejected"):
        ctx,previous_origin=value
    else:
        p.require(not commit_only,"v7_qa_approval_required")
        ctx=value;previous_origin=None
    raw=files["output.png"]
    ident=p.PackIdentity(ctx.tenant,ctx.listing,ctx.artwork_sha,ctx.sku,ctx.revision,
                        ctx.placement_sha,ctx.source_sha,ctx.skill_sha)
    trusted=await verify_origin(ctx,manifest,files,stage_proof)
    origin=verify_origin_binding(trusted,manifest,stage_proof,ident)
    if previous_origin is not None:
        p.require(origin==previous_origin,"v7_approved_stage_changed")
    if status=="rejected":
        current,rejected=fenced(capture)
        p.require(current=="rejected" and rejected[0]==ctx and rejected[1]==origin,
                  "v7_approved_stage_changed")
        return {"protocol":v7.PROTOCOL,"status":"QA_HOLD","role":ctx.role,
                "imageSha256":ctx.image_sha,"storageVerified":False}
    if status=="stored":
        # Re-fence the current verified receipt after the origin check.
        current,stored_value=fenced(capture)
        p.require(current=="stored" and stored_value[0]==ctx
                  and stored_value[1]==origin,"v7_approved_stage_changed")
        return stored_value[2]
    if status=="review":
        visual=await review(ctx,raw)
        # Revalidate the exact source, stage and lease after provider I/O.
        def record(pack,row,r,qa,fresh,profile):
            p.require(fresh==ctx and r.status=="dispatch_uncertain","v7_review_context_changed")
            p.require(isinstance(visual,dict) and visual.get("policy")==live_review.V7_VISUAL_POLICY
                      and visual.get("reviewedBy")==live_review.REVIEWER
                      and visual.get("imageSha256")==ctx.image_sha
                      and visual.get("stageEvidenceSha256")==ctx.qa_record_sha
                      and visual.get("packId")==ctx.pack_id and visual.get("epoch")==ctx.epoch
                      and visual.get("role")==ctx.role and visual.get("attemptId")==ctx.attempt
                      and visual.get("planSha256")==ctx.plan_sha
                      and visual.get("artworkSha256")==ctx.artwork_sha
                      and visual.get("placementLockSha256")==ctx.placement_sha
                      and p.valid_sha(visual.get("reviewEvidenceSha256"))
                      and visual.get("publicationAuthorized") is False,
                      "v7_independent_review_binding_invalid")
            checks=visual["checks"]
            record=v7.assess(profile,ident,role=ctx.role,epoch=ctx.epoch,
                attempt_id=ctx.attempt,plan_sha=ctx.plan_sha,method=manifest["scope"]["method"],
                image_sha=ctx.image_sha,reviewed_sha=ctx.image_sha,width=ctx.width,height=ctx.height,
                origin=origin,checks=checks,reviewer=live_review.REVIEWER,worker=ctx.worker,
                evidence_sha=p.canonical_sha([ctx.qa_record_sha,visual["reviewEvidenceSha256"],
                                               origin["verifiedOriginEvidenceSha256"]]))
            passed=record["qaPass"]
            p.require(visual["visualQaPass"] is passed,"v7_visual_verdict_mismatch")
            approved=approvals.record_qa(svc.db,svc.tenant,ctx.pack_id,ctx.role,ctx.attempt,
                ctx.image_sha,"pass" if passed else "hold",record,live_review.REVIEWER,clock(),
                test_sqlite=svc.runtime.test_sqlite)
            if not passed:
                p.confirmed_failure(pack,ctx.role,ctx.attempt,"independent_qa_rejected",
                    terminal=False,proof_of_no_usable_result=True)
            return passed,approved.receipt_id
        passed,qa_id=fenced(record)
        if not passed:
            return {"protocol":v7.PROTOCOL,"status":"QA_HOLD","role":ctx.role,
                    "imageSha256":ctx.image_sha,"storageVerified":False}
    else:qa_id=ctx.qa_id
    if qa_only:
        return {"protocol":v7.PROTOCOL,"status":"QA_APPROVED","role":ctx.role,
                "imageSha256":ctx.image_sha,"qaApprovalId":qa_id,"storageVerified":False}
    def check_approved(pack,row,r,qa,fresh,profile):
        p.require(fresh==ctx and r.status=="dispatch_uncertain" and qa is not None
                  and qa.evidence["origin"]==origin
                  and approvals.authorize_qa(svc.db,svc.identity,row,ctx.role,ctx.image_sha,qa_id),
                  "v7_qa_unverified")
    fenced(check_approved)
    prepared=_transaction(svc,lambda:svc.prepare_upload(scope,epoch,token,ctx.role,ctx.attempt,
        clock(),ctx.image_sha,ctx.width,ctx.height,ctx.artwork_sha,ctx.placement_sha,qa_id,
        ctx.source_sha,ctx.skill_sha))
    if prepared["alreadyPrepared"]:
        return {"protocol":v7.PROTOCOL,"status":"RECONCILIATION_REQUIRED","role":ctx.role,
                "imageSha256":ctx.image_sha,"storageVerified":False}
    ticket=prepared["ticket"]
    try:
        saved=await store(ticket,raw)
        p.require(isinstance(saved,SavedOutput),"v7_storage_adapter_invalid")
    except Exception:
        # Keep the durable intent; a timeout is not proof of no write.
        return {"protocol":v7.PROTOCOL,"status":"RECONCILIATION_REQUIRED","role":ctx.role,
                "imageSha256":ctx.image_sha,"storageVerified":False}
    _transaction(svc,lambda:svc.accept_storage(scope,token,clock(),ticket,saved.receipt,project=saved.project))
    status,value=fenced(capture)
    p.require(status=="stored" and value[1]==origin,"v7_storage_receipt_unverified")
    return value[2]

def contract():
    """Advertise implemented internal transitions, not a render grant."""
    body={"protocol":PROTOCOL,"status":"INTERNAL_FLOW_IMPLEMENTED",
          "qaPolicy":live_review.V7_VISUAL_POLICY,
          "requiresCompleteBinaryStage":True,"requiresTrustedOriginVerifier":True,
          "qaBeforeStorageCommit":True,"commitFromExactStagedBytes":True,
          "durableUploadIntentBeforeDrive":True,"storageReadbackRequired":True,
          "uncertainUploadRequiresReconciliation":True,"verifiedReceiptReplayIdempotent":True,
          "role13RequiresPublishedSourceRoles":list(v7.DEPENDENCIES),
          "productionClaimAdapterLive":False,"productionStageResolverLive":False,
          "trustedOriginVerifierLive":False,"productionResultWireLive":False,
          "rendererAllowed":False,"fullAutoAllowed":False}
    return {**body,"resultFlowContractSha256":p.canonical_sha(body)}
