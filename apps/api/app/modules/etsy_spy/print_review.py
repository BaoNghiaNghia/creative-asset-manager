"""Bind an operator's print decision to one current garment, not just a listing."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy import select

from . import picked_neck as neck
from .garment_bundles import picked_garments, plan_entity_id

KEY = "print_review_v1"
# Same rollout boundary as the production four-garment native fleet.
TENANT = "creative-assets-prod"


def enabled(tenant, d):
    return tenant == TENANT or KEY in d



SIDES = ("front", "left_chest", "right_chest", "back", "left_sleeve", "right_sleeve")
SHA = re.compile(r"[a-f0-9]{64}\Z")


def digest(value):
    return hashlib.sha256(json.dumps(value, separators=(",", ":"), sort_keys=True).encode()).hexdigest()


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str = Field(pattern="^[a-f0-9]{64}$")
    choice: Literal["confirm", "hold"]
    positions: list[Annotated[str, Field(min_length=1, max_length=64)]] = Field(default_factory=list, max_length=8)
    checked: StrictBool = False
    # Local product photos never leave the operator's browser.
    photos: dict[str, str] = Field(default_factory=dict, max_length=6)


def current_jobs(db, tenant, listings, *, lock=False):
    """One batch for a Picked page, or one row for a write/paid reservation."""
    from . import picked_fleet as pf
    if not listings:
        return {}
    q = select(pf.Job).where(pf.Job.tenant_id == tenant, pf.Job.job_type == pf.EXTRACTION_JOB_TYPE,
        pf.Job.entity_type == "etsy_listing", pf.Job.entity_id.in_(listings))
    q = q.order_by(pf.Job.created_at.desc(), pf.Job.id.desc())
    if len(listings) == 1:
        q = q.limit(1)
    elif db.get_bind().dialect.name == "postgresql":
        q = q.order_by(None).distinct(pf.Job.entity_id).order_by(
            pf.Job.entity_id, pf.Job.created_at.desc(), pf.Job.id.desc())
    if lock:
        q = q.with_for_update(read=True)
    out = {}
    for job in db.scalars(q.execution_options(populate_existing=True)):
        out.setdefault(job.entity_id, job)
    return out


def stock_pass(key, d):
    """Honor the existing byte-exact stock/ink check, including a retained Main."""
    n = d.get("neck_review") or {}
    stock = d.get("stock_main")
    if not stock or not n:
        return False
    try:
        pack = n["pack"]
        renewal = d.get("renewal") or {}
        if pack != d["pack"] and not (renewal.get("previous") == pack and renewal.get("fingerprint")):
            return False
        saved = d["saved"]["1"]
        return bool(saved[3] == d["qa"]["1"] and n.get("box") and neck.verified(key, dict(
            garment_code=d.get("garment_code") or "C1717", stock_main=stock, neck_review=n,
            source_job_id=saved[2], pack_id=pack, slot=1, placement=d["placement"],
            design_sha256=d["design"], output_sha256=saved[3])))
    except (KeyError, IndexError, TypeError, AttributeError):
        return False


def inventory(d, job):
    if (not job or job.id != d.get("job") or job.status != "completed"
            or job.cancellation_requested or not isinstance(job.payload_json, dict)
            or job.payload_json.get("source_review")):
        return []
    result = []
    for a in job.payload_json.get("design_assets") or []:
        if (not isinstance(a, dict) or a.get("source_sha256") != d.get("source")
                or not SHA.fullmatch(str(a.get("output_sha256"))) or not isinstance(a.get("id"), str)):
            return []
        meta = a.get("inventory_v3") or {}
        if (not isinstance(meta, dict) or not isinstance(a.get("position"), str)
                or type(a.get("variant")) is not int
                or any(meta.get(k) is not None and not isinstance(meta[k], str)
                       for k in ("garment_group_id", "set_id"))):
            return []
        result.append(dict(id=a["id"], sha=a["output_sha256"], position=a.get("position"),
            group=meta.get("garment_group_id"), variant=a.get("variant"), set=meta.get("set_id"),
            verified=a.get("position_verified") is True,
            primary=a["id"] == d.get("asset") and a["output_sha256"] == d.get("design")))
    if len({v["id"] for v in result}) != len(result) or sum(v["primary"] for v in result) != 1:
        return []
    return result


def photo_order(selected):
    """Real front first (including plain front), then back, then sleeves."""
    return ["front"] + [p for p in ("back", "left_sleeve", "right_sleeve")
                        if any(a["position"] == p for a in selected)]


def confirmable(views, chosen, photos, placement):
    items = [v for v in views if v["id"] in chosen]
    if (len(items) != len(chosen) or not any(v["primary"] for v in items)
            or placement not in SIDES):
        return False
    primary = next(v for v in items if v["primary"])
    # Never transfer a known back to the front. Unknown positions need explicit
    # operator validation and may only be reviewed as a single Main.
    if primary["position"] != placement:
        if len(items) != 1 or primary["position"] not in ("unknown", "other") or placement != "front":
            return False
    if len(items) > 1:
        if (any(v["position"] not in SIDES for v in items)
                or len({v["position"] for v in items}) != len(items)
                or len({(v["group"], v["set"]) for v in items}) != 1
                or (not primary["group"] and len({v["variant"] for v in items}) != 1)):
            return False
    sides = photo_order(items)
    required = sides if len(items) > 1 or placement == "back" else []
    return (set(photos) == set(required) and len(set(photos.values())) == len(required)
            and all(SHA.fullmatch(v) for v in photos.values()))


def inspect(tenant, key, d, job):
    sku = d.get("garment_code") or "C1717"
    main = (d.get("qa") or {}).get("1")
    views = inventory(d, job) if job and job.tenant_id == tenant and job.entity_id == key else []
    primary = next((v for v in views if v["primary"]), None)
    stock = stock_pass(key, d)
    palette = (d.get("picked_ten_plan") or {}).get("shades") or d.get("anchor_shades") or []
    token = digest([KEY, tenant, key, sku, d.get("picked_at"), d.get("pack"), d.get("job"),
                    d.get("source"), d.get("design"), main, d.get("placement"), palette, views,
                    stock, d.get("print_risk")])
    old = d.get(KEY) or {}
    version = digest([token, old])
    reasons = []
    if not primary or not SHA.fullmatch(str(main)):
        reasons.append("source_changed")
    else:
        if not stock or d.get("placement") == "back":
            reasons.append("compare_main")
        if d.get("print_risk"):
            reasons.append("ink_visibility")
        if len({v["position"] for v in views}) > 1:
            reasons.append("multiple_positions")
        elif len(views) > 1:
            reasons.append("multiple_variants")
        if (not primary["verified"] or primary["position"] != d.get("placement")
                or d.get("placement") not in SIDES):
            reasons.append("check_position")
    selected = [primary["id"]] if primary else []
    photos = {}
    state = "review" if reasons else "verified"
    if old:
        if old.get("scope") != token:
            state = "review"
            reasons.append("stale_review")
        elif old.get("choice") == "hold":
            state = "hold"
        elif (primary and old.get("checked") is True and old.get("choice") == "confirm"
              and confirmable(views, old["positions"], old["photos"], d["placement"])):
            state, selected, photos = "confirmed", old["positions"], old["photos"]
        else:
            state = "review"
    selected_views = [v for v in views if v["id"] in selected]
    if d.get("print_pending") and state == "verified":
        state = "review"
        reasons.append("compare_main")
    return dict(state=state, scope=token, version=version, reasons=reasons, views=views,
                selected=selected, photos=photos, placement=d.get("placement"), main=main,
                shade=palette[0] if palette else None, pack=d.get("pack"), garment=sku,
                order=photo_order(selected_views), ready=state in ("verified", "confirmed"),
                count=len({v["position"] for v in views}))


def summary(audit):
    return {**{k: audit[k] for k in ("state", "count", "placement", "ready", "order", "reasons")},
            "selectedCount": len(audit["selected"])}


def video_ready(db, tenant, key, d, *, lock=False):
    job = current_jobs(db, tenant, [key], lock=lock).get(key)
    return inspect(tenant, key, d, job)["ready"]


def review(db, tenant, key, sku, *, decision=None, actor=None):
    from . import picked_fleet as pf
    from .design_artifacts import project_design_assets
    from app.modules.auth_persistence.model import AuthAuditEventModel

    writing = decision is not None
    if writing:
        pf.lock(db, tenant)
    def one(q):
        return db.scalar((q.with_for_update() if writing else q).execution_options(populate_existing=True))
    picked = one(select(pf.Picked).where(pf.Picked.tenant_id == tenant, pf.Picked.listing_key == key))
    if not picked or sku not in picked_garments(picked):
        raise HTTPException(404, "Picked garment not found")
    row = one(pf.rows(tenant).where(pf.Job.entity_id == plan_entity_id(key, sku)))
    pf.require(row and isinstance(row.payload_json, dict) and row.payload_json.get("pack"), "missing_plan")
    d = dict(row.payload_json)
    pf.require((d.get("garment_code") or "C1717") == sku and
               d.get("picked_at") == pf.when(picked.picked_at).isoformat(), "picked_changed")
    image = one(select(pf.Image).where(pf.Image.tenant_id == tenant, pf.Image.listing_key == key,
        pf.Image.pack_id == d["pack"], pf.Image.garment_code == sku, pf.Image.slot == 1,
        pf.active_image(tenant)))
    pf.require(image and image.output_sha256 == d.get("qa", {}).get("1")
               and pf.usable_images([image], d), "main_changed")
    job = current_jobs(db, tenant, [key], lock=writing).get(key)
    audit = inspect(tenant, key, d, job)
    assets = {a["id"]: a for a in project_design_assets(job) if a.get("source") == "mapped"} if audit["views"] else {}
    for view in audit["views"]:
        asset = assets.get(view["id"])
        pf.require(asset and asset["output_sha256"] == view["sha"], "design_changed")
        view.update(thumbnail=asset["thumbnail_url"], original=asset["original_url"])
    if not writing:
        return audit
    pf.require(actor and decision.version == audit["version"] and d.get("state") in
               ("available", "complete", "deferred", "review"), "review_changed")
    if decision.choice == "confirm":
        pf.require(decision.checked and audit["views"] and confirmable(audit["views"],
                   decision.positions, decision.photos, d["placement"]), "check_positions_and_photos")
        # Exclude generated roles, original designs and source bytes from product evidence.
        internal = {a["sha"] for a in audit["views"]} | {d.get("source"), image.output_sha256}
        if decision.photos:
            internal.update(db.scalars(select(pf.Image.output_sha256).where(
                pf.Image.tenant_id == tenant, pf.Image.listing_key == key,
                pf.Image.pack_id == d["pack"], pf.Image.garment_code == sku)))
        pf.require(internal.isdisjoint(decision.photos.values()), "real_photos_required")
    proof = dict(scope=audit["scope"], choice=decision.choice, checked=decision.checked,
                 positions=decision.positions if decision.choice == "confirm" else [],
                 photos=decision.photos if decision.choice == "confirm" else {},
                 at=pf.utcnow().isoformat(), actor=str(actor))
    d[KEY] = proof
    d["print_pending"] = decision.choice != "confirm"
    if "1" in d.get("gallery_approvals", {}):
        previous = d["gallery_approvals"]
        d["gallery_approvals"] = {**previous, "1": {**previous["1"],
            "mode": "operator_print_check" if decision.choice == "confirm" else "print_review_required"}}
    row.payload_json = d
    db.add(AuthAuditEventModel(tenant_id=tenant, actor_id=actor, action="picked_print_review",
        detail_json=dict(listing_key=key, garment=sku, pack=d["pack"], choice=decision.choice,
                         scope=audit["scope"], positions=proof["positions"])))
    result = inspect(tenant, key, d, job)
    db.commit()
    return summary(result)
