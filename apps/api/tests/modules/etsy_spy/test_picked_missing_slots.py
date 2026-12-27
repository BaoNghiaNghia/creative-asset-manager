"""Explicit empty receipts, never a retry based on a missing gallery image alone."""
from datetime import timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import false

from app.modules.etsy_spy import picked_fleet as pf
from test_etsy_spy import scenario
from test_picked_fleet import setup
from test_picked_native_approval import prepare


def dispatched(post, db, tenant, task, child):
    key = dict(listing=task["listing"], ticket=task["ticket"])
    post("start", visual_policy=pf.VISUAL, skill_only=True, child=child, **key)
    post("defer", reason="unconfirmed", **key)
    event = db.scalar(pf.rows(tenant, pf.SEND).where(pf.Job.entity_id == child))
    event.claimed_at = pf.utcnow() - timedelta(minutes=11)
    db.commit()
    return dict(child=child, empty_reason="reference_conflict", evidence="c"*64,
                skill_only=True, visual_policy=pf.VISUAL, **key)


def test_two_new_attempts_then_hold(scenario, monkeypatch, tmp_path):
    post, db, device, job = setup(scenario, monkeypatch, tmp_path)
    t = job.tenant_id
    for attempt in range(4):
        task = post("claim", visual_policy=pf.VISUAL, skill_only=True)["task"]
        assert task["slot"] == 1 and task.get("recovery_attempt", 0) == attempt
        assert "source_reference" not in task
        report = dispatched(post, db, t, task, "sg-"+str(attempt)*40)
        if attempt == 1:
            report["empty_reason"] = "policy"
        assert not post("claim", visual_policy=pf.VISUAL, skill_only=True)["task"]
        if attempt == 3:
            with pytest.raises(HTTPException) as exc:
                pf.command(db, device, pf.Command(op="empty_role", **report))
            assert exc.value.detail == "empty_retry_exhausted"
            db.rollback()
            break
        assert post("empty_role", **report)["attempt"] == attempt+1
        assert not post("claim", visual_policy=pf.VISUAL)["task"]
        with pytest.raises(HTTPException):
            pf.command(db, device, pf.Command(op="empty_role", **report))
        db.rollback()
    assert len(pf.slot_dispatches(db, t, job.entity_id, 1)) == 4
    assert db.query(pf.Image).count() == 0


def test_empty_must_be_bound_and_settled(scenario, monkeypatch, tmp_path):
    post, db, device, job = setup(scenario, monkeypatch, tmp_path)
    task = post("claim", visual_policy=pf.VISUAL)["task"]
    report = dispatched(post, db, job.tenant_id, task, "sg-"+"d"*40)
    for patch in (dict(ticket="0"*48), dict(child="sg-"+"1"*40), dict(evidence=""),
                  dict(empty_reason=""), dict(skill_only=False)):
        with pytest.raises(HTTPException):
            pf.command(db, device, pf.Command(op="empty_role", **{**report, **patch}))
        db.rollback()
    with monkeypatch.context() as m:
        m.setattr(pf, "render_allowed", lambda *args: false())
        with pytest.raises(HTTPException):
            pf.command(db, device, pf.Command(op="empty_role", **report))
        db.rollback()
    event = db.scalar(pf.rows(job.tenant_id, pf.SEND))
    event.claimed_at = pf.utcnow()
    db.commit()
    with pytest.raises(HTTPException) as exc:
        pf.command(db, device, pf.Command(op="empty_role", **report))
    assert exc.value.detail == "empty_role_not_settled"


def test_late_preview_blocks_repair(scenario, monkeypatch, tmp_path):
    _, db, t, k, plan, receive = prepare(scenario, monkeypatch, tmp_path)
    receive(1)
    d = plan.payload_json
    repair = dict(slot=1, pack=d["pack"], child=d["child"], worker=plan.claimed_by, sends=[d["child"]])
    plan.payload_json = {**d, "empty_repair":repair}
    assert pf.empty_repair(db, plan, 1) is None


def test_repair_preserves_main_and_rejects_same_child(scenario, monkeypatch, tmp_path):
    post, db, device, job = setup(scenario, monkeypatch, tmp_path)
    t = job.tenant_id
    task = post("claim", visual_policy=pf.VISUAL)["task"]
    first = "sg-"+"a"*40
    post("start", child=first, listing=task["listing"], ticket=task["ticket"], visual_policy=pf.VISUAL)
    plan = pf.tracked(db,t,task["listing"])
    d = plan.payload_json
    sha = "9"*64
    plan.payload_json = {**d, "state":"available", "slot":2, "qa":{"1":sha}, "visual_passes":{"1":sha},
                         "saved":{"1":[device.id, d["token_hash"], first, sha]}}
    db.add(pf.Image(tenant_id=t,listing_key=task["listing"],pack_id=task["pack"],slot=1,
        garment_code="C1717",placement=task["placement"],source_sha256=task["source"],
        design_sha256=task["design"],output_sha256=sha,thumbnail_sha256="f"*64,drive_folder_id="a",
        drive_thumbnail_folder_id="b",drive_file_id="c",drive_thumbnail_id="d",
        source_job_id=first,native_width=2000,native_height=2000))
    db.commit()
    second = post("claim", visual_policy=pf.VISUAL)["task"]
    report = dispatched(post, db, t, second, "sg-"+"b"*40)
    post("empty_role", **report)
    retry = post("claim",visual_policy=pf.VISUAL,skill_only=True)["task"]
    assert retry["slot"] == 2 and retry["references"] == {"1":sha}
    args = dict(ticket=retry["ticket"],listing=retry["listing"],visual_policy=pf.VISUAL,skill_only=True)
    with pytest.raises(HTTPException):
        pf.command(db, device, pf.Command(op="start",child=report["child"],**args))
    db.rollback()
    post("start",child="sg-"+"c"*40,**args)
    assert db.query(pf.Image).one().output_sha256 == sha


def test_approved_gallery_finishes_after_empty_macro(scenario, monkeypatch, tmp_path):
    post, db, device, job = setup(scenario, monkeypatch, tmp_path)
    tenant, key = job.tenant_id, job.entity_id
    photos = {}
    claim = dict(visual_policy=pf.VISUAL, skill_only=True)
    for slot in pf.ORDER:
        task = post("claim", **claim)["task"]
        assert task["slot"] == slot
        if slot == 2:
            failed = dispatched(post, db, tenant, task, "sg-"+"e"*40)
            post("empty_role", **failed)
            task = post("claim", **claim)["task"]
            assert task["slot"] == slot and task["recovery_attempt"] == 1
        assert task["references"] == {str(n):photos[n] for n in pf.references(slot)}
        child = "sg-"+pf.proof(f"child-{slot}")[:40]
        post("start", listing=key, ticket=task["ticket"], child=child, **claim)
        digest = photos[slot] = pf.proof(f"approved-{slot}")
        body = dict(listing_id=key, pack_id=task["pack"], slot=slot, garment_code="C1717",
            design_sha256=task["design"], source_sha256=task["source"], placement=task["placement"],
            source_job_id=child, expected_slots=10, sha256=digest, fleet_ticket=task["ticket"],
            fleet_reference_verified=True, visual_check=dict(policy=pf.VISUAL, child=child, slot=slot,
                output=digest, source=task["source"], design=task["design"], status="pass",
                checks=["artwork","scale","position","neckline"]))
        assert pf.upload_check(db,device,body,final=True,native_size=(2000,2000))
        db.add(pf.Image(tenant_id=tenant,listing_key=key,pack_id=task["pack"],slot=slot,
            garment_code="C1717",placement=task["placement"],source_sha256=task["source"],
            design_sha256=task["design"],output_sha256=digest,thumbnail_sha256=pf.proof(digest),
            drive_folder_id="originals",drive_thumbnail_folder_id="thumbs",drive_file_id=f"i-{slot}",
            drive_thumbnail_id=f"t-{slot}",source_job_id=child,native_width=2000,native_height=2000))
        db.commit()
        assert pf.tracked(db,tenant,key).payload_json["state"] == ("complete" if len(photos)==10 else "available")
    assert not post("claim", **claim)["task"]
    assert len(list(db.scalars(pf.rows(tenant,pf.SEND)))) == 11
    assert {i.slot:i.output_sha256 for i in db.query(pf.Image)} == photos
