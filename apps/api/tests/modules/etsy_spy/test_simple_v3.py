from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from test_etsy_spy import scenario
from test_picked_fleet import setup
from test_image_fleet_priority import prepare
from app.modules.etsy_spy import simple_v3 as v3, picked_fleet as pf, image_agent as ia, extraction as ex


def test_count_and_claim_sources(scenario, monkeypatch, tmp_path):
    db, listings, _, take = prepare(scenario, monkeypatch, tmp_path)
    for row in listings:
        row.metadata_json = {"fullImageUrl": "https://invalid.invalid/secret"}
    db.commit()
    assert ex.eligible_available_count(db, "boostgame") == 0
    assert take()["task"] is None
    listings[0].metadata_json = {"thumbnailUrl": "https://i.etsystatic.com/p/1.jpg"}
    db.commit()
    assert ex.eligible_available_count(db, "boostgame") == 1
    assert take()["task"]["listing_key"] == listings[0].listing_key
    assert ex.eligible_available_count(db, "boostgame") == 0


def test_discovery_does_not_stop_at_500(monkeypatch):
    seen = []
    class Stream:
        def __iter__(self):
            yield from [SimpleNamespace(metadata_json={})] * 501
            yield SimpleNamespace(metadata_json={"thumbnailUrl": "https://i.etsystatic.com/a.png"})
        def close(self):
            seen.append(True)
    db = SimpleNamespace(scalars=lambda q: Stream())
    from sqlalchemy import select
    assert len(list(ex.verified_candidates(db, select(ex.EtsySpyListing)))) == 1
    assert seen == [True]


def test_child_and_slot_fences(scenario, monkeypatch, tmp_path):
    post, db, w, j = setup(scenario, monkeypatch, tmp_path)
    t = post("claim")["task"]
    key = dict(listing=t["listing"], ticket=t["ticket"], child="sg-" + "a"*40)
    post("start", **key)
    post("start", **key)
    row = pf.tracked(db, w.tenant_id, t["listing"])
    assert len(list(db.scalars(pf.rows(w.tenant_id, pf.SEND)))) == 1
    with pytest.raises(HTTPException, match="prior_dispatch"):
        v3.ensure_unsent(db, w.tenant_id, row, "sg-" + "b"*40)
    post("defer", listing=t["listing"], ticket=t["ticket"], reason="unconfirmed")
    before = dict(row.payload_json)
    assert not v3.reconciliation(db, "other")
    for _ in range(2):
        item, = v3.reconciliation(db, w.tenant_id)
        assert item["status"] == "missing_receipt" and not item["replay"]
        assert post("claim")["task"] is None
    assert row.payload_json == before and "ticket" not in item
    assert not db.dirty


def test_delivery_is_not_job_completion(monkeypatch):
    monkeypatch.setattr(v3, "projection", lambda j, now: {"extension_progress": dict(expected=j.n, accepted=len(j.images))})
    monkeypatch.setattr(v3, "delivered_slots", lambda j: len(set(j.images)))
    jobs = [SimpleNamespace(n=n, images=imgs) for n, imgs in [(2, []), (2, ["a","a"]), (1, ["c"]), (None, ["f"])]]
    assert v3.delivery(jobs) == dict(complete=1, missing=1, partial=1, unknown_expected=1)


def test_storage_retry_boundaries(scenario, tmp_path, monkeypatch):
    db = scenario[1]
    target = tmp_path / "fixture.png"
    pending = target.with_suffix(".pending")
    monkeypatch.setattr(ia, "storage_capacity", lambda size: {"ready":False, "reason":"disk_headroom_low"})
    with pytest.raises(HTTPException) as exn:
        ia.persist_pending(db, target, pending, b"fixture")
    assert exn.value.status_code == 507 and exn.value.headers["Retry-After"] == "300"
    assert not target.exists() and not pending.exists()
    monkeypatch.setattr(ia, "storage_capacity", lambda size: {"ready":True})
    with monkeypatch.context() as scoped:
        def deny(fd):
            raise OSError("disk full")
        scoped.setattr(ia.os, "fsync", deny)
        with pytest.raises(HTTPException) as denied:
            ia.persist_pending(db, target, pending, b"fixture")
        assert denied.value.status_code == 507 and not list(tmp_path.iterdir())
    ia.persist_pending(db, target, pending, b"fixture")
    assert target.read_bytes() == b"fixture" and not pending.exists()


def test_quota_pauses_new_work_not_replay(scenario,monkeypatch,tmp_path):
    db, _, _, take = prepare(scenario,monkeypatch,tmp_path)
    monkeypatch.setattr(ia, "daily_cap", lambda: 0)
    assert take()["pause_reason"] == "daily_cap_reached"
    monkeypatch.setattr(ia, "daily_cap", lambda: 1)
    item = take()
    assert take()["task"]["id"] == item["task"]["id"]


def test_no_capacity_walk_under_claim_lock(scenario,monkeypatch,tmp_path):
    db, _, _, take = prepare(scenario,monkeypatch,tmp_path)
    events = []
    monkeypatch.setattr(ia, "design_storage_capacity", lambda: events.append("capacity") or {"ready": True})
    monkeypatch.setattr(ia, "_serialize_image_claim", lambda *args: events.append("lock"))
    take()
    assert events[:2] == ["capacity","lock"]


def test_v3_pulse_and_dashboard(scenario, monkeypatch, tmp_path):
    from datetime import timedelta
    post, db, w, j = setup(scenario, monkeypatch, tmp_path)
    client = scenario[0]
    url = "/api/v1/etsy-spy/image-agents/simple-v3"
    roster = db.scalar(pf.rows(w.tenant_id, pf.ROSTER))
    seen = roster.payload_json["seen"]
    assert post("capacity",availability="quota",retry_seconds=800)["recorded"]
    assert post("claim")["reason"] == "worker_quota"
    assert roster.payload_json["seen"] == seen
    assert not v3.unavailable(roster, pf.utcnow() + timedelta(seconds=151))
    assert not v3.unavailable(None, pf.utcnow())
    w.name = ia.IMAGE_AGENT_NAME_PREFIX + "<script>alert(1)</script>"
    db.commit()
    assert v3.dashboard(db, "other")["workers"] == []
    response = client.get(url + "/status")
    assert response.status_code == 200
    assert response.json()["workers"][0]["availability"] == "quota"
    assert "token" not in response.text and "ticket" not in response.text
    page = client.get(url)
    assert page.status_code == 200 and "Chờ hạn mức" in page.text
    assert "<script>" not in page.text and page.headers["cache-control"] == "no-store"
    assert post("capacity",availability="ready")["recorded"]
    assert post("claim")["task"]


def test_v3_no_anonymous_dashboard(scenario):
    from app.modules.authorization.principal import require_authenticated_principal
    client = scenario[0]
    client.app.dependency_overrides[require_authenticated_principal] = lambda: (_ for _ in ()).throw(HTTPException(401))
    for endpoint in ("simple-v3", "simple-v3/status"):
        assert client.get("/api/v1/etsy-spy/image-agents/" + endpoint).status_code == 401


def test_delivery_requires_matching_parent_projection_and_stored_png():
    from hashlib import sha256
    from app.modules.etsy_spy.design_artifacts import design_asset_id
    j = SimpleNamespace(id="j1", tenant_id="tenant", entity_id="listing", status="completed")
    result = dict(status="needs_ai", source_sha256="a"*64,
                  receipt_id=sha256(b"tenant:j1:needs_ai:").hexdigest()[:40])
    item = dict(position="front", variant=1, output_sha256="b"*64, source_sha256="a"*64,
                method="imagegen", id=design_asset_id(j.id, "front", 1, "b"*64),
                storage_provider="google_drive_managed", storage_size_bytes=1200,
                drive_file_id="original", drive_thumbnail_id="thumbnail", thumbnail_sha256="c"*64)
    j.payload_json = dict(result=result, design_assets=[item])
    assert v3.delivered_slots(j) == 1
    for k, v in (("id", "c"*24), ("source_sha256", "f"*64), ("position", "back"),
                 ("variant", True), ("storage_size_bytes", 0), ("drive_file_id", None),
                 ("drive_thumbnail_id", "original"), ("thumbnail_sha256", "bad")):
        j.payload_json["design_assets"] = [{**item, k: v}]
        assert v3.delivered_slots(j) == 0
    j.payload_json["design_assets"] = [item, item]
    assert v3.delivered_slots(j) == 0
    j.payload_json["design_assets"] = [item]
    j.tenant_id = "other"
    assert v3.delivered_slots(j) == 0
    j.tenant_id = "tenant"
    result.pop("receipt_id")
    assert v3.delivered_slots(j) == 0


def test_orphaned_extraction_retired_only_when_out_of_scope(scenario, monkeypatch, tmp_path):
    from datetime import timedelta
    from uuid import uuid4
    post, db, w, source = setup(scenario, monkeypatch, tmp_path)
    now = pf.utcnow()
    data = dict(listing_key="981118151565017550", execution_mode="orchestrator_v1",
                source_scope="eligible", marketplace="amazon")
    old = pf.Job(tenant_id=w.tenant_id, job_type=pf.EXTRACTION_JOB_TYPE, entity_type="etsy_listing",
                 entity_id=data["listing_key"], idempotency_key=str(uuid4()), status="processing",
                 provider_key="windows_image_agent", claimed_by="etsy-image:"+w.id,
                 payload_json=data, attempt_count=1, claimed_at=now-timedelta(hours=2),
                 lease_expires_at=now-timedelta(hours=1))
    db.add(old)
    db.commit()
    assert post("claim")["reason"] == "extraction_owned"
    monkeypatch.setattr(pf, "codex_slot", lambda a: "09")
    assert post("claim")["reason"] == "extraction_owned"
    post("capacity", availability="ready", remaining=72)
    for key, value in [("execution_provider", "gemini_web"), ("result", {"receipt_id": "found"}),
                       ("design_assets", [{}]), ("retry", {"kind":"prior"}), ("listing_key","55555")]:
        old.payload_json = {**data, key: value}
        db.commit()
        assert post("claim")["reason"] == "extraction_owned"
        assert old.status == "processing"
    old.payload_json = data
    old.lease_expires_at = now+timedelta(minutes=1)
    db.commit()
    assert post("claim")["reason"] == "extraction_owned"
    old.lease_expires_at = now-timedelta(hours=1)
    db.commit()
    with monkeypatch.context() as ctx:
        ctx.setattr(ex, "extraction_job_allowed", lambda *a: True)
        assert post("claim")["reason"] == "extraction_owned"
    assert post("claim")["task"]["listing"] == source.entity_id
    assert old.status == "failed" and old.last_error_code == "expired_extraction_out_of_scope"
    assert old.claimed_by == "etsy-image:"+w.id and old.attempt_count == 1 and old.payload_json == data
    assert post("claim")["reason"] == "owned_outstanding"


def test_router_unknown_then_verified(scenario, monkeypatch, tmp_path):
    from datetime import timedelta
    post, db, w, source = setup(scenario, monkeypatch, tmp_path)
    post("capacity", availability="paused", routing_reason="routing_unknown")
    assert post("claim")["reason"] == "worker_paused"
    data = v3.dashboard(db, w.tenant_id)
    assert data["workers"][0]["routing_reason"] == "routing_unknown"
    assert "Chờ xác minh hạn mức" in v3.html(data)
    post("capacity", availability="ready", remaining=4)
    data = v3.dashboard(db, w.tenant_id)
    assert "Còn 4%" in v3.html(data)
    assert not data["workers"][0]["idle_alert"]
    assert post("claim")["task"]
    now = pf.utcnow()
    old = now - timedelta(hours=2)
    ready = dict(state="ready", remaining=4)
    assert v3.idle_warning(ready, 0, old, now, now)
    assert v3.idle_warning(ready, 0, None, now, now)
    assert not v3.idle_warning(ready, 0, old, old, now)
    assert not v3.idle_warning(ready, 0, now, now, now)
    assert not v3.idle_warning(ready, 1, old, now, now)
    assert not v3.idle_warning({}, 0, old, now, now)
    assert not v3.idle_warning(dict(state="quota"), 0, old, now, now)
