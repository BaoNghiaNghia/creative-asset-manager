import base64
from hashlib import sha256
from io import BytesIO
from uuid import uuid4

from test_etsy_spy import scenario
from PIL import Image

from app.modules.etsy_spy import image_recovery, internal_review as review
from app.modules.etsy_spy.extension_observations import FIELD
from app.modules.etsy_spy.model import EtsySpyPicked, EtsySpyListingImage, EtsySpyListingImageDeletion
from app.modules.processing.model import ProcessingJobModel as Job




def review_setup(scenario, monkeypatch, tmp_path):
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_WORKER_ENABLED", "1")
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_STORAGE_ROOT", str(tmp_path))
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_MIN_FREE_BYTES", "24000000")
    client, db, principal = scenario
    base = str(client.app.url_path_for("pair_image_agent"))
    device = client.post(base, json={"name": "Review device"}).json()
    device_id = device["agent_id"]
    listing = "1234567890"
    db.add(EtsySpyPicked(tenant_id="boostgame", listing_key=listing))
    job = Job(tenant_id="boostgame", job_type="etsy_design_extract", entity_type="etsy_listing",
        entity_id=listing, idempotency_key=str(uuid4()), status="completed",
        provider_key="windows_image_agent", claimed_by="etsy-image:"+device_id,
        payload_json={"result":{"reason":"imagegen_extension_queued","status":"needs_ai",
            "engine":"ai_review","source_sha256":"a"*64}})
    db.add(job)
    db.commit()
    return job, device_id, {"Authorization": "Bearer "+device["token"]}


def payload(job, alpha=255):
    output = BytesIO()
    Image.new("RGBA", (512,512), (1,2,3,alpha)).save(output, format="PNG")
    data = output.getvalue()
    return dict(listing_id=job.entity_id, job_id=job.id, position="front", variant=1,
        kind="opaque_design", print_ready=False, review_only=True, source_sha256="a"*64,
        output_sha256=sha256(data).hexdigest(), png_base64=base64.b64encode(data).decode())


def test_internal_opaque_is_separate(scenario, monkeypatch, tmp_path):
    client, db, principal = scenario
    job, path, headers = review_setup(scenario, monkeypatch, tmp_path)
    before = job.payload_json
    data = payload(job)
    post = lambda b: client.post(client.app.url_path_for("receive_internal_review", agent_id=path), headers=headers, json=b)
    for bad in (payload(job, 254), dict(data,print_ready=True), dict(data,review_only=False),
                dict(data,output_sha256="b"*64), dict(data,variant=True), dict(data,png_base64="bad!")):
        assert post(bad).status_code == 422
    for bad in (dict(data,source_sha256="b"*64), dict(data,listing_id="1234567891")):
        assert post(bad).status_code == 409
    result = post(data)
    assert result.status_code == 200, result.text
    ack = result.json()
    assert not ack["print_ready"] and not ack["already_saved"]
    assert post(data).json()["already_saved"]
    assert job.payload_json == before
    assert db.query(EtsySpyListingImage).count()==0
    assert len(review.summaries(db,"boostgame",[job.entity_id])[job.entity_id]) == 1
    assert not review.summaries(db,"elsewhere",[job.entity_id])
    url = client.app.url_path_for("internal_review_original", review_id=ack["review_id"])
    original = client.get(url)
    assert original.content == base64.b64decode(data["png_base64"])
    assert "no-store" in original.headers["cache-control"]
    principal.active_tenant_id = "other"
    assert client.get(url).status_code == 404
    principal.active_tenant_id = "boostgame"
    job.cancellation_requested = True
    db.commit()
    assert client.get(url).status_code == 404


def test_internal_muse_preserves_gallery(scenario, monkeypatch, tmp_path):
    from app.modules.image_orchestrator import lite_api
    client, db, _ = scenario
    job, path, headers = review_setup(scenario, monkeypatch, tmp_path)
    EtsySpyListingImageDeletion.__table__.create(db.get_bind(),checkfirst=True)
    data = dict(payload(job),kind="muse_preview",pack_id="sp-"+"d"*40,slot=13,
                design_sha256="d"*64,garment_code="C1717",placement="front")
    post = lambda: client.post(client.app.url_path_for("receive_internal_review", agent_id=path), headers=headers, json=data)
    monkeypatch.setattr(lite_api, "reservation_blocks_legacy", lambda *_:False)
    assert post().status_code == 409
    monkeypatch.setattr(lite_api, "reservation_blocks_legacy", lambda *_:True)
    ack = post()
    assert ack.status_code == 200, ack.text
    assert post().json()["already_saved"]
    assert db.query(EtsySpyListingImage).count()==0
    assert "design_assets" not in job.payload_json
    db.delete(db.get(EtsySpyPicked, ("boostgame",job.entity_id)))
    db.commit()
    assert post().status_code == 409
    assert client.get(client.app.url_path_for("internal_review_original", review_id=ack.json()["review_id"])).status_code==404


def test_inbox_owner_partial_and_pagination(scenario,monkeypatch,tmp_path):
    client,db,_=scenario
    job, path, headers = review_setup(scenario,monkeypatch,tmp_path)
    def get(suffix=""):
        return client.get(client.app.url_path_for("recoverable_image_jobs", agent_id=path)+suffix,headers=headers)
    assert client.get(client.app.url_path_for("recoverable_image_jobs", agent_id=path)).status_code in (401,403)
    assert get("?after=bad").status_code == 422
    assert get().json()["allow_send"] is False
    assert get().json()["entries"][0]["group"] == "picked"
    asset = {"source_sha256":"a"*64,"output_sha256":"b"*64,"position":"front","variant":1}
    job.payload_json = {**job.payload_json,"design_assets":[asset],
        FIELD:{"expected":2,"job_id":job.id,"source_sha256":"a"*64}}
    db.commit()
    assert len(get().json()["entries"])==1
    job.payload_json = {**job.payload_json,"design_assets":[asset,dict(asset,position="back")]}
    db.commit()
    assert get().json()["entries"]==[]
    result={"status":"needs_ai","engine":"ai_review","reason":"imagegen_extension_queued","source_sha256":"a"*64}
    # A re-used listing with an older accepted design is already covered.
    job.payload_json = {**job.payload_json, "result":{"status":"needs_review",
        "source_sha256":"a"*64, "output_sha256":"d"*64, "engine":"fast_cpu"}}
    db.add(Job(tenant_id="boostgame", job_type=job.job_type, entity_type=job.entity_type,
        entity_id=job.entity_id, idempotency_key=str(uuid4()), status="completed",
        provider_key=job.provider_key, claimed_by=job.claimed_by,
        payload_json={"result":result}))
    db.commit()
    for i in range(4):
        key = str(1234567891+i)
        db.add(EtsySpyPicked(tenant_id="boostgame", listing_key=key))
        db.add(Job(tenant_id="boostgame",job_type=job.job_type,entity_type=job.entity_type,
            entity_id=key,idempotency_key=str(uuid4()),status="completed",
            provider_key=job.provider_key,claimed_by=job.claimed_by if i!=3 else "etsy-image:other",
            cancellation_requested=i==2,payload_json={"result":result}))
    db.commit()
    monkeypatch.setattr(image_recovery,"PAGE",1)
    first = get().json()
    second = get("?after="+first["next"]).json()
    assert first["entries"][0]["id"] != second["entries"][0]["id"]
    assert {first["entries"][0]["listing"], second["entries"][0]["listing"]} == {"1234567891","1234567892"}
    assert second["next"] is None
    assert job.status=="completed" and job.attempt_count==0
