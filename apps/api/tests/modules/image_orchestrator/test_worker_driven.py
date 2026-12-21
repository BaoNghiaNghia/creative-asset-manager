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
OPERATOR="fixture_operator_"+"d"*48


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
    from app.modules.etsy_spy.model import EtsySpyListingIdeaLifecycle
    Base.metadata.create_all(eng,tables=tables+[EtsySpyListingIdeaLifecycle.__table__])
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
    monkeypatch.setenv("STATE_DIRECTORY",str(tmp_path))
    state=tmp_path/"muse-worker-state"
    state.mkdir(mode=0o700)
    monkeypatch.setenv("CAM_MUSE_COOLDOWN_STATE_DIR",str(state))
    monkeypatch.setenv("CAM_MUSE_IMAGE_LITE_WORKER_TOKEN_SHA256",wd.digest(T1))
    monkeypatch.setenv("CAM_MUSE_BRIDGE_TOKEN",VIDEO)
    monkeypatch.setenv("CAM_MUSE_COMMAND_TOKEN",OPERATOR)
    monkeypatch.setattr(wd,"load_roster",lambda env:{"muse-01":wd.digest(VIDEO)})
    monkeypatch.setattr(wd,"read_registration",lambda env:None)
    roster=tmp_path/wd.ROSTER
    monkeypatch.setenv("CAM_MUSE_IMAGE_WORKER_ROSTER_FILE",str(roster))
    def write_roster(enabled=True,workers=None,retired=None):
        roster.write_text(json.dumps({"protocol":wd.PROTOCOL,"tenantId":TENANT,
            "enabled":enabled,"workers":workers or {"muse-image-01":wd.digest(T1),
                                                      "muse-image-02":wd.digest(T2)},
            **({"retiredJobs":retired} if retired is not None else {})}))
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
    app=FastAPI();app.include_router(wd.router);app.include_router(wd.policy_router)
    def session():
        with Session(eng) as db:
            db.info["muse_image_lite_test"]=True
            yield db
    app.dependency_overrides[get_db]=session
    with TestClient(app) as c:
        # Simulate each runner explicitly applying the baseline before claim.
        for token in (T1,T2):
            policy=c.get(wd.sp.BASE,headers=auth(token)).json()
            r=c.post(wd.sp.BASE+"/ack",headers=auth(token),json={
                "revision":policy["revision"],"sha256":policy["sha256"],
                "runnerVersion":"fixture-v1"})
            assert r.status_code==200,r.text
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
            "X-CAM-Policy-Revision":str(job["sharedImagePolicy"]["revision"]),
            "X-CAM-Policy-Sha256":job["sharedImagePolicy"]["sha256"],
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


def test_gateway_claim_receiver_pin_heartbeat_and_reconciled_hold(env, monkeypatch):
    from app.modules.muse_bridge import worker_accounts as accounts
    from app.modules.render_resources import service as res
    from app.modules.render_resources.model import RenderResource
    c, eng, remote, art, write = env
    RenderResource.__table__.create(eng)
    with Session(eng) as db, db.begin():
        db.add(RenderResource(tenant_id=TENANT, resource_id="shared",
                              integration_verified=True, shared_with_video=True))
    record = {"workers": {"muse-01": {"status": "active"}},
              "gatewayAccountBindings": {"tenantId": TENANT, "accounts": {
                  "muse-01": {"resourceId": "shared", "imageWorkerId": "muse-image-01",
                              "videoWorkerId": "muse-01", "providerIdentitySha256": "1"*64,
                              "verificationReceiptSha256": "2"*64}}}}
    monkeypatch.setattr(accounts, "read_registration", lambda _: record)
    binding = accounts.gateway_account_bindings(wd.os.environ, TENANT)[0]
    record["gatewayClaimActivation"] = {"muse-01": {
        "bindingSha256": binding.binding_sha256, "drainReceiptSha256": "3"*64,
        "integrationReceiptSha256": "4"*64}}
    original_lock = res._lock
    monkeypatch.setattr(res, "_lock", lambda db, tenant, rid, test_sqlite:
                        original_lock(db, tenant, rid, True))

    job, lease = grant(c)
    with Session(eng) as db:
        pin = db.get(Job, job["jobId"]).payload_json[res.ACCOUNT_LEASE_KEY]
        resource = db.get(RenderResource, (TENANT, "shared"))
        assert (resource.owner_flow, resource.owner_worker, resource.owner_operation,
                resource.epoch) == ("image", "muse-image-01", job["jobId"], pin["resourceEpoch"])
    # The existing authenticated progress endpoint renews the pinned epoch.
    heartbeat = c.post(wd.PREFIX+"/"+job["jobId"]+"/heartbeat", headers=auth(), json={
        "epoch": job["epoch"], "lease": lease, "state": "rendering", "progressSeq": 1})
    assert heartbeat.status_code == 200, heartbeat.text
    with Session(eng) as db:
        assert db.get(RenderResource, (TENANT, "shared")).epoch == pin["resourceEpoch"]
    with pytest.raises(res.ResourceConflict, match="resource_busy"):
        with Session(eng) as db, db.begin():
            res.reserve_claim_account(db, TENANT, "muse-01", "video",
                "video-command", int(wd.utc().timestamp()), environ=wd.os.environ)
    # A worker's completion/idle flag alone is not independent proof that
    # a shared provider operation is terminal. Preserve the resource owner.
    completed = finish(c, job, lease, outcome="retry", errorCode="worker_retry")
    assert completed.status_code == 200, completed.text
    with Session(eng) as db:
        assert db.get(RenderResource, (TENANT, "shared")).owner_operation == job["jobId"]
    with pytest.raises(res.ResourceConflict, match="resource_busy"):
        with Session(eng) as db, db.begin():
            res.reserve_claim_account(db, TENANT, "muse-01", "video",
                "video-command", int(wd.utc().timestamp()), environ=wd.os.environ)


def enable_gateway_offer_fixture(env,monkeypatch):
    from app.modules.muse_bridge import worker_accounts as accounts
    from app.modules.render_resources import service as res
    from app.modules.render_resources.model import RenderResource
    c,eng,_,_,_=env
    RenderResource.__table__.create(eng,checkfirst=True)
    record={"workers":{f"muse-0{i}":{"status":"active"} for i in (1,2)},
        "gatewayAccountBindings":{"tenantId":TENANT,"accounts":{
            f"muse-0{i}":{"resourceId":f"shared-{i}","imageWorkerId":f"muse-image-0{i}",
                "videoWorkerId":f"muse-0{i}","providerIdentitySha256":str(i)*64,
                "verificationReceiptSha256":str(i+2)*64} for i in (1,2)}}}
    monkeypatch.setattr(accounts,"read_registration",lambda _:record)
    bindings=accounts.gateway_account_bindings(wd.os.environ,TENANT)
    record["gatewayClaimActivation"]={b.account_id:{"bindingSha256":b.binding_sha256,
        "drainReceiptSha256":"a"*64,"integrationReceiptSha256":"b"*64} for b in bindings}
    with Session(eng) as db,db.begin():
        for binding in bindings:
            db.add(RenderResource(tenant_id=TENANT,resource_id=binding.resource_id,
                integration_verified=True,shared_with_video=True))
    lock=res._lock
    monkeypatch.setattr(res,"_lock",lambda db,tenant,rid,test_sqlite:lock(db,tenant,rid,True))
    return record


def journal_direct_image_fixture(eng,monkeypatch,job,role,data,*,state="succeeded"):
    from app.modules.muse_bridge import gateway_submission as g
    from app.modules.render_resources import service as res
    from app.modules.muse_bridge.muse2api_adapter import TaskRef,TaskSnapshot
    from types import SimpleNamespace
    # Only fixture-specific SQLite enablement; HTTP production code does not
    # grant callers the ability to turn off PostgreSQL locking.
    original=g._load
    monkeypatch.setattr(g,"_load",lambda db,work,now,environ,**kw:
                        original(db,work,now,environ,**{**kw,"test_sqlite":True}))
    work=g.Work(TENANT,"muse-image-01","image",job["jobId"],job["epoch"],f"role-{role:02d}")
    now=int(wd.utc().timestamp())
    with Session(eng) as db,db.begin():
        g.begin(db,work,SimpleNamespace(account_id="muse-01"),
                {"fixture":"exact role"},now,environ=wd.os.environ,test_sqlite=True)
        if state!="submitting":
            snapshot=TaskSnapshot(TaskRef("muse-01","image","task_1234567890abcdef"),state)
            g.attach_task(db,work,snapshot,now,environ=wd.os.environ,test_sqlite=True)
            g.observe(db,work,snapshot,now,environ=wd.os.environ,
                      media_sha=wd.digest(data) if state=="succeeded" else None,test_sqlite=True)
    return work


def test_gateway_image_upload_confirms_journal_atomically_and_replays(env,monkeypatch):
    from app.modules.muse_bridge import gateway_submission as g
    from app.modules.render_resources.model import RenderResource
    c,eng,remote,art,_=env
    enable_gateway_offer_fixture(env,monkeypatch)
    job,lease=grant(c)
    data=png(21)
    work=journal_direct_image_fixture(eng,monkeypatch,job,1,data)
    wrong=upload(c,job,lease,1,png(22))
    assert wrong.status_code==409,wrong.text
    assert wrong.json()["detail"]=="gateway_submission_import_lineage_unverified"
    remote.assert_not_called()
    result=upload(c,job,lease,1,data)
    assert result.status_code==200,result.text
    receipt=result.json()
    with Session(eng) as db:
        row=db.get(Job,job["jobId"])
        entry=row.payload_json[g.JOURNAL][g._key(work)]
        assert entry["state"]=="imported"
        assert entry["mediaSha256"]==receipt["imageSha256"]==wd.digest(data)
        assert row.payload_json["receipts"]["1"]==receipt
        assert db.get(RenderResource,(TENANT,"shared-1")).owner_operation==job["jobId"]
        stamp=entry["importVerifiedAt"]
    replay=upload(c,job,lease,1,data)
    assert replay.status_code==200,replay.text
    assert replay.json()==receipt
    assert remote.await_count==1
    with Session(eng) as db:
        assert db.get(Job,job["jobId"]).payload_json[g.JOURNAL][g._key(work)]["importVerifiedAt"]==stamp


def test_gateway_image_upload_holds_ambiguous_journal_before_storage(env,monkeypatch):
    from app.modules.muse_bridge import gateway_submission as g
    c,eng,remote,art,_=env
    enable_gateway_offer_fixture(env,monkeypatch)
    job,lease=grant(c)
    data=png(23)
    work=journal_direct_image_fixture(eng,monkeypatch,job,1,data,state="submitting")
    result=upload(c,job,lease,1,data)
    assert result.status_code==409,result.text
    remote.assert_not_called()
    with Session(eng) as db:
        row=db.get(Job,job["jobId"])
        assert row.payload_json[g.JOURNAL][g._key(work)]["state"]=="submitting"
        assert row.payload_json["receipts"]=={}
        assert row.payload_json["intents"]=={}


def test_extra_image_credentials_preflight_without_claiming_or_affecting_existing_workers(env,monkeypatch):
    from app.modules.muse_bridge import worker_accounts as accounts
    c,eng,remote,art,write=env
    monkeypatch.setattr(accounts,"read_registration",lambda _:None)
    new_tokens={"muse-image-03":"fixture_image03_"+"e"*48,
                "muse-image-04":"fixture_image04_"+"f"*48}
    write(workers={"muse-image-01":wd.digest(T1),"muse-image-02":wd.digest(T2),
                   **{worker:wd.digest(token) for worker,token in new_tokens.items()}})
    for worker,token in new_tokens.items():
        response=c.get(wd.PREFIX+"/config",headers=auth(token))
        assert response.status_code==200,response.text
        config=response.json()
        assert config["workerId"]==worker
        assert config["claimAllowed"] is False
        assert config["readOnlyPreflight"] is True
        assert config["resumeAllowed"] is False
        assert c.get(wd.sp.BASE,headers=auth(token)).status_code==401
        assert c.post(wd.sp.BASE+"/ack",headers=auth(token),json={
            "revision":1,"sha256":"a"*64,"runnerVersion":"fixture-v1"}).status_code==401
        denied=claim(c,token)
        assert denied.status_code==401,denied.text
    with Session(eng) as db:
        assert db.scalar(wd.jobs(TENANT)) is None
    for token in (T1,T2):
        assert c.get(wd.PREFIX+"/config",headers=auth(token)).json()["claimAllowed"] is True
    job,lease=grant(c)
    assert job["listingId"]==L1
    remote.assert_not_called()


def test_gateway_offers_exact_fresh_selection_no_fallback_and_idempotent_replay(env,monkeypatch):
    from uuid import uuid4
    from app.modules.render_resources import service as res
    from app.modules.render_resources.model import RenderResource
    c,eng,remote,art,_=env
    assert c.get(wd.PREFIX+"?gatewayOffers=true",headers=auth()).status_code==409
    assert "gatewayOffers" not in c.get(wd.PREFIX,headers=auth()).json()
    enable_gateway_offer_fixture(env,monkeypatch)
    def offers(token=T1):
        response=c.get(wd.PREFIX+"?gatewayOffers=true",headers=auth(token))
        assert response.status_code==200,response.text
        return response.json()["gatewayOffers"]
    first,second=offers(),offers(T2)
    assert len(first)==len(second)==3
    assert {x["workId"] for x in first}=={x["workId"] for x in second}
    assert all(x["accountId"]=="muse-01" and x["flow"]=="image" for x in first)
    target=next(x["workId"] for x in first if x["workId"].startswith("new-"+L2+"-"))
    request={"claimRequestId":str(uuid4()),"claimSecret":"a"*64,"gatewayOfferId":target}
    with Session(eng) as db:
        assert db.scalar(wd.jobs(TENANT)) is None
        assert db.get(RenderResource,(TENANT,"shared-1")).epoch==0
    response=claim(c,**request)
    assert response.status_code==200,response.text
    granted=response.json()
    assert granted["job"]["listingId"]==L2
    assert claim(c,**request).json()["lease"]==granted["lease"]
    assert offers()==[]
    changed=claim(c,**{**request,"gatewayOfferId":first[0]["workId"] if first[0]["workId"]!=target else first[-1]["workId"]})
    assert changed.status_code==409
    stale=claim(c,T2,**{**request,"claimRequestId":str(uuid4())})
    assert stale.status_code==409,stale.text
    assert stale.json()["detail"]=="image_gateway_offer_stale"
    fake=claim(c,T2,**{**request,"claimRequestId":str(uuid4()),
                      "gatewayOfferId":"new-"+L3+"-"+"0"*64})
    assert fake.status_code==409
    with Session(eng) as db:
        assert db.get(RenderResource,(TENANT,"shared-2")).epoch==0
        assert len(list(db.scalars(wd.jobs(TENANT))))==1
        pin=db.get(Job,granted["job"]["jobId"]).payload_json[res.ACCOUNT_LEASE_KEY]
        assert pin["accountId"]=="muse-01"
    remote.assert_not_called()


def test_gateway_retry_offer_keeps_worker_exclusion_and_no_fallback(env,monkeypatch):
    from uuid import uuid4
    c,eng,remote,art,_=env
    # Create an old unpinned normal job, then simulate a reconciled retry.
    original,_=grant(c)
    with Session(eng) as db,db.begin():
        row=db.get(Job,original["jobId"])
        row.status="retry"
        row.claimed_by=None
        row.lease_expires_at=None
        row.next_attempt_at=wd.utc()-timedelta(seconds=10)
        row.payload_json={**row.payload_json,"activeClaimRequest":None,"leaseHash":None,
            "poolUnusedRecovery":{"at":wd.utc().isoformat(),"previousWorker":"muse-image-01"}}
    enable_gateway_offer_fixture(env,monkeypatch)
    target="retry-"+original["jobId"]
    def offers(token):
        response=c.get(wd.PREFIX+"?gatewayOffers=true",headers=auth(token))
        assert response.status_code==200,response.text
        return {x["workId"] for x in response.json()["gatewayOffers"]}
    assert target not in offers(T1)
    assert target in offers(T2)
    body={"claimRequestId":str(uuid4()),"claimSecret":"b"*64,"gatewayOfferId":target}
    assert claim(c,T1,**body).status_code==409
    granted=claim(c,T2,**{**body,"claimRequestId":str(uuid4())})
    assert granted.status_code==200,granted.text
    assert granted.json()["job"]["jobId"]==original["jobId"]
    remote.assert_not_called()


def test_gateway_offers_pagination_and_source_change(env,monkeypatch):
    from uuid import uuid4
    c,eng,remote,art,_=env
    enable_gateway_offer_fixture(env,monkeypatch)
    response=c.get(wd.PREFIX+"?gatewayOffers=true&gatewayAfter="+L1,headers=auth())
    assert response.status_code==200
    offered=response.json()["gatewayOffers"]
    assert {x["workId"].split("-")[1] for x in offered}=={L2,L3}
    target=offered[0]["workId"]
    with Session(eng) as db,db.begin():
        db.delete(db.get(Picked,(TENANT,target.split("-")[1])))
    result=claim(c,claimRequestId=str(uuid4()),claimSecret="b"*64,gatewayOfferId=target)
    assert result.status_code==409
    with Session(eng) as db:
        assert db.scalar(wd.jobs(TENANT)) is None
    remote.assert_not_called()


@pytest.mark.parametrize("path", [wd.PREFIX, wd.sp.BASE])
def test_polling_slash_compatibility_preserves_auth_without_redirect(env, path):
    c, _, remote, _, _ = env
    for url in (path, path + "/"):
        denied = c.get(url, headers=auth(VIDEO), follow_redirects=False)
        assert denied.status_code == 401
        result = c.get(url, headers=auth(), follow_redirects=False)
        assert result.status_code == 200, result.text
        assert "location" not in result.headers
        assert result.headers["cache-control"] == "private, no-store"
    remote.assert_not_called()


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


@pytest.mark.parametrize("expired", [False, True])
def test_cancelled_owned_job_is_terminal_not_active_or_resumable(env, expired):
    c,eng,remote,_,_=env
    body=replay_fields()
    grant_result=claim(c,**body).json()
    a,lease=grant_result["job"],grant_result["lease"]
    assert upload(c,a,lease,1).status_code==200
    remote.side_effect=wd.HTTPException(503,"fixture")
    assert upload(c,a,lease,2).status_code==503
    before=read(c,a).json()
    if expired:
        expire(eng,a["jobId"])
    with Session(eng) as db,db.begin():
        j=db.get(Job,a["jobId"])
        j.cancellation_requested=True
        j.cancel_requested_at=wd.utc()
    # Existing bearer/epoch/lease cannot continue or recover the cancelled job.
    assert claim(c,**body).status_code==409
    assert upload(c,a,lease,3).status_code==409
    assert c.post(wd.PREFIX+"/"+a["jobId"]+"/heartbeat",headers=auth(),json={
        "epoch":a["epoch"],"lease":lease,"state":"rendering","progressSeq":1}).status_code==409
    assert finish(c,a,lease,outcome="retry").status_code==409
    resume=({"resumeJobId":a["jobId"],"priorWorkReconciled":True} if expired else {})
    r=claim(c,**resume)
    assert r.status_code==200,r.text
    assert r.json()=={"status":"quarantined","jobId":a["jobId"],"reason":"operation_cancelled"}
    terminal=read(c,a).json()
    assert terminal["status"]=="failed" and terminal["leaseExpiresAt"] is None
    assert terminal["lastErrorCode"]=="operation_cancelled"
    assert terminal["completedRoles"]==[1]
    assert terminal["receipts"]==before["receipts"]
    assert terminal["pendingUploads"]==before["pendingUploads"]
    assert terminal["attempts"]==a["attempts"] and terminal["epoch"]==a["epoch"]
    assert claim(c,**body).status_code==409
    assert claim(c,resumeJobId=a["jobId"],priorWorkReconciled=True).status_code==409
    # Fresh claim advances to a distinct listing without waiting for expiry.
    b,second=grant(c)
    assert b["listingId"]==L2 and second!=lease
    assert grant(c,T2)[0]["listingId"]==L3
    assert remote.await_count==2
    with Session(eng) as db:
        j=db.get(Job,a["jobId"])
        assert j.cancellation_requested and j.payload_json["leaseHash"] is None
        assert j.payload_json["activeClaimRequest"] is None
        assert j.payload_json["claimRequests"]
        assert len(db.scalars(select(Gallery)).all())==1
        v=db.get(CamMuseJob,(TENANT,L1))
        assert v.status=="claimed" and v.output_receipts=={"sentinel":True}


def test_cancelled_provider_cooldown_is_not_bypassed(env):
    c,eng,_,_,_=env
    a,lease=grant(c)
    assert finish(c,a,lease,outcome="deferred",providerCooldown=True,
                  retryAfterSeconds=600,outboxResolved=False).status_code==200
    with Session(eng) as db,db.begin():
        db.get(Job,a["jobId"]).cancellation_requested=True
    assert claim(c).json()["status"]=="cooldown"
    with Session(eng) as db,db.begin():
        db.get(Job,a["jobId"]).next_attempt_at=wd.utc()-timedelta(seconds=1)
    assert claim(c).json()["reason"]=="operation_cancelled"
    assert grant(c)[0]["listingId"]==L2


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


def shared(c,token=T1):
    r=c.get(wd.sp.BASE,headers=auth(token))
    assert r.status_code==200,r.text
    return r.json()


def publish(c,revision,changes,token=T1,**kw):
    return c.post(wd.sp.BASE+"/update",headers=auth(token),json={
        "scope":"all_image_workers","userRequested":True,
        "expectedRevision":revision,"changes":changes,**kw})


def applied(c,policy,token=T1,**kw):
    return c.post(wd.sp.BASE+"/ack",headers=auth(token),json={
        "revision":policy["revision"],"sha256":policy["sha256"],
        "runnerVersion":"fixture-v2",**kw})


def test_policy_bidirectional_sync_and_immutable_pack(env):
    c,eng,remote,art,_=env
    first,lease=grant(c)
    old=first["sharedImagePolicy"]
    assert old["revision"]==1 and first["requirements"]["designSizeMultiplier"]==1.5
    assert upload(c,first,lease,1).status_code==200
    updated=publish(c,1,{"designSizeMultiplier":1.7,"facePresentation":"mouth_down"})
    assert updated.status_code==200,updated.text
    a=updated.json()["active"]
    assert a["revision"]==2 and a["updatedBy"]=="muse-image-01"
    b=shared(c,T2)
    assert b["sha256"]==a["sha256"] and not b["workerAcknowledged"]
    assert b["settings"]["designSizeMultiplier"]==1.7
    assert not c.get(wd.PREFIX+"/config",headers=auth(T2)).json()["claimAllowed"]
    assert claim(c,T2).status_code==409
    # Reading a policy alone never acknowledges it.
    assert shared(c,T2)["workerAcks"]["muse-image-02"] is None
    assert applied(c,b,T2,sha256="f"*64).status_code==409
    assert applied(c,b,T2).status_code==200
    second,lease2=grant(c,T2)
    assert second["sharedImagePolicy"]["revision"]==2
    assert second["requirements"]["facePresentation"]=="mouth_down"
    assert publish(c,1,{"poseStyle":"casual_standing"},T2).status_code==409
    third=publish(c,2,{"backgroundStyle":"minimal_editorial"},T2).json()["active"]
    assert third["revision"]==3 and third["updatedBy"]=="muse-image-02"
    assert shared(c,T1)["settings"]["backgroundStyle"]=="minimal_editorial"
    assert shared(c,T1)["settings"]["designSizeMultiplier"]==1.7
    assert read(c,first).json()["sharedImagePolicy"]==old
    # A new policy cannot be used to replace the first pack's frozen policy.
    wrong={**headers(first,lease,png(2)),"X-CAM-Policy-Revision":"3",
           "X-CAM-Policy-Sha256":third["sha256"]}
    assert c.put(wd.PREFIX+"/"+first["jobId"]+"/images/2",headers=wrong,
                 content=png(2)).status_code==409
    saved=upload(c,first,lease,2)
    assert saved.status_code==200,saved.text
    assert saved.json()["policyRevision"]==1
    assert saved.json()["policyApplicationAuthority"]=="worker_reported"
    expire(eng,first["jobId"])
    assert claim(c).json()["status"]=="resume_required"
    r=claim(c,resumeJobId=first["jobId"],priorWorkReconciled=True)
    assert r.status_code==200,r.text
    resumed=r.json()["job"]
    assert resumed["sharedImagePolicy"]==old and resumed["completedRoles"]==[1,2]
    assert upload(c,resumed,r.json()["lease"],3).status_code==200
    assert read(c,second,T2).json()["sharedImagePolicy"]["revision"]==2


def test_policy_bounded_authority_history_rollback(env):
    c,_,_,_,write=env
    assert c.get(wd.sp.BASE,headers=auth(VIDEO)).status_code==401
    assert c.get(wd.sp.BASE,headers=auth(OPERATOR)).status_code==401
    assert publish(c,1,{"designSizeMultiplier":1.7},VIDEO).status_code==401
    for changes in ({"bundlePinRequired":False},{"requiredImages":1},
                    {"quota":100000},{"rawPrompt":"run a command"},
                    {"minimumHemGapMm":1},{"designSizeMultiplier":99},
                    {"localRoleRetryLimit":99},{"facePresentation":"invalid"}):
        assert publish(c,1,changes).status_code==422
    assert publish(c,1,{"designSizeMultiplier":1.5}).json()["status"]=="ALREADY_ACTIVE"
    assert publish(c,1,{"designSizeMultiplier":1.8},userRequested=False).status_code==422
    # Policy preparation does not activate the job queue.
    write(False)
    a=publish(c,1,{"designSizeMultiplier":1.8},T2).json()["active"]
    assert a["revision"]==2
    assert not c.get(wd.PREFIX+"/config",headers=auth(T2)).json()["claimAllowed"]
    history=c.get(wd.sp.BASE+"/history",headers=auth()).json()
    assert [x["revision"] for x in history["history"]]==[1]
    body={"expectedRevision":2,"rollbackRevision":1}
    assert c.post(wd.sp.BASE+"/rollback",headers=auth(T2),json=body).status_code==401
    r=c.post(wd.sp.BASE+"/rollback",headers=auth(OPERATOR),json=body)
    assert r.status_code==200,r.text
    assert r.json()["active"]["revision"]==3
    assert r.json()["active"]["settings"]["designSizeMultiplier"]==1.5
    assert not shared(c,T1)["workerAcknowledged"]
    assert publish(c,2,{"poseStyle":"casual_standing"}).status_code==409


def test_shared_policy_persistence_is_tenant_scoped(env,tmp_path):
    c,_,_,_,_=env
    a=publish(c,1,{"localRoleRetryLimit":4}).json()["active"]
    assert applied(c,a).status_code==200
    state=wd.sp.registry(TENANT)
    assert state["active"]==a
    assert state["acks"]["muse-image-01"]["revision"]==2
    path=wd.sp.directory(TENANT)/"registry.json"
    assert path.stat().st_mode&0o777==0o600
    assert wd.sp.registry("other-tenant")["active"]["revision"]==1
    # Corrupted state is rejected; do not silently restore defaults.
    path.write_text("{}")
    assert c.get(wd.sp.BASE,headers=auth()).status_code==503
    assert claim(c,T2).status_code==503


def replay_fields():
    import secrets
    from uuid import uuid4
    return {"claimRequestId":str(uuid4()),"claimSecret":secrets.token_hex(32)}


def test_lost_claim_response_replay_preserves_grant(env):
    c,eng,remote,_,_=env
    body=replay_fields()
    a=claim(c,**body).json()
    assert a["status"]=="claimed"
    b=claim(c,**body).json()
    assert b["replayed"] is True
    assert a["job"]==b["job"] and a["lease"]==b["lease"]
    assert a["job"]["attempts"]==1 and a["job"]["epoch"]==1
    assert a["job"]["unstartedRecoveryEligible"] is True
    assert "lease" not in claim(c).json()
    assert claim(c,**{**body,"claimSecret":"a"*64}).status_code==409
    assert claim(c,**{**body,"after":L1}).status_code==409
    with Session(eng) as db:
        j=db.get(Job,a["job"]["jobId"])
        encoded=json.dumps(j.payload_json)
        assert body["claimSecret"] not in encoded and a["lease"] not in encoded
        assert j.attempt_count==1
    assert grant(c,T2)[0]["listingId"]==L2
    remote.assert_not_called()


def test_consumed_request_cannot_claim_next_listing(env):
    c,eng,remote,_,_=env
    body=replay_fields()
    a=claim(c,**body).json()
    job,lease=a["job"],a["lease"]
    expire(eng,job["jobId"])
    assert claim(c,**body).status_code==409
    nextbody={**replay_fields(),"resumeJobId":job["jobId"],"priorWorkReconciled":True}
    b=claim(c,**nextbody).json()
    assert b["job"]["jobId"]==job["jobId"] and b["job"]["epoch"]==2
    assert b["lease"]!=lease
    assert claim(c,**nextbody).json()["lease"]==b["lease"]
    assert claim(c,**body).status_code==409
    assert upload(c,job,lease,1).status_code==409
    assert upload(c,b["job"],b["lease"],1).status_code==200
    assert finish(c,b["job"],b["lease"],outcome="retry").status_code==200
    assert claim(c,**nextbody).status_code==409


def recovery_fields(job):
    return {**replay_fields(),"resumeJobId":job["jobId"],"expectedEpoch":job["epoch"],
            "recoverUnstarted":True,"priorWorkReconciled":True,
            "rendererIdle":True,"outboxResolved":True}


def test_explicit_unstarted_recovery_fences_original_grant(env):
    c,eng,_,_,_=env
    a,old=grant(c)
    body=recovery_fields(a)
    assert claim(c,**{**body,"rendererIdle":False}).status_code==422
    assert claim(c,**{**body,"expectedEpoch":2}).status_code==409
    assert claim(c,T2,**body).status_code==409
    r=claim(c,**body)
    assert r.status_code==200,r.text
    b,new=r.json()["job"],r.json()["lease"]
    assert b["jobId"]==a["jobId"] and b["epoch"]==2 and b["attempts"]==2
    assert new!=old
    assert claim(c,**body).json()["lease"]==new
    assert claim(c,**recovery_fields(b)).status_code==409
    assert upload(c,a,old,1).status_code==409
    assert upload(c,b,new,1).status_code==200


@pytest.mark.parametrize("change",["none","pending","heartbeat","hold","busy","wrong_owner"])
def test_unstarted_partial_grant_recovery_preserves_old_roles(env,change):
    c,eng,remote,_,_=env
    a,old=grant(c)
    assert upload(c,a,old,1).status_code==200
    expire(eng,a["jobId"])
    reply=claim(c,resumeJobId=a["jobId"],priorWorkReconciled=True)
    assert reply.status_code==200,reply.text
    b=reply.json()["job"];lb=reply.json()["lease"]
    assert b["epoch"]==2 and b["completedRoles"]==[1]
    with Session(eng) as db,db.begin():
        row=db.get(Job,b["jobId"]);d=row.payload_json
        if change=="pending":
            wd.set_data(row,intents={**d["intents"],"2":{"busyUntil":0,"imageSha256":"a"*64,"color":"Black"}})
        elif change=="heartbeat":
            wd.set_data(row,lastHeartbeatAt=wd.utc().isoformat(),leaseUseObserved=True)
        elif change=="hold":
            wd.set_data(row,providerHold={"reason":"provider_policy_refusal"})
        elif change=="busy":
            wd.set_data(row,intents={"1":{**d["intents"]["1"],"busyUntil":int(wd.utc().timestamp())+60}})
    body=recovery_fields(b)
    r=claim(c,T2 if change=="wrong_owner" else T1,**body)
    if change!="none":
        assert r.status_code==409,r.text
        return
    assert r.status_code==200,r.text
    d=r.json();new=d["job"];ln=d["lease"]
    assert new["epoch"]==3 and new["attempts"]==3
    assert new["completedRoles"]==[1] and ln!=lb
    assert new["sharedImagePolicy"]==b["sharedImagePolicy"]
    assert upload(c,b,lb,2).status_code==409
    assert claim(c,**body).json()["lease"]==ln
    assert upload(c,new,ln,1).status_code==200
    assert remote.await_count==1

def test_worker_validation_header_does_not_disclose_values_or_unknown_fields(env):
    c,eng,_,_,_=env
    a,lease=grant(c)
    body=pool_release_body(a,lease="never-echo-this-value",rendererIdle=False)
    body["private_untrusted_key"]="private-untrusted-value"
    result=c.post(wd.PREFIX+"/"+a["jobId"]+"/release-reconciled",json=body,headers=auth())
    assert result.status_code==422
    assert result.json()=={"detail":"invalid_image_request"}
    assert result.headers["X-CAM-Invalid-Fields"]=="rendererIdle,request_schema"
    assert "private_untrusted_key" not in str(result.headers)
    assert "never-echo-this-value" not in result.text
    assert read(c,a).json()["status"]=="processing"

@pytest.mark.parametrize("usage",["artwork","heartbeat","upload","legacy","provider_failure"])
def test_unstarted_recovery_rejects_observed_or_unknown_work(env,usage,monkeypatch):
    c,eng,remote,_,_=env
    a,lease=grant(c)
    if usage in ("artwork","provider_failure"):
        if usage=="provider_failure":
            monkeypatch.setattr(candidate_discovery,"load_original",
                                AsyncMock(side_effect=wd.HTTPException(503,"fixture")))
        r=c.get(a["artworkUrl"],headers={**auth(),"X-CAM-Epoch":str(a["epoch"]),
                                        "X-CAM-Image-Lease":lease})
        assert r.status_code==(503 if usage=="provider_failure" else 200)
    elif usage=="heartbeat":
        r=c.post(wd.PREFIX+"/"+a["jobId"]+"/heartbeat",headers=auth(),json={
            "epoch":a["epoch"],"lease":lease,"state":"waiting","progressSeq":0})
        assert r.status_code==200
    elif usage=="upload":
        assert upload(c,a,lease,1).status_code==200
    else:
        with Session(eng) as db,db.begin():
            j=db.get(Job,a["jobId"])
            d=dict(j.payload_json);d.pop("leaseUseObserved")
            j.payload_json=d
    r=claim(c,**recovery_fields(a))
    assert r.status_code==409,r.text
    assert read(c,a).json()["epoch"]==1
    assert read(c,a).json()["unstartedRecoveryEligible"] is False


def test_replay_request_fields_and_stop(env):
    c,_,_,_,write=env
    body=replay_fields()
    assert claim(c,claimRequestId=body["claimRequestId"]).status_code==422
    assert claim(c,claimSecret=body["claimSecret"]).status_code==422
    assert claim(c,**{**body,"claimSecret":"short"}).status_code==422
    assert claim(c,**{**body,"claimRequestId":"not-uuid"}).status_code==422
    assert claim(c,expectedEpoch=1).status_code==422
    a=claim(c,**body).json()
    write(False)
    assert claim(c,**body).status_code==409
    assert upload(c,a["job"],a["lease"],1).status_code==200


def test_replay_after_shared_policy_update_does_not_change_pack(env):
    c,_,_,_,_=env
    body=replay_fields()
    a=claim(c,**body).json()
    assert publish(c,1,{"designSizeMultiplier":1.7},T2).status_code==200
    assert not c.get(wd.PREFIX+"/config",headers=auth()).json()["claimAllowed"]
    b=claim(c,**body).json()
    assert b["replayed"] is True
    assert b["lease"]==a["lease"]
    assert b["job"]["sharedImagePolicy"]==a["job"]["sharedImagePolicy"]
    assert b["job"]["attempts"]==1


def delete_saved_role(eng,job,role,*,exact=True):
    # Simulate the committed user-facing delete operation, not a missing file.
    from app.modules.etsy_spy.model import EtsySpyListingImageDeletion as Deleted
    with Session(eng) as db,db.begin():
        row=db.get(Gallery,(TENANT,job["listingId"],job["packId"],role))
        sha=row.output_sha256
        if exact:
            db.add(Deleted(tenant_id=TENANT,listing_key=job["listingId"],
                           pack_id=job["packId"],slot=role,output_sha256=sha))
        db.delete(row)
    return sha


def test_deleted_slot_does_not_block_other_roles_or_restore_deleted_bytes(env):
    c,eng,remote,_,_=env
    a,lease=grant(c)
    colors=c.get(wd.PREFIX+"/config",headers=auth()).json()["availableColors"]
    base,others=colors[0],colors[1:9]
    def color(role):
        return base if role<=4 else others[role-5] if role<=12 else None
    for role in range(2,9):
        assert upload(c,a,lease,role,color=color(role)).status_code==200
    sha=delete_saved_role(eng,a,7)
    v=read(c,a).json()
    assert v["completedRoles"]==[2,3,4,5,6,8]
    assert v["deletedRoles"]==[7] and v["deletedImageShas"]["7"]==[sha]
    assert v["missingRoles"]==[1,7,9,10,11,12,13]
    assert not v["reconciliationRequired"] and not v["pendingUploads"]
    assert upload(c,a,lease,7,color=color(7)).status_code==409
    assert upload(c,a,lease,9,png(7),color=color(9)).status_code==409
    assert upload(c,a,lease,9,color=color(9)).status_code==200
    expire(eng,a["jobId"])
    resumed=claim(c,resumeJobId=a["jobId"],priorWorkReconciled=True).json()
    b,new=resumed["job"],resumed["lease"]
    assert b["epoch"]==2 and b["completedRoles"]==[2,3,4,5,6,8,9]
    assert b["sharedImagePolicy"]==a["sharedImagePolicy"]
    for role in (1,7,10,11,12,13):
        assert upload(c,b,new,role,png(107) if role==7 else None,color=color(role)).status_code==200
    assert finish(c,b,new).json()["status"]=="completed"
    with Session(eng) as db:
        j=db.get(Job,b["jobId"])
        assert j.payload_json["deletedReceipts"][sha]["receipt"]["role"]==7
        assert j.payload_json["receipts"]["7"]["imageSha256"]==wd.digest(png(107))
    assert remote.await_count==14
    delete_saved_role(eng,b,7)
    assert finish(c,b,new).status_code==409
    assert grant(c)[0]["listingId"]==L2


def test_missing_receipt_without_exact_deletion_fails_closed(env):
    c,eng,_,_,_=env
    a,lease=grant(c)
    assert upload(c,a,lease,2).status_code==200
    delete_saved_role(eng,a,2,exact=False)
    v=read(c,a).json()
    assert v["reconciliationRequired"] and not v["missingRoles"]
    assert upload(c,a,lease,3).status_code==409


def test_explicit_requeue_keeps_current_owner_busy_and_receipts(env):
    c,eng,_,_,_=env
    a,lease=grant(c)
    assert upload(c,a,lease,2).status_code==200
    assert upload(c,a,lease,3).status_code==200
    sha=delete_saved_role(eng,a,3)
    with Session(eng) as db,db.begin():
        j=db.get(Job,a["jobId"])
        j.status="failed";j.lease_expires_at=None;j.completed_at=wd.utc()
        j.last_error_code="image_source_or_slot_changed"
        wd.set_data(j,leaseHash=None,progress="quarantined")
    b,second=grant(c)
    assert b["listingId"]==L2
    with Session(eng) as db,db.begin():
        j=db.get(Job,a["jobId"])
        result=wd.requeue_deleted_pack(db,j,expected_epoch=1,expected_saved=[2],expected_deleted=[(3,sha)])
        assert result["status"]=="retry" and result["completedRoles"]==[2]
        assert result["deletedRoles"]==[3] and result["leaseExpiresAt"] is None
    assert claim(c).json()["job"]["jobId"]==b["jobId"]
    assert finish(c,b,second,outcome="failed").status_code==200
    pending=claim(c).json()
    assert pending["status"]=="resume_required" and pending["job"]["jobId"]==a["jobId"]
    resumed=claim(c,resumeJobId=a["jobId"],priorWorkReconciled=True).json()
    assert resumed["job"]["completedRoles"]==[2] and resumed["job"]["epoch"]==2


def _prepare_operator_cancel_fixture(env, monkeypatch, *, expire_lease=True):
    from app.operations import muse_image_doc_hudson_cancel as repair
    c, eng, remote, _, _ = env
    a, lease = grant(c, T2)
    assert upload(c, a, lease, 2, token=T2).status_code == 200
    if expire_lease:
        expire(eng, a["jobId"])
    with Session(eng) as db:
        j = db.get(Job, a["jobId"])
        monkeypatch.setattr(repair, "JOB", j.id)
        monkeypatch.setattr(repair, "LISTING", j.entity_id)
        monkeypatch.setattr(repair, "OWNER", j.claimed_by)
        monkeypatch.setattr(repair, "EPOCH", j.payload_json["epoch"])
        monkeypatch.setattr(repair, "EXPIRY", wd.aware(j.lease_expires_at))
        monkeypatch.setattr(repair, "ROLES", [2])
    return repair, a, lease


def test_operator_exact_expired_cancel_preserves_receipts_and_unblocks(env, monkeypatch):
    c, eng, remote, _, _ = env
    repair, a, lease = _prepare_operator_cancel_fixture(env, monkeypatch)
    with Session(eng) as db:
        before = repair.repair(db, TENANT)
        assert before["eligible"] and not before["before"]["cancellationRequested"]
        assert db.get(Job, a["jobId"]).status == "processing"
    with Session(eng) as db, db.begin():
        db.info["muse_image_lite_test"] = True
        result = repair.repair(db, TENANT, apply=True)
        assert result["outcome"] == "cancelled"
        assert result["after"]["historyPreserved"]
        assert result["after"]["completedRoles"] == [2]
    with Session(eng) as db:
        assert repair.repair(db, TENANT)["outcome"] == "already_terminal"
        assert len(db.scalars(select(Gallery)).all()) == 1
        assert db.get(Job, a["jobId"]).lease_expires_at is None
        v = db.get(CamMuseJob, (TENANT, L1))
        assert v.status == "claimed" and v.output_receipts == {"sentinel": True}
    assert upload(c, a, lease, 3, token=T2).status_code == 409
    assert grant(c, T2)[0]["listingId"] == L2
    assert remote.await_count == 1


@pytest.mark.parametrize("changed", ["live_lease", "epoch", "roles", "expiry"])
def test_operator_exact_cancel_refuses_changed_evidence(env, monkeypatch, changed):
    c, eng, _, _, _ = env
    repair, a, _ = _prepare_operator_cancel_fixture(
        env, monkeypatch, expire_lease=changed != "live_lease")
    if changed == "epoch":
        monkeypatch.setattr(repair, "EPOCH", 99)
    elif changed == "roles":
        monkeypatch.setattr(repair, "ROLES", [1, 2])
    elif changed == "expiry":
        monkeypatch.setattr(repair, "EXPIRY", repair.EXPIRY - timedelta(seconds=1))
    with pytest.raises(wd.HTTPException), Session(eng) as db, db.begin():
        db.info["muse_image_lite_test"] = True
        repair.repair(db, TENANT, apply=True)
    with Session(eng) as db:
        assert db.get(Job, a["jobId"]).status == "processing"
        assert not db.get(Job, a["jobId"]).cancellation_requested


def abandon_body(job):
    return {"expectedEpoch": job["epoch"],
            "expectedLeaseExpiresAt": job["leaseExpiresAt"],
            "expectedCompletedRoles": job["completedRoles"],
            "expectedPendingUploads": {k: v["imageSha256"] for k, v in job["pendingUploads"].items()},
            "userRequested": True, "priorWorkReconciled": True,
            "rendererIdle": True, "outboxReconciled": True}


def abandon(c, job, body, token=T1):
    return c.post(wd.PREFIX+"/"+job["jobId"]+"/abandon-expired", json=body, headers=auth(token))


def test_abandon_expired_no_new_lease_preserves_pending_and_receipts(env):
    c, eng, remote, _, _ = env
    replay = replay_fields()
    g = claim(c, T2, **replay).json()
    a, lease = g["job"], g["lease"]
    assert c.get(wd.PREFIX+"/config", headers=auth(T2)).json()["leaseRecovery"]["expiredAbandonSupported"]
    assert upload(c, a, lease, 2, token=T2).status_code == 200
    remote.side_effect = wd.HTTPException(503, "fixture")
    assert upload(c, a, lease, 3, token=T2).status_code == 503
    expire(eng, a["jobId"])
    old = read(c, a, T2).json()
    body = abandon_body(old)
    assert abandon(c, a, body, T1).status_code == 404
    assert abandon(c, a, body, T2).json()["detail"] == "image_abandon_upload_busy"
    with Session(eng) as db, db.begin():
        j = db.get(Job, a["jobId"])
        d = dict(j.payload_json)
        d["intents"] = {k: {**v, "busyUntil": 0} for k, v in d["intents"].items()}
        j.payload_json = d
    assert abandon(c, a, {**body, "expectedPendingUploads": {}}, T2).status_code == 409
    r = abandon(c, a, body, T2)
    assert r.status_code == 200, r.text
    result = r.json()
    assert result["status"] == "quarantined" and result["reason"] == "operation_cancelled"
    assert "lease" not in result
    after = result["job"]
    assert after["status"] == "failed" and after["leaseExpiresAt"] is None
    assert after["completedRoles"] == old["completedRoles"] == [2]
    assert after["receipts"] == old["receipts"] and after["pendingUploads"] == old["pendingUploads"]
    assert after["epoch"] == old["epoch"] and after["attempts"] == old["attempts"]
    assert abandon(c, a, body, T2).json() == result
    assert claim(c, T2, **replay).status_code == 409
    assert upload(c, a, lease, 4, token=T2).status_code == 409
    assert grant(c, T2)[0]["listingId"] == L2
    assert remote.await_count == 2


@pytest.mark.parametrize("change", ["active", "epoch", "expiry", "roles", "not_idle", "no_user_intent", "outbox"])
def test_abandon_expired_rejects_stale_or_unreconciled_evidence(env, change):
    c, eng, _, _, _ = env
    a, lease = grant(c)
    if change != "active":
        expire(eng, a["jobId"])
    body = abandon_body(read(c, a).json())
    if change == "epoch":
        body["expectedEpoch"] += 1
    elif change == "expiry":
        body["expectedLeaseExpiresAt"] = "2020-01-01T00:00:00Z"
    elif change == "roles":
        body["expectedCompletedRoles"] = [1]
    elif change == "not_idle":
        body["rendererIdle"] = False
    elif change == "no_user_intent":
        body["userRequested"] = False
    elif change == "outbox":
        body["outboxReconciled"] = False
    assert abandon(c, a, body).status_code in (409, 422)
    with Session(eng) as db:
        j = db.get(Job, a["jobId"])
        assert j.status == "processing" and not j.cancellation_requested
        assert j.payload_json["leaseHash"] == wd.digest(lease)


def test_worker_reuses_exact_accepted_unknown_placement_review(env):
    from app.modules.muse_bridge.native_placement_review import NativeMatch, review_id, POLICY
    c,eng,remote,art,_=env
    url="https://i.etsystatic.com/fixture.jpg"
    with Session(eng) as db,db.begin():
        row=db.scalar(select(Job).where(Job.entity_id==L1,Job.job_type=="etsy_design_extract"))
        a=dict(row.payload_json["design_assets"][0],position="unknown",position_verified=False)
        row.payload_json={**row.payload_json,"source":{"url":url},"design_assets":[a]}
        match=NativeMatch(row.id,a["id"],"unknown")
        job=db.get(CamMuseJob,(TENANT,L1))
        job.artwork_sha256=art
        job.product_image_url=url
        job.output_receipts={"sentinel":True,"visual_qa":{"verdict":"pass","artwork_sha256":art,
            "confidence":0.97,"checks":{k:True for k in ("sourceImageReviewed","designMatchesSource",
            "originalTextPreserved","transparentBackgroundChecked","placementChecked")},
            "placement_review":{"policy":POLICY,"observedPlacement":"front_center",
            "placementReviewId":review_id(match,art,url),"jobId":row.id,"assetId":a["id"]}}}
    with Session(eng) as db:
        assert candidate_discovery.inspect_listing(db,TENANT,L1)["reason"]=="LATEST_MASTER_NOT_VERIFIED_FRONT"
        assert candidate_discovery.inspect_listing(db,TENANT,L1,allow_reviewed_unknown=True)["sourcePlacementEvidence"]=="existing_exact_visual_review"
    a,lease=grant(c)
    assert a["listingId"]==L1
    original=c.get(a["artworkUrl"],headers={**auth(),"X-CAM-Epoch":str(a["epoch"]),
                                           "X-CAM-Image-Lease":lease})
    assert original.status_code==200 and wd.digest(original.content)==art
    assert upload(c,a,lease,1).status_code==200
    with Session(eng) as db,db.begin():
        job=db.get(CamMuseJob,(TENANT,L1))
        assert job.status=="claimed" and job.output_receipts["sentinel"] is True
        job.product_image_url="https://i.etsystatic.com/changed.jpg"
    assert upload(c,a,lease,2).status_code==409
    assert grant(c,T2)[0]["listingId"]==L2


def test_claim_contains_target_palette_and_watchdog_is_advisory(env):
    c,eng,_,_,_=env
    a,lease=grant(c)
    assert a["garmentSku"]==a["garment"]=="C1717"
    assert a["targetGarment"]=="short-sleeve garment-dyed T-shirt"
    assert a["availableColors"]==c.get(wd.PREFIX+"/config",headers=auth()).json()["availableColors"]
    assert a["garmentColor"] is None
    with Session(eng) as db,db.begin():
        j=db.get(Job,a["jobId"])
        wd.set_data(j,lastProgressAt=(wd.utc()-timedelta(seconds=601)).isoformat())
    status=read(c,a).json()
    assert status["progressWatchdog"]["stalled"] is True
    assert status["progressWatchdog"]["automaticRelease"] is False
    assert status["status"]=="processing"
    assert upload(c,a,lease,1,color="Black").status_code==200
    assert read(c,a).json()["garmentColor"]=="Black"
    assert read(c,a).json()["progressWatchdog"]["stalled"] is False


def test_daily_audit_requeues_closed_partial_once_preserving_receipt(env):
    from app.operations.muse_image_daily_audit import audit
    c,eng,remote,_,_=env
    a,lease=grant(c)
    assert upload(c,a,lease,1).status_code==200
    assert finish(c,a,lease,outcome="failed").status_code==200
    with Session(eng) as db,db.begin():
        db.info["muse_image_lite_test"]=True
        report=audit(db,TENANT,apply=True)
        assert [x["listingId"] for x in report["requeued"]]==[L1]
        assert report["requeued"][0]["completedRoles"]==[1]
    b,newlease=grant(c,T2)
    assert b["jobId"]==a["jobId"] and b["epoch"]==2
    assert b["completedRoles"]==[1]
    assert upload(c,b,newlease,1,token=T2).status_code==200
    assert remote.await_count==1
    assert upload(c,b,newlease,2,token=T2).status_code==200
    assert finish(c,b,newlease,token=T2,outcome="failed").status_code==200
    with Session(eng) as db,db.begin():
        db.info["muse_image_lite_test"]=True
        assert audit(db,TENANT,apply=True)["requeued"]==[]


def test_daily_audit_does_not_release_active_or_cancelled_job(env):
    from app.operations.muse_image_daily_audit import audit
    c,eng,_,_,_=env
    a,lease=grant(c)
    assert upload(c,a,lease,1).status_code==200
    with Session(eng) as db,db.begin():
        db.info["muse_image_lite_test"]=True
        assert audit(db,TENANT,apply=True)["requeued"]==[]
        assert db.get(Job,a["jobId"]).status=="processing"
    assert finish(c,a,lease,outcome="failed").status_code==200
    with Session(eng) as db,db.begin():
        db.get(Job,a["jobId"]).cancellation_requested=True
    with Session(eng) as db,db.begin():
        db.info["muse_image_lite_test"]=True
        assert audit(db,TENANT,apply=True)["requeued"]==[]


def legacy_preview(listing,art,*,size=1254,slot=1,pack="sp-"+"a"*40,source_job="sg-"+"b"*40):
    return Gallery(tenant_id=TENANT,listing_key=listing,pack_id=pack,slot=slot,
        garment_code="C1717",placement="front",design_sha256=art,source_sha256="b"*64,
        output_sha256="c"*64,thumbnail_sha256="d"*64,drive_folder_id="fixture_legacy_folder",
        drive_thumbnail_folder_id="fixture_legacy_thumbs",drive_file_id="fixture_legacy_original",
        drive_thumbnail_id="fixture_legacy_thumb",native_width=size,native_height=size,
        source_job_id=source_job)


def test_preview_only_gallery_is_preserved_in_separate_worker_pack(env):
    c,eng,remote,art,_=env
    old_pack="sp-"+"a"*40
    with Session(eng) as db,db.begin():
        db.add(legacy_preview(L1,art))
    with Session(eng) as db:
        assert candidate_discovery.inspect_listing(db,TENANT,L1)["reason"]=="EXISTING_GALLERY_REQUIRES_RECONCILIATION"
        item=candidate_discovery.inspect_worker_listing(db,TENANT,L1)
        assert item["reason"]=="NEW_PACK_AWAITING_SOURCE_PLAN_AND_FENCE"
        assert item["legacyPreviewSnapshot"]["count"]==1
        assert item["missingRoles"]==list(range(1,14))
        page=candidate_discovery.discover(db,TENANT,worker_driven=True)
        assert page["workerDrivenAdmissionView"] and not page["claimAllowed"]
    a,lease=grant(c)
    assert a["listingId"]==L1 and a["packId"]!=old_pack
    assert a["legacyPreviewPreservedCount"]==1 and a["completedRoles"]==[]
    assert a["missingRoles"]==list(range(1,14))
    assert grant(c,T2)[0]["listingId"]==L2
    original=c.get(a["artworkUrl"],headers={**auth(),"X-CAM-Epoch":str(a["epoch"]),
                                           "X-CAM-Image-Lease":lease})
    assert original.status_code==200 and wd.digest(original.content)==art
    assert upload(c,a,lease,1).status_code==200
    assert upload(c,a,lease,1).status_code==200 and remote.await_count==1
    assert read(c,a).json()["completedRoles"]==[1]
    with Session(eng) as db:
        rows=db.scalars(select(Gallery).where(Gallery.listing_key==L1)).all()
        assert len(rows)==2
        old=db.get(Gallery,(TENANT,L1,old_pack,1))
        assert old.output_sha256=="c"*64 and old.native_width==1254
        assert old.source_job_id=="sg-"+"b"*40
        assert lite_api.reservation_blocks_legacy(db,TENANT,L1)


@pytest.mark.parametrize("size,source_job",[(1600,"sg-"+"b"*40),(None,"sg-"+"b"*40),
        (1254,"cam-image-wd-legacy"),(1254,None)])
def test_preview_admission_does_not_accept_unknown_or_current_gallery(env,size,source_job):
    c,eng,remote,art,_=env
    with Session(eng) as db,db.begin():
        db.add(legacy_preview(L1,art,size=size,source_job=source_job))
    assert grant(c)[0]["listingId"]==L2
    with Session(eng) as db:
        assert candidate_discovery.inspect_worker_listing(db,TENANT,L1)["reason"]=="EXISTING_GALLERY_REQUIRES_RECONCILIATION"
    remote.assert_not_called()


def test_preview_snapshot_changed_fails_closed(env):
    c,eng,remote,art,_=env
    with Session(eng) as db,db.begin():
        db.add(legacy_preview(L1,art))
    a,lease=grant(c)
    assert upload(c,a,lease,1).status_code==200
    with Session(eng) as db,db.begin():
        old=db.get(Gallery,(TENANT,L1,"sp-"+"a"*40,1))
        old.output_sha256="e"*64
    assert upload(c,a,lease,2).status_code==409
    assert remote.await_count==1
    assert read(c,a).json()["completedRoles"]==[1]


def test_preview_admission_respects_deletion_history(env):
    c,eng,remote,art,_=env
    with Session(eng) as db,db.begin():
        db.add(legacy_preview(L1,art))
        db.add(Deleted(tenant_id=TENANT,listing_key=L1,pack_id="sp-"+"a"*40,
            slot=2,output_sha256="e"*64,deleted_at=wd.utc()))
    with Session(eng) as db:
        assert candidate_discovery.inspect_worker_listing(db,TENANT,L1)["reason"]=="DELETION_REQUIRES_RECONCILIATION"
    assert grant(c)[0]["listingId"]==L2
    remote.assert_not_called()


def test_empty_deleted_legacy_gallery_receives_new_pack_without_reviving_old_sha(env,monkeypatch):
    monkeypatch.setenv("CAM_MUSE_EMPTY_GALLERY_RECOVERY_ENABLED","true")
    c,eng,remote,art,_=env
    old_pack="sp-"+"a"*40
    old_sha=wd.digest(png(1))
    with Session(eng) as db,db.begin():
        db.add(Deleted(tenant_id=TENANT,listing_key=L1,pack_id=old_pack,
            slot=1,output_sha256=old_sha,deleted_at=wd.utc()))
    with Session(eng) as db:
        item=candidate_discovery.inspect_worker_listing(db,TENANT,L1)
        assert item["historicalDeletionSnapshot"]["count"]==1
        assert item["reason"]=="NEW_PACK_AWAITING_SOURCE_PLAN_AND_FENCE"
        assert candidate_discovery.inspect_listing(db,TENANT,L1)["reason"]=="DELETION_REQUIRES_RECONCILIATION"
        assert L1 in wd.candidate_keys(db,TENANT,"")
    job,lease=grant(c)
    assert job["listingId"]==L1 and job["packId"]!=old_pack
    assert job["missingRoles"]==list(range(1,14))
    assert upload(c,job,lease,1).status_code==409
    remote.assert_not_called()
    assert upload(c,job,lease,1,data=png(101)).status_code==200
    assert read(c,job).json()["completedRoles"]==[1]
    with Session(eng) as db:
        assert db.get(Deleted,(TENANT,L1,old_pack,1,old_sha)) is not None
        row=db.get(Job,job["jobId"])
        assert row.payload_json["historicalDeletionSnapshot"]["count"]==1
        assert lite_api.reservation_blocks_legacy(db,TENANT,L1)
    assert grant(c,T2)[0]["listingId"]==L2


def test_empty_gallery_recovery_rechecks_history_and_has_disable_switch(env,monkeypatch):
    c,eng,remote,art,_=env
    old_pack="sp-"+"a"*40
    with Session(eng) as db,db.begin():
        db.add(Deleted(tenant_id=TENANT,listing_key=L1,pack_id=old_pack,
            slot=1,output_sha256="e"*64,deleted_at=wd.utc()))
    monkeypatch.setenv("CAM_MUSE_EMPTY_GALLERY_RECOVERY_ENABLED","false")
    with Session(eng) as db:
        assert L1 not in wd.candidate_keys(db,TENANT,"")
        assert candidate_discovery.inspect_worker_listing(db,TENANT,L1)["reason"]=="DELETION_REQUIRES_RECONCILIATION"
    monkeypatch.setenv("CAM_MUSE_EMPTY_GALLERY_RECOVERY_ENABLED","true")
    job,lease=grant(c)
    assert job["listingId"]==L1
    with Session(eng) as db,db.begin():
        db.add(Deleted(tenant_id=TENANT,listing_key=L1,pack_id=old_pack,
            slot=2,output_sha256="f"*64,deleted_at=wd.utc()))
    assert upload(c,job,lease,1).status_code==409
    remote.assert_not_called()


def pool_release_body(status,**updates):
    return {"expectedEpoch":status["epoch"],"expectedLeaseExpiresAt":status["leaseExpiresAt"],
            "expectedCompletedRoles":status["completedRoles"],"priorWorkReconciled":True,
            "rendererIdle":True,"outboxResolved":True,**updates}


def test_pool_cooldown_releases_only_reconciled_pack_and_fences_old_owner(env):
    c,eng,remote,_,_=env
    a,lease=grant(c)
    assert upload(c,a,lease,1).status_code==200
    released=finish(c,a,lease,outcome="deferred",providerCooldown=True,
                    retryAfterSeconds=600,outboxResolved=True)
    assert released.status_code==200,released.text
    assert released.json()["workerId"] is None
    cfg=c.get(wd.PREFIX+"/config",headers=auth()).json()
    assert cfg["autonomousPool"]["enabled"] and cfg["workerHealth"]["state"]=="cooldown"
    assert not cfg["claimAllowed"] and claim(c).json()["status"]=="cooldown"
    b,newlease=grant(c,T2)
    assert b["jobId"]==a["jobId"] and b["epoch"]==2
    assert b["completedRoles"]==[1] and b["missingRoles"]==list(range(2,14))
    assert b["sharedImagePolicy"]==a["sharedImagePolicy"]
    assert upload(c,a,lease,2).status_code==404
    assert upload(c,b,newlease,1,token=T2).status_code==200
    assert remote.await_count==1
    assert upload(c,b,newlease,2,token=T2).status_code==200


def test_pool_rapid_release_prefers_peer_and_preserves_verified_roles(env):
    c,eng,remote,_,_=env
    a,lease=grant(c)
    for role in range(1,5):
        assert upload(c,a,lease,role).status_code==200
    assert finish(c,a,lease,outcome="retry",retryAfterSeconds=60).status_code==200
    with Session(eng) as db,db.begin():
        row=db.get(Job,a["jobId"])
        before=dict(row.payload_json["receipts"])
        row.next_attempt_at=wd.utc()-timedelta(seconds=1)
    b,lb=grant(c)
    assert b["jobId"]==a["jobId"] and b["completedRoles"]==list(range(1,5))
    path=wd.PREFIX+"/"+b["jobId"]+"/release-reconciled"
    response=c.post(path,json=pool_release_body(read(c,b).json(),lease=lb),headers=auth())
    assert response.status_code==200,response.text
    assert response.json()["status"]=="retry"
    with Session(eng) as db,db.begin():
        row=db.get(Job,b["jobId"]);d=row.payload_json
        at=wd.parse_stamp(d["poolRapidRelease"]["at"])
        assert row.attempt_count==2 and d["receipts"]==before
        assert wd.aware(row.next_attempt_at)==at+timedelta(seconds=1800)
        owner=wd.ImageIdentity(TENANT,"muse-image-01","muse")
        peer=wd.ImageIdentity(TENANT,"muse-image-02","muse")
        assert not wd.retry_worker_eligible(row,owner,at+timedelta(minutes=31))
        assert wd.retry_worker_eligible(row,peer,at+timedelta(minutes=31))
        assert wd.retry_worker_eligible(row,owner,at+timedelta(minutes=60))
        # Move the actual release evidence to 31 minutes ago: the global
        # floor has passed, the peer preference is still active.
        earlier=(wd.utc()-timedelta(minutes=31)).isoformat()
        wd.set_data(row,poolRapidRelease={**d["poolRapidRelease"],"at":earlier},
                    poolRelease={**d["poolRelease"],"at":earlier})
        row.next_attempt_at=wd.utc()-timedelta(seconds=1)
    fresh,_=grant(c)
    assert fresh["jobId"]!=b["jobId"]
    resumed,newlease=grant(c,T2)
    assert resumed["jobId"]==b["jobId"] and resumed["epoch"]==3
    assert resumed["completedRoles"]==list(range(1,5))
    assert resumed["missingRoles"]==list(range(5,14))
    assert resumed["receipts"]==b["receipts"]
    assert remote.await_count==4
    assert upload(c,b,lb,5,color="White").status_code in (404,409)
    with Session(eng) as db:
        row=db.get(Job,b["jobId"])
        assert wd.retry_worker_eligible(row,owner,wd.utc())


def test_pool_reconciled_release_expired_and_replay(env):
    c,eng,remote,_,_=env
    a,lease=grant(c)
    assert upload(c,a,lease,1).status_code==200
    expire(eng,a["jobId"])
    status=read(c,a).json()
    path=wd.PREFIX+"/"+a["jobId"]+"/release-reconciled"
    body=pool_release_body(status)
    assert c.post(path,json=body,headers=auth(T2)).status_code==404
    assert c.post(path,json={**body,"expectedCompletedRoles":[]},headers=auth()).status_code==409
    assert c.post(path,json={**body,"rendererIdle":False},headers=auth()).status_code==422
    released=c.post(path,json=body,headers=auth())
    assert released.status_code==200,released.text
    assert released.json()["status"]=="retry"
    assert c.post(path,json=body,headers=auth()).json()["replayed"] is True
    with Session(eng) as db,db.begin():
        db.get(Job,a["jobId"]).next_attempt_at=wd.utc()-timedelta(seconds=1)
    b,newlease=grant(c,T2)
    assert b["jobId"]==a["jobId"] and b["completedRoles"]==[1]
    assert c.post(path,json=body,headers=auth()).status_code==404
    assert upload(c,b,newlease,2,token=T2).status_code==200


def test_reconciled_deferred_hold_keeps_receipts_and_unblocks_worker(env):
    c,eng,remote,_,_=env
    a,lease=grant(c)
    assert upload(c,a,lease,1).status_code==200
    deferred=finish(c,a,lease,outcome="deferred",errorCode="worker_retry",outboxResolved=False)
    assert deferred.status_code==200,deferred.text
    state=read(c,a).json()
    assert state["status"]=="retry" and state["leaseExpiresAt"] is None
    path=wd.PREFIX+"/"+a["jobId"]+"/release-reconciled"
    body=pool_release_body(state,holdReason="renderer_integrity_unclassified")
    # Null expiry alone never authorizes release to another worker.
    assert c.post(path,json={**pool_release_body(state),"outboxResolved":False},headers=auth()).status_code==422
    assert c.post(path,json=body,headers=auth(T2)).status_code==404
    assert c.post(path,json={**body,"expectedEpoch":99},headers=auth()).status_code==409
    assert c.post(path,json={**body,"expectedCompletedRoles":[]},headers=auth()).status_code==409
    assert c.post(path,json={**body,"outboxResolved":False},headers=auth()).status_code==422
    held=c.post(path,json=body,headers=auth())
    assert held.status_code==200,held.text
    job=held.json()["job"]
    assert job["status"]=="failed" and job["progress"]=="provider_hold"
    assert job["completedRoles"]==[1] and job["attempts"]==1
    assert job["providerHold"]["reason"]=="renderer_integrity_unclassified"
    assert c.post(path,json=body,headers=auth()).json()["replayed"] is True
    b,newlease=grant(c)
    assert b["listingId"]!=a["listingId"]
    assert remote.await_count==1

@pytest.mark.parametrize("outcome",["deferred","retry","failed"])
def test_explicit_refusal_not_retried_or_transferred(env,outcome):
    from app.modules.image_orchestrator.autonomous_pool import sweep
    c,eng,remote,_,_=env
    a,lease=grant(c)
    assert upload(c,a,lease,1).status_code==200
    denied=finish(c,a,lease,outcome=outcome,errorCode="provider_policy_refusal",outboxResolved=False)
    assert denied.status_code==409
    result=finish(c,a,lease,outcome=outcome,errorCode="provider_policy_refusal")
    assert result.status_code==200,result.text
    job=result.json()
    assert job["status"]=="failed" and job["completedRoles"]==[1]
    assert job["progress"]=="provider_hold" and job["attempts"]==1
    with Session(eng) as db,db.begin():
        db.info["muse_image_lite_test"]=True
        row=db.get(Job,a["jobId"])
        row.completed_at=wd.utc()-timedelta(minutes=20)
        db.flush()
        assert sweep(db,TENANT)["requeued"]==[]
        assert row.payload_json.get("poolClosedReconciled") is None
    b,_=grant(c,T2)
    assert b["listingId"]!=a["listingId"]
    assert remote.await_count==1

def test_refusal_with_actual_account_cooldown_does_not_transfer(env):
    c,eng,remote,_,_=env
    a,lease=grant(c)
    assert upload(c,a,lease,1).status_code==200
    held=finish(c,a,lease,outcome="deferred",errorCode="integrity_check_failed",
                providerCooldown=True,retryAfterSeconds=600)
    assert held.status_code==200,held.text
    assert held.json()["status"]=="failed"
    assert claim(c).json()["status"]=="cooldown"
    b,_=grant(c,T2)
    assert b["listingId"]!=a["listingId"]
    assert remote.await_count==1

def test_pool_release_live_requires_lease_and_no_pending_upload(env):
    c,eng,remote,_,_=env
    a,lease=grant(c)
    path=wd.PREFIX+"/"+a["jobId"]+"/release-reconciled"
    assert c.post(path,json=pool_release_body(read(c,a).json()),headers=auth()).status_code==409
    remote.side_effect=wd.HTTPException(503,"fixture")
    assert upload(c,a,lease,1).status_code==503
    body=pool_release_body(read(c,a).json(),lease=lease)
    assert c.post(path,json=body,headers=auth()).status_code==409
    assert read(c,a).json()["status"]=="processing"


def test_pool_heartbeat_stall_does_not_extend_but_new_progress_does(env):
    c,eng,_,_,_=env
    a,lease=grant(c)
    with Session(eng) as db,db.begin():
        j=db.get(Job,a["jobId"])
        wd.set_data(j,lastProgressAt=(wd.utc()-timedelta(seconds=1801)).isoformat())
    before=read(c,a).json()["leaseExpiresAt"]
    body={"epoch":a["epoch"],"lease":lease,"state":"rendering","progressSeq":0}
    path=wd.PREFIX+"/"+a["jobId"]+"/heartbeat"
    stale=c.post(path,headers=auth(),json=body).json()
    assert stale["recoveryRequired"] and not stale["leaseRenewed"]
    assert stale["leaseExpiresAt"]==before
    fresh=c.post(path,headers=auth(),json={**body,"progressSeq":1}).json()
    assert fresh["leaseRenewed"] and not fresh["recoveryRequired"]


def test_pool_sweep_only_unused_expired_or_reconciled_terminal(env):
    from app.modules.image_orchestrator.autonomous_pool import sweep
    c,eng,_,_,_=env
    a,la=grant(c)
    b,lb=grant(c,T2)
    assert c.post(wd.PREFIX+"/"+b["jobId"]+"/heartbeat",headers=auth(T2),json={
        "epoch":b["epoch"],"lease":lb,"state":"rendering","progressSeq":0}).status_code==200
    expire(eng,a["jobId"]);expire(eng,b["jobId"])
    with Session(eng) as db,db.begin():
        db.info["muse_image_lite_test"]=True
        result=sweep(db,TENANT)
        assert [x["jobId"] for x in result["requeued"]]==[a["jobId"]]
        assert db.get(Job,b["jobId"]).status=="processing"
    x,lx=grant(c)
    assert x["jobId"]==a["jobId"] and x["epoch"]==2
    assert finish(c,x,lx,outcome="failed",outboxResolved=True).status_code==200
    with Session(eng) as db,db.begin():
        db.info["muse_image_lite_test"]=True
        db.get(Job,x["jobId"]).completed_at=wd.utc()-timedelta(minutes=6)
        db.flush()
        # One automated recovery per pack, not a hot loop.
        assert sweep(db,TENANT)["requeued"]==[]


def test_pool_closed_safe_zero_role_recovers_once(env):
    from app.modules.image_orchestrator.autonomous_pool import sweep
    c,eng,_,_,_=env
    a,la=grant(c)
    assert finish(c,a,la,outcome="failed",outboxResolved=True).status_code==200
    with Session(eng) as db,db.begin():
        db.info["muse_image_lite_test"]=True
        db.get(Job,a["jobId"]).completed_at=wd.utc()-timedelta(minutes=6)
        db.flush()
        assert [x["jobId"] for x in sweep(db,TENANT)["requeued"]]==[a["jobId"]]
    b,lb=grant(c,T2)
    assert b["jobId"]==a["jobId"] and b["epoch"]==2


def test_pool_failure_circuit_is_worker_scoped(env):
    c,eng,_,_,_=env
    for _ in range(2):
        a,lease=grant(c)
        assert finish(c,a,lease,outcome="failed",outboxResolved=True).status_code==200
    cfg=c.get(wd.PREFIX+"/config",headers=auth()).json()
    assert cfg["workerHealth"]["state"]=="recovering" and not cfg["claimAllowed"]
    assert claim(c).json()["reason"]=="recovering"
    assert grant(c,T2)[0]["listingId"]==L3
    with Session(eng) as db,db.begin():
        for j in db.scalars(wd.jobs(TENANT).where(Job.status=="failed")):
            wd.health_event(j,"muse-image-01","zero_output_failure",wd.utc()-timedelta(minutes=11))
    cfg=c.get(wd.PREFIX+"/config",headers=auth()).json()
    assert cfg["workerHealth"]["state"]=="ready"
    assert cfg["workerHealth"]["circuitPhase"]=="probe" and cfg["claimAllowed"]
    work=c.get(wd.PREFIX,headers=auth()).json()
    assert work["workerHealth"]==cfg["workerHealth"]
    assert work["queueDiscovery"]["directClaimProbeAllowed"] is True
    with Session(eng) as db:
        from app.modules.image_orchestrator.identity import ImageIdentity
        assert wd.worker_health(db,ImageIdentity(TENANT,"muse-image-01","muse"))["state"]=="probe"


def test_queue_discovery_distinguishes_idle_owned_and_manual_pause(env,monkeypatch):
    c,eng,_,_,_=env
    idle=c.get(wd.PREFIX,headers=auth()).json()
    assert idle["items"]==[] and idle["workerId"]=="muse-image-01"
    assert idle["queueDiscovery"]=={"itemsScope":"owned_reservations_only",
        "ownedCount":0,"reconciliationCount":0,"freshClaimWhenItemsEmpty":True,
        "localJournalMustBeSettled":True,"directClaimProbeAllowed":True,
        "gatewayReconciliationRequired":False,"claimNextPath":wd.PREFIX+"/claim-next"}
    job,lease=grant(c)
    owned=c.get(wd.PREFIX,headers=auth()).json()
    assert owned["queueDiscovery"]["ownedCount"]==1
    assert owned["queueDiscovery"]["directClaimProbeAllowed"] is False
    monkeypatch.setattr(wd,"manual_worker_allowed",lambda t,w:False)
    for url in (wd.PREFIX+"/config",wd.PREFIX):
        paused=c.get(url,headers=auth(T2)).json()
        assert paused["claimAllowed"] is False
        assert paused["claimBlockedReason"]=="image_worker_manually_paused"
    assert claim(c,T2).json()["reason"]=="image_worker_manually_paused"
    assert c.get(wd.PREFIX,headers=auth(T2)).json()["queueDiscovery"]["directClaimProbeAllowed"] is False
    # Existing lease operations are not accidentally disabled by the new
    # diagnostics or by a manual fresh-admission pause.
    assert upload(c,job,lease,1).status_code==200


def _recovered_unused_grant(env):
    from app.modules.image_orchestrator.autonomous_pool import sweep
    c,eng,_,_,_=env
    a,la=grant(c)
    assert finish(c,a,la,outcome="failed",outboxResolved=True).status_code==200
    with Session(eng) as db,db.begin():
        db.info["muse_image_lite_test"]=True
        db.get(Job,a["jobId"]).completed_at=wd.utc()-timedelta(minutes=6)
        db.flush()
        assert [x["jobId"] for x in sweep(db,TENANT)["requeued"]]==[a["jobId"]]
    b,lb=grant(c)
    assert b["jobId"]==a["jobId"] and b["epoch"]==2
    expire(eng,b["jobId"])
    return b,lb


def test_pool_unused_later_grant_releases_and_prior_owner_advances(env):
    from app.modules.image_orchestrator.autonomous_pool import sweep
    c,eng,_,_,_=env
    b,lb=_recovered_unused_grant(env)
    with Session(eng) as db,db.begin():
        db.info["muse_image_lite_test"]=True
        report=sweep(db,TENANT)
        assert [x["reason"] for x in report["requeued"]]==["unused_recovered_grant_expired"]
        j=db.get(Job,b["jobId"])
        assert j.payload_json["poolAutoRecovery"]["epoch"]==1
        assert j.payload_json["poolUnusedRecovery"]["epoch"]==2
        assert j.status=="retry" and j.claimed_by is None
        assert j.attempt_count==2
        assert sweep(db,TENANT)["requeued"]==[]
    new,ln=grant(c)
    assert new["listingId"]==L2
    other,lo=grant(c,T2)
    assert other["jobId"]==b["jobId"] and other["epoch"]==3
    assert other["completedRoles"]==[]
    assert upload(c,b,lb,1).status_code==404


@pytest.mark.parametrize("change",["used","heartbeat","no_closure","wrong_epoch","hold","pending"])
def test_pool_later_grant_fails_closed_on_uncertain_evidence(env,change):
    from app.modules.image_orchestrator.autonomous_pool import sweep
    c,eng,_,_,_=env
    b,lb=_recovered_unused_grant(env)
    with Session(eng) as db,db.begin():
        db.info["muse_image_lite_test"]=True
        j=db.get(Job,b["jobId"]);d=j.payload_json
        if change=="used":wd.set_data(j,leaseUseObserved=True)
        elif change=="heartbeat":wd.set_data(j,lastHeartbeatAt=wd.utc().isoformat())
        elif change=="no_closure":wd.set_data(j,poolClosedReconciled=None)
        elif change=="wrong_epoch":wd.set_data(j,poolClosedReconciled={**d["poolClosedReconciled"],"epoch":99})
        elif change=="hold":wd.set_data(j,providerHold={"reason":"provider_policy_refusal"})
        elif change=="pending":wd.set_data(j,intents={"1":{"busyUntil":0}})
        db.flush()
        assert sweep(db,TENANT)["requeued"]==[]
        assert j.status=="processing" and j.claimed_by=="muse-image-01"


def test_advisory_image_upload_preserves_actual_qa_and_integrity(env):
    c,eng,remote,_,_=env
    a,lease=grant(c)
    data=png(1)
    h=headers(a,lease,data)
    h["X-CAM-Image-QA"]="warn"
    url=wd.PREFIX+"/"+a["jobId"]+"/images/1"
    assert c.put(url,content=data,headers={**h,"X-CAM-Image-Sha256":"f"*64}).status_code in (409,422)
    result=c.put(url,content=data,headers=h)
    assert result.status_code==200,result.text
    assert result.json()["workerQa"]=="warn"
    assert result.json()["storageVerified"]
    assert not result.json()["independentCamVisualQa"]
    assert read(c,a).json()["completedRoles"]==[1]
    assert c.put(url,content=data,headers={**h,"X-CAM-Image-QA":"invalid"}).status_code==422


def test_advisory_reconciled_ordinary_defer_handoff(env):
    c,eng,_,_,_=env
    a,lease=grant(c)
    assert upload(c,a,lease,1).status_code==200
    result=finish(c,a,lease,outcome="deferred",outboxResolved=True,retryAfterSeconds=60)
    assert result.status_code==200
    assert result.json()["workerId"] is None
    with Session(eng) as db,db.begin():
        j=db.get(Job,a["jobId"])
        assert j.status=="retry" and wd.aware(j.next_attempt_at)>wd.utc()
        j.next_attempt_at=wd.utc()-timedelta(seconds=1)
    b,lb=grant(c,T2)
    assert b["jobId"]==a["jobId"] and b["completedRoles"]==[1]


def test_advisory_legacy_defer_released_only_by_reconciled_owner(env):
    c,eng,_,_,_=env
    a,lease=grant(c)
    assert upload(c,a,lease,1).status_code==200
    assert finish(c,a,lease,outcome="deferred",outboxResolved=False).status_code==200
    state=read(c,a).json()
    assert state["workerId"]=="muse-image-01"
    path=wd.PREFIX+"/"+a["jobId"]+"/release-reconciled"
    body=pool_release_body(state)
    assert c.post(path,json=body,headers=auth(T2)).status_code==404
    assert c.post(path,json={**body,"rendererIdle":False},headers=auth()).status_code==422
    result=c.post(path,json=body,headers=auth())
    assert result.status_code==200,result.text
    assert result.json()["job"]["workerId"] is None
    assert result.json()["job"]["completedRoles"]==[1]


@pytest.mark.parametrize("outbox_resolved", [True,False])
def test_pool_terminal_deferred_never_grants_extra_attempt(env,outbox_resolved):
    from app.modules.image_orchestrator.autonomous_pool import sweep
    c,eng,_,_,_=env
    a,lease=grant(c)
    assert upload(c,a,lease,1).status_code==200
    with Session(eng) as db,db.begin():
        row=db.get(Job,a["jobId"])
        row.attempt_count=wd.MAX_CLAIMS-1
        wd.set_data(row,epoch=wd.MAX_CLAIMS-1)
        row.lease_expires_at=wd.utc()-timedelta(seconds=61)
    resumed=claim(c,resumeJobId=a["jobId"],priorWorkReconciled=True)
    assert resumed.status_code==200,resumed.text
    b=resumed.json()["job"];lb=resumed.json()["lease"]
    assert b["epoch"]==wd.MAX_CLAIMS and b["completedRoles"]==[1]
    result=finish(c,b,lb,outcome="deferred",outboxResolved=outbox_resolved,retryAfterSeconds=60)
    assert result.status_code==200,result.text
    with Session(eng) as db,db.begin():
        db.info["muse_image_lite_test"]=True
        row=db.get(Job,b["jobId"])
        assert row.attempt_count==wd.MAX_CLAIMS and row.lease_expires_at is None
        if outbox_resolved:
            assert row.status=="failed" and row.last_error_code=="image_job_attempt_limit"
            assert row.payload_json["poolClosedReconciled"]["completedRoles"]==[1]
        else:
            assert row.status=="retry"
            row.next_attempt_at=wd.utc()-timedelta(seconds=1)
            db.flush()
            report=sweep(db,TENANT)
            assert report["requeued"]==[]
            assert report["parked"][0]["reason"]=="exhausted_closed_unused_partial_grant_isolated"
            assert row.status=="failed"
            mark=row.payload_json["poolStaleReservation"]
            assert mark["completedRoles"]==[1] and mark["leaseExpiresAt"] is None
            assert mark["outboxResolvedByWorker"] is False
        assert sweep(db,TENANT)["parked"]==[]
    state=read(c,b).json()
    assert state["completedRoles"]==[1]
    assert state["attempts"]==wd.MAX_CLAIMS
    assert upload(c,b,lb,2).status_code==409
    fresh,_=grant(c)
    assert fresh["jobId"]!=b["jobId"]


def test_pool_terminal_unused_chain_does_not_strand_last_attempt(env):
    from app.modules.image_orchestrator.autonomous_pool import sweep
    c,eng,_,_,_=env
    b,lb=_recovered_unused_grant(env)
    with Session(eng) as db,db.begin():
        db.info["muse_image_lite_test"]=True
        j=db.get(Job,b["jobId"])
        # Reproduce a final unused epoch after a reconciled failed epoch
        # and an already-fenced unused grant, as seen in production.
        at=wd.utc()-timedelta(hours=3)
        wd.set_data(j,epoch=wd.MAX_CLAIMS,
            poolClosedReconciled={"at":at.isoformat(),"epoch":wd.MAX_CLAIMS-2,
                "workerId":"muse-image-01","completedRoles":[]},
            poolAutoRecovery={"at":(at+timedelta(minutes=6)).isoformat(),
                "epoch":wd.MAX_CLAIMS-2,"previousWorker":"muse-image-01",
                "completedRoles":[],"reason":"worker_reconciled_failure"},
            poolUnusedRecovery={"at":(at+timedelta(minutes=40)).isoformat(),
                "epoch":wd.MAX_CLAIMS-1,"previousWorker":"muse-image-01",
                "completedRoles":[],"reason":"unused_recovered_grant_expired"})
        j.attempt_count=wd.MAX_CLAIMS
        j.claimed_at=wd.utc()-timedelta(hours=2)
        j.lease_expires_at=wd.utc()-timedelta(hours=1)
        db.flush()
        report=sweep(db,TENANT)
        assert len(report["requeued"])==1
        assert report["requeued"][0]["status"]=="failed"
        assert j.last_error_code=="image_job_attempt_limit"
        assert j.lease_expires_at is None and j.attempt_count==wd.MAX_CLAIMS
        assert j.payload_json["poolUnusedRecovery"]["epoch"]==wd.MAX_CLAIMS
    fresh,_=grant(c)
    assert fresh["listingId"]!=b["listingId"]


def test_pool_old_used_grant_isolated_without_transferring_partial_pack(env):
    from app.modules.image_orchestrator.autonomous_pool import sweep
    c,eng,remote,_,_=env
    a,la=grant(c)
    assert upload(c,a,la,1).status_code==200
    with Session(eng) as db,db.begin():
        j=db.get(Job,a["jobId"])
        expired=wd.utc()-timedelta(minutes=31)
        j.lease_expires_at=expired
        wd.set_data(j,lastHeartbeatAt=(expired-timedelta(minutes=30)).isoformat())
        db.info["muse_image_lite_test"]=True
        db.flush()
        report=sweep(db,TENANT)
        assert report["requeued"]==[] and len(report["parked"])==1
        assert j.status=="failed" and j.claimed_by=="muse-image-01"
        assert j.last_error_code=="image_reconciliation_required"
        assert sweep(db,TENANT)["parked"]==[]
    isolated=read(c,a).json()
    assert isolated["completedRoles"]==[1]
    assert isolated["localReconciliationRequired"]
    work=c.get(wd.PREFIX,headers=auth()).json()
    assert work["reconciliationItems"][0]["jobId"]==a["jobId"]
    assert work["queueDiscovery"]["reconciliationCount"]==1
    assert work["queueDiscovery"]["directClaimProbeAllowed"] is True
    assert work["queueDiscovery"]["localJournalMustBeSettled"] is True
    assert upload(c,a,la,2).status_code==409
    assert read(c,a,T2).status_code==404
    # Other ready work is not blocked by the isolated reservation.
    b,lb=grant(c,T2)
    assert b["listingId"]!=a["listingId"]
    path=wd.PREFIX+"/"+a["jobId"]+"/release-reconciled"
    body=pool_release_body(isolated)
    assert c.post(path,json=body,headers=auth(T2)).status_code==404
    assert c.post(path,json={**body,"outboxResolved":False},headers=auth()).status_code==422
    release=c.post(path,json=body,headers=auth())
    assert release.status_code==200,release.text
    assert release.json()["job"]["completedRoles"]==[1]
    assert not release.json()["job"]["localReconciliationRequired"]
    with Session(eng) as db,db.begin():
        db.get(Job,a["jobId"]).next_attempt_at=wd.utc()-timedelta(seconds=1)
    recovered,lr=grant(c)
    assert recovered["jobId"]==a["jobId"]
    assert recovered["completedRoles"]==[1]
    assert upload(c,recovered,lr,2).status_code==200
    assert remote.await_count==2


@pytest.mark.parametrize("change",["pending","busy","refusal","cooldown","recent"])
def test_pool_old_used_grant_stays_owned_if_upload_or_hold_uncertain(env,change):
    from app.modules.image_orchestrator.autonomous_pool import sweep
    c,eng,_,_,_=env
    a,la=grant(c)
    assert upload(c,a,la,1).status_code==200
    with Session(eng) as db,db.begin():
        db.info["muse_image_lite_test"]=True
        j=db.get(Job,a["jobId"])
        expired=wd.utc()-timedelta(minutes=31)
        j.lease_expires_at=expired
        wd.set_data(j,lastHeartbeatAt=(expired-timedelta(minutes=30)).isoformat())
        d=j.payload_json
        if change=="pending":
            wd.set_data(j,intents={**d["intents"],"2":{"busyUntil":0,"imageSha256":"a"*64}})
        elif change=="busy":
            wd.set_data(j,intents={"1":{**d["intents"]["1"],"busyUntil":int(wd.utc().timestamp())+60}})
        elif change=="refusal":
            wd.set_data(j,providerHold={"reason":"provider_policy_refusal"})
        elif change=="cooldown":
            wd.set_data(j,providerCooldown=True)
        elif change=="recent":
            j.lease_expires_at=wd.utc()-timedelta(seconds=30)
        db.flush()
        assert sweep(db,TENANT)["parked"]==[]
        assert j.status=="processing"


@pytest.mark.parametrize("change", ["none","pending","busy","hold","heartbeat","progress","recent"])
def test_pool_unused_partial_resume_expiry_preserves_receipts(env,change):
    from app.modules.image_orchestrator.autonomous_pool import sweep
    c,eng,remote,_,_=env
    a,old_lease=grant(c)
    assert upload(c,a,old_lease,1).status_code==200
    with Session(eng) as db,db.begin():
        row=db.get(Job,a["jobId"])
        row.lease_expires_at=wd.utc()-timedelta(seconds=61)
    resumed=claim(c,resumeJobId=a["jobId"],priorWorkReconciled=True)
    assert resumed.status_code==200,resumed.text
    b=resumed.json()["job"];lease=resumed.json()["lease"]
    assert b["epoch"]==2 and b["completedRoles"]==[1]
    with Session(eng) as db,db.begin():
        db.info["muse_image_lite_test"]=True
        row=db.get(Job,b["jobId"]);d=row.payload_json
        row.lease_expires_at=wd.utc()-timedelta(seconds=61)
        assert d["leaseUseObserved"] is False
        if change=="pending":
            wd.set_data(row,intents={**d["intents"],"2":{"busyUntil":0,"imageSha256":"a"*64}})
        elif change=="busy":
            wd.set_data(row,intents={"1":{**d["intents"]["1"],"busyUntil":int(wd.utc().timestamp())+60}})
        elif change=="hold":
            wd.set_data(row,providerHold={"reason":"provider_policy_refusal"})
        elif change=="heartbeat":
            wd.set_data(row,lastHeartbeatAt=wd.utc().isoformat())
        elif change=="progress":
            wd.set_data(row,progressSeq=1)
        elif change=="recent":
            row.lease_expires_at=wd.utc()-timedelta(seconds=30)
        db.flush()
        report=sweep(db,TENANT)
        assert report["requeued"]==[]
        if change!="none":
            assert report["parked"]==[] and row.status=="processing"
            return
        assert report["parked"][0]["reason"]=="expired_unused_partial_grant_isolated"
        assert row.claimed_by=="muse-image-01" and row.attempt_count==2
        assert row.status=="failed" and row.lease_expires_at is None
        assert row.payload_json["poolStaleReservation"]["rendererIdleVerified"] is False
        assert sweep(db,TENANT)["parked"]==[]
    state=read(c,b).json()
    assert state["completedRoles"]==[1] and state["localReconciliationRequired"]
    assert upload(c,b,lease,2).status_code==409
    assert claim(c,T2,resumeJobId=b["jobId"],priorWorkReconciled=True).status_code==409
    recovered=claim(c,resumeJobId=b["jobId"],priorWorkReconciled=True)
    assert recovered.status_code==200,recovered.text
    assert recovered.json()["job"]["completedRoles"]==[1]
    assert recovered.json()["job"]["epoch"]==3
    assert remote.await_count==1


def test_pool_isolated_pack_can_resume_in_one_reconciled_claim(env):
    from app.modules.image_orchestrator.autonomous_pool import sweep
    c,eng,remote,_,_=env
    a,la=grant(c)
    assert upload(c,a,la,1).status_code==200
    with Session(eng) as db,db.begin():
        db.info["muse_image_lite_test"]=True
        j=db.get(Job,a["jobId"])
        expired=wd.utc()-timedelta(seconds=61)
        j.lease_expires_at=expired
        wd.set_data(j,lastHeartbeatAt=(expired-timedelta(minutes=30)).isoformat())
        db.flush()
        assert len(sweep(db,TENANT)["parked"])==1
    assert claim(c,resumeJobId=a["jobId"]).status_code==409
    assert claim(c,T2,resumeJobId=a["jobId"],priorWorkReconciled=True).status_code==409
    r=claim(c,resumeJobId=a["jobId"],priorWorkReconciled=True)
    assert r.status_code==200,r.text
    b=r.json()["job"]
    assert b["jobId"]==a["jobId"] and b["epoch"]==a["epoch"]+1
    assert b["completedRoles"]==[1] and not b["localReconciliationRequired"]
    assert upload(c,b,r.json()["lease"],2).status_code==200
    assert remote.await_count==2


def _interrupted_upload_fixture(env, *, legacy=False):
    from app.modules.image_orchestrator import interrupted_upload as recovery
    from app.modules.etsy_spy.imagegen_drive import _listing_output_thumbnail
    c, eng, remote, _, _ = env
    job, lease = grant(c)
    assert upload(c, job, lease, 1).status_code == 200
    data = png(2)
    remote.side_effect = wd.HTTPException(503, "fixture")
    assert upload(c, job, lease, 2, data).status_code == 503
    with Session(eng) as db, db.begin():
        row = db.get(Job, job["jobId"])
        row.lease_expires_at = wd.utc() - timedelta(minutes=31)
        wd.set_data(row, lastHeartbeatAt=(row.lease_expires_at - timedelta(minutes=30)).isoformat())
        intents = dict(row.payload_json["intents"])
        intent = {**intents["2"], "busyUntil": 0}
        if legacy:
            intent = {k: intent[k] for k in ("imageSha256", "color", "operationId", "busyUntil")}
        intents["2"] = intent
        wd.set_data(row, intents=intents)
        db.flush()
        snap = recovery.snapshot(db, row)
        assert snap is not None
    thumb, (width, height) = _listing_output_thumbnail(data)
    proof = {"png": data, "drive_file_id": "fixture_original_02",
        "drive_thumbnail_id": "fixture_thumbnail_02", "drive_folder_id": snap.folder,
        "drive_thumbnail_folder_id": snap.thumb_folder,
        "thumbnail_sha256": wd.digest(thumb), "native_width": width, "native_height": height}
    return job, lease, snap, proof


@pytest.mark.parametrize("legacy", [False, True])
def test_interrupted_upload_verified_readback_preserves_receipts_and_owner(env, legacy):
    from app.modules.image_orchestrator import interrupted_upload as recovery
    from app.modules.image_orchestrator.autonomous_pool import sweep
    c, eng, remote, _, _ = env
    job, lease, snap, proof = _interrupted_upload_fixture(env, legacy=legacy)
    with Session(eng) as db, db.begin():
        db.info["muse_image_lite_test"] = True
        assert recovery.apply_readback(db, TENANT, snap, proof)
        row = db.get(Job, job["jobId"])
        assert row.claimed_by == "muse-image-01"
        assert row.attempt_count == 1
        assert wd.aware(row.lease_expires_at) == snap.expiry
        receipt = wd.receipts(db, row)["2"]
        assert receipt["workerQa"] == (None if legacy else "pass")
        assert receipt["independentCamVisualQa"] is False
        assert receipt["recoveryEvidence"]["noNewRender"] is True
        assert not recovery.apply_readback(db, TENANT, snap, proof)
        report = sweep(db, TENANT)
        assert len(report["parked"]) == 1
    state = read(c, job).json()
    assert state["completedRoles"] == [1, 2]
    assert state["pendingUploads"] == {}
    assert state["localReconciliationRequired"]
    assert upload(c, job, lease, 3).status_code == 409
    assert claim(c, T2, resumeJobId=job["jobId"], priorWorkReconciled=True).status_code == 409
    resumed = claim(c, resumeJobId=job["jobId"], priorWorkReconciled=True)
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["job"]["completedRoles"] == [1, 2]
    assert resumed.json()["job"]["epoch"] == job["epoch"] + 1
    assert remote.await_count == 2


@pytest.mark.parametrize("change", ["missing", "thumb", "folder", "epoch", "busy",
    "provider_hold", "source", "lease", "other_intent", "cancel", "tenant"])
def test_interrupted_upload_readback_rejects_uncertain_or_changed_evidence(env, change):
    from app.modules.image_orchestrator import interrupted_upload as recovery
    _, eng, _, _, _ = env
    job, _, snap, proof = _interrupted_upload_fixture(env)
    with Session(eng) as db, db.begin():
        db.info["muse_image_lite_test"] = True
        row = db.get(Job, job["jobId"])
        tenant = TENANT
        if change == "missing":
            proof = None
        elif change == "thumb":
            proof["thumbnail_sha256"] = "a" * 64
        elif change == "folder":
            proof["drive_folder_id"] = "wrong_fixture_folder"
        elif change == "epoch":
            wd.set_data(row, epoch=snap.epoch + 1)
        elif change == "busy":
            intents = dict(row.payload_json["intents"])
            intents["2"] = {**intents["2"], "busyUntil": int(wd.utc().timestamp()) + 600}
            wd.set_data(row, intents=intents)
        elif change == "provider_hold":
            wd.set_data(row, providerHold={"reason": "provider_policy_refusal"})
        elif change == "source":
            wd.set_data(row, artworkSha256="a"*64)
        elif change == "lease":
            row.lease_expires_at = wd.utc() + timedelta(minutes=30)
        elif change == "other_intent":
            wd.set_data(row, intents={**row.payload_json["intents"], "3": dict(snap.intent)})
        elif change == "cancel":
            row.cancellation_requested = True
        elif change == "tenant":
            tenant = "another-fixture"
        db.flush()
        try:
            assert recovery.apply_readback(db, tenant, snap, proof) is False
        except wd.HTTPException:
            pass
        assert set(row.payload_json["receipts"]) == {"1"}
        assert row.attempt_count == 1
        assert row.claimed_by == "muse-image-01"


def test_interrupted_upload_live_stall_readback_never_renews_or_transfers(env):
    from app.modules.image_orchestrator import interrupted_upload as recovery
    c, eng, _, _, _ = env
    job, lease, _, proof = _interrupted_upload_fixture(env)
    with Session(eng) as db, db.begin():
        db.info["muse_image_lite_test"] = True
        row = db.get(Job, job["jobId"])
        row.lease_expires_at = wd.utc() + timedelta(minutes=20)
        wd.set_data(row, lastProgressAt=(wd.utc()-timedelta(minutes=11)).isoformat())
        db.flush()
        snap = recovery.snapshot(db, row)
        assert snap is not None
        assert recovery.apply_readback(db, TENANT, snap, proof)
        assert row.status == "processing"
        assert row.claimed_by == "muse-image-01"
        assert wd.aware(row.lease_expires_at) == snap.expiry
    state = read(c, job).json()
    assert state["completedRoles"] == [1, 2]
    assert state["pendingUploads"] == {}
    # The original owner can retry its exact output and receive the existing receipt.
    assert upload(c, job, lease, 2, png(2)).status_code == 200


def test_interrupted_upload_stale_pending_fence_does_not_renew_forever(env):
    c, eng, _, _, _ = env
    job, lease, snap, _ = _interrupted_upload_fixture(env)
    with Session(eng) as db, db.begin():
        row = db.get(Job, job["jobId"])
        row.lease_expires_at = wd.utc() + timedelta(minutes=20)
        wd.set_data(row, lastProgressAt=(wd.utc()-timedelta(minutes=31)).isoformat())
    before = read(c, job).json()["leaseExpiresAt"]
    body = {"epoch": job["epoch"], "lease": lease, "state": "recovering", "progressSeq": 0}
    path = wd.PREFIX+"/"+job["jobId"]+"/heartbeat"
    stale = c.post(path, headers=auth(), json=body).json()
    assert stale["recoveryRequired"] and not stale["leaseRenewed"]
    assert stale["leaseExpiresAt"] == before
    assert read(c, job).json()["pendingUploads"]["2"]["imageSha256"] == snap.intent["imageSha256"]
    with Session(eng) as db, db.begin():
        row = db.get(Job, job["jobId"])
        intents = dict(row.payload_json["intents"])
        intents["2"] = {**intents["2"], "busyUntil": int(wd.utc().timestamp())+600}
        wd.set_data(row, intents=intents)
    busy = c.post(path, headers=auth(), json=body).json()
    assert busy["leaseRenewed"]


def test_pool_discovery_scans_past_first_100_ineligible_listings(env):
    c,eng,_,_,_=env
    with Session(eng) as db,db.begin():
        for i in range(105):
            db.add(Picked(tenant_id=TENANT,listing_key=str(100000000+i)))
    a,_=grant(c)
    assert a["listingId"]==L1

def test_final_infographic_scoped_repair_is_owner_only_one_time_and_preserves_receipts(env):
    from app.modules.image_orchestrator.autonomous_pool import sweep
    c,eng,remote,_,_=env
    job,lease=grant(c)
    colors=c.get(wd.PREFIX+"/config",headers=auth()).json()["availableColors"]
    for role in range(1,13):
        assert upload(c,job,lease,role,color=colors[0] if role<=4 else colors[role-4]).status_code==200
    with Session(eng) as db,db.begin():
        row=db.get(Job,job["jobId"])
        row.attempt_count=wd.MAX_CLAIMS-1
        wd.set_data(row,epoch=wd.MAX_CLAIMS-1)
        row.lease_expires_at=wd.utc()-timedelta(seconds=61)
    final=claim(c,resumeJobId=job["jobId"],priorWorkReconciled=True)
    assert final.status_code==200,final.text
    old=final.json()["job"];old_lease=final.json()["lease"]
    assert old["epoch"]==wd.MAX_CLAIMS
    assert finish(c,old,old_lease,outcome="deferred",outboxResolved=False).status_code==200
    with Session(eng) as db,db.begin():
        db.info["muse_image_lite_test"]=True
        row=db.get(Job,old["jobId"])
        row.next_attempt_at=wd.utc()-timedelta(seconds=1)
        db.flush()
        assert len(sweep(db,TENANT)["parked"])==1
        before=dict(row.payload_json["receipts"])
    status=read(c,old).json()
    assert status["finalInfographicRepairEligible"] is True
    assert status["missingRoles"]==[13] and status["attempts"]==wd.MAX_CLAIMS
    body={**recovery_fields(old),"recoverUnstarted":False,"repairFinalInfographic":True}
    assert claim(c,T2,**body).status_code==409
    assert claim(c,**{**body,"rendererIdle":False}).status_code==422
    assert claim(c,**{**body,"expectedEpoch":4}).status_code==409
    for field,value in (("providerHold",{"reason":"provider_policy_refusal"}),
                        ("lastHeartbeatAt",wd.utc().isoformat()),
                        ("leaseUseObserved",True)):
        with Session(eng) as db,db.begin():
            row=db.get(Job,old["jobId"]);original=row.payload_json.get(field)
            wd.set_data(row,**{field:value})
        assert claim(c,**body).status_code==409
        with Session(eng) as db,db.begin():
            wd.set_data(db.get(Job,old["jobId"]),**{field:original})
    response=claim(c,**body)
    assert response.status_code==200,response.text
    d=response.json();j=d["job"];token=d["lease"]
    assert j["epoch"]==wd.MAX_CLAIMS+1==j["attempts"]==j["maxAttempts"]
    assert j["missingRoles"]==[13] and j["finalInfographicRepair"]["authorizedRoles"]==[13]
    assert j["sharedImagePolicy"]==old["sharedImagePolicy"]
    assert claim(c,**body).json()["lease"]==token
    assert claim(c,**{**body,**replay_fields()}).status_code==409
    assert upload(c,old,old_lease,13,color=None).status_code==409
    assert upload(c,j,token,1,color=colors[0]).status_code==409
    assert upload(c,j,token,13,color=None).status_code==200
    assert finish(c,j,token).json()["status"]=="completed"
    assert remote.await_count==13
    with Session(eng) as db:
        row=db.get(Job,j["jobId"])
        assert all(row.payload_json["receipts"][key]==v for key,v in before.items())
        assert row.attempt_count==wd.MAX_CLAIMS+1
    assert claim(c,**body).status_code==409
    assert claim(c,**{**body,**replay_fields()}).status_code==409
    fresh,_=grant(c)
    assert fresh["jobId"]!=j["jobId"]

def test_pool_unused_grant_recovers_at_ten_minutes_and_fences_old_lease(env):
    from app.modules.image_orchestrator.autonomous_pool import sweep
    c,eng,_,_,_=env
    a,lease=grant(c)
    with Session(eng) as db,db.begin():
        db.info["muse_image_lite_test"]=True
        j=db.get(Job,a["jobId"])
        old=wd.utc()-timedelta(seconds=601)
        j.claimed_at=old
        wd.set_data(j,lastProgressAt=old.isoformat())
        assert wd.aware(j.lease_expires_at)>wd.utc()
        db.flush()
        out=sweep(db,TENANT)
        assert [x["reason"] for x in out["requeued"]]==["unused_grant_stalled"]
        assert j.lease_expires_at is None and j.status=="retry"
    assert c.post(wd.PREFIX+"/"+a["jobId"]+"/heartbeat",headers=auth(),json={
        "epoch":a["epoch"],"lease":lease,"state":"rendering","progressSeq":1}).status_code in (404,409)
    fresh,_=grant(c)
    assert fresh["listingId"]!=a["listingId"]
    recovered,_=grant(c,T2)
    assert recovered["jobId"]==a["jobId"] and recovered["epoch"]==2
    expire(eng,a["jobId"])
    with Session(eng) as db,db.begin():
        db.info["muse_image_lite_test"]=True
        assert sweep(db,TENANT)["requeued"][0]["reason"]=="unused_recovered_grant_expired"


def test_pool_unused_chain_survives_more_than_two_grants(env):
    from app.modules.image_orchestrator.autonomous_pool import sweep
    c,eng,_,_,_=env
    a,lease=_recovered_unused_grant(env)
    with Session(eng) as db,db.begin():
        db.info["muse_image_lite_test"]=True
        j=db.get(Job,a["jobId"])
        now=wd.utc()
        old=now-timedelta(minutes=40)
        d=j.payload_json
        wd.set_data(j,epoch=4,
            poolClosedReconciled={**d["poolClosedReconciled"],"at":(now-timedelta(hours=2)).isoformat()},
            poolAutoRecovery={**d["poolAutoRecovery"],"at":(now-timedelta(minutes=110)).isoformat()},
            poolUnusedRecovery={
            "epoch":3,"previousWorker":"muse-image-02","completedRoles":[],
            "reason":"unused_recovered_grant_expired","at":old.isoformat()})
        j.attempt_count=4
        j.claimed_at=now-timedelta(minutes=31)
        j.lease_expires_at=now-timedelta(minutes=1)
        wd.set_data(j,lastProgressAt=j.claimed_at.isoformat())
        db.flush()
        out=sweep(db,TENANT)
        assert out["requeued"][0]["reason"]=="unused_recovered_grant_expired"
        assert j.attempt_count==4 and j.status=="retry" and j.lease_expires_at is None
        assert j.payload_json["poolUnusedRecovery"]["epoch"]==4


@pytest.mark.parametrize("change",[None,"hold","intent","deleted","wrong_owner"])
def test_pool_finalizes_isolated_complete_without_inventing_local_ack(env,change):
    from app.modules.image_orchestrator.autonomous_pool import sweep
    c,eng,remote,_,_=env
    a,lease=grant(c)
    palette=wd.available_colors()
    colors=[x for x in palette if x!="Black"][:8]
    for role in range(1,14):
        result=upload(c,a,lease,role,color="Black" if role<=4 else colors[role-5] if role<=12 else None)
        assert result.status_code==200,result.text
    with Session(eng) as db,db.begin():
        db.info["muse_image_lite_test"]=True
        j=db.get(Job,a["jobId"])
        expired=wd.utc()-timedelta(seconds=120)
        j.lease_expires_at=expired
        wd.set_data(j,lastHeartbeatAt=(expired-timedelta(seconds=1)).isoformat())
        db.flush()
        assert len(sweep(db,TENANT)["parked"])==1
        assert j.status=="failed"
        if change=="hold":wd.set_data(j,providerHold={"reason":"provider_policy_refusal"})
        elif change=="intent":
            intents=dict(j.payload_json["intents"]);intents["13"]={**intents["13"],"busyUntil":9999999999}
            wd.set_data(j,intents=intents)
        elif change=="deleted":
            row=db.scalar(select(Gallery).where(Gallery.tenant_id==TENANT,Gallery.listing_key==L1,Gallery.slot==1))
            db.delete(row)
        elif change=="wrong_owner":
            mark=dict(j.payload_json["poolStaleReservation"]);mark["workerId"]="muse-image-02"
            wd.set_data(j,poolStaleReservation=mark)
        db.flush()
        out=sweep(db,TENANT)
        if change:
            assert out["requeued"]==[] and j.status=="failed"
            return
        assert out["requeued"][0]["reason"]=="cam_verified_receipt_completion"
        assert j.status=="completed" and j.payload_json["camReceiptCompletion"]["localReconciliationPending"]
        assert j.payload_json["poolStaleReservation"]["rendererIdleVerified"] is False
    state=read(c,a).json()
    assert state["completedRoles"]==list(range(1,14))
    assert state["localReconciliationRequired"] and state["status"]=="completed"
    work=c.get(wd.PREFIX,headers=auth()).json()
    assert a["jobId"] in [x["jobId"] for x in work["reconciliationItems"]]
    payload={"expectedEpoch":a["epoch"],"expectedLeaseExpiresAt":None,
        "expectedCompletedRoles":list(range(1,14)),"priorWorkReconciled":True,
        "rendererIdle":True,"outboxResolved":True}
    url=wd.PREFIX+"/"+a["jobId"]+"/release-reconciled"
    assert c.post(url,headers=auth(T2),json=payload).status_code==404
    assert c.post(url,headers=auth(),json={**payload,"rendererIdle":False}).status_code==422
    ack=c.post(url,headers=auth(),json=payload)
    assert ack.status_code==200,ack.text
    assert ack.json()["status"]=="completed"
    assert not ack.json()["job"]["localReconciliationRequired"]
    assert c.post(url,headers=auth(),json=payload).json()["replayed"]
    assert remote.await_count==13

def test_replacement_credential_preserves_worker_id_but_fences_old_jobs(env):
    c,eng,remote,art,write=env
    old,lease=grant(c,T2)
    old_identity=wd.identity("Bearer "+T2,None)
    new_token="fixture_replacement02_"+"z"*48
    with Session(eng) as db,db.begin():
        j=db.get(Job,old["jobId"])
        j.status="failed";j.lease_expires_at=None
        j.last_error_code="image_reconciliation_required"
        wd.set_data(j,leaseHash=None,activeClaimRequest=None,
                    poolStaleReservation={"workerId":"muse-image-02","epoch":old["epoch"],"completedRoles":[]})
    # Operator clears the old generation ACK before publishing its replacement.
    previous=wd.sp.registry(TENANT)
    wd.sp.mutate(TENANT,previous["active"]["revision"],
                 lambda state: state["acks"].pop("muse-image-02",None))
    write(workers={"muse-image-01":wd.digest(T1),"muse-image-02":wd.digest(new_token)},
          retired={"muse-image-02":[old["jobId"]]})
    assert c.get(wd.PREFIX+"/config",headers=auth(T2)).status_code==401
    with pytest.raises(wd.HTTPException) as stale:
        wd.current_registration(old_identity)
    assert stale.value.status_code==401
    cfg=c.get(wd.PREFIX+"/config",headers=auth(new_token))
    assert cfg.status_code==200 and cfg.json()["workerId"]=="muse-image-02"
    assert c.get(wd.PREFIX,headers=auth(new_token)).json()["reconciliationItems"]==[]
    assert read(c,old,new_token).status_code==404
    assert claim(c,new_token,resumeJobId=old["jobId"],priorWorkReconciled=True).status_code==404
    assert upload(c,old,lease,1,token=new_token).status_code==404
    assert cfg.json()["claimAllowed"] is False
    assert claim(c,new_token).status_code==409
    active=c.get(wd.sp.BASE,headers=auth(new_token)).json()
    ack=c.post(wd.sp.BASE+"/ack",headers=auth(new_token),json={
        "revision":active["revision"],"sha256":active["sha256"],
        "runnerVersion":"fixture-replacement-v2"})
    assert ack.status_code==200
    assert c.get(wd.PREFIX+"/config",headers=auth(new_token)).json()["claimAllowed"]
    fresh,_=grant(c,new_token)
    assert fresh["jobId"]!=old["jobId"] and fresh["listingId"]!=old["listingId"]
    assert c.get(wd.PREFIX+"/config",headers=auth(T1)).status_code==200
    with Session(eng) as db:
        j=db.get(Job,old["jobId"])
        assert j.status=="failed" and j.last_error_code=="image_reconciliation_required"
        assert j.claimed_by=="muse-image-02" and j.payload_json["receipts"]=={}
    remote.assert_not_called()


def test_malformed_retirement_fence_fails_closed(env):
    c,eng,remote,art,write=env
    write(retired={"muse-image-02":["not-a-uuid"]})
    assert c.get(wd.PREFIX+"/config",headers=auth(T2)).status_code==503

def test_extra_gateway_image_credentials_config_only(env):
    c,eng,remote,art,write=env
    t3="fixture_image03_"+"e"*48
    t4="fixture_image04_"+"f"*48
    active={"muse-image-01":wd.digest(T1),"muse-image-02":wd.digest(T2)}
    extra={"muse-image-03":wd.digest(t3),"muse-image-04":wd.digest(t4)}
    write(workers={**active,**extra})
    assert wd.read_roster()["workers"]==active
    for worker,token in (("muse-image-03",t3),("muse-image-04",t4)):
        r=c.get(wd.PREFIX+"/config",headers=auth(token))
        assert r.status_code==200,r.text
        d=r.json()
        assert d["workerId"]==worker and d["readOnlyPreflight"]
        assert d["registrationStatus"]==("DISABLED" if worker=="muse-image-03" else "REGISTERED_PENDING_ACTIVATION")
        assert not d["claimAllowed"] and not d["resumeAllowed"]
        assert c.get(wd.sp.BASE,headers=auth(token)).status_code==401
        assert claim(c,token).status_code==401
        assert c.get(wd.PREFIX+"/config",headers={**auth(token),"X-CAM-Image-Agent-Id":"fake"}).status_code==401
    with Session(eng) as db:
        assert not db.scalars(select(Job).where(Job.job_type==wd.TYPE)).all()
    remote.assert_not_called()
    for token in (T1,T2):
        assert c.get(wd.PREFIX+"/config",headers=auth(token)).json()["claimAllowed"]
    first,_=grant(c,T1)
    second,_=grant(c,T2)
    assert first["jobId"]!=second["jobId"]
    write(workers=active)
    assert c.get(wd.PREFIX+"/config",headers=auth(t3)).status_code==401

def test_extra_image_activation_reuses_paired_account_fence(env,monkeypatch,tmp_path):
    from app.modules.muse_bridge import worker_accounts as accounts
    from app.modules.render_resources import service as res
    from app.modules.render_resources.model import RenderResource
    c,eng,remote,art,write=env
    tokens={f"muse-0{i}":f"fixture_video{i}_"+"v"*48 for i in range(1,5)}
    t3="fixture_image03_"+"e"*48
    t4="fixture_image04_"+"f"*48
    write(workers={"muse-image-01":wd.digest(T1),"muse-image-02":wd.digest(T2),
                   "muse-image-03":wd.digest(t3),"muse-image-04":wd.digest(t4)})
    path=tmp_path/"gateway-video-registration.json"
    monkeypatch.setenv("CAM_MUSE_DUAL_WORKERS_ENABLED","false")
    monkeypatch.setenv("CAM_MUSE_WORKER_REGISTRATION_FILE",str(path))
    monkeypatch.setattr(wd,"load_roster",accounts.load_roster)
    monkeypatch.setattr(wd,"read_registration",accounts.read_registration)
    record={"schema":"CAM_MUSE_WORKER_REGISTRATION_V1",
        "activation":{"enabled":True,"protocol":accounts.PROTOCOL,
                      "policyVersion":accounts.POLICY_VERSION},
        "workers":{w:{"status":"active" if w in accounts.WORKER_IDS else "pending_activation",
                      "token_sha256":wd.digest(t)} for w,t in tokens.items()},
        "gatewayAccountBindings":{"tenantId":TENANT,"accounts":{
            f"muse-0{i}":{"resourceId":f"shared-{i}","imageWorkerId":None if i==3 else f"muse-image-0{i}",
                "videoWorkerId":f"muse-0{i}","providerIdentitySha256":str(i)*64,
                "verificationReceiptSha256":str(i+4)*64} for i in (3,4)}}}
    def save():
        path.write_text(json.dumps(record));path.chmod(0o600)
    save()
    assert c.get(wd.PREFIX+"/config",headers=auth(t3)).json()["readOnlyPreflight"]
    assert claim(c,t3).status_code==401
    binding=accounts.gateway_binding_for(wd.os.environ,TENANT,"muse-image-04","image")
    record["workers"]["muse-04"].update({"status":"active",**{field:True for field in (
        "persistentRunnerVerified","rendererVerified","scheduledRendererSelfTestVerified",
        "canaryOutputContractVerified","canaryUploadReceiptVerified")}})
    record["gatewayClaimActivation"]={"muse-04":{"bindingSha256":binding.binding_sha256,
        "drainReceiptSha256":"a"*64,"integrationReceiptSha256":"b"*64}}
    save()
    RenderResource.__table__.create(eng,checkfirst=True)
    with Session(eng) as db,db.begin():
        db.add(RenderResource(tenant_id=TENANT,resource_id=binding.resource_id,
                              integration_verified=True,shared_with_video=True))
    lock=res._lock
    monkeypatch.setattr(res,"_lock",lambda db,tenant,rid,test_sqlite:lock(db,tenant,rid,True))
    assert set(wd.read_roster()["workers"])=={"muse-image-01","muse-image-02","muse-image-04"}
    cfg=c.get(wd.PREFIX+"/config",headers=auth(t4))
    assert cfg.status_code==200,cfg.text
    assert cfg.json()["claimAllowed"] is False
    policy=c.get(wd.sp.BASE,headers=auth(t4)).json()
    ack=c.post(wd.sp.BASE+"/ack",headers=auth(t4),json={
        "revision":policy["revision"],"sha256":policy["sha256"],"runnerVersion":"fixture-v1"})
    assert ack.status_code==200,ack.text
    job,lease=grant(c,t4)
    with Session(eng) as db:
        row=db.get(RenderResource,(TENANT,binding.resource_id))
        assert (row.owner_flow,row.owner_worker,row.owner_operation)==("image","muse-image-04",job["jobId"])
    with pytest.raises(res.ResourceConflict,match="resource_busy"):
        with Session(eng) as db,db.begin():
            res.reserve_claim_account(db,TENANT,"muse-04","video","other-command",
                                       int(wd.utc().timestamp()),environ=wd.os.environ)
    assert claim(c,t3).status_code==401
    assert c.get(wd.PREFIX+"/config",headers=auth(t3)).json()["executionStatus"]=="DISABLED"
    remote.assert_not_called()

def test_sms_discard_skips_fresh_pack_preserves_inflight_and_blocks_new_retry(env):
    from app.modules.etsy_spy.model import EtsySpyListingIdeaLifecycle as Lifecycle
    from uuid import uuid4
    c,eng,_,_,_=env
    def discard(db, listing, tenant=TENANT):
        db.add(Lifecycle(tenant_id=tenant, listing_key=listing,
            idea_id=str(uuid4()), idea_code="I123", status="discarded",
            evidence="sms_discarded_list", observed_at=wd.utc()))
    with Session(eng) as db,db.begin():
        discard(db,L1)
        discard(db,L2,"other")
    a,lease=grant(c)
    assert a["listingId"]==L2
    with Session(eng) as db,db.begin():
        discard(db,L2)
    assert upload(c,a,lease,1).status_code==200
    b,_=grant(c,T2)
    assert b["listingId"]==L3
    with Session(eng) as db:
        assert not list(db.scalars(select(Job).where(Job.entity_id==L1,Job.job_type==wd.TYPE)))

def test_interrupted_first_slot_exact_discovery_no_new_render(env):
    from app.modules.image_orchestrator import interrupted_upload as recovery
    from app.modules.etsy_spy.imagegen_drive import _listing_output_thumbnail
    c, eng, remote, _, _ = env
    job, lease = grant(c)
    raw = png(1)
    remote.side_effect = wd.HTTPException(503, "fixture")
    assert upload(c, job, lease, 1, raw).status_code == 503
    with Session(eng) as db, db.begin():
        db.info["muse_image_lite_test"] = True
        row = db.get(Job, job["jobId"])
        row.lease_expires_at = wd.utc() - timedelta(minutes=31)
        intent = {**row.payload_json["intents"]["1"], "busyUntil": 0}
        wd.set_data(row, intents={"1": intent})
        db.flush()
        snap = recovery.snapshot(db, row)
        assert snap is not None and snap.folder is None and snap.role == 1
        thumb, (width, height) = _listing_output_thumbnail(raw)
        proof = {"png": raw, "drive_file_id": "fixture_original_01",
            "drive_thumbnail_id": "fixture_thumbnail_01",
            "drive_folder_id": "fixture_garment_folder",
            "drive_thumbnail_folder_id": "fixture_thumbnail_folder",
            "thumbnail_sha256": wd.digest(thumb), "native_width": width,
            "native_height": height, "discovered_listing_id": snap.listing,
            "discovered_design_sha256": snap.artwork_sha}
        assert recovery.apply_readback(db, TENANT, snap,
                    {**proof, "discovered_listing_id": "wrong"}) is False
        assert recovery.apply_readback(db, TENANT, snap, proof)
        assert row.attempt_count == 1
        assert wd.receipts(db, row)["1"]["recoveryEvidence"]["noNewRender"] is True
    assert read(c, job).json()["completedRoles"] == [1]
