"""Only independently reconciled quota denials can enter the empty-role path."""
import hashlib

import pytest
from fastapi import HTTPException

from app.modules.etsy_spy import picked_fleet as pf
from test_etsy_spy import scenario
from test_picked_fleet import setup
from test_picked_missing_slots import dispatched


@pytest.mark.parametrize("slot", [2, 4, 5, 7, 10])
def test_scoped_quota_closure(monkeypatch, slot):
    t, key, child, evidence = "creative-assets-prod", "321231", "sg-" + "a"*40, "9"*64
    main = "4"*64
    d = dict(pack="sp-" + "1"*40, slot=slot, design="2"*64, source="3"*64, render_policy=pf.SKILL_ONLY,
             qa={"1": main}, visual_passes={"1": main})
    fingerprint = "|".join([t, key, d["pack"], str(slot), d["design"], d["source"], child, main, evidence])
    assert not pf.quota_closure(t, key, d, child, evidence)
    monkeypatch.setattr(pf, "_QUOTA_CLOSURES", {hashlib.sha256(fingerprint.encode()).hexdigest()})
    assert pf.quota_closure(t, key, d, child, evidence)
    for change in (dict(pack="old"), dict(slot=8), dict(design="6"*64), dict(source="7"*64), dict(slot=9),
                   dict(render_policy=""), dict(qa={}), dict(visual_passes={}),
                   dict(qa={"1": "8"*64}, visual_passes={"1": "8"*64})):
        assert not pf.quota_closure(t, key, {**d, **change}, child, evidence)
    assert not pf.quota_closure("another-tenant", key, d, child, evidence)
    assert not pf.quota_closure(t, "654321", d, child, evidence)
    assert not pf.quota_closure(t, key, d, "sg-" + "b"*40, evidence)
    assert not pf.quota_closure(t, key, d, child, "0"*64)


def test_no_unlisted_quota_replay(scenario, monkeypatch, tmp_path):
    post, db, device, job = setup(scenario, monkeypatch, tmp_path)
    task = post("claim", visual_policy=pf.VISUAL, skill_only=True)["task"]
    report = dispatched(post, db, job.tenant_id, task, "sg-" + "b"*40)
    report["empty_reason"] = "quota_exhausted"
    with pytest.raises(HTTPException) as exc:
        pf.command(db, device, pf.Command(op="empty_role", **report))
    assert exc.value.detail == "quota_receipt_mismatch"
    db.rollback()
    assert not post("claim", visual_policy=pf.VISUAL, skill_only=True)["task"]


def test_quota_handoff_only_excludes_denied_worker_for_one_window():
    from datetime import timedelta
    now = pf.utcnow()
    event = dict(worker="denied", reason="quota_exhausted", at=now.isoformat())
    assert pf.wait_for_another_worker(event, "denied", now)
    assert not pf.wait_for_another_worker(event, "other", now)
    assert not pf.wait_for_another_worker(event, "denied", now + timedelta(minutes=30))
    assert not pf.wait_for_another_worker({**event, "reason": "reference_missing"}, "denied", now)
    assert not pf.wait_for_another_worker(None, "denied", now)
    assert pf.wait_for_another_worker({**event, "at": "bad"}, "denied", now)
