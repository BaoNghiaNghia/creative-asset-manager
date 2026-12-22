"""Single-slot manual rerun contract; in-memory records and mocked Drive only."""
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.modules.auth_persistence.model import AuthAuditEventModel
from app.modules.etsy_spy.model import EtsySpyListingImage as Gallery
from app.modules.etsy_spy.sms_mockup_sync import metadata
from app.modules.image_orchestrator import slot_rerun as sr, slot_rerun_worker as sw
from app.modules.processing.model import ProcessingJobModel as Job
from test_worker_driven import env, TENANT, L1, T1, T2, auth, claim, headers, png, wd

PACK="sp-"+"a"*40
PRINCIPAL=SimpleNamespace(active_tenant_id=TENANT,user_id="fixture-operator")

def create_rows(eng,art):
    AuthAuditEventModel.__table__.create(eng,checkfirst=True)
    with Session(eng) as db,db.begin():
        for role in (1,2):
            sha=wd.digest(png(role))
            db.add(Gallery(tenant_id=TENANT,listing_key=L1,pack_id=PACK,slot=role,
                garment_code="C1717",placement="front",design_sha256=art,source_sha256="b"*64,
                output_sha256=sha,thumbnail_sha256="d"*64,drive_folder_id="fixture_legacy_folder",
                drive_thumbnail_folder_id="fixture_legacy_thumbs",drive_file_id="fixture_legacy_original"+str(role),
                drive_thumbnail_id="fixture_legacy_thumb"+str(role),native_width=1600,native_height=1600,
                source_job_id="extension-fixture",
                sms_color_metadata=metadata(sku="C1717",slot=role,design_sha=art,image_sha=sha,
                                            color_name="Blue Jean",source="generation_plan")))

def request(eng,role,sha=None):
    with Session(eng) as db,db.begin():
        db.info["muse_image_lite_test"]=True
        return sr.queue_request(db,PRINCIPAL,L1,PACK,role,sha or wd.digest(png(role)))

def test_exact_slot_queue_and_replace(env,monkeypatch):
    c,eng,remote,art,_=env
    create_rows(eng,art)
    c.app.include_router(sw.router,prefix=wd.PREFIX)
    with pytest.raises(HTTPException) as exc:
        request(eng,2,"0"*64)
    assert exc.value.status_code==409
    wanted=request(eng,2)
    assert request(eng,2)["jobId"]==wanted["jobId"]
    assert wanted["state"]=="waiting_worker_contract"
    with Session(eng) as db:
        j=db.get(Job,wanted["jobId"])
        assert j.priority==sr.PRIORITY and j.payload_json["requiredRoles"]==[2]
    # Ordinary old runner never receives the single-slot contract.
    legacy=claim(c,T2)
    assert legacy.status_code==200 and legacy.json().get("job",{}).get("jobId")!=wanted["jobId"]
    body={"slotRerunProtocol":sr.PROTOCOL,"claimRequestId":str(uuid4()),"claimSecret":"a"*64}
    res=claim(c,T1,**body)
    assert res.status_code==200,res.text
    granted=res.json()
    job,lease=granted["job"],granted["lease"]
    assert job["jobId"]==wanted["jobId"] and job["requiredRoles"]==[2]
    assert job["missingRoles"]==[2] and job["garmentColor"]=="Blue Jean"
    assert claim(c,T1,**body).json()["lease"]==lease
    assert claim(c,T1).status_code==409
    # Heartbeat is observed without extending the lease on repeated progress.
    with Session(eng) as db:
        original_expiry=db.get(Job,job["jobId"]).lease_expires_at
    heart={"epoch":job["epoch"],"lease":lease,"state":"rendering","progressSeq":0}
    response=c.post(job["heartbeatPath"],json=heart,headers=auth())
    assert response.status_code==200,response.text
    with Session(eng) as db:
        active=db.get(Job,job["jobId"])
        assert active.lease_expires_at==original_expiry
        assert active.payload_json["lastHeartbeatAt"] is not None
        before_progress=active.payload_json["lastProgressAt"]
    response=c.post(job["heartbeatPath"],json={**heart,"progressSeq":1},headers=auth())
    assert response.status_code==200,response.text
    with Session(eng) as db:
        active=db.get(Job,job["jobId"])
        assert active.lease_expires_at>original_expiry
        assert active.payload_json["lastProgressAt"]>=before_progress
    data=png(19)
    h=headers(job,lease,data,color="Blue Jean")
    assert c.put(job["uploadPath"],content=data,headers={**h,"X-CAM-Image-Role":"1"}).status_code==422
    assert c.put(job["uploadPath"],content=data,headers={**h,"X-CAM-Image-Role":"2","X-CAM-Color":"Black"}).status_code==422
    mock=AsyncMock(return_value={"drive_file_id":"fixture_new_original","drive_thumbnail_id":"fixture_new_thumb",
        "drive_folder_id":"fixture_new_folder","drive_thumbnail_folder_id":"fixture_new_thumbs",
        "thumbnail_sha256":"e"*64,"native_width":1600,"native_height":1600})
    monkeypatch.setattr(sw,"store",mock)
    upload=c.put(job["uploadPath"],content=data,headers={**h,"X-CAM-Image-Role":"2"})
    assert upload.status_code==200,upload.text
    with Session(eng) as db:
        assert db.get(Gallery,(TENANT,L1,PACK,2)).output_sha256==wd.digest(png(2))
    finish={"epoch":job["epoch"],"lease":lease,"outcome":"success","rendererIdle":True,"outboxResolved":True}
    res=c.post(job["completePath"],json=finish,headers=auth())
    assert res.status_code==200,res.text
    with Session(eng) as db:
        assert db.get(Gallery,(TENANT,L1,PACK,1)).output_sha256==wd.digest(png(1))
        new=db.get(Gallery,(TENANT,L1,PACK,2))
        assert new.output_sha256==wd.digest(data) and new.drive_file_id=="fixture_new_original"
        assert new.source_job_id==sw.SOURCE_PREFIX+wanted["jobId"]
        assert db.get(Job,wanted["jobId"]).payload_json["priorImage"]["output_sha256"]==wd.digest(png(2))
    assert c.post(job["completePath"],json=finish,headers=auth()).status_code==200
    assert mock.await_count==1


def test_closed_attempt_limit_pack_can_replace_saved_role_only(env,monkeypatch):
    from test_worker_driven import grant, upload, finish
    c,eng,remote,art,_=env
    c.app.include_router(sw.router,prefix=wd.PREFIX)
    AuthAuditEventModel.__table__.create(eng,checkfirst=True)
    pack,lease=grant(c)
    assert upload(c,pack,lease,1,color="Black").status_code==200
    assert upload(c,pack,lease,2,color="Black").status_code==200
    jid=pack["jobId"]
    with Session(eng) as db,db.begin():
        old=db.get(Job,jid)
        assert not sw.closed_pack_reconciled(old)
        old.status="failed"
        old.attempt_count=wd.MAX_CLAIMS
        old.last_error_code="image_job_attempt_limit"
        old.completed_at=wd.utc()
        old.lease_expires_at=None
        wd.set_data(old,epoch=wd.MAX_CLAIMS,leaseHash=None,activeClaimRequest=None,
                    progress="quarantined",providerCooldown=False,
                    poolClosedReconciled={"at":wd.utc().isoformat(),"epoch":wd.MAX_CLAIMS,
                    "workerId":old.claimed_by,"completedRoles":[1,2]})
        assert sw.closed_pack_reconciled(old)
        wd.set_data(old,providerHold={"reason":"provider_policy_refusal"})
        assert not sw.closed_pack_reconciled(old)
        wd.set_data(old,providerHold=None)
    with Session(eng) as db,db.begin():
        db.info["muse_image_lite_test"]=True
        wanted=sr.queue_request(db,PRINCIPAL,L1,pack["packId"],2,wd.digest(png(2)))
        assert not sw.conflicting_pack(db,db.get(Job,wanted["jobId"]))
    body={"slotRerunProtocol":sr.PROTOCOL,"claimRequestId":str(uuid4()),"claimSecret":"b"*64}
    res=claim(c,T2,**body)
    assert res.status_code==200,res.text
    g=res.json()
    job,lease=g["job"],g["lease"]
    assert job["jobId"]==wanted["jobId"] and job["requiredRoles"]==[2]
    data=png(29)
    monkeypatch.setattr(sw,"store",AsyncMock(return_value={
        "drive_file_id":"fixture_new_original","drive_thumbnail_id":"fixture_new_thumb",
        "drive_folder_id":"fixture_new_folder","drive_thumbnail_folder_id":"fixture_new_thumbs",
        "thumbnail_sha256":"e"*64,"native_width":1600,"native_height":1600}))
    h=headers(job,lease,data,token=T2,color="Black")
    res=c.put(job["uploadPath"],content=data,headers={**h,"X-CAM-Image-Role":"2"})
    assert res.status_code==200,res.text
    res=c.post(job["completePath"],headers=auth(T2),json={"epoch":job["epoch"],"lease":lease,
                "outcome":"success","rendererIdle":True,"outboxResolved":True})
    assert res.status_code==200,res.text
    with Session(eng) as db:
        old=db.get(Job,jid)
        assert old.status=="failed" and old.attempt_count==wd.MAX_CLAIMS
        saved,retired,tombstones=wd.receipt_state(db,old)
        assert set(saved)=={"1","2"} and not retired and not tombstones
        assert saved["2"]["imageSha256"]==wd.digest(png(2))
        assert db.get(Gallery,(TENANT,L1,pack["packId"],1)).output_sha256==wd.digest(png(1))
        assert db.get(Gallery,(TENANT,L1,pack["packId"],2)).output_sha256==wd.digest(data)


def test_gateway_rerun_offer_claims_exact_slot_not_sibling(env,monkeypatch):
    from test_worker_driven import enable_gateway_offer_fixture
    c,eng,remote,art,_=env
    create_rows(eng,art)
    c.app.include_router(sw.router,prefix=wd.PREFIX)
    enable_gateway_offer_fixture(env,monkeypatch)
    a,b=request(eng,1),request(eng,2)
    result=c.get(wd.PREFIX+"?gatewayOffers=true",headers=auth())
    assert result.status_code==200,result.text
    offers=result.json()["gatewayOffers"]
    reruns=[x for x in offers if x["rerun"]]
    assert {x["workId"] for x in reruns}=={"rerun-"+a["jobId"],"rerun-"+b["jobId"]}
    body={"slotRerunProtocol":sr.PROTOCOL,"claimRequestId":str(uuid4()),
          "claimSecret":"a"*64,"gatewayOfferId":"rerun-"+b["jobId"]}
    result=claim(c,**body)
    assert result.status_code==200,result.text
    granted=result.json()
    assert granted["job"]["jobId"]==b["jobId"]
    assert granted["job"]["requiredRoles"]==[2]
    assert claim(c,**body).json()["lease"]==granted["lease"]
    stale=claim(c,T2,**{**body,"claimRequestId":str(uuid4()),
                        "gatewayOfferId":"rerun-"+a["jobId"]})
    assert stale.status_code==409
    with Session(eng) as db:
        assert db.get(Job,a["jobId"]).status=="pending"
        assert db.get(Job,b["jobId"]).status=="processing"
    remote.assert_not_called()


def test_gateway_exact_slot_upload_confirms_journal_without_publishing(env,monkeypatch):
    from test_worker_driven import enable_gateway_offer_fixture,journal_direct_image_fixture
    from app.modules.muse_bridge import gateway_submission as g
    c,eng,remote,art,_=env
    create_rows(eng,art)
    c.app.include_router(sw.router,prefix=wd.PREFIX)
    enable_gateway_offer_fixture(env,monkeypatch)
    wanted=request(eng,2)
    body={"slotRerunProtocol":sr.PROTOCOL,"claimRequestId":str(uuid4()),
          "claimSecret":"a"*64,"gatewayOfferId":"rerun-"+wanted["jobId"]}
    result=claim(c,**body)
    assert result.status_code==200,result.text
    job,lease=result.json()["job"],result.json()["lease"]
    data=png(25)
    work=journal_direct_image_fixture(eng,monkeypatch,job,2,data)
    mock=AsyncMock(return_value={"drive_file_id":"fixture_new_original","drive_thumbnail_id":"fixture_new_thumb",
        "drive_folder_id":"fixture_new_folder","drive_thumbnail_folder_id":"fixture_new_thumbs",
        "thumbnail_sha256":"e"*64,"native_width":1600,"native_height":1600})
    monkeypatch.setattr(sw,"store",mock)
    wrong=png(26)
    response=c.put(job["uploadPath"],content=wrong,
        headers={**headers(job,lease,wrong,color="Blue Jean"),"X-CAM-Image-Role":"2"})
    assert response.status_code==409,response.text
    mock.assert_not_called()
    h={**headers(job,lease,data,color="Blue Jean"),"X-CAM-Image-Role":"2"}
    response=c.put(job["uploadPath"],content=data,headers=h)
    assert response.status_code==200,response.text
    with Session(eng) as db:
        row=db.get(Job,job["jobId"])
        assert row.payload_json[g.JOURNAL][g._key(work)]["state"]=="imported"
        assert row.payload_json["stagedReceipt"]["published"] is False
        assert db.get(Gallery,(TENANT,L1,PACK,2)).output_sha256==wd.digest(png(2))
    assert c.put(job["uploadPath"],content=data,headers=h).status_code==200
    assert mock.await_count==1


def test_rerun_limits_to_ten_gallery_positions(env):
    _, eng, _, art, _ = env
    create_rows(eng, art)
    with Session(eng) as db, db.begin():
        second = db.get(Gallery, (TENANT, L1, PACK, 2))
        second.slot = 10
        db.flush()
        assert sr.target(db, TENANT, L1, PACK, 10, second.output_sha256) is second
        for retired in (0, 11, 12, 13, True):
            with pytest.raises(HTTPException) as error:
                sr.target(db, TENANT, L1, PACK, retired, second.output_sha256)
            assert error.value.status_code == 422
