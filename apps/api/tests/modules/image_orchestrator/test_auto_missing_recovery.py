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
    colors=[color for color in wd.available_colors() if color!="Black"][:8]
    for role in range(1,saved+1):
        assert upload(c,job,lease,role,color="Black" if role<=4 else colors[role-5] if role<=12 else None).status_code==200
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

def test_reconciled_second_failure_uses_remaining_budget_without_manual_requeue(env,monkeypatch):
    c,eng,_,_,_=env
    first,lease=grant(c)
    assert finish(c,first,lease,outcome="failed").status_code==200
    now=wd.utc()+timedelta(minutes=6)
    monkeypatch.setattr(wd,"utc",lambda:now)
    with Session(eng) as db,db.begin():
        db.info["muse_image_lite_test"]=True
        assert len(pool.sweep(db,TENANT,now=now)["requeued"])==1
    second,lease=grant(c,T2)
    assert second["jobId"]==first["jobId"] and second["attempts"]==2
    assert finish(c,second,lease,token=T2,outcome="failed").status_code==200
    now+=timedelta(minutes=6)
    with Session(eng) as db,db.begin():
        db.info["muse_image_lite_test"]=True
        assert len(pool.sweep(db,TENANT,now=now)["requeued"])==1
        row=db.get(Job,first["jobId"])
        assert row.attempt_count==2 and row.max_attempts==5
        assert row.payload_json["poolAutoRecovery"]["epoch"]==2
        assert row.payload_json["poolAutoRecoveryHistory"][0]["recovery"]["epoch"]==1
        assert pool.sweep(db,TENANT,now=now)["requeued"]==[]
    third,_=grant(c)
    assert third["jobId"]==first["jobId"] and third["attempts"]==3


def test_nearly_complete_recovery_after_reconciled_empty_failure(env,monkeypatch):
    c,eng,_,_,_=env
    old=exhausted(c,eng,saved=12)
    future=wd.utc()+timedelta(hours=2)
    monkeypatch.setattr(wd,"utc",lambda:future)
    with Session(eng) as db,db.begin():
        db.info["muse_image_lite_test"]=True
        assert len(pool.refill_missing(db,TENANT,now=future)["requeued"])==1
    fresh,lease=grant(c,T2)
    assert fresh["listingId"]==L2
    assert finish(c,fresh,lease,token=T2,outcome="failed").status_code==200
    repair,lease=grant(c,T2)
    assert repair["jobId"]==old["jobId"] and repair["missingRoles"]==[13]
    assert repair["attempts"]==6
    assert upload(c,repair,lease,13,color=None,token=T2).status_code==200
    assert finish(c,repair,lease,token=T2).status_code==200
    assert grant(c,T2)[0]["listingId"]==L3

def test_only_confirmed_empty_transfer_can_fence_unused_recovery(env,monkeypatch):
    from app.modules.etsy_spy import picked_fleet as pf
    from app.modules.image_orchestrator.identity import ImageIdentity
    c,eng,remote,_,_=env
    old=exhausted(c,eng,saved=0)
    now=wd.utc()+timedelta(hours=2)
    monkeypatch.setattr(wd,"utc",lambda:now)
    with Session(eng) as db,db.begin():
        db.info["muse_image_lite_test"]=True
        assert len(pool.refill_missing(db,TENANT)["requeued"])==1
        row=db.get(Job,old["jobId"])
        d=row.payload_json
        master=dict(job=d["sourceJobId"],asset=d["sourceAssetId"],
                    design=d["artworkSha256"],source=d["sourceSha256"])
        assert not pf.safe_release(db,row,master)
        assert pf.safe_release(db,row,master,adopted=True)
        assert not pf.safe_release(db,row,{**master,"design":"0"*64},adopted=True)
        for field in ("intents","receipts","activeClaimRequest","providerHold","providerCooldown",
                      "poolStaleReservation","leaseHash","reconciliationRequired","leaseUseObserved"):
            row.payload_json={**d,field:True}
            assert not pf.safe_release(db,row,master,adopted=True)
        mark=d[wd.AUTO_MISSING_KEY]
        for field,val in (("completedRoles",[1]),("closureAt",None),("priorReceiptShas",{"1":"x"}),
                          ("previousWorker","other"),("priorEpoch",4),("additionalClaims",2)):
            row.payload_json={**d,wd.AUTO_MISSING_KEY:{**mark,field:val}}
            assert not pf.safe_release(db,row,master,adopted=True)
        row.payload_json=d
        who=ImageIdentity(TENANT,"muse-image-02","muse")
        assert pool.refill_missing(db,TENANT,apply=False)["ready"]==1
        assert wd.retry_candidates(db,who,now,[],only=row.id)==[row]
        row.payload_json={**d,pf.FENCE:dict(plan="v42",kind="empty_retry_v42",
                                            epoch=row.attempt_count,owner=None)}
        db.flush()
        assert not pf.safe_release(db,row,master,adopted=True)
        assert not pf.safe_release(db,row,master,prior="other")
        assert pf.safe_release(db,row,master,prior="v42")
        assert wd.retry_candidates(db,who,now,[],only=row.id)==[]
        assert pool.refill_missing(db,TENANT,apply=False)["ready"]==0
        assert remote.await_count==0
