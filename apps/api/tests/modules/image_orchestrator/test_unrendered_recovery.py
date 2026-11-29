"""Operator-only recovery of a started call with reviewed no-dispatch evidence."""
from copy import deepcopy
from unittest.mock import patch
import pytest
from sqlalchemy.orm import Session
from app.modules.image_orchestrator import policy as p, unrendered_recovery as u, v6_wire_contract as wire
from app.modules.image_orchestrator.model import ImageCommand,ImagePack,ImageRole,ImageQAApproval
from app.modules.image_orchestrator.qa_submission import ImageQARecordSubmission
from app.modules.render_resources.model import RenderResource
from test_runtime_v61 import RuntimeV61Tests
import test_commands_api as fixture
from fastapi.testclient import TestClient
from app.modules.image_orchestrator import operator_admission

@pytest.fixture
def running():
    f=RuntimeV61Tests()
    f.setUp()
    try:
        # Fixture's shared test resource becomes a dedicated image resource.
        with Session(f.f.engine) as db,db.begin():
            db.get(RenderResource,(fixture.TENANT,"shared")).shared_with_video=False
        with patch.object(u,"RESOURCE","shared"),patch.object(u,"WORKER",fixture.WORKER):
            yield f
    finally:
        f.tearDown()

def evidence(f,now=fixture.NOW):
    return {"protocol":u.PROTOCOL,"listingId":f.f.pack.listing,
        "packId":f.f.pack.pack_id,"commandId":f.f.cid,
        "planSha256":p.canonical_sha(f.f.plan),"epoch":f.c["epoch"],
        "role":1,"attemptId":f.attempt,"batchId":f.m["batchId"],
        "callId":f.m["calls"][0]["callId"],"manifestSha256":wire.manifest_sha256(f.m),
        "workerId":fixture.WORKER,"providerDispatch":"not_sent",
        "outboxCandidate":"absent","rendererIdle":True,
        "dispatchDisposition":"abandoned_before_send","executionStopped":True,
        "workerJournalSha256":"a"*64,"outboxJournalSha256":"b"*64,
        "idleEvidenceSha256":"c"*64,"observedAtEpoch":now}

def execute(f,e=None,now=fixture.NOW):
    e=e if e is not None else evidence(f,now)
    with Session(f.f.engine) as db,db.begin():
        return u.reconcile(db,fixture.TENANT,e,p.canonical_sha(e),"d"*64,now,
                          test_sqlite=True)

def test_reconcile_closes_only_bound_attempt_and_preserves_history(running):
    f=running
    e=evidence(f)
    # This can close the retained grant even while it has time remaining,
    # but ONLY after the authenticated operator has reviewed actual evidence.
    result=execute(f,e)
    assert result["status"]=="reconciled_unrendered"
    assert result["attemptCount"]==1
    assert result["roleStatus"]=="pending"
    assert result["resourceReleased"]
    assert execute(f,e)["status"]=="already_reconciled"
    with Session(f.f.engine) as db:
        pack=db.get(ImagePack,(fixture.TENANT,f.f.pack.pack_id))
        assert pack.lease_state is None and pack.epoch==f.c["epoch"]
        assert f.attempt in pack.used_attempt_ids
        role=db.get(ImageRole,(fixture.TENANT,f.f.pack.pack_id,1))
        assert role.attempts==1 and role.status=="pending"
        assert role.failure_code=="operator_confirmed_unrendered"
        rec=db.get(ImageQARecordSubmission,(fixture.TENANT,f.rid))
        assert rec.record["dispatchReconciliation"]["evidence"]==e
        assert db.get(ImageQAApproval,(fixture.TENANT,f.rid)) is None
        assert db.get(RenderResource,(fixture.TENANT,"shared")).owner_flow is None
        assert db.get(ImageCommand,(fixture.TENANT,f.f.cid)).status=="pending"
    assert f.submit().status_code==409
    assert f.upload().status_code==409
    assert f.local_reject().status_code==409
    new=f.f.command("claim")
    assert new.status_code==200,new.text
    assert new.json()["epoch"]>f.c["epoch"]
    assert f.f.writes==0

@pytest.mark.parametrize("change,code",[
    ({"providerDispatch":"unknown"},"unrendered_operator_evidence_invalid"),
    ({"rendererIdle":False},"unrendered_operator_evidence_invalid"),
    ({"executionStopped":False},"unrendered_operator_evidence_invalid"),
    ({"dispatchDisposition":"unknown"},"unrendered_operator_evidence_invalid"),
    ({"outboxCandidate":"present"},"unrendered_operator_evidence_invalid"),
    ({"observedAtEpoch":fixture.NOW-601},"unrendered_idle_evidence_stale"),
    ({"epoch":2},"unrendered_fence_mismatch"),
    ({"callId":"f"*32},"unrendered_manifest_mismatch"),
    ({"attemptId":"f"*32},"unrendered_manifest_mismatch"),
    ({"manifestSha256":"f"*64},"unrendered_manifest_mismatch"),
    ({"planSha256":"f"*64},"unrendered_pack_mismatch"),
])
def test_bad_evidence_does_not_change_fence(running,change,code):
    f=running
    with pytest.raises(p.Conflict,match=code):
        execute(f,{**evidence(f),**change})
    with Session(f.f.engine) as db:
        assert db.get(ImageRole,(fixture.TENANT,f.f.pack.pack_id,1)).status=="dispatch_uncertain"
        assert db.get(ImageCommand,(fixture.TENANT,f.f.cid)).status=="claimed"
        assert db.get(RenderResource,(fixture.TENANT,"shared")).owner_flow=="image"
        assert db.get(ImageQARecordSubmission,(fixture.TENANT,f.rid)) is None

def test_submitted_qa_blocks_unrendered_recovery(running):
    f=running
    assert f.submit().status_code==200
    with pytest.raises(p.Conflict,match="unrendered_evidence_conflict"):
        execute(f)

def test_shared_resource_is_not_released(running):
    f=running
    with Session(f.f.engine) as db,db.begin():
        db.get(RenderResource,(fixture.TENANT,"shared")).shared_with_video=True
    with pytest.raises(p.Conflict,match="unrendered_fence_mismatch"):
        execute(f)

def test_operator_endpoint_requires_operator_dependency(running):
    f=running
    f.f.app.include_router(operator_admission.router)
    # The worker fixture auth is not an operator credential. Mock only
    # configured operator auth outcome to avoid production env access.
    from fastapi import HTTPException
    def denied():
        raise HTTPException(401,"Unauthorized operator")
    f.f.app.dependency_overrides[operator_admission._operator]=denied
    e=evidence(f)
    r=f.f.client.post("/api/v1/muse-bridge/image-runtime/operator/reconcile-unrendered",
        json={"evidence":e,"evidenceSha256":p.canonical_sha(e),
        "operatorReviewEvidenceSha256":"d"*64,
        "decision":"I_REVIEWED_ORIGINAL_NO_DISPATCH_AND_IDLE_EVIDENCE"})
    assert r.status_code==401,r.text
    with Session(f.f.engine) as db:
        assert db.get(ImageRole,(fixture.TENANT,f.f.pack.pack_id,1)).status=="dispatch_uncertain"
