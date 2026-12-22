"""Transition historical Fast/Candidate/design PNGs without rewriting immutable job payloads."""
import argparse
import asyncio
import hashlib

from sqlalchemy import select
from app.operations.drive_review_migration import snapshot, same, storage, locations, T, ia, SessionLocal
from app.modules.etsy_spy.design_artifacts import project_design_assets


def source(db, identity, key):
    job = db.scalar(select(ia.ProcessingJobModel).where(
        ia.ProcessingJobModel.tenant_id==T, ia.ProcessingJobModel.id==identity,
        ia.ProcessingJobModel.job_type==ia.EXTRACTION_JOB_TYPE,
        ia.ProcessingJobModel.status=="completed",
        ia.ProcessingJobModel.cancellation_requested.is_(False)).with_for_update())
    storage.require(job and any(x["id"]==key for x in project_design_assets(job)))
    original, sha = ia._design_media(job,key)
    return original, original.with_name(original.stem+".thumb.png"), sha


async def one(identity, key, mode):
    with SessionLocal() as db:
        a,b,sha=source(db,identity,key)
    sa,sb=snapshot(a),snapshot(b)
    storage.require(sa and sb and sb[2] <= 2*1024*1024)
    data,preview=a.read_bytes(),b.read_bytes()
    storage.require(hashlib.sha256(data).hexdigest()==sha)
    digest=hashlib.sha256(preview).hexdigest()
    original=locations.design_key(identity,key)
    thumb=locations.design_key(identity,key,"thumbnail")
    if mode=="check":
        return len(data)+len(preview)
    ref=await storage.put(T,original,sha,data)
    small=await storage.put(T,thumb,digest,preview)
    with SessionLocal() as db:
        storage.require(source(db,identity,key)==(a,b,sha) and same(a,sa,data) and same(b,sb,preview))
        locations.attach(db,T,original,original,sha,ref)
        locations.attach(db,T,thumb,thumb,digest,small)
        db.commit()
    if mode=="move":
        with SessionLocal() as db:
            storage.require(source(db,identity,key)==(a,b,sha))
            current=locations.design(db,T,identity,key,sha)
            storage.require(current and current["drive_file_id"]==ref["remote"]
                          and current["drive_thumbnail_id"]==small["remote"]
                          and same(a,sa,data) and same(b,sb,preview))
            b.unlink()
            a.unlink()
            db.rollback()
    return len(data)+len(preview)


async def run(mode):
    folder=ia._storage_path(T,"00000000-0000-0000-0000-000000000000").parent
    candidates=[]
    for f in folder.glob("*.png"):
        parts=f.name.split(".")
        if parts[1]=="candidate" and len(parts)==3:
            candidates.append((parts[0],"candidate"))
        elif parts[1]=="design" and len(parts)==4:
            candidates.append((parts[0],parts[2]))
    total=0
    for i,(job,key) in enumerate(candidates):
        total += await one(job,key,mode)
        print("verified",i+1,"bytes",total,flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--mode",choices=("check","copy","move"),default="check")
    asyncio.run(run(parser.parse_args().mode))
