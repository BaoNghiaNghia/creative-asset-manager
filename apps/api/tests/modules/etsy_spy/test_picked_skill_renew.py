import pytest
from fastapi import HTTPException
from test_etsy_spy import scenario
from test_picked_colors import setup
from app.modules.etsy_spy import picked_fleet as pf, listing_images as li
from app.modules.etsy_spy.model import EtsySpyAgent
from app.operations import picked_skill_renew as renewal


def test_rebuild_ten_independent_roles(scenario, monkeypatch, tmp_path):
    post, db, plan, report, original = setup(scenario, monkeypatch, tmp_path)
    t, k = plan.tenant_id, plan.entity_id
    old_child = original.source_job_id
    old_id = (t, k, original.pack_id, 1)
    sha = original.output_sha256
    device = db.get(EtsySpyAgent, plan.claimed_by)
    batch, holds = renewal.inspect_batch(db, t, "partial", {k})
    assert not holds
    proof = renewal.digest([t, batch])
    renewal.install(db, t, batch, proof)
    db.rollback()
    assert pf.snapshot(db, t)[2][k] == [original]
    renewal.install(db, t, batch, proof)
    db.commit()
    assert not pf.snapshot(db, t)[2][k]
    assert li.listing_badges(db, t, {k})[k][0]["count"] == 1
    assert renewal.inspect_batch(db, t, "partial", {k})[0] == {}
    assert post("claim", visual_policy=pf.VISUAL)["task"] is None
    mode = dict(visual_policy=pf.VISUAL, render_policy=pf.SKILL_ONLY, skill_only=True)
    photos = {}
    pack = plan.payload_json["pack"]
    assert pack != original.pack_id
    for n in pf.ORDER:
        task = post("claim", **mode)["task"]
        assert task["pack"] == pack and task["slot"] == n
        assert not {"view", "title", "source_reference"} & task.keys()
        assert task["references"] == {str(j): photos[j] for j in pf.references(n)}
        auth = dict(listing=k, ticket=task["ticket"])
        if n == 1:
            with pytest.raises(HTTPException, match="prior_dispatch"):
                pf.command(db, device, pf.Command(op="start", child=old_child,
                    colors=[{**report, "pack":pack}], **auth, **mode))
            db.rollback()
        child = "sg-" + f"{n:040x}"
        colors = [{**report, "pack":pack, "child":child, "slot":n}]
        post("start", child=child, colors=colors, **mode, **auth)
        with pytest.raises(HTTPException):
            pf.upload_check(db, device, dict(slot=n, listing_id=k, pack_id=original.pack_id, garment_code="C1717",
                source_sha256=task["source"], design_sha256=task["design"], placement=task["placement"]))
        output = photos[n] = f"{n:064x}"
        body = dict(pack_id=pack, listing_id=k, slot=n, source_sha256=task["source"],
            design_sha256=task["design"], placement=task["placement"], expected_slots=10,
            garment_code="C1717", fleet_ticket=task["ticket"], source_job_id=child,
            sha256=output, fleet_reference_verified=True,
            visual_check=dict(policy=pf.VISUAL, child=child, slot=n, output=output, source=task["source"],
                design=task["design"], status="pass", checks=["artwork","scale","position","neckline"]))
        with pytest.raises(HTTPException, match="previous_generation_output"):
            pf.upload_check(db, device, dict(body, sha256=sha))
        assert pf.upload_check(db, device, body, final=True, native_size=(2000,2000))
        db.add(pf.Image(tenant_id=t, listing_key=k, pack_id=pack, slot=n,
            source_sha256=task["source"], design_sha256=task["design"], placement=task["placement"],
            garment_code="C1717", drive_folder_id="f", drive_thumbnail_folder_id="tf", drive_file_id="r",
            drive_thumbnail_id="t", output_sha256=output, thumbnail_sha256="d"*64, source_job_id=child))
        db.commit()
    assert post("claim", **mode)["task"] is None
    assert plan.payload_json["state"] == "complete"
    assert len(list(db.scalars(pf.rows(t, pf.SEND)))) == 11
    assert db.get(pf.Image, old_id).output_sha256 == sha
    assert li._read_galleries(db,t,[k])[0]["total"] == 10
    assert li.listing_badges(db,t,{k})[k][0]["count"] == 10
    assert set(i.pack_id for i in pf.snapshot(db, t)[2][k]) == {pack}


def test_scope_and_changed_receipts(scenario, monkeypatch, tmp_path):
    post, db, plan, report, original = setup(scenario, monkeypatch, tmp_path)
    t, k = plan.tenant_id, plan.entity_id
    assert not renewal.inspect_batch(db, "other", "partial", {k})[0]
    assert not renewal.inspect_batch(db, t, "retired", {k})[0]
    batch, holds = renewal.inspect_batch(db, t, "partial", {k})
    assert batch and not holds
    with pytest.raises(ValueError):
        renewal.install(db, t, batch, "stale")
    plan.payload_json = dict(plan.payload_json, state="started")
    db.commit()
    assert not renewal.inspect_batch(db, t, "partial", {k})[0]
    with pytest.raises(ValueError):
        renewal.install(db, t, batch, renewal.digest([t,batch]))
    db.rollback()
    assert db.get(pf.Image, (t, k, original.pack_id, 1))
    assert not db.scalar(pf.rows(t, pf.HISTORY))


def test_only_retired_generation_can_restart(scenario, monkeypatch, tmp_path):
    from test_picked_fleet import setup as prepare
    post, db, agent, job = prepare(scenario, monkeypatch, tmp_path)
    t, k = job.tenant_id, job.entity_id
    task = post("claim", visual_policy=pf.VISUAL)["task"]
    auth = dict(listing=k, ticket=task["ticket"])
    post("start", visual_policy=pf.VISUAL, child="sg-" + "a"*40, **auth)
    post("defer", reason="unconfirmed", **auth)
    assert not renewal.inspect_batch(db, t, "retired", {k})[0]
    row = pf.tracked(db, t, k)
    pf.record(db, t, "etsy_picked_plan_history", "closed:" + k,
              dict(snapshot=dict(id=row.id, data=row.payload_json)))
    row.payload_json = dict(row.payload_json, reason="operator_retired", child=None, retired="closed")
    db.commit()
    batch, holds = renewal.inspect_batch(db, t, "retired", {k})
    assert not holds
    renewal.install(db, t, batch, renewal.digest([t, batch]))
    db.commit()
    assert row.payload_json["renewal"]["priority"] == 1
    new = post("claim", visual_policy=pf.VISUAL, skill_only=True, render_policy=pf.SKILL_ONLY)["task"]
    assert new["pack"] != task["pack"] and not new["references"] and new["slot"] == 1
    with pytest.raises(HTTPException):
        pf.get_owned(db, agent, k, task["ticket"])
