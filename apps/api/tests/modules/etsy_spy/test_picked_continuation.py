"""Exercise automatic Picked claims against competing listings, without a live renderer."""
import base64
import hashlib
from datetime import timedelta
from io import BytesIO

import pytest
from PIL import Image

from test_etsy_spy import scenario
from test_picked_fleet import setup
from test_picked_native_approval import remote
from app.modules.etsy_spy import internal_review as ir, picked_fleet as pf
from app.modules.etsy_spy import picked_native_approval as auto

MODE = dict(visual_policy=pf.VISUAL, render_policy=pf.SKILL_ONLY, skill_only=True,
            anchor_version=pf.anchor.VERSION)
OTHER = "2345678910"


def competing(scenario, monkeypatch, tmp_path):
    post, db, owner, job = setup(scenario, monkeypatch, tmp_path)
    monkeypatch.setattr(auto, "TENANT", job.tenant_id)
    monkeypatch.setenv("CAM_PICKED_NATIVE_AUTO", "1")
    db.add(pf.Picked(tenant_id=job.tenant_id, listing_key=OTHER))
    db.add(pf.Job(tenant_id=job.tenant_id, job_type=job.job_type, entity_type=job.entity_type,
                  entity_id=OTHER, provider_key="windows_image_agent", status="completed",
                  idempotency_key="second-design", payload_json=dict(job.payload_json)))
    db.commit()
    post("scan", **MODE)
    return post, db, owner, job


def send_to_review(post, task):
    child = "sg-" + pf.proof(f"{task['listing']}-{task['slot']}")[:40]
    report = {k: task[k] for k in ("listing", "pack", "design", "source", "placement", "slot")}
    report.update(revision="SKILL_PLAN_C1717_ART_V2", child=child, plan_sha="e"*64,
                  shades=list(pf.anchor.AVAILABLE))
    key = dict(ticket=task["ticket"], listing=task["listing"])
    post("start", **key, child=child, colors=[report], **MODE)
    post("defer", **key, reason="unconfirmed")
    return child


def approve(db, owner, task, child):
    tenant, key, slot = owner.tenant_id, task["listing"], task["slot"]
    buf = BytesIO()
    Image.new("RGB", (1254, 1254), (slot, 40, 90)).save(buf, format="PNG")
    png = buf.getvalue()
    ir.receive(db, owner, dict(kind="picked_preview", listing_id=key, pack_id=task["pack"],
        source_sha256=task["source"], design_sha256=task["design"], garment_code="C1717",
        slot=slot, placement=task["placement"], source_job_id=child, fleet_ticket=task["ticket"],
        output_sha256=hashlib.sha256(png).hexdigest(), png_base64=base64.b64encode(png).decode(),
        review_only=True, print_ready=False))
    db.commit()
    _, _, batch, stamp, _ = auto.inspect(db, tenant, key)
    return auto.publish(db, tenant, key, stamp, remote(batch))


def test_wait_then_finish_all_ten_before_moving_on(scenario, monkeypatch, tmp_path):
    post, db, owner, job = competing(scenario, monkeypatch, tmp_path)
    key = job.entity_id
    for index, slot in enumerate(pf.ORDER, 1):
        task = post("claim", **MODE)["task"]
        assert (task["listing"], task["slot"]) == (key, slot)
        child = send_to_review(post, task)
        post("scan", **MODE)
        result = post("claim", **MODE)
        assert result["task"] is None and result["reason"] == "awaiting_gallery_approval"
        assert len(list(db.scalars(pf.rows(job.tenant_id, pf.SEND)))) == index
        assert approve(db, owner, task, child) == ("complete" if index == 10 else "available")
    assert {i.slot for i in db.query(pf.Image).filter_by(listing_key=key)} == set(range(1, 11))
    assert post("claim", **MODE)["task"]["listing"] == OTHER


def test_review_wait_expires_without_resending_or_faking_approval(scenario, monkeypatch, tmp_path):
    post, db, owner, job = competing(scenario, monkeypatch, tmp_path)
    task = post("claim", **MODE)["task"]
    child = send_to_review(post, task)
    now = pf.utcnow()
    monkeypatch.setattr(pf, "utcnow", lambda: now + timedelta(seconds=240))
    post("scan", **MODE)
    assert post("claim", **MODE)["task"] is None
    monkeypatch.setattr(pf, "utcnow", lambda: now + timedelta(seconds=301))
    post("scan", **MODE)
    assert post("claim", **MODE)["task"]["listing"] == OTHER
    plan = pf.tracked(db, job.tenant_id, task["listing"]).payload_json
    assert plan["state"] == "review" and plan["child"] == child
    assert db.query(pf.Image).count() == 0
    assert len(list(db.scalars(pf.rows(job.tenant_id, pf.SEND)))) == 1


def test_fresh_owner_continues_but_quota_releases_next_slot(scenario, monkeypatch, tmp_path):
    post, db, owner, job = competing(scenario, monkeypatch, tmp_path)
    client = scenario[0]
    peer = client.post(str(client.app.url_path_for("pair_image_agent")), json={"name": "Peer"}).json()
    other = db.get(type(owner), peer["agent_id"])

    def call(op, **params):
        result = pf.command(db, other, pf.Command(op=op, **MODE, **params))
        db.commit()
        return result

    call("scan")
    task = post("claim", listing=OTHER, **MODE)["task"]
    approve(db, owner, task, send_to_review(post, task))
    # Peer starts its own pack even though the first worker just saved a photo.
    rival = call("claim")["task"]
    assert rival["listing"] == job.entity_id
    post("capacity", availability="quota", retry_seconds=600)
    assert post("claim", **MODE)["reason"] == "worker_quota"
    call("defer", listing=rival["listing"], ticket=rival["ticket"], reason="qa_hold")
    handoff = call("claim")["task"]
    assert handoff["listing"] == OTHER and handoff["slot"] == 2
    assert handoff["pack"] == task["pack"] and handoff["ticket"] != task["ticket"]


def test_targeted_claim_and_disabled_approval_do_not_wait(scenario, monkeypatch, tmp_path):
    post, db, owner, job = competing(scenario, monkeypatch, tmp_path)
    task = post("claim", **MODE)["task"]
    send_to_review(post, task)
    assert post("claim", listing=task["listing"], **MODE)["task"] is None
    monkeypatch.setenv("CAM_PICKED_NATIVE_AUTO", "0")
    assert post("claim", **MODE)["task"]["listing"] == OTHER


def test_keep_own_listing_over_an_older_partial_pack(scenario, monkeypatch, tmp_path):
    post, db, owner, job = competing(scenario, monkeypatch, tmp_path)
    # Both sets are ready for slot 2. The most recent grant, not the age of
    # the Picked row, determines which one this worker should finish.
    for key in (job.entity_id, OTHER):
        task = post("claim", listing=key, **MODE)["task"]
        approve(db, owner, task, send_to_review(post, task))
    db.expire_all()
    post("scan", **MODE)
    follow = post("claim", **MODE)["task"]
    assert (follow["listing"], follow["slot"]) == (OTHER, 2)


@pytest.mark.parametrize("change", ["pack", "child", "worker", "expired"])
def test_old_preferences_cannot_hold_a_changed_grant(change):
    from types import SimpleNamespace

    now = pf.utcnow()
    hint = dict(listing=OTHER, pack="A", child="B", until=now.timestamp() + 60)
    worker = SimpleNamespace(entity_id="owner", payload_json={"continuation": hint})
    data = dict(pack="A", child="B", render_policy=pf.SKILL_ONLY, state="available")
    plan = SimpleNamespace(entity_id=OTHER, claimed_by="owner", payload_json=data)
    assert pf.continuation(worker, {OTHER: plan}, now) == OTHER
    if change == "worker":
        plan.claimed_by = "peer"
    elif change == "expired":
        now += timedelta(seconds=60)
    else:
        data[change] = "new"
    assert pf.continuation(worker, {OTHER: plan}, now) is None
