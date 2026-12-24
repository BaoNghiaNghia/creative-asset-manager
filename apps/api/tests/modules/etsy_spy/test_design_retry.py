"""Design retries use the existing paired claim endpoint, with no provider traffic."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from test_etsy_spy import scenario
from test_image_fleet_priority import prepare
from app.modules.etsy_spy import design_retry as dr
from app.modules.etsy_spy.extraction import create_extraction_on_pick
from app.modules.etsy_spy.model import EtsySpyAgent, EtsySpyListing as Listing, EtsySpyPicked as Pick
from app.modules.etsy_spy.extension_observations import FIELD
from app.modules.processing.model import ProcessingJobModel as Job


def setup_case(scenario, monkeypatch, tmp_path, state="timeout_review", gemini=False):
    monkeypatch.setenv("CAM_ETSY_DESIGN_RETRY_TENANT", "boostgame")
    monkeypatch.setattr(dr, "_last_scan", {})
    monkeypatch.setattr(dr, "_cursor", {})
    db, listings, enqueue, take = prepare(scenario, monkeypatch, tmp_path, gemini=gemini)
    # Existing single-listing recovery cases require a drained queue.
    for listing in listings[:3]:
        listing.is_current = False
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
    if gemini:
        assert task["id"] == child.id
    else:
        assert task is None
        db.refresh(child)
        assert child.status == "pending" and child.attempt_count == 0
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


@pytest.mark.parametrize("mode", ["undiscovered", "pending", "picked", "existing", "picked_retry", "processing", "extension"])
@pytest.mark.parametrize("gemini", [False, True])
def test_recovery_yields_across_scopes(scenario, monkeypatch, tmp_path, mode, gemini):
    old, db, take, now = setup_case(scenario, monkeypatch, tmp_path, gemini=gemini)
    other = db.query(Listing).filter(Listing.listing_key != old.entity_id).first()
    other.is_current = True
    if mode in ("picked", "picked_retry"):
        db.add(Pick(tenant_id="boostgame", listing_key=old.entity_id if mode == "picked_retry" else other.listing_key))
    if mode in ("pending", "picked", "processing", "extension"):
        fresh = create_extraction_on_pick(db, "boostgame", other, now, source_scope="eligible")
        if mode == "processing":
            fresh.status, fresh.lease_expires_at = "processing", now + timedelta(minutes=5)
            fresh.attempt_count = 1
        if mode == "extension":
            fresh.status, fresh.completed_at = "completed", now
            fresh.payload_json = {**fresh.payload_json, "result":{"reason":"imagegen_extension_queued"},
                FIELD:{"state":"waiting_result","observed_ms":int(now.timestamp()*1000)}}
    db.commit()
    already = mode in ("existing", "picked_retry")
    if already:
        assert dr.replenish(db, "boostgame", now)
        db.commit()
    task = take()["task"]
    if mode in ("processing", "extension"):
        assert task is None
        if mode == "extension":
            assert not dr.busy(db, "boostgame", now + timedelta(minutes=11))
    else:
        assert task["listing_key"] == other.listing_key
    assert db.query(Job).filter_by(entity_id=old.entity_id).count() == 1 + int(already)


@pytest.mark.parametrize("why", sorted(dr.TIMEOUTS))
@pytest.mark.parametrize("picked", [False, True])
def test_historical_timeouts_and_status_api(scenario, monkeypatch, tmp_path, why, picked):
    old, db, take, now = setup_case(scenario, monkeypatch, tmp_path, why)
    data = dict(old.payload_json)
    del data[dr.TRACK]
    old.payload_json = {**data, "execution_mode": "orchestrator_v1"}
    old.updated_at = now - timedelta(hours=4)
    if picked:
        db.add(Pick(tenant_id="boostgame", listing_key=old.entity_id))
    db.commit()
    client = scenario[0]
    path = "/api/v1/etsy-spy/listings"
    def assert_view(state):
        response = client.get(path, params={"pick_state": "picked" if picked else "eligible"})
        assert response.status_code == 200
        listing = next(x for x in response.json()["items"] if x["listingKey"] == old.entity_id)
        assert listing["extraction"]["design_retry"] == {"state":state, "round":1}
        assert client.get(f"{path}/{old.entity_id}/extraction").json()["design_retry"] == listing["extraction"]["design_retry"]
    assert_view("waiting")
    assert db.query(Job).filter_by(entity_id=old.entity_id).count() == 1
    task = take()["task"]
    assert task["listing_key"] == old.entity_id and task["id"] != old.id
    assert_view("running")


@pytest.mark.parametrize("reviewed", [(False, False), (True, False), (False, True), (True, True)])
def test_two_shared_turns_even_after_legacy_batch(scenario, monkeypatch, tmp_path, reviewed):
    old, db, take, now = setup_case(scenario, monkeypatch, tmp_path)
    key = old.entity_id
    for turn, manual in enumerate(reviewed, 1):
        rows = dr.history(db, "boostgame", key)
        identity = (rows[0].id, "a"*64) if manual else None
        _, child = dr.prepare(db, "boostgame", rows, now, reviewed=identity)
        assert child and child.payload_json["retry"]["round"] == turn
        db.add(child)
        db.flush()
        assert dr.dispatchable(db, "boostgame", child)
        child.status, child.attempt_count = "completed", 1
        child.claimed_by = f"etsy-image:worker-{turn}"
        child.completed_at = child.updated_at = now - timedelta(hours=9)
        meta = child.payload_json["retry"]
        if manual:
            meta = {**meta, "round":0}
        child.payload_json = {**child.payload_json, dr.TRACK:True, "retry":meta,
            "result":{**old.payload_json["result"],"receipt_id":str(turn)},
            FIELD:{**old.payload_json[FIELD],"job_id":child.id}}
        db.commit()
    rows = dr.history(db, "boostgame", key)
    assert dr.views(db, "boostgame", rows, now)[key] == {"state":"exhausted","round":2}
    assert dr.prepare(db, "boostgame", rows, now)[0] == "limit"
    assert dr.prepare(db, "boostgame", rows, now, reviewed=(rows[0].id, "a"*64))[0] == "limit"
    assert take()["task"] is None
    assert db.query(Job).filter_by(entity_id=key).count() == 3
    # A pre-policy batch may already have queued a third child. Never lease it.
    extra = Job(tenant_id="boostgame", job_type=old.job_type, entity_type=old.entity_type,
        entity_id=key, provider_key=old.provider_key, provider_scope="external",
        priority=10, status="pending", idempotency_key="old-third-child",
        payload_json={**old.payload_json, "retry":{"kind":dr.KIND, "round":0,
            "parent_id":rows[0].id, "parent_source":"a"*64, "reason":"timeout_review"}})
    db.add(extra)
    db.commit()
    assert take()["pause_reason"] == "design_retry_superseded"
    db.refresh(extra)
    assert extra.cancellation_requested and extra.attempt_count == 0


@pytest.mark.parametrize("kind", ["held_design", "opaque_design", "picked_preview", "muse_preview"])
def test_private_design_receipts_checked_at_admission_and_before_lease(scenario, monkeypatch, tmp_path, kind):
    old, db, take, now = setup_case(scenario, monkeypatch, tmp_path)
    _, child = dr.prepare(db, "boostgame", [old], now)
    db.add(Job(tenant_id="boostgame", job_type="etsy_internal_png_review",
        entity_type="etsy_internal_review", entity_id=old.entity_id, provider_key="internal_review",
        provider_scope="external", status="completed", idempotency_key="private-image",
        payload_json={"kind":kind}))
    db.commit()
    can_retry = kind in ("picked_preview", "muse_preview")
    assert (dr.prepare(db, "boostgame", [old], now)[1] is not None) == can_retry
    assert (old.entity_id in dr.views(db, "boostgame", [old], now)) == can_retry
    db.add(child)
    db.commit()
    assert dr.dispatchable(db, "boostgame", child) == can_retry
    assert (old.entity_id in dr.views(db, "boostgame", dr.history(db, "boostgame", old.entity_id), now)) == can_retry


@pytest.mark.parametrize("gemini", [False, True])
@pytest.mark.parametrize("state", ["pending", "retry"])
@pytest.mark.parametrize("picked", [False, True])
def test_delayed_first_pass_pauses_existing_retry_until_drained(
        scenario, monkeypatch, tmp_path, gemini, state, picked):
    old, db, take, now = setup_case(scenario, monkeypatch, tmp_path, gemini=gemini)
    queued = dr.replenish(db, "boostgame", now)
    other = db.query(Listing).filter(Listing.listing_key != old.entity_id).first()
    other.is_current = True
    if picked:
        db.add(Pick(tenant_id="boostgame", listing_key=other.listing_key))
    fresh = create_extraction_on_pick(db, "boostgame", other, now,
                                      source_scope="picked" if picked else "eligible")
    fresh.status = state
    fresh.next_attempt_at = now + timedelta(minutes=2)
    db.commit()
    assert take()["task"] is None
    db.refresh(queued)
    assert queued.status == "pending" and not queued.attempt_count
    fresh.next_attempt_at = now - timedelta(seconds=1)
    assert take()["task"]["id"] == fresh.id
    db.refresh(fresh)
    fresh.status, fresh.completed_at, fresh.lease_expires_at = "completed", now, None
    fresh.payload_json = {**fresh.payload_json, "design_assets":[{"id":"received"}]}
    assert take()["task"]["id"] == queued.id


@pytest.mark.parametrize("on_child", [False, True])
def test_reclaim_checks_late_png_again(scenario, monkeypatch, tmp_path, on_child):
    old, db, take, now = setup_case(scenario, monkeypatch, tmp_path)
    child = db.get(Job, take()["task"]["id"])
    child.lease_expires_at = now - timedelta(minutes=1)
    target = child if on_child else old
    target.payload_json = {**target.payload_json, "design_assets":[{"id":"late"}]}
    db.commit()
    assert take()["task"] is None
    db.refresh(child)
    assert child.attempt_count == 1
    assert target.payload_json["design_assets"] == [{"id":"late"}]


def paired_claim(scenario, label, *, gemini=False):
    client, db, _ = scenario
    device = client.post(str(client.app.url_path_for("pair_image_agent")), json={"name": label}).json()
    path = str(client.app.url_path_for("claim_image_job", agent_id=device["agent_id"]))
    headers = {"Authorization": "Bearer " + device["token"], "X-CAM-Executor-Session": str(uuid4()),
               "X-CAM-Image-Worker": "gemini-web-v1" if gemini else "orchestrator-v1"}

    def claim():
        db.commit()
        response = client.post(path, headers=headers)
        assert response.status_code == 200, response.text
        return response.json()
    return claim


@pytest.mark.parametrize("gemini", [False, True])
def test_only_another_account_can_take_an_empty_retry(scenario, monkeypatch, tmp_path, gemini):
    why = "gemini_inventory_result_timeout" if gemini else "timeout_review"
    old, db, take, now = setup_case(scenario, monkeypatch, tmp_path, why, gemini)
    agent = db.query(EtsySpyAgent).filter_by(tenant_id="boostgame").filter(
        EtsySpyAgent.name.startswith("CAM Image Agent / ")).one()
    old.claimed_by = "etsy-image:" + agent.id
    old.updated_at = now - timedelta(hours=8)  # Preserve a closed receipt outside cooldown.
    db.commit()
    assert take()["task"] is None
    child = db.query(Job).filter_by(entity_id=old.entity_id, status="pending").one()
    assert not child.attempt_count
    same = paired_claim(scenario, agent.name.split(" / ")[1], gemini=gemini)
    assert same()["task"] is None
    other = paired_claim(scenario, "Other-Gemini-Web" if gemini else "Other", gemini=gemini)
    first = other()
    assert first["task"]["id"] == child.id and first["task"]["attempt_count"] == 1
    assert other()["lease_token"] == first["lease_token"]
    assert take()["task"] is None
    db.refresh(child)
    assert child.claimed_by != old.claimed_by and child.attempt_count == 1


def manual_retry_case(scenario, monkeypatch, tmp_path, gemini=False):
    from app.modules.etsy_spy.image_agent import IMAGE_AGENT_NAME_PREFIX

    old, db, take, now = setup_case(scenario, monkeypatch, tmp_path, gemini=gemini)
    client = scenario[0]
    agent = db.query(EtsySpyAgent).filter_by(tenant_id="boostgame").filter(
        EtsySpyAgent.name.startswith(IMAGE_AGENT_NAME_PREFIX)).one()
    old.claimed_by = "etsy-image:" + agent.id
    old.claimed_at = now - timedelta(hours=10)
    old.payload_json = {**old.payload_json, "result": {"status": "needs_review", "output_sha256": "a"*64}}
    db.add(Pick(tenant_id="boostgame", listing_key=old.entity_id))
    db.commit()

    def retry():
        path = client.app.url_path_for("retry_picked_design_extraction", listing_key=old.entity_id)
        response = client.post(str(path),
                               json={"job_id": old.id, "asset_id": "fast", "output_sha256": "a"*64})
        assert response.status_code == 200, response.text
        return db.get(Job, response.json()["job_id"])

    return old, db, take, agent.name.removeprefix(IMAGE_AGENT_NAME_PREFIX), retry


@pytest.mark.parametrize("gemini", [False, True])
def test_manual_retry_rotates_even_after_pairing_again(scenario, monkeypatch, tmp_path, gemini):
    old, db, take, label, retry = manual_retry_case(scenario, monkeypatch, tmp_path, gemini)
    child = retry()
    assert retry().id == child.id
    assert take()["task"] is None
    same = paired_claim(scenario, label, gemini=gemini)
    assert same()["task"] is None
    db.refresh(child)
    assert child.status == "pending" and child.attempt_count == 0
    other = paired_claim(scenario, "Other-Gemini-Web" if gemini else "Other", gemini=gemini)
    first = other()
    assert first["task"]["id"] == child.id and first["task"]["attempt_count"] == 1
    assert other()["lease_token"] == first["lease_token"]
    db.refresh(child)
    assert child.claimed_by != old.claimed_by and child.attempt_count == 1
    assert old.payload_json["result"]["output_sha256"] == "a"*64


def test_manual_retry_from_same_saved_design_uses_last_attempt(scenario, monkeypatch, tmp_path):
    old, db, take, _, retry = manual_retry_case(scenario, monkeypatch, tmp_path)
    first = retry()
    other = paired_claim(scenario, "Other")
    assert other()["task"]["id"] == first.id
    db.refresh(first)
    first.status, first.lease_expires_at = "failed", None
    db.commit()
    second = retry()
    assert first.id != second.id
    assert other()["task"] is None
    assert take()["task"]["id"] == second.id


def test_expired_manual_attempt_yields_without_spending_a_turn(scenario, monkeypatch, tmp_path):
    old, db, take, _, retry = manual_retry_case(scenario, monkeypatch, tmp_path)
    child = retry()
    other = paired_claim(scenario, "Other")
    assert other()["task"]["id"] == child.id
    db.refresh(child)
    child.lease_expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db.commit()
    assert other()["pause_reason"] == "design_retry_waiting_for_other_account"
    db.refresh(child)
    assert child.status == "retry" and child.attempt_count == 1
    assert other()["task"] is None
    assert take()["task"]["attempt_count"] == 2


def test_manual_retry_skips_blocked_head_and_wrong_listing(scenario, monkeypatch, tmp_path):
    old, db, take, _, retry = manual_retry_case(scenario, monkeypatch, tmp_path)
    child = retry()
    listing = db.query(Listing).filter_by(listing_key="1234567890").one()
    listing.is_current = True
    db.add(Pick(tenant_id="boostgame", listing_key=listing.listing_key))
    ready = create_extraction_on_pick(db, "boostgame", listing, datetime.now(timezone.utc))
    db.commit()
    assert take()["task"]["id"] == ready.id
    db.refresh(child)
    assert child.status == "pending" and child.attempt_count == 0
    child.payload_json = {**child.payload_json, "retry": {**child.payload_json["retry"], "source_job_id": ready.id}}
    db.commit()
    assert paired_claim(scenario, "Alternate")()["task"] is None


def test_second_empty_round_rotates_from_the_latest_account(scenario, monkeypatch, tmp_path):
    old, db, take, now = setup_case(scenario, monkeypatch, tmp_path, "gemini_target_result_timeout", True)
    first = db.get(Job, take()["task"]["id"])
    first.status, first.lease_expires_at = "completed", None
    first.payload_json = {**first.payload_json, "result": {**old.payload_json["result"], "receipt_id": "first"}}
    first.completed_at = first.updated_at = now - timedelta(hours=7)
    db.commit()
    dr._last_scan.clear()
    dr._cursor.clear()  # Begin a new scan after the simulated seven-hour wait.
    rows = dr.history(db, "boostgame", old.entity_id)
    assert dr.prepare(db, "boostgame", rows, now)[0] == "ready"
    assert take()["task"] is None
    queued = db.query(Job).filter_by(entity_id=old.entity_id, status="pending").one()
    assert queued.payload_json["retry"]["round"] == 2 and queued.attempt_count == 0
    alternate = paired_claim(scenario, "G09-Gemini-Web", gemini=True)
    assert alternate()["task"]["id"] == queued.id
    db.refresh(queued)
    assert first.claimed_by != queued.claimed_by


def test_other_account_filter_does_not_block_the_next_listing(scenario, monkeypatch, tmp_path):
    old, db, take, now = setup_case(scenario, monkeypatch, tmp_path)
    agent = db.query(EtsySpyAgent).filter_by(tenant_id="boostgame").filter(
        EtsySpyAgent.name.startswith("CAM Image Agent / ")).one()
    old.claimed_by = "etsy-image:" + agent.id
    old.updated_at = now - timedelta(hours=8)
    db.commit()
    skipped = dr.replenish(db, "boostgame", now)
    skipped.priority = 30
    other = db.query(Listing).filter(Listing.listing_key != old.entity_id).first()
    other.is_current = True
    second = create_extraction_on_pick(db, "boostgame", other, now, source_scope="eligible")
    db.flush()
    second.status, second.attempt_count, second.claimed_by = "completed", 1, "etsy-image:another"
    second.completed_at = second.updated_at = now - timedelta(hours=9)
    second.payload_json = {**second.payload_json, dr.TRACK: True, "result": old.payload_json["result"],
        FIELD: {**old.payload_json[FIELD], "listing_key": other.listing_key, "job_id": second.id}}
    db.commit()
    _, candidate = dr.prepare(db, "boostgame", [second], now)
    db.add(candidate)
    db.commit()
    assert take()["task"]["id"] == candidate.id
    db.refresh(skipped)
    assert skipped.status == "pending" and skipped.attempt_count == 0


def test_no_third_dispatch_on_expired_retry_and_late_output_clears_review(scenario, monkeypatch, tmp_path):
    old, db, take, now = setup_case(scenario, monkeypatch, tmp_path)
    child = db.get(Job, take()["task"]["id"])
    child.lease_expires_at = now - timedelta(minutes=1)
    assert take()["pause_reason"] == "design_retry_waiting_for_other_account"
    assert take()["task"] is None
    db.refresh(child)
    assert child.status == "retry" and child.attempt_count == 1
    other = paired_claim(scenario, "Alternate")
    second = other()["task"]
    assert second["attempt_count"] == 2
    assert other()["task"]["attempt_count"] == second["attempt_count"]
    db.refresh(child)
    def view():
        return dr.views(db, "boostgame", dr.history(db, "boostgame", old.entity_id), now)
    assert view()[old.entity_id] == {"state":"running", "round":2}
    child.lease_expires_at = now - timedelta(seconds=1)
    assert other()["pause_reason"] == "design_retry_exhausted"
    assert take()["task"] is None
    assert view()[old.entity_id] == {"state":"exhausted", "round":2}
    old.payload_json = {**old.payload_json, "design_assets":[{"id":"late"}]}
    db.commit()
    assert old.entity_id not in view()


def test_expired_recovery_waits_for_new_discovery(scenario, monkeypatch, tmp_path):
    old, db, take, now = setup_case(scenario, monkeypatch, tmp_path)
    child = db.get(Job, take()["task"]["id"])
    child.lease_expires_at = now - timedelta(minutes=1)
    other = db.query(Listing).filter(Listing.listing_key != old.entity_id).first()
    other.is_current = True
    assert take()["pause_reason"] == "design_retry_waiting_for_new_work"
    db.refresh(child)
    assert child.attempt_count == 1
    other.is_current = False
    db.commit()
    alternate = paired_claim(scenario, "Third")
    assert alternate()["task"]["id"] == child.id


def test_only_numbered_reviewed_replacements_consume_budget(scenario, monkeypatch, tmp_path):
    old, db, take, now = setup_case(scenario, monkeypatch, tmp_path)
    meta = {"kind":"thumbnail_override"}
    old.payload_json = {**old.payload_json, "retry":meta}
    assert dr.used_rounds([old]) == 0
    meta.update(reviewed=True, parent_id="prior", parent_source="a"*64, round=1)
    assert dr.used_rounds([old]) == 1
    old.attempt_count = 2
    assert dr.used_rounds([old]) == 2
