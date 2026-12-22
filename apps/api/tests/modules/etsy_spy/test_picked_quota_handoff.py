from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.modules.etsy_spy import picked_fleet as pf
from test_etsy_spy import scenario
from test_picked_fleet import setup


def sample():
    d = dict(pack="sp-"+"a"*40, slot=3, design="2"*64, source="3"*64, placement="front",
             render_policy=pf.SKILL_ONLY, visual_policy=pf.VISUAL, qa={"1": "4"*64}, visual_passes={"1": "4"*64})
    repair = dict(pack=d["pack"], slot=3, child="sg-"+"f"*40, worker="origin",
                  sends=["sg-"+"f"*40], signal="CAM_limited", evidence="b"*64)
    return SimpleNamespace(tenant_id="creative-assets-prod", entity_id="123456", payload_json=d), repair


def test_two_observations_expire_or_restart_on_change(monkeypatch):
    row, r = sample()
    now = pf.utcnow()
    assert not pf.observe_quota(row, r, now)
    assert not pf.observe_quota(row, r, now+timedelta(seconds=59))
    assert pf.observe_quota(row, r, now+timedelta(seconds=61))
    for k, v in [("child", "new"), ("worker", "new"), ("evidence", "c"*64), ("sends", ["other"])]:
        assert not pf.observe_quota(row, {**r, k:v}, now+timedelta(seconds=65))
    assert not pf.observe_quota(row, r, now+timedelta(hours=1))
    monkeypatch.setenv("CAM_PICKED_QUOTA_HANDOFF", "0")
    with pytest.raises(HTTPException):
        pf.observe_quota(row, r, now+timedelta(hours=1, minutes=2))


@pytest.mark.parametrize("slot", pf.ORDER)
def test_bound_quota_proof_every_role(slot):
    row, r = sample()
    d = row.payload_json
    d["slot"] = r["slot"] = slot
    if slot == 1:
        d["qa"] = d["visual_passes"] = {}
    def bind(fields, report):
        return pf.quota_binding(row.tenant_id, row.entity_id, fields, report)
    proof = bind(d, r)
    assert proof
    for change in (dict(source="other"), dict(placement="back"), dict(design="other"),
                   dict(pack="other"), dict(render_policy=""), dict(neck_revision=1), dict(legacy_images=True)):
        assert proof != bind({**d, **change}, r)
    for signal in ("timeout", "CAM_internal_error", ""):
        assert not bind(d, {**r, "signal": signal})
    if slot != 1:
        assert not bind({**d, "visual_passes": {}}, r)
    else:
        assert not bind({**d, "saved": {"1": ["x"]}}, r)


def test_owned_quota_report_then_hand_off(scenario, monkeypatch, tmp_path):
    post, db, owner, job = setup(scenario, monkeypatch, tmp_path)
    policy = dict(visual_policy=pf.VISUAL, render_policy=pf.SKILL_ONLY, skill_only=True)
    task = post("claim", **policy)["task"]
    child = "sg-"+"e"*40
    key = dict(listing=task["listing"], ticket=task["ticket"])
    post("start", child=child, **policy, **key)
    post("defer", reason="unconfirmed", **key)
    send = db.scalar(pf.rows(job.tenant_id, pf.SEND))
    send.claimed_at = pf.utcnow() - timedelta(minutes=12)
    db.commit()
    body = dict(child=child, empty_reason="quota_exhausted", evidence="d"*64,
                quota_signal="CAM_limited", **policy, **key)
    with pytest.raises(HTTPException):
        pf.command(db, owner, pf.Command(op="empty_role", **body))
    db.rollback()
    monkeypatch.setattr(pf, "codex_slot", lambda device: "02")
    assert post("empty_role", **body)["observing"]
    assert post("empty_role", **body)["observing"]
    row = pf.tracked(db, job.tenant_id, job.entity_id)
    d = row.payload_json
    assert d["state"] == "review"
    row.payload_json = {**d, "quota_observation": {**d["quota_observation"], "first_at": pf.utcnow().timestamp()-80}}
    db.commit()
    assert post("empty_role", **body)["recorded"]
    repair = pf.empty_repair(db, row, 1)
    assert repair and pf.wait_for_another_worker(repair, owner.id, pf.utcnow())
    assert not pf.wait_for_another_worker(repair, "different-worker", pf.utcnow())
    assert not post("claim", **policy)["task"]
    assert len(pf.slot_dispatches(db, job.tenant_id, job.entity_id, 1)) == 1
    before = dict(row.payload_json)
    row.payload_json = {**before, "design": "c"*64}
    assert not pf.empty_repair(db, row, 1)
    row.payload_json = before
    db.commit()
    client = scenario[0]
    peer = client.post(str(client.app.url_path_for("pair_image_agent")), json={"name": "Peer"}).json()
    other = db.get(type(owner), peer["agent_id"])

    def peer_post(op, **params):
        result = pf.command(db, other, pf.Command(op=op, **params))
        db.commit()
        return result

    peer_post("scan", **policy)
    grant = peer_post("claim", **policy)["task"]
    assert grant["listing"] == task["listing"] and grant["slot"] == 1
    assert grant["recovery_attempt"] == 1 and grant["ticket"] != task["ticket"]
    next_key = dict(listing=grant["listing"], ticket=grant["ticket"])
    next_id = "sg-"+"d"*40
    peer_post("start", child=next_id, **policy, **next_key)
    peer_post("start", child=next_id, **policy, **next_key)
    assert len(pf.slot_dispatches(db, job.tenant_id, job.entity_id, 1)) == 2
    assert not post("claim", **policy)["task"]
