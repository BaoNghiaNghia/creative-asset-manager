"""Picked gallery policy tests. No external network or production credentials."""
import base64
import hashlib
from io import BytesIO
from datetime import timedelta

import pytest
from PIL import Image
from fastapi import HTTPException

from test_etsy_spy import scenario
from test_picked_fleet import setup
from app.modules.etsy_spy import internal_review as ir, picked_fleet as pf
from app.modules.etsy_spy import picked_native_approval as auto, listing_images as li


def prepare(scenario, monkeypatch, tmp_path, slot=1):
    post, db, agent, job = setup(scenario, monkeypatch, tmp_path)
    t = post("claim", visual_policy=pf.VISUAL)["task"]
    tenant, key = job.tenant_id, job.entity_id
    child = "sg-" + "e"*40
    grant = dict(listing=key, ticket=t["ticket"])
    post("start", child=child, visual_policy=pf.VISUAL, **grant)
    post("defer", reason="unconfirmed", **grant)
    plan = pf.tracked(db, tenant, key)
    if slot == 2:
        dispatch = db.scalar(pf.rows(tenant, pf.SEND).where(pf.Job.entity_id == child))
        dispatch.payload_json = {**dispatch.payload_json, "slot":2}
        sha = "9"*64
        plan.payload_json = {**plan.payload_json, "slot":2,
            "saved":{"1":[agent.id,"a"*64,"sg-first",sha]}, "qa":{"1":sha}, "visual_passes":{"1":sha}}
        db.add(pf.Image(tenant_id=tenant, listing_key=key, pack_id=t["pack"], slot=1,
            garment_code="C1717", placement=t["placement"], source_sha256=t["source"],
            design_sha256=t["design"], output_sha256=sha, thumbnail_sha256="f"*64,
            drive_folder_id="a", drive_thumbnail_folder_id="b", drive_file_id="c", drive_thumbnail_id="d",
            source_job_id="sg-first",native_width=2000,native_height=2000))
        db.commit()
    def receive(n, size=1254, refs=None):
        buf = BytesIO()
        Image.new("RGB", (size,size), (n,40,90)).save(buf, format="PNG")
        sha = hashlib.sha256(buf.getvalue()).hexdigest()
        data = dict(kind="picked_preview", listing_id=key, pack_id=t["pack"],
            source_sha256=t["source"], design_sha256=t["design"], garment_code="C1717",
            slot=n, placement=t["placement"], source_job_id=child, fleet_ticket=t["ticket"],
            output_sha256=sha, png_base64=base64.b64encode(buf.getvalue()).decode(),
            review_only=True, print_ready=False)
        if slot == 2:
            batch = "set10-" + "a"*40
            monkeypatch.setattr(ir, "SET_PILOTS", {pf.proof(batch+"|"+child)})
            data.update(set_id=batch,parent_job_id=child,source_job_id=f"{batch}-{n:02d}")
            if n == 3:
                data.update(source_hashes=refs)
        ack = ir.receive(db, agent, data)
        receipt = db.get(pf.Job, ack["review_id"])
        receipt.created_at = pf.utcnow()-timedelta(minutes=2)
        db.commit()
        return sha
    return post,db,tenant,key,plan,receive


def remote(batch):
    return {identity: dict(drive_folder_id="a",drive_thumbnail_folder_id="b",drive_file_id="i"+identity,
           drive_thumbnail_id="t"+identity,thumbnail_sha256="f"*64,native_width=item["width"],
           native_height=item["height"]) for identity,item in batch}


def test_approve_and_continue(scenario,monkeypatch,tmp_path):
    post,db,t,k,plan,receive = prepare(scenario,monkeypatch,tmp_path)
    sha = receive(1)
    assert auto.pending(db,t)==[k] and not auto.pending(db,"other")
    _,_,batch,stamp,_=auto.inspect(db,t,k)
    assert auto.read_png(t,*batch[0])
    assert auto.publish(db,t,k,stamp,remote(batch))=="available"
    assert not auto.pending(db,t) and not ir.summaries(db,t,[k])
    assert li.listing_badges(db,t,{k})[k][0]["reviewCount"]==0
    assert not auto.approved_keys(db,"other",{k})
    with pytest.raises(HTTPException):
        auto.publish(db,t,k,stamp,remote(batch))
    db.rollback()
    assert db.query(pf.Image).count()==1
    task=post("claim",visual_policy=pf.VISUAL)["task"]
    assert task["slot"]==2 and task["references"]=={"1":sha} and task["main_pass"]==sha


def test_recheck_before_publication(scenario,monkeypatch,tmp_path):
    post,db,t,k,plan,receive = prepare(scenario,monkeypatch,tmp_path)
    receive(1)
    _,_,batch,stamp,_=auto.inspect(db,t,k)
    with monkeypatch.context() as patch:
        patch.setattr(auto.sms, "render_blocked", lambda *args: True)
        with pytest.raises(HTTPException):
            auto.publish(db,t,k,stamp,remote(batch))
    with pytest.raises(HTTPException):
        auto.publish(db,t,k,stamp,{})
    with pytest.raises(HTTPException):
        auto.read_png(t,batch[0][0],dict(batch[0][1],output_sha256="b"*64))
    db.delete(db.get(pf.Picked,(t,k)))
    db.commit()
    with pytest.raises(HTTPException):
        auto.publish(db,t,k,stamp,remote(batch))
    assert db.query(pf.Image).count()==0


def test_never_grant_missing_or_small_image(scenario,monkeypatch,tmp_path):
    _,db,t,k,plan,receive = prepare(scenario,monkeypatch,tmp_path)
    assert not auto.pending(db,t)
    with pytest.raises(HTTPException):
        auto.inspect(db,t,k)
    receive(1,512)
    with pytest.raises(HTTPException):
        auto.inspect(db,t,k)
    assert not auto.approved_keys(db,t,{k})


def test_complete_pinned_set(scenario,monkeypatch,tmp_path):
    _,db,t,k,plan,receive = prepare(scenario,monkeypatch,tmp_path,2)
    hashes={1:"9"*64}
    for n in pf.ORDER[1:]:
        hashes[n]=receive(n,refs=[hashes[i] for i in (4,5,6,7)] if n==3 else None)
    with pytest.raises(HTTPException):
        auto.inspect(db,t,k)
    monkeypatch.setattr(auto,"PILOTS",{auto.binding(t,k,plan.payload_json,hashes)})
    _,_,batch,stamp,is_pilot=auto.inspect(db,t,k)
    assert is_pilot and len(batch)==9
    assert auto.publish(db,t,k,stamp,remote(batch))=="complete"
    assert db.query(pf.Image).count()==10
    assert not ir.summaries(db,t,[k])
    assert not auto.pending(db,t)
    assert li.listing_badges(db,t,{k})[k][0]["reviewCount"]==0
    assert all(not i.drive_manifest_id for i in db.query(pf.Image))
    assert len(list(db.scalars(pf.rows(t,pf.SEND))))==1


def test_drive_digest_required(scenario,monkeypatch,tmp_path):
    import asyncio
    from app.modules.etsy_spy import imagegen_drive
    _,db,t,k,plan,receive = prepare(scenario,monkeypatch,tmp_path)
    receive(1)
    _,_,batch,stamp,_=auto.inspect(db,t,k)
    async def bad_storage(**kw):
        return dict(native_width=1254,native_height=1254,drive_file_id="photo",drive_thumbnail_id="thumb",
                    drive_checksum_verified={"original":True,"thumbnail":False})
    monkeypatch.setattr(imagegen_drive,"store_listing_output_to_drive",bad_storage)
    with pytest.raises(HTTPException):
        asyncio.run(auto.stage(t,k,*batch[0]))
    assert db.query(pf.Image).count()==0
    assert plan.payload_json["state"]=="review"


def test_stored_native_needs_exact_dispatch(scenario,monkeypatch,tmp_path):
    _,db,t,k,plan,_ = prepare(scenario,monkeypatch,tmp_path,2)
    d=plan.payload_json
    sha="a"*64
    db.add(pf.Image(tenant_id=t, listing_key=k, pack_id=d["pack"], slot=2,
        garment_code="C1717", placement=d["placement"], source_sha256=d["source"],
        design_sha256=d["design"], output_sha256=sha, thumbnail_sha256="f"*64,
        drive_folder_id="a", drive_thumbnail_folder_id="b", drive_file_id="c2", drive_thumbnail_id="d2",
        source_job_id=d["child"],native_width=1254,native_height=1254))
    saved=dict(d["saved"])
    saved["2"]=[plan.claimed_by, d["token_hash"], d["child"], sha]
    plan.payload_json={**d,"saved":saved,"reason":"busy"}
    db.commit()
    assert auto.pending(db,t)==[k]
    _,_,batch,stamp,_=auto.inspect(db,t,k)
    assert not batch
    assert auto.publish(db,t,k,stamp,{})=="available"
    assert plan.payload_json["slot"]==4 and db.query(pf.Image).count()==2
    assert len(auto.approved_keys(db,t,[k]))==1
