"""CAM-authoritative artwork and dispatch contract, not a new render gate.

An artwork review compares design and placement against the reference photo.
The C1717 constraint is for the generated wearer/hero and output video only.
Keep automatic source authorization separate from any visual verdict.
"""
from __future__ import annotations

import hashlib
import json
import os

POLICY = "CAM_MUSE_SERVER_DRIVEN_WORKFLOW_V1"
QA_SCOPE = "CAM_MUSE_ARTWORK_QA_SCOPE_V2"
CHECKS = ("sourceImageReviewed", "designMatchesSource", "originalTextPreserved",
          "transparentBackgroundChecked", "placementChecked")


def review_scope():
    return {
        "policy": QA_SCOPE,
        "sourcePhotoRole": "design_comparison_only",
        "sourceGarmentMustBeC1717": False,
        "sourceGarmentMismatchAloneIsFailure": False,
        "requiredArtworkChecks": list(CHECKS),
        "minimumConfidence": 0.95,
        "outputGarment": "C1717",
        "outputGarmentValidationStage": "generated_hero_and_final_video",
        "instructions": (
            "Review the exact Original Native Master PNG against the source "
            "product photo for artwork fidelity and placement. Source garments "
            "may be tees, sweatshirts, hoodies or other apparel. A non-C1717 "
            "source garment alone is NOT an artwork failure. Never copy that "
            "garment or source photo as the video start frame. The generated "
            "adult wearer must wear a C1717 short-sleeve tee. Genuine artwork, "
            "placement, rights, provider and output QA holds remain in force."
        ),
    }


ADVISORY_POLICY = "CAM_MUSE_ADVISORY_SOURCE_SCOPE_V1"
ADVISORY_KEY = "sourceQaAdvisory"


def advisory_enabled():
    return os.getenv("CAM_MUSE_ADVISORY_QA_ENABLED", "true").strip().lower() == "true"


def review_fingerprint(review):
    return hashlib.sha256(json.dumps(review,sort_keys=True,separators=(",",":"),
        ensure_ascii=False).encode()).hexdigest()


def advisory_admitted(job):
    receipts = getattr(job,"output_receipts",None) or {}
    review = receipts.get("visual_qa")
    marker = receipts.get(ADVISORY_KEY)
    from . import multi_placement
    if multi_placement.custom_binding(job) is not None:
        return True
    return bool(advisory_enabled() and isinstance(review,dict) and isinstance(marker,dict)
        and marker.get("policy")==ADVISORY_POLICY
        and marker.get("artworkSha256")==job.artwork_sha256==review.get("artwork_sha256")
        and review.get("verdict")=="fail"
        and marker.get("reviewSha256")==review_fingerprint(review)
        and marker.get("sourceImageFingerprint")==review_fingerprint(getattr(job,"product_image_url",None))
        and marker.get("artworkAssetPath")==getattr(job,"artwork_asset_path",None)
        and isinstance(marker.get("artworkAssetPath"),str)
        and marker["artworkAssetPath"].endswith("/original")
        and isinstance(review.get("checks"),dict)
        and all(review["checks"].get(k) is True for k in CHECKS))


def source_dispatch_allowed(job):
    from . import source_auto_approval
    if source_auto_approval.approved(job):
        return True
    review = (getattr(job,"output_receipts",None) or {}).get("visual_qa")
    return bool(isinstance(review,dict) and review.get("artwork_sha256")==job.artwork_sha256
        and (review.get("verdict")=="pass" or advisory_admitted(job)))


def artwork_qa(job):
    receipts = job.output_receipts if isinstance(job.output_receipts, dict) else {}
    review = receipts.get("visual_qa")
    matches = isinstance(review, dict) and bool(job.artwork_sha256) and (
        review.get("artwork_sha256") == job.artwork_sha256)
    from . import source_auto_approval
    automatic = source_auto_approval.approved(job)
    if automatic:
        status = "advisory"
    elif not isinstance(review, dict):
        status = "missing"
    elif not matches:
        status = "stale"
    elif review.get("verdict") == "fail":
        status = "advisory" if advisory_admitted(job) else "fail"
    elif review.get("verdict") == "pass":
        status = "pass"
    else:
        status = "invalid"
    scope_recheck = receipts.get("sourceQaScopeRecheck")
    from . import multi_placement
    adapted = multi_placement.custom_binding(job)
    return {
        "authority": "CAM",
        "status": status,
        "sourceVerdict": review.get("verdict") if matches else None,
        "dispatchAuthorized": source_dispatch_allowed(job),
        "sourceAdvisoryPolicy": (source_auto_approval.POLICY if automatic else
            multi_placement.VERSION if adapted else ADVISORY_POLICY if status == "advisory" else None),
        "sourceAutoApproved": automatic,
        **({"placementAdaptation": {"sourcePlacement": adapted["sourcePlacement"],
             "outputPlacement": adapted["placement"], "sourceVerdictPreserved": True,
             "operatorAuthorized": True, "omitSleeveArtwork": True}} if adapted else {}),
        "sourceScopeRecheckState": scope_recheck.get("state") if isinstance(scope_recheck, dict) else None,
        "artworkSha256": job.artwork_sha256,
        "reviewRecordMatchesCurrentSha": bool(matches),
        "reviewedAtUtc": review.get("reviewed_at") if matches else None,
        "scopePolicy": QA_SCOPE,
        "statusPath": f"/api/v1/muse-bridge/jobs/{job.listing_key}/artwork-qa",
        "statusIsNotLeaseOrRendererPermission": True,
        "duplicateLocalReviewRequired": False,
    }


def execution(job, phase, headers):
    """Only construct from a server-selected eligible or just-claimed phase."""
    qa = artwork_qa(job)
    return {
        "version": POLICY, "nextAction": phase, "authority": "CAM",
        "artworkQa": qa,
        "freshArtworkReviewRequired": phase == "review_artwork",
        "sourceGarmentMustBeC1717": False,
        "outputGarment": "C1717",
        "originalArtworkRequired": True,
        "commandClaimHeaders": headers,
        "perListingClaimBodyAuthoritative": True,
        "neverRegenerateVerifiedRatios": True,
        "visualQaMode": "advisory" if advisory_enabled() else "strict",
        "creativeWarningIsNotSourceOrIntegrityApproval": True,
        "instruction": (
            "Follow the returned phase. For create_video, sourceAutoApproved=true "
            "and dispatchAuthorized=true approve the pinned original for video without "
            "a separate artwork review. Otherwise use the existing CAM "
            "QA record; advisory with dispatchAuthorized=true is an explicit CAM source-scope or operator-approved custom-to-front adaptation disposition, not a QA pass. When placementAdaptation is present, preserve the exact Native Master but render its approved front-center output, never sleeve artwork. Missing local QA cache is not a blocker. For review_artwork "
            "read the artwork review contract; source garment is not an output QA gate. "
            "Use the exact videoJobClaim body and current headers. Do not infer "
            "additional proof requirements from legacy configuration. Claim is "
            "still checked by CAM. Use a valid banked take for the missing aspect before "
            "rendering it again. Treat minor creative/framing/lighting/motion differences "
            "as advisory, not a reason for repeated generation. Keep design identity, "
            "legibility, garment, technical output and storage checks. "
            "Respect real holds, cooldown and refusals."
        ),
    }


def config():
    return {
        "version": POLICY,
        "visualQaMode": "advisory" if advisory_enabled() else "strict",
        "sourceAdvisoryPolicy": ADVISORY_POLICY,
        "reviewScope": review_scope(),
        "qaStatusPathTemplate": "/api/v1/muse-bridge/jobs/{listingId}/artwork-qa",
        "discoveryPath": "/api/v1/muse-bridge/commands?limit=20",
        "perCommandField": "executionContract",
        "legacyReviewsEndpointIsPendingReviewQueue": True,
        "localQaCacheIsNotAuthority": True,
        "claimRevalidatesAllEligibility": True,
        "instructions": (
            "Use one /commands discovery feed, not a join with /reviews or "
            "/video-work. Treat the CAM-selected phase as authoritative for "
            "workflow routing, not as permission to bypass renderer or safety gates. "
            "A missing item in /reviews does not mean missing QA. Read artworkQa "
            "or its statusPath instead. Keep one active renderer; refresh after "
            "each completion; honor actual provider cooldown. Only render the "
            "missing ratios in the exact claimed job contract."
        ),
    }
