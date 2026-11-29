"""Opt-in scheduler and gallery policy tests; no production I/O."""
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from app.modules.image_orchestrator import (
    auto_admission as a, auto_plan, admission, approvals, policy as p, operator_admission as op,
    candidate_discovery, live_preflight)
from app.modules.database_backup import verified_receipt
from test_live_admission import evidence

def proof(listing="123456789"):
    return {"listingId":listing,"reason":"NEW_PACK_AWAITING_SOURCE_PLAN_AND_FENCE",
        "garmentSku":"C1717","originalBytesVerified":True,"sourceAnalysisVerified":True,
        "sourceVisualQaVerified":True,"driveDestinationVerified":True,
        "artworkSha256":"a"*64,"sourceSha256":"b"*64,"sourceVisualReviewSha256":"c"*64,
        "eligibleColorIds":list(admission.PALETTE)[:9],"inkBounds":[0,0,1296,1214],
        "inkAspectRatio":1.07}

def test_new_plan_keeps_v61_target_and_gallery_policy():
    plan=auto_plan.build(proof())
    lock=plan["placementLock"]
    assert lock["top_offset_mm"]==150
    assert lock["print_width_mm"]==279.4
    assert len(set(plan["roleColors"].values()))==9
    assert p.v61_gallery_policy(plan)
    assert admission.validate_plan(plan,SimpleNamespace(garment_sku="C1717",
        skill_sha256=p.SKILL_SHA256,artwork_sha256=plan["artworkSha256"],
        source_sha256=plan["sourceSha256"],placement_sha256=lock["lock_sha256"],
        plan_sha256=p.canonical_sha(plan)))["placementMetadataVerified"]
    with pytest.raises(p.Conflict):
        auto_plan.build({**proof(),"sourceVisualQaVerified":False})
    with pytest.raises(p.Conflict):
        auto_plan.build({**proof(),"eligibleColorIds":list(admission.PALETTE)[:8]})

def test_legacy_gallery_policy_stays_immutable_and_requires_opt_in():
    e={**evidence(),"nativeOutputPx":1600}
    assert not approvals.execution_evidence_valid(e)
    assert approvals.execution_evidence_valid({**e,"previewOnlyCanary":True})
    assert approvals.execution_evidence_valid({**e,"publicationPolicy":p.V61_GALLERY_POLICY})
    assert not approvals.execution_evidence_valid({**e,"publicationPolicy":"unknown"})
    assert not approvals.execution_evidence_valid({**e,"publicationPolicy":p.V61_GALLERY_POLICY,"previewOnlyCanary":True})

def test_backup_receipt_window_matches_schedule_and_still_fails_closed(tmp_path,monkeypatch):
    from app.core import config
    monkeypatch.setattr(config,"get_settings",lambda:SimpleNamespace(DATABASE_BACKUP_STAGING_DIRECTORY=str(tmp_path)))
    with pytest.raises(p.Conflict,match="recent_backup_receipt_required"):
        op.backup_receipt()
    now=datetime.now(timezone.utc)
    def write(age):
        verified_receipt.write_verified_receipt(str(tmp_path),sha256="a"*64,
            local_md5="b"*32,remote_md5="b"*32,size_bytes=1,completed_at=now-timedelta(hours=age))
    write(96)
    assert p.valid_sha(op.backup_receipt())
    write(109)
    with pytest.raises(p.Conflict,match="recent_backup_receipt_required"):
        op.backup_receipt()
    write(1)
    (tmp_path/verified_receipt.RECEIPT_NAME).chmod(0o644)
    with pytest.raises(p.Conflict,match="recent_backup_receipt_required"):
        op.backup_receipt()

def test_auto_opt_in_and_tenant_scope(monkeypatch):
    monkeypatch.setenv("CAM_MUSE_TENANT_ID","test-tenant")
    monkeypatch.delenv("CAM_MUSE_V61_AUTO_ADMISSION_ENABLED",raising=False)
    assert not a.enabled()
    monkeypatch.setenv("CAM_MUSE_V61_AUTO_ADMISSION_ENABLED","true")
    assert a.enabled("test-tenant") and not a.enabled("other-tenant")
    monkeypatch.delenv("CAM_MUSE_V61_AUTO_BUNDLE_SHA256",raising=False)
    assert a.automation_context(MagicMock(),"test-tenant") is None

def test_sweep_stops_while_busy_then_admits_one_and_advances_cursor(monkeypatch):
    from app.core import database
    db=MagicMock()
    session=MagicMock()
    session.__enter__.return_value=db
    monkeypatch.setattr(database,"SessionLocal",lambda:session)
    monkeypatch.setattr(a,"enabled",lambda tenant:True)
    monkeypatch.setattr(a,"automation_context",lambda db,tenant,**kw:evidence())
    from app.modules.image_orchestrator import maintenance
    monkeypatch.setattr(maintenance,"resume_one",lambda *args,**kw:{"action":"idle"})
    busy=[True]
    monkeypatch.setattr(a,"another_working_pack",lambda db,tenant:busy[0])
    monkeypatch.setattr(op,"backup_receipt",lambda:"d"*64)
    monkeypatch.setattr(op,"legacy_proof",lambda *args:"f"*64)
    scans=[]
    def discover(db,tenant,after,limit):
        scans.append(after)
        listing="123456789" if not after else "123456790"
        return {"candidateItems":[proof(listing)],"nextAfter":None,"scanned":1}
    monkeypatch.setattr(candidate_discovery,"discover",discover)
    async def preflight(db,tenant,listing,sha):
        return proof(listing)
    monkeypatch.setattr(live_preflight,"preflight",preflight)
    async def admit(body,tenant,db,**kw):
        assert kw["automatic"] and kw["server_proof"]["listingId"]==body.listingId
        assert body.plan["v61GalleryPolicy"]==p.V61_GALLERY_POLICY
        assert not body.previewOnlyCanary
        busy[0]=True
        return {"status":"admitted","packId":"1"*64}
    mock=AsyncMock(side_effect=admit)
    monkeypatch.setattr(op,"admit_pack",mock)
    sweep=a.Sweep()
    assert asyncio.run(sweep.once("test-tenant"))["status"]=="busy_or_stopped"
    assert not scans and mock.await_count==0
    busy[0]=False
    assert asyncio.run(sweep.once("test-tenant"))["listingId"]=="123456789"
    assert asyncio.run(sweep.once("test-tenant"))["status"]=="busy_or_stopped"
    busy[0]=False
    assert asyncio.run(sweep.once("test-tenant"))["listingId"]=="123456790"
    assert scans==["","123456789"] and mock.await_count==2
