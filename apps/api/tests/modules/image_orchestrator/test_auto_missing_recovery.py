"""Continuous queue repair on verified terminal worker closure."""
from datetime import timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.image_orchestrator import autonomous_pool as pool
from test_worker_driven import (
    env, wd, TENANT, T1, T2, L1, L2, L3, Job, Picked, Gallery,
    grant, claim, upload, read, auth, pool_release_body, finish,
)


def exhausted(c,eng,*,saved=2):
    job,lease=grant(c)
    for role in range(1,saved+1):
        assert upload(c,job,lease,role).status_code==200
    with Session(eng) as db,db.begin():
        row=db.get(Job,job["jobId"])
        row.attempt_count=wd.MAX_CLAIMS
        wd.set_data(row,epoch=wd.MAX_CLAIMS)
    status=read(c,job).json()
    response=c.post(wd.PREFIX+"/"+job["jobId"]+"/release-reconciled",
        json=pool_release_body(status,lease=lease),headers=auth())
    assert response.status_code==200,response.text
    assert response.json()["status"]=="failed"
    return job


def test_recovery_refills_and_claims_only_missing_once(env,monkeypatch):
    c,eng,remote,_,_=env
    old=exhausted(c,eng)
    future=wd.utc()+timedelta(hours=2)
    monkeypatch.setattr(wd,"utc",lambda:future)
    with Session(eng) as db,db.begin():
        db.info["muse_image_lite_test"]=True
        for l in (L2,L3):db.delete(db.get(Picked,(TENANT,l)))
        row=db.get(Job,old["jobId"])
        before=dict(row.payload_json["receipts"])
        assert pool.refill_missing(db,TENANT,apply=False)["eligiblePartial"]==1
        assert row.status=="failed"
        result=pool.refill_missing(db,TENANT)
        assert len(result["requeued"])==1
        assert row.attempt_count==5 and row.max_attempts==6
        assert row.payload_json["receipts"]==before
        assert pool.refill_missing(db,TENANT)["requeued"]==[]
    assert claim(c).json()["status"]=="empty"  # peer preference
    new,lease=grant(c,T2)
    assert new["jobId"]==old["jobId"] and new["packId"]==old["packId"]
    assert new["attempts"]==6 and new["maxAttempts"]==6
    assert new["completedRoles"]==[1,2] and new["missingRoles"]==list(range(3,14))
    assert upload(c,new,lease,1,token=T2).status_code==200
    assert remote.await_count==2
    assert upload(c,new,lease,3,token=T2).status_code==200
    assert finish(c,new,lease,token=T2,outcome="retry").status_code==200
    with Session(eng) as db,db.begin():
        db.info["muse_image_lite_test"]=True
        row=db.get(Job,old["jobId"])
        assert row.status=="failed" and row.attempt_count==6
        assert all(row.payload_json["receipts"][key]==v for key,v in before.items())
        assert pool.refill_missing(db,TENANT,now=future+timedelta(days=2))["requeued"]==[]


def test_fresh_listing_before_automatic_missing_repair(env):
    c,eng,_,_,_=env
    old=exhausted(c,eng)
    with Session(eng) as db,db.begin():
        db.info["muse_image_lite_test"]=True
        future=wd.utc()+timedelta(hours=2)
        assert len(pool.refill_missing(db,TENANT,now=future)["requeued"])==1
        row=db.get(Job,old["jobId"])
        row.next_attempt_at=wd.utc()-timedelta(seconds=1)
    assert grant(c,T2)[0]["listingId"]==L2


@pytest.mark.parametrize("change",["stale_epoch","hold","pending","canceled","changed_gallery"])
def test_uncertain_terminal_work_never_refills(env,change):
    c,eng,_,_,_=env
    old=exhausted(c,eng)
    with Session(eng) as db,db.begin():
        db.info["muse_image_lite_test"]=True
        row=db.get(Job,old["jobId"])
        d=row.payload_json
        if change=="stale_epoch":
            marker=d["poolRelease"]
            wd.set_data(row,poolRelease={**marker,"evidence":{**marker["evidence"],"epoch":4}})
        elif change=="hold":wd.set_data(row,providerHold={"reason":"provider_policy_refusal"})
        elif change=="pending":wd.set_data(row,intents={**d["intents"],"3":{"imageSha256":"a"*64,"busyUntil":0}})
        elif change=="canceled":row.cancellation_requested=True
        elif change=="changed_gallery":
            gallery=db.get(Gallery,(TENANT,L1,d["packId"],1))
            gallery.output_sha256="b"*64
        db.flush()
        result=pool.refill_missing(db,TENANT,now=wd.utc()+timedelta(hours=2))
        assert not result["requeued"]
        assert row.status=="failed" and row.max_attempts==5


def test_zero_output_recovery_waits_longer_and_is_bounded(env):
    c,eng,_,_,_=env
    old=exhausted(c,eng,saved=0)
    with Session(eng) as db,db.begin():
        db.info["muse_image_lite_test"]=True
        assert pool.refill_missing(db,TENANT,now=wd.utc()+timedelta(minutes=30))["requeued"]==[]
        result=pool.refill_missing(db,TENANT,now=wd.utc()+timedelta(hours=2))
        assert result["eligibleEmpty"]==1
        assert len(result["requeued"])==1
        assert db.get(Job,old["jobId"]).attempt_count==5
