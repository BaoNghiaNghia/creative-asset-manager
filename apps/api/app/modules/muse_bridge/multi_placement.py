"""CAM Video Multi-Placement V2: pure, read-only review preparation.
No render permission, QA pass, lease, or storage write is granted by this module.
Production claim and legacy renderer contracts are not changed by planning.
"""
from __future__ import annotations
import hashlib
import json
import re

VERSION = "CAM_VIDEO_MULTI_PLACEMENT_V2"
SUPPORTED = {"back", "left_chest"}
CUSTOM = {"other", "hem", "neck", "right_chest"}
SLEEVE = {"sleeve", "left_sleeve", "right_sleeve", "sleeve_unspecified", "long_sleeve"}
SHA = re.compile(r"^[a-f0-9]{64}$")
ID = re.compile(r"^[a-f0-9]{24}$")
JOB = re.compile(r"^[a-f0-9-]{36}$")
LISTING = re.compile(r"^[0-9]{5,20}$")
IDENTITY_CHECKS = ("sourceImageReviewed", "designMatchesSource",
                   "originalTextPreserved", "transparentBackgroundChecked")

def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
        ensure_ascii=False).encode()).hexdigest()

def result(row, reason, **extra):
    return {"listingId": row["listing"], "state": reason,
            "renderAuthorized": False, **extra}

def plan(row):
    """Select the exact current Native Master, never a substitute artwork."""
    if row["status"] != "qa_hold" or row["source_state"] != "qa_hold":
        return result(row, "not_review_hold")
    r = row.get("receipts") or {}
    if (row.get("blocked") or r.get("museSkipReconciliation")
            or r.get("videoCapabilityHold") or r.get("automationSoftHold")):
        return result(row, "explicit_hold")
    if (row.get("attempts") or row.get("leased") or row.get("active_command")
            or r.get("drive_uploads") or r.get("hero_sources") or r.get("videos")):
        return result(row, "active_or_prior_media")
    listing, job_id, source_sha, art_sha = (row["listing"], row.get("extract_id"),
        row.get("source_sha"), row.get("artwork_sha"))
    source_url = row.get("source_url")
    if (not LISTING.fullmatch(listing) or not JOB.fullmatch(job_id or "")
            or not SHA.fullmatch(source_sha or "") or not SHA.fullmatch(art_sha or "")
            or not isinstance(source_url, str) or not source_url.startswith("https://")
            or source_url != row.get("review_source_url") or row.get("extract_status") != "completed"):
        return result(row, "current_source_unverified")
    assets = [a for a in (row.get("assets") or []) if isinstance(a, dict)
              and a.get("artwork_kind") == "native_master_v2"
              and a.get("method") == "imagegen" and a.get("source_sha256") == source_sha
              and ID.fullmatch(a.get("id") or "")]
    matches = [a for a in assets if a.get("output_sha256") == art_sha]
    if len(matches) != 1:
        return result(row, "current_master_missing_or_ambiguous")
    asset = matches[0]
    recorded = asset.get("position")
    inventory = asset.get("inventory_v3") or {}
    regions = [recorded, asset.get("region"), asset.get("placement_region"),
               inventory.get("region") if isinstance(inventory, dict) else None]
    if any(isinstance(x, str) and x in SLEEVE for x in regions):
        return result(row, "sleeve_omitted_c1717", sourceArtworkSha256=art_sha,
                      preserveNativeMaster=True, outputPlacement=None)
    qa = r.get("visual_qa")
    prior = None
    if qa:
        pr = qa.get("placement_review") or {}
        if (qa.get("artwork_sha256") != art_sha or qa.get("reviewer") != "muse"
                or qa.get("verdict") != "fail" or not all(
                    (qa.get("checks") or {}).get(k) is True for k in IDENTITY_CHECKS)
                or type(qa.get("confidence")) not in (int, float)
                or not .95 <= qa["confidence"] <= 1):
            return result(row, "genuine_or_unverified_qa_hold")
        observed = pr.get("observedPlacement")
        expected_id = hashlib.sha256(json.dumps(
            ["CAM_NATIVE_PLACEMENT_REVIEW_V1", job_id, asset["id"], art_sha, source_url],
            separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
        if (pr.get("policy") != "CAM_NATIVE_PLACEMENT_REVIEW_V1"
                or pr.get("jobId") != job_id or pr.get("assetId") != asset["id"]
                or pr.get("placementReviewId") != expected_id):
            return result(row, "prior_review_binding_unverified")
        if observed in SLEEVE:
            return result(row, "sleeve_omitted_c1717", sourceArtworkSha256=art_sha,
                          preserveNativeMaster=True, outputPlacement=None)
        if observed in CUSTOM:
            if recorded not in CUSTOM | {"unknown", "front"}:
                return result(row, "placement_unsupported_or_conflicting")
        elif observed not in SUPPORTED or recorded not in ("unknown", observed):
            return result(row, "placement_unsupported_or_conflicting")
        source_placement = observed
        prior = digest(qa)
    else:
        if recorded not in SUPPORTED | CUSTOM:
            return result(row, "placement_not_confirmed")
        source_placement = recorded
    # Operator policy: adapt non-sleeve custom artwork to center front.
    # An ambiguous other still needs a genuine review that excludes sleeves.
    adapted = source_placement in CUSTOM
    placement = "front_center" if adapted else source_placement
    binding = {"policy": VERSION, "listingId": listing, "artworkSha256": art_sha,
        "sourceSha256": source_sha, "sourceUrlFingerprint": digest(source_url),
        "nativeJobId": job_id, "nativeAssetId": asset["id"], "placement": placement,
        "sourcePlacement": source_placement, "placementAdaptation": "custom_to_front_center" if adapted else "preserve",
        "omitSleeveArtwork": True, "priorReviewFingerprint": prior}
    rear = placement == "back"
    side = ("front-facing adult; print centered on the front chest" if adapted else
        "back-facing adult; camera sees the rear shirt panel throughout" if rear else
        "front-facing adult; small print on the wearer's LEFT chest (viewer right in straight-on view)")
    geometry = ("Adapt the original non-sleeve custom artwork to the front center. "
                "Nominal collar-to-top-of-ink 150 mm, minimum hem clearance 50 mm; "
                "preserve approved ink proportions without redrawing. Do not print sleeve artwork."
        if adapted else "Match the source's back-panel ink proportion and vertical placement. "
                "Do not move artwork to the front or mirror it." if rear else
                "Match the small source chest logo proportion and offset from centerline. "
                "Do not enlarge it to a full-front print or use a centered 150 mm rule.")
    hero = ("Photorealistic adult wearing Comfort Colors C1717 short-sleeve tee and trousers; "
        + side + ". " + geometry + " Use exact supplied Native Master ink; no added text. "
        "Frame the whole shirt and print, natural proportions and light. No occluding arms or props.")
    motion = ("Animate only the supplied approved hero with a small in-place posture shift. "
        "Fixed camera, lighting, background, garment, artwork and print position. "
        "No turn exposing a different panel, zoom, mirror, morph or obstruction.")
    return result(row, "fresh_comparative_review_required",
        binding=binding, contractSha256=digest(binding),
        review={"requiredObservedPlacement": source_placement, "outputPlacement": placement,
                "confirmSourceIsNotSleeve": adapted, "minimumConfidence": .95,
                "requiredChecks": list(IDENTITY_CHECKS) + ["placementChecked"],
                "preservePriorVerdict": True, "noAutomaticPass": True},
        renderPlan={"garmentSku": "C1717", "placement": placement,
            "requiredWorkerContract": VERSION, "physicalCalibrationVerified": False,
            "heroPromptByAspect": {x: f"{x} lifestyle still. {hero}" for x in ("9:16","16:9")},
            "motionPrompt": motion, "verticalFirst": True, "preserveVerifiedRatios": True,
            "relativeFolder": f"listing_{listing}/design_{art_sha[:16]}_{'front' if adapted else placement}/video_ugc",
            "mode": "staging_only_no_dispatch"})

PILOTS = {"back": "4345257487", "left_chest": "4398161633", "front_center": "4499441227"}
PLAN_PATH = "/api/v1/muse-bridge/multi-placement/plans"

def contract():
    """Additive discovery only. Older runners keep their exact existing contract."""
    return {
        "version": VERSION, "available": True,
        "mode": "review_preparation_and_exact_custom_front_pilots",
        "renderDispatchEnabled": False, "workerAdoptionVerified": False,
        "legacyFrontAdaptationEnabled": True,
        "legacyFrontAdaptationPilotListings": sorted(CUSTOM_FRONT_PILOTS),
        "nonFrontDispatchEnabled": False,
        "garmentSku": "C1717",
        "sourceToOutput": {
            "front_center": "front_center", "back": "back",
            "left_chest": "left_chest", "right_chest": "front_center",
            "other": "front_center", "hem": "front_center", "neck": "front_center",
            "left_sleeve": None, "right_sleeve": None, "sleeve": None,
            "sleeve_unspecified": None, "unknown": "review_required",
        },
        "preserveNativeMaster": True, "omitSleeveArtwork": True,
        "customRequiresNonSleeveSourceConfirmation": True,
        "frontCenterNominalGapMm": 150, "frontCenterGapToleranceMm": 5,
        "minimumHemClearanceMm": 50, "physicalMeasurementRequiresEvidence": True,
        "pilotListings": dict(PILOTS), "plansPath": PLAN_PATH,
        "planIsNotClaimOrQaApproval": True, "preserveVerifiedRatios": True,
        "instructions": (
            "Read plans only to prepare V2 compatibility and comparative review. "
            "The render plan and proposed storage path are not live claim/upload contracts. "
            "Never render or submit a V2 plan until CAM supplies an actual owned claim "
            "and the matching live render/upload contract. Preserve original source evidence; "
            "do not turn prior FAIL into PASS, transfer sleeve art to the chest, or retry provider refusals. "
            "Existing front-center automation continues under its unchanged per-job contract."
        ),
    }

def prepare(db, tenant, job):
    """Resolve the latest generation using the same tenant scope as CAM.
    Read-only: all mutations remain in the existing queue and lease paths.
    """
    from sqlalchemy import select
    from app.modules.processing.model import ProcessingJobModel as P
    from app.modules.etsy_spy.extraction import EXTRACTION_JOB_TYPE
    from app.modules.etsy_spy.service import verified_image_url
    from .model import CamMuseCommand as C
    from .production_recovery import hard_history
    from . import skip_reconciliation as skips

    latest = db.scalar(select(P).where(
        P.tenant_id == tenant, P.entity_type == "etsy_listing",
        P.entity_id == job.listing_key, P.job_type == EXTRACTION_JOB_TYPE,
        P.cancellation_requested.is_(False), P.status != "failed",
    ).order_by(P.created_at.desc(), P.id.desc()).limit(1))
    # All command history participates in genuine provider/operator hold detection.
    history = db.scalars(select(C).where(C.tenant_id == tenant,
        C.listing_key == job.listing_key)).all()
    payload = latest.payload_json if latest and isinstance(latest.payload_json, dict) else {}
    source = payload.get("source")
    source_url = verified_image_url(source.get("url")) if isinstance(source, dict) else None
    extraction = payload.get("result")
    source_sha = extraction.get("source_sha256") if isinstance(extraction, dict) else None
    view = plan({
        "listing": job.listing_key, "status": job.status, "source_state": job.source_state,
        "attempts": job.attempts,
        "leased": bool(job.lease_hash or job.lease_expires_at),
        "active_command": any(c.status in ("pending", "claimed") for c in history),
        "blocked": hard_history(history) or skips.active(job),
        "artwork_sha": job.artwork_sha256,
        "review_source_url": job.product_image_url,
        "receipts": job.output_receipts if isinstance(job.output_receipts, dict) else {},
        "extract_id": latest.id if latest else None,
        "extract_status": latest.status if latest else None,
        "source_sha": source_sha, "source_url": source_url,
        "assets": payload.get("design_assets") if isinstance(payload.get("design_assets"), list) else [],
    })
    if view.get("binding"):
        view["sourceImageUrl"] = source_url
        view["artworkUrl"] = (PLAN_PATH + "/" + job.listing_key +
            "/artwork?contract_sha256=" + view["contractSha256"])
        view["artworkSource"] = {"expectedSha256": job.artwork_sha256,
            "variant": "original", "reviewOnly": True}
        view["pilotCandidate"] = PILOTS.get(view["binding"]["placement"]) == job.listing_key
    return view

# User-authorized pilot adaptation of two already compared, lower-right
# FRONT body prints. Exact current plan SHA binds source URL/bytes, artwork,
# immutable asset ID and genuine review. Do not generalize this approval to
# unreviewed "other", different SHA, sleeves, other tenants or future jobs.
CUSTOM_KEY = "customPlacementAdaptationV2"
CUSTOM_FRONT_PILOTS = {
    "4499441227": "3b4340fbcbbb397a4f94100f6bbba1264614b4c4d28ffd68a26c85242f4dd9a6",
    "4518343741": "d01216585d633665ec01121b1eff7d672151de8141c0b952bedce6924a1d0c01",
}
PILOT_TENANT = "creative-assets-prod"


def custom_binding(job):
    """Verify the separate adaptation disposition without rewriting prior QA."""
    r = getattr(job, "output_receipts", None) or {}
    marker = r.get(CUSTOM_KEY) if isinstance(r, dict) else None
    if not isinstance(marker, dict) or getattr(job, "tenant_id", None) != PILOT_TENANT:
        return None
    binding = marker.get("binding")
    qa = r.get("visual_qa")
    if not isinstance(binding, dict) or not isinstance(qa, dict):
        return None
    contract_sha = CUSTOM_FRONT_PILOTS.get(job.listing_key)
    if (not contract_sha or marker.get("policy") != VERSION
            or marker.get("contractSha256") != contract_sha or digest(binding) != contract_sha
            or binding.get("listingId") != job.listing_key
            or binding.get("artworkSha256") != job.artwork_sha256
            or binding.get("sourceUrlFingerprint") != digest(job.product_image_url)
            or binding.get("priorReviewFingerprint") != digest(qa)
            or binding.get("sourcePlacement") != "other"
            or binding.get("placement") != "front_center"
            or binding.get("placementAdaptation") != "custom_to_front_center"
            or binding.get("omitSleeveArtwork") is not True
            or qa.get("verdict") != "fail"
            or qa.get("artwork_sha256") != job.artwork_sha256
            or qa.get("reviewer") != "muse"
            or not all((qa.get("checks") or {}).get(k) is True
                       for k in IDENTITY_CHECKS + ("placementChecked",))
            or marker.get("sourceNonSleeveConfirmed") is not True
            or marker.get("sourceVerdict") != "fail"
            or job.artwork_asset_path != (
                "/api/v1/etsy-spy/image-agents/designs/" + binding["nativeJobId"] +
                "/" + binding["nativeAssetId"] + "/original")):
        return None
    return binding


def admit_custom_front(job, view, now):
    """Only the exact two approved Custom front adaptations; no QA fabrication."""
    binding = view.get("binding")
    expected = CUSTOM_FRONT_PILOTS.get(job.listing_key)
    r = getattr(job, "output_receipts", None) or {}
    qa = r.get("visual_qa") or {}
    if (getattr(job, "tenant_id", None) != PILOT_TENANT or not expected
            or job.status != "qa_hold" or job.source_state != "qa_hold"
            or job.attempts or job.lease_hash or job.lease_expires_at
            or r.get("drive_uploads") or r.get("videos") or r.get("hero_sources")
            or r.get(CUSTOM_KEY)
            or view.get("state") != "fresh_comparative_review_required"
            or not isinstance(binding, dict) or digest(binding) != expected
            or view.get("contractSha256") != expected
            or binding.get("sourcePlacement") != "other"
            or binding.get("placement") != "front_center"
            or binding.get("priorReviewFingerprint") != digest(qa)
            or not all((qa.get("checks") or {}).get(k) is True
                       for k in IDENTITY_CHECKS + ("placementChecked",))
            or qa.get("verdict") != "fail"):
        return False
    # Exact bound worker notes previously inspected: the ink is on the
    # lower-right FRONT BODY, not a sleeve. User approved relocation to
    # front center. This is an output adaptation, not a new source QA pass.
    marker = {"policy": VERSION, "binding": binding, "contractSha256": expected,
              "sourceNonSleeveConfirmed": True, "sourceVerdict": "fail",
              "independentVisualQaPassed": False,
              "reason": "operator_authorized_custom_front_relocation",
              "approvedAtUtc": now.isoformat()}
    job.output_receipts = {**r, CUSTOM_KEY: marker}
    job.artwork_asset_path = ("/api/v1/etsy-spy/image-agents/designs/" +
        binding["nativeJobId"] + "/" + binding["nativeAssetId"] + "/original")
    job.source_state = "ready_for_muse"
    job.status = "pending"
    job.updated_at = now
    return True


def sweep_custom_front(db, tenant, jobs, now, queue):
    """Reuse existing recovery transaction/queue, never a separate scheduler."""
    from . import latest_artwork
    if tenant != PILOT_TENANT:
        return []
    admitted = []
    for job in jobs:
        if job.listing_key not in CUSTOM_FRONT_PILOTS or job.status != "qa_hold":
            continue
        row = queue._lock_job(db, tenant, job.listing_key)
        if row is None or not latest_artwork.current(db, tenant, row, fresh=True):
            continue
        view = prepare(db, tenant, row)
        if admit_custom_front(row, view, now):
            admitted.append(row.listing_key)
    return admitted
