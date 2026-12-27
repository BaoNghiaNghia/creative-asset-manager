"""Operator-only, reviewed cutover for partial or previously retired Picked sets.

Run check first, then supply its exact fingerprint for a transactional cutover.
Never issue a Send or remove any old approval, image or dispatch. Production
workers must still pass the full live claim, start and receipt checks.
"""
import argparse
from collections import defaultdict
from hashlib import sha256
import json

from sqlalchemy import select, text

from app.core.database import SessionLocal
from app.modules.etsy_spy import picked_fleet as pf, internal_review as review
from app.modules.etsy_spy import image_agent as ia
from app.modules.image_orchestrator import lite_api, slot_rerun as sr

TENANT = "creative-assets-prod"
J = pf.Job


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def inspect_batch(db, tenant, phase, selected, *, allow_skill_only=False):
    if phase not in ("partial", "retired") or not selected or len(selected) > 100:
        raise ValueError("invalid scope")
    picked, history, gallery, muse, deleted = pf.snapshot(db, tenant)
    plans = {r.entity_id: r for r in db.scalars(pf.rows(tenant).where(J.entity_id.in_(selected)))}
    local, active = pf.legacy_inventory({w.entity_id: w for w in db.scalars(pf.rows(tenant, pf.ROSTER))})
    holds = {}
    sends = defaultdict(list)
    for s in db.scalars(select(J).where(J.tenant_id == tenant, J.job_type == pf.KIND,
            J.entity_type == pf.SEND, J.payload_json["listing"].as_string().in_(selected))):
        sends[s.payload_json["listing"]].append(s)
    previews = defaultdict(set)
    for v in db.scalars(review._query(tenant).where(J.entity_id.in_(selected))):
        i = v.payload_json
        if i.get("kind") == "picked_preview":
            previews[v.entity_id].add((i["pack_id"], i["slot"], i["output_sha256"]))
    competing = set(db.scalars(sr.query(tenant).with_only_columns(J.entity_id).where(
        J.entity_id.in_(selected), J.status.in_(sr.ACTIVE), J.cancellation_requested.is_(False))))
    prior = {j.entity_id: j.payload_json["snapshot"] for j in db.scalars(
        pf.rows(tenant, "etsy_picked_plan_history"))} if phase == "retired" else {}
    batch = {}
    for key in sorted(selected):
        row = plans.get(key)
        if not row or key not in picked or key in deleted or key in active or key in local or key in competing:
            holds[key] = "scope_or_reservation"
            continue
        d, images = row.payload_json, gallery[key]
        if (row.status != "completed" or row.lease_expires_at
                or (not allow_skill_only and (d.get("renewal") or d.get("render_policy")))
                or (allow_skill_only and d.get("render_policy") not in (None, pf.SKILL_ONLY))
                or d.get("legacy_images") or d.get("legacy_review")
                or d.get("picked_at") != pf.when(picked[key].picked_at).isoformat()
                or d.get("state") in ("reserved", "started")
                or not pf.receipts_match(images, d) or not pf.usable_images(images, d)):
            holds[key] = "plan_changed"
            continue
        master, why = pf.design(history[key])
        if not master or not all(d.get(a) == b for a, b in master.items()):
            holds[key] = why if not master else "design_changed"
            continue
        if phase == "partial":
            if not (0 < len(images) < 10 and d["state"] in ("available", "deferred")
                    and d.get("reason") in (None, "confirmed_empty", "source_check")
                    and d.get("visual_policy") == pf.VISUAL and not muse[key]
                    and all(i.drive_file_id and i.drive_thumbnail_id for i in images)):
                holds[key] = "partial_scope"
                continue
        else:
            snap = prior.get(str(d.get("retired")) + ":" + key, {})
            original = snap.get("data", {})
            if not (d["state"] == "review" and d.get("reason") == "operator_retired"
                    and not images and not d.get("child") and snap.get("id") == row.id
                    and original.get("pack") == d["pack"]
                    and original.get("reason") in ("unconfirmed", None)
                    and original.get("state") in ("review", "complete")
                    and all(original.get(a) == b for a, b in master.items())):
                holds[key] = "prior_review"
                continue
            if muse[key]:
                if not (len(muse[key]) == 1 and original.get("legacy_unsent_transfer")
                        and muse[key][0].id == d.get("handoff")
                        and (muse[key][0].payload_json.get(pf.FENCE) or {}).get("plan") == row.id
                        and pf.safe_release(db, muse[key][0], master, prior=row.id)):
                    holds[key] = "handoff"
                    continue
        if lite_api.reservation_blocks_legacy(db, tenant, key, fleet=True):
            holds[key] = "reserved"
            continue
        if any(pack == d["pack"] and (n, sha) not in {(i.slot, i.output_sha256) for i in images}
               for pack, n, sha in previews[key]):
            holds[key] = "pending_preview"
            continue
        events = sorted((s.entity_id, s.payload_json["slot"]) for s in sends[key])
        if (not events or any(s.cancellation_requested or s.status != "completed"
                or not s.claimed_by or not s.claimed_at or s.payload_json.get("plan") != row.id
                for s in sends[key]) or any((i.source_job_id, i.slot) not in events for i in images)):
            holds[key] = "send_changed"
            continue
        batch[key] = dict(listing=key, plan=row.id, previous=d, phase=phase, events=events,
            owner=row.claimed_by, claimed=row.claimed_at.isoformat() if row.claimed_at else None,
            images=sorted((i.slot, i.output_sha256, i.thumbnail_sha256, i.drive_file_id,
                           i.drive_thumbnail_id, i.source_job_id) for i in images))
    return batch, holds


def install(db, tenant, batch, proof, *, expedite=False):
    if not batch or digest([tenant, batch]) != proof:
        raise ValueError("changed inventory")
    for key, event in batch.items():
        d = event["previous"]
        row = db.scalar(pf.rows(tenant).where(J.entity_id == key).with_for_update()
                        .execution_options(populate_existing=True))
        if (not row or row.id != event["plan"] or row.payload_json != d or row.lease_expires_at
                or row.claimed_by != event["owner"] or row.cancellation_requested):
            raise ValueError("plan changed")
        pack = "sp-" + digest([tenant, key, d["pack"], pf.SKILL_ONLY, proof])[:40]
        if pack == d["pack"] or db.scalar(select(pf.Image.slot).where(
                pf.Image.tenant_id == tenant, pf.Image.pack_id == pack).limit(1)):
            raise ValueError("pack collision")
        pf.record(db, tenant, pf.HISTORY, d["pack"], dict(event, replacement=pack,
                  at=pf.utcnow().isoformat(), fingerprint=proof))
        identity = {a:d[a] for a in ("job", "asset", "design", "source", "placement", "picked_at")}
        if d.get("handoff"):
            identity.update(handoff=d["handoff"], legacy_unsent_transfer=True)
        prior_kids = sorted(set((d.get("renewal") or {}).get("children") or []) | {s for s, _ in event["events"]})
        extra_anchor = dict(anchor_version=pf.anchor.VERSION) if d.get("anchor_version") == pf.anchor.VERSION or expedite else {}
        prio = -2 if expedite else (0 if event["phase"] == "partial" else 1)
        row.payload_json = dict(identity, title="C1717", pack=pack, slot=1, state="available",
            saved={}, qa={}, visual_passes={}, child=None, retry_at=0, visual_policy=pf.VISUAL,
            render_policy=pf.SKILL_ONLY, require_ten_colors=True, **extra_anchor,
            renewal=dict(previous=d["pack"], children=prior_kids,
                         priority=prio, fingerprint=proof))
        row.claimed_by = row.claimed_at = None
    db.flush()
    db.expire_all()
    retained = {x.payload_json["listing"]:x.payload_json for x in db.scalars(
        pf.rows(tenant, pf.HISTORY).where(J.payload_json["fingerprint"].as_string() == proof))}
    if set(retained) != set(batch) or any(digest({k:retained[key][k] for k in event}) != digest(event)
                                         for key,event in batch.items()):
        raise ValueError("archive mismatch")
    picked, history, images, _, deleted = pf.snapshot(db, tenant)
    for key, event in batch.items():
        plan = pf.tracked(db, tenant, key)
        if (key not in picked or key in deleted or images[key] or not plan
                or plan.payload_json["pack"] != retained[key]["replacement"]
                or plan.payload_json["state"] != "available"
                or pf.design(history[key])[0] is None):
            raise ValueError("postcondition")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("phase", choices=("partial", "retired"))
    p.add_argument("keys", nargs="+")
    p.add_argument("--proof")
    p.add_argument("--mode", choices=("check", "test", "apply"), default="check")
    p.add_argument("--allow-skill-only", action="store_true")
    p.add_argument("--expedite", action="store_true")
    args = p.parse_args()
    keys = set(args.keys)
    if len(keys) != len(args.keys) or not all(pf.ID.fullmatch(k) for k in keys):
        raise ValueError("keys")
    with SessionLocal() as db:
        if args.mode == "check":
            db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        db.execute(text("SET LOCAL lock_timeout='2s'"))
        db.execute(text("SET LOCAL statement_timeout='15s'"))
        if args.mode != "check":
            if not ia.design_storage_capacity()["ready"] or pf.admission_mode(TENANT, pf.VISUAL) != "live":
                raise ValueError("not live")
            pf.lock(db, TENANT)
        batch, holds = inspect_batch(db, TENANT, args.phase, keys, allow_skill_only=args.allow_skill_only)
        proof = digest([TENANT, batch])
        print(json.dumps(dict(ready=len(batch), previous=sum(len(e["images"]) for e in batch.values()),
              phase=args.phase, holds=holds, proof=proof, mode=args.mode)), flush=True)
        if args.mode != "check":
            if (not args.proof or args.proof != proof or not batch or holds
                    or ia.claimed_today(db, TENANT) >= ia.daily_cap()):
                raise ValueError("review required")
            install(db, TENANT, batch, proof, expedite=args.expedite)
            if args.mode == "apply":
                db.commit()
                print("committed", len(batch))
            else:
                db.rollback()
                before, holds = inspect_batch(db, TENANT, args.phase, keys, allow_skill_only=args.allow_skill_only)
                if holds or digest([TENANT, before]) != proof:
                    raise ValueError("rollback changed")
                print("rollback verified")


if __name__ == "__main__":
    main()
