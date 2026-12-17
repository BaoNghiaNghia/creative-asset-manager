"""Design retries use the existing paired claim endpoint, with no provider traffic."""
from datetime import datetime, timedelta, timezone

import pytest
from test_etsy_spy import scenario
from test_image_fleet_priority import prepare
from app.modules.etsy_spy import design_retry as dr
from app.modules.etsy_spy.extension_observations import FIELD
from app.modules.processing.model import ProcessingJobModel as Job


def setup_case(scenario, monkeypatch, tmp_path, state="timeout_review", gemini=False):
    monkeypatch.setenv("CAM_ETSY_DESIGN_RETRY_TENANT", "boostgame")
    monkeypatch.setattr(dr, "_last_scan", {})
    monkeypatch.setattr(dr, "_cursor", {})
    db, listings, enqueue, take = prepare(scenario, monkeypatch, tmp_path, gemini=gemini)
    job = enqueue(3)
    now = datetime.now(timezone.utc)
    stamp = now - timedelta(hours=9)
    job.status = "completed"
    job.completed_at = job.updated_at = stamp
    job.claimed_by = "etsy-image:old"
    job.attempt_count = 1
    result = dict(reason="imagegen_extension_queued", engine="ai_review", status="needs_ai",
                  source_sha256="a"*64, receipt_id="old")
    data = {**job.payload_json, dr.TRACK: True, "result": result}
    if state.startswith("gemini_"):
        result.update(reason=state, execution_provider="gemini_web")
        data.update(execution_provider="gemini_web")
    else:
        data[FIELD] = dict(job_id=job.id, listing_key=job.entity_id, captured=0,
            state=state, source_sha256="a"*64, received_at=stamp.isoformat())
    job.payload_json = data
    db.commit()
    return job, db, take, now


@pytest.mark.parametrize("why", list(dr.AUTO))
def test_recovers_once_and_keeps_original(scenario, monkeypatch, tmp_path, why):
    old, db, take, now = setup_case(scenario, monkeypatch, tmp_path, why)
    original = old.payload_json
    task = take()["task"]
    assert task["listing_key"] == old.entity_id and task["id"] != old.id
    assert take()["task"]["id"] == task["id"]
    dr._last_scan.clear()
    dr.replenish(db, "boostgame", now)
    assert db.query(Job).filter_by(entity_id=old.entity_id).count() == 2
    child = db.get(Job, task["id"])
    assert child.payload_json[dr.TRACK] and child.payload_json["retry"]["round"] == 1
    assert child.payload_json["retry"]["parent_id"] == old.id
    assert child.payload_json["manual_qa_required"] and not child.payload_json["print_ready"]
    assert "result" not in child.payload_json and FIELD not in child.payload_json
    assert old.payload_json == original and old.status == "completed"


@pytest.mark.parametrize("why", [*dr.REVIEW, "stopped", "watermark_hold", "queued",
    "waiting_sync", "waiting_result", "gemini_web_review"])
def test_no_auto_for_review_or_ambiguous_results(scenario, monkeypatch, tmp_path, why):
    job, db, take, now = setup_case(scenario, monkeypatch, tmp_path, why)
    dr.replenish(db, "boostgame", now)
    assert db.query(Job).filter_by(entity_id=job.entity_id).count() == 1
    assert dr.prepare(db, "boostgame", [job], now)[1] is None


@pytest.mark.parametrize("problem", ["asset", "capture", "wrong_source", "hold", "mismatch",
    "stale", "other_tenant", "active", "cancelled", "url", "old_job", "cooldown", "lease", "limit"])
def test_fail_closed(scenario, monkeypatch, tmp_path, problem):
    job, db, take, now = setup_case(scenario, monkeypatch, tmp_path)
    p = job.payload_json
    if problem == "asset": p["design_assets"] = [{"id": "partial"}]
    if problem == "capture": p[FIELD]["captured"] = 1
    if problem == "wrong_source": p[FIELD]["source_sha256"] = "b"*64
    if problem == "hold": p["source_review"] = {"no_retry": True}
    if problem == "mismatch": p[FIELD]["job_id"] = "different"
    if problem == "stale": p[FIELD]["listing_key"] = "different"
    if problem == "other_tenant": job.tenant_id = "elsewhere"
    if problem == "active": job.status = "processing"
    if problem == "cancelled": job.cancellation_requested = True
    if problem == "url": p["source"]["url"] = "https://untrusted.example/original"
    if problem == "old_job": del p[dr.TRACK]
    if problem == "cooldown": p[FIELD]["received_at"] = now.isoformat()
    if problem == "lease": job.lease_expires_at = now
    if problem == "limit": p["retry"] = {"kind":dr.KIND,"parent_source":"a"*64, "round":2}
    assert dr.prepare(db, "boostgame", [job], now)[1] is None


def test_late_png_blocks_pending_rerun(scenario, monkeypatch, tmp_path):
    old, db, take, now = setup_case(scenario, monkeypatch, tmp_path)
    dr.replenish(db, "boostgame", now)
    child = db.query(Job).filter_by(entity_id=old.entity_id, status="pending").one()
    old.payload_json = {**old.payload_json, "design_assets":[{"id":"late"}]}
    db.commit()
    assert take()["pause_reason"] == "design_retry_superseded"
    db.refresh(child)
    assert child.cancellation_requested and child.attempt_count == 0
    assert old.payload_json["design_assets"] == [{"id":"late"}]


@pytest.mark.parametrize("gemini", [False, True])
def test_operator_exact_digest_and_provider(scenario, monkeypatch, tmp_path, gemini):
    old, db, take, now = setup_case(scenario, monkeypatch, tmp_path, "gemini_provider_refusal", gemini)
    check = lambda identity: dr.prepare(db, "boostgame", [old], now, reviewed=identity)[1]
    assert not check(("wrong","a"*64))
    assert not check((old.id,"b"*64))
    child = check((old.id,"a"*64))
    assert child.idempotency_key == check((old.id,"a"*64)).idempotency_key
    db.add(child)
    db.commit()
    task = take()["task"]
    assert (task["id"] == child.id) == gemini
    assert not child.payload_json.get(dr.TRACK)


def test_second_backoff_then_stop(scenario, monkeypatch, tmp_path):
    old, db, take, now = setup_case(scenario, monkeypatch, tmp_path)
    old.payload_json["retry"] = {"kind":dr.KIND,"parent_source":"a"*64,"round":1}
    assert dr.prepare(db,"boostgame",[old],now-timedelta(hours=4))[0] == "cooldown"
    child = dr.prepare(db,"boostgame",[old],now)[1]
    assert child.payload_json["retry"]["round"] == 2
    old.payload_json["retry"]["round"] = 2
    assert dr.prepare(db,"boostgame",[old],now)[0] == "limit"


def test_reviewed_batch_is_atomic_and_fenced(scenario, monkeypatch, tmp_path):
    old, db, take, now = setup_case(scenario, monkeypatch, tmp_path, "qa_hold")
    k = old.entity_id
    digest = dr.sha256(f"{k} {old.id} {'a'*64}".encode()).hexdigest()
    with pytest.raises(ValueError, match="invalid_scope"):
        dr.reviewed_batch(db, "boostgame", [k, k], digest, now, apply=True)
    with pytest.raises(ValueError, match="incomplete_scope"):
        dr.reviewed_batch(db, "other", [k], digest, now, apply=True)
    with pytest.raises(ValueError, match="scope_changed"):
        dr.reviewed_batch(db, "boostgame", [k], "f"*64, now, apply=True)
    assert len(dr.reviewed_batch(db, "boostgame", [k], digest, now)) == 1
    assert db.query(Job).filter_by(entity_id=k).count() == 1
    child, = dr.reviewed_batch(db, "boostgame", [k], digest, now, apply=True)
    db.commit()
    with pytest.raises(ValueError, match="scope_changed"):
        dr.reviewed_batch(db, "boostgame", [k], digest, now, apply=True)
    assert take()["task"]["id"] == child.id


def test_auto_stop_and_tenant_scope(scenario, monkeypatch, tmp_path):
    job, db, take, now = setup_case(scenario, monkeypatch, tmp_path)
    assert not dr.enabled("other")
    monkeypatch.setenv("CAM_ETSY_DESIGN_AUTO_RETRY", "0")
    dr.replenish(db, "boostgame", now)
    assert db.query(Job).filter_by(entity_id=job.entity_id).count() == 1
