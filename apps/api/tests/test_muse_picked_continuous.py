"""Automatic Picked enrollment and blocked backlog watchdog regression."""
from datetime import datetime,timedelta,timezone
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import create_engine,select
from sqlalchemy.orm import Session

from app.modules.processing.model import ProcessingJobModel as P
from app.modules.etsy_spy.model import EtsySpyPicked as Picked,EtsySpyListing as Listing
from app.modules.muse_bridge.model import CamMuseJob as J,CamMuseCommand as C
from app.modules.muse_bridge import picked_queue as e,queue_recovery as q,latest_artwork as la,router as m,progress_watch as p,monitor

NOW=datetime(2026,12,1,4,0,tzinfo=timezone.utc)
TENANT="video-pick-fixture"
SHA="a"*64
URL="https://i.etsystatic.com/source.jpg"

@pytest.fixture
def db(monkeypatch):
    eng=create_engine("sqlite://")
    for model in (P,Picked,Listing,J,C):
        model.__table__.create(eng)
    monkeypatch.setattr(m,"_utc",lambda:NOW)
    monkeypatch.setattr(m,"_story_v33_enabled",lambda:False)
    monkeypatch.setattr(la,"enabled",lambda:True)
    with Session(eng) as db:
        yield db
    eng.dispose()


def pick(db,n,tenant=TENANT):
    key=str(1234567800+n)
    db.add(Picked(tenant_id=tenant,listing_key=key,picked_at=NOW+timedelta(seconds=n)))
    db.add(Listing(tenant_id=tenant,agent_id="fixture",source_session_id="fixture",
        keyword="shirt",source_kind="search",listing_key=key,title="Fixture shirt"))
    db.flush()
    return key


def original(db,key,*,position="front",status="completed",tenant=TENANT,digest=SHA):
    uid=str(uuid4())
    db.add(P(id=uid,tenant_id=tenant,job_type=la.EXTRACTION_JOB_TYPE,
        entity_type="etsy_listing",entity_id=key,status=status,idempotency_key=uid,
        payload_json={"source":{"url":URL},"retry":{"explicit":True},
          "design_assets":[{"id":"b"*24,"artwork_kind":"native_master_v2",
                 "method":"imagegen","position":position,"output_sha256":digest}]},
        created_at=NOW))
    db.flush()


def test_enroll_saved_originals_review_only_and_preserve_existing(db):
    ready=pick(db,1);original(db,ready)
    unknown=pick(db,2);original(db,unknown,position="unknown")
    missing=pick(db,3)
    back=pick(db,4);original(db,back,position="back")
    pending=pick(db,5);original(db,pending,status="pending")
    held=pick(db,6);original(db,held)
    prior={"visual_qa":{"verdict":"fail","notes":"operator hold"}}
    db.add(J(tenant_id=TENANT,listing_key=held,picked_at=NOW,title="Held",
        status="qa_hold",source_state="qa_hold",artwork_sha256=SHA,output_receipts=prior))
    other=pick(db,7,"other");original(db,other,tenant="other")
    db.commit()
    result=q.reconcile_queue(db,TENANT,NOW,sync_picked=True)
    assert result["newPickedVideoJobs"]==5
    assert result["newPickedSourceReviewJobs"]==2
    assert result["newPickedMissingSourceJobs"]==3
    assert result["newVideoCommands"]==0 and result["newReviewCommands"]==2
    assert result["readyReviewListings"]==2
    assert result["incompleteVideoListings"]==6
    assert result["missingVideoSourceListings"]==3
    assert result["unregisteredPickedListings"]==0
    assert db.get(J,(TENANT,held)).output_receipts==prior
    assert db.get(J,("other",other)) is None
    for key in (ready,unknown):
        j=db.get(J,(TENANT,key))
        assert j.status=="qa_hold" and j.artwork_asset_path is None
        assert m._qa_record(j) is None and j.attempts==0
    assert {c.listing_key for c in db.scalars(select(C)).all()}=={ready,unknown}
    assert q.reconcile_queue(db,TENANT,NOW,sync_picked=True)["newPickedVideoJobs"]==0
    original(db,missing)
    db.commit()
    result=q.reconcile_queue(db,TENANT,NOW,sync_picked=True)
    assert result["artworkVersionsAdvanced"]==1
    assert result["newReviewCommands"]==1
    assert db.get(J,(TENANT,missing)).status=="qa_hold"
    assert db.get(J,(TENANT,back)).status=="missing_source"


def test_finished_ratios_untouched(db):
    key=pick(db,1);original(db,key)
    folder=f"listing_{key}/design_{SHA[:16]}_front/video_ugc"
    receipts={"visual_qa":{"verdict":"pass","artwork_sha256":SHA},"drive_uploads":{
       a:{"storageVerified":True,"storage_provider":"google_drive_managed",
          "relativeFolder":folder,"drive_file_id":"video-"+a,
          "drive_folder_id":"folder","sha256":v*64}
       for a,v in (("9:16","c"),("16:9","d"))}}
    j=J(tenant_id=TENANT,listing_key=key,picked_at=NOW,title="Done",artwork_sha256=SHA,
        status="submitted",source_state="ready_for_muse",attempts=4,output_receipts=deepcopy(receipts))
    db.add(j);db.commit()
    result=q.reconcile_queue(db,TENANT,NOW,sync_picked=True)
    assert result["incompleteVideoListings"]==0
    assert result["newPickedVideoJobs"]==result["newReviewCommands"]==result["newVideoCommands"]==0
    assert j.output_receipts==receipts and j.attempts==4


def test_blocked_backlog_alert_only_after_continuous_30min():
    report={"queueRecovery":{"enabled":True,"status":"RECENT"}}
    def sample(age,**kw):
        return SimpleNamespace(received_at=NOW-timedelta(seconds=age),payload_json={
           "readyVideoListings":0,"activeVideoListings":0,"eligibleInflightAfter":0,
           "incompleteVideoListings":84,"missingVideoSourceListings":39,
           "skipped":False,"failed":False,**kw})
    samples=[sample(i) for i in range(0,1801,120)]
    result=p.evaluate(report,samples,[],None,NOW)
    assert result["state"]=="ALL_VIDEO_WORK_BLOCKED"
    assert result["continuousBlockedBacklogSeconds"]==1800
    alarms=monitor.derive_alerts({**report,"videoProgress":result},NOW)
    assert [a["id"] for a in alarms]==["video-progress:blocked-backlog"]
    assert "84" in alarms[0]["telegram"] and "39" in alarms[0]["telegram"]
    for interrupted in ([sample(0,eligibleInflightAfter=1)]+samples[1:],
        [sample(0,incompleteVideoListings=0)]+samples[1:], samples[:5],
        [sample(0),sample(600)]+samples[6:]):
        assert p.evaluate(report,interrupted,[],None,NOW)["state"]=="NO_READY_VIDEO"