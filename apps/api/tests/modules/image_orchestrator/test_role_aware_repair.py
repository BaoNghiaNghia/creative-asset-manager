"""Role-aware V6.1 pin and bounded single-worn-role repair regressions."""
from copy import deepcopy
from dataclasses import asdict
from types import SimpleNamespace
from unittest.mock import patch
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.modules.image_orchestrator import (adaptive_v61,role_aware_bundle,
    policy as p,repository as repo,worn_repair,qa_submission,live_review)
from app.modules.image_orchestrator.model import ImagePack,ImageRole,ImageCommand,ImageUploadIntent
from test_worn_repair import ready,T,NOW,OLD,EVIDENCE
from test_runtime_v61 import RuntimeV61Tests,RECORD
from test_adaptive_v61 import manifest
from app.modules.image_orchestrator import v6_wire_contract as wire
import test_commands_api as fixture


def test_candidate_registry_requires_exact_pin():
    legacy="a"*64;old={"qaSha256":"b"*64,"claimEnabled":False}
    assert role_aware_bundle.choose("",legacy,old)==(legacy,old)
    assert role_aware_bundle.choose("f"*64,legacy,old)==(legacy,old)
    sha,reg=role_aware_bundle.choose(role_aware_bundle.BUNDLE_SHA256,legacy,old)
    assert sha==role_aware_bundle.BUNDLE_SHA256 and reg["repairSubsetSupported"] is True
    assert reg["roleAwareQaProtocol"]=="CAM_V61_ROLE_AWARE_QA_V1"
    assert reg["claimEnabled"] is False
    assert old["qaSha256"]=="b"*64


def mixed_pack(f):
    with Session(f.engine) as db,db.begin():
        pack=db.get(ImagePack,(T,f.pack.pack_id))
        old=db.get(ImageRole,(T,f.pack.pack_id,2)).receipt_state
        for intent in db.scalars(select(ImageUploadIntent).where(
            ImageUploadIntent.tenant_id==T,ImageUploadIntent.pack_id==f.pack.pack_id)):
            db.delete(intent)
        for n in (2,4):
            r=db.get(ImageRole,(T,f.pack.pack_id,n))
            r.status="pending";r.attempts=2;r.attempt_id=str(n)*32
            r.receipt_state=None
            r.failure_code="operator_confirmed_unrendered" if n==4 else "local_qa_failed_other"
        r=db.get(ImageRole,(T,f.pack.pack_id,3))
        r.status="verified";r.attempts=2;r.attempt_id="3"*32
        r.failure_code=None;r.receipt_state=deepcopy(old)
        db.add(ImageUploadIntent(tenant_id=T,pack_id=f.pack.pack_id,role=3,
            attempt_id=r.attempt_id,epoch=1,image_sha256=old["image_sha"],
            qa_receipt_id=p.digest("verified-3"),width=1600,height=1600,status="verified"))
        pack.used_attempt_ids=sorted(set(pack.used_attempt_ids)|{str(n)*32 for n in (2,3,4)})
        cmd=db.get(ImageCommand,(T,f.cid));cmd.status="pending"
        # Fixture's unrelated pack is conclusively exhausted, never concurrent.
        other=db.get(ImageRole,(T,f.other.pack_id,1));other.status="hold";other.attempts=3
    return old


def test_single_role_grant_keeps_verified_and_ordinary_budget(ready):
    f=ready;old=mixed_pack(f)
    with patch.dict(adaptive_v61.REGISTRY,{"wornRepairBundleVerified":True,
                                           "wornRepairEvidenceSha256":EVIDENCE,
                                           "repairSubsetSupported":True}), \
         patch.object(worn_repair.approvals,"preview_canary",return_value=True), \
         patch.object(worn_repair,"runtime_plan_authorized",return_value=True):
        with Session(f.engine) as db,db.begin():
            with pytest.raises(p.Conflict,match="repair_corrected_installation_evidence_required"):
                worn_repair.grant(db,T,f.pack.listing,f.pack.pack_id,1,
                    adaptive_v61.BUNDLE_SHA256,EVIDENCE,NOW,test_sqlite=True,requested_roles=[1])
        with Session(f.engine) as db,db.begin():
            result=worn_repair.grant(db,T,f.pack.listing,f.pack.pack_id,1,
                adaptive_v61.BUNDLE_SHA256,EVIDENCE,NOW,test_sqlite=True,
                requested_roles=[1],installation_evidence_sha="a"*64)
            assert result["preservedRoles"]==[3]
            assert result["allowedRoles"]==[1]
            assert result["ordinaryRemainingRoles"]==[2,4]
            assert set(result["repairGrant"]["roles"])=={"1"}
        with Session(f.engine) as db,db.begin():
            row=db.get(ImagePack,(T,f.pack.pack_id))
            aggregate,_=repo._load(db,row)
            assert aggregate.roles[1].attempts==3 and aggregate.roles[1].status=="pending"
            assert aggregate.roles[2].attempts==2 and aggregate.roles[4].attempts==2
            assert db.get(ImageRole,(T,f.pack.pack_id,3)).receipt_state==old
        c,g=f.acquire()
        assert c["epoch"]==2
        for n in (1,2,4):
            aid=f"repair-next-{n}"
            assert f.start(g,role=n,attempt=aid).status_code==200
            with Session(f.engine) as db,db.begin():
                raw_sha=p.digest(aid)
                receipt=p.StoredReceipt(raw_sha,1600,1600,"fixture_drive",raw_sha,
                           "pass",True,f.pack.placement_sha,preview_only_canary=True)
                repo.transition(db,T,result["batchId"],f.pack.pack_id,"C1717",
                    lambda pack,_:p.verify_role(pack,worn_repair.WORKER,c["epoch"],
                        g["imageLease"],NOW,n,aid,receipt),test_sqlite=True)
        response=f.command("complete",{"lease":c["lease"],"epoch":2,"outcome":"success",
                         "roles":{str(n):"verified" for n in range(1,5)}})
        assert response.status_code==200,response.text
        with Session(f.engine) as db:
            row=db.get(ImagePack,(T,f.pack.pack_id))
            assert row.ack_state[p.REPAIR_METADATA_KEY]["roles"]["1"]["repairAttemptId"]=="repair-next-1"
            assert db.get(ImageRole,(T,f.pack.pack_id,3)).receipt_state==old


def test_macro_null_gap_does_not_invent_negative_qa():
    f=RuntimeV61Tests();f.setUp()
    try:
        assert f.local_reject().status_code==200
        m=manifest(f.f.pack.listing,roles=(2,),bid=25)
        a=f.f.job("batch-claim",{"lease":f.c["lease"],"epoch":f.c["epoch"],
            "batchManifest":m,"manifestSha256":wire.manifest_sha256(m)})
        assert a.status_code==200,a.text
        token=a.json()["imageLease"];aid=m["calls"][0]["attemptIds"]["2"]
        r=f.f.job("batch-start",{"imageLease":token,"epoch":f.c["epoch"],
            "batchId":m["batchId"],"callId":m["calls"][0]["callId"],"roles":[2],
            "attemptIds":{"2":aid},"generationMethod":"native_imagegen"})
        assert r.status_code==200,r.text
        record={**RECORD,"role":2,"collarGapApproxMm":None}
        def post(q):
            return f.f.job("2/reject-local",{"imageLease":token,"epoch":f.c["epoch"],
                "batchId":m["batchId"],"attemptId":aid,"candidateSha256":"a"*64,
                "qaRecord":q,"qaRecordSha256":qa_submission.record_hash(q,2),
                "reason":"qa_failed_other"})
        assert post(record).status_code==409
        failed=post({**record,"garmentCorrect":False})
        assert failed.status_code==200,failed.text
        assert failed.json()["attemptCount"]==1
    finally:
        f.tearDown()


def test_independent_reviewer_uses_role_specific_geometry():
    plan={"roleColors":{"01":"black","02":"black","04":"black"},
          "placementLock":{"print_width_mm":279.4,"ink_aspect_ratio":1.07}}
    macro=live_review.review_prompt(SimpleNamespace(role=2,plan=plan),(100,94))
    assert "unprinted cloth shade" in macro and "not applicable" in macro
    assert "279.4 mm" not in macro and "collar-to-top-ink 150 mm" not in macro
    folded=live_review.review_prompt(SimpleNamespace(role=4,plan=plan),(100,94))
    assert "57.4%" in folded and "fold below ink" in folded
