"""Gallery-only shade receipts. A worker's intended shade never authorizes SMS."""
from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from .sms_mockup_sync import resolve_color, SHA, digest

KEY = "picked_ten_plan"
SCHEMA = "CAM_PICKED_TEN_COLORS_V1"
ALLOWED_GARMENTS = frozenset({"C1717", "G180", "G185", "G500"})


class Report(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    listing: str = Field(pattern=r"^[0-9]{5,20}$")
    garment_code: Literal["C1717", "G180", "G185", "G500"] = "C1717"
    pack: str = Field(pattern=r"^sp-[a-f0-9]{40}$")
    design: str = Field(pattern=r"^[a-f0-9]{64}$")
    source: str = Field(pattern=r"^[a-f0-9]{64}$")
    placement: Literal["front", "back", "left_chest", "right_chest"]
    child: str = Field(pattern=r"^sg-[a-f0-9]{40}$")
    slot: int = Field(ge=1, le=10)
    revision: Literal[
        "SKILL_PLAN_C1717_ART_V2",
        "SKILL_PLAN_C1717_V1",
        "SKILL_PLAN_MULTI_GARMENT_ART_V1",
    ]
    plan_sha: str = Field(pattern=r"^[a-f0-9]{64}$")
    shades: list[str] = Field(min_length=7, max_length=7)


def swatch(slot, names, garment_code: str = "C1717"):
    sku = str(garment_code or "C1717").strip().upper()
    if (sku not in ALLOWED_GARMENTS or type(slot) is not int or not 1 <= slot <= 10
            or not isinstance(names, list) or len(names) != 7
            or any(not isinstance(s, str) or len(s) > 80 for s in names)
            or len(set(names)) != 7):
        raise ValueError("invalid_ten_plan")
    colors = [resolve_color(sku, name) for name in names]
    if any(c["name"] != name or not c.get("hex") for c, name in zip(colors, names)):
        raise ValueError("unknown_ten_shade")
    if slot == 3:
        return {"name": None, "hex": None}
    return colors[slot - 4 if slot >= 5 else 0]


def scope(tenant, key, pack, design, source, placement, garment_code: str = "C1717"):
    sku = str(garment_code or "C1717").strip().upper()
    if sku == "C1717":
        return digest([tenant, key, pack, design, source, placement])
    return digest([tenant, key, sku, pack, design, source, placement])


def evidence(row, plan):
    """Bind to immutable generation and output identities, including set and layout receipts."""
    sku = getattr(row, "garment_code", None)
    plan_sku = plan.get("garment_code") or sku or "C1717"
    if (sku not in ALLOWED_GARMENTS or sku != plan_sku or not row.source_job_id
            or not all(isinstance(x, str) and SHA.fullmatch(x)
                       for x in (row.design_sha256, row.source_sha256, row.output_sha256, plan["plan_sha"]))
            or plan["scope"] != scope(row.tenant_id, row.listing_key, row.pack_id,
                                      row.design_sha256, row.source_sha256, row.placement, sku)):
        raise ValueError("invalid_ten_identity")
    color = swatch(row.slot, plan["shades"], sku)
    return dict(schema=SCHEMA, scope=plan["scope"], slot=row.slot, garment_code=row.garment_code,
                source_job_id=row.source_job_id, output_sha256=row.output_sha256,
                color_name=color["name"], color_hex=color["hex"], color_source="generation_plan",
                plan_sha=plan["plan_sha"], shades=plan["shades"])


def observed_plan(row):
    raw = getattr(row, "sms_color_metadata", None)
    data = raw.get(KEY) if isinstance(raw, dict) else None
    if isinstance(data, dict):
        try:
            if data == evidence(row, data):
                return data
        except (KeyError, ValueError, TypeError, AttributeError):
            pass
    return None


def enrich(row, d, *, apply=True):
    """Idempotent; only fill gaps. No changes to manual, provider or SMS evidence."""
    from .sms_color_v3 import base_metadata
    plan = d.get(KEY)
    if not plan:
        return "pending"
    old = row.sms_color_metadata or {}
    if not isinstance(old, dict) or old.get("operator_assignment") or base_metadata(old):
        return "preserved"
    try:
        data = evidence(row, plan)
    except (KeyError, ValueError, TypeError, AttributeError):
        return "invalid"
    if KEY in old:
        return "unchanged" if old[KEY] == data else "conflict"
    if "extension_plan" in old:
        from .extension_color_evidence import row_plan
        existing = row_plan(row)
        if not existing or existing.get("color_name") != data["color_name"]:
            return "conflict"
    if apply:
        row.sms_color_metadata = {**old, KEY: data}
    return "saved"


def reconcile(db, device, report, apply):
    """Called under the fleet lock after authentication. Do not advance any role."""
    from . import picked_fleet as pf
    from .garment_bundles import plan_entity_id
    tenant, key, sku = device.tenant_id, report.listing, report.garment_code
    plan_eid = plan_entity_id(key, sku)
    try:
        swatch(report.slot, report.shades, sku)
    except (ValueError, TypeError):
        return "invalid"
    plan = db.scalar(pf.rows(tenant).where(pf.Job.entity_id == plan_eid).with_for_update())
    if not plan:
        return "unavailable"
    d = plan.payload_json
    if (d.get("garment_code") or "C1717") != sku:
        return "unavailable"
    grant = d.get("saved", {}).get(str(report.slot))
    if (not grant or len(grant) != 4 or grant[0] != device.id or grant[2] != report.child
            or d.get("visual_policy") != pf.VISUAL
            or any(d.get(k) != getattr(report, k) for k in ("pack", "design", "source", "placement"))):
        return "unavailable"
    sent = db.scalar(pf.rows(tenant, pf.SEND).where(
        pf.Job.entity_id == report.child, pf.Job.claimed_by == device.id))
    if not sent or sent.payload_json != dict(plan=plan.id, listing=plan_eid, slot=report.slot):
        return "unavailable"
    member = db.scalar(select(pf.Picked).where(
        pf.Picked.tenant_id == tenant, pf.Picked.listing_key == key).with_for_update())
    if not member or pf.when(member.picked_at).isoformat() != d.get("picked_at"):
        return "unavailable"
    rows = db.scalars(select(pf.Image).where(
        pf.Image.tenant_id == tenant, pf.Image.listing_key == key,
        pf.Image.pack_id == report.pack).order_by(pf.Image.slot).with_for_update()).all()
    if (not pf.usable_images(rows, d) or not pf.receipts_match(rows, d) or not any(r.slot == report.slot for r in rows)
            or any(d.get("saved", {}).get(str(r.slot), [])[2:] != [r.source_job_id, r.output_sha256]
                   for r in rows)
            or db.scalar(select(pf.Deleted.slot).where(pf.Deleted.tenant_id == tenant,
                pf.Deleted.listing_key == key, pf.Deleted.pack_id == report.pack).limit(1)) is not None):
        return "stale"
    scope_id = scope(tenant, key, report.pack, report.design, report.source, report.placement, sku)
    prior = d.get(KEY)
    if prior and (prior.get("scope") != scope_id or prior.get("shades") != report.shades):
        return "conflict"
    record = prior or {
        "scope": scope_id,
        "shades": report.shades,
        "plan_sha": report.plan_sha,
        "revision": report.revision,
        "child": report.child,
        **({"garment_code": sku} if sku != "C1717" else {}),
    }
    new = {**d, KEY: record}
    changes = []
    for row in rows:
        status = enrich(row, new, apply=False)
        if status in ("invalid", "conflict"):
            return status
        if status == "saved":
            changes.append(row)
    if not changes and prior:
        return "unchanged"
    if not apply:
        return "would_save"
    for row in changes:
        enrich(row, new)
    if not prior:
        plan.payload_json = new
    return "saved"


def bind_start(tenant, listing, payload, child, report):
    """An authorized start can pin a palette but never replace one or grant QA."""
    from . import picked_fleet as pf
    sku = payload.get("garment_code") or "C1717"
    pf.require(report.child == child and report.listing == listing and
               report.garment_code == sku and
               payload.get("visual_policy") == pf.VISUAL and
               all(payload.get(k) == getattr(report, k)
                   for k in ("pack", "source", "design", "placement", "slot")), "color_plan_identity")
    try:
        swatch(report.slot, report.shades, sku)
    except (TypeError, ValueError):
        pf.require(False, "invalid_color_plan")
    scope_id = scope(tenant, listing, report.pack, report.design, report.source, report.placement, sku)
    prior = payload.get(KEY)
    if prior:
        pf.require(prior["scope"] == scope_id and prior["shades"] == report.shades, "color_plan_changed")
    else:
        payload[KEY] = {
            "scope": scope_id,
            "shades": report.shades,
            "plan_sha": report.plan_sha,
            "revision": report.revision,
            "child": child,
            **({"garment_code": sku} if sku != "C1717" else {}),
        }


def attach(row, payload):
    """Apply only the already bound palette within the existing receipt transaction."""
    from . import picked_fleet as pf
    if payload.get(KEY):
        pf.require(enrich(row, payload) in ("saved", "preserved", "unchanged"), "color_receipt_conflict")
