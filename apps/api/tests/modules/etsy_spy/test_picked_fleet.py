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
