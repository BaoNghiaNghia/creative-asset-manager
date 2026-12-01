"""Read-only observation of active video claims, independent of heartbeat."""
from sqlalchemy import select
from .model import CamMuseCommand as C, CamMuseJob as J
from .image_watch import age,safe_id

WARN=1800
CRITICAL=3600


def snapshots(db,tenant):
    commands=list(db.execute(select(C,J).join(J,(J.tenant_id==C.tenant_id)&
        (J.listing_key==C.listing_key)).where(C.tenant_id==tenant,
        C.status=="claimed",C.phase=="create_video",C.action!="execute_task")
        .order_by(C.command_id).limit(100)))
    rows=[]
    covered=set()
    for c,j in commands:
        covered.add(j.listing_key)
        rows.append((c,j))
    for j in db.scalars(select(J).where(J.tenant_id==tenant,J.status=="claimed")
            .order_by(J.listing_key).limit(100)):
        if j.listing_key not in covered:
            rows.append((None,j))
    out=[]
    for c,j in rows[:100]:
        receipts=j.output_receipts if isinstance(j.output_receipts,dict) else {}
        uploads=receipts.get("drive_uploads")
        uploads=uploads if isinstance(uploads,dict) else {}
        saved=sorted({str(k)+":"+v["sha256"] for k,v in uploads.items()
            if k in ("9:16","16:9") and isinstance(v,dict)
            and v.get("storageVerified") is True and isinstance(v.get("sha256"),str)
            and len(v["sha256"])==64})
        details=c.details if c and isinstance(c.details,dict) else {}
        worker=details.get("museWorkerOwner") or receipts.get("museWorkerOwner") or "legacy"
        key=("command:"+c.command_id if c else "job:"+j.listing_key)
        generation=str(c.attempts if c else "-")+":"+str(j.attempts)
        out.append({"key":key,"generation":generation,"worker":safe_id(worker),
                    "listing":safe_id(j.listing_key),"saved":saved})
    return out


def evaluate(prior,rows,now):
    observed={}
    alerts=[]
    for row in rows:
        key=row["key"]
        old=(prior or {}).get(key) or {}
        if old.get("generation")!=row["generation"]:
            old={}
        # Remember every verified identity in this claim, so removal/replay
        # of an old receipt cannot masquerade as fresh progress.
        known=set(old.get("known",old.get("saved",[])))
        new_saved=set(row["saved"])-known
        last=old.get("lastProgressAt") if old and not new_saved else now.isoformat()
        observed[key]={"generation":row["generation"],"saved":row["saved"],
                       "known":sorted(known|set(row["saved"]))[:32],
                       "lastProgressAt":last}
        seconds=age(now,last) or 0
        if seconds>=WARN:
            name="video-lease:"+key.split(":",1)[1]
            alerts.append({"id":name,"severity":"error" if seconds>=CRITICAL else "warning",
                "message":f'{row["worker"]} listing {row["listing"]}: no new verified video for {seconds//60} min ({len(row["saved"])} saved).',
                "telegram":f'{row["worker"]} | SP {row["listing"]}: {seconds//60} phút chưa có MP4 mới ({len(row["saved"])}/2).'})
    return observed,alerts


def collect(db,tenant,prior,now):
    return evaluate(prior,snapshots(db,tenant),now)