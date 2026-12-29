"""AI Redesign & Eligible Extraction bridge between Amazon Spy ASINs and CAM Image Extension.

Maps 10-char Parent ASINs bijectively to 18-digit numeric redesign listing keys (`98...`)
so unpicked Amazon Eligible listings participate seamlessly in on-demand Eligible design
extraction (reusing completed designs upon `Pick`), while C1717/G180/G500 10-image mockup
generation and TikTok Skill generation execute strictly for Picked items.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
import re
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.modules.etsy_spy.design_artifacts import latest_designs_for_listing
from app.modules.etsy_spy.extraction import (
    EXTRACTION_JOB_TYPE,
    cancel_pending_extractions,
    create_extraction_on_pick,
    extraction_enabled,
)
from app.modules.etsy_spy.listing_images import _display_rows, listing_badges
from app.modules.etsy_spy.model import EtsySpyListingImage, EtsySpyPicked
from app.modules.processing.model import ProcessingJobModel
from .model import AmazonSpyListing

ASIN_RE = re.compile(r"^[A-Z0-9]{10}$")
REDESIGN_KEY_RE = re.compile(r"^98[0-3][0-9]{15}$")
_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_MAX_ASIN_VALUE = 36**10


@dataclass(frozen=True)
class VirtualRedesignListing:
    """Immutable adapter satisfying create_extraction_on_pick & picked_fleet."""

    listing_key: str
    title: str
    metadata_json: dict[str, Any]


def asin_to_redesign_key(asin: str) -> str:
    clean = str(asin or "").strip().upper()
    if not ASIN_RE.fullmatch(clean):
        raise ValueError("Invalid 10-character Amazon ASIN")
    return f"98{int(clean, 36):016d}"


def redesign_key_to_asin(redesign_key: str) -> str | None:
    text_key = str(redesign_key or "").strip()
    if not REDESIGN_KEY_RE.fullmatch(text_key):
        return None
    value = int(text_key[2:], 10)
    if value < 0 or value >= _MAX_ASIN_VALUE:
        return None
    chars: list[str] = []
    for _ in range(10):
        value, rem = divmod(value, 36)
        chars.append(_ALPHABET[rem])
    return "".join(reversed(chars))


def virtual_listing_for_amazon(row: AmazonSpyListing, redesign_key: str | None = None) -> VirtualRedesignListing:
    key = redesign_key or asin_to_redesign_key(row.listing_key)
    meta = dict(row.metadata_json) if isinstance(row.metadata_json, dict) else {}
    fallback_gallery_url = next(
        (
            u
            for u in (meta.get("imageUrls") if isinstance(meta.get("imageUrls"), list) else [])
            if isinstance(u, str) and u.strip()
        ),
        None,
    )
    if row.full_image_url:
        meta["fullImageUrl"] = row.full_image_url
    elif fallback_gallery_url and not meta.get("fullImageUrl"):
        meta["fullImageUrl"] = fallback_gallery_url
    if row.thumbnail_url:
        meta["thumbnailUrl"] = row.thumbnail_url
    elif (row.full_image_url or fallback_gallery_url) and not meta.get("thumbnailUrl"):
        meta["thumbnailUrl"] = row.full_image_url or fallback_gallery_url
    meta["marketplace"] = "amazon"
    meta["amazonAsin"] = row.listing_key
    return VirtualRedesignListing(
        listing_key=key,
        title=row.title or row.design_phrase or row.listing_key,
        metadata_json=meta,
    )


def enqueue_amazon_picked_redesign(
    db: Session,
    tenant_id: str,
    listing: AmazonSpyListing,
    picked_at: datetime,
    *,
    garments: list[str] | None = None,
) -> tuple[str, ProcessingJobModel | None]:
    """Bridge an explicitly Picked Amazon listing into Picked AI Redesign."""
    from app.modules.etsy_spy.garment_bundles import (
        merge_target_garments,
        normalize_garments,
        picked_garments,
    )

    target_garments = normalize_garments(garments)
    redesign_key = asin_to_redesign_key(listing.listing_key)
    bridged = db.get(EtsySpyPicked, (tenant_id, redesign_key))
    if bridged is None:
        bridged = EtsySpyPicked(
            tenant_id=tenant_id,
            listing_key=redesign_key,
            picked_at=picked_at,
            target_garments=target_garments,
        )
        db.add(bridged)
        db.flush()
    elif garments is not None:
        bridged.target_garments = merge_target_garments(
            picked_garments(bridged), target_garments, mode="append"
        )
        db.flush()
    virtual_listing = virtual_listing_for_amazon(listing, redesign_key)
    job = create_extraction_on_pick(
        db,
        tenant_id,
        virtual_listing,  # type: ignore[arg-type]
        picked_at,
        source_scope="picked",
    )
    return redesign_key, job


def cancel_amazon_unpicked_redesign(db: Session, tenant_id: str, asin: str) -> None:
    """Remove Picked redesign membership and cancel any unfinished extraction job."""
    redesign_key = asin_to_redesign_key(asin)
    bridged = db.get(EtsySpyPicked, (tenant_id, redesign_key))
    if bridged is not None:
        db.delete(bridged)
    cancel_pending_extractions(db, tenant_id, redesign_key)


def project_amazon_picked_redesign(
    db: Session,
    tenant_id: str,
    asin_to_key: dict[str, str],
    *,
    default_unqueued_status: str = "queued_on_worker",
) -> dict[str, dict[str, Any]]:
    """Batch-read extraction status, separated Design PNGs, and 10-slot redesign gallery."""
    if not asin_to_key:
        return {}
    rkeys = set(asin_to_key.values())

    jobs_by_rkey: dict[str, list[ProcessingJobModel]] = defaultdict(list)
    for job in db.scalars(
        select(ProcessingJobModel)
        .where(
            ProcessingJobModel.tenant_id == tenant_id,
            ProcessingJobModel.job_type == EXTRACTION_JOB_TYPE,
            ProcessingJobModel.entity_type == "etsy_listing",
            ProcessingJobModel.entity_id.in_(rkeys),
            ProcessingJobModel.cancellation_requested.is_(False),
        )
        .order_by(desc(ProcessingJobModel.created_at), desc(ProcessingJobModel.id))
    ):
        jobs_by_rkey[job.entity_id].append(job)

    badges_by_rkey = listing_badges(db, tenant_id, rkeys)

    saved_images = list(
        db.scalars(
            select(EtsySpyListingImage)
            .where(
                EtsySpyListingImage.tenant_id == tenant_id,
                EtsySpyListingImage.listing_key.in_(rkeys),
            )
            .order_by(
                EtsySpyListingImage.created_at.desc(),
                EtsySpyListingImage.pack_id.desc(),
                EtsySpyListingImage.slot.asc(),
            )
        )
    )
    visible_images = _display_rows(db, tenant_id, saved_images)
    slots_by_rkey: dict[str, list[dict[str, Any]]] = defaultdict(list)
    seen_slots: set[tuple[str, str, int]] = set()
    for img in visible_images:
        slot_id = (img.listing_key, img.pack_id, img.slot)
        if slot_id in seen_slots:
            continue
        seen_slots.add(slot_id)
        slots_by_rkey[img.listing_key].append(
            {
                "packId": img.pack_id,
                "slot": img.slot,
                "garmentCode": img.garment_code,
                "placement": img.placement,
                "thumbnailUrl": f"/api/v1/etsy-spy/listing-images/{img.pack_id}/{img.slot}/thumbnail?v={img.thumbnail_sha256[:12]}",
                "originalUrl": f"/api/v1/etsy-spy/listing-images/{img.pack_id}/{img.slot}/original?v={img.output_sha256[:12]}",
                "nativeWidth": img.native_width,
                "nativeHeight": img.native_height,
            }
        )

    enabled = extraction_enabled()
    projected: dict[str, dict[str, Any]] = {}
    for asin, rkey in asin_to_key.items():
        history = jobs_by_rkey.get(rkey, [])
        designs = latest_designs_for_listing(history)
        if history:
            latest = history[0]
            data_json = latest.payload_json if isinstance(latest.payload_json, dict) else {}
            result = data_json.get("result") if isinstance(data_json.get("result"), dict) else {}
            source_review = data_json.get("source_review")
            watermark_hold = (
                isinstance(source_review, dict)
                and source_review.get("reason") == "watermark_protected_source"
            )
            status = (
                "watermark_hold"
                if watermark_hold
                else ("ready" if designs else (result.get("status") or latest.status))
            )
            extraction_info = {
                "job_id": latest.id,
                "status": status,
                "job_status": latest.status,
                "design_count": len(designs),
                "manual_qa_required": True,
            }
        else:
            extraction_info = {
                "job_id": None,
                "status": default_unqueued_status if enabled else "disabled",
                "job_status": None,
                "design_count": 0,
                "manual_qa_required": True,
            }
        slots = sorted(slots_by_rkey.get(rkey, []), key=lambda s: int(s["slot"]))
        projected[asin] = {
            "redesignListingKey": rkey,
            "extraction": extraction_info,
            "designs": designs,
            "listingImages": badges_by_rkey.get(rkey, []),
            "listingImageSlots": slots,
        }
    return projected
