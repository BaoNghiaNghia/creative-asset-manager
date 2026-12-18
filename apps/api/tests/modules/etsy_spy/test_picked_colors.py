from types import SimpleNamespace
import pytest
from pydantic import ValidationError

from test_etsy_spy import scenario
from test_picked_native_approval import prepare, remote
from app.modules.etsy_spy import picked_fleet as pf, picked_native_approval as auto
from app.modules.etsy_spy import picked_colors as pc, sms_color_v3 as sms, listing_images as li
from app.modules.etsy_spy.sms_mockup_sync import row_metadata

SHADES = ["Moss", "Brick", "Grey", "Pepper", "Blue Jean", "Sandstone", "Bay"]


def setup(scenario, monkeypatch, tmp_path):
    post, db, t, k, plan, receive = prepare(scenario, monkeypatch, tmp_path)
    receive(1)
    _, _, batch, stamp, _ = auto.inspect(db, t, k)
    auto.publish(db, t, k, stamp, remote(batch))
    d = plan.payload_json
    report = dict(listing=k, pack=d["pack"], design=d["design"], source=d["source"],
                  placement=d["placement"], slot=1, child=d["saved"]["1"][2],
                  revision="SKILL_PLAN_C1717_ART_V2", plan_sha="f"*64, shades=SHADES)
    return post, db, plan, report, db.get(pf.Image, (t, k, d["pack"], 1))


def test_preview_backfill_replay_and_next_roles(scenario, monkeypatch, tmp_path):
    post, db, plan, report, row = setup(scenario, monkeypatch, tmp_path)
    before = dict(plan.payload_json)
    assert post("colors", colors=[report])["results"] == ["would_save"]
    assert row.sms_color_metadata is None and plan.payload_json == before
    r = post("colors", colors=[report], apply_colors=True)
    assert r["results"] == ["saved"] and r["sms_written"] is False
    assert post("colors", colors=[report], apply_colors=True)["results"] == ["unchanged"]
    assert {k:v for k,v in plan.payload_json.items() if k!=pc.KEY} == before
    assert sms.display(row)["name"] == "Moss"
    assert sms.display(row)["status"] == "planned"
    assert row_metadata(row) is None and sms.base_metadata(row.sms_color_metadata) is None
    assert li.listing_badges(db, row.tenant_id, {row.listing_key})[row.listing_key][0]["mainColorDisplay"]["name"] == "Moss"
    next_role = post("claim", visual_policy=pf.VISUAL)["task"]
    assert next_role["slot"] == 2
    db.refresh(row)  # The preceding claim committed and expired the ORM instance.
    for slot, name in enumerate(["Moss","Moss",None,"Moss",*SHADES[1:]], 1):
        image = SimpleNamespace(**{k:v for k,v in vars(row).items() if not k.startswith("_")})
        image.slot, image.sms_color_metadata = slot, None
        assert pc.enrich(image, plan.payload_json) == "saved"
        assert sms.display(image)["name"] == name
        if slot == 3:
            assert sms.display(image)["status"] == "not_applicable"
            with pytest.raises(ValueError):
                sms.set_assignment(image, "Moss")
        image.output_sha256 = "c"*64
        assert pc.observed_plan(image) is None
    sms.set_assignment(row, "Ivory")
    db.commit()
    assert post("colors", colors=[report], apply_colors=True)["results"] == ["unchanged"]
    assert sms.display(row)["name"] == "Ivory" and sms.display(row)["status"] == "verified"


def test_scope_and_evidence(scenario, monkeypatch, tmp_path):
    post, db, plan, report, row = setup(scenario, monkeypatch, tmp_path)
    for fields, expected in [
        (dict(shades=["Moss"]*7), "invalid"), (dict(shades=["Unknown",*SHADES[1:]]), "invalid"),
        (dict(child="sg-"+"a"*40), "unavailable"), (dict(slot=2), "unavailable"),
        (dict(design="d"*64), "unavailable"), (dict(source="e"*64), "unavailable"),
        (dict(pack="sp-"+"b"*40), "unavailable")]:
        assert post("colors", colors=[{**report, **fields}], apply_colors=True)["results"] == [expected]
    for who in [SimpleNamespace(tenant_id="other", id=plan.claimed_by),
                SimpleNamespace(tenant_id=row.tenant_id, id="wrong")]:
        assert pc.reconcile(db, who, pc.Report(**report), True) == "unavailable"
    with pytest.raises(ValidationError):
        pf.Command(op="colors", colors=[report]*13)
    assert not row.sms_color_metadata and pc.KEY not in plan.payload_json
    row.output_sha256 = "a"*64
    db.commit()
    assert post("colors", colors=[report], apply_colors=True)["results"] == ["stale"]
    assert pc.KEY not in plan.payload_json

def test_start_binds_palette_and_rejects_switch(scenario, monkeypatch, tmp_path):
    from test_picked_fleet import setup as prepare_fleet
    from fastapi import HTTPException
    post, db, agent, job = prepare_fleet(scenario, monkeypatch, tmp_path)
    t = post("claim", visual_policy=pf.VISUAL)["task"]
    assert t["color_schema"] == pc.SCHEMA
    child = "sg-" + "c"*40
    identity = {k:t[k] for k in ("listing","pack","source","design","slot","placement")}
    report = dict(**identity, child=child, revision="SKILL_PLAN_C1717_ART_V2",
                  plan_sha="a"*64, shades=SHADES)
    payload = dict(listing=t["listing"], ticket=t["ticket"], visual_policy=pf.VISUAL,
                   child=child, colors=[report])
    assert post("start", **payload)["task"]["state"] == "started"
    plan = pf.tracked(db, agent.tenant_id, job.entity_id)
    assert plan.payload_json[pc.KEY]["shades"] == SHADES
    assert post("start", **payload)["task"]["child"] == child
    for changes in [dict(shades=list(reversed(SHADES))), dict(shades=["Moss"]*7),
                    dict(slot=3), dict(child="sg-"+"e"*40)]:
        with pytest.raises(HTTPException):
            pc.bind_start(agent.tenant_id, t["listing"], dict(plan.payload_json), child,
                          pc.Report(**{**report, **changes}))


def test_slot_map_rejects_old_roles():
    assert [pc.swatch(n,SHADES)["name"] for n in range(1,11)] == [
        "Moss","Moss",None,"Moss",*SHADES[1:]]
    for slot in (True,0,11,12,13):
        with pytest.raises(ValueError):
            pc.swatch(slot,SHADES)
    with pytest.raises(ValueError):
        pc.swatch(1,[*SHADES,"Ivory","Black"])



def test_ten_roles_require_bound_colors_for_completion():
    images = [SimpleNamespace(slot=n, output_sha256=str(n)) for n in range(1,11) if n != 3]
    qa = {str(n): str(n) for n in range(1,11)}
    d = {"require_ten_colors":True}
    assert pf.receipt_state(d, images, 3, "3", qa) == "review"
    d[pc.KEY] = {"shades":SHADES}
    assert pf.receipt_state(d, images, 3, "3", qa) == "complete"
    assert pf.receipt_state(d, images, 3, "3", {}) == "review"


def test_native_publish_uses_bound_palette(scenario, monkeypatch, tmp_path):
    post, db, t, k, plan, receive = prepare(scenario, monkeypatch, tmp_path)
    d = dict(plan.payload_json)
    report = pc.Report(listing=k, pack=d["pack"], design=d["design"], source=d["source"],
                       placement=d["placement"], slot=1, child=d["child"],
                       revision="SKILL_PLAN_C1717_ART_V2", plan_sha="f"*64, shades=SHADES)
    pc.bind_start(t, k, d, d["child"], report)
    d["require_ten_colors"] = True
    plan.payload_json = d
    db.commit()
    receive(1)
    _, _, batch, stamp, _ = auto.inspect(db, t, k)
    auto.publish(db, t, k, stamp, remote(batch))
    row = db.get(pf.Image, (t, k, d["pack"], 1))
    assert pc.observed_plan(row)["color_name"] == "Moss"
    assert sms.display(row)["status"] == "planned"
    assert not row_metadata(row)
