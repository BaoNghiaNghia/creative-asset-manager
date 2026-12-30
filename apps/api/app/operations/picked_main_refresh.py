"""Review, then renew only proven stale roles. Never delete a PNG or a Send."""
from collections import defaultdict
import argparse
import json

from sqlalchemy import select, text

from app.core.database import SessionLocal
from app.modules.etsy_spy import picked_fleet as pf, picked_colors as pc
from app.modules.etsy_spy import picked_main_anchor as policy, picked_neck as neck
from app.modules.etsy_spy import sms_mockup_incremental as inc
from app.modules.etsy_spy import internal_review as ir
from app.modules.image_orchestrator import lite_api, slot_rerun as sr
from app.operations.picked_skill_renew import TENANT, digest


def stale_detail(d, images, expected):
    """An operator identified the wrong artwork on one inherited detail."""
    slots = {i.slot: i for i in images}
    if (len(images) != 10 or set(slots) != set(range(1, 11))
            or d.get("state") != "complete" or d.get("anchor_version") != policy.VERSION
            or d.get("render_policy") != pf.SKILL_ONLY or not d.get("stock_main")
            or not policy.ready(d) or not policy.valid(policy.palette(d))
            or "2" in d["main_inputs"] or not expected
            or slots[2].output_sha256 != expected
            or slots[2].created_at >= slots[1].created_at):
        raise ValueError("stale_detail_not_proven")
    return [2]


def prioritize_waiting(d, archived):
    """Reorder a proven unclaimed Main renewal without touching any receipt."""
    renewal = d.get("renewal") or {}
    if (not archived or not renewal.get("fingerprint") or not d.get("pack")
            or d.get("state") != "available" or d.get("slot") != 1 or d.get("child")
            or d.get("saved") or d.get("qa") or d.get("retry_at") or d.get("reason")
            or d.get("anchor_version") != policy.VERSION or d.get("render_policy") != pf.SKILL_ONLY
            or not policy.valid(d.get("anchor_shades")) or renewal.get("priority") != 0
            or archived.get("replacement") != d["pack"] or archived.get("target") != d["anchor_shades"]
            or archived.get("fingerprint") != renewal["fingerprint"]
            or archived.get("redo") != list(range(1, 11))
            or archived.get("children") != renewal.get("children")):
        raise ValueError("not_waiting_for_main")
    return {**d, "renewal": {**renewal, "priority": -2}}


def inspect(db, tenant, scope, primary=False, *, detail=None, expedite=False):
    if ((detail is not None and (len(scope) != 1 or primary or expedite))
            or (expedite and (primary or not scope))):
        raise ValueError("invalid selection")
    picked, history, gallery, muse, deleted = pf.snapshot(db, tenant)
    plans = {r.entity_id:r for r in db.scalars(pf.rows(tenant))}
    local, active = pf.legacy_inventory({w.entity_id:w for w in db.scalars(pf.rows(tenant,pf.ROSTER))})
    competing = set(db.scalars(sr.query(tenant).with_only_columns(pf.Job.entity_id).where(
        pf.Job.status.in_(sr.ACTIVE), pf.Job.cancellation_requested.is_(False))))
    sends = defaultdict(list)
    for j in db.scalars(select(pf.Job).where(pf.Job.tenant_id==tenant,
            pf.Job.job_type==pf.KIND, pf.Job.entity_type==pf.SEND)):
        sends[j.payload_json["listing"]].append(j)
    previews = defaultdict(set)
    for r in db.scalars(ir._query(tenant)):
        v=r.payload_json
        if v.get("kind")=="picked_preview":
            previews[r.entity_id].add((v["pack_id"],v["slot"],v["output_sha256"]))
    batch, holds = {}, {}
    for key in sorted(scope or plans):
        row = plans.get(key)
        images = gallery.get(key, [])
        if (not row or key not in picked or key in deleted or key in local or key in active
                or key in competing or muse.get(key) or lite_api.reservation_blocks_legacy(db,tenant,key,fleet=True)):
            holds[key]="not_eligible"
            continue
        d=row.payload_json
        if expedite:
            previous = (d.get("renewal") or {}).get("previous")
            master, _ = pf.design(history[key])
            archive = db.scalar(pf.rows(tenant, pf.HISTORY).where(pf.Job.entity_id == previous)) if previous else None
            if (not archive or archive.payload_json.get("listing") != key
                    or not master or any(d.get(a) != value for a, value in master.items())
                    or d.get("picked_at") != pf.when(picked[key].picked_at).isoformat()
                    or any(s.cancellation_requested or s.status != "completed" or not s.claimed_by
                           or not s.claimed_at or s.payload_json.get("plan") != row.id for s in sends[key])
                    or row.lease_expires_at or row.claimed_by or row.cancellation_requested
                    or row.status != "completed" or images or (picked[key].listing_idea_draft or {}).get(inc.KEY)
                    or {s.entity_id for s in sends[key]} != set(pf.prior_children(row))):
                holds[key] = "changed_renewal"
                continue
            try:
                prioritize_waiting(d, archive.payload_json)
            except ValueError as exc:
                holds[key] = str(exc)
                continue
            batch[key] = dict(listing=key, plan=row.id, previous=d, redo=[], expedite=True,
                              archive=archive.payload_json)
            continue
        if (not images or row.lease_expires_at or row.cancellation_requested or row.status!="completed"
                or d["state"] not in ("complete","available") or (d.get("anchor_version") and detail is None)
                or d.get("neck_revision") or d.get("legacy_images") or d.get("handoff")
                or d.get("render_policy") not in (None,pf.SKILL_ONLY) or d.get("visual_policy")!=pf.VISUAL
                or (not d.get("render_policy") and not d.get("view"))
                or d["picked_at"]!=pf.when(picked[key].picked_at).isoformat()
                or (picked[key].listing_idea_draft or {}).get(inc.KEY)
                or not pf.receipts_match(images,d) or not pf.usable_images(images,d)):
            holds[key]="scope_or_previous_delivery"
            continue
        master,_=pf.design(history[key])
        if not master or any(d.get(k)!=v for k,v in master.items()):
            holds[key]="design_changed"
            continue
        if (not d.get(pc.KEY) or any(not i.drive_file_id or not i.drive_thumbnail_id or i.drive_manifest_id
                or d["qa"].get(str(i.slot))!=i.output_sha256
                or d.get("gallery_approvals",{}).get(str(i.slot),{}).get("sha")!=i.output_sha256
                or set(i.sms_color_metadata or {})!={pc.KEY}
                or not pc.observed_plan(i) or pc.observed_plan(i)!=pc.evidence(i,d[pc.KEY]) for i in images)
                or len({i.drive_folder_id for i in images})!=1):
            holds[key]="evidence"
            continue
        names=d[pc.KEY]["shades"]
        try:
            target, redo=policy.changes(images,names,replace_primary=primary)
            if detail is not None:
                if redo or target != names:
                    raise ValueError("other_photos_stale")
                redo = stale_detail(d, images, detail)
        except ValueError as e:
            holds[key]=str(e)
            continue
        if not redo and target==names:
            holds[key]="no_change"
            continue
        if 1 in redo and not d.get("stock_main"):
            holds[key]="retain_original_main"
            continue
        if any(pack==d["pack"] and (n,sha) not in {(i.slot,i.output_sha256) for i in images}
               and not (n==1 and d.get("neck_previous",{}).get("output_sha256")==sha)
               and not (n==1 and any(isinstance(p,dict) and p.get("output_sha256")==sha for p in d.get("main_revisions_previous",())))
               for pack,n,sha in previews[key]):
            holds[key]="late_preview"
            continue
        old=set(pf.prior_children(row))|{i.source_job_id for i in images}
        if d.get("stock_main"):
            if not d.get("neck_review") or not d["neck_review"].get("passed"):
                holds[key]="main_unverified"
                continue
            old.discard(d["saved"]["1"][2])
            old.add(d["stock_main"]["dispatch"])
        if d.get("neck_previous"):
            old.add(d["neck_previous"]["source_job_id"])
            older=neck.SUPERSEDED.get(d["neck_previous"].get("scope"))
            if older:
                old.add(older)
        for prev in d.get("main_revisions_previous", ()):
            if isinstance(prev, dict) and prev.get("source_job_id"):
                old.add(prev["source_job_id"])
        # Some slots were retried after a closed, verified empty response.
        # A strictly earlier Send may be archived only under the same plan
        # and a newer actual stored receipt for that exact slot.
        times={j.entity_id:j.claimed_at for j in sends[key]}
        for j in sends[key]:
            if j.entity_id in old or not j.claimed_at:
                continue
            last=d["saved"].get(str(j.payload_json["slot"]))
            if last and times.get(last[2]) and times[last[2]] > j.claimed_at:
                old.add(j.entity_id)
        if ({j.entity_id for j in sends[key]}!=old or any(
                j.cancellation_requested or j.status!="completed" or not j.claimed_by or
                not j.claimed_at or j.payload_json.get("plan")!=row.id for j in sends[key])):
            holds[key]="send_conflict"
            continue
        batch[key]=dict(listing=key,plan=row.id,previous=d,redo=redo,target=target,children=sorted(old),
            files=sorted((i.slot,i.output_sha256,i.drive_file_id,i.drive_thumbnail_id) for i in images))
    return batch,holds


def apply(db,tenant,batch,proof,preferred):
    if not batch or digest([tenant,batch])!=proof:
        raise ValueError("changed scope")
    for key, event in batch.items():
        d=event["previous"]
        row=db.scalar(pf.rows(tenant).where(pf.Job.entity_id==key).with_for_update()
                      .execution_options(populate_existing=True))
        if (not row or row.id!=event["plan"] or row.payload_json!=d or row.lease_expires_at):
            raise ValueError("plan changed")
        if event.get("expedite"):
            if row.claimed_by or row.cancellation_requested or row.status != "completed":
                raise ValueError("plan claimed")
            row.payload_json = prioritize_waiting(d, event["archive"])
            continue
        existing=list(db.scalars(select(pf.Image).where(pf.Image.tenant_id==tenant,
            pf.Image.listing_key==key,pf.Image.pack_id==d["pack"]).with_for_update()))
        if sorted((i.slot,i.output_sha256,i.drive_file_id,i.drive_thumbnail_id) for i in existing)!=event["files"]:
            raise ValueError("changed photos")
        pack="sp-"+digest([tenant,key,"main-anchor-v1",d["pack"],event["target"],event["redo"]])[:40]
        if db.scalar(select(pf.Image.slot).where(pf.Image.tenant_id==tenant,pf.Image.pack_id==pack).limit(1)):
            raise ValueError("existing revision")
        pf.record(db,tenant,pf.HISTORY,d["pack"],dict(event,replacement=pack,at=pf.utcnow().isoformat(),fingerprint=proof))
        kept=[]
        for img in existing:
            if img.slot in event["redo"]:
                continue
            # Unchanged originals remain bound to the first generation in history.
            # Carry only their actual immutable identities, never another send.
            values={c.name:getattr(img,c.name) for c in pf.Image.__table__.columns}
            values.update(pack_id=pack,sms_color_metadata=None)
            new=pf.Image(**values)
            db.add(new)
            kept.append(new)
        slots={str(i.slot) for i in kept}
        state={a:d[a] for a in ("job","asset","source","design","placement","picked_at","visual_policy")}
        state.update(title="C1717",render_policy=pf.SKILL_ONLY)
        for name in ("saved","qa","visual_passes","gallery_approvals"):
            state[name]={k:v for k,v in d.get(name,{}).items() if k in slots}
        if "1" in slots:
            for name in ("stock_main","neck_review"):
                if name in d:
                    state[name]=d[name]
            state["main_inputs"]={k:state["qa"]["1"] for k in slots if int(k) in policy.WEAR}
        if event["redo"] == [2]:
            # The card is bound to unchanged slots 4-7. Carry its actual proof.
            state["panel_inputs"] = dict(d["panel_inputs"])
            if not policy.ready(state):
                raise ValueError("invalid panel evidence")
        state.update(pack=pack,slot=pf.choose_slot(kept),state="available",child=None,retry_at=0,
             require_ten_colors=True,anchor_version=policy.VERSION,anchor_shades=event["target"],
             renewal=dict(previous=d["pack"],children=event["children"],priority=-2 if key in preferred else 0,
                          fingerprint=proof))
        if not state["slot"] or not pf.receipts_match(kept,state) or not pf.usable_images(kept,state):
            raise ValueError("invalid carried receipts")
        row.payload_json=state
        row.claimed_by=row.claimed_at=None
    db.flush()
    db.expire_all()
    picked,_,gallery,_,deleted=pf.snapshot(db,tenant)
    for k,event in batch.items():
        d=pf.tracked(db,tenant,k).payload_json
        if event.get("expedite"):
            if (k not in picked or k in deleted or gallery[k]
                    or d != prioritize_waiting(event["previous"], event["archive"])):
                raise ValueError("priority postcondition")
            continue
        if (k not in picked or k in deleted or d["state"]!="available" or
                not pf.receipts_match(gallery[k],d) or not pf.usable_images(gallery[k],d)
                or len(gallery[k])+len(event["redo"])!=len(event["files"])):
            raise ValueError("postcondition")


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--mode",default="check",choices=["check","test","apply"])
    parser.add_argument("--keys",nargs="+",default=[])
    parser.add_argument("--priority",nargs="+",default=[])
    parser.add_argument("--proof")
    parser.add_argument("--replace-primary",action="store_true")
    parser.add_argument("--stale-detail-sha", help="Exact SHA-256 of one visually rejected inherited slot 2")
    parser.add_argument("--expedite-waiting", action="store_true", help="Prioritize only unclaimed full Main renewals")
    args=parser.parse_args()
    if args.expedite_waiting and args.priority:
        raise ValueError("invalid selection")
    if any(not pf.ID.fullmatch(k) for k in args.keys+args.priority):
        raise ValueError("invalid selection")
    with SessionLocal() as db:
        if args.mode=="check":
            db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        db.execute(text("SET LOCAL lock_timeout='3s'"))
        db.execute(text("SET LOCAL statement_timeout='25s'"))
        if args.mode!="check":
            if not args.keys or not args.proof or pf.admission_mode(TENANT,pf.VISUAL)!="live":
                raise ValueError("selection required")
            pf.lock(db,TENANT)
        batch,holds=inspect(db,TENANT,set(args.keys),args.replace_primary,
                            detail=args.stale_detail_sha, expedite=args.expedite_waiting)
        proof=digest([TENANT,batch])
        print(json.dumps(dict(proof=proof,ready={k:e["redo"] for k,e in batch.items()},holds=holds)),flush=True)
        if args.mode!="check":
            if args.proof!=proof or holds:
                raise ValueError("inventory changed")
            apply(db,TENANT,batch,proof,set(args.priority))
            if args.mode=="apply":
                db.commit()
                print("committed",len(batch))
            else:
                db.rollback()
                print("rolled back",len(batch))


if __name__=="__main__":
    main()
