"""Integration checks for the shared Image Agent claim route, no provider calls."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4
import pytest
from test_etsy_spy import batch, pair, scenario, sync
from app.modules.etsy_spy import image_agent
from app.modules.etsy_spy.model import EtsySpyListing as Listing
from app.modules.etsy_spy.extraction import EXTRACTION_JOB_TYPE, create_extraction_on_pick
from app.modules.processing.model import ProcessingJobModel as Job


def prepare(scenario, monkeypatch, tmp_path, *, gemini=False):
    for flag in ("EXTRACTION_WORKER", "ELIGIBLE_EXTRACTION", "IMAGE_ORCHESTRATOR", "GEMINI_WEB"):
        monkeypatch.setenv(f"CAM_ETSY_{flag}_ENABLED", "1")
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_STORAGE_ROOT", str(tmp_path))
    monkeypatch.setenv("CAM_AGENT_HARNESS_EXECUTOR_SESSION_FENCE_ENABLED", "1")
    monkeypatch.setattr(image_agent, "design_storage_capacity", lambda: {"ready": True})
    client, db, _ = scenario
    scout, headers = pair(client, db)
    payload = batch("image-priority")
    template = payload["records"]["listings"][0]
    keys = [str(1234567890 + i) for i in range(4)]
    payload["records"]["listings"] = [
        {**template, "listingKey": k, "pageTitle": "Graphic Shirt " + k,
         "url": f"https://www.etsy.com/listing/{k}/shirt",
         "fullImageUrl": f"https://i.etsystatic.com/123/il_fullxfull.{k}.jpg"} for k in keys]
    assert sync(client, scout, headers, payload).status_code == 200
    now = datetime.now(timezone.utc)
    listings = [db.query(Listing).filter_by(listing_key=k).one() for k in keys]
    for i, listing in enumerate(listings):
        listing.observed_at = now - timedelta(days=4-i)
        listing.demand_score = 100-i
    db.commit()
    def enqueue(i):
        return create_extraction_on_pick(db, "boostgame", listings[i], now, source_scope="eligible")
    name = "DESKTOP-3FR0LF0-Gemini-Web" if gemini else "Priority ChatGPT"
    device = client.post(str(client.app.url_path_for("pair_image_agent")), json={"name": name}).json()
    path = str(client.app.url_path_for("claim_image_job", agent_id=device["agent_id"]))
    auth = {"Authorization": "Bearer " + device["token"], "X-CAM-Executor-Session": str(uuid4()),
            "X-CAM-Image-Worker": "gemini-web-v1" if gemini else "orchestrator-v1"}
    def take():
        db.commit()
        response = client.post(path, headers=auth)
        assert response.status_code == 200, response.text
        return response.json()
    return db, listings, enqueue, take


@pytest.mark.parametrize("gemini", [False, True])
@pytest.mark.parametrize("queued", [[], [0], [0, 3], [0, 1, 2, 3]])
def test_new_arrival_beats_old_demand_and_queue_age(scenario, monkeypatch, tmp_path, gemini, queued):
    db, listings, enqueue, take = prepare(scenario, monkeypatch, tmp_path, gemini=gemini)
    for n in queued:
        enqueue(n).priority = 5
    first = take()
    assert first["task"]["listing_key"] == listings[3].listing_key
    again = take()
    assert again["task"]["id"] == first["task"]["id"]
    assert again["lease_token"] == first["lease_token"]
    assert db.query(Job).filter_by(job_type=EXTRACTION_JOB_TYPE).count() == len(set(queued + [3]))


def test_skips_stale_missing_source_and_delayed_retry(scenario, monkeypatch, tmp_path):
    db, listings, enqueue, take = prepare(scenario, monkeypatch, tmp_path)
    delayed = enqueue(3)
    delayed.status = "retry"
    delayed.next_attempt_at = datetime.now(timezone.utc) + timedelta(days=1)
    listings[2].is_current = False
    listings[1].metadata_json = {}
    fallback = enqueue(0)
    assert take()["task"]["id"] == fallback.id
    db.refresh(delayed)
    assert delayed.attempt_count == 0 and delayed.status == "retry"


def test_explicit_retry_and_unverified_gemini_are_fenced(scenario, monkeypatch, tmp_path):
    db, listings, enqueue, take = prepare(scenario, monkeypatch, tmp_path)
    retry = enqueue(0)
    retry.priority = 30
    held = enqueue(3)
    held.payload_json = {**held.payload_json, "execution_provider": "gemini_web"}
    assert take()["task"]["id"] == retry.id
    db.refresh(held)
    assert held.attempt_count == 0


def test_higher_demand_breaks_tie_without_replacing_queued_work(scenario, monkeypatch, tmp_path):
    db, listings, enqueue, take = prepare(scenario, monkeypatch, tmp_path)
    for listing in listings:
        listing.observed_at = listings[3].observed_at
    enqueue(3)
    ready = enqueue(1)
    assert take()["task"]["id"] == ready.id
