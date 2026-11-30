"""Worker-driven API contract. Isolated DB and mocked private Drive, no renderer."""
import hashlib
import io
import json
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI, Response
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.database import Base, get_db
from app.modules.image_orchestrator import worker_driven as wd, candidate_discovery, lite_api
from app.modules.image_orchestrator.model import ImageBatch, ImagePack, ImageFlowControl
from app.modules.etsy_spy.model import (EtsySpyPicked as Picked, EtsySpyListing as Listing,
    EtsySpyListingImage as Gallery, EtsySpyListingImageDeletion as Deleted)
from app.modules.processing.model import ProcessingJobModel as Job
from app.modules.muse_bridge.model import CamMuseJob, CamMuseCommand
from test_candidate_discovery import master

TENANT="wd-fixture"
L1,L2,L3,L4="123456781","123456782","123456783","123456784"
T1="fixture_image01_"+"a"*48
T2="fixture_image02_"+"b"*48
VIDEO="fixture_video_"+"c"*48


def png(n=1,size=(1600,1600)):
    b=io.BytesIO()
    Image.new("RGB",size,(n,40,120)).save(b,format="PNG")
    return b.getvalue()


def auth(token=T1):
    return {"Authorization":"Bearer "+token}


@pytest.fixture
def env(tmp_path,monkeypatch):
    eng=create_engine("sqlite://",connect_args={"check_same_thread":False},poolclass=StaticPool)
    tables=[x.__table__ for x in (Job,Picked,Listing,Gallery,Deleted,ImageBatch,ImagePack,
                                  ImageFlowControl,CamMuseJob,CamMuseCommand)]
    Base.metadata.create_all(eng,tables=tables)
    original=png(200,(80,80));art=wd.digest(original)
    with Session(eng) as db:
        db.add(ImageFlowControl(tenant_id=TENANT,running=True))
        for i,listing in enumerate((L1,L2,L3,L4)):
            db.add(Listing(tenant_id=TENANT,agent_id="fixture",source_session_id="fixture",
                keyword="shirt",source_kind="search",listing_key=listing,title="Test Shirt"))
            db.add(master(listing,i+1,sha=art,tenant=TENANT))
            if listing!=L4:db.add(Picked(tenant_id=TENANT,listing_key=listing))
        db.add(CamMuseJob(tenant_id=TENANT,listing_key=L1,picked_at=wd.utc(),
            title="Video untouched",source_state="saved",status="claimed",attempts=1,
            output_receipts={"sentinel":True}))
        db.commit()
    monkeypatch.setenv("CAM_MUSE_TENANT_ID",TENANT)
    monkeypatch.setenv("CAM_MUSE_IMAGE_LITE_WORKER_TOKEN_SHA256",wd.digest(T1))
    monkeypatch.setenv("CAM_MUSE_BRIDGE_TOKEN",VIDEO)
    monkeypatch.setattr(wd,"load_roster",lambda env:{"muse-01":wd.digest(VIDEO)})
    monkeypatch.setattr(wd,"read_registration",lambda env:None)
    roster=tmp_path/wd.ROSTER
    monkeypatch.setenv("CAM_MUSE_IMAGE_WORKER_ROSTER_FILE",str(roster))
    def write_roster(enabled=True,workers=None):
        roster.write_text(json.dumps({"protocol":wd.PROTOCOL,"tenantId":TENANT,
            "enabled":enabled,"workers":workers or {"muse-image-01":wd.digest(T1),
                                                      "muse-image-02":wd.digest(T2)}}))
        roster.chmod(0o600)
    write_roster()
    async def store(d,role,sha,data):
        return {"drive_file_id":"fixture_original_%02d"%role,
                "drive_thumbnail_id":"fixture_thumbnail_%02d"%role,
                "drive_folder_id":"fixture_garment_folder",
                "drive_thumbnail_folder_id":"fixture_thumb_folder",
                "thumbnail_sha256":hashlib.sha256(b"thumb"+data).hexdigest(),
                "native_width":1600,"native_height":1600}
    remote=AsyncMock(side_effect=store)
    monkeypatch.setattr(wd,"store",remote)
    monkeypatch.setattr("app.modules.etsy_spy.garment_color_observation.safe_observe",
                        lambda *args,**kw:None)
    monkeypatch.setattr("app.modules.muse_bridge.router._read_original_artwork",
        AsyncMock(return_value=Response(original,media_type="image/png",
                                        headers={"X-CAM-Artwork-Variant":"original"})))
    app=FastAPI();app.include_router(wd.router)
    def session():
        with Session(eng) as db:
            db.info["muse_image_lite_test"]=True
            yield db
    app.dependency_overrides[get_db]=session
    with TestClient(app) as c:
        yield c,eng,remote,art,write_roster
    eng.dispose()


def claim(c,token=T1,**body):
    return c.post(wd.PREFIX+"/claim-next",json=body,headers=auth(token))


def grant(c,token=T1):
    r=claim(c,token);assert r.status_code==200,r.text
    d=r.json();assert d["status"]=="claimed",d
    return d["job"],d["lease"]


def headers(job,lease,data,token=T1,color="Black"):
    return {**auth(token),"Content-Type":"image/png","X-CAM-Epoch":str(job["epoch"]),
            "X-CAM-Image-Lease":lease,"X-CAM-Image-Sha256":wd.digest(data),
            "X-CAM-Artwork-Sha256":job["artworkSha256"],"X-CAM-Image-QA":"pass",
            **({"X-CAM-Color":color} if color is not None else {})}


def upload(c,job,lease,role,data=None,token=T1,color="Black"):
    data=png(role) if data is None else data
    return c.put(wd.PREFIX+"/"+job["jobId"]+"/images/"+str(role),
                 content=data,headers=headers(job,lease,data,token,color))


def finish(c,job,lease,token=T1,**kw):
    return c.post(wd.PREFIX+"/"+job["jobId"]+"/complete",headers=auth(token),json={
        "epoch":job["epoch"],"lease":lease,"outcome":"success","rendererIdle":True,
        "outboxResolved":True,**kw})


def read(c,job,token=T1):
    return c.get(wd.PREFIX+"/"+job["jobId"]+"/status",headers=auth(token))


def expire(eng,jid):
    with Session(eng) as db,db.begin():
        db.get(Job,jid).lease_expires_at=wd.utc()-timedelta(seconds=1)


def test_two_workers_claim_distinct_picked_jobs_and_auth(env):
    c,eng,remote,art,write=env
    assert c.get(wd.PREFIX+"/config",headers=auth(VIDEO)).status_code==401
    config=c.get(wd.PREFIX+"/config",headers=auth(T2)).json()
    assert config["workerId"]=="muse-image-02" and not config["bundlePinRequired"]
    assert config["claimAllowed"] and len(config["availableColors"])>=9
    a,la=grant(c);b,lb=grant(c,T2)
    assert a["listingId"]==L1 and b["listingId"]==L2
    assert a["jobId"]!=b["jobId"] and a["artworkSha256"]==art
    assert claim(c).json()["status"]=="active_job"
    assert read(c,a,T2).status_code==404
    assert upload(c,a,la,1,token=T2).status_code==404
    with Session(eng) as db:
        assert lite_api.reservation_blocks_legacy(db,TENANT,L1)
        assert candidate_discovery.inspect_listing(db,TENANT,L1)["reason"]=="WORKER_DRIVEN_PACK_EXISTS"
        v=db.get(CamMuseJob,(TENANT,L1))
        assert v.status=="claimed" and v.output_receipts=={"sentinel":True}
    remote.assert_not_called()


def test_original_upload_all_roles_and_next_product(env):
    c,eng,remote,art,_=env
    a,lease=grant(c)
    original=c.get(a["artworkUrl"],headers={**auth(),"X-CAM-Epoch":str(a["epoch"]),
                                           "X-CAM-Image-Lease":lease})
    assert original.status_code==200 and wd.digest(original.content)==art
    assert finish(c,a,lease).status_code==409
    colors=c.get(wd.PREFIX+"/config",headers=auth()).json()["availableColors"]
    base=colors[0];others=colors[1:9]
    for role in range(1,14):
        color=base if role<=4 else others[role-5] if role<=12 else None
        r=upload(c,a,lease,role,color=color)
        assert r.status_code==200,r.text
        rec=r.json()
        assert rec["storageVerified"] and rec["workerQa"]=="pass"
        assert not rec["independentCamVisualQa"]
    assert len(read(c,a).json()["completedRoles"])==13
    assert finish(c,a,lease).json()["status"]=="completed"
    assert finish(c,a,lease).json()["status"]=="completed"
    assert upload(c,a,lease,1,color=base).status_code==200
    assert remote.await_count==13
    assert grant(c)[0]["listingId"]==L2
    with Session(eng) as db:
        rows=db.scalars(select(Gallery)).all()
        assert len(rows)==13 and all(x.source_job_id.startswith("cam-image-wd-") for x in rows)
        assert all(x.sms_color_metadata["color_source"]=="muse_worker_reported" for x in rows)


def test_upload_fail_retries_exact_bytes_after_fence(env):
    c,eng,remote,art,_=env
    a,lease=grant(c)
    side=remote.side_effect
    remote.side_effect=wd.HTTPException(503,"fixture")
    r=upload(c,a,lease,1)
    assert r.status_code==503 and r.json()["detail"]=="image_upload_retry_same_sha"
    assert read(c,a).json()["pendingUploads"]["1"]["imageSha256"]==wd.digest(png(1))
    assert upload(c,a,lease,1,png(99)).status_code==409
    assert upload(c,a,lease,1).status_code==409
    assert finish(c,a,lease,outcome="retry").status_code==409
    with Session(eng) as db,db.begin():
        j=db.get(Job,a["jobId"])
        d=dict(j.payload_json);d["intents"]={"1":{**d["intents"]["1"],"busyUntil":0}}
        j.payload_json=d
    remote.side_effect=side
    assert upload(c,a,lease,1).status_code==200
    assert upload(c,a,lease,1).status_code==200
    assert remote.await_count==2


def test_expiry_resume_preserves_receipts_and_other_worker_continues(env):
    c,eng,remote,art,_=env
    a,lease=grant(c)
    assert upload(c,a,lease,1).status_code==200
    expire(eng,a["jobId"])
    assert grant(c,T2)[0]["listingId"]==L2
    assert claim(c).json()["status"]=="resume_required"
    assert claim(c,resumeJobId=a["jobId"]).status_code==409
    r=claim(c,resumeJobId=a["jobId"],priorWorkReconciled=True)
    b=r.json()["job"];newlease=r.json()["lease"]
    assert b["epoch"]==2 and b["completedRoles"]==[1]
    assert upload(c,a,lease,2).status_code==409
    assert upload(c,b,newlease,2).status_code==200


def test_safe_release_and_cooldown_dont_block_other_worker(env):
    c,eng,_,_,_=env
    a,la=grant(c)
    assert finish(c,a,la,outcome="deferred",providerCooldown=True,
                  retryAfterSeconds=600,outboxResolved=False).status_code==200
    assert claim(c).json()["status"]=="cooldown"
    b,lb=grant(c,T2);assert b["listingId"]==L2
    assert finish(c,b,lb,token=T2,outcome="retry",outboxResolved=False).status_code==409
    assert finish(c,b,lb,token=T2,outcome="retry").json()["status"]=="retry"
    with Session(eng) as db,db.begin():
        db.get(Job,b["jobId"]).next_attempt_at=wd.utc()-timedelta(seconds=1)
    assert grant(c,T2)[0]["jobId"]==b["jobId"]


def test_stop_blocks_claim_not_inflight_delivery(env):
    c,eng,_,_,write=env
    a,la=grant(c)
    write(False)
    assert not c.get(wd.PREFIX+"/config",headers=auth(T2)).json()["claimAllowed"]
    assert claim(c,T2).status_code==409
    assert upload(c,a,la,1).status_code==200


def test_wrong_dimensions_duplicate_roles_and_changed_color(env):
    c,eng,remote,_,_=env
    a,lease=grant(c)
    assert upload(c,a,lease,1,png(1,(1920,1280))).status_code==422
    assert upload(c,a,lease,1).status_code==200
    assert upload(c,a,lease,2,png(1)).status_code==422
    assert upload(c,a,lease,2,color="White").status_code==422
    assert upload(c,a,lease,1,png(99)).status_code==409
    assert remote.await_count==1


def test_registry_rejects_reused_video_identity(env):
    c,eng,_,_,write=env
    write(workers={"muse-image-02":wd.digest(VIDEO)})
    assert c.get(wd.PREFIX+"/config",headers=auth(VIDEO)).status_code==503
