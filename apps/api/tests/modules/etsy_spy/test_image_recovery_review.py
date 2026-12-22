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
    data = dict(payload(job),kind="muse_preview",pack_id="sp-"+"d"*40,slot=10,
                design_sha256="d"*64,garment_code="C1717",placement="front")
    post = lambda: client.post(client.app.url_path_for("receive_internal_review", agent_id=path), headers=headers, json=data)
    monkeypatch.setattr(lite_api, "reservation_blocks_legacy", lambda *_:False)
    for n in (11,12,13):
        data["slot"]=n
        assert post().status_code == 422
    data["slot"]=10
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


def test_discarded_preview_exact_approval_keeps_render_and_deletion_guards(scenario, monkeypatch, tmp_path):
    from app.modules.etsy_spy import internal_review_approvals as grants
    from app.modules.etsy_spy.sms_listing_idea_lifecycle import render_blocked, ingest
    from app.modules.etsy_spy.listing_sms_sync import RECEIPT_KEY
    from app.modules.image_orchestrator import lite_api
    from test_sms_listing_idea_lifecycle import snapshot, IDEA

    client, db, _ = scenario
    job, agent, headers = review_setup(scenario, monkeypatch, tmp_path)
    tenant, listing = job.tenant_id, job.entity_id
    EtsySpyListingImageDeletion.__table__.create(db.get_bind(), checkfirst=True)
    db.get(EtsySpyPicked, (tenant, listing)).listing_idea_draft = {
        RECEIPT_KEY: {"etsy_id": listing, "idea_id": IDEA, "idea_code": "I1871"}}
    db.commit()
    assert ingest(db, tenant, snapshot("discarded"))["changed"] == 1
    db.commit()
    assert render_blocked(db, tenant, listing)
    data = dict(payload(job), kind="muse_preview", pack_id="sp-"+"a"*40, slot=5,
                garment_code="C1717", placement="front", design_sha256="d"*64)
    url = client.app.url_path_for("receive_internal_review", agent_id=agent)

    def send(body):
        return client.post(url, headers=headers, json=body)

    monkeypatch.setattr(lite_api, "reservation_blocks_legacy", lambda *_: True)
    assert send(data).status_code == 409
    owner = "etsy-image:" + agent
    approval = grants.fingerprint(tenant, owner, listing, data)
    monkeypatch.setattr(grants, "APPROVED", frozenset([approval]))
    assert approval != grants.fingerprint("another", owner, listing, data)
    assert approval != grants.fingerprint(tenant, "other", listing, data)
    assert approval != grants.fingerprint(tenant, owner, "1234567891", data)
    assert send(payload(job)).status_code == 409
    for changed in (dict(slot=6), dict(output_sha256="f"*64), dict(pack_id="sp-"+"e"*40),
                    dict(source_sha256="b"*64), dict(design_sha256="a"*64), dict(placement="back")):
        assert send(dict(data, **changed)).status_code == 409
    assert send(dict(data, print_ready=True)).status_code == 422
    monkeypatch.setattr(lite_api, "reservation_blocks_legacy", lambda *_: False)
    assert send(data).status_code == 409
    monkeypatch.setattr(lite_api, "reservation_blocks_legacy", lambda *_: True)
    ack = send(data)
    assert ack.status_code == 200, ack.text
    assert send(data).json()["already_saved"]
    read = client.app.url_path_for("internal_review_original", review_id=ack.json()["review_id"])
    assert client.get(read).content == base64.b64decode(data["png_base64"])
    assert render_blocked(db, tenant, listing)
    assert db.query(EtsySpyListingImage).count() == 0
    assert "design_assets" not in job.payload_json
    monkeypatch.setattr(grants, "APPROVED", frozenset())
    assert client.get(read).status_code == 404
    monkeypatch.setattr(grants, "APPROVED", frozenset([approval]))
    db.add(EtsySpyListingImageDeletion(tenant_id=tenant, listing_key=listing,
        pack_id=data["pack_id"], slot=data["slot"], output_sha256=data["output_sha256"]))
    db.commit()
    assert client.get(read).status_code == 404
    assert send(data).status_code == 409
    assert render_blocked(db, tenant, listing)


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
    # Sort this covered retry after both deliverable jobs, independent of UUID luck.
    db.add(Job(id="ffffffff-ffff-4fff-8fff-ffffffffffff", tenant_id="boostgame",
        job_type=job.job_type, entity_type=job.entity_type,
        entity_id=job.entity_id, idempotency_key=str(uuid4()), status="completed",
        provider_key=job.provider_key, claimed_by=job.claimed_by,
        payload_json={"result":result}))
    db.commit()
    for i in range(4):
        key = str(1234567891+i)
        db.add(EtsySpyPicked(tenant_id="boostgame", listing_key=key))
        db.add(Job(id=f"00000000-0000-4000-8000-{i:012d}", tenant_id="boostgame",
            job_type=job.job_type, entity_type=job.entity_type,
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


def test_held_png_inline_without_promotion(scenario, monkeypatch, tmp_path):
    client, db, _ = scenario
    job, agent, headers = review_setup(scenario, monkeypatch, tmp_path)
    before = job.payload_json.copy()
    url = client.app.url_path_for("receive_internal_review", agent_id=agent)

    def post(data):
        return client.post(url, headers=headers, json=data)

    data = dict(payload(job, 128), kind="held_design")
    for bad in (dict(payload(job), kind="held_design"), dict(payload(job, 0), kind="held_design"),
                dict(data, print_ready=True), dict(data, review_only=False), dict(data, output_sha256="a"*64)):
        assert post(bad).status_code == 422
    assert post(dict(data, source_sha256="b"*64)).status_code == 409
    ack = post(data).json()
    assert ack["ok"] and not ack["print_ready"] and not ack["already_saved"]
    assert post(data).json()["already_saved"]
    assert post(dict(payload(job, 100), kind="held_design")).status_code == 409
    key = job.entity_id
    assert review.summaries(db, "boostgame", [key])[key][0]["kind"] == "held_design"
    assert not review.summaries(db, "boostgame", [key], designs={key: [data]})
    assert not review.summaries(db, "different", [key])
    small = client.app.url_path_for("internal_review_thumbnail", review_id=ack["review_id"])
    full = client.app.url_path_for("internal_review_original", review_id=ack["review_id"])
    thumb = client.get(small)
    assert "private" in thumb.headers["cache-control"]
    image = Image.open(BytesIO(thumb.content))
    assert image.size == (228, 228) and image.getpixel((5, 5))[3] == 128
    assert client.get(full).content == base64.b64decode(data["png_base64"])
    assert job.payload_json == before and not db.query(EtsySpyListingImage).count()
    job.cancellation_requested = True
    db.commit()
    assert client.get(small).status_code == client.get(full).status_code == 404


def test_empty_timeout_requires_exact_owner_and_zero_capture(scenario, monkeypatch, tmp_path):
    client, db, _ = scenario
    job, agent, headers = review_setup(scenario, monkeypatch, tmp_path)
    url = client.app.url_path_for("recoverable_image_jobs", agent_id=agent)
    row = dict(job_id=job.id, listing_key=job.entity_id, source_sha256="a"*64,
               state="timeout_review", event_ms=1700000000000, captured=0, expected=1)
    def entry(**changes):
        job.payload_json = {**job.payload_json, FIELD: {**row, **changes}}
        db.commit()
        page = client.get(url, headers=headers).json()
        assert page["allow_send"] is False
        return page["entries"][0]
    assert entry()["empty_timeout_ms"] == row["event_ms"]
    for patch in (dict(captured=1), dict(expected=0), dict(event_ms=True), dict(state="waiting_result"),
                  dict(job_id=str(uuid4())), dict(listing_key="63340000"), dict(source_sha256="b"*64)):
        assert "empty_timeout_ms" not in entry(**patch)
    job.claimed_by = "etsy-image:" + str(uuid4())
    db.commit()
    assert client.get(url, headers=headers).json()["entries"] == []
