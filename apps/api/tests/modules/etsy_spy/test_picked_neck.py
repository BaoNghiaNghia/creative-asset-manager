"""Exercise the real fleet and private preview transaction on a local test database."""
import base64
from hashlib import sha256
from io import BytesIO
from uuid import uuid4

import pytest
from fastapi import HTTPException
from PIL import Image
from test_etsy_spy import scenario
from test_picked_native_approval import prepare, remote

from app.modules.etsy_spy import internal_review as ir, picked_fleet as pf
from app.modules.etsy_spy import picked_neck as neck, picked_native_approval as auto
from app.modules.etsy_spy.model import EtsySpyAgent


def test_only_a_verified_front_can_replace_a_saved_main(scenario, monkeypatch, tmp_path):
    post, db, tenant, key, plan, receive = prepare(scenario, monkeypatch, tmp_path)
    old = receive(1)
    _, _, first, stamp, _ = auto.inspect(db, tenant, key)
    auto.publish(db, tenant, key, stamp, remote(first))
    d = dict(plan.payload_json)
    d.pop("view", None)
    d.update(render_policy=pf.SKILL_ONLY, state="complete")
    keep = {}
    for n in range(2, 11):
        con = sha256(str(n).encode()).hexdigest()
        child = "sg-" + con[:40]
        keep[n] = con
        d["saved"][str(n)] = [plan.claimed_by, "e"*64, child, con]
        d["qa"][str(n)] = d["visual_passes"][str(n)] = con
        db.add(pf.Image(tenant_id=tenant, listing_key=key, pack_id=d["pack"], slot=n,
            garment_code="C1717", placement=d["placement"], source_sha256=d["source"],
            design_sha256=d["design"], output_sha256=con, thumbnail_sha256="f"*64,
            drive_folder_id="a", drive_thumbnail_folder_id="b", drive_file_id="c"+str(n),
            drive_thumbnail_id="d"+str(n), source_job_id=child, native_width=1254, native_height=1254))
    plan.payload_json = d
    db.commit()
    scope = pf.proof("|".join([key, d["pack"], *d["saved"]["1"][2:]]))
    monkeypatch.setattr(neck, "TENANT", tenant)
    monkeypatch.setattr(neck, "TARGETS", (scope,))
    assert neck.target(tenant, key, d)
    assert not neck.target(tenant, key, dict(d, pack="other"))
    assert not neck.target(tenant, key, dict(d, placement="back"))
    policy = dict(visual_policy=pf.VISUAL, render_policy=pf.SKILL_ONLY, skill_only=True)
    assert post("scan", **policy)["picked"][0][4] == list(range(2, 11))
    older = "sg-" + "d"*40
    pf.record(db, tenant, pf.SEND, older, {"listing":key, "slot":1, "plan":plan.id})
    db.commit()
    assert post("claim", **policy)["task"] is None
    monkeypatch.setattr(neck, "SUPERSEDED", {scope: older})
    t = post("claim", **policy)["task"]
    assert t["slot"] == 1 and t["pack"] == d["pack"] and not t["references"]
    grant = dict(ticket=t["ticket"], listing=key)
    child = "sg-" + "c"*40
    assert older in pf.prior_children(plan)
    post("start", child=child, **grant, **policy)
    post("defer", reason="unconfirmed", **grant)
    agent = db.get(EtsySpyAgent, plan.claimed_by)
    buf = BytesIO()
    Image.new("RGB", (1254, 1254), (10, 20, 30)).save(buf, format="PNG")
    digest = sha256(buf.getvalue()).hexdigest()
    data = dict(kind="picked_preview", listing_id=key, pack_id=t["pack"],
        source_sha256=t["source"], design_sha256=t["design"], garment_code="C1717",
        slot=1, placement=t["placement"], source_job_id=child, fleet_ticket=t["ticket"],
        output_sha256=digest, png_base64=base64.b64encode(buf.getvalue()).decode(),
        review_only=True, print_ready=False)
    proof = dict(policy=neck.POLICY, id=child, listing=key, pack=t["pack"], slot=1,
        placement=t["placement"], design=t["design"], output=digest, blank=neck.BLANK,
        neck=neck.LABEL, review=str(uuid4()), brand="COMFORT COLORS", passed=True)
    for bad in [None, dict(proof, passed=False), dict(proof, brand="Gildan"),
                dict(proof, output=old), dict(proof, id=d["saved"]["1"][2])]:
        with pytest.raises(HTTPException):
            ir.receive(db, agent, {**data, **({"neck_review":bad} if bad else {})})
        db.rollback()
    ir.receive(db, agent, dict(data, neck_review=proof))
    _, _, batch, stamp, _ = auto.inspect(db, tenant, key)
    assert len(batch) == 1 and batch[0][1]["neck_revision"] == scope
    assert plan.payload_json["saved"]["1"][3] == old
    assert auto.publish(db, tenant, key, stamp, remote(batch)) == "complete"
    assert plan.payload_json["neck_previous"]["output_sha256"] == old
    assert plan.payload_json["saved"]["1"][3] == digest
    assert older not in pf.prior_children(plan)
    assert not neck.target(tenant, key, plan.payload_json)
    assert not ir.summaries(db, tenant, [key])
    assert {i.slot:i.output_sha256 for i in db.query(pf.Image)} == {1:digest, **keep}
    assert post("claim", **policy)["task"] is None

def test_existing_preview_and_direct_upload_need_collar_evidence(scenario, monkeypatch, tmp_path):
    _, db, tenant, key, plan, receive = prepare(scenario, monkeypatch, tmp_path)
    digest = receive(1)
    d = plan.payload_json
    monkeypatch.setattr(neck, "TENANT", tenant)
    with pytest.raises(HTTPException) as blocked:
        auto.inspect(db, tenant, key)
    assert "missing_neck_review" in str(blocked.value.detail)
    agent = db.get(EtsySpyAgent, plan.claimed_by)
    with pytest.raises(HTTPException) as direct:
        pf.upload_check(db, agent, dict(listing_id=key, slot=1, pack_id=d["pack"],
            source_sha256=d["source"], design_sha256=d["design"], garment_code="C1717",
            placement=d["placement"], expected_slots=10, sha256=digest, fleet_ticket="0"*48))
    assert "independent_neck_review_required" in str(direct.value.detail)
    assert not db.query(pf.Image).count()
