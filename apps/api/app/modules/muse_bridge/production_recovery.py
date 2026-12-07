"""Bounded continuity for known recoverable video failures.

No retry of provider refusals, no fake QA, no source change, no media deletion,
no attempt reset. An old lifetime cap must not permanently starve a listing
after ordinary upstream/storage/lease failures or a recoverable visual QA fail.
"""
from datetime import datetime, timedelta, timezone
import os
import re

from sqlalchemy import select

from .model import CamMuseCommand
from . import latest_artwork, workflow_contract as workflow, skip_reconciliation as skips

POLICY = "CAM_MUSE_VIDEO_CONTINUITY_V1"
KEY = "videoContinuityRetry"
BASE_JOB_CLAIMS = 5
HARD_JOB_CLAIMS = 12
BASE_PHASE_CLAIMS = 3
EXTRA_CLAIMS = 3
RETRY_WINDOW = timedelta(hours=6)
FAILURE_COOLDOWN = timedelta(minutes=15)
MAX_ADMISSIONS = 20

# These markers are independent of ordinary visual quality. Never use a retry
# allowance to bypass a provider refusal, a capability/rights hold or real
# integrity violation, even if a different worker might accept the request.
HARD_MARKERS = (
    "provider_refused", "provider refused", "provider refusal", "provider policy",
    "provider_policy", "safety refusal", "content policy", "content_policy",
    "integrity_check_failed", "integrity check", "integrity-check",
    "integrity_refused", "integrity refusal", "integrity-blocked",
    "integrity blocked", "integrity grounds", "integrity failure",
    "rights denied", "permission denied", "manual hold", "operator hold",
    "renderer_capability_blocked", "fabric_surface_tracking_blocked",
    "print_surface_qa_hold", "renderer_integrity_unclassified",
    "subject_age_minor", "subject_age_uncertain",
    "repeat design-lock", "repeated design-lock",
)
RECOVERABLE_MARKERS = (
    "qa reject", "qa fail", "qa-reject", "qa-fail", "none qa-passed",
    "failed qa", "held on qa", "framing", "placement gate",
    "calibrated-hero gate", "approved original hero cannot be replaced",
    "invalid measured plain-shirt geometry", "no lease in the response",
    "lease is unrecoverable", "response was truncated", "lease value was lost",
    "upstream unavailable", "service_overloaded", "service overloaded",
    "upstream failure", "upstream_failure", "artwork_unavailable",
    "drive credentials", "drive upload failed", "upload 503",
)
HTTP_TRANSIENT = re.compile(r"(?:\bhttp\s*|\b(?:renderer|upstream|upload)\s+|rendererhttpstatus=)(?:500|502|503|504)\b", re.I)


def enabled():
    return os.getenv("CAM_MUSE_VIDEO_CONTINUITY_ENABLED", "true").strip().lower() == "true"


def stamp(raw):
    try:
        value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return value if value.tzinfo else None
    except (ValueError, TypeError, AttributeError):
        return None


def aware(raw):
    return raw if raw is None or raw.tzinfo else raw.replace(tzinfo=timezone.utc)


def marker(job):
    record = (job.output_receipts or {}).get(KEY)
    if (not enabled() or not isinstance(record, dict)
            or record.get("policy") != POLICY
            or record.get("artworkSha256") != job.artwork_sha256
            or type(record.get("baselineJobAttempts")) is not int
            or type(record.get("jobClaimLimit")) is not int
            or not BASE_JOB_CLAIMS <= record["jobClaimLimit"] <= HARD_JOB_CLAIMS
            or type(record.get("phaseRecoveryLimit")) is not int
            or not BASE_PHASE_CLAIMS <= record["phaseRecoveryLimit"] <= HARD_JOB_CLAIMS
            or not stamp(record.get("atUtc"))):
        return None
    return record


def job_limit(job):
    record = marker(job)
    return record["jobClaimLimit"] if record else BASE_JOB_CLAIMS


def phase_limit(job):
    record = marker(job)
    return record["phaseRecoveryLimit"] if record else BASE_PHASE_CLAIMS


def failed_note(command):
    details = command.details or {}
    return str(details.get("notes") or "").lower()


def hard_failure(note, category=None):
    note=str(note or "").lower()
    category=str(category or "").lower()
    return bool(any(x in note or x in category for x in HARD_MARKERS)
                or "refused" in category
                or re.search(r"\b(?:renderer|provider|media(?: tool)?)\b.{0,65}\brefused\b", note))


def hard_history(history):
    # An unexecuted instruction mentioning a hypothetical refusal is not
    # actual evidence of refusal. A worker-reported real refusal is.
    for cmd in history:
        if cmd.status != "failed" or not cmd.attempts:
            continue
        details = cmd.details or {}
        if (hard_failure(failed_note(cmd), details.get("failureCategory"))
                or any(details.get(k) for k in ("videoCapabilityHold", "providerHold"))):
            return True
    return False


def relevant_failure(cmd, required):
    if cmd.status != "failed" or cmd.phase != "create_video" or cmd.attempts < 1:
        return False
    scope = (cmd.details or {}).get("requiredVideoAspectRatios")
    return not (scope in (["9:16"], ["16:9"]) and not set(scope).intersection(required))


def recoverable_failure(cmd):
    d = cmd.details or {}
    note = failed_note(cmd)
    cat = d.get("failureCategory")
    transient = d.get("lastRendererTransientFailure")
    return bool(cat in ("listing_visual_qa","source_framing","cam_transport","storage","lease_or_contract","provider_transient")
        or isinstance(transient, dict) and transient.get("httpStatus") in (502,503,504)
        or HTTP_TRANSIENT.search(note)
        or any(x in note for x in RECOVERABLE_MARKERS))


def can_release_hold(job, failures):
    record = skips.marker(job)
    if not record or record.get("releasedAtUtc"):
        return False
    if record["reason"] in ("operator_paused", "source_blocked"):
        return bool(failures and recoverable_failure(failures[0]))
    # A historical generic terminal hold is releasable only with explicit
    # upstream outage evidence for the unfinished aspect (not a QA verdict,
    # unknown terminal error, or provider refusal).
    if record["reason"] == "terminal_hold" and failures:
        note = failed_note(failures[0])
        return ("service_overloaded" in note or "service overloaded" in note) and bool(HTTP_TRANSIENT.search(note))
    return False


def plan(db, tenant, job, history, now, muse, recovery):
    if (not enabled() or job.status != "pending" or job.source_state != "ready_for_muse"
            or job.attempts >= HARD_JOB_CLAIMS or job.lease_hash is not None
            or job.lease_expires_at is not None or not job.artwork_asset_path
            or not workflow.source_dispatch_allowed(job) or skips.park_active(job)
            or not latest_artwork.current(db, tenant, job, fresh=True)):
        return None
    r = job.output_receipts or {}
    if (r.get("videoCapabilityHold") or muse._automation_soft_hold_active(r)
            or muse._render_retry_wait_seconds(r, now=now)):
        return None
    # Check history before aspect filtering, including refusals on the other
    # ratio. Never turn a failed renderer policy decision into another request.
    history = [c for c in history if c.artwork_sha256 == job.artwork_sha256]
    if hard_history(history) or any(c.status=="claimed" or c.lease_hash or c.lease_expires_at for c in history):
        return None
    required = set(muse._job_required_aspects(job)) - muse._verified_video_ratios(job)
    if not required:
        return None
    failures = [c for c in history if relevant_failure(c, required)]
    # Earlier attempts on a now-verified ratio must not starve the other
    # ratio before it has ever been attempted. This is backed by an actual
    # verified receipt, not just a command's status or a claimed success.
    fresh_missing_ratio=(not failures and len(muse._verified_video_ratios(job))==1
        and job.attempts>=job_limit(job)
        and not any(c.phase=="create_video" and c.attempts>0
            and ((c.details or {}).get("requiredVideoAspectRatios") not in (["9:16"],["16:9"])
                 or set(c.details["requiredVideoAspectRatios"]).intersection(required))
            for c in history))
    if not fresh_missing_ratio:
        if not failures or not recoverable_failure(failures[0]):
            return None
        last = aware(failures[0].updated_at)
        if not last or last > now - FAILURE_COOLDOWN:
            return None
    # Verify actual exact stored original locator; no metadata or source
    # substitute. Existing comparative QA and original bytes still matter.
    native = muse._stored_native_asset(db, tenant, job.listing_key, job.artwork_sha256)
    if not native or job.artwork_asset_path != f"/api/v1/etsy-spy/image-agents/designs/{native[0]}/{native[1]}/original":
        return None
    hold_active = skips.worker_hold_active(job, now)
    release_hold = hold_active and can_release_hold(job, failures)
    if hold_active and not release_hold:
        return None
    # Do not reopen a repeated design lock failure by spending more claims.
    if sum("design lock" in failed_note(c) or "design-lock fail" in failed_note(c) for c in failures) >= 2:
        return None
    phase_count = 0
    for c in history:
        if c.phase != "create_video" or (c.details or {}).get("origin") != recovery.POLICY:
            continue
        scope = (c.details or {}).get("requiredVideoAspectRatios")
        if scope in (["9:16"], ["16:9"]) and not set(scope).intersection(required):
            continue
        phase_count += 1
    capped = job.attempts >= job_limit(job) or phase_count >= phase_limit(job)
    if not capped and not release_hold:
        return None
    prior = marker(job)
    if prior and stamp(prior["atUtc"]) > now - RETRY_WINDOW:
        # One recovery wave per six hours, not a new command every sweep.
        # Preserve the original failure and attempt history.
        return None
    return {"policy": POLICY, "artworkSha256": job.artwork_sha256,
            "atUtc": now.isoformat(), "baselineJobAttempts": job.attempts,
            "jobClaimLimit": min(HARD_JOB_CLAIMS, max(BASE_JOB_CLAIMS,job.attempts+EXTRA_CLAIMS,
                                                     job_limit(job))),
            "phaseRecoveryLimit": min(HARD_JOB_CLAIMS,max(BASE_PHASE_CLAIMS,phase_count+EXTRA_CLAIMS,
                                                          phase_limit(job))),
            "requiredAspectRatiosAtAdmission": sorted(required),
            "priorFailureCommandId": failures[0].command_id if failures else None,
            "reason": "verified_other_ratio_needs_budget" if fresh_missing_ratio else
                      "recoverable_failure_budget_or_stale_non_safety_hold",
            "releaseWorkerHold": bool(release_hold),
            "priorRecovery": ({k:v for k,v in prior.items() if k!="priorRecovery"} if prior else None),
            "attemptCountersPreserved": True,"mediaPreserved": True}


def sweep(db,tenant,jobs,now,recovery,muse,cap=MAX_ADMISSIONS):
    if not enabled():
        return []
    admitted=[]
    for candidate in jobs:
        if len(admitted)>=cap:
            break
        if candidate.status!="pending" or not workflow.source_dispatch_allowed(candidate):
            continue
        history=recovery._history(db,tenant,candidate.listing_key)
        if not plan(db,tenant,candidate,history,now,muse,recovery):
            continue
        statement=select(CamMuseCommand).where(
            CamMuseCommand.tenant_id==tenant,CamMuseCommand.listing_key==candidate.listing_key,
            CamMuseCommand.status.in_(("pending","claimed")),
        ).order_by(CamMuseCommand.command_id)
        active=list(db.scalars(statement.with_for_update(skip_locked=True).execution_options(populate_existing=True)))
        row=recovery._lock_job(db,tenant,candidate.listing_key)
        if row is None:
            continue
        if {c.command_id for c in active}!={c.command_id for c in db.scalars(statement).all()}:
            continue
        history=recovery._history(db,tenant,row.listing_key)
        record=plan(db,tenant,row,history,now,muse,recovery)
        if not record:
            continue
        receipts={**(row.output_receipts or {}),KEY:record}
        if record["releaseWorkerHold"]:
            previous=skips.marker(row)
            released={**previous,"releasedAtUtc":now.isoformat(),"releasedBy":POLICY}
            receipts[skips.KEY]=released
            for c in active:
                old=(c.details or {}).get(skips.KEY)
                if isinstance(old,dict) and old.get("reportId")==previous.get("reportId"):
                    c.details={**c.details,skips.KEY:released}
        row.output_receipts=receipts
        row.updated_at=now
        admitted.append(row.listing_key)
    db.flush()
    return admitted


def contract():
    return {"policy":POLICY,"enabled":enabled(),"baseJobClaims":BASE_JOB_CLAIMS,
            "maxJobClaims":HARD_JOB_CLAIMS,"extraClaimsPerRecoveryWindow":EXTRA_CLAIMS,
            "recoveryWindowSeconds":int(RETRY_WINDOW.total_seconds()),
            "failureCooldownSeconds":int(FAILURE_COOLDOWN.total_seconds()),
            "visualQaRetryIsBounded":True,
            "instructions":"Retry ordinary historical upstream/storage/lease or visual QA failures only when CAM offers a current command. Preserve exact Native Master, valid banked media and saved ratios. Reuse a valid banked take before rendering again. Cosmetic framing and motion warnings should not require perfect output; keep print legible, correct garment, actual source identity and technical video validation. Do not report false PASS or bypass any provider refusal."}
