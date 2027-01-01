"""No external calls or customer artwork."""
from types import SimpleNamespace as Row

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from test_etsy_spy import scenario
from test_picked_native_approval import prepare, remote
from test_sms_picked_ten import fixture, project, snapshot, links, OPTS, SHADES, inc
from app.modules.etsy_spy import picked_native_approval as au, print_review as pr
from app.modules.etsy_spy import sms_picked_ten as ten, picked_fleet as pf


def sample(*sides):
    d = dict(job="j", asset="a0", source="c"*64, design="0"*64,
             pack="p", placement=sides[0], qa={"1":"f"*64}, picked_at="date")
    assets = [dict(id="a"+str(i), output_sha256=str(i)*64, source_sha256=d["source"],
                   position=s, position_verified=True, variant=1) for i,s in enumerate(sides)]
    return d, Row(id="j", status="completed", cancellation_requested=False, tenant_id="t",
                  entity_id="l", payload_json={"design_assets":assets})


def confirm(d, job, selected, photos):
    a = pr.inspect("t", "l", d, job)
    return {**d, pr.KEY:dict(scope=a["scope"], checked=True, choice="confirm",
                             positions=selected, photos=photos)}


@pytest.mark.parametrize("sides", [("front","back"), ("back","front"), ("left_chest","right_sleeve")])
def test_two_sided_needs_confirmed_variant_and_distinct_product_photos(sides,monkeypatch):
    d,j = sample(*sides)
    monkeypatch.setattr(pr,"stock_pass",lambda *_:True)
    a = pr.inspect("t","l",d,j)
    assert not a["ready"] and a["count"]==2
    sel = ["a0","a1"]
    photos = {v:str(i+4)*64 for i,v in enumerate(pr.photo_order(a["views"]))}
    assert not pr.confirmable(a["views"],sel,{},sides[0])
    assert not pr.confirmable(a["views"],sel,dict.fromkeys(photos,"e"*64),sides[0])
    approved = confirm(d,j,sel,photos)
    assert pr.inspect("t","l",approved,j)["ready"]
    for field in ("source","job","pack","asset","design","picked_at","garment_code","placement"):
        assert not pr.inspect("t","l",{**approved,field:"other"},j)["ready"]
    assert not pr.inspect("t","l",{**approved,"qa":{"1":"7"*64}},j)["ready"]
    assert not pr.inspect("other","l",approved,j)["ready"]
    assert not pr.inspect("t","another",approved,j)["ready"]
    for i,row in enumerate(j.payload_json["design_assets"]):
        row["inventory_v3"]={"garment_group_id":str(i)}
    assert not pr.confirmable(pr.inventory(d,j),sel,photos,sides[0])


def test_back_default_receipt_cannot_approve_missing_text():
    d,j = sample("back")
    d.update(gallery_approvals={"1":{"mode":"default_approval","sha":"f"*64}})
    assert not pr.inspect("t","l",d,j)["ready"]
    assert not pr.inspect("t","l",confirm(d,j,["a0"],{}),j)["ready"]
    ok = confirm(d,j,["a0"],{"front":"a"*64,"back":"b"*64})
    assert pr.inspect("t","l",ok,j)["ready"]
    j.cancellation_requested=True
    assert not pr.inspect("t","l",ok,j)["ready"]


def test_risk_cannot_auto_pass(monkeypatch):
    d,j=sample("front")
    monkeypatch.setattr(pr,"stock_pass",lambda *_:True)
    assert pr.inspect("t","l",d,j)["ready"]
    assert not pr.inspect("t","l",dict(d,print_risk="low_contrast"),j)["ready"]
    with pytest.raises(ValidationError):
        pr.Decision(choice="confirm",version="a"*64,checked="true")


def test_color_follows_file_through_two_batches():
    rows,d=fixture()
    d.update(_draft_order=list(ten.DRAFT_ORDER),_print_status={"ready":True})
    p=project(rows,d)
    state=None
    live=snapshot()
    for end in (6,10):
        op,before=inc.plan_next(p,state,live,links(rows),**OPTS)
        live=snapshot(end,op["expected_colors"])
        state=inc.record(inc.reserve(before,op),op["operation_id"],live,outcome="applied")
        assert not state["last_warnings"]
    assert [item["slot"] for item in state["received"]] == [1,2,4,5,6,7,8,9,10,3]
    assert live["colors"]==dict(zip(["1","4","5","6","7","8","9"],SHADES))
    assert live["gallery"]==9
    assert inc.plan_next(p,state,live,{},**OPTS)[0]["state"]=="nothing_to_send"
    for change in ({"_manual_photos":True},{"_print_status":{"ready":False}}):
        assert not inc.eligible(project(rows,dict(d,**change)))


def test_operator_with_stale_main_or_wrong_tenant_cannot_decide(scenario,monkeypatch,tmp_path):
    from app.modules.auth_persistence.model import AuthAuditEventModel
    _,db,t,key,plan,receive=prepare(scenario,monkeypatch,tmp_path)
    AuthAuditEventModel.__table__.create(db.get_bind(),checkfirst=True)
    receive(1)
    _,_,batch,stamp,_=au.inspect(db,t,key)
    au.publish(db,t,key,stamp,remote(batch))
    with pytest.raises(HTTPException) as denied:
        pr.review(db,"another",key,"C1717")
    assert denied.value.status_code==404
    audit=pr.review(db,t,key,"C1717")
    assert len(audit["views"])==1
    with pytest.raises(HTTPException):
        pr.review(db,t,key,"C1717",decision=pr.Decision(choice="hold",version="0"*64),actor="user")
    db.rollback()
    hold=pr.Decision(choice="hold",version=audit["version"])
    assert pr.review(db,t,key,"C1717",decision=hold,actor="user")["state"]=="hold"
    with pytest.raises(HTTPException):
        pr.review(db,t,key,"C1717",decision=hold,actor="user")
    db.rollback()
    audit=pr.review(db,t,key,"C1717")
    decision=pr.Decision(choice="confirm",version=audit["version"],positions=audit["selected"],checked=True)
    assert pr.review(db,t,key,"C1717",decision=decision,actor="user")["ready"]
    assert not plan.payload_json["print_pending"]


def test_unproved_main_releases_worker_and_blocks_next_role(scenario,monkeypatch,tmp_path):
    post,db,t,key,plan,receive=prepare(scenario,monkeypatch,tmp_path)
    monkeypatch.setattr(pr,"TENANT",t)
    receive(1)
    _,_,batch,stamp,_=au.inspect(db,t,key)
    au.publish(db,t,key,stamp,remote(batch))
    assert plan.payload_json["print_pending"]
    assert plan.payload_json["gallery_approvals"]["1"]["mode"]=="print_review_required"
    assert not au.approved_keys(db,t,[key])
    assert post("claim",visual_policy=pf.VISUAL)["task"] is None
    assert pf.assigned_gallery(Row(payload_json={"active_gallery":{
        "listing":key,"pack":plan.payload_json["pack"],"plan":plan.id}},
        tenant_id=t,entity_id=plan.claimed_by),{key:plan}) is None
    assert not pr.video_ready(db,t,key,plan.payload_json)


def test_no_implicit_pairing_across_unlabelled_variants(monkeypatch):
    d, job = sample("front", "back")
    job.payload_json["design_assets"][1]["variant"] = 2
    assert not pr.confirmable(pr.inventory(d, job), ["a0", "a1"],
                              {"front": "3"*64, "back": "4"*64}, "front")
    monkeypatch.setattr(pr, "stock_pass", lambda *_: True)
    d, job = sample("front", "front")
    assert "multiple_variants" in pr.inspect("t", "l", d, job)["reasons"]
    assert not pr.inspect("t", "l", d, job)["ready"]
    d, job = sample("back")
    assert not pr.inspect("t", "l", d, job)["ready"]


def test_no_ungated_sms_projection_in_rollout(monkeypatch):
    rows, d = fixture()
    monkeypatch.setattr(pr, "TENANT", rows[0].tenant_id)
    assert not inc.eligible(project(rows, d))
    assert inc.eligible(project(rows, dict(d, _print_status={"ready": True})))


def test_invalid_metadata_cannot_break_an_entire_picked_page():
    d, job = sample("front")
    job.payload_json["design_assets"][0]["inventory_v3"] = {"set_id": ["bad"]}
    assert not pr.inspect("t", "l", d, job)["ready"]
