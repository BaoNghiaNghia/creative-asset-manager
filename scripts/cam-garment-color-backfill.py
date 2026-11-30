#!/usr/bin/env python3
"""Backfill independent SHA-bound colour observations; never mutate source/Drive/SMS.

Use the configured service environment and a private report directory. Each
successful update is a short compare-and-swap transaction. Existing valid
observations are skipped; a stale thumbnail, deleted image or unpick is held.
"""
from __future__ import annotations
import argparse
import asyncio
from collections import Counter
import json
from pathlib import Path
from datetime import datetime, timezone

from sqlalchemy import select
from app.core.database import SessionLocal
from app.modules.etsy_spy.model import EtsySpyListingImage as ImageRow, EtsySpyPicked as Picked
from app.modules.etsy_spy.imagegen_drive import read_design_from_drive
from app.modules.etsy_spy.garment_color_observation import observe, row_observation


def args():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--tenant",required=True)
    p.add_argument("--apply",action="store_true",help="Persist only observation JSON")
    p.add_argument("--limit",type=int,default=0,help="0 = all current picked images")
    p.add_argument("--workers",type=int,default=5,choices=range(1,9))
    p.add_argument("--report",type=Path,required=True)
    return p.parse_args()


def census(tenant,limit):
    with SessionLocal() as db:
        records=db.scalars(select(ImageRow).join(Picked,
            (Picked.tenant_id==ImageRow.tenant_id)&(Picked.listing_key==ImageRow.listing_key))
            .where(ImageRow.tenant_id==tenant).order_by(
                ImageRow.created_at.desc(),ImageRow.listing_key,ImageRow.pack_id,ImageRow.slot)).all()
        total=len(records)
        done=sum(row_observation(r) is not None for r in records)
        rows=[{"listing":r.listing_key,"pack":r.pack_id,"slot":r.slot,"sku":r.garment_code,
               "output_sha":r.output_sha256,"thumbnail_sha":r.thumbnail_sha256,
               "thumbnail_id":r.drive_thumbnail_id} for r in records if row_observation(r) is None]
        if limit>0:rows=rows[:limit]
        return total,done,rows


def persist(tenant,row,observation):
    key=(tenant,row["listing"],row["pack"],row["slot"])
    with SessionLocal() as db:
        record=db.scalar(select(ImageRow).where(
            ImageRow.tenant_id==tenant,ImageRow.listing_key==row["listing"],
            ImageRow.pack_id==row["pack"],ImageRow.slot==row["slot"]).with_for_update())
        if (record is None or record.output_sha256!=row["output_sha"] or
            record.thumbnail_sha256!=row["thumbnail_sha"] or
            record.drive_thumbnail_id!=row["thumbnail_id"] or record.garment_code!=row["sku"] or
            db.get(Picked,(tenant,row["listing"])) is None):
            return "identity_changed"
        if row_observation(record) is not None:
            return "already_observed"
        record.garment_color_observation=observation
        assert row_observation(record)==observation
        db.commit()
        return "saved"


async def run(a):
    total,done,rows=census(a.tenant,a.limit)
    print(json.dumps({"snapshot_total":total,"already_observed":done,
        "work_count":len(rows),"mode":"apply" if a.apply else "preview"},ensure_ascii=False),flush=True)
    a.report.parent.mkdir(parents=True,exist_ok=True)
    counters=Counter()
    # Append only; a partially completed run remains auditable and resumable.
    with a.report.open("x",encoding="utf-8") as report:
        a.report.chmod(0o600)
        sem=asyncio.Semaphore(a.workers)
        progress=0
        consecutive_errors=0
        stop=asyncio.Event()
        async def process(row):
            nonlocal progress,consecutive_errors
            async with sem:
                key={k:v for k,v in row.items() if k!="thumbnail_id"}
                if stop.is_set():
                    event={**key,"result":"deferred_provider_errors"}
                else:
                    try:
                        data=await asyncio.wait_for(read_design_from_drive(
                            tenant_id=a.tenant,asset_id=f'{row["pack"]}:listing-{row["slot"]:02d}:thumbnail',
                            remote_id=row["thumbnail_id"],sha256=row["thumbnail_sha"],
                            max_bytes=2*1024*1024),timeout=30)
                        obs=await asyncio.to_thread(observe,data,sku=row["sku"],slot=row["slot"],
                            image_sha=row["output_sha"],input_sha=row["thumbnail_sha"],source="thumbnail")
                        result=persist(a.tenant,row,obs) if a.apply else "preview"
                        event={**key,"result":result,"observation":obs}
                        consecutive_errors=0
                    except Exception as exc:
                        # Do not log provider tokens, signed URLs or exception bodies.
                        event={**key,"result":"error","error_type":type(exc).__name__}
                        consecutive_errors+=1
                        if consecutive_errors>=12:stop.set()
                counters[event["result"]]+=1
                if "observation" in event:counters["status_"+event["observation"]["status"]]+=1
                report.write(json.dumps(event,ensure_ascii=False,separators=(",",":"))+"\n")
                report.flush()
                progress+=1
                if progress%25==0 or progress==len(rows):
                    print(json.dumps({"progress":progress,"work_count":len(rows),
                        "counts":dict(counters)},ensure_ascii=False),flush=True)
        await asyncio.gather(*(process(row) for row in rows))
    print(json.dumps({"finished":True,"tenant":a.tenant,"snapshot_total":total,
        "already_observed":done,"work_count":len(rows),"counts":dict(counters),
        "report":str(a.report),"at":datetime.now(timezone.utc).isoformat(),
        "sms_writes":0},ensure_ascii=False),flush=True)


if __name__=="__main__":
    asyncio.run(run(args()))
