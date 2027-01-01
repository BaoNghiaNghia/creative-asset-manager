"""CAM dispatch of individual Picked roles. No image bytes in the queue.

Only immutable gallery receipts count. A preparation lease is transferable,
but a committed Send belongs to its original worker until receipt or review.
"""
from __future__ import annotations

import hashlib
import os
import re
import secrets

from . import picked_backfill as backfill
from . import picked_neck as neck, print_review as prints
from . import picked_main_anchor as anchor
from collections import Counter, defaultdict
from datetime import timedelta, timezone
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, func

from app.modules.processing.model import ProcessingJobModel as Job
from . import picked_colors as colors10
from .design_artifacts import project_design_assets
from .extension_observations import projection
from .extraction import EXTRACTION_JOB_TYPE, create_extraction_on_pick, lock_extraction_queue
from .model import (EtsySpyPicked as Picked, EtsySpyListing as Listing,
                    EtsySpyListingImage as Image, EtsySpyListingImageDeletion as Deleted, utcnow)
from .sms_listing_idea_lifecycle import render_allowed

KIND = "etsy_picked_fleet_v2"
PLAN = "etsy_picked_role_plan"
ROSTER = "etsy_picked_worker"
SEND = "etsy_picked_dispatch"
RECOVERY = "etsy_picked_recovery"
ORDER = (1, 2, 4, 5, 6, 7, 8, 9, 10, 3)
SHA = re.compile("[a-f0-9]{64}")
ID = re.compile("[0-9]{5,20}")
FENCE = "pickedFleetV2"
PROTOCOL = "cam-picked-fleet-v2"
VISUAL = "C1717_SOURCE_V4"
SKILL_ONLY = "C1717_SKILL_ONLY_V1"
VISUAL_SOURCES = frozenset({1, 4, 5, 6, 7})


class Command(BaseModel):
    anchor_version: Literal[0, 1] = 0
    model_config = ConfigDict(extra="forbid", strict=True)
    visual_policy: Literal["", "C1717_SOURCE_V4"] = ""
    render_policy: Literal["", "C1717_SKILL_ONLY_V1"] = ""
    op: Literal["scan", "claim", "start", "defer", "status", "offer", "confirm", "capacity", "colors", "empty_role"]
    skill_only: bool = False
    quota_signal: Literal["", "CAM_limited", "CAM_no_credits"] = ""
    empty_reason: Literal["", "reference_conflict", "unverified", "reference_missing", "policy",
                          "generation_error", "tool_unavailable", "text_only", "empty_response",
                          "qa_without_image", "quota_exhausted"] = ""
    evidence: str = Field(default="", pattern=r"^([0-9a-f]{64})?$")
    colors: list[colors10.Report] = Field(default_factory=list, max_length=12)
    apply_colors: bool = False
    availability: Literal["", "ready", "quota", "busy", "paused"] = ""
    routing_reason: Literal["", "routing_unknown", "login_required", "cooldown", "review", "stale"] = ""
    remaining: int | None = Field(default=None, ge=1, le=100)
    retry_seconds: int = Field(default=0, ge=0, le=604800)
    listing: str = Field(default="", pattern=r"^([0-9]{5,20})?$")
    garment_code: Literal["", "C1717", "G180", "G185", "G500"] = ""
    ticket: str = Field(default="", pattern=r"^([0-9a-f]{48})?$")
    child: str = Field(default="", pattern=r"^(sg-[a-f0-9]{40})?$")
    reason: Literal["", "busy", "source_check", "missing_reference", "qa_hold", "unconfirmed"] = ""
    # Never turn a local output count into a remote receipt.
    local: list[str] = Field(default_factory=list, max_length=5000)
    offers: dict[str,str] = Field(default_factory=dict,max_length=100)
    active: list[str] = Field(default_factory=list, max_length=5000)


def require(ok, why="picked_scope_changed"):
    if not ok:
        raise HTTPException(409, why)


def rows(t, entity=PLAN):
    return select(Job).where(Job.tenant_id == t, Job.job_type == KIND,
                             Job.entity_type == entity, Job.cancellation_requested.is_(False))


def record(db, t, entity, key, body):
    # A completed dispatch record is an audit event, never a PNG receipt.
    row = Job(tenant_id=t, entity_id=key, job_type=KIND, entity_type=entity,
              idempotency_key=f"{KIND}:{entity}:{key}", provider_scope="external",
              provider_key="windows_image_agent", status="completed", payload_json=body)
    db.add(row)
    db.flush()
    return row


def lock(db, t):
    lock_extraction_queue(db, t)
    if db.get_bind().dialect.name == "postgresql":
        from app.modules.image_orchestrator.lite_api import lock_tenant
        lock_tenant(db, t)


def when(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


HISTORY = "etsy_picked_skill_history"


def active_image(tenant):
    """Retain previous PNGs and their authenticated URLs without counting or referencing them."""
    previous = rows(tenant, HISTORY).with_only_columns(Job.id).where(
        Job.entity_id == Image.pack_id,
        Job.payload_json["listing"].as_string() == Image.listing_key,
    ).correlate(Image)
    return ~previous.exists()


def _active_gallery_image(tenant):
    # Read the listing out of each archived JSON document once per fleet
    # query, not once per saved image. Keep pack AND listing identity.
    archived = rows(tenant, HISTORY).with_only_columns(
        Job.entity_id.label("pack_id"),
        Job.payload_json["listing"].as_string().label("listing_key"),
    ).cte("archived_packs").prefix_with("MATERIALIZED", dialect="postgresql")
    return ~select(archived.c.pack_id).where(
        archived.c.pack_id == Image.pack_id,
        archived.c.listing_key == Image.listing_key,
    ).correlate(Image).exists()


def _plan_identity(row) -> tuple[str, str]:
    from .garment_bundles import parse_plan_entity_id
    lkey, sku = parse_plan_entity_id(row.entity_id)
    d = row.payload_json if row and isinstance(row.payload_json, dict) else {}
    return lkey, (d.get("garment_code") or sku)


def _resolve_active_bundle_garments(db, t, picked, gallery, extracted=None, *, inspected=None) -> dict[str, str]:
    """Resolve the single currently active garment SKU per Picked listing."""
    if not picked:
        return {}
    from app.modules.muse_bridge.model import CamMuseJob
    from .garment_bundles import active_bundle_garment, bundle_overrides, picked_garments

    fast: dict[str, str] = {}
    need_lookup: set[str] = set()
    for k, p in picked.items():
        gs = picked_garments(p)
        if len(gs) == 1:
            fast[k] = gs[0]
        else:
            need_lookup.add(k)

    if not need_lookup:
        return fast

    image_ahead = t == "creative-assets-prod" or os.getenv("CAM_MULTI_GARMENT_IMAGE_AHEAD") == "1"
    remaining = {}
    for k in need_lookup:
        slots_by_sku = defaultdict(set)
        for img in gallery.get(k, ()):
            if isinstance(img.slot, int) and 1 <= img.slot <= 10:
                slots_by_sku[img.garment_code].add(img.slot)
        if image_ahead:
            gs = picked_garments(picked[k])
            overrides = bundle_overrides(picked[k])
            next_img_sku = next(
                (sku for sku in gs if sku not in overrides and len(slots_by_sku[sku] & set(ORDER)) < len(ORDER)),
                None,
            )
            if next_img_sku is None:
                next_img_sku = next(
                    (sku for sku in gs if len(slots_by_sku[sku] & set(ORDER)) < len(ORDER)),
                    None,
                )
            if next_img_sku is not None:
                fast[k] = next_img_sku
                continue
        remaining[k] = slots_by_sku
    if not remaining:
        return fast

    muse_by_key = {
        m.listing_key: m
        for m in db.scalars(
            select(CamMuseJob).where(
                CamMuseJob.tenant_id == t,
                CamMuseJob.listing_key.in_(remaining),
            )
        ).all()
    }
    for k, slots_by_sku in remaining.items():
        exp_art = None
        if extracted is not None:
            master_row, master_why = (inspected[k] if inspected is not None
                                      else design(extracted.get(k, ())))
            if isinstance(master_row, dict) and master_why == "ready":
                exp_art = master_row.get("design")
        if not exp_art:
            exp_art = getattr(muse_by_key.get(k), "artwork_sha256", None)
        fast[k] = active_bundle_garment(
            picked[k],
            image_slots_by_sku=slots_by_sku,
            muse_job=muse_by_key.get(k),
            expected_artwork_sha=exp_art,
        )
    return fast


def _resolve_plan_row(db, t, listing_key: str, garment_code: str = "", ticket: str = ""):
    from .garment_bundles import VALID_GARMENTS, plan_entity_id
    if garment_code:
        return tracked(db, t, plan_entity_id(listing_key, garment_code))
    primary = tracked(db, t, listing_key)
    if not ticket:
        return primary
    wanted = proof(ticket)
    if primary and secrets.compare_digest((primary.payload_json or {}).get("token_hash", ""), wanted):
        return primary
    for sku in VALID_GARMENTS:
        if sku == "C1717":
            continue
        candidate = tracked(db, t, plan_entity_id(listing_key, sku))
        if candidate and secrets.compare_digest((candidate.payload_json or {}).get("token_hash", ""), wanted):
            return candidate
    return primary


def new_output(db, plan, sha):
    lkey, _ = _plan_identity(plan)
    if plan.payload_json.get("renewal"):
        require(not db.scalar(select(Image.slot).where(
            Image.tenant_id == plan.tenant_id, Image.listing_key == lkey,
            Image.pack_id == plan.payload_json["renewal"]["previous"],
            Image.output_sha256 == sha).limit(1)), "previous_generation_output")


def prior_children(row):
    """Only a server-side renewal can separate the previous generation's dispatches."""
    d = row.payload_json if row else {}
    prior = list(d["renewal"]["children"]) if d.get("renewal") and d.get("render_policy") == SKILL_ONLY else []
    if d.get("operator_cleared_empty_children") and d.get("render_policy") == SKILL_ONLY:
        prior.extend(
            c for c in d["operator_cleared_empty_children"]
            if isinstance(c, str) and re.fullmatch(r"sg-[0-9a-f]{40}", c)
        )
    if row and d.get("neck_revision") and neck.active(row.tenant_id, _plan_identity(row)[0], d):
        prior.append(d["saved"]["1"][2])
        if older := neck.SUPERSEDED.get(d["neck_revision"]):
            prior.append(older)
    return tuple(prior)


def _discover(db, t, key=None):
    q = select(Picked).where(Picked.tenant_id == t, render_allowed(t, Picked.listing_key))
    if key:
        q = q.where(Picked.listing_key == key)
    picked = {p.listing_key: p for p in db.scalars(q.order_by(Picked.picked_at, Picked.listing_key).limit(10001))}
    require(len(picked) <= 10000, "picked_overflow")
    keys = set(picked)
    jobs, muse = defaultdict(list), defaultdict(list)
    from app.modules.image_orchestrator import worker_driven as wd
    if keys:
        history = select(Job).where(Job.tenant_id == t, Job.job_type == EXTRACTION_JOB_TYPE,
            Job.entity_type == "etsy_listing", Job.entity_id.in_(keys),
            Job.cancellation_requested.is_(False)).order_by(Job.created_at.desc(), Job.id.desc())
        for j in db.scalars(history):
            jobs[j.entity_id].append(j)
        for m in db.scalars(wd.jobs(t).where(Job.entity_id.in_(keys), Job.cancellation_requested.is_(False))):
            muse[m.entity_id].append(m)
    return picked, jobs, muse


def _gallery(db, t, picked, *, slots_only=False, claim_only=False):
    images = defaultdict(list)
    if picked:
        # A skill-only scan never adopts a legacy gallery. Only the slot,
        # pack, SKU and digest participate in its hints and deletion checks.
        fields = (Image.listing_key, Image.pack_id, Image.slot, Image.garment_code,
                  Image.output_sha256) if slots_only else (Image,)
        if claim_only:
            # Keep all ownership, provenance, legacy receipt and revision
            # checks, without materializing thousands of color JSON records.
            fields = (Image.listing_key, Image.pack_id, Image.slot, Image.garment_code,
                      Image.design_sha256, Image.source_sha256, Image.placement,
                      Image.output_sha256, Image.source_job_id, Image.drive_manifest_id,
                      Image.thumbnail_sha256, Image.drive_file_id, Image.drive_thumbnail_id)
        query = select(*fields).where(Image.tenant_id == t,
            Image.listing_key.in_(set(picked)),
            _active_gallery_image(t) if len(picked) > 1 else active_image(t))
        for item in (db.execute(query) if slots_only or claim_only else db.scalars(query)):
            images[item.listing_key].append(item)
    return images


def snapshot(db, t, key=None, *, slots_only=False, claim_only=False):
    picked, jobs, muse = _discover(db, t, key)
    images = _gallery(db, t, picked, slots_only=slots_only, claim_only=claim_only)
    gone = _deleted_active_listings(db, t, picked, jobs, images)
    return picked, jobs, images, muse, gone


def _deleted_active_listings(db, t, picked: dict, extracted: dict, gallery: dict) -> set[str]:
    """Scope deletion tombstones to the currently active garment pack on multi-garment listings."""
    keys = set(picked)
    if not keys:
        return set()
    del_rows = db.execute(
        select(Deleted.listing_key, Deleted.pack_id)
        .where(Deleted.tenant_id == t, Deleted.listing_key.in_(keys))
        .distinct()
    ).all()
    if not del_rows:
        return set()
    from .garment_bundles import pack_id_for, picked_garments, plan_entity_id

    by_key: dict[str, set[str]] = defaultdict(set)
    for lk, pid in del_rows:
        by_key[lk].add(str(pid or ""))

    gone: set[str] = set()
    multi_subset: dict[str, object] = {}
    for lk in by_key:
        prow = picked.get(lk)
        if prow is None or picked_garments(prow) == ["C1717"]:
            gone.add(lk)
        else:
            multi_subset[lk] = prow

    if multi_subset:
        active_skus = _resolve_active_bundle_garments(db, t, multi_subset, gallery, extracted)
        for lk, prow in multi_subset.items():
            sku = active_skus[lk]
            plan_row = tracked(db, t, plan_entity_id(lk, sku))
            plan_pack = (
                plan_row.payload_json.get("pack")
                if plan_row and isinstance(plan_row.payload_json, dict)
                else None
            )
            target_packs: set[str] = set()
            if isinstance(plan_pack, str) and plan_pack:
                target_packs.add(plan_pack)
            master, _ = design(extracted.get(lk, ()))
            if isinstance(master, dict) and master.get("design") and master.get("placement"):
                target_packs.add(pack_id_for(t, lk, master["design"], master["placement"], sku, PROTOCOL))
            for img in gallery.get(lk, ()):
                if img.garment_code == sku and img.pack_id:
                    target_packs.add(img.pack_id)
            if target_packs and (by_key[lk] & target_packs):
                gone.add(lk)
    return gone


# An older inventory may have verified individual sides without recording
# their relationship. Each exception is a visual review of one immutable
# source/asset pair, scoped to its tenant, listing and extraction. The box
# selects the original garment view only. It does not set a print offset.
_REVIEWED_VIEWS = {
    "73a7f3ca25826415d3f435b2e03f6012fbaf058c20d33f6ac8834fa1b1998e7d":
        ("back", (0.357, 0.261, 0.751, 0.723)),
}


def _legacy_view_key(job, masters, source):
    if (len(masters) != 2 or {a.get("position") for a in masters} != {"front", "back"}
            or not all(a.get("source_sha256") == source and a.get("position_verified") is True
                       and a.get("inventory_v3") is None and type(a.get("variant")) is int
                       and a["variant"] == 1 and a.get("method") == "imagegen"
                       and a.get("artwork_kind") == "native_master_v2" for a in masters)):
        return None
    fields = [job.tenant_id, job.entity_id, job.id, source]
    for asset in sorted(masters, key=lambda a: a["position"]):
        fields.extend((asset.get("id"), asset.get("output_sha256")))
    if not all(isinstance(f, str) and f and "|" not in f for f in fields):
        return None
    return hashlib.sha256("|".join(fields).encode()).hexdigest()


def reviewed_view(job, masters, source):
    key = _legacy_view_key(job, masters, source)
    return _REVIEWED_VIEWS.get(key) if key else None


def primary_front(masters, source):
    if not all(a.get("position_verified") is True and a.get("source_sha256") == source
               and type(a.get("variant")) is int for a in masters):
        return None
    if (all(a.get("position") == "front" and not a.get("inventory_v3") for a in masters)
            and sorted(a["variant"] for a in masters) == list(range(1, len(masters)+1))):
        return next(a for a in masters if a["variant"] == 1)
    if len(masters) != 2 or {a.get("position") for a in masters} != {"front", "back"}:
        return None
    from .design_inventory_v3 import validate_design_inventory_v3
    try:
        views = [validate_design_inventory_v3(a.get("inventory_v3"), source, a["position"])
                 for a in masters]
    except (ValueError, TypeError, KeyError):
        return None
    if not all(v and v.get("listing_type") == "two_sided" and not v.get("set_id")
               and v.get("garment_group_id") and v.get("view_side") == a["position"]
               and a["variant"] == 1 for v, a in zip(views, masters)):
        return None
    if views[0]["garment_group_id"] == views[1]["garment_group_id"]:
        return next(a for a in masters if a["position"] == "front")
    return None


OPERATOR_APPROVAL_KEY = "_cam_operator_design_approval_v1"
AUTO_APPROVE_RULE_KEY = "_cam_auto_approve_rule_v1"
_VALID_PLACEMENTS = ("front", "back", "left_chest", "right_chest")
_RULE_POS_RANK = {"front": 0, "left_chest": 1, "right_chest": 2, "back": 3}


def resolve_rule_master_from_job(job, *, require_drive: bool = False) -> dict | None:
    if job is None or job.status != "completed" or not isinstance(job.payload_json, dict):
        return None
    if job.payload_json.get("source_review"):
        return None
    src = (job.payload_json.get("result") or {}).get("source_sha256")
    if not SHA.fullmatch(str(src or "")):
        return None
    projected = project_design_assets(job) or []
    valid = {v["id"] for v in projected if v.get("artwork_kind") == "native_master_v2"}
    assets = [
        a for a in (job.payload_json.get("design_assets") or [])
        if isinstance(a, dict)
        and a.get("id") in valid
        and a.get("method") == "imagegen"
        and a.get("source_sha256") == src
        and SHA.fullmatch(str(a.get("output_sha256") or ""))
        and (not require_drive or bool(a.get("drive_file_id")))
    ]
    if not assets:
        return None
    chosen = None
    if len(assets) > 1:
        chosen = primary_front(assets, src)
        if chosen is None and (review := reviewed_view(job, assets, src)):
            chosen = next((a for a in assets if a.get("position") == review[0]), None)
    if chosen is None:
        ranked = sorted(
            enumerate(assets),
            key=lambda pair: (
                _RULE_POS_RANK.get(str(pair[1].get("position") or ""), 4),
                not bool(pair[1].get("position_verified")),
                pair[1].get("variant") if type(pair[1].get("variant")) is int and pair[1]["variant"] >= 1 else 999,
                pair[0],
            ),
        )
        chosen = ranked[0][1]
    raw_pos = chosen.get("position")
    placement = raw_pos if raw_pos in _VALID_PLACEMENTS else "front"
    return dict(
        job=job.id,
        asset=chosen["id"],
        source=src,
        design=chosen["output_sha256"],
        placement=placement,
    )


def _approved_master_from_history(history) -> dict | None:
    if not history:
        return None
    head = history[0]
    head_pay = head.payload_json if isinstance(head.payload_json, dict) else {}
    head_url_sha = head_pay.get("source_url_sha256") if isinstance(head_pay.get("source_url_sha256"), str) else ""
    for idx, j in enumerate(history):
        pay = j.payload_json if isinstance(j.payload_json, dict) else {}
        if pay.get("source_review"):
            if idx == 0:
                return None
            continue
        if j.status != "completed":
            continue
        if idx > 0:
            j_url_sha = pay.get("source_url_sha256") if isinstance(pay.get("source_url_sha256"), str) else ""
            if head_url_sha and j_url_sha and head_url_sha != j_url_sha:
                continue
        approval = pay.get(OPERATOR_APPROVAL_KEY)
        if isinstance(approval, dict) and approval.get("schema") == "cam-operator-design-approval-v1":
            src = (pay.get("result") or {}).get("source_sha256")
            placement = approval.get("placement")
            if (
                approval.get("job_id") == j.id
                and SHA.fullmatch(str(src or ""))
                and approval.get("source_sha256") == src
                and placement in _VALID_PLACEMENTS
            ):
                projected = project_design_assets(j) or []
                valid = {v["id"] for v in projected if v.get("artwork_kind") == "native_master_v2"}
                a = next(
                    (
                        x for x in (pay.get("design_assets") or [])
                        if isinstance(x, dict)
                        and x.get("id") == approval.get("asset_id")
                        and x.get("id") in valid
                        and x.get("method") == "imagegen"
                        and x.get("source_sha256") == src
                        and x.get("output_sha256") == approval.get("output_sha256")
                        and SHA.fullmatch(str(x.get("output_sha256") or ""))
                    ),
                    None,
                )
                if a is not None:
                    return dict(
                        job=j.id,
                        asset=a["id"],
                        source=src,
                        design=a["output_sha256"],
                        placement=placement,
                    )
        if pay.get(AUTO_APPROVE_RULE_KEY) is True and (idx == 0 or not project_design_assets(head)):
            resolved = resolve_rule_master_from_job(j)
            if resolved is not None:
                return resolved
    return None


def _strict_design(history):
    job = history[0]
    state = projection(job, utcnow()).get("extension_progress", {})
    why = state.get("state") or "verify_original"
    if job.status != "completed" or job.payload_json.get("source_review"):
        return None, "source_review"
    projected = project_design_assets(job)
    if not projected:
        return None, why
    if why in ("qa_hold", "watermark_hold", "send_unconfirmed", "partial_timeout", "timeout_review"):
        return None, why
    if state.get("expected") and state.get("accepted", 0) < state["expected"]:
        return None, "partial_timeout"
    src = (job.payload_json.get("result") or {}).get("source_sha256")
    if not SHA.fullmatch(str(src or "")):
        return None, "source_review"
    # Prefer the native asset. A single verified Lanczos derivative may
    # supply a listing reference without changing its review or print state.
    valid = {v["id"] for v in projected if v.get("artwork_kind") == "native_master_v2"}
    assets = job.payload_json.get("design_assets", [])
    if not valid and len(assets) == len(projected) == 1:
        from .local_upscale import KIND as upscale_kind
        raw, mapped = assets[0], projected[0]
        if (isinstance(raw, dict) and mapped.get("artwork_kind") == upscale_kind
                and raw.get("position_verified") is True
                and mapped[upscale_kind]["source_review_required"] is False):
            valid.add(mapped["id"])
    masters = [a for a in assets if a.get("id") in valid and
               a.get("method") == "imagegen" and a.get("source_sha256") == src and
               SHA.fullmatch(str(a.get("output_sha256") or ""))]
    # A single-face listing can use the first verified ink variant. Keep
    # every other original intact. Never infer a side from an unknown region.
    if len(masters) > 1 and len(masters) == len(assets) == len(projected):
        first = primary_front(masters, src)
        if first is None and (review := reviewed_view(job, masters, src)):
            first = next((a for a in masters if a["position"] == review[0]), None)
        if first:
            masters = [first]
    if len(masters) != 1:
        return None, "master_selection"
    a = masters[0]
    if a.get("position") not in _VALID_PLACEMENTS:
        return None, "position_review"
    return dict(job=job.id, asset=a["id"], source=src, design=a["output_sha256"],
                placement=a["position"]), "ready"


def design(history):
    if not history:
        return None, "missing_job"
    if any(j.status in ("processing", "pending", "retry") for j in history):
        return None, "processing"
    master, why = _strict_design(history)
    if master is not None and why == "ready":
        return master, "ready"
    approved = _approved_master_from_history(history)
    if approved is not None:
        return approved, "ready"
    return None, why


def latest_listing(db, t, k):
    row = db.scalar(select(Listing).where(Listing.tenant_id == t, Listing.listing_key == k)
                    .order_by(Listing.observed_at.desc().nullslast(), Listing.agent_id).limit(1))
    if row is not None:
        return row
    from app.modules.amazon_spy.model import AmazonSpyListing
    from app.modules.amazon_spy.redesign_bridge import redesign_key_to_asin, virtual_listing_for_amazon
    asin = redesign_key_to_asin(k)
    if asin:
        amz = db.get(AmazonSpyListing, (t, asin))
        if amz is not None:
            return virtual_listing_for_amazon(amz, k)
    return None


def catalog_titles(db,t,picked):
    latest = select(Listing.listing_key.label("lid"), Listing.title.label("title"),
        func.row_number().over(partition_by=Listing.listing_key,
            order_by=(Listing.observed_at.desc().nullslast(),Listing.agent_id,
                Listing.source_session_id,Listing.keyword)).label("pos")).where(
        Listing.tenant_id==t, Listing.listing_key.in_(picked)).subquery()
    titles = dict(db.execute(select(latest.c.lid,latest.c.title).where(latest.c.pos==1)).all())
    missing = [k for k in picked if k not in titles]
    if missing:
        from app.modules.amazon_spy.model import AmazonSpyListing
        from app.modules.amazon_spy.redesign_bridge import redesign_key_to_asin
        asin_to_rkey = {asin: k for k in missing if (asin := redesign_key_to_asin(k))}
        if asin_to_rkey:
            for asin, title in db.execute(
                select(AmazonSpyListing.listing_key, AmazonSpyListing.title).where(
                    AmazonSpyListing.tenant_id == t,
                    AmazonSpyListing.listing_key.in_(set(asin_to_rkey)),
                )
            ):
                titles[asin_to_rkey[asin]] = title
    return titles


def recover(db, t, picked, history, *, inspected=None, with_assets=None):
    # This queue intentionally also contains holds. A send timeout alone is
    # not evidence of a failed generation. Keep the exact source and owner.
    issues, created = [], 0
    for k, p in picked.items():
        h = history.get(k, [])
        if not h and created < 8:
            listing = latest_listing(db, t, k)
            if listing:
                job = create_extraction_on_pick(db, t, listing, p.picked_at)
                if job and not job.cancellation_requested:
                    created += 1
                    continue
        why = inspected[k][1] if inspected is not None else design(h)[1]
        has_assets = k in with_assets if with_assets is not None else any(project_design_assets(j) for j in h)
        if not has_assets or why == "partial_timeout":
            issues.append([k, why])
    # Materialize an independent, replaceable recovery inbox, retaining
    # the original source owner on each job for the late-file reconciler.
    queue = db.scalar(rows(t, RECOVERY).where(Job.entity_id=="picked"))
    body = {"items":[{"listing":k, "reason":why,
             "job":history[k][0].id if history.get(k) else None,
             "owner":history[k][0].claimed_by if history.get(k) else None} for k,why in issues]}
    if queue is None:
        record(db,t,RECOVERY,"picked",body)
    elif queue.payload_json != body:
        queue.payload_json = body
    return issues, created


def empty_retry(db, m, *, prior, adopted):
    """Transfer a confirmed, never-sent legacy pack only before its bonus claim."""
    from app.modules.image_orchestrator import worker_driven as wd, full_refresh as fr
    from app.modules.image_orchestrator.autonomous_pool import AUTO_EMPTY_GRACE
    d = m.payload_json
    mark = d.get(wd.AUTO_MISSING_KEY)
    release = d.get("poolRelease")
    if not (isinstance(mark, dict) and isinstance(release, dict)
            and isinstance(release.get("evidence"), dict)):
        return False
    ev = release["evidence"]
    owner = mark.get("previousWorker")
    claimed, closed = wd.aware(m.claimed_at), wd.parse_stamp(mark.get("priorCompletedAt"))
    stamp, queued = wd.parse_stamp(release.get("at")), wd.parse_stamp(mark.get("at"))
    delays = [ev.get(k, 0) for k in ("retryAfterSeconds", "providerCooldownSeconds")]
    if not (d.get("protocol") == wd.PROTOCOL and wd.auto_missing_limit(m)
            and d.get("progress") == "auto_missing_recovery_queued"
            and m.claimed_by is None and m.completed_at is None and m.last_error_code is None
            and d.get("leaseHash") is None and m.attempt_count == d.get("epoch") == wd.MAX_CLAIMS
            and d.get("receipts") == {} and d.get("intents") == {}
            and not any(d.get(k) for k in (fr.KEY, fr.SUPERSEDED, "camReceiptCompletion",
                                           "legacyPreviewSnapshot", "historicalDeletionSnapshot"))
            and mark.get("completedRoles") == [] and mark.get("priorReceiptShas") == {}
            and mark.get("additionalClaims") == 1 and mark.get("closureKind") == "release_reconciled"
            and mark.get("priorError") in ("image_job_attempt_limit", "worker_retry")
            and isinstance(owner, str) and wd.WORKER.fullmatch(owner)
            and owner == release.get("workerId") == d.get("lastOwner")
            and ev.get("epoch") == m.attempt_count and ev.get("completedRoles") == []
            and not ev.get("holdReason") and all(type(x) is int and 0 <= x <= 86400 for x in delays)
            and claimed and stamp and closed and queued and stamp == wd.parse_stamp(mark.get("closureAt"))
            and claimed <= stamp <= closed <= queued - AUTO_EMPTY_GRACE
            and stamp + timedelta(seconds=max(delays)) <= queued == wd.aware(m.next_attempt_at)
            and queued <= wd.utc()):
        return False
    fence = d.get(FENCE)
    if prior:
        return bool(isinstance(fence, dict) and fence.get("kind") == "empty_retry_v42"
                    and fence.get("epoch") == m.attempt_count and fence.get("owner") is None
                    and fence.get("plan") == prior)
    if fence or not adopted:
        return False
    from app.modules.image_orchestrator import slot_rerun as sr
    if db.scalar(select(Job.id).where(Job.tenant_id == m.tenant_id,
            Job.entity_id == m.entity_id, Job.job_type == wd.LITE_TYPE).limit(1)) is not None:
        return False
    if db.scalar(sr.query(m.tenant_id).with_only_columns(Job.id).where(
            Job.entity_id == m.entity_id, Job.status.in_(sr.ACTIVE)).limit(1)) is not None:
        return False
    try:
        # Checks current master, competing packs, exact receipt set and deletions.
        wd.source(db, m)
    except HTTPException as exc:
        if exc.status_code not in (404, 409):
            raise
        return False
    return True


def safe_release(db, m, master, *, prior=False, adopted=False):
    from app.modules.image_orchestrator import worker_driven as wd
    from app.modules.image_orchestrator.autonomous_pool import verified_terminal_candidate
    d = m.payload_json
    # Quarantine alone and an old owner's closure are both insufficient.
    if not (not m.cancellation_requested and not m.lease_expires_at
            and not any(d.get(k) for k in ("intents","receipts","activeClaimRequest","providerHold",
              "providerCooldown","poolStaleReservation","leaseHash","reconciliationRequired","leaseUseObserved"))
            and d.get("sourceJobId")==master["job"]
            and d.get("sourceAssetId")==master["asset"] and d.get("artworkSha256")==master["design"]
            and d.get("sourceSha256")==master["source"]):
        return False
    if m.status == "retry":
        return empty_retry(db, m, prior=prior, adopted=adopted)
    if not (m.status == "failed" and m.last_error_code in ("image_job_attempt_limit","worker_retry")
            and d.get("progress") == "quarantined"):
        return False
    if prior:
        return bool(d.get(FENCE) and d[FENCE].get("epoch")==d.get("epoch") and
                    d[FENCE].get("owner")==m.claimed_by and d.get("epoch")==m.attempt_count)
    if d.get(FENCE):
        return False
    evidence = verified_terminal_candidate(db,m,wd.utc(),handoff=True)
    return bool(evidence and evidence["completedRoles"]==[])


def usable_images(saved, plan):
    sku = plan.get("garment_code") or "C1717"
    return all(i.pack_id == plan["pack"] and i.garment_code == sku
               and i.design_sha256 == plan["design"] and i.source_sha256 == plan["source"]
               and i.placement == plan["placement"] and i.slot in ORDER for i in saved)


def legacy_review_digest(tenant, listing, picked, master, images, view):
    """Review identity, never a grant. Include the original roles and every stored PNG."""
    import json
    evidence = [(i.slot, i.source_job_id, i.output_sha256, i.thumbnail_sha256,
                 i.drive_file_id, i.drive_thumbnail_id, i.sms_color_metadata) for i in images]
    data = [VISUAL, tenant, listing, when(picked.picked_at).isoformat(), master, view,
            images[0].pack_id, sorted(evidence, key=lambda e: e[0])]
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def reviewed_legacy(db, tenant, listing, picked, history, images, master):
    # Only release-reviewed evidence may bridge an older pack into this protocol.
    # The worker cannot submit a digest, select a pack or declare its own QA.
    if not os.environ.get("CAM_C1717_REVIEWED_PACKS"):
        return None
    if not master or not images or len(images) >= len(ORDER):
        return None
    pack = images[0].pack_id
    if not re.fullmatch(r"sp-[0-9a-f]{40}", pack or "") or not usable_images(images, dict(master, pack=pack)):
        return None
    slots = {i.slot for i in images}
    if (1 not in slots or len(slots) != len(images)
            or len({i.output_sha256 for i in images}) != len(images)
            or len({i.source_job_id for i in images}) != len(images)
            or len({i.drive_file_id for i in images}) != len(images)
            or not all(i.tenant_id == tenant and i.listing_key == listing and i.drive_file_id
                       and i.drive_thumbnail_id and i.drive_thumbnail_id != i.drive_file_id
                       and SHA.fullmatch(i.output_sha256 or "") and SHA.fullmatch(i.thumbnail_sha256 or "")
                       and re.fullmatch(r"sg-[0-9a-f]{40}", i.source_job_id or "") for i in images)):
        return None
    view = placement_identity(placement_photo(history[0], master))
    if not view:
        return None
    fingerprint = legacy_review_digest(tenant, listing, picked, master, images, view)
    if fingerprint not in os.environ.get("CAM_C1717_REVIEWED_PACKS", "").split(","):
        return None
    # An orphan Send must never be adopted as a clean, unstarted slot.
    if db.scalar(rows(tenant, SEND).where(
            Job.payload_json["listing"].as_string() == listing).limit(1)):
        return None
    prior = {str(i.slot): [i.source_job_id, i.output_sha256, i.thumbnail_sha256, i.drive_file_id, i.drive_thumbnail_id] for i in images}
    passed = {str(i.slot): i.output_sha256 for i in images if i.slot in VISUAL_SOURCES}
    return dict(pack=pack, legacy_review=fingerprint, legacy_images=prior, visual_policy=VISUAL,
                visual_passes=passed, qa=passed, view=view)


def receipts_match(images, plan):
    prior = plan.get("legacy_images", {})
    saved = plan.get("saved", {})
    if (set(prior) & set(saved) or len(images) != len(saved) + len(prior)
            or (prior and plan.get("legacy_review") not in os.environ.get(
                "CAM_C1717_REVIEWED_PACKS", "").split(","))):
        return False
    for i in images:
        slot = str(i.slot)
        if slot in prior:
            if prior[slot] != [i.source_job_id, i.output_sha256, i.thumbnail_sha256, i.drive_file_id, i.drive_thumbnail_id]:
                return False
        elif slot not in saved or saved[slot][2:] != [i.source_job_id, i.output_sha256]:
            return False
    return True


def choose_slot(saved):
    present = {i.slot for i in saved}
    for slot in ORDER:
        if slot not in present:
            return slot
    return None


def references(slot):
    return [4, 5, 6, 7] if slot == 3 else ([] if slot == 1 else [1])


def tracked(db, t, k):
    return db.scalar(rows(t).where(Job.entity_id == k).execution_options(populate_existing=True))


def proof(ticket):
    return hashlib.sha256(ticket.encode()).hexdigest()


def admission_mode(tenant, policy):
    """Keep reconciliation and extraction running during an internal-only rollout."""
    if tenant != "creative-assets-prod":
        return "live"
    if policy != VISUAL:
        return "visual_upgrade_required"
    return "live" if os.environ.get("CAM_C1717_VISUAL_RELEASE") == VISUAL else "internal_only"


def render_admission(tenant, body):
    mode = admission_mode(tenant, body.visual_policy)
    if mode != "live":
        return mode
    if tenant == "creative-assets-prod" and not strict_render(body):
        return "skill_only_required"
    if strict_render(body) and (body.visual_policy != VISUAL or not body.skill_only):
        return "skill_only_required"
    return "live"


def strict_render(body):
    return body.render_policy == SKILL_ONLY


def compatible_photos(data, images, body):
    # Existing photos need a clean, versioned plan; never certify a legacy
    # gallery by adopting it or by merely changing its metadata.
    if images and (strict_render(body) or data.get("render_policy") == SKILL_ONLY):
        if not strict_render(body) or data.get("render_policy") != SKILL_ONLY:
            return False
        if "view" in data or data.get("legacy_images") or data.get("legacy_review"):
            return False
    if data.get("render_policy") == SKILL_ONLY and not strict_render(body):
        return False
    return visual_ready(data, images, body.visual_policy)


def placement_identity(view):
    return {k: view[k] for k in ("region", "box")} if view else None


def placement_photo(job, master):
    """Only for the current owner on claim. Never persist remote URLs in the plan."""
    from .service import verified_image_url
    from .design_inventory_v3 import validate_design_inventory_v3

    body = job.payload_json
    source = body.get("source")
    url = (verified_image_url(source.get("url")) if isinstance(source, dict)
           and source.get("type") == "etsy_cdn" else None)
    raw = next((a for a in body.get("design_assets", []) if a.get("id") == master["asset"]
                and a.get("source_sha256") == master["source"]
                and a.get("output_sha256") == master["design"]), None)
    if raw is None or job.id != master["job"] or raw.get("position") != master["placement"]:
        return None
    pos = master["placement"]
    if review := reviewed_view(job, body["design_assets"], master["source"]):
        if review[0] != pos:
            return None
        return {"url": url, "region": pos, "box": list(review[1])}
    try:
        view = validate_design_inventory_v3(raw.get("inventory_v3"), master["source"], pos)
    except (ValueError, TypeError, KeyError):
        return None
    return {"url": url, "region": view["region"] if view else pos,
            "box": view["bbox_normalized"] if view else None}


def visual_ready(data, images, policy):
    # Existing packs with no proof must not silently feed the new renderer.
    if data.get("visual_policy") == VISUAL and policy != VISUAL:
        return False
    if policy != VISUAL or not images:
        return True
    if data.get("visual_policy") != VISUAL:
        return False
    by_slot = {i.slot: i.output_sha256 for i in images}
    needed = set(references(choose_slot(images))) | {1}
    return all(n in by_slot and data.get("visual_passes", {}).get(str(n)) == by_slot[n]
               and data.get("qa", {}).get(str(n)) == by_slot[n] for n in needed)


def visual_receipt(d, payload):
    v = payload.get("visual_check")
    return (isinstance(v, dict) and v.get("policy") == VISUAL
            and v.get("child") == d["child"] and type(v.get("slot")) is int and v["slot"] == d["slot"]
            and v.get("output") == payload["sha256"] and v.get("source") == d["source"]
            and v.get("design") == d["design"] and v.get("status") == "pass"
            and v.get("checks") == ["artwork", "scale", "position", "neckline"]
            and payload.get("fleet_reference_verified") is True)


def details(plan, images, ticket):
    d = plan.payload_json
    lkey, sku = _plan_identity(plan)
    needed = references(d["slot"])
    refs = {str(i.slot): i.output_sha256 for i in images if i.slot in needed}
    require(len(refs) == len(needed), "reference_missing")
    label = ({"render_policy": SKILL_ONLY} if d.get("render_policy") == SKILL_ONLY
             else {"title": d["title"]})
    garment_field = {"garment_code": sku} if sku != "C1717" else {}
    base_field = (
        {"explicit_base": d["explicit_base"]}
        if isinstance(d.get("explicit_base"), str) and d["explicit_base"] in anchor.choices_for(sku)
        else {}
    )
    return {"ticket": ticket, "listing": lkey, **garment_field, **base_field, "references": refs, **label,
            **{k: d[k] for k in ("source", "design", "placement", "pack", "slot", "state", "child")}}


def inspect_plan(db, t, row, *, owned=None, ticket=None, allowed=("reserved", "started")):
    d = row.payload_json
    k, sku = _plan_identity(row)
    require(d.get("state") in allowed, "grant_closed")
    if owned is not None:
        require(row.claimed_by == owned and ticket and secrets.compare_digest(
            d.get("token_hash", ""), proof(ticket)), "not_grant_owner")
    if d["state"] == "reserved":
        require(row.lease_expires_at and when(row.lease_expires_at) > utcnow(), "reservation_expired")
    picked, h, gallery, muse, deleted = snapshot(db, t, k)
    require(k in picked and k not in deleted and d["picked_at"] == when(picked[k].picked_at).isoformat())
    sku_images = [i for i in gallery[k] if i.garment_code == sku]
    master, _ = design(h[k])
    require(master and all(d[a] == b for a, b in master.items()), "master_changed")
    if d.get("slot") != 1 and d.get("qa", {}).get("1") and prints.enabled(t, d):
        require(prints.inspect(t, k, d, h[k][0] if h[k] else None)["ready"], "print_review_required")
    if d.get("visual_policy") == VISUAL:
        if d.get("render_policy") == SKILL_ONLY:
            require("view" not in d and not d.get("legacy_images") and
                    not d.get("legacy_review"), "skill_only_required")
        else:
            require(placement_identity(placement_photo(h[k][0], master)) == d.get("view") and
                    d.get("view") is not None, "source_view_changed")
        require(visual_ready(d, sku_images, VISUAL), "visual_review_required")
    require(usable_images(sku_images, d) and receipts_match(sku_images, d), "gallery_changed")
    if sku == "C1717":
        require(all(m.id == d.get("handoff") and safe_release(db,m,master,prior=row.id) and
                    (m.payload_json.get(FENCE) or {}).get("plan") == row.id for m in muse[k]), "muse_conflict")
    from app.modules.image_orchestrator.lite_api import reservation_blocks_legacy
    require(not reservation_blocks_legacy(db, t, k, fleet=True), "other_reservation")
    return sku_images


def get_owned(db, device, key, ticket, garment_code: str = ""):
    row = _resolve_plan_row(db, device.tenant_id, key, garment_code, ticket)
    require(row, "unknown_grant")
    images = inspect_plan(db, device.tenant_id, row, owned=device.id, ticket=ticket)
    return row, images


def last_scope(db, t, last):
    """Use actual dispatch, not a scan, an expired prepare, or a replay."""
    prev = db.scalar(rows(t,SEND).where(Job.claimed_at.is_not(None))
                     .order_by(Job.claimed_at.desc(), Job.id.desc()).limit(1))
    preparing_until = db.scalar(select(func.max(Job.lease_expires_at)).where(
        Job.tenant_id==t, Job.job_type==KIND, Job.entity_type==PLAN,
        Job.lease_expires_at>utcnow(), Job.cancellation_requested.is_(False)))
    if preparing_until and (not last or when(preparing_until)-timedelta(minutes=3)>when(last.claimed_at)):
        return "picked"
    if prev and (not last or when(prev.claimed_at) > when(last.claimed_at)):
        return "picked"
    return (last.payload_json or {}).get("dispatch_scope") if last else None


def maybe_yield(db, tenant, agent, now):
    # Only a ready companion on this same device can prefer a role over
    # extraction. A stale hint cannot prevent other devices taking work.
    row = db.scalar(rows(tenant, ROSTER).where(Job.entity_id == agent))
    return bool(row and (row.payload_json or {}).get("ready_until", 0) > now.timestamp())


# Scheduling preferences only. Authentication, tenant checks and role grants
# still use the paired device ID. Other installations retain shared scheduling.
_CODEX_SLOTS = {
    "DESKTOP-3FR0LF0": "01",  # Original paired identity, now hosted on machine 2.
    **{f"DESKTOP-KLNUCK8-ChatGPT-{i:02d}": f"{i:02d}" for i in range(2, 10)},
    "DESKTOP-DV7AHB9-ChatGPT-10": "10",
    "DESKTOP-DV7AHB9-ChatGPT-11": "11",
}


def codex_slot(device):
    if device.tenant_id != "creative-assets-prod":
        return None
    from .image_agent import IMAGE_AGENT_NAME_PREFIX
    name = (device.name or "").removeprefix(IMAGE_AGENT_NAME_PREFIX).strip()
    return _CODEX_SLOTS.get(name)


def lane(device):
    # Preserve shared scheduling for 05 and 06. The new pair prefers listings.
    return "listing" if codex_slot(device) in {"01", "02", "03", "04", "07", "08", "10", "11"} else "shared"


def preparing(db, t, device, now):
    # A started role has no lease expiry. Only its original completion
    # or review can free that device. Never block a prior extraction replay.
    state = Job.payload_json["state"].as_string()
    owns = db.scalar(rows(t).with_only_columns(Job.id).where(
        Job.claimed_by == device, (state == "started") |
        ((state == "reserved") & (Job.lease_expires_at > now))).limit(1))
    if not owns and not db.scalar(rows(t, ROSTER).with_only_columns(Job.id).where(
            Job.entity_id == device, Job.payload_json["listing_until"].as_float() > now.timestamp()).limit(1)):
        return False
    return db.scalar(select(Job.id).where(
        Job.tenant_id == t, Job.job_type == EXTRACTION_JOB_TYPE,
        Job.provider_key == "windows_image_agent", Job.claimed_by == "etsy-image:" + device,
        Job.status == "processing", Job.cancellation_requested.is_(False)).limit(1)) is None


def listing_hint(roster, now, candidate):
    # A fresh scan can precede idle by a full minute. Keep the preference
    # while both the worker and inventory are live. If a real claim found
    # no usable item, give extraction a turn even if a scan looks promising.
    stamp = now.timestamp()
    if not candidate:
        return {**roster, "listing_until": 0, "next_window": 0}
    if not roster.get("listing_until") and roster.get("next_window", 0) > stamp:
        return roster
    return {**roster, "listing_until": stamp + 105, "next_window": 0}


# Covers the private preview upload, native approval and the next worker poll.
# Expiry releases only the scheduling preference, never the dispatch or its receipt.
CONTINUATION_SECONDS = 300


def after_role(db, agent, now, listing, data):
    worker = db.scalar(rows(agent.tenant_id, ROSTER).where(Job.entity_id == agent.id))
    if worker is None:
        return
    roster = dict(worker.payload_json)
    if lane(agent) == "listing" or (agent.tenant_id == backfill.TENANT and roster.get("active_gallery")):
        roster = listing_hint({**roster, "next_window": 0}, now, True)
    roster.pop("continuation", None)
    if (data.get("render_policy") == SKILL_ONLY and data.get("child") and
            (data["state"] == "available" or
             (data["state"] == "review" and data.get("reason") in ("unconfirmed", "busy")))):
        roster["continuation"] = dict(listing=listing, pack=data["pack"], child=data["child"],
                                      until=now.timestamp() + CONTINUATION_SECONDS)
    worker.payload_json = roster


def continuation(worker, plans, now):
    """A roster hint can rank a candidate, never authorize a new Send."""
    hint = worker.payload_json.get("continuation")
    if not hint or hint["until"] <= now.timestamp():
        return None
    plan = plans.get(hint["listing"])
    if not plan or plan.claimed_by != worker.entity_id:
        return None
    d = plan.payload_json
    if not d.get("print_pending") and (d.get("pack") == hint["pack"] and d.get("child") == hint["child"]
            and d.get("render_policy") == SKILL_ONLY and d["state"] in ("review", "available")):
        return plan.entity_id


def assigned_gallery(worker, plans):
    """Keep the production worker on its active pack across polls and restarts."""
    roster = worker.payload_json
    assignment = roster.get("active_gallery")
    # The previous release stored a per-image hint. Adopt it only if the exact
    # dispatch still belongs to this worker, including during a slow approval.
    hint = assignment or roster.get("continuation")
    if not hint:
        return None
    row = plans.get(hint["listing"])
    if not row or row.tenant_id != worker.tenant_id or row.claimed_by != worker.entity_id:
        return None
    d = row.payload_json
    if (d.get("print_pending") or d.get("render_policy") != SKILL_ONLY or d.get("pack") != hint["pack"]
            or d.get("state") == "complete" or d.get("reason") == "operator_retired"):
        return None
    if assignment:
        if row.id != assignment["plan"]:
            return None
    elif not hint.get("child") or hint["child"] != (d.get("child") or d.get("empty_repair", {}).get("child")):
        return None
    return row.entity_id


def can_yield_review(db, device, worker, row, images, now):
    """Let an idle executor work elsewhere. Never close or retry a held Send."""
    from . import internal_review as ir
    from .simple_v3 import capacity

    d, t, key = row.payload_json, device.tenant_id, row.entity_id
    retry = d.get("retry_at")
    if (not codex_slot(device) or capacity(worker, now).get("state") != "ready"
            or row.tenant_id != t or row.claimed_by != device.id or row.lease_expires_at
            or d.get("state") != "review" or d.get("reason") != "unconfirmed"
            or not d.get("child") or d.get("neck_revision") or d.get("quota_observation")
            or not row.claimed_at or not isinstance(retry, (int, float))
            or not when(row.claimed_at).timestamp() + 1800 <= retry <= now.timestamp()
            or not receipts_match(images, d) or choose_slot(images) != d["slot"]):
        return False
    dispatch = db.scalar(rows(t, SEND).where(Job.entity_id == d["child"]))
    if (not dispatch or dispatch.cancellation_requested or dispatch.claimed_by != device.id
            or dispatch.claimed_at != row.claimed_at or dispatch.payload_json.get("plan") != row.id
            or dispatch.payload_json.get("listing") != key or dispatch.payload_json.get("slot") != d["slot"]):
        return False
    # An uploaded private preview can still be awaiting native approval.
    lkey, _ = _plan_identity(row)
    preview = ir._query(t).with_only_columns(Job.id).where(
        Job.entity_id == lkey, Job.payload_json["kind"].as_string() == "picked_preview",
        Job.payload_json["pack_id"].as_string() == d["pack"],
        Job.payload_json["slot"].as_integer() == d["slot"])
    return db.scalar(preview.limit(1)) is None


def legacy_exclusions(db, tenant, device):
    """Only the volunteering device relinquishes legacy scheduling scope.
    Full membership remains on CAM, including the v2 inventory and review UI.
    """
    agent = db.scalar(rows(tenant,ROSTER).where(Job.entity_id==device))
    if not agent:
        return set()
    return set(agent.payload_json.get("offers",{}))


def legacy_inventory(workers):
    local,active=set(),set()
    for w in workers.values():
        d=w.payload_json
        ceded=set(d.get("offers",{})) if d.get("confirmed") else set()
        local.update(set(d.get("local",()))-ceded)
        active.update(set(d.get("active",()))-ceded)
        if not d.get("confirmed"):
            active.update(d.get("offers",{}))
    return local,active


def source_owner_retry(old, worker, now):
    """Allow one independent source check on the original transfer device before Send."""
    if old is None or worker is None or old.claimed_by == worker.entity_id:
        return False
    d, w = old.payload_json, worker.payload_json
    return bool(d.get("state") == "deferred" and d.get("reason") == "source_check"
        and d.get("visual_policy") == VISUAL and d.get("legacy_unsent_transfer") and d.get("handoff")
        and d.get("slot") == 1 and not d.get("child") and not d.get("saved")
        and not d.get("source_owner_retry") and w.get("confirmed")
        and w.get("offers", {}).get(old.entity_id) == d.get("design")
        and d.get("retry_at", 0) <= now.timestamp() + 1680)


def listing_turn_available(db, tenant, plans, now):
    """Caller holds the tenant lock. Share capacity only with a live design lane."""
    for plan in plans.values():
        state = plan.payload_json.get("state")
        if state == "reserved" and plan.lease_expires_at and when(plan.lease_expires_at) > now:
            return False
        if state == "started" and (not plan.claimed_at or when(plan.claimed_at) > now - timedelta(minutes=30)):
            return False
    # A stale owner keeps its exact listing fenced by command(). It cannot
    # prevent other devices serving unrelated listings indefinitely.
    last_role = db.scalar(rows(tenant, SEND).with_only_columns(func.max(Job.claimed_at)))
    since = now - timedelta(minutes=20)
    if last_role:
        since = max(since, when(last_role))
    return db.scalar(select(Job.id).where(
        Job.tenant_id == tenant, Job.job_type == EXTRACTION_JOB_TYPE,
        Job.provider_key == "windows_image_agent", Job.cancellation_requested.is_(False),
        Job.claimed_at > since, Job.payload_json["dispatch_scope"].as_string() == "picked",
    ).limit(1)) is not None


def slot_dispatches(db, tenant, listing, slot, *, plan=None):
    # Only the explicit history of a verified prior generation is out of scope.
    return list(db.scalars(select(Job).where(
        Job.tenant_id == tenant, Job.job_type == KIND, Job.entity_type == SEND,
        Job.payload_json["listing"].as_string() == listing,
        Job.payload_json["slot"].as_integer() == slot,
        Job.entity_id.not_in(prior_children(plan)))))


# One-off denials confirmed at the original executors. No blanket retry for
# timeouts, quota reports, or slots with missing gallery entries.
_QUOTA_CLOSURES = frozenset({
    "57c282cda7e5322e46a1310e5f409a8c8ca1c6796c5bdca5477da8720e701dca",
    "9f20bb18209e1672077e56ecf6d20efbc28e66e5b75ec799ebe933a64d662700",
    "d5dd2a000a03bb1e94ab897dd50725af19c0d349e8a38ca688a4f49413c7b137",
    "2da6c969282f48c264f969d910d40c028a5965f1c4deecab8aafb788e57bfbbc",
    "27a903be5bcec44c928b7e3842e0ef119e93056b9cea2556b622439310a7abef",
    "98c17a24490e14be58b95840c336c4b3cc81ac5108031e328857c4c4d189c709",
    "21e11353dcd8cefc50917e28d7f3b1778110a5c2969e372a2b965de54c26cdfc",
})


def quota_closure(tenant, key, d, child, evidence):
    main = d.get("qa", {}).get("1")
    if (tenant != "creative-assets-prod" or d.get("slot") not in (2, 4, 5, 7, 9, 10)
            or d.get("render_policy") != SKILL_ONLY or not main
            or d.get("visual_passes", {}).get("1") != main):
        return False
    fields = (tenant, key, d["pack"], str(d["slot"]), d["design"], d["source"], child, main, evidence)
    return hashlib.sha256("|".join(fields).encode()).hexdigest() in _QUOTA_CLOSURES


def quota_binding(tenant, key, d, repair):
    """Bind the two executor observations to the same role, artwork and Send set."""
    main = d.get("qa", {}).get("1")
    if (d.get("render_policy") != SKILL_ONLY or d.get("visual_policy") != VISUAL
            or d.get("slot") not in ORDER or d.get("neck_revision") or d.get("legacy_review")
            or d.get("legacy_images") or d.get("slot") != repair.get("slot")
            or d.get("pack") != repair.get("pack")
            or repair.get("signal") not in ("CAM_limited", "CAM_no_credits")
            or not SHA.fullmatch(repair.get("evidence") or "")
            or os.environ.get("CAM_PICKED_QUOTA_HANDOFF", "1") != "1"):
        return None
    if d["slot"] == 1:
        if main or d.get("saved"):
            return None
    elif not main or d.get("visual_passes", {}).get("1") != main:
        return None
    return proof("|".join([tenant, key, d["pack"], str(d["slot"]), d["design"], d["source"],
                           d["placement"], main or "", repair["worker"], repair["child"],
                           repair["signal"], repair["evidence"], *repair["sends"]]))


def observe_quota(row, repair, now):
    """The first report cannot reopen a role. Require a new inspection after a minute."""
    d = row.payload_json
    binding = quota_binding(row.tenant_id, row.entity_id, d, repair)
    require(binding, "quota_receipt_mismatch")
    prior = d.get("quota_observation") or {}
    stamp = now.timestamp()
    age = stamp - prior.get("first_at", stamp)
    if prior.get("binding") != binding or age < 0 or age > 900:
        row.payload_json = {**d, "quota_observation": {"binding": binding, "first_at": stamp}}
        return False
    return age >= 60


def wait_for_another_worker(repair, worker_id, now):
    """Only a verified empty quota denial can prefer a different executor."""
    if not repair or repair.get("reason") != "quota_exhausted" or repair.get("worker") != worker_id:
        return False
    try:
        from datetime import datetime
        reported = when(datetime.fromisoformat(repair["at"]))
    except (KeyError, TypeError, ValueError):
        return True
    # Allow a recovered worker after the handoff window. Its capacity is still checked.
    return when(now) < reported + timedelta(minutes=30)


def empty_repair(db, row, slot):
    """Revalidate the exact closed attempt at claim and again under the start lock."""
    if not row:
        return None
    d = row.payload_json
    repair = d.get("empty_repair")
    if not repair or repair["slot"] != slot or repair["pack"] != d["pack"]:
        return None
    tenant, listing = row.tenant_id, row.entity_id
    prior = slot_dispatches(db, tenant, listing, slot, plan=row)
    if repair.get("reason") == "quota_exhausted":
        if repair.get("signal"):
            binding = quota_binding(tenant, listing, d, repair)
            if not binding or (d.get("quota_observation") or {}).get("binding") != binding:
                return None
        elif len(prior) != 1 or not quota_closure(tenant, listing, d, repair["child"], repair["evidence"]):
            return None
    if (not 1 <= len(prior) <= 3 or sorted(x.entity_id for x in prior) != repair["sends"]
            or any(x.cancellation_requested or x.payload_json.get("plan") != row.id for x in prior)
            or not any(x.entity_id == repair["child"] and x.claimed_by == repair["worker"] for x in prior)):
        return None
    from . import internal_review as ir
    lkey, _ = _plan_identity(row)
    if (db.scalar(ir._query(tenant).with_only_columns(Job.id).where(Job.entity_id == lkey,
            Job.payload_json["pack_id"].as_string() == d["pack"],
            Job.payload_json["slot"].as_integer() == slot).limit(1))
            or db.scalar(select(Image.slot).where(Image.tenant_id == tenant,
                Image.source_job_id.in_(repair["sends"])).limit(1))):
        return None
    return repair


def report_empty(db, device, body, now):
    """Original authenticated executor certifies a finished invocation with no file.
    Never use a timeout, transport failure or lack of a gallery row as evidence.
    """
    tenant, key = device.tenant_id, body.listing
    require(body.skill_only and body.child and body.empty_reason and body.evidence
            and admission_mode(tenant, body.visual_policy) == "live", "invalid_empty_report")
    row = _resolve_plan_row(db, tenant, key, body.garment_code, body.ticket)
    require(row is not None, "unknown_grant")
    plan_eid = row.entity_id
    images = inspect_plan(db, tenant, row, owned=device.id, ticket=body.ticket, allowed=("review",))
    d = row.payload_json
    slot = d["slot"]
    require(d.get("reason") == "unconfirmed" and d.get("child") == body.child
            and d.get("visual_policy") == VISUAL and slot == choose_slot(images)
            and not d.get("legacy_images") and not row.lease_expires_at, "not_empty_role")
    prior = slot_dispatches(db, tenant, plan_eid, slot, plan=row)
    current = next((s for s in prior if s.entity_id == body.child), None)
    require(current and current.claimed_by == device.id and current.claimed_at
            and when(current.claimed_at) <= now - timedelta(minutes=10)
            and all(s.claimed_at and when(s.claimed_at) <= when(current.claimed_at) for s in prior),
            "empty_role_not_settled")
    require(len(prior) <= 3, "empty_retry_exhausted")
    require(d.get("pack") and all(s.payload_json["slot"] == slot for s in prior),
            "invalid_empty_report")
    if body.quota_signal:
        require(body.empty_reason == "quota_exhausted" and codex_slot(device)
                and strict_render(body) and body.visual_policy == VISUAL
                and all(not s.cancellation_requested and s.payload_json.get("plan") == row.id for s in prior),
                "quota_receipt_mismatch")
        for s in prior:
            if s.entity_id != body.child:
                old = db.scalar(rows(tenant, "etsy_picked_empty_receipt").where(Job.entity_id == s.entity_id))
                require(old and old.payload_json.get("plan") == row.id
                        and old.payload_json.get("reason") == "quota_exhausted"
                        and old.payload_json.get("worker") == s.claimed_by, "quota_history_mismatch")
    elif body.empty_reason == "quota_exhausted":
        require(len(prior) == 1 and quota_closure(tenant, plan_eid, d, body.child, body.evidence),
                "quota_receipt_mismatch")
    repair = dict(slot=slot, pack=d["pack"], sends=sorted(s.entity_id for s in prior),
                  worker=device.id, child=body.child, reason=body.empty_reason,
                  evidence=body.evidence, at=now.isoformat())
    if body.quota_signal:
        repair["signal"] = body.quota_signal
        if not observe_quota(row, repair, now):
            return {"recorded": False, "observing": True, "slot": slot}
    row.payload_json = {**d, "empty_repair": repair}
    require(empty_repair(db, row, slot), "late_result_or_changed_dispatch")
    row.payload_json = {**d, "empty_repair": repair, "state": "available", "retry_at": 0,
                        "child": None, "reason": "confirmed_empty"}
    record(db, tenant, "etsy_picked_empty_receipt", body.child, {**repair, "plan": row.id, "listing": plan_eid})
    return {"recorded": True, "slot": slot, "attempt": len(prior)}


def _owns_extraction(db, device, worker, live, now):
    """Called under the tenant claim lock. Expiry alone never authorizes replay."""
    from . import design_retry
    from .extraction import extraction_job_allowed
    from .simple_v3 import capacity
    owner = "etsy-image:" + device.id
    owned = live.where(Job.claimed_by == owner, Job.status == "processing")
    if not db.scalar(owned.limit(1)):
        return False
    if not codex_slot(device) or capacity(worker, now).get("state") != "ready":
        return True
    old = db.scalar(owned.with_only_columns(Job).where(
        Job.lease_expires_at <= now - timedelta(minutes=5),
        Job.claimed_at.is_not(None), Job.completed_at.is_(None),
    ).order_by(Job.lease_expires_at, Job.id).limit(1)
        .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if old is None:
        return True
    data = old.payload_json or {}
    if (data.get("execution_mode") != "orchestrator_v1" or data.get("execution_provider")
            or data.get("retry") or data.get("result") or design_retry.evidence(old)
            or old.attempt_count != 1 or old.entity_type != "etsy_listing"
            or data.get("listing_key") != old.entity_id or when(old.claimed_at) >= when(old.lease_expires_at)):
        return True
    # The extraction endpoint ignores out-of-scope claims when choosing a
    # previous lease. Preserve the original assignment and fence late writes.
    if extraction_job_allowed(db, device.tenant_id, old):
        return True
    old.status = "failed"
    old.last_error_code = "expired_extraction_out_of_scope"
    old.completed_at = now
    old.lease_expires_at = None
    db.flush()
    return bool(db.scalar(owned.limit(1)))


def command(db, device, body):
    from .image_agent import (_gemini_web_agent, _orchestrator_scope_order, daily_cap, claimed_today)
    from .extraction import enqueue_next_eligible, extraction_access_condition
    from app.modules.image_orchestrator.lite_api import reservation_blocks_legacy
    t, now = device.tenant_id, utcnow()
    require(not _gemini_web_agent(device), "gemini_extraction_only")
    auth = device.token_hash
    # Separate read-only discovery from serialized ownership decisions.
    # No grants are issued by scan. Recheck membership and missing rows below.
    if body.op == "scan":
        discovery = _discover(db, t)
        titles = {} if strict_render(body) or t == "creative-assets-prod" else catalog_titles(db, t, discovery[0])
        inspected = {k: design(discovery[1][k]) for k in discovery[0]}
        with_assets = {k for k in discovery[0] if any(project_design_assets(j) for j in discovery[1][k])}
        stamps = {k: when(p.picked_at) for k, p in discovery[0].items()}
    if body.op == "claim":
        if t == "creative-assets-prod" and body.anchor_version != anchor.VERSION:
            return {"task":None, "reason":"main_anchor_worker_required"}
        from .image_agent import design_storage_capacity
        can_store = design_storage_capacity()["ready"]
        if can_store and strict_render(body) and render_admission(t, body) == "live":
            try:
                from . import spy_garment_color as spy_color
                spy_color.prefetch_claim_candidates(
                    db, t, device_id=device.id, listing_filter=body.listing, garment_filter=body.garment_code
                )
            except Exception:
                pass
    lock(db, t)
    db.refresh(device)
    require(device.active and device.tenant_id == t and device.token_hash==auth and not _gemini_web_agent(device))
    now = utcnow()
    require(not body.quota_signal or body.op == "empty_role", "invalid_empty_report")
    if body.op == "colors":
        require(body.colors and not body.child and not body.ticket and not body.listing, "invalid_color_batch")
        results = [colors10.reconcile(db, device, report, body.apply_colors) for report in body.colors]
        return {"results": results, "sms_written": False}
    require(not body.apply_colors and (not body.colors or
            (body.op == "start" and len(body.colors) == 1)), "invalid_color_command")
    if body.op == "empty_role":
        return report_empty(db, device, body, now)
    require(not body.empty_reason and not body.evidence, "invalid_empty_report")
    if body.op == "capacity":
        require(body.availability and not body.child and not body.ticket and not body.listing)
        require(not body.routing_reason or body.availability in {"paused", "busy", "quota"},
                "bad_router_state")
        require(body.remaining is None or body.availability == "ready", "bad_router_quota")
        # Same authenticated device only. No new roster, lease, job or scan freshness.
        worker = db.scalar(rows(t, ROSTER).where(Job.entity_id == device.id))
        require(worker, "scan_required")
        worker.payload_json = {**worker.payload_json, "v3_capacity": {
            "at": now.timestamp(), "state": body.availability,
            "routing_reason": body.routing_reason, "remaining": body.remaining,
            "retry": now.timestamp() + body.retry_seconds if body.retry_seconds else None}}
        return {"recorded": True}
    if body.op == "status":
        old = _resolve_plan_row(db, t, body.listing, body.garment_code, body.ticket)
        if old and old.payload_json.get("state") == "review" and old.payload_json.get("reason") == "unconfirmed":
            saved = inspect_plan(db, t, old, owned=device.id, ticket=body.ticket, allowed=("review",))
            return {"task": {**details(old, saved, body.ticket), "reason": "unconfirmed"}}
    if body.op in ("start", "defer", "status"):
        row, images = get_owned(db, device, body.listing, body.ticket, body.garment_code)
        plan_eid = row.entity_id
        lkey, sku = _plan_identity(row)
        d = dict(row.payload_json)
        if body.op == "start":
            require(body.child and (d["state"] == "reserved" or d["child"] == body.child))
            if d.get("neck_revision"):
                require(sku == "C1717" and neck.active(t, lkey, d) and body.child != d["saved"]["1"][2]
                        and strict_render(body) and body.skill_only, "stale_neck_revision")
            else:
                require(choose_slot(images) == d["slot"], "slot_already_received")
            if d.get("require_ten_colors"):
                require(body.colors, "color_plan_required")
            if body.colors:
                if d.get("anchor_version") == anchor.VERSION:
                    incoming = body.colors[0].shades
                    require(anchor.valid(incoming, sku) and (not anchor.palette(d) or anchor.palette(d) == incoming),
                            "template_palette_changed")
                    anchor.bind(d)
                colors10.bind_start(t, lkey, d, body.child, body.colors[0])
                for image in images:
                    colors10.attach(image, d)
            if d["state"] == "reserved":
                require(admission_mode(t, d.get("visual_policy")) == "live", "visual_dispatch_disabled")
                require(body.visual_policy == d.get("visual_policy", ""), "visual_policy_changed")
                if t == "creative-assets-prod" or d.get("render_policy") == SKILL_ONLY:
                    require(render_admission(t, body) == "live" and
                            d.get("render_policy") == body.render_policy == SKILL_ONLY,
                            "skill_only_required")
                require(claimed_today(db, t) < daily_cap(), "daily_cap")
                from .simple_v3 import ensure_unsent
                if d.get("empty_repair"):
                    require(body.skill_only and empty_repair(db, row, d["slot"]), "stale_empty_repair")
                    require(not db.scalar(select(Job.id).where(Job.tenant_id == t, Job.job_type == KIND,
                        Job.entity_type == SEND, Job.entity_id == body.child).limit(1)), "prior_dispatch")
                    require(not db.scalar(select(Image.slot).where(Image.tenant_id == t,
                        Image.source_job_id == body.child).limit(1)), "already_received")
                    d.pop("empty_repair")
                    d.pop("quota_observation", None)
                    d.pop("reason", None)
                else:
                    ensure_unsent(db, t, row, body.child)
                dispatch = record(db,t,SEND,body.child,{"listing":plan_eid,"slot":d["slot"],"plan":row.id})
                dispatch.claimed_at,dispatch.claimed_by=now,device.id
                d.update(child=body.child, state="started")
                row.claimed_at = now
                row.lease_expires_at = None
        elif body.op == "defer":
            require(body.reason)
            seconds = 30 if body.reason == "busy" else 1800
            hold = d["state"] == "started" or body.reason in ("qa_hold", "unconfirmed")
            d.update(state="review" if hold else "deferred", reason=body.reason,
                     retry_at=now.timestamp()+seconds)
            row.lease_expires_at = None
            after_role(db, device, now, plan_eid, d)
        row.payload_json = d
        return {"task": details(row, images, body.ticket)}
    if body.op == "scan":
        picked, h, muse = discovery
        current = db.execute(select(Picked.listing_key, Picked.picked_at).where(
            Picked.tenant_id == t, render_allowed(t, Picked.listing_key)))
        picked = {k: picked[k] for k, at in current if stamps.get(k) == when(at)}
        # Never manufacture a job from a stale pre-lock snapshot.
        # Revalidate every missing key in a single tenant-scoped read while
        # holding the same locks. No stale discovery can grant a new job.
        missing = [k for k in picked if not h[k]]
        if missing:
            found = db.scalars(select(Job.entity_id).where(
                Job.tenant_id == t, Job.entity_id.in_(missing),
                Job.job_type == EXTRACTION_JOB_TYPE,
                Job.cancellation_requested.is_(False)).distinct())
            for k in found:
                picked.pop(k, None)
        # Refresh saved images and deletion tombstones inside the tenant lock so
        # post-lock plan states never pair with pre-lock saved slot arrays.
        gallery = _gallery(db, t, picked, slots_only=strict_render(body))
        deleted = _deleted_active_listings(db, t, picked, h, gallery)
    elif body.op != "claim":
        picked, h, gallery, muse, deleted = snapshot(db, t)
    from .garment_bundles import pack_id_for, parse_plan_entity_id, plan_entity_id
    plans = {r.entity_id:r for r in db.scalars(rows(t))}
    def revision(pk):
        lkey, sku = parse_plan_entity_id(pk)
        if sku != "C1717" or pk not in plans or not strict_render(body) or not body.skill_only:
            return None
        return neck.target(t, lkey, plans[pk].payload_json)
    workers = {r.entity_id:r for r in db.scalars(rows(t, ROSTER))}
    worker = workers.get(device.id)
    finish_ten = t == backfill.TENANT and strict_render(body)
    assigned = assigned_gallery(worker, plans) if finish_ten and worker else None

    def is_background_renewal(plan_row) -> bool:
        d = (plan_row.payload_json or {}) if plan_row is not None else {}
        return int((d.get("renewal") or {}).get("priority") or 2) > 2

    def prefer_gallery(picked_map, deleted_set, active_pks, sku_galleries):
        if not finish_ten:
            return False
        if assigned:
            alkey = parse_plan_entity_id(assigned)[0]
            if (
                alkey in picked_map
                and alkey not in deleted_set
                and active_pks.get(alkey) == assigned
                and not is_background_renewal(plans.get(assigned))
            ):
                return True
        active_pk_to_lkey = {pk: lk for lk, pk in active_pks.items()}
        return any(
            pk in active_pk_to_lkey
            and active_pk_to_lkey[pk] not in deleted_set
            and r.payload_json.get("state") == "available"
            and not is_background_renewal(r)
            and (backfill.priority(r) or 0 < len(sku_galleries[active_pk_to_lkey[pk]]) < len(ORDER))
            for pk, r in plans.items()
        )

    if body.op in ("offer","confirm"):
        require(worker and worker.payload_json.get("seen",0) > now.timestamp()-240, "scan_required")
        d=worker.payload_json
        require(body.offers and all(ID.fullmatch(k) and SHA.fullmatch(v)
                for k,v in body.offers.items()), "invalid_offer")
        require(not d.get("offers") or d["offers"]==body.offers, "transfer_changed")
        if d.get("confirmed"):
            return {"confirmed":True,"count":len(d["offers"])}
        for k,digest in body.offers.items():
            require(k in d["local"] and k in d["active"] and k in picked and k not in deleted
                    and not gallery[k] and k not in plans,"not_empty")
            master,_=design(h[k])
            require(master and master["design"]==digest,"master_changed")
        if body.op=="offer":
            worker.payload_json={**d,"offers":body.offers,"offered":d.get("offered",now.timestamp())}
        else:
            # The legacy scope is good for at most 60 seconds. Require the
            # original worker to verify a new scope and the empty pack again.
            require(d.get("offers")==body.offers and now.timestamp()-d["offered"]>=90,
                    "waiting_legacy_expiry")
            worker.payload_json={**d,"confirmed":now.isoformat()}
        return {"count":len(body.offers),"confirmed":body.op=="confirm"}
    adopted = {k:v for w in workers.values() if w.payload_json.get("confirmed")
               for k,v in w.payload_json.get("offers",{}).items()}

    def transferable(k, master, old):
        if not muse[k]:
            return True
        if len(muse[k]) != 1:
            return False
        m = muse[k][0]
        if m.status == "retry":
            if body.visual_policy != VISUAL:
                return False
            if old:
                prior = old.payload_json
                if not prior.get("legacy_unsent_transfer") or prior.get("visual_policy") != VISUAL:
                    return False
                if prior.get("handoff") != m.id:
                    # Earlier reservations could flush before adding the reverse link.
                    # Recover only on a new grant, never start from an incomplete link.
                    if not ("handoff" not in prior and prior.get("state") == "reserved"
                            and old.lease_expires_at and when(old.lease_expires_at) <= now
                            and prior.get("slot") == 1 and not prior.get("child")
                            and not gallery[k] and not prior.get("saved")
                            and adopted.get(k) == master["design"] and not db.scalar(
                                rows(t, SEND).where(Job.payload_json["listing"].as_string() == k).limit(1))):
                        return False
        return safe_release(db, m, master, prior=old.id if old else False,
                            adopted=not old and not gallery[k] and adopted.get(k) == master["design"])

    def legacy_seed(k, master):
        if strict_render(body):
            return None
        if (body.visual_policy == VISUAL and gallery[k] and not muse[k]
                and k not in adopted and k not in plans):
            return reviewed_legacy(db, t, k, picked[k], h[k], gallery[k], master)
        return None

    if body.op == "scan":
        require(all(ID.fullmatch(k) for k in body.local+body.active))
        active_skus = _resolve_active_bundle_garments(db, t, picked, gallery, h, inspected=inspected)
        active_pks = {k: plan_entity_id(k, active_skus[k]) for k in picked}
        sku_galleries = {k: [i for i in gallery[k] if i.garment_code == active_skus[k]] for k in picked}
        issues, created = recover(db, t, picked, h, inspected=inspected, with_assets=with_assets)
        if worker is None:
            worker = record(db, t, ROSTER, device.id, {})
        worker.payload_json = {**worker.payload_json, "seen": now.timestamp(),
            "local": sorted(set(body.local)), "active":sorted(set(body.active))}
        index = []
        admission = render_admission(t, body)
        preferred = lane(device) == "listing" or (lane(device) == "shared" and prefer_gallery(picked, deleted, active_pks, sku_galleries))
        local, active = legacy_inventory(workers)
        candidate = False
        for k in picked:
            sku = active_skus[k]
            pk = active_pks[k]
            sku_imgs = sku_galleries[k]
            source, why = inspected[k]
            legacy_busy = sku == "C1717" and (k in local or k in active)
            if preferred and admission == "live" and source and not candidate and k not in deleted and not legacy_busy:
                old = plans.get(pk)
                seed = legacy_seed(k, source) if sku == "C1717" else None
                eligible = ((not sku_imgs or bool(seed)) if old is None else
                    (old.payload_json.get("state") in ("available", "deferred") or
                     (old.payload_json.get("state") == "reserved" and old.lease_expires_at and
                      when(old.lease_expires_at) <= now)) and
                    (old.payload_json.get("retry_at", 0) <= now.timestamp() or
                     source_owner_retry(old, worker, now)))
                if revision(pk) and old.payload_json.get("state") == "complete":
                    eligible = True
                eligible = eligible and compatible_photos(old.payload_json if old else seed or {}, sku_imgs, body)
                if eligible and body.visual_policy == VISUAL and not strict_render(body):
                    eligible = placement_photo(h[k][0], source) is not None
                candidate = bool(eligible and (sku != "C1717" or transferable(k, source, old)))
            item = (h[k][0].payload_json if h[k] else {})
            revising = revision(pk)
            index.append([k, "" if strict_render(body) or t == "creative-assets-prod" else
                str(titles.get(k) or item.get("listing_title") or "")[:500],
                (source or {}).get("design"), why, sorted({i.slot for i in sku_imgs if i.slot in ORDER
                            and not (i.slot == 1 and revising)}),
                ("available" if revising and plans[pk].payload_json["state"] == "complete" else
                 plans[pk].payload_json.get("state") if pk in plans else None)])
        if preferred:
            alkey = parse_plan_entity_id(assigned)[0] if assigned else None
            continuing = bool(alkey and alkey in picked and alkey not in deleted and active_pks.get(alkey) == assigned)
            worker.payload_json = listing_hint(worker.payload_json, now, candidate or continuing)
        return {"anchor_version": anchor.VERSION, "picked": index, "recovery":issues, "enqueued":created, "admission":admission, "empty_role_v1":True,
                "quota_handoff_v2": bool(codex_slot(device) and os.environ.get("CAM_PICKED_QUOTA_HANDOFF", "1") == "1"),
                "visual_policy": VISUAL, "render_policy": SKILL_ONLY}
    require(worker and worker.payload_json.get("seen",0) > now.timestamp()-180, "scan_required")
    worker.payload_json = {**worker.payload_json, "ready_until":0}
    for row in plans.values():
        d = row.payload_json
        if row.claimed_by == device.id and (d["state"] == "started" or (
                d["state"] == "reserved" and when(row.lease_expires_at)>now)):
            return {"task":None, "reason":"owned_outstanding", "listing":row.entity_id}
    from .simple_v3 import unavailable, retry_approval, RETRY_CHILDREN
    reason = unavailable(worker, now)
    if reason:
        return {"task": None, "reason": reason}
    preference = lane(device)
    if preference == "extraction":
        return {"task": None, "reason": "extraction_only"}
    admission = render_admission(t, body)
    if admission != "live":
        return {"task": None, "reason": admission}
    if not can_store:
        return {"task":None,"reason":"storage"}
    if claimed_today(db, t) >= daily_cap():
        if worker is not None and worker.payload_json.get("listing_until"):
            worker.payload_json = {**worker.payload_json, "listing_until": 0}
        return {"task":None,"reason":"daily_cap"}
    # Don't race an existing extraction lease, a runnable Picked retry or
    # an Eligible turn. An absent queue gives the other all usable capacity.
    live = select(Job.id).where(Job.tenant_id == t, Job.job_type == EXTRACTION_JOB_TYPE,
        Job.provider_key=="windows_image_agent", Job.cancellation_requested.is_(False))
    if _owns_extraction(db, device, worker, live, now):
        return {"task":None,"reason":"extraction_owned"}
    picked, h, gallery, muse, deleted = snapshot(db, t, claim_only=strict_render(body))
    active_skus = _resolve_active_bundle_garments(db, t, picked, gallery, h)
    active_pks = {k: plan_entity_id(k, active_skus[k]) for k in picked}
    sku_galleries = {k: [i for i in gallery[k] if i.garment_code == active_skus[k]] for k in picked}
    if preference == "shared" and prefer_gallery(picked, deleted, active_pks, sku_galleries):
        preference = "listing"
    from .sms_listing_idea_lifecycle import render_allowed as can_render
    ready = live.where(Job.status.in_(("pending","retry")), Job.attempt_count<Job.max_attempts,
                       Job.next_attempt_at<=now, can_render(t,Job.entity_id),
                       Job.payload_json["execution_provider"].as_string().is_distinct_from("gemini_web"))
    if (preference != "listing" and db.scalar(ready.where(Job.entity_id.in_(picked)).limit(1))
            and not listing_turn_available(db, t, plans, now)):
        return {"task":None,"reason":"picked_extraction"}
    eligible_turn = preference != "listing" and _orchestrator_scope_order(db,t)[0] == "eligible"
    if eligible_turn:
        ready_unpicked = ready.where(Job.entity_id.not_in(picked))
        ready_cand_ids = list(
            db.scalars(ready_unpicked.with_only_columns(Job.entity_id).distinct().limit(200))
        )
        has_ready_eligible = bool(
            ready_cand_ids
            and db.scalar(
                ready_unpicked.where(
                    extraction_access_condition(t, db=db, listing_keys=ready_cand_ids)
                ).limit(1)
            )
        )
        eligible_turn = bool(has_ready_eligible or enqueue_next_eligible(db,t))
    local,active=legacy_inventory(workers)
    reasons = Counter()
    def reason(k):
        sku = active_skus[k]
        pk = active_pks[k]
        sku_imgs = sku_galleries[k]
        if k in deleted: return "deletion"
        if sku == "C1717" and k in active: return "existing_local"
        if sku == "C1717" and k in local: return "legacy_pack"
        if not revision(pk) and set(ORDER) <= {i.slot for i in sku_imgs} and len({i.pack_id for i in sku_imgs})==1:
            return "covered"
        if pk not in plans and sku_imgs and (sku != "C1717" or not os.environ.get("CAM_C1717_REVIEWED_PACKS")):
            return "legacy_gallery"
        if pk in plans:
            old = plans[pk]
            if not receipts_match(sku_imgs, old.payload_json):
                return "receipt_conflict"
            d = old.payload_json
            if d["state"] in ("review", "started"): return d["state"]
            if body.anchor_version and d.get("saved") and not d.get("anchor_version"):
                return "main_revision_required"
            if body.anchor_version and anchor.palette(d) and not anchor.valid(anchor.palette(d), sku):
                return "palette_revision_required"
            if d["state"]=="reserved" and when(old.lease_expires_at)>now: return "leased"
            if d.get("retry_at",0)>now.timestamp():
                if sku != "C1717" or not source_owner_retry(old, worker, now) or sku_imgs or db.scalar(
                        rows(t,SEND).where(Job.payload_json["listing"].as_string()==pk).limit(1)):
                    return "backoff"
            if not usable_images(sku_imgs, d): return "gallery_conflict"
            if prints.enabled(t, d) and d.get("qa", {}).get("1") and not revision(pk):
                if not prints.inspect(t, k, d, h[k][0] if h[k] else None)["ready"]:
                    return "print_review_required"
        return None
    candidates = {body.listing} & set(picked) if body.listing else set(picked)
    if body.listing and body.garment_code:
        candidates = {k for k in candidates if active_skus.get(k) == body.garment_code}
    preferred_lkey = None
    peer_turns = set()
    assigned_lkey = parse_plan_entity_id(assigned)[0] if assigned else None
    assigned_active = bool(assigned and assigned_lkey in picked and assigned_lkey not in deleted and active_pks.get(assigned_lkey) == assigned)
    if finish_ten:
        if assigned_active:
            if body.listing and body.listing != assigned_lkey:
                return {"task": None, "reason": "gallery_in_progress", "listing": assigned}
            if plans[assigned].payload_json["state"] == "review":
                if body.listing or not can_yield_review(db, device, worker, plans[assigned], sku_galleries[assigned_lkey], now):
                    return {"task": None, "reason": "awaiting_gallery_approval", "listing": assigned}
                candidates = set(candidates) - {assigned_lkey}
            else:
                candidates = {assigned_lkey}
        for peer in workers.values():
            if peer.entity_id == device.id:
                continue
            pkey = assigned_gallery(peer, plans)
            if not pkey:
                continue
            plkey = parse_plan_entity_id(pkey)[0]
            if plkey not in candidates or active_pks.get(plkey) != pkey:
                continue
            recent = (peer.payload_json.get("seen", 0) > now.timestamp() - 180
                      or continuation(peer, plans, now) == pkey)
            if (not recent or unavailable(peer, now) in ("worker_quota", "worker_paused")
                    or plans[pkey].payload_json.get("empty_repair", {}).get("reason") == "quota_exhausted"):
                continue
            peer_turns.add(plkey)
    elif strict_render(body) and not body.listing:
        cont_pk = continuation(worker, plans, now)
        cont_lk = parse_plan_entity_id(cont_pk)[0] if cont_pk else None
        if cont_lk in candidates and cont_lk not in deleted and active_pks.get(cont_lk) == cont_pk:
            preferred_lkey = cont_lk
            current = plans[cont_pk].payload_json
            if current["state"] == "review" and current.get("reason") in ("unconfirmed", "busy"):
                from . import picked_native_approval as native
                if t == native.TENANT and native.enabled():
                    return {"task": None, "reason": "awaiting_gallery_approval", "listing": cont_pk}
        for peer in workers.values():
            if peer.entity_id == device.id or peer.payload_json.get("seen", 0) <= now.timestamp() - 180:
                continue
            pkey = continuation(peer, plans, now)
            plkey = parse_plan_entity_id(pkey)[0] if pkey else None
            if pkey and plkey and active_pks.get(plkey) == pkey and plans[pkey].payload_json["state"] == "available" and not unavailable(peer, now):
                peer_turns.add(plkey)
    candidate_pks = {active_pks[k] for k in candidates}
    dispatches = db.execute(select(
        Job.payload_json["listing"].as_string(), Job.payload_json["slot"].as_integer(), Job.entity_id
    ).where(Job.tenant_id == t, Job.job_type == KIND, Job.entity_type == SEND,
            Job.payload_json["listing"].as_string().in_(candidate_pks))) if candidate_pks else ()
    dispatched = {(pk, slot) for pk, slot, child in dispatches if child not in prior_children(plans.get(pk))}
    def priority(k):
        pk = active_pks[k]
        d = plans[pk].payload_json if pk in plans else {}
        if revision(pk):
            return neck.TARGETS.index(revision(pk)) - len(neck.TARGETS)
        if d.get("empty_repair", {}).get("reason") == "quota_exhausted":
            return 0
        return d.get("renewal", {}).get("priority", 2)
    def approved_priority(k):
        pk = active_pks[k]
        target = RETRY_CHILDREN.get((pk, choose_slot(sku_galleries[k])))
        return bool(target and pk in plans and plans[pk].payload_json.get("operator_retry") == target[2])
    def rank(k):
        pk = active_pks[k]
        sku_imgs = sku_galleries[k]
        expedited = finish_ten and backfill.priority(plans.get(pk))
        in_progress = 0 < len(sku_imgs) < len(ORDER)
        urgent = priority(k) < 0
        return (k != preferred_lkey, not expedited, not urgent, not in_progress,
                priority(k), not approved_priority(k),
                pk not in plans, -len(sku_imgs), when(picked[k].picked_at), k)

    for k in sorted(candidates, key=rank):
        sku = active_skus[k]
        pk = active_pks[k]
        sku_imgs = sku_galleries[k]
        if k in peer_turns:
            reasons["continuing_on_peer"] += 1
            continue
        skip = reason(k)
        if skip:
            reasons[skip]+=1
            continue
        revising = revision(pk)
        missing = 1 if revising else choose_slot(sku_imgs)
        if revising:
            sent = slot_dispatches(db, t, pk, 1, plan=plans[pk])
            previous = plans[pk].payload_json["saved"]["1"][2]
            expected = {previous}
            if older := neck.SUPERSEDED.get(revising):
                expected.add(older)
            if (not plans[pk].payload_json.get("neck_revision") and
                    {j.entity_id for j in sent} != expected):
                reasons["neck_revision_conflict"] += 1
                continue
            if any(j.entity_id not in expected or j.payload_json.get("plan") != plans[pk].id
                   or j.cancellation_requested for j in sent) or any(
                    i.drive_manifest_id for i in sku_imgs):
                reasons["neck_revision_conflict"] += 1
                continue
        repair = empty_repair(db, plans.get(pk), missing) if body.skill_only and body.visual_policy == VISUAL else None
        if wait_for_another_worker(repair, device.id, now):
            reasons["quota_handoff"] += 1
            continue
        if (not revising and ((pk, missing) in dispatched or approved_priority(k)) and not repair
                and not retry_approval(db, t, plans.get(pk), missing)):
            reasons["prior_dispatch"] += 1
            continue
        master, why = design(h[k])
        if not master:
            reasons[why]+=1
            continue
        if sku == "C1717" and k in adopted and master["design"]!=adopted[k]:
            reasons["master_changed"]+=1
            continue
        old = plans.get(pk)
        if old and (old.payload_json["picked_at"]!=when(picked[k].picked_at).isoformat() or
                    any(old.payload_json[a]!=v for a,v in master.items())):
            reasons["master_changed"]+=1
            continue
        seed = legacy_seed(k, master) if sku == "C1717" else None
        if old is None and sku_imgs and not seed:
            reasons["legacy_gallery"] += 1
            continue
        if not compatible_photos(old.payload_json if old else seed or {}, sku_imgs, body):
            reasons["skill_reference_review" if strict_render(body) else "visual_review_required"] += 1
            continue
        if strict_render(body) and old and (old.payload_json.get("legacy_images") or
                                            old.payload_json.get("legacy_review")):
            reasons["skill_reference_review"] += 1
            continue
        if sku == "C1717" and not transferable(k, master, old):
            reasons["muse_held"]+=1
            continue
        if reservation_blocks_legacy(db,t,k,fleet=True):
            reasons["other_reservation"]+=1
            continue
        if eligible_turn:
            worker.payload_json = {**worker.payload_json,"ready_until":now.timestamp()+70}
            return {"task":None,"reason":"eligible_turn"}
        title = sku
        if not strict_render(body):
            title = str((old.payload_json if old else {}).get("title") or
                        catalog_titles(db,t,[k]).get(k) or h[k][0].payload_json.get("listing_title") or "")[:500].strip()
            if len(title)<8:
                candidate = latest_listing(db,t,k)
                title = str(candidate.title if candidate else "")[:500].strip()
            if len(title)<8:
                reasons["title_missing"]+=1
                continue
        pack = pack_id_for(t, k, master["design"], master["placement"], sku, PROTOCOL)
        if old and old.payload_json.get("renewal"):
            require(strict_render(body) and old.payload_json["render_policy"] == SKILL_ONLY,
                    "skill_only_required")
            pack = old.payload_json["pack"]
        if (old and old.payload_json.get("legacy_review")) or seed:
            pack = (old.payload_json if old else seed)["pack"]
        ticket = secrets.token_hex(24)
        slot = missing
        data = {**(old.payload_json if old else seed or {}),**master, "pack":pack, "title":title,
                "picked_at":when(picked[k].picked_at).isoformat(), "child":None,
                "state":"reserved", "slot":slot, "token_hash":proof(ticket), "retry_at":0,
                **({"garment_code": sku, "listing_key": k} if sku != "C1717" else {})}
        if (
            strict_render(body)
            and slot == 1
            and not revising
            and not sku_imgs
            and not data.get("saved")
        ):
            from . import spy_garment_color as spy_color
            if spy_color.needs_spy_color_lock(data, sku, master):
                data.pop(colors10.KEY, None)
                data.pop("anchor_shades", None)
                data.pop("stock_main", None)
                data.pop("explicit_base", None)
                src_job = next((j for j in h[k] if j.id == master["job"]), h[k][0])
                sel = spy_color.select_base_color_for_plan(
                    sku=sku,
                    job=src_job,
                    master=master,
                    listing_row_loader=lambda k=k: latest_listing(db, t, k),
                    allow_network=True,
                )
                if isinstance(sel, dict):
                    data["spy_color_selection"] = sel
                    if sel.get("selected_color") in anchor.choices_for(sku):
                        data["explicit_base"] = sel["selected_color"]
        if revising:
            require(old.payload_json["pack"] == pack and not repair, "neck_pack_changed")
            data["neck_revision"] = revising
        extra = {}
        if strict_render(body):
            data.pop("view", None)
            data.update(visual_policy=VISUAL, render_policy=SKILL_ONLY)
            if t == "creative-assets-prod":
                data["require_ten_colors"] = True
            extra = {"visual_policy": VISUAL, "color_schema": colors10.SCHEMA,
                     "main_pass": data.get("visual_passes", {}).get("1")}
        elif body.visual_policy == VISUAL:
            view = placement_photo(h[k][0], master)
            if not view:
                reasons["position_review"] += 1
                continue
            if old and old.payload_json.get("view") and old.payload_json["view"] != placement_identity(view):
                reasons["position_review"] += 1
                continue
            data.update(visual_policy=VISUAL, view=placement_identity(view))
            if t == "creative-assets-prod":
                data["require_ten_colors"] = True
            extra = {"visual_policy": VISUAL, **({} if body.skill_only else {"source_reference": view}),
                     "color_schema": colors10.SCHEMA,
                     "main_pass": data.get("visual_passes", {}).get("1")}
        if body.anchor_version == anchor.VERSION and strict_render(body):
            data["anchor_version"] = anchor.VERSION
            extra["main_anchor"] = anchor.grant(data)
        if repair:
            extra["recovery_attempt"] = len(repair["sends"])
        if sku == "C1717" and k in adopted:
            data["legacy_unsent_transfer"]=True
        if sku == "C1717" and source_owner_retry(old, worker, now):
            data["source_owner_retry"] = True
            data.pop("reason", None)
        if sku == "C1717" and muse[k]:
            data["handoff"] = muse[k][0].id
        row = old or record(db, t, PLAN, pk, data)
        if sku == "C1717" and muse[k]:
            m = muse[k][0]
            if not m.payload_json.get(FENCE):
                fence = dict(plan=row.id, at=now.isoformat(), owner=m.claimed_by, epoch=m.payload_json["epoch"])
                if m.status == "retry":
                    fence["kind"] = "empty_retry_v42"
                m.payload_json = {**m.payload_json, FENCE:fence}
        row.payload_json = dict(data)
        row.lease_expires_at = now+timedelta(minutes=3)
        row.claimed_by = device.id
        roster = {**worker.payload_json, "ready_until": now.timestamp()+25}
        roster.pop("continuation", None)
        if finish_ten:
            roster["active_gallery"] = dict(listing=pk, pack=pack, plan=row.id)
        worker.payload_json = roster
        if sku != "C1717" and old is None:
            from .tiktok_skill import queue_on_pick as queue_tiktok_bundle
            src_listing = latest_listing(db, t, k)
            if src_listing is not None:
                queue_tiktok_bundle(db, t, src_listing, picked[k].picked_at, automatic=True, garment_code=sku)
        return {"task":{**details(row,sku_imgs,ticket), **extra}}
    if finish_ten and assigned_active and assigned_lkey in candidates:
        return {"task": None, "reason": "gallery_blocked", "listing": assigned, "counts": dict(reasons)}
    if preference == "listing":
        worker.payload_json = {**worker.payload_json, "listing_until": 0, "next_window": now.timestamp() + 90}
    return {"task":None,"reason":"drained","counts":dict(reasons)}


async def binary(db, device, body, number):
    from .imagegen_drive import read_design_from_drive
    from .image_agent import _checked_design_media
    from fastapi.responses import Response
    t, credential = device.tenant_id,device.token_hash
    row, saved = get_owned(db, device, body.listing, body.ticket, body.garment_code)
    d = row.payload_json
    if number == 0:
        j = db.scalar(select(Job).where(Job.id == d["job"], Job.tenant_id == t))
        raw = next((a for a in j.payload_json["design_assets"] if a["id"] == d["asset"]), None)
        require(raw and raw["output_sha256"] == d["design"])
        sha = d["design"]
        remote = raw.get("drive_file_id")
        if not remote:
            from .private_png_locations import design
            stored = design(db, t, d["job"], d["asset"], sha)
            remote = stored.get("drive_file_id") if stored else None
        handle = d["job"]+":"+d["asset"]+":original"
    else:
        require(number in references(d["slot"]), "reference_not_in_role")
        image = next((i for i in saved if i.slot == number), None)
        require(image and d.get("qa",{}).get(str(number)) == image.output_sha256, "reference_not_verified")
        remote, sha = image.drive_file_id, image.output_sha256
        handle = d["pack"]+":"+str(number)+":original"
    if remote:
        db.rollback()
        data = await read_design_from_drive(tenant_id=t,asset_id=handle,remote_id=remote,
                                           sha256=sha,max_bytes=20*1024*1024)
    else:
        require(number == 0)
        path, _ = _checked_design_media(d["job"],d["asset"],db,t)
        require(path.stat().st_size<=8_000_000)
        data = path.read_bytes()
    require(hashlib.sha256(data).hexdigest()==sha,"source_mismatch")
    db.expire_all()
    require(device.active and device.tenant_id==t and device.token_hash==credential)
    get_owned(db,device,body.listing,body.ticket,body.garment_code)
    return Response(data,media_type="image/png",headers={"Cache-Control":"private, no-store",
        "X-Content-Type-Options":"nosniff","X-CAM-SHA256":sha})


def receipt_state(plan, images, slot, sha, qa):
    """Require independent approval of each output, including the final card."""
    received = {i.slot: i.output_sha256 for i in images}
    received[slot] = sha
    if (len(received) != len(images) + 1 or len(set(received.values())) != len(received)
            or not set(received).issubset(ORDER)):
        return "review"
    for n, digest in received.items():
        # Legacy receipts were independently committed to an approved fingerprint.
        if str(n) in plan.get("legacy_images", {}):
            continue
        if qa.get(str(n)) != digest:
            return "review"
        if (plan.get("visual_policy") == VISUAL and n in VISUAL_SOURCES
                and plan.get("visual_passes", {}).get(str(n)) != digest):
            return "review"
    if set(received) != set(ORDER):
        return "available"
    if plan.get("anchor_version") and not anchor.ready({**plan,"qa":qa}):
        return "review"
    if plan.get("require_ten_colors") and not plan.get(colors10.KEY):
        return "review"
    return "complete"


def upload_check(db, agent, payload, *, final=False, native_size=None):
    from .garment_bundles import plan_entity_id
    t, k = agent.tenant_id, payload["listing_id"]
    sku = str(payload.get("garment_code") or "C1717").upper()
    if final and payload.get("fleet_ticket"):
        credential=agent.token_hash
        db.expire_all()
        require(agent.active and agent.tenant_id == t and agent.token_hash==credential)
    plan_eid = plan_entity_id(k, sku)
    row = tracked(db, t, plan_eid)
    if not row:
        require("fleet_ticket" not in payload)
        require(sku != "C1717" or k not in legacy_exclusions(db,t,agent.id), "transferred_legacy_role")
        return False
    d = row.payload_json
    expected_sku = d.get("garment_code") or "C1717"
    require(not payload.get("replace_slot_sha256"), "immutable_slot")
    slot = payload["slot"]
    require(all((d["pack"] == payload["pack_id"], d["source"] == payload["source_sha256"],
        d["design"] == payload["design_sha256"], d["placement"] == payload["placement"],
        payload.get("expected_slots")==10, sku == expected_sku)), "wrong_pack")
    ticket = payload.get("fleet_ticket")
    require(isinstance(ticket,str) and re.fullmatch("[0-9a-f]{48}",ticket), "grant_required")
    require(str(slot) not in d.get("legacy_images", {}), "immutable_slot")
    grant = d.get("saved",{}).get(str(slot))
    if neck.front(t, slot, d["placement"], sku) and not grant:
        require(False, "independent_neck_review_required")
    if grant:
        require(grant == [agent.id,proof(ticket),payload.get("source_job_id"),payload["sha256"]],
                "receipt_conflict")
        old = db.get(Image,(t,k,d["pack"],slot))
        require(old and old.output_sha256==payload["sha256"] and
                old.source_job_id == payload.get("source_job_id"), "receipt_gone")
        return True
    require(d["state"]=="started" and slot==d["slot"] and d["child"]==payload.get("source_job_id"))
    new_output(db, row, payload["sha256"])
    images=inspect_plan(db,t,row,owned=agent.id,ticket=ticket)
    require(choose_slot(images)==slot and not any(v.output_sha256==payload["sha256"] for v in images))
    visual = d.get("visual_policy") == VISUAL and (slot in VISUAL_SOURCES or
            (d.get("anchor_version") == anchor.VERSION and slot in anchor.WEAR))
    if visual:
        require(visual_receipt(d, payload), "visual_approval_required")
    if final:
        saved = {**d.get("saved",{}),str(slot):[agent.id,proof(ticket),d["child"],payload["sha256"]]}
        qa = dict(d.get("qa",{}))
        good = (payload.get("fleet_reference_verified") is True
                and not payload.get("preview_only")
                and (native_size is None or native_size == (2000, 2000)))
        if good:
            qa[str(slot)] = payload["sha256"]
        else:
            qa.pop(str(slot), None)
        if visual and good:
            d = {**d, "visual_passes": {**d.get("visual_passes", {}), str(slot): payload["sha256"]}}
        state = receipt_state(d, images, slot, payload["sha256"], qa)
        row.payload_json={**d, "state":state,"saved":saved,"qa":qa}
        if prints.enabled(t, d) and slot == 1 and good:
            row.payload_json = {**row.payload_json, "print_pending": True}
        after_role(db, agent, utcnow(), plan_eid, row.payload_json)
    return True
