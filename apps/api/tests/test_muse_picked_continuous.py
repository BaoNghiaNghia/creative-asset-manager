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
    from app.modules.etsy_spy.model import EtsySpyListingIdeaLifecycle
    for model in (P,Picked,Listing,J,C,EtsySpyListingIdeaLifecycle):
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

def test_configured_backlog_no_eight_video_ceiling(db,monkeypatch):
    from app.modules.muse_bridge import queue_recovery as q
    monkeypatch.delenv("CAM_MUSE_VIDEO_BACKLOG_CAP",raising=False)
    assert q.configured_queue_cap()==3000
    for n in range(25):
        key=pick(db,n)
        original(db,key)
        uid=db.scalar(select(P.id).where(P.entity_id==key,P.tenant_id==TENANT))
        db.add(J(tenant_id=TENANT,listing_key=key,picked_at=NOW,title="Fixture shirt",
            status="pending",source_state="ready_for_muse",artwork_sha256=SHA,
            artwork_asset_path=la.design_media_path(uid,"b"*24),
            product_image_url=URL,attempts=0,
            output_receipts={"visual_qa":{"verdict":"pass","artwork_sha256":SHA}}))
    db.commit()
    result=q.reconcile_queue(db,TENANT,NOW,cap=q.configured_queue_cap(),sync_picked=True)
    assert result["newVideoCommands"]==25
    assert result["readyVideoListings"]==25
    assert q.reconcile_queue(db,TENANT,NOW,cap=q.configured_queue_cap(),sync_picked=True)["newVideoCommands"]==0


def test_video_source_backlog_prioritizes_pending_and_never_duplicates_detached(db,monkeypatch):
    from app.modules.muse_bridge import video_source_backlog as b
    monkeypatch.setattr(b.extraction,"extraction_enabled",lambda:True)
    waiting=pick(db,101);stale=pick(db,102);refused=pick(db,103)
    active=pick(db,104);back=pick(db,105);other=pick(db,106,"other")
    for key in (waiting,stale,refused,active,back,other):
        t="other" if key==other else TENANT
        db.add(J(tenant_id=t,listing_key=key,picked_at=NOW,title="Fixture shirt",
                 status="missing_source",source_state="missing_source",
                 product_image_url=URL,attempts=0,output_receipts={}))
        uid=str(uuid4())
        status="pending" if key in (waiting,other) else "processing" if key==active else "completed"
        payload={"source":{"url":URL},"listing_title":"Fixture shirt",
                 "result":{"status":"needs_ai","reason":"imagegen_extension_queued"}}
        if key==back:
            payload["design_assets"]=[{"id":"b"*24,"position":"back","method":"imagegen",
                "artwork_kind":"native_master_v2","output_sha256":SHA,"variant":1}]
        db.add(P(id=uid,tenant_id=t,entity_type="etsy_listing",entity_id=key,
            job_type=la.EXTRACTION_JOB_TYPE,status=status,idempotency_key=uid,
            priority=30,payload_json=payload,provider_key=b.extraction.EXTRACTION_ENGINE,
            provider_scope="external",created_at=NOW-timedelta(days=2),updated_at=NOW-timedelta(days=2),
            last_error_code="provider_refused" if key==refused else None))
    db.commit()
    report=b.refill(db,TENANT,NOW,m._verified_video_ratios)
    assert report=={"videoSourcePrioritized":1,"videoSourceNeedsReconciliation":1,
                    "videoSourceExtractionPending":2,"videoSourcePlacementBlocked":1,
                    "videoSourceFirstExtractionQueued":0}
    assert not db.scalar(select(P.id).where(P.entity_id==stale,P.status=="pending"))
    assert db.get(J,(TENANT,stale)).status=="missing_source"
    assert db.scalar(select(P.priority).where(P.entity_id==waiting))==80
    assert db.scalar(select(P.priority).where(P.entity_id==active))==30
    assert db.scalar(select(P.priority).where(P.entity_id==other))==30
    assert not db.scalar(select(P.id).where(P.entity_id==refused,P.status=="pending"))
    again=b.refill(db,TENANT,NOW+timedelta(hours=1),m._verified_video_ratios)
    assert again["videoSourcePrioritized"]==0
    assert again["videoSourceNeedsReconciliation"]==1


def test_video_source_backlog_first_extraction_only(db,monkeypatch):
    from app.modules.muse_bridge import video_source_backlog as b
    monkeypatch.setattr(b.extraction,"extraction_enabled",lambda:True)
    good=pick(db,201);no_url=pick(db,202);held=pick(db,203)
    cancelled=pick(db,204);other=pick(db,205,"other")
    for key in (good,no_url,held,cancelled,other):
        t="other" if key==other else TENANT
        listing=db.scalar(select(Listing).where(Listing.tenant_id==t,Listing.listing_key==key))
        if key!=no_url:
            listing.metadata_json={"fullImageUrl":URL}
        db.add(J(tenant_id=t,listing_key=key,picked_at=NOW,title="Fixture shirt",
            status="missing_source",source_state="missing_source",attempts=0,
            output_receipts={"visual_qa":{"notes":"operator hold"}} if key==held else {}))
    uid=str(uuid4())
    db.add(P(id=uid,tenant_id=TENANT,entity_type="etsy_listing",entity_id=cancelled,
        job_type=la.EXTRACTION_JOB_TYPE,status="failed",idempotency_key=uid,
        cancellation_requested=True,payload_json={},provider_key=b.extraction.EXTRACTION_ENGINE,
        provider_scope="external"))
    db.commit()
    report=b.refill(db,TENANT,NOW,m._verified_video_ratios)
    assert report["videoSourceFirstExtractionQueued"]==1
    created=db.scalar(select(P).where(P.entity_id==good,P.tenant_id==TENANT))
    assert created.status=="pending" and created.priority==b.PRIORITY
    assert created.payload_json["source"]["url"]==URL
    assert created.payload_json["manual_qa_required"] is True
    assert db.get(J,(TENANT,good)).status=="missing_source"
    assert db.scalar(select(P.id).where(P.entity_id.in_([no_url,held,other]))) is None
    again=b.refill(db,TENANT,NOW+timedelta(minutes=1),m._verified_video_ratios)
    assert again["videoSourceFirstExtractionQueued"]==0
    assert again["videoSourceExtractionPending"]==1


@pytest.fixture
def auto_db(db, monkeypatch):
    from app.modules.muse_bridge import source_auto_approval as auto
    monkeypatch.setattr(auto, "TENANT", TENANT)
    monkeypatch.setenv("CAM_MUSE_VIDEO_AUTO_SOURCE_ENABLED", "true")
    return db


def test_auto_source_first_sweep_and_claim_binding(auto_db):
    from app.modules.muse_bridge import workflow_contract as wf, ui
    db = auto_db
    key = pick(db, 21)
    original(db, key)
    result = q.reconcile_queue(db, TENANT, NOW, sync_picked=True)
    assert result["sourceAutoApproved"] == result["newVideoCommands"] == 1
    assert result["newReviewCommands"] == 0
    job = db.get(J, (TENANT, key))
    cmd = db.scalars(select(C)).one()
    assert ui.video_ugc_view(job)["status"] == "queued"
    assert "visual_qa" not in job.output_receipts
    approval = wf.artwork_qa(job)
    assert approval["sourceAutoApproved"] and approval["dispatchAuthorized"]
    assert approval["sourceVerdict"] is None and not approval["reviewRecordMatchesCurrentSha"]
    assert m._eligible_phase(db, TENANT, job, cmd) == "create_video"
    assert not wf.execution(job, "create_video", {})["freshArtworkReviewRequired"]
    for attr in ("product_image_url", "artwork_sha256", "artwork_asset_path", "listing_key", "tenant_id"):
        before = getattr(job, attr)
        setattr(job, attr, before + "x")
        assert not wf.source_dispatch_allowed(job)
        setattr(job, attr, before)
    again = q.reconcile_queue(db, TENANT, NOW, sync_picked=True)
    assert again["sourceAutoApproved"] == again["newVideoCommands"] == 0
    assert db.scalars(select(C)).one().command_id == cmd.command_id
    p = db.scalars(select(P)).one()
    p.cancellation_requested = True
    db.flush()
    assert m._eligible_phase(db, TENANT, job, cmd) is None


@pytest.mark.parametrize("case", ["waiting", "lease", "refused", "media", "failed", "discard", "operator"])
def test_auto_source_backlog_respects_claims_and_holds(auto_db, monkeypatch, case):
    from app.modules.muse_bridge import ui
    db = auto_db
    monkeypatch.setenv("CAM_MUSE_VIDEO_AUTO_SOURCE_ENABLED", "false")
    key = pick(db, 22)
    original(db, key)
    q.reconcile_queue(db, TENANT, NOW, sync_picked=True)
    cmd = db.scalars(select(C)).one()
    job = db.get(J, (TENANT, key))
    assert cmd.phase == "review_artwork"
    if case == "lease":
        cmd.status, cmd.attempts, cmd.lease_hash = "claimed", 1, "a"*64
        cmd.lease_expires_at = NOW + timedelta(minutes=20)
    if case == "refused":
        cmd.status, cmd.attempts = "failed", 1
        cmd.details = {"notes": "provider_refused"}
    if case == "media":
        job.output_receipts = {**job.output_receipts, "hero_sources": {"9:16": {}}}
    if case == "failed":
        job.output_receipts = {**job.output_receipts,
                              "visual_qa": {"verdict": "fail", "artwork_sha256": SHA}}
        cmd.status = "failed"
    if case == "discard":
        from app.modules.etsy_spy import sms_listing_idea_lifecycle as sms
        monkeypatch.setattr(sms, "render_blocked", lambda db, tenant, listing: True)
    if case == "operator":
        cmd.details = {"origin": "operator"}
    db.commit()
    before = deepcopy(job.output_receipts)
    monkeypatch.setenv("CAM_MUSE_VIDEO_AUTO_SOURCE_ENABLED", "true")
    report = q.reconcile_queue(db, TENANT, NOW, sync_picked=True)
    if case == "waiting":
        assert report["sourceAutoApproved"] == report["newVideoCommands"] == 1
        assert cmd.status == "completed" and cmd.attempts == 0
        assert cmd.details["queueRecovery"]["reason"] == "superseded_by_auto_source_approval"
        q.reconcile_queue(db, TENANT, NOW, sync_picked=True)
        new = db.scalars(select(C).where(C.status == "pending")).one()
        assert new.action == new.phase == "create_video" and new.command_id != cmd.command_id
    else:
        assert report["sourceAutoApproved"] == report["newVideoCommands"] == 0
        assert job.output_receipts == before and job.status == "qa_hold"
        if case == "lease":
            assert cmd.status == "claimed" and cmd.lease_hash == "a"*64
        if case == "failed":
            assert ui.video_ugc_view(job)["status"] == "missing_source"


def test_auto_source_never_admits_unknown_back_or_absent(auto_db):
    db = auto_db
    original(db, pick(db, 23), position="unknown")
    original(db, pick(db, 24), position="back")
    pick(db, 25)
    result = q.reconcile_queue(db, TENANT, NOW, sync_picked=True)
    assert result["sourceAutoApproved"] == result["newVideoCommands"] == 0
    assert result["newReviewCommands"] == 1 and result["newPickedMissingSourceJobs"] == 2


def test_auto_source_stale_projection(auto_db):
    from app.modules.muse_bridge import ui
    db = auto_db
    key = pick(db, 26)
    original(db, key, position="back")
    job = J(tenant_id=TENANT, listing_key=key, title="Stale", picked_at=NOW,
            artwork_sha256=SHA, product_image_url=URL, status="qa_hold", source_state="qa_hold")
    db.add(job)
    db.flush()
    assert ui.video_ugc_views(db, TENANT, [job])[key]["status"] == "missing_source"
    assert job.status == "qa_hold" and not job.output_receipts
    assert ui.video_ugc_view(None)["status"] == "not_queued"
