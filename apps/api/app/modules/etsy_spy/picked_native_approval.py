"""Approve native Picked images (C1717, G180, G185, G500) without changing print or SMS readiness.

Only immutable private receipts from an existing, authenticated dispatch qualify.
The two reads around Drive I/O must agree. No image generation or synthetic Send.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import time
from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import select, text

from app.core.database import SessionLocal
from . import picked_neck as neck
from . import internal_review as ir, picked_fleet as pf, sms_listing_idea_lifecycle as sms
from .garment_bundles import all_bundle_entity_ids, parse_plan_entity_id, plan_entity_id

TENANT = "creative-assets-prod"
POLICY = "picked-native-auto-v1"
PILOTS = frozenset({
    "8cd4ce4d5af9bae2d64f8487a310c2ee4357d5d64142573ac34977fe16ff5a3e",
    "e4a0ef459b9114b1fa2f5e36604ff8fd7c4be7fc3c5778670641ba793e20945a",
    "e1ebcca4fdc5f1d1be9255477c35a38b72be181384f871db8088a1c35cc2a5f0",
})
LOG = logging.getLogger("app.etsy_spy.picked_approval")


def enabled():
    return (os.getenv("CAM_PICKED_NATIVE_AUTO", "1") == "1"
            and pf.admission_mode(TENANT, pf.VISUAL) == "live")


def approved_keys(db, tenant, keys):
    """Only exact saved outputs receive a gallery approval, never Muse credit."""
    if not keys:
        return set()
    expanded = {eid for k in keys for eid in all_bundle_entity_ids(k)}
    result = set()
    plans = [(parse_plan_entity_id(r.entity_id)[0], r.payload_json) for r in db.scalars(
        pf.rows(tenant).where(pf.Job.entity_id.in_(expanded)))]
    for listing, old in db.execute(pf.rows(tenant, pf.HISTORY).with_only_columns(
            pf.Job.payload_json["listing"].as_string(), pf.Job.payload_json["previous"]
    ).where(pf.Job.payload_json["listing"].as_string().in_(keys))):
        plans.append((listing, old))
    for listing, d in plans:
        prior = d.get("neck_previous", {})
        if prior.get("scope") in neck.TARGETS and prior.get("output_sha256"):
            result.add((listing, d["pack"], 1, prior["output_sha256"]))
        for prev in d.get("main_revisions_previous", ()):
            if isinstance(prev, dict) and prev.get("output_sha256"):
                result.add((listing, d["pack"], 1, prev["output_sha256"]))
        for n, evidence in d.get("gallery_approvals", {}).items():
            if n == "1" and d.get("print_pending"):
                continue
            digest = evidence.get("sha")
            if (evidence.get("policy") == POLICY and digest and n in d.get("saved", {})
                    and d["saved"][n][-1] == digest == d.get("qa", {}).get(n)):
                result.add((listing, d["pack"], int(n), digest))
    return result


def binding(tenant, key, plan, hashes):
    return pf.proof("|".join([tenant, key, plan["pack"], plan["source"], plan["design"],
                              *(hashes[n] for n in range(1, 11))]))


def inspect(db, tenant, key, *, final=False):
    lkey, sku = parse_plan_entity_id(key)
    if final:
        if db.get_bind().dialect.name == "postgresql":
            db.execute(text("SET LOCAL lock_timeout = '2s'"))
        pf.lock(db, tenant)
        pf.require(db.scalar(select(pf.Picked).where(pf.Picked.tenant_id == tenant,
            pf.Picked.listing_key == lkey).with_for_update()), "no_longer_picked")
    pf.require(not sms.render_blocked(db, tenant, lkey), "sms_discarded")
    q = pf.rows(tenant).where(pf.Job.entity_id == key)
    plan = db.scalar(q.with_for_update() if final else q)
    pf.require(plan is not None, "missing_plan")
    d = plan.payload_json
    pf.require((d.get("garment_code") or "C1717") == sku, "garment_mismatch")
    pf.require(d.get("visual_policy") == pf.VISUAL and d.get("reason") in ("unconfirmed", "busy")
               and d.get("child") and plan.claimed_by and d.get("token_hash"), "not_a_held_role")
    images = pf.inspect_plan(db, tenant, plan, allowed=("review",))
    revising = neck.active(tenant, lkey, d)
    pf.require(not d.get("neck_revision") or revising, "neck_changed")
    hashes = {i.slot: i.output_sha256 for i in images}
    if revising:
        pf.require(hashes.pop(1, None) == d["saved"]["1"][3], "prior_main_changed")
    batch = []
    items = [(r, r.payload_json) for r in db.scalars(ir._query(tenant).where(pf.Job.entity_id == lkey))]
    side = not revising and sku == "C1717" and d["slot"] != 1 and neck.target(tenant, lkey, d) and any(
        i.get("stock_main", {}).get("dispatch") == d["child"] and i.get("pack_id") == d["pack"]
        for _, i in items)
    if side:
        pf.require(hashes.pop(1, None) == d["saved"]["1"][3], "prior_main_changed")
    for r, item in items:
        if side and item.get("stock_main", {}).get("dispatch") != d["child"]:
            continue
        if (item.get("kind") != "picked_preview" or item.get("pack_id") != d["pack"]
                or (item.get("garment_code") or "C1717") != sku
                or item["slot"] in hashes):
            continue
        if revising and item["slot"] == 1 and item.get("stock_main", {}).get(
                "dispatch", item["source_job_id"]) != d["child"]:
            continue
        if neck.front(tenant, item["slot"], item["placement"], sku):
            pf.require(neck.verified(lkey, item), "missing_neck_review")
        if revising or side:
            pf.require(item["slot"] == 1 and item["output_sha256"] != d["saved"]["1"][3],
                       "wrong_revision")
            item = dict(item, neck_revision=side or d["neck_revision"])
        pf.require(ir._allowed(db, tenant, lkey, item, r.claimed_by), "not_bound_to_dispatch")
        pf.require(item["width"] == item["height"] and 1254 <= item["width"] <= 2000
                   and item["review_only"] is True and item["print_ready"] is False, "native_size")
        batch.append((r.id, item))
    batch.sort(key=lambda pair: pf.ORDER.index(pair[1]["slot"]))
    if not batch:
        pf.require(not neck.front(tenant, d["slot"], d["placement"], sku), "missing_neck_review")
        saved = d.get("saved", {}).get(str(d["slot"]))
        current = next((i for i in images if i.slot == d["slot"]), None)
        pf.require(current is not None and saved == [plan.claimed_by, d["token_hash"],
                   d["child"], current.output_sha256] and current.native_width == current.native_height
                   and 1254 <= current.native_width <= 2000 and current.drive_file_id
                   and current.drive_thumbnail_id and str(current.slot) not in d.get("qa", {}),
                   "no_image_receipt")
    for _, item in batch:
        n = item["slot"]
        pf.require(n == next((s for s in pf.ORDER if s not in hashes), None)
                   and item["output_sha256"] not in hashes.values(), "duplicate_or_skipped_slot")
        pf.new_output(db, plan, item["output_sha256"])
        hashes[n] = item["output_sha256"]
    pilot = any("set_id" in item for _, item in batch)
    if pilot:
        pf.require(sku == "C1717" and len(batch) == 9 and set(hashes) == set(pf.ORDER)
                   and binding(tenant, lkey, d, hashes) in PILOTS, "pilot_changed")
    else:
        pf.require(len(batch) <= 1 and (not batch or batch[0][1]["slot"] == (1 if side else d["slot"])),
                   "wrong_role")
    stamp = (plan.id, plan.claimed_by, d["child"], d["token_hash"], d["pack"], d["design"],
             d["source"], d["picked_at"], hashes, batch)
    return plan, images, batch, stamp, pilot


def read_png(tenant, identity, item):
    from .image_agent import _storage_path
    path = _storage_path(tenant, identity)
    pf.require(path.is_file() and not path.is_symlink() and path.stat().st_size <= ir.LIMIT, "private_file")
    data = path.read_bytes()
    pf.require(hashlib.sha256(data).hexdigest() == item["output_sha256"], "private_digest")
    return data


async def stage(tenant, key, identity, item):
    from .imagegen_drive import store_listing_output_to_drive
    from .garment_color_observation import safe_observe
    from . import private_review_drive as storage
    from .private_png_locations import lookup
    lkey, sku = parse_plan_entity_id(key)
    source = None
    if tenant == storage.TENANT:
        with SessionLocal() as session:
            source = lookup(session, tenant, identity, item["output_sha256"])
    if source:
        png = await storage.read(tenant, source[0], item["output_sha256"], source[1])
    else:
        png = await asyncio.to_thread(read_png, tenant, identity, item)
    remote = await store_listing_output_to_drive(
        tenant_id=tenant, pack_id=item["pack_id"], slot=item["slot"], digest=item["output_sha256"],
        png=png, listing_id=lkey, design_sha256=item["design_sha256"], placement=item["placement"],
        garment_code=sku, expected_slots=10,
        **({"main_revision_number": 1} if item.get("neck_revision") else {}))
    pf.require(remote["native_width"] == item["width"] and remote["native_height"] == item["height"]
               and remote["drive_file_id"] != remote["drive_thumbnail_id"]
               and remote["drive_checksum_verified"] == {"original": True, "thumbnail": True},
               "drive_verification")
    obs = await asyncio.to_thread(safe_observe, png, sku=sku, slot=item["slot"],
                                  image_sha=item["output_sha256"])
    return {**{k: remote[k] for k in ("drive_folder_id", "drive_thumbnail_folder_id",
            "drive_file_id", "drive_thumbnail_id", "thumbnail_sha256", "native_width", "native_height")},
            "garment_color_observation": obs}


def publish(db, tenant, key, stamp, staged):
    lkey, sku = parse_plan_entity_id(key)
    plan, images, batch, current, pilot = inspect(db, tenant, key, final=True)
    pf.require(current == stamp and set(staged) == {identity for identity, _ in batch}, "review_changed")
    d = dict(plan.payload_json)
    saved, qa = dict(d.get("saved", {})), dict(d.get("qa", {}))
    visual, approvals = dict(d.get("visual_passes", {})), dict(d.get("gallery_approvals", {}))
    confirmed = []
    for identity, item in batch:
        slot, sha = item["slot"], item["output_sha256"]
        row = pf.Image(tenant_id=tenant, listing_key=lkey, pack_id=d["pack"], slot=slot,
            garment_code=sku, design_sha256=d["design"], source_sha256=d["source"],
            placement=d["placement"], output_sha256=sha, source_job_id=item["source_job_id"],
            **staged[identity])
        if item.get("neck_revision"):
            prior = next(i for i in images if i.slot == 1)
            images = [i for i in images if i.slot != 1]
            d["neck_revision"] = item["neck_revision"]
            row = neck.swap(prior, row, d, pf)
        if slot == 1:
            d.pop("print_risk", None)
            if item.get("print_risk"):
                d["print_risk"] = item["print_risk"]
        if item.get("neck_review"):
            d["neck_review"] = item["neck_review"]
        if item.get("stock_main"):
            d["stock_main"] = item["stock_main"]
        saved[str(slot)] = [plan.claimed_by, d["token_hash"], row.source_job_id, sha]
        pf.colors10.attach(row, d)
        confirmed.append((identity, row))
        db.add(row)
    if not batch:
        confirmed.append((None, next(i for i in images if i.slot == d["slot"])))
    for identity, row in confirmed:
        n, sha = str(row.slot), row.output_sha256
        qa[n] = sha
        if row.slot in pf.VISUAL_SOURCES or (d.get("anchor_version") and row.slot in pf.anchor.WEAR):
            visual[n] = sha
        approvals[n] = {"policy": POLICY, "sha": sha, "receipt": identity,
            "mode": ("neck_verified" if row.slot == 1 and d.get("neck_review") else
                     "user_approved_set" if pilot else "default_approval"),
            "at": pf.utcnow().isoformat()}
    all_images = images + [row for _, row in confirmed] if batch else images
    last = confirmed[-1][1]
    d.update(saved=saved, qa=qa, visual_passes=visual, gallery_approvals=approvals)
    result = pf.receipt_state(d, [i for i in all_images if i.slot != last.slot], last.slot,
                              last.output_sha256, qa)
    pf.require(result in ("available", "complete") and pf.receipts_match(all_images, d)
               and pf.usable_images(all_images, d) and pf.visual_ready(d, all_images, pf.VISUAL)
               and len({i.drive_folder_id for i in all_images}) == 1, "approval_conflict")
    if last.slot == 1 and d["slot"] != 1 and batch and batch[0][1].get("stock_main"):
        pf.require(result == "available" and pf.choose_slot(all_images) == d["slot"], "held_role_changed")
        result = d["state"]
    else:
        d.update(state=result, slot=pf.choose_slot(all_images) or last.slot, retry_at=0)
        d.pop("reason", None)
    from . import print_review
    if print_review.enabled(tenant, d) and any(r.slot == 1 for _, r in confirmed):
        status = print_review.inspect(tenant, lkey, d, print_review.current_jobs(db, tenant, [lkey]).get(lkey))
        if not status["ready"]:
            # The file is durable, but no continuation may consume it yet.
            d["print_pending"] = True
            approvals["1"]["mode"] = "print_review_required"
        else:
            d.pop("print_pending", None)
    plan.payload_json = d
    db.flush()
    pf.require(not sms.render_blocked(db, tenant, lkey), "sms_discarded")
    db.commit()
    return result


async def approve(tenant, key, factory=SessionLocal):
    lkey, _ = parse_plan_entity_id(key)
    with factory() as db:
        _, _, batch, stamp, _ = inspect(db, tenant, key)
    staged = {}
    for identity, item in batch:
        with factory() as db:
            pf.require(not sms.render_blocked(db, tenant, lkey), "sms_discarded")
        staged[identity] = await stage(tenant, key, identity, item)
    with factory() as db:
        return publish(db, tenant, key, stamp, staged)


def pending(db, tenant):
    """Wait for durable delivery, not a count, a timeout or an old private receipt."""
    cutoff = pf.utcnow() - timedelta(seconds=30)
    receipts = set()
    stock_receipts = set()
    sets = set()
    for lkey, item in db.execute(ir._query(tenant).with_only_columns(
            pf.Job.entity_id, pf.Job.payload_json).where(pf.Job.created_at <= cutoff,
                pf.Job.payload_json["kind"].as_string() == "picked_preview")):
        sku = item.get("garment_code") or "C1717"
        peid = plan_entity_id(lkey, sku)
        if "stock_main" in item:
            stock_receipts.add((peid, item["pack_id"], item["stock_main"]["dispatch"]))
            continue
        receipts.add((peid, item["pack_id"], item.get("parent_job_id", item["source_job_id"])))
        if item.get("set_id"):
            sets.add(peid)
    queue = []
    for peid, d in db.execute(pf.rows(tenant).with_only_columns(pf.Job.entity_id,
            pf.Job.payload_json).where(pf.Job.payload_json["state"].as_string() == "review")):
        lkey, _ = parse_plan_entity_id(peid)
        if sms.render_blocked(db, tenant, lkey):
            continue
        n = str(d.get("slot"))
        grant = (peid, d.get("pack"), d.get("child"))
        if (d.get("reason") in ("unconfirmed", "busy") and d.get("visual_policy") == pf.VISUAL
                and (grant in receipts
                     or (grant in stock_receipts and d.get("stock_main", {}).get("dispatch") != d.get("child"))
                     or (n in d.get("saved", {}) and n not in d.get("qa", {})))):
            queue.append((peid not in sets, -len(d.get("saved", {})), peid))
    return [peid for _, _, peid in sorted(queue)]


async def serve():
    from app.core.database import engine
    delay = {}
    async def attempt(key):
        try:
            await asyncio.wait_for(approve(TENANT, key), timeout=420)
            delay.pop(key, None)
        except Exception as exc:
            delay[key] = time.monotonic() + 180
            code = exc.detail if isinstance(exc, HTTPException) else type(exc).__name__
            LOG.warning("Picked native approval deferred %s %s", pf.proof(key)[:10],
                        code if str(code).isidentifier() else type(exc).__name__)
    while enabled():
        try:
            work = []
            with engine.connect() as connection:
                acquired = connection.scalar(text("SELECT pg_try_advisory_lock(78217261408391)"))
                connection.commit()
                if acquired:
                    try:
                        with SessionLocal() as db:
                            queue = pending(db, TENANT)
                        work = [k for k in queue if delay.get(k, 0) <= time.monotonic()][:3]
                        if work:
                            await asyncio.gather(*(attempt(k) for k in work))
                    finally:
                        try:
                            connection.execute(text("SELECT pg_advisory_unlock(78217261408391)"))
                            connection.commit()
                        except Exception:
                            connection.invalidate()
                            raise
            await asyncio.sleep(3 if acquired and work else 25)
        except Exception as exc:
            LOG.warning("Picked approval scan deferred %s", type(exc).__name__)
            await asyncio.sleep(45)
