"""Isolated queue refill regression; never calls a renderer or Drive."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from uuid import uuid4
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from app.modules.processing.model import ProcessingJobModel
from app.modules.muse_bridge import router as m, queue_recovery as q
from app.modules.muse_bridge.model import CamMuseJob as J, CamMuseCommand as C

NOW = datetime(2026, 11, 27, 9, tzinfo=timezone.utc)
TENANT = "test-refill"
SHA = "a"*64

@pytest.fixture
def db(monkeypatch):
    engine=create_engine("sqlite://")
    from app.modules.etsy_spy.model import EtsySpyListingIdeaLifecycle
    for model in (ProcessingJobModel,J,C,EtsySpyListingIdeaLifecycle):
        model.__table__.create(engine)
    for name, value in (("_utc",NOW),("smart_queue_enabled",True),
                         ("_story_v33_enabled",False),("_continuous_gen_enabled",True),
                         ("_video_aspect_phase","vertical_first")):
        monkeypatch.setattr(m,name,lambda v=value:v)
    with Session(engine) as session:
        yield session
    engine.dispose()

def job(db,i,vertical=False,attempts=0,**extra):
    lid=str(1234567800+i)
    uploads={"9:16":{"storageVerified":True,"storage_provider":"google_drive_managed",
        "relativeFolder":f"listing_{lid}/design_{SHA[:16]}_front/video_ugc",
        "drive_file_id":"video-"+lid,"drive_folder_id":"folder-"+lid,"sha256":"b"*64}} if vertical else {}
    j=J(tenant_id=TENANT,listing_key=lid,picked_at=NOW+timedelta(seconds=i),
        title="Test shirt",artwork_sha256=SHA,artwork_asset_path="/verified",
        source_state="ready_for_muse",status="pending",attempts=attempts,
        output_receipts={"visual_qa":{"verdict":"pass","artwork_sha256":SHA},
            "drive_uploads":uploads,"videoContentQa":"pending_review",
            "videoGarmentQa":"pending_independent_visual_review","camLinked":False,**extra})
    db.add(j);db.flush()
    return j

def command(db,j,status="failed",phase="create_video",scope=None,age=20):
    uid=str(uuid4()); c=C(tenant_id=TENANT,command_id=uid,listing_key=j.listing_key,
        action=phase,phase=phase,request_id=uid,artwork_sha256=SHA,status=status,
        attempts=1,created_at=NOW-timedelta(minutes=age),updated_at=NOW-timedelta(minutes=age),
        details={"origin":q.POLICY,**({"requiredVideoAspectRatios":scope} if scope else {})})
    db.add(c);db.flush()
    return c

def test_vertical_only_defers_landscape_without_changing_saved_media(db, monkeypatch):
    monkeypatch.setattr(m, "_video_aspect_phase", lambda: "vertical_only")
    finished = job(db, 1, True)
    fresh = job(db, 2)
    deferred = job(db, 3, videoRegeneration={"requiredVideoAspectRatios": ["16:9"]})
    old = job(db, 4, True)
    pending = command(db, old, "pending", scope=["16:9"])
    active = job(db, 5, True, videoWorkScope={"requiredVideoAspectRatios": ["16:9"]})
    active.status = "claimed"
    active.lease_expires_at = NOW + timedelta(minutes=5)
    saved = deepcopy(finished.output_receipts)
    db.commit()
    assert m._job_required_aspects(active) == ["16:9"]
    assert m._job_required_aspects(deferred) == []
    assert m._eligible_phase(db, TENANT, old, pending) is None
    assert m._aspect_work_view(finished)["missingVideoAspectRatios"] == []
    report = q.reconcile_queue(db, TENANT, NOW)
    assert [c["listingId"] for c in report["newCommands"]] == [fresh.listing_key]
    assert finished.output_receipts == saved and pending.status == "pending"
    assert q.reconcile_queue(db, TENANT, NOW)["newVideoCommands"] == 0


def test_bounded_vertical_first_then_horizontal_and_idempotent(db):
    h=[job(db,i,True) for i in range(12)]
    v=[job(db,i) for i in range(20,22)]
    before={j.listing_key:deepcopy(j.output_receipts) for j in h+v}
    db.commit()
    report=q.reconcile_queue(db,TENANT,NOW)
    assert report["newVideoCommands"]==8
    assert [c["listingId"] for c in report["newCommands"][:2]]==[j.listing_key for j in v]
    for c in db.scalars(select(C).where(C.status=="pending")).all():
        j=db.get(J,(TENANT,c.listing_key))
        assert c.details["requiredVideoAspectRatios"]==(["16:9"] if j in h else ["9:16"])
        assert m._eligible_phase(db,TENANT,j,c)=="create_video"
        assert j.output_receipts==before[j.listing_key] and j.attempts==0
    assert q.reconcile_queue(db,TENANT,NOW)["newVideoCommands"]==0

def test_successful_previous_phases_not_charged_but_caps_preserved(db):
    h=job(db,1,True,2)
    for n in range(2):command(db,h,"reviewed","review_artwork",age=40+n)
    command(db,h,"receipt_submitted",scope=["9:16"],age=30)
    b=job(db,2,True,2)
    for n in range(3):command(db,b,scope=["16:9"],age=30+n)
    capped=job(db,3,True,5)
    held=job(db,4,True,videoCapabilityHold={"code":"blocked"})
    v=job(db,5,attempts=3)
    for n in range(3):command(db,v,scope=["9:16"],age=30+n)
    db.commit()
    assert [c["listingId"] for c in q.reconcile_queue(db,TENANT,NOW)["newCommands"]]==[h.listing_key]
    assert [j.attempts for j in (h,b,capped,v)]==[2,2,5,3]
    assert held.output_receipts["videoCapabilityHold"]=={"code":"blocked"}

def test_completed_vertical_command_not_repurposed(db):
    j=job(db,1,True);c=command(db,j,"pending",scope=["9:16"])
    db.commit()
    assert m._eligible_phase(db,TENANT,j,c) is None
    report=q.reconcile_queue(db,TENANT,NOW)
    assert c.status=="receipt_submitted"
    assert report["newVideoCommands"]==1
    fresh=db.get(C,(TENANT,report["newCommands"][0]["commandId"]))
    assert fresh.details["requiredVideoAspectRatios"]==["16:9"]

def test_live_scope_and_finished_repair_protected(db):
    j=job(db,1,True)
    j.status="claimed";j.lease_expires_at=NOW+timedelta(minutes=10)
    j.output_receipts={**j.output_receipts,"videoWorkScope":{"requiredVideoAspectRatios":["9:16"]}}
    assert m._job_required_aspects(j)==["9:16"]
    assert m._unleased_job_required_aspects(j)==["16:9"]
    j.status="pending"
    j.output_receipts={**j.output_receipts,"videoRegeneration":{"requiredVideoAspectRatios":["16:9"]}}
    assert m._video_job_claim_contract(j)["forceFreshVideoAspectRatios"]==["16:9"]
    j.output_receipts={**j.output_receipts,"videoRegeneration":{"requiredVideoAspectRatios":["9:16"]}}
    assert m._video_job_claim_contract(j)["forceFreshVideoAspectRatios"]==[]


def test_vertical_phase_review_does_not_consume_video_budget(db):
    j=job(db,1,attempts=2)
    command(db,j,"reviewed","review_artwork",age=40)
    command(db,j,scope=["9:16"],age=30)
    command(db,j,scope=["9:16"],age=20)
    db.commit()
    assert q.reconcile_queue(db,TENANT,NOW)["newVideoCommands"]==1
    assert j.attempts==2
    assert q.reconcile_queue(db,TENANT,NOW)["newVideoCommands"]==0


def test_horizontal_budget_does_not_charge_known_vertical_failures(db):
    j=job(db,1,True,attempts=4)
    for n in range(3):
        command(db,j,scope=["9:16"],age=40+n)
    command(db,j,scope=["16:9"],age=20)
    db.commit()
    result=q.reconcile_queue(db,TENANT,NOW)
    assert result["newVideoCommands"]==1
    assert db.get(C,(TENANT,result["newCommands"][0]["commandId"])).details["requiredVideoAspectRatios"]==["16:9"]
    assert j.attempts==4


def test_unknown_scope_stays_charged_and_integrity_refusal_stays_held(db):
    a=job(db,1,True,attempts=2)
    for n in range(3): command(db,a,age=20+n)
    b=job(db,2,True,attempts=4)
    c=command(db,b,scope=["16:9"])
    c.details={**c.details,"notes":"integrity_check_failed; not retried per policy"}
    db.commit()
    result=q.reconcile_queue(db,TENANT,NOW)
    assert result["newVideoCommands"]==0
    assert result["refillExcludedByReason"]["phase_recovery_cap"]==1
    assert result["refillExcludedByReason"]["explicit_hold_history"]==1


def test_operator_park_without_pending_command_and_release(db):
    from app.modules.muse_bridge import skip_reconciliation as s
    from fastapi import HTTPException
    j=job(db,1,attempts=2)
    before=deepcopy(j.output_receipts)
    command(db,j,"reviewed","review_artwork",age=40)
    command(db,j,scope=["9:16"],age=30)
    command(db,j,scope=["9:16"],age=20)
    db.commit()
    payload=s.OperatorPark(artworkSha256=SHA,parkId=uuid4(),note="Operator approved dense print park")
    assert s.park(db,TENANT,j.listing_key,payload,NOW)["parkActive"]
    assert s.park(db,TENANT,j.listing_key,payload,NOW)["reused"]
    report=q.reconcile_queue(db,TENANT,NOW)
    assert report["newVideoCommands"]==0
    assert report["refillExcludedByReason"]["operator_park"]==1
    assert s.summary(db,TENANT,NOW)["operatorParkedListings"]==1
    assert s.summary(db,"other",NOW)["operatorParkedListings"]==0
    assert j.attempts==2
    for k,v in before.items(): assert j.output_receipts[k]==v
    with pytest.raises(HTTPException):
        s.unpark(db,TENANT,j.listing_key,s.OperatorUnpark(artworkSha256=SHA,parkId=uuid4()),NOW)
    db.rollback()
    release=s.OperatorUnpark(artworkSha256=SHA,parkId=payload.parkId)
    assert not s.unpark(db,TENANT,j.listing_key,release,NOW)["parkActive"]
    assert s.park(db,TENANT,j.listing_key,payload,NOW)["parkActive"] is False
    assert q.reconcile_queue(db,TENANT,NOW)["newVideoCommands"]==1


def test_operator_park_never_transfers_lease_or_clears_other_hold(db):
    from app.modules.muse_bridge import skip_reconciliation as s
    from fastapi import HTTPException
    j=job(db,1,attempts=4)
    c=command(db,j,status="claimed",scope=["9:16"])
    c.lease_hash="d"*64
    c.lease_expires_at=NOW+timedelta(minutes=30)
    db.commit()
    p=s.OperatorPark(artworkSha256=SHA,parkId=uuid4(),note="Operator approved dense print park")
    with pytest.raises(HTTPException): s.park(db,TENANT,j.listing_key,p,NOW)
    db.rollback()
    assert c.status=="claimed" and c.lease_hash=="d"*64
    with pytest.raises(HTTPException): s.park(db,"other",j.listing_key,p,NOW)
    db.rollback()
    with pytest.raises(HTTPException):
        s.park(db,TENANT,j.listing_key,s.OperatorPark(artworkSha256="e"*64,parkId=uuid4(),note=p.note),NOW)
    db.rollback()
    assert not s.park_active(j)
    # Isolated fixture: no lease after worker terminal completion.
    c.status="failed";c.lease_hash=None;c.lease_expires_at=None
    j.output_receipts={**j.output_receipts,s.KEY:{"policy":s.POLICY,"reason":"terminal_hold","artworkSha256":SHA}}
    db.commit()
    assert s.park(db,TENANT,j.listing_key,p,NOW)["otherHoldActive"]
    assert not s.unpark(db,TENANT,j.listing_key,s.OperatorUnpark(artworkSha256=SHA,parkId=p.parkId),NOW)["parkActive"]
    assert s.active(j,NOW) and not q.can_refill(j,[],NOW,m)


def test_repeated_design_lock_failures_wait_for_explicit_park_release(db):
    from app.modules.muse_bridge import skip_reconciliation as s
    j=job(db,1,attempts=2)
    command(db,j,"reviewed","review_artwork",age=40)
    for n in range(2):
        c=command(db,j,scope=["9:16"],age=20+n)
        c.details={**c.details,"notes":"FAILED design lock: renderer changed small letters"}
    db.commit()
    assert q.reconcile_queue(db,TENANT,NOW)["refillExcludedByReason"]["repeat_design_lock_failure"]==1
    assert q.can_refill(j,q._history(db,TENANT,j.listing_key),NOW,m) is False
    p=s.OperatorPark(artworkSha256=SHA,parkId=uuid4(),note="Operator approved dense print park")
    s.park(db,TENANT,j.listing_key,p,NOW)
    s.unpark(db,TENANT,j.listing_key,s.OperatorUnpark(artworkSha256=SHA,parkId=p.parkId),NOW)
    assert q.reconcile_queue(db,TENANT,NOW)["newVideoCommands"]==1
    assert j.attempts==2


def test_operator_park_routes_reject_missing_operator_credentials(db, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.core.database import get_db
    from app.modules.muse_bridge import skip_reconciliation as s
    app=FastAPI();app.include_router(m.router)
    app.dependency_overrides[get_db]=lambda: db
    j=job(db,1);db.commit()
    lid=j.listing_key
    p=s.OperatorPark(artworkSha256=SHA,parkId=uuid4(),note="Operator approved dense print park")
    monkeypatch.setenv("CAM_MUSE_BRIDGE_TOKEN", "a"*48)
    monkeypatch.setenv("CAM_MUSE_COMMAND_TOKEN", "b"*48)
    monkeypatch.setenv("CAM_MUSE_TENANT_ID", TENANT)
    client=TestClient(app)
    path="/api/v1/muse-bridge/jobs/"+lid+"/operator-park"
    response=client.post(path,json=p.model_dump(mode="json"))
    assert response.status_code==401
    response=client.post(path,json=p.model_dump(mode="json"),headers={"Authorization":"Bearer "+"a"*48})
    assert response.status_code==401
    assert not s.park_active(j)


@pytest.mark.parametrize("case",["front","front_operator_threshold","unknown_front","tag","wrong_placement","wrong_design","provider_refusal","stale"])
def test_source_scope_advisory_preserves_failed_verdict_and_real_holds(db,case,monkeypatch):
    monkeypatch.setenv("CAM_MUSE_ADVISORY_QA_ENABLED","true")
    from app.modules.muse_bridge import workflow_contract as w, native_placement_review as pr
    from app.modules.muse_bridge import latest_artwork as latest
    lid="1234567899";uid=str(uuid4());aid="c"*24
    pos="unknown" if case in ("unknown_front","wrong_placement") else "front"
    native=pr.NativeMatch(uid,aid,pos)
    source="https://i.etsystatic.com/test.jpg"
    review={"verdict":"fail","reviewer":"muse","artwork_sha256":SHA,
        "confidence":.8 if case=="tag" else .90 if case=="front_operator_threshold" else .98,
        "checks":{k:True for k in w.CHECKS},
        "notes":"Artwork matches. Source photo has no readable Comfort Colors C1717 tag." if case=="tag" else
        "GARMENT_MISMATCH_HOLD: source sweatshirt is not C1717; all artwork checks passed."}
    if pos=="unknown":
        review["placement_review"]={"policy":pr.POLICY,"jobId":uid,"assetId":aid,
            "placementReviewId":pr.review_id(native,SHA,source),
            "observedPlacement":"back" if case=="wrong_placement" else "front_center"}
    if case=="wrong_design":review["checks"]["designMatchesSource"]=False
    if case=="provider_refusal":review["notes"]+=" Provider refusal."
    if case=="stale":review["artwork_sha256"]="b"*64
    row=J(tenant_id=TENANT,listing_key=lid,picked_at=NOW,title="Test shirt",
        artwork_sha256=SHA,product_image_url=source,status="qa_hold",source_state="qa_hold",
        attempts=0,output_receipts={"visual_qa":review})
    db.add(row)
    db.add(ProcessingJobModel(id=uid,tenant_id=TENANT,entity_type="etsy_listing",entity_id=lid,
        job_type=latest.EXTRACTION_JOB_TYPE,idempotency_key=uid,status="completed",
        payload_json={"source":{"url":source},"design_assets":[{"id":aid,"position":pos,
            "artwork_kind":"native_master_v2","method":"imagegen","output_sha256":SHA}]}))
    db.flush()
    cmd=command(db,row,phase="review_artwork",age=60)
    cmd.details={"notes":"GARMENT_UNVERIFIED_HOLD: no Comfort Colors tag." if case=="tag" else
        "GARMENT_MISMATCH_HOLD: source sweatshirt is not C1717."}
    db.commit()
    result=q.reconcile_queue(db,TENANT,NOW)
    if case in ("front","front_operator_threshold","unknown_front","tag"):
        assert result["sourceQaAdvisoryAdmitted"]==1
        assert result["newVideoCommands"]==1
        assert row.status=="pending"
        assert row.output_receipts["visual_qa"]==review
        qa=w.artwork_qa(row)
        assert qa["status"]=="advisory" and qa["sourceVerdict"]=="fail" and qa["dispatchAuthorized"]
        assert m._stored_native_asset(db,TENANT,lid,SHA)==(uid,aid)
        assert row.attempts==0
        assert q.reconcile_queue(db,TENANT,NOW)["newVideoCommands"]==0
        row.product_image_url=source+"?changed=1"
        assert not w.source_dispatch_allowed(row)
    else:
        assert result["sourceQaAdvisoryAdmitted"]==0
        assert row.status=="qa_hold"
        assert w.artwork_qa(row)["status"]!="advisory"
        assert result["newVideoCommands"]==0


def continuity_source(db,j):
    from app.modules.muse_bridge import latest_artwork as latest
    uid=str(uuid4())
    aid="c"*24
    source="https://i.etsystatic.com/example.jpg"
    db.add(ProcessingJobModel(id=uid,tenant_id=TENANT,entity_type="etsy_listing",
        entity_id=j.listing_key,job_type=latest.EXTRACTION_JOB_TYPE,idempotency_key=uid,
        status="completed",created_at=NOW-timedelta(days=1),
        payload_json={"source":{"url":source},"design_assets":[{
            "artwork_kind":"native_master_v2","method":"imagegen","position":"front",
            "id":aid,"output_sha256":SHA,"source_sha256":"d"*64,"variant":1}]}))
    j.product_image_url=source
    j.artwork_asset_path=latest.design_media_path(uid,aid)
    db.flush()


def test_continuity_reopens_exhausted_transient_without_resetting_attempts(db):
    from app.modules.muse_bridge import production_recovery as p
    j=job(db,1,True,attempts=5)
    continuity_source(db,j)
    for n in range(3):
        c=command(db,j,scope=["16:9"],age=60+n)
        c.details={**c.details,"notes":"renderer upstream HTTP 503 service_overloaded; banked hero"}
    old=deepcopy(j.output_receipts)
    db.commit()
    result=q.reconcile_queue(db,TENANT,NOW)
    assert result["videoContinuityAdmitted"]==1
    assert result["newVideoCommands"]==1
    assert j.attempts==5
    assert p.job_limit(j)==8 and p.phase_limit(j)==6
    assert all(j.output_receipts[k]==v for k,v in old.items())
    pending=db.get(C,(TENANT,result["newCommands"][0]["commandId"]))
    assert pending.details["requiredVideoAspectRatios"]==["16:9"]
    assert m._eligible_phase(db,TENANT,j,pending)=="create_video"
    assert q.reconcile_queue(db,TENANT,NOW)["videoContinuityAdmitted"]==0


def test_continuity_fresh_horizontal_gets_budget_after_vertical_success(db):
    from app.modules.muse_bridge import production_recovery as p
    j=job(db,1,True,attempts=5);continuity_source(db,j)
    for n in range(3):
        c=command(db,j,scope=["9:16"],age=60+n)
        c.details={**c.details,"notes":"QA reject camera crop"}
    command(db,j,"receipt_submitted",scope=["9:16"],age=40)
    db.commit()
    r=q.reconcile_queue(db,TENANT,NOW)
    assert r["newVideoCommands"]==1 and r["videoContinuityAdmitted"]==1
    assert p.marker(j)["reason"]=="verified_other_ratio_needs_budget"
    assert m._verified_video_ratios(j)=={"9:16"}


@pytest.mark.parametrize("reason,note,allowed",[
    ("operator_paused","QA reject framing, print crop; no upload",True),
    ("source_blocked","calibrated-hero gate HTTP 422; no video produced",True),
    ("terminal_hold","renderer upstream HTTP 503 service_overloaded",True),
    ("terminal_hold","unclassified terminal error",False),
    ("provider_refused","renderer upstream HTTP 503 service_overloaded",False),
    ("operator_paused","media tool integrity check refused; HTTP 503",False),
])
def test_continuity_releases_only_proven_recoverable_worker_hold(db,reason,note,allowed):
    from app.modules.muse_bridge import production_recovery as p, skip_reconciliation as sk
    j=job(db,1,attempts=4);continuity_source(db,j)
    c=command(db,j,scope=["9:16"],age=90)
    c.details={**c.details,"notes":note}
    pending=command(db,j,"pending",scope=["9:16"],age=30)
    pending.attempts=0
    hold={"policy":sk.POLICY,"reportId":str(uuid4()),"reason":reason,
          "artworkSha256":SHA,"commandId":pending.command_id,
          "recordedAtUtc":(NOW-timedelta(days=1)).isoformat()}
    j.output_receipts={**j.output_receipts,sk.KEY:hold}
    pending.details={**pending.details,sk.KEY:hold}
    db.commit()
    result=q.reconcile_queue(db,TENANT,NOW)
    assert bool(result["videoContinuityAdmitted"])==allowed
    assert sk.worker_hold_active(j,NOW)!=allowed
    assert (m._eligible_phase(db,TENANT,j,pending)=="create_video")==allowed
    assert j.attempts==4 and pending.attempts==0
    if allowed:
        assert p.marker(j)["releaseWorkerHold"]
        assert pending.details[sk.KEY]["releasedBy"]==p.POLICY


@pytest.mark.parametrize("mode",["old_refusal","structured_refusal","park","lease","source_changed","unknown_failure","recent_failure"])
def test_continuity_does_not_override_safety_or_missing_source(db,mode):
    from app.modules.muse_bridge import production_recovery as p,skip_reconciliation as sk
    j=job(db,1,True,attempts=5);continuity_source(db,j)
    c=command(db,j,scope=["16:9"],age=60)
    c.details={**c.details,"notes":"renderer HTTP 503 service_overloaded"}
    if mode=="old_refusal":
        old=command(db,j,scope=["9:16"],age=120)
        old.details={**old.details,"notes":"media integrity check refused"}
    elif mode=="structured_refusal":
        c.details={**c.details,"failureCategory":"media_integrity_refused"}
    elif mode=="park":
        j.output_receipts={**j.output_receipts,sk.PARK_KEY:{"policy":sk.PARK_POLICY,"reason":"operator_paused"}}
    elif mode=="lease":
        j.status="claimed";j.lease_expires_at=NOW+timedelta(minutes=5)
    elif mode=="source_changed":
        j.artwork_asset_path="/wrong"
    elif mode=="unknown_failure":
        c.details={"notes":"unknown"}
    elif mode=="recent_failure":
        c.updated_at=NOW-timedelta(minutes=2)
    db.commit()
    assert q.reconcile_queue(db,TENANT,NOW)["videoContinuityAdmitted"]==0
    assert p.job_limit(j)==5


def test_continuity_retry_wave_is_rate_limited(db):
    from app.modules.muse_bridge import production_recovery as p
    j=job(db,1,True,attempts=5);continuity_source(db,j)
    c=command(db,j,scope=["16:9"],age=60)
    c.details={**c.details,"notes":"renderer HTTP 503 service_overloaded"}
    db.commit()
    assert q.reconcile_queue(db,TENANT,NOW)["videoContinuityAdmitted"]==1
    fresh=db.scalar(select(C).where(C.status=="pending"))
    fresh.status="failed";fresh.attempts=3;fresh.details={**fresh.details,"notes":"renderer HTTP 503 service_overloaded"}
    fresh.updated_at=NOW-timedelta(minutes=20)
    j.attempts=p.job_limit(j)
    db.commit()
    assert q.reconcile_queue(db,TENANT,NOW)["videoContinuityAdmitted"]==0


def strict_continuation(db,monkeypatch,attempts=8):
    from app.modules.muse_bridge import production_recovery as p
    monkeypatch.setattr(m,"_story_v33_enabled",lambda:True)
    monkeypatch.setattr(m,"_story_lite_enabled",lambda:True)
    monkeypatch.setattr(m,"_story_v33_allowed_for_job",lambda j:True)
    monkeypatch.setattr(m,"_v4_fabric_pilot_enabled",lambda:False)
    j=job(db,900,True,attempts=attempts)
    continuity_source(db,j)
    spec=m._build_job_story_spec(j)
    pin={"storyVersion":m.STORY_VERSION,"storyOutputContract":m.STORY_OUTPUT_CONTRACT,
         "storySourceContract":m.STORY_SOURCE_CONTRACT,"garmentSku":"C1717",
         "artworkSha256":SHA,"targetDurationSeconds":m.STORY_DURATION_SECONDS,
         "heroGenerationPlans":{r:{k:v[k] for k in ("heroRequestId","heroSeed","storyId")}
                                for r,v in spec["aspectPlans"].items()}}
    j.output_receipts={**j.output_receipts,"story_contract_v33":pin,
        p.KEY:{"policy":p.POLICY,"artworkSha256":SHA,
               "atUtc":(NOW-timedelta(minutes=25)).isoformat(),
               "baselineJobAttempts":5,"jobClaimLimit":8,"phaseRecoveryLimit":4}}
    for age in (20,15,10):
        command(db,j,scope=["16:9"],age=age)
    c=command(db,j,scope=["16:9"],age=1)
    c.details={**c.details,"notes":"failureCategory=lease_or_contract. CAM_STORY_12S_TWO_TAKE_V1 conflicts with Native Video Direct. No video rendered; nothing uploaded."}
    db.flush()
    return j,c


def test_native_contract_recovery_preserves_vertical_and_reopens_horizontal(db,monkeypatch):
    from app.modules.muse_bridge import native_contract_recovery as n,production_recovery as p
    j,c=strict_continuation(db,monkeypatch)
    old=deepcopy(j.output_receipts)
    db.commit()
    report=q.reconcile_queue(db,TENANT,NOW)
    assert report["nativeContractsRecovered"]==1 and report["newVideoCommands"]==1
    assert j.attempts==8 and p.job_limit(j)==11
    assert j.output_receipts["drive_uploads"]==old["drive_uploads"]
    assert j.output_receipts[n.KEY]["previousStoryContract"]==old["story_contract_v33"]
    assert j.output_receipts["visual_qa"]==old["visual_qa"]
    assert j.output_receipts["story_contract_v33"]["heroGenerationPlans"]==old["story_contract_v33"]["heroGenerationPlans"]
    assert m._verified_video_ratios(j)=={"9:16"}
    claim=m._video_job_claim_contract(j)
    assert claim["body"]["storyOutputContract"]==m.LITE_OUTPUT
    assert claim["missingVideoAspectRatios"]==["16:9"]
    assert q.reconcile_queue(db,TENANT,NOW)["nativeContractsRecovered"]==0
    assert c.status=="failed"


@pytest.mark.parametrize("block",["live_job","active_command","refusal","unverified_upload","regeneration","wrong_source","unknown_error","disabled"])
def test_native_contract_recovery_never_overrides_active_or_unsafe_work(db,monkeypatch,block):
    from app.modules.muse_bridge import native_contract_recovery as n
    j,c=strict_continuation(db,monkeypatch)
    if block=="live_job":
        j.status="claimed";j.lease_expires_at=NOW+timedelta(minutes=5)
    elif block=="active_command":
        c.status="claimed";c.lease_expires_at=NOW+timedelta(minutes=5)
    elif block=="refusal":
        c.details={**c.details,"notes":c.details["notes"]+" Provider refusal."}
    elif block=="unverified_upload":
        j.output_receipts={**j.output_receipts,"drive_uploads":{"9:16":{"storageVerified":False}}}
    elif block=="regeneration":
        j.output_receipts={**j.output_receipts,"videoRegeneration":{"requiredVideoAspectRatios":["16:9"]}}
    elif block=="wrong_source":
        j.artwork_asset_path="/wrong"
    elif block=="unknown_error":
        c.details={**c.details,"notes":"unknown error"}
    else:
        monkeypatch.setattr(n,"enabled",lambda:False)
    db.commit()
    assert n.sweep(db,TENANT,[j],NOW,m,q)==[]
    assert j.output_receipts["story_contract_v33"]["storyOutputContract"]==m.STORY_OUTPUT_CONTRACT

def test_sms_discard_blocks_video_recovery_without_touching_saved_media(db):
    from app.modules.etsy_spy.model import EtsySpyListingIdeaLifecycle
    held=job(db,1,vertical=True)
    other=job(db,2)
    saved=deepcopy(held.output_receipts)
    db.add(EtsySpyListingIdeaLifecycle(tenant_id=TENANT,
        listing_key=held.listing_key,idea_id=str(uuid4()),idea_code="I123",
        status="discarded",evidence="sms_discarded_list",observed_at=NOW))
    db.commit()
    report=q.reconcile_queue(db,TENANT,NOW)
    assert [c["listingId"] for c in report["newCommands"]]==[other.listing_key]
    assert held.attempts==0 and held.output_receipts==saved
