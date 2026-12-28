import base64
import hashlib
from io import BytesIO

from fastapi import HTTPException
from PIL import Image
import pytest

from test_etsy_spy import scenario
from test_picked_fleet import setup
from app.modules.etsy_spy import internal_review as ir, picked_fleet as pf


def test_picked_hold_private_original_and_replay(scenario, monkeypatch, tmp_path):
    post, db, agent, job = setup(scenario, monkeypatch, tmp_path)
    client, _, principal = scenario
    t = post("claim", visual_policy=pf.VISUAL)["task"]
    child = "sg-" + "2"*40
    grant = dict(listing=job.entity_id, ticket=t["ticket"])
    post("start", child=child, visual_policy=pf.VISUAL, **grant)
    def data(size, color="navy"):
        buf = BytesIO()
        Image.new("RGB", (size, size), color).save(buf, format="PNG")
        return dict(kind="picked_preview", listing_id=t["listing"], pack_id=t["pack"],
            source_sha256=t["source"], design_sha256=t["design"], garment_code="C1717",
            slot=1, placement=t["placement"], source_job_id=child, fleet_ticket=t["ticket"],
            output_sha256=hashlib.sha256(buf.getvalue()).hexdigest(),
            png_base64=base64.b64encode(buf.getvalue()).decode(), review_only=True, print_ready=False)
    body = data(1254)
    def deny(payload, code):
        with pytest.raises(HTTPException) as ex:
            ir.receive(db, agent, payload)
        assert ex.value.status_code == code
    deny(body, 409)
    post("defer", reason="unconfirmed", **grant)
    for field, val in (("source_job_id", "sg-"+"4"*40), ("source_sha256","8"*64),
            ("design_sha256","9"*64), ("slot",2), ("pack_id","sp-"+"9"*40),
            ("placement","back"), ("garment_code","G180"), ("fleet_ticket","5"*48), ("fleet_ticket",None)):
        deny(dict(body, **{field:val}),409)
    for field, val in (("slot",True),("slot",11),("print_ready",True),("review_only",False),
                       ("garment_code","995M"),("source_job_id",None),("png_base64","!")):
        deny(dict(body, **{field:val}),422)
    row = pf.tracked(db, job.tenant_id, job.entity_id)
    before = dict(row.payload_json)
    ack = ir.receive(db, agent, body)
    assert not ack["print_ready"] and not ack["already_saved"]
    assert ir.receive(db, agent, body)["already_saved"]
    deny(data(1254,"red"),409)
    assert row.payload_json == before and db.query(pf.Image).count() == 0
    assert len(list(db.scalars(pf.rows(job.tenant_id,pf.SEND)))) == 1
    saved = db.get(pf.Job,ack["review_id"])
    assert t["ticket"] not in str(saved.payload_json)
    assert ir.summaries(db,job.tenant_id,[job.entity_id])[job.entity_id][0]["kind"] == "picked_preview"
    url = client.app.url_path_for("internal_review_original",review_id=saved.id)
    assert client.get(url).content == base64.b64decode(body["png_base64"])
    principal.active_tenant_id = "not-allowed"
    assert client.get(url).status_code == 404
    principal.active_tenant_id = job.tenant_id
    row.claimed_by = "another-worker"
    db.commit()
    deny(body,409)
    assert client.get(url).status_code == 404
    assert post("claim",listing=t["listing"],visual_policy=pf.VISUAL)["task"] is None


def test_bound_set_reviews_do_not_mutate_dispatch_or_approve(scenario, monkeypatch, tmp_path):
    post, db, agent, job = setup(scenario, monkeypatch, tmp_path)
    t = post("claim", visual_policy=pf.VISUAL)["task"]
    tenant, listing = job.tenant_id, t["listing"]
    child, batch = "sg-"+"2"*40, "set10-"+"3"*40
    grant = dict(listing=listing, ticket=t["ticket"])
    post("start", child=child, visual_policy=pf.VISUAL, **grant)
    post("defer", reason="unconfirmed", **grant)
    plan = pf.tracked(db, tenant, listing)
    dispatch = db.scalar(pf.rows(tenant, pf.SEND).where(pf.Job.entity_id == child))
    main_sha = "5"*64
    plan.payload_json = {**plan.payload_json, "slot":2, "qa":{"1":main_sha},
                         "visual_passes":{"1":main_sha}}
    dispatch.payload_json = {**dispatch.payload_json, "slot":2}
    db.add(pf.Image(tenant_id=tenant, listing_key=listing, pack_id=t["pack"], slot=1,
        garment_code="C1717", placement=t["placement"], source_sha256=t["source"],
        design_sha256=t["design"], output_sha256=main_sha, thumbnail_sha256="f"*64,
        drive_folder_id="a", drive_thumbnail_folder_id="b", drive_file_id="c", drive_thumbnail_id="d"))
    db.commit()
    before = dict(plan.payload_json)

    def make(n, color=None):
        buf = BytesIO()
        Image.new("RGB", (1024,1024), color or (n,70,80)).save(buf, format="PNG")
        return dict(kind="picked_preview", listing_id=listing, pack_id=t["pack"],
            source_sha256=t["source"], design_sha256=t["design"], garment_code="C1717", slot=n,
            placement=t["placement"], source_job_id=f"{batch}-{n:02d}", parent_job_id=child, set_id=batch,
            fleet_ticket=t["ticket"], output_sha256=hashlib.sha256(buf.getvalue()).hexdigest(),
            png_base64=base64.b64encode(buf.getvalue()).decode(), review_only=True, print_ready=False)

    def deny(body, code=409):
        with pytest.raises(HTTPException) as exc:
            ir.receive(db, agent, body)
        assert exc.value.status_code == code

    deny(make(4))
    monkeypatch.setattr(ir, "SET_PILOTS", {hashlib.sha256(f"{batch}|{child}".encode()).hexdigest()})
    deny(make(1),422)
    deny(dict(make(4), slot=6),422)
    deny(dict(make(4), fleet_ticket="x"*48))
    deny(dict(make(4), parent_job_id="sg-"+"9"*40))
    deny(dict(make(4), design_sha256="e"*64))
    deny(make(3),422)
    refs = [make(n)["output_sha256"] for n in range(4,8)]
    card = dict(make(3),source_hashes=refs)
    deny(card)
    for n in (4,5,6,7):
        assert not ir.receive(db,agent,make(n))["already_saved"]
    assert ir.receive(db,agent,make(4))["already_saved"]
    deny(make(4,"red"))
    deny(make(8,(4,70,80)))
    deny(dict(card,source_hashes=refs[::-1]))
    ack = ir.receive(db,agent,card)
    assert not ack["print_ready"]
    import asyncio
    assert asyncio.run(ir.original(db, tenant, ack["review_id"])).body == base64.b64decode(card["png_base64"])
    assert plan.payload_json == before and db.query(pf.Image).count() == 1
    assert len(list(db.scalars(pf.rows(tenant, pf.SEND)))) == 1
