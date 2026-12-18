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
    for attempt in range(3):
        task = post("claim", visual_policy=pf.VISUAL, skill_only=True)["task"]
        assert task["slot"] == 1 and task.get("recovery_attempt", 0) == attempt
        assert "source_reference" not in task
        report = dispatched(post, db, t, task, "sg-"+str(attempt)*40)
        assert not post("claim", visual_policy=pf.VISUAL, skill_only=True)["task"]
        if attempt == 2:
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
    assert len(pf.slot_dispatches(db, t, job.entity_id, 1)) == 3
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
