from datetime import timedelta
from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from test_etsy_spy import scenario
from test_image_recovery_review import review_setup
from app.modules.etsy_spy import picked_fleet as pf
from app.modules.etsy_spy.model import EtsySpyAgent
from app.modules.etsy_spy.image_agent import _orchestrator_scope_order

def setup(scenario,monkeypatch,tmp_path):
    monkeypatch.setenv("CAM_ETSY_IMAGE_ORCHESTRATOR_ENABLED","1")
    monkeypatch.setattr("app.modules.etsy_spy.image_agent.design_storage_capacity",lambda: {"ready":True})
    job, key, head = review_setup(scenario,monkeypatch,tmp_path)
    client, db, _ = scenario
    db.info["muse_image_lite_test"]=True
    pf.Deleted.__table__.create(db.get_bind(),checkfirst=True)
    base=str(client.app.url_path_for("picked_fleet_command",agent_id=key))
    def post(op, **kw):
        r=client.post(base,json={"op":op,**kw},headers=head)
        assert r.status_code==200,r.text
        return r.json()
    assert post("scan")["recovery"][0][0]==job.entity_id
    assert post("claim")["task"] is None
    job.payload_json={**job.payload_json, "listing_title":"Sample picked listing", "design_assets":[{
        "id":"1"*24,"position":"front","variant":1,"method":"imagegen",
        "artwork_kind":"native_master_v2","source_sha256":"a"*64,"output_sha256":"b"*64}]}
    db.commit()
    assert post("scan")["picked"][0][3]=="ready"
    return post, db, db.get(EtsySpyAgent,key), job

def test_grant(scenario,monkeypatch,tmp_path):
    post,db,worker,job=setup(scenario,monkeypatch,tmp_path)
    t=post("claim")["task"]
    assert t["slot"]==1 and not t["references"]
    assert post("claim")["reason"]=="owned_outstanding"
    key=dict(ticket=t["ticket"],listing=job.entity_id)
    child="sg-"+"1"*40
    post("start",child=child,**key)
    post("start",child=child,**key)
    assert _orchestrator_scope_order(db,job.tenant_id)[0]=="eligible"
    body=dict(pack_id=t["pack"],listing_id=job.entity_id,slot=1,source_sha256=t["source"],
        design_sha256=t["design"],placement=t["placement"],expected_slots=10,garment_code="C1717",
        fleet_ticket=t["ticket"],source_job_id=child,sha256="f"*64,fleet_reference_verified=True)
    assert pf.upload_check(db,worker,body)
    for field,value in [("slot",2),("source_job_id","sg-"+"2"*40),("fleet_ticket","1"*48),
                        ("design_sha256","5"*64),("expected_slots",13)]:
        with pytest.raises(HTTPException):
            pf.upload_check(db,worker,{**body,field:value})
    db.delete(db.get(pf.Picked,(job.tenant_id,job.entity_id)))
    db.commit()
    with pytest.raises(HTTPException):
        pf.upload_check(db,worker,body,final=True)

def test_order():
    imgs=[]
    for n in pf.ORDER:
        assert pf.choose_slot(imgs)==n
        assert set(pf.references(n))<={i.slot for i in imgs}
        imgs.append(SimpleNamespace(slot=n))
    assert pf.choose_slot(imgs) is None
    assert pf.choose_slot(imgs[:1]+imgs[2:])==2

def test_expire(scenario,monkeypatch,tmp_path):
    post,db,worker,job=setup(scenario,monkeypatch,tmp_path)
    first=post("claim")["task"]
    row=pf.tracked(db,job.tenant_id,job.entity_id)
    row.lease_expires_at=pf.utcnow()-timedelta(seconds=1)
    db.commit()
    second=post("claim")["task"]
    assert first["ticket"]!=second["ticket"] and first["pack"]==second["pack"]
    with pytest.raises(HTTPException):
        pf.get_owned(db,worker,job.entity_id,first["ticket"])
    post("defer",listing=job.entity_id,ticket=second['ticket'],reason="unconfirmed")
    assert post("claim")["task"] is None

def test_cross_profile_and_idempotent_receipt(scenario,monkeypatch,tmp_path):
    post,db,worker,job=setup(scenario,monkeypatch,tmp_path)
    client=scenario[0]
    peer=client.post(str(client.app.url_path_for("pair_image_agent")), json={"name":"Peer"}).json()
    def other(op,**kw):
        return client.post(str(client.app.url_path_for("picked_fleet_command",agent_id=peer["agent_id"])),
           json={"op":op,**kw},headers={"Authorization":"Bearer "+peer["token"]})
    assert other("scan").status_code==200
    a=post("claim")["task"]
    key=dict(listing=a["listing"],ticket=a["ticket"])
    assert other("claim").json()["task"] is None
    assert other("status",**key).status_code==409
    child="sg-"+"2"*40
    post("start",child=child,**key)
    assert other("claim").json()["task"] is None
    body=dict(pack_id=a["pack"],listing_id=a["listing"],slot=1,source_sha256=a["source"],
            design_sha256=a["design"],placement=a["placement"],expected_slots=10,
            garment_code="C1717",fleet_ticket=a["ticket"],source_job_id=child,
            sha256="e"*64,fleet_reference_verified=True)
    assert pf.upload_check(db,worker,body,final=True)
    db.add(pf.Image(tenant_id=job.tenant_id,listing_key=a["listing"],slot=1,pack_id=a["pack"],
        source_sha256=a["source"],design_sha256=a["design"],placement=a["placement"],garment_code="C1717",
        drive_folder_id="f",drive_thumbnail_folder_id="tf",drive_file_id="r",drive_thumbnail_id="t",
        output_sha256="e"*64,thumbnail_sha256="a"*64,source_job_id=child))
    db.commit()
    b=other("claim").json()["task"]
    assert b["slot"]==2 and b["pack"]==a["pack"] and b["references"]=={"1":"e"*64}
    assert pf.upload_check(db,worker,body,final=True)
    assert post("claim")["task"] is None
    assert other("status",**key).status_code==409
    assert other("status",listing=a["listing"],ticket=b["ticket"]).status_code==200

def test_source_change_and_local_fence(scenario, monkeypatch, tmp_path):
    post,db,worker,job=setup(scenario,monkeypatch,tmp_path)
    post("scan",local=[job.entity_id])
    assert post("claim")["task"] is None
    post("scan")
    t=post("claim")["task"]
    job.payload_json={**job.payload_json,"design_assets":[]}
    db.commit()
    with pytest.raises(HTTPException):
        pf.get_owned(db,worker,t["listing"],t["ticket"])

def test_create_missing_job_without_eligible(scenario, monkeypatch, tmp_path):
    post,db,worker,job=setup(scenario,monkeypatch,tmp_path)
    k="7777777766"
    db.add(pf.Picked(tenant_id=job.tenant_id, listing_key=k))
    db.commit()
    monkeypatch.setenv("CAM_ETSY_ELIGIBLE_EXTRACTION_ENABLED","0")
    monkeypatch.setattr(pf,"latest_listing",lambda db,t,k: SimpleNamespace(
        title="Recovered picked listing",listing_key=k,metadata_json={
            "fullImageUrl":"https://i.etsystatic.com/1234/r/il/123456/100000/il_794xN.100000_abcd.jpg"}))
    a=post("scan")
    assert a["enqueued"]==1
    assert post("scan")["enqueued"]==0
    assert len(pf.snapshot(db,job.tenant_id,k)[1][k])==1

def test_terminal_release_requires_verified_current_owner(monkeypatch):
    from app.modules.image_orchestrator import autonomous_pool
    master=dict(job="job",asset="a",design="d",source="s")
    m=SimpleNamespace(status="failed",last_error_code="image_job_attempt_limit",
        cancellation_requested=False,lease_expires_at=None,claimed_by="w",attempt_count=6,
        payload_json=dict(epoch=6,sourceJobId="job",sourceAssetId="a",artworkSha256="d",
                          sourceSha256="s",progress="quarantined",intents={},receipts={}))
    monkeypatch.setattr(autonomous_pool,"verified_terminal_candidate",lambda *a,**kw:None)
    assert not pf.safe_release(None,m,master)
    monkeypatch.setattr(autonomous_pool,"verified_terminal_candidate",lambda *a,**kw:{"completedRoles":[]})
    assert pf.safe_release(None,m,master)
    for guard in ("intents","receipts","activeClaimRequest","providerHold","providerCooldown",
                  "poolStaleReservation","leaseHash","reconciliationRequired","leaseUseObserved"):
        m.payload_json[guard]=True
        assert not pf.safe_release(None,m,master)
        del m.payload_json[guard]
    m.payload_json[pf.FENCE]={"epoch":5,"owner":"w"}
    assert not pf.safe_release(None,m,master,prior=True)
    m.payload_json[pf.FENCE]={"epoch":6,"owner":"w"}
    assert pf.safe_release(None,m,master,prior=True)

def test_legacy_offer_expires_before_confirm(scenario,monkeypatch,tmp_path):
    post,db,worker,job=setup(scenario,monkeypatch,tmp_path)
    key=job.entity_id
    post("scan",local=[key],active=[key])
    offers={key:"b"*64}
    assert post("offer",offers=offers)["confirmed"] is False
    assert pf.legacy_exclusions(db,job.tenant_id,worker.id)=={key}
    from app.modules.etsy_spy.listing_images import read_agent_listing_image_slot_coverage
    monkeypatch.setattr("app.modules.etsy_spy.listing_images.authenticate_agent",lambda *a,**kw:worker)
    snapshot=read_agent_listing_image_slot_coverage(worker.id,db=db)
    assert key not in snapshot["picked_listing_ids"] and snapshot["transferred_count"]==1
    assert post("scan",local=[key],active=[key])["picked"][0][0]==key
    assert post("claim")["task"] is None
    with pytest.raises(HTTPException):
        pf.command(db,worker,pf.Command(op="confirm",offers=offers))
    db.rollback()
    row=db.scalar(pf.rows(job.tenant_id,pf.ROSTER))
    row.payload_json={**row.payload_json,"offered":pf.utcnow().timestamp()-100}
    db.commit()
    assert post("confirm",offers=offers)["confirmed"]
    assert post("claim")["task"]["slot"]==1
    peer=SimpleNamespace(payload_json={"local":[key],"active":[]})
    assert key in pf.legacy_inventory({"a":row,"b":peer})[0]


def test_backlog_interleaves_only_after_real_picked_and_preserves_eligible(scenario, monkeypatch, tmp_path):
    post, db, worker, job = setup(scenario, monkeypatch, tmp_path)
    key = "2345678901"
    db.add(pf.Picked(tenant_id=job.tenant_id, listing_key=key))
    db.add(pf.Job(tenant_id=job.tenant_id, job_type=job.job_type, entity_type=job.entity_type,
                  entity_id=key, provider_key="windows_image_agent", status="pending",
                  idempotency_key="pending-picked", payload_json={}, max_attempts=3))
    db.commit()
    assert post("claim")["reason"] == "picked_extraction"
    job.payload_json = {**job.payload_json, "dispatch_scope":"picked"}
    job.claimed_at = pf.utcnow() - timedelta(hours=1)
    db.commit()
    assert post("claim")["reason"] == "picked_extraction"
    job.claimed_at = pf.utcnow() - timedelta(seconds=2)
    db.commit()
    # No runnable Eligible exists in this fixture. A Picked role can run now.
    grant = post("claim")
    assert grant["task"], grant
    t = grant["task"]
    assert t["listing"] == job.entity_id and t["slot"] == 1
    plan = pf.tracked(db, job.tenant_id, job.entity_id)
    assert not pf.listing_turn_available(db, job.tenant_id, {job.entity_id:plan}, pf.utcnow())
    assert not pf.listing_turn_available(db, "unrelated", {}, pf.utcnow())
    key = dict(ticket=t["ticket"], listing=t["listing"])
    post("start", child="sg-"+"3"*40, **key)
    assert not pf.listing_turn_available(db, job.tenant_id, {}, pf.utcnow())
    post("defer", reason="unconfirmed", **key)
    receipt = post("status", **key)["task"]
    assert receipt["state"] == "review" and receipt["reason"] == "unconfirmed"
    assert receipt["child"] == "sg-"+"3"*40
    with pytest.raises(HTTPException):
        pf.command(db, worker, pf.Command(op="status", listing=t["listing"], ticket="0"*48))
    with pytest.raises(HTTPException):
        pf.command(db, worker, pf.Command(op="start", child="sg-"+"3"*40, **key))
    assert post("claim")["reason"] == "picked_extraction"


def test_fleet_lanes_and_bounded_hint():
    def device(name, tenant="creative-assets-prod"):
        return SimpleNamespace(tenant_id=tenant, name="CAM Image Agent / " + name)
    assert pf.lane(device("DESKTOP-3FR0LF0")) == "listing"
    for n in ("02", "03", "04", "07", "08"):
        worker = device("DESKTOP-KLNUCK8-ChatGPT-" + n)
        assert pf.codex_slot(worker) == n
        assert pf.lane(worker) == "listing"
    for n in ("10", "11"):
        worker = device("DESKTOP-DV7AHB9-ChatGPT-" + n)
        assert pf.codex_slot(worker) == n
        assert pf.lane(worker) == "listing"
    for n in ("05", "06", "09"):
        worker = device("DESKTOP-KLNUCK8-ChatGPT-" + n)
        assert pf.codex_slot(worker) == n
        assert pf.lane(worker) == "shared"
    for n in ("01", "00", "10", "7", "08-extra", "007"):
        assert pf.codex_slot(device("DESKTOP-KLNUCK8-ChatGPT-" + n)) is None
    for n in ("07", "08"):
        other = device("DESKTOP-KLNUCK8-ChatGPT-" + n, "other")
        assert pf.codex_slot(other) is None and pf.lane(other) == "shared"
    assert pf.lane(device("DESKTOP-KLNUCK8-ChatGPT-04", "other")) == "shared"
    assert pf.lane(device("DESKTOP-KLNUCK8-G06-Gemini-Web")) != "listing"
    assert pf.lane(device("DESKTOP-3FR0LF0", "other")) == "shared"
    assert pf.lane(device("Other-ChatGPT-02")) == "shared"
    now = pf.utcnow()
    a = pf.listing_hint({}, now, True)
    assert a["listing_until"] > now.timestamp() + 60
    fresh = pf.listing_hint(a, now + timedelta(seconds=80), True)
    assert fresh["listing_until"] > now.timestamp() + 150
    drained = {"listing_until": 0, "next_window": now.timestamp() + 90}
    assert pf.listing_hint(drained, now, True) == drained
    assert pf.listing_hint(drained, now + timedelta(seconds=95), True)["listing_until"] > now.timestamp() + 155
    assert a["listing_until"] < now.timestamp() + 120
    assert pf.listing_hint(a, now, False)["listing_until"] == 0


def test_slow_role_keeps_next_poll_for_listing_without_replay(scenario, monkeypatch, tmp_path):
    post, db, worker, job = setup(scenario, monkeypatch, tmp_path)
    monkeypatch.setattr(pf, "lane", lambda d: "listing")
    post("scan")
    t = post("claim")["task"]
    key = dict(ticket=t["ticket"], listing=job.entity_id)
    post("start", child="sg-" + "7"*40, **key)
    now = pf.utcnow() + timedelta(minutes=12)
    monkeypatch.setattr(pf, "utcnow", lambda: now)
    post("defer", reason="unconfirmed", **key)
    assert pf.preparing(db, job.tenant_id, worker.id, now + timedelta(seconds=70))
    assert not pf.preparing(db, job.tenant_id, worker.id, now + timedelta(seconds=120))
    post("scan")
    assert not pf.preparing(db, job.tenant_id, worker.id, now)
    assert post("claim")["task"] is None
    assert pf.tracked(db, job.tenant_id, job.entity_id).payload_json["state"] == "review"


def test_three_workers_take_distinct_listings_under_load(scenario, monkeypatch, tmp_path):
    post, db, worker, job = setup(scenario, monkeypatch, tmp_path)
    client = scenario[0]
    ids = [worker.id]
    for name in ("Peer2", "Peer3", "Extraction"):
        ids.append(client.post(str(client.app.url_path_for("pair_image_agent")),
                               json={"name": name}).json()["agent_id"])
    monkeypatch.setattr(pf, "lane", lambda d: "extraction" if d.id == ids[-1] else "listing")
    for k in ("2345678910", "2345678911", "2345678912"):
        db.add(pf.Picked(tenant_id=job.tenant_id, listing_key=k))
        db.add(pf.Job(tenant_id=job.tenant_id, job_type=job.job_type, entity_type=job.entity_type,
                      entity_id=k, provider_key="windows_image_agent", max_attempts=3,
                      idempotency_key="ready-" + k, status="pending" if k.endswith("2") else "completed",
                      payload_json={} if k.endswith("2") else dict(job.payload_json)))
    db.commit()
    def call(i, op, **kw):
        ans = pf.command(db, db.get(EtsySpyAgent, ids[i]), pf.Command(op=op, **kw))
        db.commit()
        return ans
    for i in range(4):
        call(i, "scan")
        assert pf.preparing(db, job.tenant_id, ids[i], pf.utcnow()) == (i < 3)
    assert call(3, "claim")["reason"] == "extraction_only"
    tasks = []
    for i in range(3):
        t = call(i, "claim")["task"]
        assert t and t["slot"] == 1
        tasks.append(t["listing"])
        call(i, "start", child="sg-" + str(i + 1)*40, ticket=t["ticket"], listing=t["listing"])
        assert call(i, "claim")["reason"] == "owned_outstanding"
        assert pf.preparing(db, job.tenant_id, ids[i], pf.utcnow() + timedelta(hours=2))
        assert not pf.preparing(db, "other", ids[i], pf.utcnow())
    assert len(set(tasks)) == 3
    assert _orchestrator_scope_order(db, job.tenant_id)[0] == "eligible"


def test_drain_and_prior_extraction_replay(scenario, monkeypatch, tmp_path):
    post, db, worker, job = setup(scenario, monkeypatch, tmp_path)
    monkeypatch.setattr(pf, "lane", lambda d: "listing")
    post("scan")
    assert pf.preparing(db, job.tenant_id, worker.id, pf.utcnow())
    assert not pf.preparing(db, job.tenant_id, worker.id, pf.utcnow() + timedelta(seconds=150))
    job.status, job.claimed_by = "processing", "etsy-image:" + worker.id
    db.commit()
    assert not pf.preparing(db, job.tenant_id, worker.id, pf.utcnow())
    assert post("claim")["reason"] == "extraction_owned"
    job.status, job.claimed_by = "completed", None
    db.commit()
    post("scan", local=[job.entity_id])
    assert post("claim")["reason"] == "drained"
    assert not pf.preparing(db, job.tenant_id, worker.id, pf.utcnow())


def test_scoped_visual_claim_and_proof(scenario,monkeypatch,tmp_path):
    post,db,worker,job=setup(scenario,monkeypatch,tmp_path)
    url="https://i.etsystatic.com/321/r/il_fullxfull.jpg"
    job.payload_json={**job.payload_json,"source":{"type":"etsy_cdn","url":url}}
    db.commit()
    assert url not in str(post("scan",visual_policy=pf.VISUAL))
    t=post("claim",visual_policy=pf.VISUAL)["task"]
    assert t["source_reference"]=={"url":url,"region":"front","box":None}
    assert t["visual_policy"]==pf.VISUAL and t["main_pass"] is None
    assert url not in str(pf.tracked(db,job.tenant_id,job.entity_id).payload_json)
    key=dict(ticket=t["ticket"],listing=job.entity_id)
    child="sg-"+"1"*40
    with pytest.raises(HTTPException, match="visual_policy_changed"):
        pf.command(db,worker,pf.Command(op="start",child=child,**key))
    assert url not in str(post("start",child=child,visual_policy=pf.VISUAL,**key))
    body=dict(pack_id=t["pack"],listing_id=job.entity_id,slot=1,source_sha256=t["source"],
        design_sha256=t["design"],placement=t["placement"],expected_slots=10,garment_code="C1717",
        fleet_ticket=t["ticket"],source_job_id=child,sha256="f"*64,fleet_reference_verified=True)
    receipt=dict(policy=pf.VISUAL,slot=1,child=child,output=body["sha256"],source=t["source"],
        design=t["design"],status="pass",checks=["artwork","scale","position","neckline"])
    for invalid in [None,{}, {**receipt,"slot":True},*({**receipt,k:v} for k,v in dict(slot=4,child="sg-"+"3"*40,
            output="4"*64,source="8"*64,design="7"*64,status="unverified",checks=["artwork"]).items())]:
        with pytest.raises(HTTPException) as caught:
            pf.upload_check(db,worker,{**body,"visual_check":invalid})
        assert caught.value.detail=="visual_approval_required"
    assert pf.upload_check(db,worker,{**body,"visual_check":receipt},final=True)
    row=pf.tracked(db,job.tenant_id,job.entity_id)
    assert row.payload_json["visual_passes"]=={"1":"f"*64}
    main=[SimpleNamespace(slot=1,output_sha256="f"*64)]
    assert pf.visual_ready(row.payload_json, main, pf.VISUAL)
    assert not pf.visual_ready(row.payload_json, main, "")
    assert not pf.visual_ready({"qa":{"1":"f"*64}}, main, pf.VISUAL)
    assert not pf.visual_ready(row.payload_json,[SimpleNamespace(slot=1,output_sha256="c"*64)],pf.VISUAL)


def test_placement_evidence(scenario,monkeypatch,tmp_path):
    import hashlib,json
    post,db,worker,job=setup(scenario,monkeypatch,tmp_path)
    master,_=pf.design([job])
    for url in ["https://bad.example/x.jpg","https://i.etsystatic.com/x.jpg?query=x","file:///tmp/source"]:
        job.payload_json={**job.payload_json,"source":{"type":"etsy_cdn","url":url}}
        assert pf.placement_photo(job,master)["url"] is None
    assert pf.placement_photo(job,{**master,"source":"e"*64}) is None
    evidence=hashlib.sha256(json.dumps(["cam-design-evidence-v3",master["source"],"front_center",
        [1500,2000,7500,8000]],separators=(",",":")).encode()).hexdigest()
    view=dict(view_id="V01",garment_group_id="G01",set_id=None,view_side="front",
              bbox_normalized=[.15,.2,.75,.8])
    inv=dict(**view,inventory_version=3,listing_type="single_design",artwork_id="D01",ink_variant_id="I01",
             design_evidence_id=evidence,crop_sha256="b"*64,region="front_center",
             crop_bbox_normalized=[0,0,1,1],observations=[dict(**view,observation_id="O01")])
    job.payload_json["design_assets"][0]["inventory_v3"]=inv
    assert pf.placement_photo(job,master)==dict(url=None,region="front_center",box=view["bbox_normalized"])
    inv["region"]="back"
    assert pf.placement_photo(job,master) is None

def test_internal_cutover_never_claims_or_starts(scenario,monkeypatch,tmp_path):
    post,db,worker,job=setup(scenario,monkeypatch,tmp_path)
    monkeypatch.delenv("CAM_C1717_VISUAL_RELEASE",raising=False)
    admission=pf.admission_mode
    prod="creative-assets-prod"
    assert admission(prod,"")=="visual_upgrade_required"
    assert admission(prod,pf.VISUAL)=="internal_only"
    monkeypatch.setattr(pf,"admission_mode",lambda tenant,policy: admission(prod,policy))
    assert post("scan",visual_policy=pf.VISUAL)["admission"]=="internal_only"
    assert post("claim")["reason"]=="visual_upgrade_required"
    assert post("claim",visual_policy=pf.VISUAL)==dict(protocol=pf.PROTOCOL,task=None,reason="internal_only")
    assert pf.tracked(db,job.tenant_id,job.entity_id) is None
    monkeypatch.setenv("CAM_C1717_VISUAL_RELEASE",pf.VISUAL)
    assert post("claim")["reason"]=="visual_upgrade_required"
    t=post("claim",visual_policy=pf.VISUAL)["task"]
    monkeypatch.delenv("CAM_C1717_VISUAL_RELEASE")
    request=pf.Command(op="start",listing=t["listing"],ticket=t["ticket"],
                       child="sg-"+"2"*40,visual_policy=pf.VISUAL)
    with pytest.raises(HTTPException,match="visual_dispatch_disabled"):
        pf.command(db,worker,request)
    assert not db.scalar(pf.rows(job.tenant_id,pf.SEND))
    assert post("defer",listing=t["listing"],ticket=t["ticket"],reason="busy")["task"]["state"]=="deferred"


def test_v4_rejects_changed_placement_and_mixed_card_evidence(scenario,monkeypatch,tmp_path):
    post,db,worker,job=setup(scenario,monkeypatch,tmp_path)
    t=post("claim",visual_policy=pf.VISUAL)["task"]
    row=pf.tracked(db,job.tenant_id,t["listing"])
    row.payload_json={**row.payload_json,"view":{"region":"back","box":None}}
    db.commit()
    with pytest.raises(HTTPException,match="source_view_changed"):
        pf.get_owned(db,worker,t["listing"],t["ticket"])
    photos=[SimpleNamespace(slot=i,output_sha256=str(i)*32) for i in pf.ORDER[:-1]]
    passes={str(i.slot):i.output_sha256 for i in photos}
    data=dict(visual_policy=pf.VISUAL,visual_passes=passes,qa=passes)
    assert pf.visual_ready(data, photos, pf.VISUAL)
    for n in ["1","4","5","6","7"]:
        assert not pf.visual_ready({**data,"visual_passes":{**passes,n:"b"*64}}, photos,pf.VISUAL)
    assert not pf.visual_ready({**data,"visual_policy":""},photos,pf.VISUAL)

def test_empty_handoff_survives_reload_and_recovers_only_unused_lease(scenario,monkeypatch,tmp_path):
    from app.modules.image_orchestrator import worker_driven as wd
    post,db,worker,job=setup(scenario,monkeypatch,tmp_path)
    t,k=job.tenant_id,job.entity_id
    job.payload_json={**job.payload_json,"source":{"type":"etsy_cdn",
        "url":"https://i.etsystatic.com/321/r/il_fullxfull.jpg"}}
    roster=db.scalar(pf.rows(t,pf.ROSTER))
    roster.payload_json={**roster.payload_json,"confirmed":"ok","offers":{k:"b"*64}}
    m=pf.Job(tenant_id=t,entity_id=k,job_type=wd.TYPE,entity_type=wd.ENTITY,
        idempotency_key="recovery-"+k,provider_scope="external",provider_key="windows_image_agent",
        status="retry",payload_json={"epoch":5})
    db.add(m)
    db.commit()
    # The real recovery checks are exercised separately in test_auto_missing_recovery.
    def eligible(db,row,master,*,adopted=False,prior=False):
        f=row.payload_json.get(pf.FENCE,{})
        return (adopted and not f) or bool(prior and prior==f.get("plan"))
    monkeypatch.setattr(pf,"safe_release",eligible)
    assert post("claim")["task"] is None
    first=post("claim",visual_policy=pf.VISUAL)["task"]
    db.expire_all()
    row=pf.tracked(db,t,k)
    assert row.payload_json["handoff"]==m.id and m.payload_json[pf.FENCE]["plan"]==row.id
    assert pf.inspect_plan(db,t,row)==[]
    data=dict(row.payload_json)
    data.pop("handoff")
    row.payload_json=data
    db.commit()
    with pytest.raises(HTTPException,match="muse_conflict"):
        pf.inspect_plan(db,t,row)
    assert post("claim",visual_policy=pf.VISUAL)["task"] is None
    row.lease_expires_at=pf.utcnow()-timedelta(seconds=1)
    row.payload_json={**data,"handoff":"wrong"}
    db.commit()
    assert post("claim",visual_policy=pf.VISUAL)["task"] is None
    row.payload_json=data
    dispatched=pf.record(db,t,pf.SEND,"sg-"+"2"*40,{"listing":k,"slot":1,"plan":row.id})
    db.commit()
    assert post("claim",visual_policy=pf.VISUAL)["task"] is None
    db.delete(dispatched)
    db.commit()
    second=post("claim",visual_policy=pf.VISUAL)["task"]
    assert first["ticket"]!=second["ticket"]
    db.expire_all()
    assert pf.tracked(db,t,k).payload_json["handoff"]==m.id
    assert post("start",listing=k,ticket=second["ticket"],child="sg-"+"1"*40,
                visual_policy=pf.VISUAL)["task"]["state"]=="started"

def test_source_owner_independent_preparation_is_bounded():
    now=pf.utcnow()
    owner=SimpleNamespace(entity_id="original",payload_json={"confirmed":"yes","offers":{"11111":"d"}})
    d=dict(legacy_unsent_transfer=True,visual_policy=pf.VISUAL,handoff="m",state="deferred",
           reason="source_check",slot=1,child=None,design="d",retry_at=now.timestamp()+1680)
    r=SimpleNamespace(entity_id="11111",claimed_by="other",payload_json=d)
    assert pf.source_owner_retry(r,owner,now)
    assert not pf.source_owner_retry(r,owner,now-timedelta(seconds=1))
    for field,value in dict(legacy_unsent_transfer=False,handoff=None,slot=2,design="other",
            child="started",saved={"1":"ok"},state="review",reason="unconfirmed",
            visual_policy="",source_owner_retry=True).items():
        r.payload_json={**d,field:value}
        assert not pf.source_owner_retry(r,owner,now)
    r.payload_json=d
    r.claimed_by=owner.entity_id
    assert not pf.source_owner_retry(r,owner,now)


def test_verified_upscale_listing_fallback(scenario, monkeypatch, tmp_path):
    post, db, worker, job = setup(scenario, monkeypatch, tmp_path)
    original = job.payload_json["design_assets"][0]
    kind = "local_upscale_v1"
    evidence = dict(original_sha256="c"*64, source_width=600, source_height=800,
                    method="alpha_aware_lanczos", source_review_required=False,
                    output_width=1200, output_height=1600)
    upscale = {**original, "artwork_kind":kind, kind:evidence, "position_verified":True}
    def use(*assets):
        job.payload_json = {**job.payload_json, "design_assets":list(assets)}
        db.commit()
        return pf.design([job])[0]

    for change in ({"position_verified":False}, {"position":"unknown"},
                   {"source_sha256":"d"*64}, {"method":"local_layered"},
                   {kind:{**evidence, "source_review_required":True}},
                   {kind:{**evidence, "method":"unknown"}},
                   {kind:{**evidence, "original_sha256":"b"*64}},
                   {kind:{**evidence, "output_width":1199}}):
        assert not use({**upscale, **change})
    second = {**upscale, "id":"2"*24, "output_sha256":"f"*64}
    assert not use(upscale, second)
    assert use(original, second)["asset"] == original["id"]
    assert use(upscale)["design"] == "b"*64
    t = post("claim", visual_policy=pf.VISUAL)["task"]
    assert t["slot"] == 1 and t["design"] == "b"*64 and t["placement"] == "front"
    assert post("claim", visual_policy=pf.VISUAL)["reason"] == "owned_outstanding"
    assert not use({**upscale, kind:{**evidence, "source_review_required":True}})
    with pytest.raises(HTTPException):
        pf.command(db, worker, pf.Command(op="start", listing=job.entity_id, ticket=t["ticket"],
                                        visual_policy=pf.VISUAL, child="sg-"+"9"*40))


def test_four_listing_workers_and_gemini_isolation(scenario, monkeypatch, tmp_path):
    post, db, first, job = setup(scenario, monkeypatch, tmp_path)
    client = scenario[0]
    ids = [first.id]
    for name in ("Peer2", "Peer3", "Peer4", "G06-Gemini-Web"):
        ids.append(client.post(str(client.app.url_path_for("pair_image_agent")),
                               json={"name": name}).json()["agent_id"])
    for i in range(3):
        k = str(3456789010 + i)
        db.add(pf.Picked(tenant_id=job.tenant_id, listing_key=k))
        db.add(pf.Job(tenant_id=job.tenant_id, job_type=job.job_type, entity_type=job.entity_type,
                      entity_id=k, provider_key="windows_image_agent", max_attempts=3,
                      idempotency_key="four-" + k, status="completed", payload_json=dict(job.payload_json)))
    db.commit()
    monkeypatch.setattr(pf, "lane", lambda device: "listing")
    grants = set()
    for uid in ids[:4]:
        device = db.get(EtsySpyAgent, uid)
        pf.command(db, device, pf.Command(op="scan"))
        db.commit()
        task = pf.command(db, device, pf.Command(op="claim"))["task"]
        db.commit()
        assert task["slot"] == 1
        grants.add(task["listing"])
        assert pf.command(db, device, pf.Command(op="claim"))["reason"] == "owned_outstanding"
        db.commit()
    assert len(grants) == 4
    with pytest.raises(HTTPException, match="gemini_extraction_only"):
        pf.command(db, db.get(EtsySpyAgent, ids[4]), pf.Command(op="claim"))


def test_verified_primary_front_only(scenario, monkeypatch, tmp_path):
    post, db, worker, job = setup(scenario, monkeypatch, tmp_path)
    first = dict(job.payload_json["design_assets"][0], position_verified=True)
    other = dict(first, id="2"*24, output_sha256="c"*64, variant=2)
    for change in ({"position_verified":False}, {"position":"unknown"}, {"variant":3},
                   {"position":"back", "variant":1}, {"variant":1}, {"inventory_v3":{"bad":1}}):
        job.payload_json = {**job.payload_json, "design_assets":[{**other, **change}, first]}
        assert pf.design([job])[0] is None
    job.payload_json = {**job.payload_json, "design_assets":[other, first]}
    db.commit()
    assert post("claim")["task"]["design"] == first["output_sha256"]
    assert len(job.payload_json["design_assets"]) == 2


def test_matching_two_sided_reference(monkeypatch):
    front = dict(position="front", variant=1, position_verified=True, source_sha256="a"*64,
                 inventory_v3=dict(garment_group_id="G01", view_side="front", listing_type="two_sided"))
    back = dict(front, position="back", inventory_v3=dict(front["inventory_v3"], view_side="back"))
    assert pf.primary_front([back,front], "a"*64) is None  # Incomplete evidence
    monkeypatch.setattr("app.modules.etsy_spy.design_inventory_v3.validate_design_inventory_v3",
                        lambda value, src, side: value)
    assert pf.primary_front([back,front], "a"*64) is front
    for change in ({"garment_group_id":"G02"}, {"view_side":"front"}, {"set_id":"S01"},
                   {"listing_type":"couple_set"}):
        bad = dict(back, inventory_v3={**back["inventory_v3"], **change})
        assert pf.primary_front([bad,front], "a"*64) is None


def test_async_scan_keeps_loop_available(scenario, monkeypatch, tmp_path):
    import asyncio
    import threading
    post, db, worker, job = setup(scenario, monkeypatch, tmp_path)
    real = pf.command
    proof = []
    def check(db, device, body):
        with pytest.raises(RuntimeError):
            asyncio.get_running_loop()
        proof.append(threading.get_ident())
        return real(db, device, body)
    monkeypatch.setattr(pf, "command", check)
    assert post("scan")["picked"]
    assert len(proof) == 1


def test_fleet_lock_timeout_rolls_back_and_never_grants(monkeypatch):
    from sqlalchemy.exc import OperationalError
    from app.modules.etsy_spy.image_agent import _picked_transaction
    from unittest.mock import Mock
    db = Mock()
    db.get_bind.return_value.dialect.name = "postgresql"
    orig = RuntimeError("lock unavailable")
    orig.sqlstate = "55P03"
    monkeypatch.setattr(pf, "command", Mock(side_effect=OperationalError("lock", {}, orig)))
    with pytest.raises(HTTPException) as e:
        _picked_transaction(db, Mock(), pf.Command(op="claim"))
    assert e.value.status_code == 503 and e.value.headers["Retry-After"] == "3"
    db.rollback.assert_called_once()
    db.commit.assert_not_called()
    assert "SET LOCAL lock_timeout" in str(db.execute.call_args.args[0])
    db.reset_mock()
    monkeypatch.setattr(pf, "command", Mock(side_effect=HTTPException(409, "grant_closed")))
    with pytest.raises(HTTPException) as refused:
        _picked_transaction(db, Mock(), pf.Command(op="claim"))
    assert refused.value.status_code == 409
    db.rollback.assert_called_once()
    db.commit.assert_not_called()


def test_reviewed_legacy_resumes_only_missing_slots(scenario, monkeypatch, tmp_path):
    post, db, worker, job = setup(scenario, monkeypatch, tmp_path)
    t, k = job.tenant_id, job.entity_id
    job.payload_json = {**job.payload_json, "source": {
        "type": "etsy_cdn", "url": "https://i.etsystatic.com/321/r/il_fullxfull.jpg"}}
    image = pf.Image(tenant_id=t, listing_key=k, slot=1, pack_id="sp-"+"d"*40,
        source_sha256="a"*64, design_sha256="b"*64, placement="front", garment_code="C1717",
        drive_folder_id="f", drive_thumbnail_folder_id="tf", drive_file_id="r", drive_thumbnail_id="t",
        output_sha256="e"*64, thumbnail_sha256="f"*64, source_job_id="sg-"+"2"*40)
    db.add(image)
    db.commit()
    assert post("claim", visual_policy=pf.VISUAL)["task"] is None
    master, _ = pf.design([job])
    picked = db.get(pf.Picked, (t, k))
    view = pf.placement_identity(pf.placement_photo(job, master))
    approval = pf.legacy_review_digest(t, k, picked, master, [image], view)
    monkeypatch.setenv("CAM_C1717_REVIEWED_PACKS", approval)
    assert not pf.reviewed_legacy(db, "foreign", k, picked, [job], [image], master)
    assert not pf.reviewed_legacy(db, t, k, picked, [job], [image, image], master)
    image.source_job_id = "sg-"+"4"*40
    db.commit()
    assert post("claim", visual_policy=pf.VISUAL)["task"] is None
    image.source_job_id = "sg-"+"2"*40
    db.commit()
    assert post("claim")["task"] is None
    a = post("claim", visual_policy=pf.VISUAL)["task"]
    assert a["slot"] == 2 and a["pack"] == image.pack_id and a["main_pass"] == image.output_sha256
    assert a["references"] == {"1": image.output_sha256}
    assert post("claim", visual_policy=pf.VISUAL)["reason"] == "owned_outstanding"
    row = pf.tracked(db, t, k)
    assert "1" not in row.payload_json.get("saved", {})
    monkeypatch.delenv("CAM_C1717_REVIEWED_PACKS")
    with pytest.raises(HTTPException, match="gallery_changed"):
        pf.inspect_plan(db, t, row)
    monkeypatch.setenv("CAM_C1717_REVIEWED_PACKS", approval)
    post("start", listing=k, ticket=a["ticket"], visual_policy=pf.VISUAL, child="sg-"+"9"*40)
    assert not pf.reviewed_legacy(db, t, k, picked, [job], [image], master)
    assert db.get(pf.Image, (t, k, image.pack_id, 1)).output_sha256 == "e"*64


def test_legacy_view_requires_exact_source_and_both_verified_inks(monkeypatch):
    src = "1"*64
    front = dict(position="front", variant=1, method="imagegen", position_verified=True,
                 source_sha256=src, id="front-id", output_sha256="2"*64, artwork_kind="native_master_v2")
    back = dict(front, position="back", id="back-id", output_sha256="3"*64)
    assets = [front, back]
    job = SimpleNamespace(tenant_id="tenant", entity_id="12345", id="extraction", status="completed",
                          payload_json={"design_assets": assets, "result": {"source_sha256": src}})
    monkeypatch.setattr(pf, "project_design_assets", lambda job: job.payload_json["design_assets"])
    monkeypatch.setattr(pf, "projection", lambda *_: {"extension_progress":{"expected":2,"accepted":2}})
    assert pf.design([job]) == (None, "master_selection")
    key = pf._legacy_view_key(job, assets, src)
    assert key and key == pf._legacy_view_key(job, assets[::-1], src)
    monkeypatch.setattr(pf, "_REVIEWED_VIEWS", {key: ("back", (.3, .2, .7, .8))})
    master, status = pf.design([job])
    assert status == "ready" and master["asset"] == back["id"]
    assert pf.placement_photo(job, master) == dict(url=None, region="back", box=[.3,.2,.7,.8])
    for attr in ("tenant_id", "entity_id", "id"):
        changed = SimpleNamespace(**{**vars(job), attr: "other"})
        assert pf.reviewed_view(changed, assets, src) is None
    assert pf.reviewed_view(job, assets, "9"*64) is None
    for change in (dict(variant=True), dict(position_verified=False), dict(inventory_v3={}),
                   dict(method="other"), dict(id="other"), dict(output_sha256="7"*64),
                   dict(position="front"), dict(artwork_kind="other")):
        assert pf.reviewed_view(job, [front, dict(back, **change)], src) is None
    for subset in ([front], assets + [back]):
        assert pf.reviewed_view(job, subset, src) is None
    job.payload_json["source_review"] = True
    assert pf.design([job]) == (None, "source_review")

def test_targeted_claim_and_orphan_send(scenario, monkeypatch, tmp_path):
    post, db, worker, job = setup(scenario, monkeypatch, tmp_path)
    assert post("claim", listing="99999999999999999")["task"] is None
    t = post("claim", listing=job.entity_id)["task"]
    assert t["listing"] == job.entity_id
    row = pf.tracked(db, job.tenant_id, job.entity_id)
    row.lease_expires_at = pf.utcnow() - timedelta(seconds=1)
    pf.record(db, job.tenant_id, pf.SEND, "sg-" + "8"*40,
              {"listing": job.entity_id, "slot": 1, "plan": row.id})
    db.commit()
    for kwargs in (dict(listing=job.entity_id), {}):
        denied = post("claim", **kwargs)
        assert denied["task"] is None and denied["counts"]["prior_dispatch"] == 1


@pytest.mark.parametrize("size,preview", [((1254, 1254), False), ((2000, 2200), False),
                                          ((2000, 2000), True)])
def test_native_review_cannot_advance(scenario, monkeypatch, tmp_path, size, preview):
    post, db, worker, job = setup(scenario, monkeypatch, tmp_path)
    t = post("claim")["task"]
    child = "sg-" + "5"*40
    post("start", child=child, listing=job.entity_id, ticket=t["ticket"])
    payload = dict(pack_id=t["pack"], listing_id=job.entity_id, slot=1, source_sha256=t["source"],
                   design_sha256=t["design"], placement=t["placement"], expected_slots=10,
                   garment_code="C1717", fleet_ticket=t["ticket"], source_job_id=child,
                   sha256="f"*64, fleet_reference_verified=True, preview_only=preview)
    assert pf.upload_check(db, worker, payload, final=True, native_size=size)
    d = pf.tracked(db, job.tenant_id, job.entity_id).payload_json
    assert d["state"] == "review" and "1" not in d["qa"] and "1" in d["saved"]


def test_card_requires_whole_approved_set():
    qa = {str(n): f"{n:064x}" for n in pf.ORDER}
    items = [SimpleNamespace(slot=n, output_sha256=qa[str(n)]) for n in pf.ORDER[:-1]]
    plan = dict(visual_policy=pf.VISUAL, visual_passes=qa)
    assert pf.receipt_state(plan, items, 3, qa["3"], qa) == "complete"
    for n in pf.ORDER:
        assert pf.receipt_state(plan, items, 3, qa["3"], {**qa, str(n): ""}) == "review"
    assert pf.receipt_state(plan, items, 3, qa["1"], qa) == "review"
    assert pf.receipt_state(dict(plan, visual_passes={}), items, 3, qa["3"], qa) == "review"


def test_strict_skill_only_grant_and_start(scenario, monkeypatch, tmp_path):
    post, db, device, job = setup(scenario, monkeypatch, tmp_path)
    job.payload_json = {**job.payload_json, "listing_title": "untrusted Etsy title",
                        "source": {"type": "etsy_cdn", "url": "https://i.etsystatic.com/123/r/old.jpg"}}
    db.commit()
    def forbidden(*args):
        pytest.fail("strict dispatch consulted source geometry or catalog")
    monkeypatch.setattr(pf, "placement_photo", forbidden)
    monkeypatch.setattr(pf, "catalog_titles", forbidden)
    mode = dict(visual_policy=pf.VISUAL, skill_only=True, render_policy=pf.SKILL_ONLY)
    assert post("scan", **mode)["picked"][0][1] == ""
    task = post("claim", **mode)["task"]
    assert task["render_policy"] == pf.SKILL_ONLY
    assert not ({"title", "source_reference", "view"} & task.keys())
    assert task["references"] == {} and task["main_pass"] is None
    assert task["design"] == "b"*64 and task["source"] == "a"*64
    key = dict(listing=task["listing"], ticket=task["ticket"], child="sg-"+"a"*40)
    with pytest.raises(HTTPException, match="skill_only_required"):
        pf.command(db, device, pf.Command(op="start", visual_policy=pf.VISUAL, **key))
    db.rollback()
    assert not db.scalar(pf.rows(job.tenant_id, pf.SEND))
    started = post("start", **key, **mode)["task"]
    assert started["state"] == "started" and started["render_policy"] == pf.SKILL_ONLY
    assert "title" not in started
    assert "etsystatic" not in str(started)
    assert "view" not in pf.tracked(db, job.tenant_id, job.entity_id).payload_json


def test_strict_admission_and_legacy_gallery_isolation(monkeypatch):
    monkeypatch.setenv("CAM_C1717_VISUAL_RELEASE", pf.VISUAL)
    prod = "creative-assets-prod"
    legacy = pf.Command(op="claim", visual_policy=pf.VISUAL, skill_only=True)
    strict = pf.Command(op="claim", visual_policy=pf.VISUAL, skill_only=True,
                        render_policy=pf.SKILL_ONLY)
    assert pf.render_admission(prod, legacy) == "skill_only_required"
    assert pf.render_admission(prod, strict) == "live"
    assert pf.render_admission(prod, strict.model_copy(update={"skill_only": False})) == "skill_only_required"
    main = [SimpleNamespace(slot=1, output_sha256="f"*64)]
    data = dict(visual_policy=pf.VISUAL, qa={"1":"f"*64}, visual_passes={"1":"f"*64})
    assert not pf.compatible_photos(data, main, strict)
    assert pf.compatible_photos(data, [], strict)
    data["render_policy"] = pf.SKILL_ONLY
    assert pf.compatible_photos(data, main, strict)
    assert not pf.compatible_photos(data, main, legacy)
    for extra in ({"view": None}, {"legacy_review": "old"}, {"legacy_images": [1]}):
        assert not pf.compatible_photos(dict(data, **extra), main, strict)
    monkeypatch.delenv("CAM_C1717_VISUAL_RELEASE")
    assert pf.render_admission(prod, strict) == "internal_only"


def test_operator_rule_approval_and_older_history_resolution(scenario, monkeypatch, tmp_path):
    from app.modules.etsy_spy.design_artifacts import design_asset_id

    post, db, device, job = setup(scenario, monkeypatch, tmp_path)
    base_asset = dict(job.payload_json["design_assets"][0], artwork_kind="native_master_v2", position_verified=True)
    src = job.payload_json["result"]["source_sha256"]

    # 1. Multi-asset master_selection (front + left_sleeve) stays held until approved, then picks front.
    a_front = dict(base_asset, position="front", variant=1, output_sha256="2" * 64)
    a_front["id"] = design_asset_id(job.id, "front", 1, a_front["output_sha256"])
    a_sleeve = dict(base_asset, position="left_sleeve", variant=1, output_sha256="3" * 64)
    a_sleeve["id"] = design_asset_id(job.id, "left_sleeve", 1, a_sleeve["output_sha256"])
    job.payload_json = {**job.payload_json, "design_assets": [a_sleeve, a_front]}
    assert pf.design([job]) == (None, "master_selection")
    resolved = pf.resolve_rule_master_from_job(job)
    assert resolved == dict(job=job.id, asset=a_front["id"], source=src, design="2" * 64, placement="front")

    job.payload_json = {
        **job.payload_json,
        pf.OPERATOR_APPROVAL_KEY: {
            "schema": "cam-operator-design-approval-v1",
            "job_id": job.id,
            "asset_id": resolved["asset"],
            "source_sha256": resolved["source"],
            "output_sha256": resolved["design"],
            "placement": resolved["placement"],
            "rule": "fixed_rule_v1",
        },
    }
    assert pf.design([job]) == (resolved, "ready")

    # 2. Unknown / other position maps to front under AUTO_APPROVE_RULE_KEY.
    a_other = dict(base_asset, position="other", variant=1, output_sha256="4" * 64)
    a_other["id"] = design_asset_id(job.id, "other", 1, a_other["output_sha256"])
    job.payload_json = {
        k: v for k, v in job.payload_json.items() if k != pf.OPERATOR_APPROVAL_KEY
    }
    job.payload_json = {**job.payload_json, "design_assets": [a_other]}
    assert pf.design([job]) == (None, "position_review")
    job.payload_json = {**job.payload_json, pf.AUTO_APPROVE_RULE_KEY: True}
    m_other, st_other = pf.design([job])
    assert st_other == "ready" and m_other["placement"] == "front" and m_other["asset"] == a_other["id"]

    # 3. Empty newer stopped retry falls back to approved older job in history when source URL matches.
    empty_head = SimpleNamespace(
        id="newer-empty-job",
        tenant_id=job.tenant_id,
        entity_id=job.entity_id,
        status="completed",
        cancellation_requested=False,
        created_at=job.created_at,
        updated_at=job.updated_at,
        claimed_at=job.claimed_at,
        completed_at=job.completed_at,
        payload_json={"result": {"status": "needs_ai", "source_sha256": src}, "design_assets": []},
    )
    job.payload_json = {
        **job.payload_json,
        pf.OPERATOR_APPROVAL_KEY: {
            "schema": "cam-operator-design-approval-v1",
            "job_id": job.id,
            "asset_id": a_other["id"],
            "source_sha256": src,
            "output_sha256": a_other["output_sha256"],
            "placement": "front",
        },
    }
    m_hist, st_hist = pf.design([empty_head, job])
    assert st_hist == "ready" and m_hist["job"] == job.id and m_hist["placement"] == "front"


def test_skill_scan_reads_receipts_once_after_lock(scenario, monkeypatch, tmp_path):
    from sqlalchemy import event
    post, db, worker, job = setup(scenario, monkeypatch, tmp_path)
    key = job.entity_id
    tenant = job.tenant_id
    def image(t, slot):
        return pf.Image(tenant_id=t, listing_key=key, pack_id="a"*64, slot=slot,
            garment_code="C1717", source_sha256="a"*64, design_sha256="b"*64,
            output_sha256="c"*64, thumbnail_sha256="d"*64, placement="front",
            drive_folder_id="fixture", drive_thumbnail_folder_id="fixture",
            drive_file_id="fixture", drive_thumbnail_id="fixture")
    db.add_all([image(tenant, 4), image("other", 2)])
    db.commit()
    trace = []
    lock = pf.lock
    def observe_lock(db, tenant):
        lock(db, tenant)
        trace.append("lock")
    def capture(conn, cursor, sql, *args):
        if "FROM etsy_spy_listing_images" in sql:
            trace.append(sql)
    monkeypatch.setattr(pf, "lock", observe_lock)
    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", capture)
    try:
        result = post("scan", render_policy=pf.SKILL_ONLY, skill_only=True, visual_policy=pf.VISUAL)
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert result["picked"][0][4] == [4]
    assert len(trace) == 2 and trace[0] == "lock"
    assert "output_sha256" in trace[1] and "drive_file_id" not in trace[1]
    from app.modules.etsy_spy import spy_garment_color
    trace.clear()
    event.listen(engine, "before_cursor_execute", capture)
    try:
        assert spy_garment_color.prefetch_claim_candidates(db, tenant, listing_filter=key) == 0
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert len(trace) == 1 and "drive_file_id" not in trace[0]
    trace.clear()
    event.listen(engine, "before_cursor_execute", capture)
    try:
        saved = pf.snapshot(db, tenant, claim_only=True)[2][key]
        assert pf.receipts_match(saved, {"saved": {"4": [None, None, None, "c" * 64]}})
        assert pf.usable_images(saved, {"pack": "a" * 64, "design": "b" * 64,
                                        "source": "a" * 64, "placement": "front"})
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert len(trace) == 1 and "drive_file_id" in trace[0] and "drive_manifest_id" in trace[0]
    assert "sms_color_metadata" not in trace[0] and "garment_color_observation" not in trace[0]
    assert pf.snapshot(db, tenant)[2][key][0].drive_file_id == "fixture"
