"""Multi-garment Pick options and sequential per-bundle state projection.

Supports 4 commercial apparel SKUs (C1717, G180, G185, G500) where each selected
garment runs sequentially as an atomic bundle:
  Bundle(G) = 10 Listing Images + 1 Vertical 9:16 Video + TikTok SEO Draft

C1717 preserves 100% of its historical entity_id, pack_id, Drive folder, and
video_asset_id contracts so existing Picked rows experience zero regressions.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
import hashlib
from typing import Any

from fastapi import HTTPException
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.modules.muse_bridge.model import CamMuseJob
from app.modules.processing.model import ProcessingJobModel
from .model import EtsySpyListingImage, EtsySpyPicked

VALID_GARMENTS: tuple[str, ...] = ("C1717", "G180", "G185", "G500")
VALID_GARMENTS_SET: frozenset[str] = frozenset(VALID_GARMENTS)
DEFAULT_GARMENTS: tuple[str, ...] = ("C1717",)
BUNDLE_OVERRIDES_KEY = "_cam_bundle_overrides_v1"

GARMENT_CATALOG: tuple[dict[str, Any], ...] = (
    {
        "code": "C1717",
        "label": "Comfort Colors 1717",
        "shortLabel": "C1717",
        "category": "tshirt",
        "subtitle": "Garment-Dyed Heavyweight Tee · 100% Ring-Spun Cotton",
        "previewUrl": "/garments/c1717.webp",
        "defaultSelected": True,
        "deliverables": {"images": 10, "videoCount": 1, "videoAspect": "9:16"},
    },
    {
        "code": "G180",
        "label": "Gildan 18000 Crewneck",
        "shortLabel": "G180",
        "category": "sweatshirt",
        "subtitle": "Heavy Blend Crewneck Sweatshirt · Unbranded Collar",
        "previewUrl": "/garments/g180.webp",
        "defaultSelected": False,
        "deliverables": {"images": 10, "videoCount": 1, "videoAspect": "9:16"},
    },
    {
        "code": "G185",
        "label": "Gildan 18500 Hoodie",
        "shortLabel": "G185",
        "category": "hoodie",
        "subtitle": "Heavy Blend Pullover Hoodie · Kangaroo Pouch Pocket",
        "previewUrl": "/garments/g185.webp",
        "defaultSelected": False,
        "deliverables": {"images": 10, "videoCount": 1, "videoAspect": "9:16"},
    },
    {
        "code": "G500",
        "label": "Gildan 5000 Classic Tee",
        "shortLabel": "G500",
        "category": "tshirt",
        "subtitle": "Heavy Cotton Classic Tee · Seamless Rib Collar",
        "previewUrl": "/garments/g500.webp",
        "defaultSelected": False,
        "deliverables": {"images": 10, "videoCount": 1, "videoAspect": "9:16"},
    },
)

GARMENT_BY_CODE: dict[str, dict[str, Any]] = {g["code"]: g for g in GARMENT_CATALOG}


def normalize_garment_code(value: Any, *, default: str = "C1717") -> str:
    from fastapi.params import Param

    if isinstance(value, Param):
        value = value.default
    if value is None or (isinstance(value, str) and not value.strip()):
        return default
    if not isinstance(value, str):
        raise HTTPException(422, "Invalid garment code")
    clean = value.strip().upper()
    if clean not in VALID_GARMENTS_SET:
        raise HTTPException(422, f"Unsupported garment code: {clean}")
    return clean


def normalize_garments(raw: Any, *, allow_none: bool = True) -> list[str]:
    if raw is None:
        if allow_none:
            return list(DEFAULT_GARMENTS)
        raise HTTPException(422, "Select at least 1 garment model")
    if not isinstance(raw, list) or not (1 <= len(raw) <= len(VALID_GARMENTS)):
        raise HTTPException(422, "Select between 1 and 4 garment models")
    seen: list[str] = []
    for item in raw:
        code = normalize_garment_code(item, default="")
        if code not in seen:
            seen.append(code)
    if not seen:
        raise HTTPException(422, "Select at least 1 garment model")
    return seen


def picked_garments(picked_row: Any) -> list[str]:
    raw = getattr(picked_row, "target_garments", None) if picked_row is not None else None
    if isinstance(raw, list):
        cleaned: list[str] = []
        for item in raw:
            if isinstance(item, str):
                code = item.strip().upper()
                if code in VALID_GARMENTS_SET and code not in cleaned:
                    cleaned.append(code)
        if cleaned:
            return cleaned
    return list(DEFAULT_GARMENTS)


def merge_target_garments(
    existing: list[str],
    requested: list[str],
    *,
    mode: str = "set",
    protected: set[str] | None = None,
) -> list[str]:
    """Merge or update target garments without dropping started/completed bundles."""
    clean_existing = [g for g in existing if g in VALID_GARMENTS_SET] or list(DEFAULT_GARMENTS)
    clean_requested = normalize_garments(requested, allow_none=False)
    locked = (protected or set()) & set(clean_existing)

    if mode == "append":
        merged = list(clean_existing)
        for sku in clean_requested:
            if sku not in merged:
                merged.append(sku)
        return merged

    if mode != "set":
        raise HTTPException(422, "mode must be set or append")

    merged = []
    for sku in clean_existing:
        if sku in locked and sku not in merged:
            merged.append(sku)
    for sku in clean_requested:
        if sku not in merged:
            merged.append(sku)
    if not merged:
        raise HTTPException(422, "Select at least 1 garment model")
    return merged


def plan_entity_id(listing_key: str, garment_code: str = "C1717") -> str:
    sku = normalize_garment_code(garment_code)
    return listing_key if sku == "C1717" else f"{listing_key}:{sku}"


def parse_plan_entity_id(entity_id: str) -> tuple[str, str]:
    text = str(entity_id or "").strip()
    if ":" in text:
        base, suffix = text.split(":", 1)
        sku = suffix.strip().upper()
        if sku in VALID_GARMENTS_SET:
            return base, sku
    return text, "C1717"


def tiktok_entity_id(listing_key: str, garment_code: str = "C1717") -> str:
    sku = normalize_garment_code(garment_code)
    return listing_key if sku == "C1717" else f"{listing_key}:{sku}"


def all_bundle_entity_ids(listing_key: str) -> list[str]:
    return [plan_entity_id(listing_key, sku) for sku in VALID_GARMENTS]


def pack_id_for(
    tenant_id: str,
    listing_key: str,
    design_sha: str,
    placement: str,
    garment_code: str = "C1717",
    protocol: str = "cam-picked-fleet-v2",
) -> str:
    sku = normalize_garment_code(garment_code)
    if sku == "C1717":
        token = "|".join((tenant_id, listing_key, design_sha, placement, protocol))
    else:
        token = "|".join((tenant_id, listing_key, sku, design_sha, placement, protocol))
    return "sp-" + hashlib.sha256(token.encode("utf-8")).hexdigest()[:40]


def video_folder_name(garment_code: str = "C1717") -> str:
    sku = normalize_garment_code(garment_code)
    return "video_ugc" if sku == "C1717" else f"video_ugc_{sku.lower()}"


def job_active_garment(muse_job: Any, picked_row: Any = None) -> str:
    if muse_job is None:
        return picked_garments(picked_row)[0] if picked_row is not None else "C1717"
    receipts = getattr(muse_job, "output_receipts", None)
    if isinstance(receipts, dict):
        raw = receipts.get("activeGarment")
        if isinstance(raw, str) and raw.strip().upper() in VALID_GARMENTS_SET:
            return raw.strip().upper()
    if picked_row is not None:
        gs = picked_garments(picked_row)
        has_top_video = isinstance(receipts, dict) and bool(
            receipts.get("drive_uploads") or receipts.get("videos")
        )
        if "C1717" not in gs and not has_top_video:
            return gs[0]
    return "C1717"


def garment_bundle_receipt(muse_job: Any, garment_code: str = "C1717") -> dict[str, Any]:
    """Return the scoped video receipt dictionary for a specific garment SKU."""
    sku = normalize_garment_code(garment_code)
    if muse_job is None:
        return {}
    receipts = muse_job.output_receipts if isinstance(muse_job.output_receipts, dict) else {}
    bundles = receipts.get("garment_bundles")
    archived = bundles.get(sku) if isinstance(bundles, dict) and isinstance(bundles.get(sku), dict) else {}
    current_active = job_active_garment(muse_job)
    if current_active == sku:
        merged = dict(archived)
        top_uploads = receipts.get("drive_uploads")
        if isinstance(top_uploads, dict) and top_uploads:
            arch_uploads = archived.get("drive_uploads") if isinstance(archived.get("drive_uploads"), dict) else {}
            merged["drive_uploads"] = {**arch_uploads, **top_uploads}
        for key in (
            "independentVideoReviewV33",
            "visual_qa",
            "sourceQaScopeRecheck",
            "camLinked",
            "videoRegeneration",
            "jencaVideoV1",
            "videos",
            "hero_sources",
        ):
            if key in receipts:
                merged[key] = receipts[key]
        if getattr(muse_job, "artwork_sha256", None):
            merged.setdefault("artworkSha256", muse_job.artwork_sha256)
        return merged
    return dict(archived)


def garment_has_verified_vertical_video(
    muse_job: Any,
    garment_code: str = "C1717",
    *,
    expected_artwork_sha: str | None = None,
) -> bool:
    rec = garment_bundle_receipt(muse_job, garment_code)
    uploads = rec.get("drive_uploads")
    if not isinstance(uploads, dict):
        return False
    v916 = uploads.get("9:16")
    if not (
        isinstance(v916, dict)
        and v916.get("storageVerified") is True
        and v916.get("storage_provider") == "google_drive_managed"
        and bool(v916.get("drive_file_id"))
        and bool(v916.get("drive_folder_id"))
    ):
        return False
    if expected_artwork_sha:
        rec_art = rec.get("artworkSha256") or getattr(muse_job, "artwork_sha256", None)
        if rec_art and rec_art != expected_artwork_sha:
            return False
    return True


def bundle_overrides(picked_row: Any) -> dict[str, dict[str, Any]]:
    draft = getattr(picked_row, "listing_idea_draft", None) if picked_row is not None else None
    if not isinstance(draft, dict):
        return {}
    meta = draft.get(BUNDLE_OVERRIDES_KEY)
    if not isinstance(meta, dict):
        return {}
    adv = meta.get("advanced")
    if not isinstance(adv, dict):
        return {}
    return {
        k: v
        for k, v in adv.items()
        if k in VALID_GARMENTS_SET and isinstance(v, dict)
    }


def record_bundle_advance(
    picked_row: Any,
    garment_code: str,
    *,
    reason: str = "operator_advance",
) -> dict[str, Any]:
    sku = normalize_garment_code(garment_code)
    draft = dict(picked_row.listing_idea_draft) if isinstance(picked_row.listing_idea_draft, dict) else {}
    meta = dict(draft.get(BUNDLE_OVERRIDES_KEY)) if isinstance(draft.get(BUNDLE_OVERRIDES_KEY), dict) else {}
    advanced = dict(meta.get("advanced")) if isinstance(meta.get("advanced"), dict) else {}
    entry = {
        "at": datetime.now(timezone.utc).isoformat(),
        "reason": str(reason or "operator_advance")[:120],
    }
    advanced[sku] = entry
    meta["advanced"] = advanced
    draft[BUNDLE_OVERRIDES_KEY] = meta
    picked_row.listing_idea_draft = draft
    return entry


def is_bundle_complete(
    sku: str,
    *,
    image_slots_by_sku: dict[str, set[int]],
    muse_job: Any,
    picked_row: Any = None,
    expected_artwork_sha: str | None = None,
) -> bool:
    if sku in bundle_overrides(picked_row):
        return True
    slots = image_slots_by_sku.get(sku, set())
    images_done = len(slots & set(range(1, 11))) >= 10
    if not images_done:
        return False
    return garment_has_verified_vertical_video(
        muse_job, sku, expected_artwork_sha=expected_artwork_sha
    )


def active_bundle_garment(
    picked_row: Any,
    *,
    image_slots_by_sku: dict[str, set[int]],
    muse_job: Any,
    expected_artwork_sha: str | None = None,
) -> str:
    garments = picked_garments(picked_row)
    for sku in garments:
        if not is_bundle_complete(
            sku,
            image_slots_by_sku=image_slots_by_sku,
            muse_job=muse_job,
            picked_row=picked_row,
            expected_artwork_sha=expected_artwork_sha,
        ):
            return sku
    return garments[-1]


def video_view_for_garment(
    muse_job: Any,
    garment_code: str = "C1717",
    *,
    listing_key: str | None = None,
) -> dict[str, Any]:
    """Project a garment-scoped Video UGC summary without mutating CamMuseJob."""
    sku = normalize_garment_code(garment_code)
    if muse_job is None:
        return {
            "garmentCode": sku,
            "status": "not_queued",
            "count": 0,
            "targetCount": 1,
            "targetAspectRatios": ["9:16"],
            "verticalReady": False,
            "videos": [],
        }

    current_active = job_active_garment(muse_job)
    is_current_job_garment = current_active == sku
    rec = garment_bundle_receipt(muse_job, sku)
    uploads = rec.get("drive_uploads")
    checked = uploads if isinstance(uploads, dict) else {}
    review = rec.get("independentVideoReviewV33")
    review = review if isinstance(review, dict) else {}
    art_sha = rec.get("artworkSha256") or (muse_job.artwork_sha256 if is_current_job_garment else None)
    lkey = listing_key or muse_job.listing_key
    suffix = "" if sku == "C1717" else f"?garment={sku}"

    videos: list[dict[str, Any]] = []
    for ratio, slug in (("9:16", "vertical"), ("16:9", "horizontal")):
        item = checked.get(ratio)
        if (
            not isinstance(item, dict)
            or item.get("storageVerified") is not True
            or item.get("storage_provider") != "google_drive_managed"
            or not item.get("drive_file_id")
            or not item.get("drive_folder_id")
        ):
            continue
        qa = "pending_review"
        if (
            art_sha
            and review.get("artworkSha256") == art_sha
            and isinstance(item.get("sha256"), str)
            and (review.get("reviewedVideoSha256ByAspect") or {}).get(ratio) == item["sha256"]
            and review.get("verdict") in ("pass", "hold")
        ):
            qa = review["verdict"]
        videos.append(
            {
                "aspectRatio": ratio,
                "garmentCode": sku,
                "sha256": item.get("sha256"),
                "url": f"/api/v1/etsy-spy/video-ugc/{lkey}/{slug}{suffix}",
                "posterUrl": f"/api/v1/etsy-spy/video-ugc/{lkey}/{slug}/poster/640{suffix}",
                "thumbnailUrl": f"/api/v1/etsy-spy/video-ugc/{lkey}/{slug}/poster/320{suffix}",
                "width": item.get("width"),
                "height": item.get("height"),
                "durationSeconds": item.get("durationSeconds"),
                "qaStatus": qa,
                "storageVerified": True,
                "creativePolicy": item.get("creativePolicy"),
            }
        )

    has_916 = any(v["aspectRatio"] == "9:16" for v in videos)
    has_169 = any(v["aspectRatio"] == "16:9" for v in videos)
    target_count = 2 if has_169 else 1

    if videos:
        state = "saved" if len(videos) == 2 else ("saved" if sku != "C1717" and has_916 else "partial")
    elif not is_current_job_garment:
        state = "not_queued"
    elif muse_job.status == "qa_hold":
        from app.modules.muse_bridge import source_auto_approval

        verdict = rec.get("visual_qa")
        unavailable = (
            not muse_job.artwork_sha256
            or not getattr(muse_job, "product_image_url", None)
            or (
                isinstance(verdict, dict)
                and verdict.get("verdict") == "fail"
                and not rec.get("sourceQaScopeRecheck")
            )
        )
        state = (
            "missing_source"
            if unavailable and source_auto_approval.enabled(getattr(muse_job, "tenant_id", None))
            else "qa_hold"
        )
    elif muse_job.status == "missing_source":
        state = "missing_source"
    elif muse_job.status == "claimed":
        state = "rendering"
    elif muse_job.status == "pending":
        state = "queued"
    elif muse_job.status == "submitted":
        state = "receipt_only"
    else:
        state = muse_job.status

    return {
        "garmentCode": sku,
        "status": state,
        "count": len(videos),
        "targetCount": target_count,
        "targetAspectRatios": ["9:16", "16:9"] if has_169 else ["9:16"],
        "verticalReady": has_916,
        "videos": videos,
        "contentQa": (
            (
                "hold"
                if any(v["qaStatus"] == "hold" for v in videos)
                else "pass"
                if all(v["qaStatus"] == "pass" for v in videos)
                else "pending_review"
            )
            if videos
            else None
        ),
        "camLinked": bool(len(videos) == 2 and rec.get("camLinked")),
        "missingAspectRatios": (
            []
            if (has_916 and target_count == 1)
            else [ratio for ratio in ("9:16", "16:9") if ratio not in {v["aspectRatio"] for v in videos}]
        ),
        "artworkSha256": art_sha,
        "regeneratingAspectRatios": [
            ratio
            for ratio in (rec.get("videoRegeneration") or {}).get("requiredVideoAspectRatios", [])
            if ratio not in {v["aspectRatio"] for v in videos}
        ],
    }


def project_picked_garment_bundles(
    db: Session,
    tenant_id: str,
    listing_keys: set[str],
    *,
    listing_image_badges: dict[str, list[dict[str, Any]]] | None = None,
    muse_jobs_by_key: dict[str, CamMuseJob] | None = None,
) -> dict[str, dict[str, Any]]:
    """Batch-project targetGarments, activeBundleGarment, and per-SKU summaries (0 N+1)."""
    if not listing_keys:
        return {}

    from . import picked_fleet as pf
    from .tiktok_skill import JOB_TYPE as TIKTOK_JOB_TYPE, project as project_tiktok

    picked_rows = {
        row.listing_key: row
        for row in db.scalars(
            select(EtsySpyPicked).where(
                EtsySpyPicked.tenant_id == tenant_id,
                EtsySpyPicked.listing_key.in_(listing_keys),
            )
        ).all()
    }

    if muse_jobs_by_key is None:
        muse_jobs_by_key = {
            job.listing_key: job
            for job in db.scalars(
                select(CamMuseJob).where(
                    CamMuseJob.tenant_id == tenant_id,
                    CamMuseJob.listing_key.in_(listing_keys),
                )
            ).all()
        }

    slots_map: dict[str, dict[str, set[int]]] = defaultdict(lambda: defaultdict(set))
    for lkey, sku, slot in db.execute(
        select(
            EtsySpyListingImage.listing_key,
            EtsySpyListingImage.garment_code,
            EtsySpyListingImage.slot,
        ).where(
            EtsySpyListingImage.tenant_id == tenant_id,
            EtsySpyListingImage.listing_key.in_(listing_keys),
            pf.active_image(tenant_id),
        )
    ).all():
        if isinstance(slot, int) and 1 <= slot <= 10:
            slots_map[lkey][sku].add(slot)

    candidate_eids: set[str] = set()
    for lkey in listing_keys:
        garments = picked_garments(picked_rows.get(lkey))
        for sku in set(garments) | set(slots_map.get(lkey, {}).keys()):
            candidate_eids.add(plan_entity_id(lkey, sku))

    plans_by_eid: dict[str, ProcessingJobModel] = {}
    if candidate_eids:
        for plan in db.scalars(
            pf.rows(tenant_id).where(ProcessingJobModel.entity_id.in_(candidate_eids))
        ).all():
            plans_by_eid[plan.entity_id] = plan

    from . import print_review
    review_keys = {parse_plan_entity_id(e)[0] for e, r in plans_by_eid.items()
                   if (r.payload_json or {}).get("qa", {}).get("1") and print_review.enabled(tenant_id, r.payload_json)}
    extractions = print_review.current_jobs(db, tenant_id, review_keys)
    tiktok_by_eid: dict[str, dict[str, Any]] = {}
    if candidate_eids:
        for job in db.scalars(
            select(ProcessingJobModel)
            .where(
                ProcessingJobModel.tenant_id == tenant_id,
                ProcessingJobModel.job_type == TIKTOK_JOB_TYPE,
                ProcessingJobModel.entity_id.in_(candidate_eids),
            )
            .order_by(desc(ProcessingJobModel.created_at), desc(ProcessingJobModel.id))
        ).all():
            tiktok_by_eid.setdefault(job.entity_id, project_tiktok(job))

    badges_lookup: dict[str, dict[str, dict[str, Any]]] = {}
    for lkey, badge_list in (listing_image_badges or {}).items():
        badges_lookup[lkey] = {
            str(b.get("garmentCode")): b for b in (badge_list or []) if isinstance(b, dict)
        }

    projections: dict[str, dict[str, Any]] = {}
    for lkey in listing_keys:
        prow = picked_rows.get(lkey)
        garments = picked_garments(prow)
        mjob = muse_jobs_by_key.get(lkey)
        sku_slots = slots_map.get(lkey, {})
        overrides = bundle_overrides(prow)

        expected_art = getattr(mjob, "artwork_sha256", None)
        active_sku = active_bundle_garment(
            prow,
            image_slots_by_sku=sku_slots,
            muse_job=mjob,
            expected_artwork_sha=expected_art,
        )
        all_done = all(
            is_bundle_complete(
                sku,
                image_slots_by_sku=sku_slots,
                muse_job=mjob,
                picked_row=prow,
                expected_artwork_sha=expected_art,
            )
            for sku in garments
        )

        video_by_garment: dict[str, dict[str, Any]] = {}
        tiktok_by_garment: dict[str, dict[str, Any]] = {}
        bundles_out: list[dict[str, Any]] = []

        for idx, sku in enumerate(garments):
            cat = GARMENT_BY_CODE[sku]
            eid = plan_entity_id(lkey, sku)
            plan = plans_by_eid.get(eid)
            plan_payload = plan.payload_json if plan and isinstance(plan.payload_json, dict) else {}
            plan_state = plan_payload.get("state")

            v_view = video_view_for_garment(mjob, sku, listing_key=lkey)
            video_by_garment[sku] = v_view

            t_view = tiktok_by_eid.get(
                tiktok_entity_id(lkey, sku),
                {"status": "not_queued", "draft_only": True, "garmentCode": sku},
            )
            t_view = {**t_view, "garmentCode": sku}
            tiktok_by_garment[sku] = t_view

            badge = badges_lookup.get(lkey, {}).get(sku, {})
            # A historical completion survives deliberate deletes. Only active
            # receipts count, even when a cached gallery badge still reports ten.
            img_count = len(sku_slots.get(sku, set()))
            if plan_state == "complete" and img_count < 10:
                plan_state = "review"
            v_ready = bool(v_view.get("verticalReady"))
            v_status = str(v_view.get("status") or "not_queued")
            is_overridden = sku in overrides
            done = is_bundle_complete(
                sku,
                image_slots_by_sku=sku_slots,
                muse_job=mjob,
                picked_row=prow,
                expected_artwork_sha=expected_art,
            )

            is_held = (
                plan_state == "review"
                or bool(plan_payload.get("print_pending"))
                or v_status in ("qa_hold", "failed", "missing_source")
            )
            if done and not is_overridden:
                b_state = "completed"
            elif is_overridden and (img_count >= 10 or img_count == 0):
                b_state = "advanced_override"
            elif sku == active_sku:
                if is_held:
                    b_state = "held"
                elif img_count >= 10:
                    b_state = "running_video"
                else:
                    b_state = "running_images"
            elif is_held:
                b_state = "held"
            elif img_count >= 10:
                b_state = "running_video"
            elif img_count > 0:
                b_state = "running_images"
            else:
                b_state = "queued"

            has_following_bundle = idx < len(garments) - 1
            can_advance = bool(
                sku == active_sku
                and not done
                and has_following_bundle
                and (is_held or img_count > 0)
            )

            bundles_out.append(
                {
                    "garmentCode": sku,
                    "label": cat["label"],
                    "shortLabel": cat["shortLabel"],
                    "category": cat["category"],
                    "order": idx + 1,
                    "state": b_state,
                    "isActive": bool(sku == active_sku and not all_done),
                    "isCompleted": bool(done and not is_overridden),
                    "advancedOverride": is_overridden,
                    "canAdvance": can_advance,
                    "imageCount": min(img_count, 10),
                    "imageTarget": 10,
                    "imagePlanState": plan_state,
                    "printReview": print_review.summary(print_review.inspect(
                        tenant_id, lkey, plan_payload, extractions.get(lkey)))
                        if 1 in sku_slots.get(sku, set()) and plan_payload.get("qa", {}).get("1") and print_review.enabled(tenant_id, plan_payload) else None,
                    "previewThumbnailUrl": badge.get("mainThumbnailUrl")
                    or badge.get("previewThumbnailUrl"),
                    "videoStatus": v_status,
                    "videoReady": v_ready,
                    "videoCount": 1 if v_ready else 0,
                    "videoTarget": 1,
                    "videoAspect": "9:16",
                    "tiktokStatus": t_view.get("status", "not_queued"),
                }
            )

        projections[lkey] = {
            "targetGarments": garments,
            "activeBundleGarment": active_sku,
            "garmentBundles": bundles_out,
            "videoUgcByGarment": video_by_garment,
            "tiktokListingByGarment": tiktok_by_garment,
        }

    return projections
