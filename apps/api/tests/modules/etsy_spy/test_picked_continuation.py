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


def finish_mode(monkeypatch, tenant):
    from app.modules.etsy_spy import picked_backfill
    monkeypatch.setattr(picked_backfill, "TENANT", tenant)
    return picked_backfill


def test_finish_mode_keeps_the_pack_past_review_timeout_and_restart(scenario, monkeypatch, tmp_path):
    post, db, owner, job = competing(scenario, monkeypatch, tmp_path)
    finish_mode(monkeypatch, job.tenant_id)
    task = post("claim", **MODE)["task"]
    child = send_to_review(post, task)
    # The five-minute hint may have expired before upload or approval.
    future = pf.utcnow() + timedelta(hours=2)
    monkeypatch.setattr(pf, "utcnow", lambda: future)
    db.expire_all()
    post("scan", **MODE)
    assert post("claim", **MODE)["reason"] == "awaiting_gallery_approval"
    assert post("claim", listing=OTHER, **MODE)["task"] is None
    assert len(list(db.scalars(pf.rows(job.tenant_id, pf.SEND)))) == 1
    assert approve(db, owner, task, child) == "available"
    follow = post("claim", **MODE)["task"]
    assert (follow["listing"], follow["slot"]) == (task["listing"], 2)
    post("defer", listing=follow["listing"], ticket=follow["ticket"], reason="busy")
    assert post("claim", **MODE)["task"] is None
    monkeypatch.setattr(pf, "utcnow", lambda: future + timedelta(seconds=31))
    retry = post("claim", **MODE)["task"]
    assert retry["pack"] == task["pack"] and retry["slot"] == 2


def test_batch_beats_larger_pack_then_stays_pinned_until_ten(scenario, monkeypatch, tmp_path):
    post, db, owner, job = competing(scenario, monkeypatch, tmp_path)
    # Existing packs before rollout. Older A has two photos and B has one.
    for key in (OTHER, job.entity_id, job.entity_id):
        task = post("claim", listing=key, **MODE)["task"]
        approve(db, owner, task, send_to_review(post, task))
    cohort = finish_mode(monkeypatch, job.tenant_id)
    b = pf.tracked(db, job.tenant_id, OTHER)
    fingerprint = cohort.identity(b)
    monkeypatch.setattr(cohort, "PACKS", frozenset({fingerprint}))
    # Finish the existing selection even though B has priority.
    assert post("claim", listing=OTHER, **MODE)["task"] is None
    for n in pf.ORDER[2:]:
        task = post("claim", **MODE)["task"]
        assert (task["listing"], task["slot"]) == (job.entity_id, n)
        approve(db, owner, task, send_to_review(post, task))
    assert pf.tracked(db, job.tenant_id, job.entity_id).payload_json["state"] == "complete"
    for n in pf.ORDER[1:]:
        task = post("claim", **MODE)["task"]
        assert (task["listing"], task["slot"]) == (OTHER, n)
        assert task["pack"] == b.payload_json["pack"]
        approve(db, owner, task, send_to_review(post, task))
    assert pf.tracked(db, job.tenant_id, OTHER).payload_json["state"] == "complete"
    assert post("claim", **MODE)["task"] is None
    assert db.query(pf.Image).count() == 20
    assert len(list(db.scalars(pf.rows(job.tenant_id, pf.SEND)))) == 20


def test_idle_worker_prefers_exact_batch_over_more_complete_listing(scenario, monkeypatch, tmp_path):
    post, db, owner, job = competing(scenario, monkeypatch, tmp_path)
    for key in (OTHER, job.entity_id, job.entity_id):
        task = post("claim", listing=key, **MODE)["task"]
        approve(db, owner, task, send_to_review(post, task))
    cohort = finish_mode(monkeypatch, job.tenant_id)
    target = pf.tracked(db, job.tenant_id, OTHER)
    monkeypatch.setattr(cohort, "PACKS", frozenset({cohort.identity(target)}))
    saved = dict(target.payload_json)
    for field in ("pack", "picked_at"):
        target.payload_json = {**saved, field: "different"}
        assert not cohort.priority(target)
    target.payload_json = saved
    assert cohort.priority(target)
    post("capacity", availability="quota", retry_seconds=600)
    client = scenario[0]
    peer = client.post(str(client.app.url_path_for("pair_image_agent")), json={"name": "Peer"}).json()
    other = db.get(type(owner), peer["agent_id"])
    pf.command(db, other, pf.Command(op="scan", **MODE))
    db.commit()
    grant = pf.command(db, other, pf.Command(op="claim", **MODE))["task"]
    assert (grant["listing"], grant["slot"]) == (OTHER, 2)
    assert grant["pack"] == saved["pack"]


def test_batch_snapshot_is_distinct_and_scoped():
    from app.modules.etsy_spy import picked_backfill as cohort
    assert len(cohort.PACKS) == 42 and all(pf.SHA.fullmatch(m) for m in cohort.PACKS)
    assert not cohort.priority(None)


def test_busy_peer_cannot_take_the_next_slot_before_quota_handoff(scenario, monkeypatch, tmp_path):
    post, db, owner, job = competing(scenario, monkeypatch, tmp_path)
    finish_mode(monkeypatch, job.tenant_id)
    task = post("claim", **MODE)["task"]
    approve(db, owner, task, send_to_review(post, task))
    post("capacity", availability="busy")
    client = scenario[0]
    peer = client.post(str(client.app.url_path_for("pair_image_agent")), json={"name": "Peer"}).json()
    other = db.get(type(owner), peer["agent_id"])

    def call(op, **kw):
        response = pf.command(db, other, pf.Command(op=op, **MODE, **kw))
        db.commit()
        return response

    call("scan")
    assert call("claim", listing=job.entity_id)["counts"] == {"continuing_on_peer": 1}
    post("capacity", availability="quota", retry_seconds=600)
    handoff = call("claim")["task"]
    assert handoff["pack"] == task["pack"] and handoff["slot"] == 2
    assert len(list(db.scalars(pf.rows(job.tenant_id, pf.SEND)))) == 1
    post("capacity", availability="ready")
    # The original worker no longer owns the transferred plan.
    assert post("claim", **MODE)["task"]["listing"] == OTHER


def test_no_fallback_on_conflicting_receipt(scenario, monkeypatch, tmp_path):
    post, db, owner, job = competing(scenario, monkeypatch, tmp_path)
    finish_mode(monkeypatch, job.tenant_id)
    task = post("claim", **MODE)["task"]
    approve(db, owner, task, send_to_review(post, task))
    photo = db.query(pf.Image).one()
    photo.output_sha256 = "c"*64
    db.commit()
    blocked = post("claim", **MODE)
    assert blocked["task"] is None and blocked["reason"] == "gallery_blocked"
    assert blocked["counts"] == {"receipt_conflict": 1}
    assert not pf.tracked(db, job.tenant_id, OTHER)


def test_idle_codex_takes_other_pack_while_unconfirmed_send_stays_fenced(scenario, monkeypatch, tmp_path):
    post, db, owner, job = competing(scenario, monkeypatch, tmp_path)
    finish_mode(monkeypatch, job.tenant_id)
    monkeypatch.setattr(pf, "codex_slot", lambda device: "06")
    first = post("claim", **MODE)["task"]
    child = send_to_review(post, first)
    old = pf.tracked(db, job.tenant_id, first["listing"])
    saved = dict(old.payload_json)
    moment = pf.utcnow()
    monkeypatch.setattr(pf, "utcnow", lambda: moment)
    post("capacity", availability="ready")
    assert post("claim", **MODE)["reason"] == "awaiting_gallery_approval"
    moment += timedelta(minutes=31)
    post("scan", **MODE)
    # Stale capacity, an explicit target, or a busy CLI cannot redirect a claim.
    assert post("claim", **MODE)["reason"] == "awaiting_gallery_approval"
    for status in ("busy", "paused", "quota"):
        post("capacity", availability=status)
        assert post("claim", **MODE)["reason"] == "worker_" + status
    post("capacity", availability="ready")
    for target in (first["listing"], OTHER):
        assert post("claim", listing=target, **MODE)["task"] is None
    follow = post("claim", **MODE)["task"]
    assert (follow["listing"], follow["slot"]) == (OTHER, 1)
    assert post("claim", **MODE)["reason"] == "owned_outstanding"
    db.expire_all()
    assert old.payload_json == saved and old.claimed_by == owner.id
    assert len(list(db.scalars(pf.rows(job.tenant_id, pf.SEND)))) == 1
    assert db.query(pf.Image).count() == 0
    # A late original receipt must still work, without stealing the ongoing gallery.
    assert approve(db, owner, first, child) == "available"
    approve(db, owner, follow, send_to_review(post, follow))
    next_role = post("claim", **MODE)["task"]
    assert (next_role["listing"], next_role["slot"]) == (OTHER, 2)
    assert len(list(db.scalars(pf.rows(job.tenant_id, pf.SEND)))) == 2


@pytest.mark.parametrize("blocker", ["preview", "wrong_child", "qa_hold", "missing_send", "not_codex", "no_retry"])
def test_review_yield_fails_closed(scenario, monkeypatch, tmp_path, blocker):
    post, db, owner, job = competing(scenario, monkeypatch, tmp_path)
    finish_mode(monkeypatch, job.tenant_id)
    monkeypatch.setattr(pf, "codex_slot", lambda device: None if blocker == "not_codex" else "03")
    task = post("claim", **MODE)["task"]
    child = send_to_review(post, task)
    row = pf.tracked(db, job.tenant_id, task["listing"])
    if blocker == "preview":
        monkeypatch.setattr(auto, "publish", lambda *args: None)
        approve(db, owner, task, child)
    elif blocker == "wrong_child":
        row.payload_json = {**row.payload_json, "child": "sg-" + "a"*40}
    elif blocker == "qa_hold":
        row.payload_json = {**row.payload_json, "reason": "qa_hold"}
    elif blocker == "missing_send":
        db.delete(db.scalar(pf.rows(job.tenant_id, pf.SEND)))
    elif blocker == "no_retry":
        row.payload_json = {**row.payload_json, "retry_at": 0}
    db.commit()
    later = pf.utcnow() + timedelta(hours=2)
    monkeypatch.setattr(pf, "utcnow", lambda: later)
    post("scan", **MODE)
    post("capacity", availability="ready")
    assert post("claim", **MODE)["reason"] == "awaiting_gallery_approval"
    assert not pf.tracked(db, job.tenant_id, OTHER)
    assert row.payload_json["state"] == "review"
