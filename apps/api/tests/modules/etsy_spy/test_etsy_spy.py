"""Etsy Spy security, projection, idempotency and offline replay regression."""
from __future__ import annotations

import json
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.database import Base, get_db
from app.modules.authorization.principal import require_authenticated_principal, _require_navigation_access
from app.modules.authorization.navigation_scope import (
    NAVIGATION_MODULES, navigation_for_api_path,
)
from app.modules.etsy_spy.model import (
    EtsySpyAgent, EtsySpySession, EtsySpyKeyword, EtsySpyListing,
    EtsySpyTrademark, EtsySpyLog, EtsySpyBatch, EtsySpyBlacklist, EtsySpyPicked,
    EtsySpyLaterSeed, EtsySpyLaterMatch,
    EtsySpyWinKeyword, EtsySpyParentKeyword, EtsySpySmsStatus,
    EtsySpyReviewReceipt, EtsySpyListingImage, EtsySpyListingIdeaLifecycle,
)
from app.modules.etsy_spy.router import router
from app.modules.etsy_spy.service import create_agent
from app.modules.processing.model import ProcessingJobModel
from app.modules.muse_bridge.model import CamMuseJob
from app.domain.processing.types import JOB_TYPES


TABLES = (
    EtsySpyAgent, EtsySpySession, EtsySpyKeyword, EtsySpyListing,
    EtsySpyTrademark, EtsySpyLog, EtsySpyBatch, EtsySpyBlacklist, EtsySpyPicked,
    EtsySpyLaterSeed, EtsySpyLaterMatch,
    EtsySpyWinKeyword, EtsySpyParentKeyword, EtsySpySmsStatus, EtsySpyReviewReceipt,
    EtsySpyListingImage, EtsySpyListingIdeaLifecycle, ProcessingJobModel, CamMuseJob,
)


@pytest.fixture
def scenario(monkeypatch):
    # Historical Picked-only contract tests explicitly exercise the rollback mode.
    # Eligible behavior is covered below with the feature enabled.
    monkeypatch.setenv("CAM_ETSY_ELIGIBLE_EXTRACTION_ENABLED", "0")
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[model.__table__ for model in TABLES])
    session = Session(engine)
    principal = SimpleNamespace(
        active_tenant_id="boostgame", effective_permissions=frozenset({"etsy_spy.read", "etsy_spy.manage"}),
        platform_admin=False, navigation_modules=frozenset({"etsy-spy"}),
    )
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = lambda: session
    app.dependency_overrides[require_authenticated_principal] = lambda: principal
    with TestClient(app) as client:
        yield client, session, principal
    session.close()
    engine.dispose()


def product(session="session-1", keyword="Santa Claus Rudolph boop shirt",
            title="Rudolph T-Shirt"):
    return {
        "sessionId": session, "keyword": keyword,
        "sourceKind": "search", "listingKey": "1234567890",
        "pageTitle": title, "url": "https://www.etsy.com/listing/1234567890/example",
        "badge": "Bestseller", "searchBadge": "Bestseller",
        "bought24h": None, "views24h": 20, "inCarts": 25,
        "demandScore": 0, "observedAt": "2026-11-06T00:00:00Z",
        "updatedAt": "2026-11-06T00:00:00Z",
        "tmKey": "a" * 64,
    }


def batch(batch_id="batch-1", *, title="Rudolph T-Shirt", matched=None,
          log_at=datetime.now(timezone.utc).isoformat()):
    return {
        "schema_version": 1, "batch_id": batch_id, "cursor": "cursor-a",
        "records": {
            "sessions": [{
                "sessionId": "session-1", "revision": 5, "status": "complete",
                "phase": "shop", "keyword": "Santa Claus Rudolph boop shirt",
                "startedAt": "2026-11-06T00:00:00Z",
                "updatedAt": "2026-11-06T00:00:01Z",
            }],
            "keywords": [{
                "sessionId": "session-1", "id": "node-1", "keyword": "Rudolph T-Shirt",
                "depth": 1, "priority": 0.8, "status": "complete",
                "evidence": ["trending"], "matchedCount": 1,
                "updatedAt": "2026-11-06T00:00:01Z",
            }],
            "listings": [product(title=title)],
            "trademarks": [{
                "checkId": "a" * 64, "kind": "product", "keyword": "Santa Claus Rudolph boop shirt",
                "title": title, "status": "complete", "risk": "potential_conflict",
                "liveCount": 2, "deadCount": 0, "unknownCount": 0,
                "matched": matched if matched is not None else [
                    {"markText": "Rudolph", "serialNumber": "12345678", "liveStatus": "LIVE"},
                ], "source": "TMHunt", "sourceAsOf": "2026-07-24",
                "checkedAt": "2026-11-06T00:00:02Z",
            }],
            "logs": [{
                "eventId": "event-1", "at": datetime.now(timezone.utc).isoformat(),
                "source": "extension", "level": "error", "phase": "search",
                "sessionId": "session-1", "keyword": "Rudolph",
                "message": "Request failed", "stack": "=HYPERLINK(1,2)",
            }],
        },
    }


def pair(client, session, tenant="boostgame"):
    agent, secret = create_agent(session, tenant, "Desktop Spy")
    return agent, {"Authorization": f"Bearer {secret}"}


def sync(client, agent, headers, value):
    return client.post(f"/api/v1/etsy-spy/agents/{agent.id}/sync",
                       content=json.dumps(value, separators=(",", ":")),
                       headers={**headers, "Content-Type": "application/json"})





def test_sms_design_preview_ticket_is_scoped_to_exact_picked_design(scenario, monkeypatch):
    import hashlib
    import importlib
    import io
    from urllib.parse import urlsplit
    from PIL import Image
    from pydantic import SecretStr
    from fastapi.responses import Response
    from app.modules.etsy_spy.router import EXTRACTION_JOB_TYPE

    client, db, _ = scenario
    agent, headers = pair(client, db)
    other_agent, other_headers = pair(client, db, tenant="other")
    listing = "1234567890"
    job_id = "12345678-1234-1234-1234-123456789abc"
    asset_id = "a" * 24
    raw = io.BytesIO()
    Image.new("RGBA", (1440, 1080), (200, 10, 30, 128)).save(raw, "PNG")
    digest = hashlib.sha256(raw.getvalue()).hexdigest()
    db.add(EtsySpyPicked(tenant_id="boostgame", listing_key=listing))
    db.add(ProcessingJobModel(id=job_id, tenant_id="boostgame",
                              entity_type="etsy_listing", entity_id=listing,
                              job_type=EXTRACTION_JOB_TYPE, idempotency_key="sms-preview"))
    db.add(CamMuseJob(tenant_id="boostgame", listing_key=listing,
                      picked_at=datetime.now(timezone.utc), title="Preview",
                      source_state="ready_for_muse", artwork_sha256=digest,
                      artwork_asset_path=f"/api/v1/etsy-spy/image-agents/designs/{job_id}/{asset_id}/original"))
    db.commit()
    routes = importlib.import_module("app.modules.etsy_spy.router")
    muse = importlib.import_module("app.modules.muse_bridge.router")
    monkeypatch.setattr(routes, "get_settings", lambda: SimpleNamespace(
        PUBLIC_APP_URL="https://cam.example.com",
        R2_VIDEO_MEDIA_SIGNING_SECRET=SecretStr("fixture-secret-not-for-production-123456")))
    calls = []
    async def original(_db, tenant, j, a, sha, filename):
        calls.append((tenant, j, a, sha))
        return Response(raw.getvalue(), media_type="image/png")
    monkeypatch.setattr(muse, "_read_original_artwork", original)
    path = f"/api/v1/etsy-spy/agents/{agent.id}/listings/{listing}/sms-design-preview-ticket"
    params = {"design_sha256": digest}
    assert client.post(path, params=params).status_code == 401
    assert client.post(path, params=params, headers=other_headers).status_code == 401
    assert client.post(path.replace(agent.id, other_agent.id), params=params,
                       headers=other_headers).status_code == 404
    assert client.post(path, params={"design_sha256": "b"*64}, headers=headers).status_code == 404
    ticket = client.post(path, params=params, headers=headers)
    assert ticket.status_code == 200, ticket.text
    url = urlsplit(ticket.json()["previewUrl"])
    preview_path = url.path + "?" + url.query
    assert client.get(preview_path.replace(digest, "b"*64)).status_code == 404
    assert not calls
    preview = client.get(preview_path)
    assert preview.status_code == 200
    assert calls == [("boostgame", job_id, asset_id, digest)]
    assert preview.headers["cache-control"] == "private, no-store"
    with Image.open(io.BytesIO(preview.content)) as img:
        assert img.size == (720, 540) and img.mode == "RGB"
    db.delete(db.get(EtsySpyPicked, ("boostgame", listing)))
    db.commit()
    assert client.get(preview_path).status_code == 404


def test_agent_review_intents_confirm_only_after_real_tenant_scoped_action(scenario):
    client, db, _ = scenario
    agent, headers = pair(client, db)
    assert sync(client, agent, headers, batch(
        title="Mountain Scenic T-Shirt")).status_code == 200
    root = f"/api/v1/etsy-spy/agents/{agent.id}/review-intents"
    keyword = "Santa Claus Rudolph boop shirt"
    command = {
        "requestId": "review-test-request-001",
        "listingKey": "1234567890", "action": "pick",
        "keyword": keyword, "evidenceHash": "a" * 32,
    }
    assert client.post(root, json=command).status_code == 401
    assert client.post(root, json={**command, "action": "delete"},
                       headers=headers).status_code == 422
    assert client.post(root, json={**command, "listingKey": "9999999999"},
                       headers=headers).status_code == 409
    assert client.post(root, json={**command, "keyword": "arbitrary unrelated"},
                       headers=headers).status_code == 409
    result = client.post(root, json=command, headers=headers)
    assert result.status_code == 200, result.text
    first = result.json()
    assert first["requestId"] == command["requestId"]
    assert first["status"] == "cam_confirmed"
    assert first["outcome"] == "created"
    assert db.query(EtsySpyPicked).count() == 1
    assert db.query(EtsySpyReviewReceipt).count() == 1
    second = client.post(root, json=command, headers=headers)
    assert second.status_code == 200 and second.json() == first
    assert db.query(EtsySpyPicked).count() == 1
    assert db.query(EtsySpyReviewReceipt).count() == 1
    assert client.post(root, json={**command, "action": "later"},
                       headers=headers).status_code == 409
    assert client.get(root + "/" + command["requestId"],
                      headers=headers).json() == first
    assert client.get(root + "/" + command["requestId"]).status_code == 401
    assert client.post(root, json={
        **command, "requestId": "review-later-conflict-01", "action": "later",
    }, headers=headers).status_code == 409
    other, other_headers = pair(client, db, tenant="different-tenant")
    other_root = f"/api/v1/etsy-spy/agents/{other.id}/review-intents"
    assert client.get(other_root + "/" + command["requestId"],
                      headers=other_headers).status_code == 404
    assert client.post(other_root, json=command,
                       headers=other_headers).status_code == 409
    assert db.query(EtsySpyReviewReceipt).count() == 1

    win = client.post(root, json={**command, "requestId":
        "review-win-keyword-001", "action": "win_keyword"}, headers=headers)
    assert win.status_code == 200, win.text
    assert win.json()["status"] == "cam_confirmed"
    assert db.query(EtsySpyWinKeyword).count() == 1
    assert client.post(root, json={**command, "requestId":
        "review-win-keyword-002", "action": "win_keyword"},
        headers=headers).json()["outcome"] == "already"

    assert client.put("/api/v1/etsy-spy/listings/1234567890/pick",
                      json={"picked": False}).status_code == 200
    later = client.post(root, json={**command,
        "requestId": "review-later-success-01", "action": "later"},
        headers=headers)
    assert later.status_code == 200, later.text
    assert later.json()["status"] == "cam_confirmed"
    assert db.query(EtsySpyLaterSeed).count() == 1
    # Same rule as the CAM web UI: Pick supersedes a manual Later seed.
    picked_after_later = client.post(root, json={**command, "requestId":
        "review-pick-after-later", "action": "pick"}, headers=headers)
    assert picked_after_later.status_code == 200, picked_after_later.text
    assert picked_after_later.json()["status"] == "cam_confirmed"
    assert db.query(EtsySpyLaterSeed).count() == 0



def test_agent_review_shop_first20_carts_item_reviews_are_source_owned(scenario):
    client, db, _ = scenario
    agent, headers = pair(client, db)
    source = batch(batch_id="shop-cart-proof", title="Puppy Sweatshirt")
    source["records"]["listings"][0].update({
        "keyword": "Puppy Sweatshirt", "sourceKind": "shop",
        "sourceKinds": ["shop"], "badge": None, "searchBadge": None,
        "views24h": None, "inCarts": 20, "cartLowerBound": True,
        "itemReviews": 4, "shopPosition": 7,
        "sourceShopUrl": "https://www.etsy.com/shop/PrintStudio",
    })
    result = sync(client, agent, headers, source)
    assert result.status_code == 200, result.text
    eligible = client.get("/api/v1/etsy-spy/listings?pick_state=eligible")
    assert eligible.status_code == 200
    assert any(row["listingKey"] == "1234567890"
               for row in eligible.json()["items"])
    command = {
        "requestId": "review-shop-source-001",
        "listingKey": "1234567890", "action": "later",
        "keyword": "Puppy Sweatshirt", "evidenceHash": "a" * 32,
    }
    route = f"/api/v1/etsy-spy/agents/{agent.id}/review-intents"
    response = client.post(route, headers=headers, json=command)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "cam_confirmed"
    assert db.query(EtsySpyLaterSeed).count() == 1
    # The same Shop listing with only 3 reviews cannot take this bypass.
    unverified = batch(batch_id="shop-insufficient-review",
                       title="Poorly Reviewed Hoodie")
    unverified["records"]["listings"][0].update({
        "keyword": "Poorly Reviewed Hoodie", "sourceKind": "shop",
        "sourceKinds": ["shop"], "listingKey": "2222222222",
        "badge": None, "searchBadge": None, "views24h": None,
        "inCarts": 20, "cartLowerBound": True, "itemReviews": 3,
        "shopPosition": 7, "sourceShopUrl": "https://www.etsy.com/shop/PrintStudio",
    })
    assert sync(client, agent, headers, unverified).status_code == 200
    rejected = client.post(route, headers=headers, json={
        **command, "requestId": "review-shop-rejected-01",
        "listingKey": "2222222222", "keyword": "Poorly Reviewed Hoodie",
    })
    assert rejected.status_code == 409
    assert db.query(EtsySpyReviewReceipt).count() == 1


def test_item_review_assessment_p143_is_source_only_and_preserves_history(scenario):
    client, db, _ = scenario
    agent, headers = pair(client, db)
    source = batch(batch_id="review-p143-001", title="Vintage Merry Sweatshirt")
    listing = source["records"]["listings"][0]
    listing.update({
        "keyword": "Vintage Merry Sweatshirt", "sourceKind": "shop",
        "sourceKinds": ["shop"], "badge": None, "searchBadge": None,
        "views24h": None, "inCarts": 20, "cartLowerBound": True,
        "itemReviews": 38, "shopPosition": 4,
        "sourceShopUrl": "https://www.etsy.com/shop/HolidayStudio",
        "reviewAssessment": {
            "source": "etsy_item_reviews_modal", "status": "observed",
            "verdict": "skip", "reason": "Repeated quality complaints",
            "itemReviews": 38, "average": 4.6,
            "sampled": 25, "pages": 5, "positive": 20, "negative": 5,
            "concerns": [{"key": "quality", "label": "Chất lượng/vải", "count": 2}],
            "evidence": [{"stars": 1, "text": "Quality was poor"}],
        },
    })
    assert sync(client, agent, headers, source).status_code == 200
    rows = client.get("/api/v1/etsy-spy/listings?pick_state=eligible").json()["items"]
    assert len(rows) == 1
    assert rows[0]["itemReviews"] == 38
    assert rows[0]["cartLowerBound"] is True
    assert rows[0]["reviewAssessment"]["verdict"] == "skip"
    assert rows[0]["reviewAssessment"]["average"] == 4.6
    assert rows[0]["reviewAssessment"]["concerns"][0]["count"] == 2
    assert rows[0]["picked"] is False
    assert db.query(EtsySpyPicked).count() == 0
    assert db.query(EtsySpyLaterSeed).count() == 0
    # Later old clients must not delete verified product-level review evidence.
    repeat = batch(batch_id="review-p143-002", title="Vintage Merry Sweatshirt")
    repeat["records"]["listings"][0].update({
        k: v for k, v in listing.items() if k != "reviewAssessment"
    })
    repeat["records"]["listings"][0]["updatedAt"] = "2026-11-20T01:00:00Z"
    assert sync(client, agent, headers, repeat).status_code == 200
    retained = client.get("/api/v1/etsy-spy/listings").json()["items"][0]
    assert retained["reviewAssessment"]["verdict"] == "skip"
    # Shop aggregate metadata must never forge a review assessment.
    fabricated = batch(batch_id="review-p143-003", title="Vintage Theme Hoodie")
    fabricated["records"]["listings"][0].update({
        **{k: v for k, v in listing.items() if k != "reviewAssessment"},
        "listingKey": "2222222222",
        "url": "https://www.etsy.com/listing/2222222222/hoodie",
        "reviewAssessment": {**listing["reviewAssessment"],
                             "source": "shop_aggregate_reviews"},
    })
    assert sync(client, agent, headers, fabricated).status_code == 200
    products = client.get("/api/v1/etsy-spy/listings").json()["items"]
    untrusted = next(x for x in products if x["listingKey"] == "2222222222")
    assert untrusted["reviewAssessment"] is None


def test_sms_receipt_projection_picked_only_and_immutable_sent(scenario):
    client, db, principal = scenario
    agent, headers = pair(client, db)
    assert sync(client, agent, headers, batch()).status_code == 200
    picked_url = "/api/v1/etsy-spy/listings/1234567890/pick"
    assert client.put(picked_url, json={"picked": True}).status_code == 200
    route = f"/api/v1/etsy-spy/agents/{agent.id}/sms-status"
    now = datetime.now(timezone.utc).isoformat()
    present = {"listingId": "1234567890", "status": "sent",
               "smsCode": "307", "smsId": "idea-123",
               "sentAt": now, "updatedAt": now}
    assert client.post(route, json={"items": [present]}).status_code == 401
    assert client.post(route, headers=headers, json={"items": [
        {**present, "smsCode": None, "smsId": None},
    ]}).status_code == 422
    assert client.post(route, headers=headers, json={"items": [
        present, present
    ]}).status_code == 422
    response = client.post(route, headers=headers, json={"items": [present]})
    assert response.status_code == 200, response.text
    assert response.json()["updated"] == 1
    rows = client.get("/api/v1/etsy-spy/listings?pick_state=picked").json()["items"]
    assert rows and rows[0]["smsPush"]["status"] == "sent"
    assert rows[0]["smsPush"]["code"] == "307"
    # A late local snapshot must never turn a confirmed SMS receipt into pending.
    stale = {"listingId": "1234567890", "status": "pending", "updatedAt": now}
    assert client.post(route, headers=headers, json={"items": [stale]}).status_code == 200
    assert client.get("/api/v1/etsy-spy/listings?pick_state=picked").json()["items"][0]["smsPush"]["status"] == "sent"
    # Re-Pick preserves status by Listing ID, not a particular Picked row.
    assert client.put(picked_url, json={"picked": False}).status_code == 200
    assert client.put(picked_url, json={"picked": True}).status_code == 200
    assert client.get("/api/v1/etsy-spy/listings?pick_state=picked").json()["items"][0]["smsPush"]["status"] == "sent"
    # Cross-tenant agent cannot write a status for this tenant's listing.
    other_agent, other_headers = pair(client, db, tenant="other-tenant")
    assert client.post(f"/api/v1/etsy-spy/agents/{other_agent.id}/sms-status",
                       headers=other_headers, json={"items": [present]}).json()["updated"] == 0
    assert db.query(EtsySpySmsStatus).count() == 1
    assert client.get("/api/v1/etsy-spy/listings?pick_state=eligible").json()["items"] == []


def test_win_keyword_notes_are_tenant_scoped_persistent_and_have_no_side_effects(scenario):
    client, db, principal = scenario
    agent, headers = pair(client, db)
    assert sync(client, agent, headers, batch()).status_code == 200
    baseline = client.get("/api/v1/etsy-spy/summary").json()
    baseline_listings = client.get("/api/v1/etsy-spy/listings").json()["total"]
    url = "/api/v1/etsy-spy/win-keywords"

    empty = client.get(url)
    assert empty.status_code == 200 and empty.json() == {"keywords": [], "count": 0}
    saved = client.post(url, json={"keywords": [
        "  Popular   Now! ", "POPULAR now!", "Santa Claus / Rudolph",
    ]})
    assert saved.status_code == 200, saved.text
    assert saved.json()["count"] == 2
    assert saved.json()["keywords"] == ["Popular Now!", "Santa Claus / Rudolph"]
    assert db.query(EtsySpyWinKeyword).count() == 2
    assert client.get(url).json()["keywords"] == saved.json()["keywords"]

    # Notes must not change qualification, blacklist, Pick, summary, or exports.
    assert client.get("/api/v1/etsy-spy/summary").json() == baseline
    assert client.get("/api/v1/etsy-spy/listings").json()["total"] == baseline_listings
    assert client.get("/api/v1/etsy-spy/blacklist").json()["phrases"] == []
    assert "Rudolph T-Shirt" in client.get("/api/v1/etsy-spy/export.csv").text
    assert client.get("/api/v1/etsy-spy/listings?pick_state=picked").json()["total"] == 0

    # Reload-safe, idempotent and tenant-isolated; viewers cannot write.
    assert client.post(url, json={"keywords": ["popular now!"]}).json()["count"] == 2
    principal.active_tenant_id = "other-tenant"
    assert client.get(url).json()["count"] == 0
    assert client.post(url, json={"keywords": ["ANOTHER"]}).json()["count"] == 1
    principal.active_tenant_id = "boostgame"
    assert client.get(url).json()["count"] == 2
    principal.effective_permissions = frozenset({"etsy_spy.read"})
    assert client.post(url, json={"keywords": ["Unauthorised"]}).status_code == 403
    assert client.request("DELETE", url, json={"keyword": "Popular Now!"}).status_code == 403
    principal.effective_permissions = frozenset({"etsy_spy.read", "etsy_spy.manage"})

    assert client.post(url, json={"keywords": []}).status_code == 422
    assert client.post(url, json={"keywords": ["x"]}).status_code == 422
    assert client.post(url, json={"keywords": [123]}).status_code == 422
    assert client.post(url, json={"keywords": ["Z" * 221]}).status_code == 422
    removed = client.request("DELETE", url, json={"keyword": "POPULAR NOW!"})
    assert removed.status_code == 200 and removed.json() == {
        "keywords": ["Santa Claus / Rudolph"], "count": 1}
    assert client.request("DELETE", url, json={"keyword": "POPULAR NOW!"}).json()["count"] == 1
    assert client.get("/api/v1/etsy-spy/summary").json() == baseline


def test_parent_keywords_saved_priorities_and_agent_sync(scenario):
    client, db, principal = scenario
    agent, headers = pair(client, db)
    url = "/api/v1/etsy-spy/parent-keywords"
    remote = f"/api/v1/etsy-spy/agents/{agent.id}/parent-keywords"
    db.add(EtsySpyKeyword(
        tenant_id="boostgame", agent_id=agent.id, source_session_id="seed-session",
        node_id="root-1", parent_id=None, depth=0, priority=50,
        keyword="Santa Claus Rudolph boop shirt", status="done",
    ))
    db.commit()
    original = client.get(url)
    assert original.status_code == 200
    assert original.json()["items"][0]["source"] == "observed"
    assert original.json()["items"][0]["priority"] == 50
    assert client.get(remote, headers=headers).json()["items"] == original.json()["items"]
    assert client.get(remote).status_code == 401

    edited = client.put(url, json={"keyword": "SANTA CLAUS RUDOLPH BOOP SHIRT",
                                   "priority": 90})
    assert edited.status_code == 200
    assert edited.json()["items"][0]["priority"] == 90
    assert edited.json()["items"][0]["source"] == "observed"
    normal = client.put(url, json={
        "keyword": "Santa Claus Rudolph boop shirt", "priority": 0,
    })
    assert normal.status_code == 200
    assert normal.json()["items"][0]["priority"] == 0
    assert client.get(remote, headers=headers).json()["items"][0]["priority"] == 0
    restored = client.put(url, json={
        "keyword": "Santa Claus Rudolph boop shirt", "priority": 90,
    })
    assert restored.status_code == 200
    assert restored.json()["items"][0]["priority"] == 90
    added = client.post(url, json={"keyword": "  Halloween   Ghost Shirt ",
                                  "priority": 75})
    assert added.status_code == 200
    assert added.json()["count"] == 2
    assert added.json()["items"][1]["keyword"] == "Halloween Ghost Shirt"
    assert added.json()["items"][1]["source"] == "manual"
    assert client.post(url, json={"keyword": "halloween ghost shirt",
                                  "priority": 99}).json()["count"] == 2
    assert db.query(EtsySpyParentKeyword).count() == 2
    assert db.query(EtsySpyKeyword).one().priority == 50
    remote_items = client.get(remote, headers=headers)
    assert remote_items.status_code == 200
    assert remote_items.json()["items"][0]["priority"] == 99
    assert remote_items.json()["revision"] != original.json()["revision"]

    for invalid in (-1, 101, 3.5, True, "99"):
        assert client.post(url, json={"keyword": "valid", "priority": invalid}).status_code == 422
    assert client.post(url, json={"keyword": "x", "priority": 50}).status_code == 422
    assert client.post(url, json={"keyword": "a" * 181, "priority": 50}).status_code == 422
    principal.effective_permissions = frozenset({"etsy_spy.read"})
    assert client.put(url, json={"keyword": "Halloween", "priority": 1}).status_code == 403
    principal.active_tenant_id = "another-tenant"
    assert client.get(url).json()["count"] == 0
    principal.active_tenant_id = "boostgame"
    assert client.get(url).json()["count"] == 2


def test_picked_agent_feed_is_full_tenant_scoped_versioned_and_revocable(scenario):
    client, db, principal = scenario
    agent, headers = pair(client, db)
    url = f"/api/v1/etsy-spy/agents/{agent.id}/picked-listings"
    assert client.get(url).status_code == 401
    empty = client.get(url, headers=headers)
    assert empty.status_code == 200, empty.text
    assert empty.headers["cache-control"] == "no-store"
    baseline = empty.json()
    assert baseline["ok"] and baseline["complete"]
    assert baseline["items"] == [] and baseline["total"] == 0
    assert len(baseline["revision"]) == 64

    assert sync(client, agent, headers, batch()).status_code == 200
    pick_url = "/api/v1/etsy-spy/listings/1234567890/pick"
    assert client.put(pick_url, json={"picked": True}).status_code == 200
    picked = client.get(url, headers=headers).json()
    assert picked["complete"] is True and picked["total"] == 1
    assert picked["revision"] != baseline["revision"]
    assert picked["items"][0]["listingId"] == "1234567890"
    assert picked["items"][0]["pickedAt"].endswith("Z")
    assert client.get(url, headers=headers).json() == picked

    # One complete feed includes all picks, sorted by numeric ID, regardless
    # of whether they are still in the active Windows inventory.
    db.add(EtsySpyPicked(tenant_id="boostgame", listing_key="1234567891",
                         picked_at=datetime(2026, 11, 9, tzinfo=timezone.utc)))
    db.commit()
    ordered = client.get(url, headers=headers).json()
    assert [x["listingId"] for x in ordered["items"]] == ["1234567890", "1234567891"]
    assert ordered["total"] == 2 and ordered["revision"] != picked["revision"]

    other_agent, other_headers = pair(client, db, tenant="another-tenant")
    other_url = f"/api/v1/etsy-spy/agents/{other_agent.id}/picked-listings"
    other_snapshot = client.get(other_url, headers=other_headers).json()
    assert other_snapshot["total"] == 0 and other_snapshot["revision"] == baseline["revision"]
    assert client.get(other_url, headers=headers).status_code == 401

    # Local malformed historic rows must be rejected instead of publishing
    # an apparently complete snapshot that could clear valid Windows picks.
    db.add(EtsySpyPicked(tenant_id="boostgame", listing_key="invalid-id",
                         picked_at=datetime(2026, 11, 9, tzinfo=timezone.utc)))
    db.commit()
    assert client.get(url, headers=headers).status_code == 409
    db.query(EtsySpyPicked).filter_by(tenant_id="boostgame", listing_key="invalid-id").delete()
    db.commit()

    assert client.put(pick_url, json={"picked": False}).status_code == 200
    remaining = client.get(url, headers=headers).json()
    assert remaining["total"] == 1 and remaining["items"][0]["listingId"] == "1234567891"

    assert client.post(f"/api/v1/etsy-spy/agents/{agent.id}/revoke").status_code == 200
    assert client.get(url, headers=headers).status_code == 401


def test_listing_idea_agent_export_is_read_only_scoped_and_revocable(scenario, monkeypatch):
    client, db, principal = scenario
    agent, headers = pair(client, db)
    listing_id = "1234567890"
    url = f"/api/v1/etsy-spy/agents/{agent.id}/listings/{listing_id}/listing-idea-preflight"
    assert client.get(url).status_code == 401
    assert client.get(url, headers=headers).status_code == 404
    assert sync(client, agent, headers, batch()).status_code == 200
    db.add(EtsySpyPicked(tenant_id="boostgame", listing_key=listing_id))
    db.commit()
    response = client.get(url, headers=headers)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    result = response.json()
    assert result["agent_export"] is True
    assert result["listingKey"] == listing_id
    assert result["source"]["title"] == "Rudolph T-Shirt"
    assert result["submitted_to_sms"] is False
    assert result["ready_for_sms_submit"] is False
    assert "google_drive_video_links_missing" in result["warnings"]
    assert result["sms_video_fields"] == []
    assert client.put(url, headers=headers, json={}).status_code == 405

    # No access across tenants, or with a dedicated image agent credential.
    other, other_headers = pair(client, db, tenant="another-tenant")
    other_url = url.replace(agent.id, other.id)
    assert client.get(other_url, headers=other_headers).status_code == 404
    assert client.get(url, headers=other_headers).status_code == 401
    image, secret = create_agent(db, "boostgame", "CAM Image Agent / test")
    assert client.get(url.replace(agent.id, image.id),
                      headers={"Authorization": f"Bearer {secret}"}).status_code == 403

    # Verify privacy filtering even with populated private-media projections.
    import importlib
    routes = importlib.import_module("app.modules.etsy_spy.router")
    design = {"id": "a", "position": "front", "output_sha256": "a" * 64,
              "thumbnail_url": "PRIVATE_IMAGE", "original_url": "PRIVATE_MASTER"}
    result["designs"] = [design]
    result["selected_design"] = design
    result["video_ugc"] = {"status": "saved", "count": 1, "videos": [
        {"aspectRatio": "9:16", "qaStatus": "pass", "storageVerified": True,
         "url": "PRIVATE_VIDEO", "posterUrl": "PRIVATE_POSTER",
         "drive_file_id": "PRIVATE_DRIVE_ID"}]}
    monkeypatch.setattr(routes, "_listing_idea_preflight_view", lambda *args: result)
    media = client.get(url, headers=headers)
    assert media.status_code == 200, media.text
    assert "PRIVATE_" not in media.text
    assert media.json()["video_ugc"]["videos"][0]["aspectRatio"] == "9:16"
    monkeypatch.setattr(routes, "_auto_later_ids", lambda tenant: {"1234567890"})
    assert client.get(url, headers=headers).status_code == 404
    monkeypatch.setattr(routes, "_auto_later_ids", lambda tenant: set())
    db.delete(db.get(EtsySpyPicked, ("boostgame", listing_id)))
    db.commit()
    assert client.get(url, headers=headers).status_code == 404
    assert client.post(f"/api/v1/etsy-spy/agents/{agent.id}/revoke").status_code == 200
    assert client.get(url, headers=headers).status_code == 401


def test_admin_pair_secret_only_once_and_reader_cannot_pair(scenario):
    client, db, principal = scenario
    assert client.post("/api/v1/etsy-spy/agents",
        json={"name": "CAM Image Agent / counterfeit"}).status_code == 422
    created = client.post("/api/v1/etsy-spy/agents", json={"name": "Desktop Spy"})
    assert created.status_code == 201, created.text
    token = created.json()["token"]
    assert len(token) >= 64
    listed = client.get("/api/v1/etsy-spy/agents").json()["items"]
    assert len(listed) == 1
    assert token not in json.dumps(listed)
    principal.effective_permissions = frozenset({"etsy_spy.read"})
    denied = client.post("/api/v1/etsy-spy/agents", json={"name": "Unauthorized"})
    assert denied.status_code == 403


def test_summary_picked_source_image_completeness_tracks_qualified_distinct_listings(scenario):
    client, db, principal = scenario
    agent, headers = pair(client, db)
    assert sync(client, agent, headers, batch("image-source-1")).status_code == 200
    assert client.get("/api/v1/etsy-spy/summary").json()["picked_images"] == {
        "checked": 0, "complete": 0, "missing": 0,
    }
    pick_url = "/api/v1/etsy-spy/listings/1234567890/pick"
    assert client.put(pick_url, json={"picked": True}).status_code == 200
    assert client.get("/api/v1/etsy-spy/summary").json()["picked_images"] == {
        "checked": 1, "complete": 0, "missing": 1,
    }
    partial = batch("image-source-2")
    partial["records"]["listings"][0]["updatedAt"] = "2026-11-06T00:00:05Z"
    partial["records"]["listings"][0]["thumbnailUrl"] = (
        "https://i.etsystatic.com/123/il_170x135.test.jpg"
    )
    assert sync(client, agent, headers, partial).status_code == 200
    assert client.get("/api/v1/etsy-spy/summary").json()["picked_images"]["missing"] == 1

    full = batch("image-source-3")
    full["records"]["listings"][0]["updatedAt"] = "2026-11-06T00:00:10Z"
    full["records"]["listings"][0]["fullImageUrl"] = (
        "https://i.etsystatic.com/123/il_fullxfull.test.jpg"
    )
    assert sync(client, agent, headers, full).status_code == 200
    assert client.get("/api/v1/etsy-spy/summary").json()["picked_images"] == {
        "checked": 1, "complete": 1, "missing": 0,
    }
    assert client.put(pick_url, json={"picked": False}).status_code == 200
    assert client.get("/api/v1/etsy-spy/summary").json()["picked_images"] == {
        "checked": 0, "complete": 0, "missing": 0,
    }
    principal.active_tenant_id = "another-tenant"
    assert client.get("/api/v1/etsy-spy/summary").json()["picked_images"] == {
        "checked": 0, "complete": 0, "missing": 0,
    }


def test_listing_thumbnail_and_full_image_urls_sync_without_binary_or_data_loss(scenario):
    client, db, _principal = scenario
    agent, headers = pair(client, db)
    image = batch("image-batch-1")
    item = image["records"]["listings"][0]
    item["thumbnailUrl"] = "https://i.etsystatic.com/123/il_170x135.primary.jpg"
    item["fullImageUrl"] = "https://i.etsystatic.com/123/il_fullxfull.primary.jpg"
    response = sync(client, agent, headers, image)
    assert response.status_code == 200, response.text
    first = client.get("/api/v1/etsy-spy/listings").json()["items"][0]
    assert first["thumbnailUrl"] == item["thumbnailUrl"]
    assert first["fullImageUrl"] == item["fullImageUrl"]
    assert first["metadata"]["thumbnailUrl"] == item["thumbnailUrl"]

    # A newer Windows checkpoint lacking image fields preserves old URLs.
    missing = batch("image-batch-2")
    missing["records"]["listings"][0]["updatedAt"] = "2026-11-06T00:00:10Z"
    assert sync(client, agent, headers, missing).status_code == 200
    retained = client.get("/api/v1/etsy-spy/listings").json()["items"][0]
    assert retained["thumbnailUrl"] == item["thumbnailUrl"]
    assert retained["fullImageUrl"] == item["fullImageUrl"]

    # Neither untrusted origins nor data/blob URLs may reach the API response.
    invalid = batch("image-batch-3")
    invalid_item = invalid["records"]["listings"][0]
    invalid_item["updatedAt"] = "2026-11-06T00:00:20Z"
    invalid_item["thumbnailUrl"] = "https://evil.example.org/img.jpg"
    invalid_item["fullImageUrl"] = "data:image/svg+xml;base64,PHN2Zz4="
    assert sync(client, agent, headers, invalid).status_code == 200
    still_safe = client.get("/api/v1/etsy-spy/listings").json()["items"][0]
    assert still_safe["thumbnailUrl"] == item["thumbnailUrl"]
    assert still_safe["fullImageUrl"] == item["fullImageUrl"]


def test_sync_is_idempotent_and_title_only_tm_conflicts(scenario):
    client, db, principal = scenario
    agent, headers = pair(client, db)
    first_payload = batch()
    first = sync(client, agent, headers, first_payload)
    assert first.status_code == 200, first.text
    assert first.json()["rows"] == 5
    replay = sync(client, agent, headers, first_payload)
    assert replay.status_code == 200 and replay.json()["replayed"]
    assert client.get("/api/v1/etsy-spy/summary").json()["listings"] == 1
    items = client.get("/api/v1/etsy-spy/listings").json()["items"]
    assert len(items) == 1 and items[0]["tm"] == "LIVE"
    assert items[0]["badge"] == "Bestseller" and items[0]["bought24h"] is None
    assert items[0]["tmMatches"][0]["serialNumber"] == "12345678"
    tamper = batch()
    tamper["cursor"] = "modified_same_batch"
    assert sync(client, agent, headers, tamper).status_code == 409
    # A search keyword match does NOT make an unrelated product title conflicting.
    second = batch("batch-2", matched=[
        {"markText": "Santa Claus", "serialNumber": "99999999", "liveStatus": "LIVE"},
    ])
    assert sync(client, agent, headers, second).status_code == 200
    assert client.get("/api/v1/etsy-spy/listings").json()["items"][0]["tm"] == "no_match"


def test_tenant_isolation_navigation_and_revocation(scenario):
    client, db, principal = scenario
    agent, headers = pair(client, db, tenant="another-tenant")
    assert sync(client, agent, headers, batch()).status_code == 200
    assert client.get("/api/v1/etsy-spy/summary").json()["listings"] == 0
    assert client.get("/api/v1/etsy-spy/listings").json()["total"] == 0
    assert client.get("/api/v1/etsy-spy/trademarks").json()["total"] == 0
    assert client.post(f"/api/v1/etsy-spy/agents/{agent.id}/revoke").status_code == 404
    principal.active_tenant_id = "another-tenant"
    assert client.post(f"/api/v1/etsy-spy/agents/{agent.id}/revoke").status_code == 200
    assert sync(client, agent, headers, batch("next")).status_code == 401
    assert navigation_for_api_path("/api/v1/etsy-spy/listings") == "etsy-spy"
    assert NAVIGATION_MODULES["etsy-spy"] == {"etsy_spy.read", "etsy_spy.manage"}
    principal.navigation_modules = frozenset({"realistic-review-ugc"})
    with pytest.raises(HTTPException) as exc:
        _require_navigation_access(principal, "/api/v1/etsy-spy/listings")
    assert exc.value.status_code == 403


def test_offline_data_retention_search_sort_pagination_and_csv(scenario):
    client, db, principal = scenario
    agent, headers = pair(client, db)
    assert sync(client, agent, headers, batch()).status_code == 200
    agent.last_seen_at = datetime.now(timezone.utc) - timedelta(minutes=20)
    db.commit()
    summary = client.get("/api/v1/etsy-spy/summary").json()
    assert summary["source_status"] == "offline" and summary["listings"] == 1
    response = client.get("/api/v1/etsy-spy/listings", params={
        "q": "Rudolph", "sort": "inCarts", "dir": "desc", "page": 1, "page_size": 50,
    })
    assert response.status_code == 200 and response.json()["total"] == 1
    assert response.json()["source_status"] == "offline"
    for size in (200, 400, 1000):
        page = client.get("/api/v1/etsy-spy/listings", params={"page_size": size})
        assert page.status_code == 200
        assert page.json()["page_size"] == size
    assert client.get("/api/v1/etsy-spy/listings", params={"page_size": 1001}).status_code == 422
    csv_response = client.get("/api/v1/etsy-spy/export.csv", params={"q": "Rudolph"})
    assert csv_response.status_code == 200 and "Rudolph T-Shirt" in csv_response.text
    logs_csv = client.get("/api/v1/etsy-spy/logs/export.csv")
    assert "'=HYPERLINK" in logs_csv.text
    assert client.get("/api/v1/etsy-spy/logs/stats").json()["errors"] == 1


def test_picked_special_columns_sort_across_pages_without_cross_tenant_leak(scenario):
    client, db, _ = scenario
    agent, headers = pair(client, db)
    keys = ("1234500401", "1234500402", "1234500403")
    payload = batch("sort-all-picked")
    payload["records"]["listings"] = [
        {**product(title=title), "listingKey": key,
         "url": f"https://www.etsy.com/listing/{key}/test"}
        for key, title in zip(keys, ("Zebra Shirt", "Apple Shirt", "Charlie Shirt"))
    ]
    result = sync(client, agent, headers, payload)
    assert result.status_code == 200, result.text
    for key in keys:
        db.add(EtsySpyPicked(tenant_id="boostgame", listing_key=key))
    for row in db.query(EtsySpyListing).filter(
        EtsySpyListing.tenant_id == "boostgame",
        EtsySpyListing.listing_key.in_(keys)
    ).all():
        # JSON is replaced, not mutated in-place, for SQLAlchemy change tracking.
        keywords = {keys[0]: ["zebra shirt"], keys[1]: ["apple shirt"],
                    keys[2]: []}[row.listing_key]
        row.metadata_json = {**(row.metadata_json or {}), "keywordSms": keywords}
    for num, key in enumerate((keys[0], keys[0], keys[1])):
        db.add(ProcessingJobModel(
            tenant_id="boostgame", job_type="etsy_design_extract",
            entity_type="etsy_listing", entity_id=key,
            idempotency_key=f"sort-design-{num}",
            status="completed", payload_json={"design_assets": []},
        ))
    for key, state in ((keys[0], "processing"), (keys[1], "completed")):
        db.add(ProcessingJobModel(
            tenant_id="boostgame", job_type="etsy_tiktok_listing_generate",
            entity_type="etsy_listing", entity_id=key,
            idempotency_key=f"sort-tiktok-{key}",
            status=state, payload_json={},
        ))
    for num, key in enumerate((keys[0], keys[1], keys[1])):
        db.add(EtsySpyListingImage(
            tenant_id="boostgame", listing_key=key,
            pack_id="sp-" + ("a" if key == keys[0] else "b") * 40,
            slot=1 if num < 2 else 2, garment_code="C1717",
            design_sha256="a" * 64, source_sha256="b" * 64,
            placement="front", drive_folder_id="folder",
            drive_thumbnail_folder_id="thumb",
            output_sha256="c" * 64, thumbnail_sha256="d" * 64,
            drive_file_id="image-id", drive_thumbnail_id="thumb-id",
        ))
    # An unrelated tenant must not change any ranking.
    db.add(ProcessingJobModel(
        tenant_id="other-tenant", job_type="etsy_design_extract",
        entity_type="etsy_listing", entity_id=keys[2],
        idempotency_key="other-sort-design", status="completed",
        payload_json={},
    ))
    # Sort by the number of *verified managed-Drive* UGC videos displayed in
    # each row, not receipt count, job status or unverified render attempts.
    def saved_video(aspect: str, *, verified: bool = True):
        return {
            "storageVerified": verified, "storage_provider": "google_drive_managed",
            "drive_file_id": "file-" + aspect, "drive_folder_id": "folder-" + aspect,
        }

    for key, uploads in (
        (keys[0], {"9:16": saved_video("9:16")}),
        (keys[1], {"9:16": saved_video("9:16"),
                   "16:9": saved_video("16:9")}),
        (keys[2], {"9:16": saved_video("9:16", verified=False)}),
    ):
        db.add(CamMuseJob(
            tenant_id="boostgame", listing_key=key,
            picked_at=datetime.now(timezone.utc), title="UGC test " + key,
            source_state="ready", status="saved",
            output_receipts={"drive_uploads": uploads},
        ))
    # Same listing key in another tenant must never affect boostgame sorting.
    db.add(EtsySpyPicked(tenant_id="other-tenant", listing_key=keys[2]))
    db.add(CamMuseJob(
        tenant_id="other-tenant", listing_key=keys[2],
        picked_at=datetime.now(timezone.utc), title="Other tenant videos",
        source_state="ready", status="saved",
        output_receipts={"drive_uploads": {
            "9:16": saved_video("9:16"), "16:9": saved_video("16:9"),
        }},
    ))
    db.commit()

    endpoint = "/api/v1/etsy-spy/listings"
    expected = {
        "design": (keys[0], keys[1], keys[2]),
        "tiktokListing": (keys[1], keys[0], keys[2]),
        "listingImage": (keys[1], keys[0], keys[2]),
        "videoUgc": (keys[1], keys[0], keys[2]),
        "keywordSms": (keys[0], keys[2], keys[1]),
    }
    for column, descending in expected.items():
        for direction in ("asc", "desc"):
            page_keys = []
            for page in (1, 2, 3):
                response = client.get(endpoint, params={
                    "pick_state": "picked", "sort": column, "dir": direction,
                    "page_size": 1, "page": page,
                })
                assert response.status_code == 200, (column, direction, response.text)
                body = response.json()
                assert body["total"] == 3
                page_keys.append(body["items"][0]["listingKey"])
                if column == "videoUgc":
                    expected_counts = {keys[0]: 1, keys[1]: 2, keys[2]: 0}
                    assert body["items"][0]["videoUgc"]["count"] == expected_counts[page_keys[-1]]
            if direction == "desc":
                assert tuple(page_keys) == descending, (column, page_keys)
            elif column == "tiktokListing":
                # The missing latest job is last even in ascending order.
                assert tuple(page_keys) == (keys[0], keys[1], keys[2])
            else:
                assert tuple(page_keys) == tuple(reversed(descending)), (column, page_keys)


def test_sms_listing_ideas_numeric_sort_across_pages(scenario):
    from app.modules.etsy_spy.listing_sms_sync import RECEIPT_KEY

    client, db, _ = scenario
    agent, headers = pair(client, db)
    keys = tuple(f"12345009{i:02d}" for i in range(1, 7))
    payload = batch("sort-listing-ideas")
    payload["records"]["listings"] = [
        {**product(title="Rudolph Shirt"), "listingKey": key,
         "url": f"https://www.etsy.com/listing/{key}/test"} for key in keys
    ]
    result = sync(client, agent, headers, payload)
    assert result.status_code == 200, result.text
    for i, key in enumerate(keys):
        draft = None
        if i == 2:
            draft = {RECEIPT_KEY: {"etsy_id": key, "idea_id": "00000000-0000-4000-8000-000000000022",
                                  "idea_code": "I100"}}
        elif i == 4:
            draft = {RECEIPT_KEY: {"etsy_id": key, "idea_id": "invalid",
                                  "idea_code": "I999999"}}
        db.add(EtsySpyPicked(tenant_id="boostgame", listing_key=key, listing_idea_draft=draft))
    now = datetime.now(timezone.utc)
    for tenant, key, n, status, uid in [
        ("boostgame", keys[0], 9, "open", 1),
        ("boostgame", keys[1], 11, "discarded", 2),
        ("boostgame", keys[1], 1742, "deleted", 3),
        ("boostgame", keys[5], 999999999999, "open", 4),
        ("other-tenant", keys[3], 999999999999, "open", 5),
    ]:
        db.add(EtsySpyListingIdeaLifecycle(
            tenant_id=tenant, listing_key=key,
            idea_id=f"00000000-0000-4000-8000-{uid:012d}",
            idea_code=f"I{n}", status=status, workflow="idea",
            observed_at=now, evidence="test",
        ))
    db.commit()
    expected = {
        "asc": [keys[0], keys[2], keys[1], keys[5], keys[3], keys[4]],
        "desc": [keys[5], keys[1], keys[2], keys[0], keys[3], keys[4]],
    }
    for direction, order in expected.items():
        result_keys = []
        for page in range(1, 7):
            response = client.get("/api/v1/etsy-spy/listings", params={
                "pick_state": "picked", "sort": "listingIdeas", "dir": direction,
                "page_size": 1, "page": page,
            })
            assert response.status_code == 200, response.text
            result = response.json()
            assert result["total"] == 6
            result_keys.append(result["items"][0]["listingKey"])
        assert result_keys == order

    overview = client.get("/api/v1/etsy-spy/summary")
    assert overview.status_code == 200, overview.text
    assert overview.json()["picked"] == 6
    assert overview.json()["picked_ideas"] == {"unlisted": 2, "listed": 3, "discarded": 1}

    # The optional Picked display filter must apply to the full result and
    # its total, before page_size and offsets. Old clients remain unfiltered.
    for mode, wanted in {
        "active": [keys[5], keys[2], keys[0], keys[3], keys[4]],
        "unlisted": [keys[3], keys[4]],
        "listed": [keys[5], keys[2], keys[0]],
        "discarded": [keys[1]],
        "all": expected["desc"],
    }.items():
        actual = []
        for page in range(1, len(wanted) + 1):
            response = client.get("/api/v1/etsy-spy/listings", params={
                "pick_state": "picked", "sort": "listingIdeas", "dir": "desc",
                "listing_ideas": mode, "page_size": 1, "page": page,
            })
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["total"] == len(wanted)
            actual.append(body["items"][0]["listingKey"])
        assert actual == wanted

    # Mixed active/discarded links follow the existing discard precedence.
    # A historical receipt superseded by a deleted lifecycle row must not
    # make that product appear active again.
    db.add(EtsySpyListingIdeaLifecycle(
        tenant_id="boostgame", listing_key=keys[0],
        idea_id="00000000-0000-4000-8000-000000000091", idea_code="I91",
        status="discarded", workflow="idea", observed_at=now, evidence="test",
    ))
    db.add(EtsySpyListingIdeaLifecycle(
        tenant_id="boostgame", listing_key=keys[2],
        idea_id="00000000-0000-4000-8000-000000000022", idea_code="I100",
        status="deleted", workflow=None, observed_at=now, evidence="test",
    ))
    db.commit()
    overview = client.get("/api/v1/etsy-spy/summary")
    assert overview.status_code == 200, overview.text
    assert overview.json()["picked"] == 6
    assert overview.json()["picked_ideas"] == {"unlisted": 2, "listed": 1, "discarded": 3}
    for mode, wanted in {
        "active": {keys[3], keys[4], keys[5]},
        "discarded": {keys[0], keys[1], keys[2]},
    }.items():
        response = client.get("/api/v1/etsy-spy/listings", params={
            "pick_state": "picked", "listing_ideas": mode,
        })
        assert response.status_code == 200, response.text
        assert response.json()["total"] == len(wanted)
        assert {item["listingKey"] for item in response.json()["items"]} == wanted
    assert client.get("/api/v1/etsy-spy/listings", params={
        "pick_state": "picked", "listing_ideas": "unknown",
    }).status_code == 422
    assert client.get("/api/v1/etsy-spy/listings", params={
        "pick_state": "eligible", "listing_ideas": "active",
    }).status_code == 422


def test_media_source_sort_counts_all_saved_images_across_pages(scenario):
    client, db, _ = scenario
    agent, headers = pair(client, db)
    keys = ("1234500501", "1234500502", "1234500503")
    payload = batch("sort-media-sources")
    payload["records"]["listings"] = [
        {**product(title="Shirt " + key), "listingKey": key,
         "url": f"https://www.etsy.com/listing/{key}/test"}
        for key in keys
    ]
    assert sync(client, agent, headers, payload).status_code == 200
    for key in keys:
        db.add(EtsySpyPicked(tenant_id="boostgame", listing_key=key))
    lite = "11111111-1111-4111-8111-111111111111"
    foreign = "22222222-2222-4222-8222-222222222222"
    for job_id, tenant, key in [(lite, "boostgame", keys[0]),
                                (foreign, "other-tenant", keys[1])]:
        db.add(ProcessingJobModel(id=job_id, tenant_id=tenant,
            job_type="cam_muse_image_lite", entity_type="cam_muse_image",
            entity_id=key, idempotency_key=job_id, status="completed"))
    entries = [
        ("boostgame", keys[0], 1, "C1717", None, None),
        ("boostgame", keys[0], 2, "C1717", lite, None),
        ("boostgame", keys[0], 3, "G500", "cam-image-pack-test", None),
        ("boostgame", keys[1], 1, "C1717", None, {"color_source": "generation_plan"}),
        ("boostgame", keys[1], 2, "C1717", None, None),
        ("boostgame", keys[1], 3, "G500", None, {"color_source": "verified_muse_plan"}),
        ("boostgame", keys[1], 4, "G500", foreign, None),
        ("other-tenant", keys[2], 1, "C1717", "cam-image-other", None),
    ]
    for tenant, key, slot, garment, job, meta in entries:
        db.add(EtsySpyListingImage(
            tenant_id=tenant, listing_key=key, pack_id="sp-" + "a"*40, slot=slot,
            garment_code=garment, design_sha256="a"*64, source_sha256="b"*64,
            placement="front", drive_folder_id="folder",
            drive_thumbnail_folder_id="thumb", output_sha256="c"*64,
            thumbnail_sha256="d"*64, drive_file_id="image-id", drive_thumbnail_id="thumb-id",
            source_job_id=job, sms_color_metadata=meta,
        ))
    db.commit()
    expected = {
        "listingImage": (keys[1], keys[0], keys[2]),
        "listingImageMuse": (keys[0], keys[1], keys[2]),
        "listingImageExtension": (keys[1], keys[0], keys[2]),
    }
    counts = {keys[0]: {"extension": 1, "muse": 2, "unknown": 0},
              keys[1]: {"extension": 2, "muse": 1, "unknown": 1},
              keys[2]: {"extension": 0, "muse": 0, "unknown": 0}}
    for column, descending in expected.items():
        for direction in ("asc", "desc"):
            seen = []
            for page in (1, 2, 3):
                response = client.get("/api/v1/etsy-spy/listings", params={
                    "pick_state": "picked", "sort": column, "dir": direction,
                    "page_size": 1, "page": page,
                })
                assert response.status_code == 200, response.text
                body = response.json()
                assert body["total"] == 3
                item = body["items"][0]
                seen.append(item["listingKey"])
                actual = {source: sum(b["generationCounts"][source] for b in item["listingImages"])
                          for source in ("extension", "muse", "unknown")}
                assert actual == counts[item["listingKey"]]
            assert tuple(seen) == (descending if direction == "desc" else tuple(reversed(descending)))


def test_observed_day_buckets_start_at_6am_vietnam_and_follow_visible_eligibility(scenario):
    client, db, _ = scenario
    agent, headers = pair(client, db)
    vn = ZoneInfo("Asia/Ho_Chi_Minh")
    today = (datetime.now(vn) - timedelta(hours=6)).date()
    today_start = datetime.combine(today, time(6), tzinfo=vn).astimezone(timezone.utc)
    def utc_iso(moment):
        return moment.isoformat().replace("+00:00", "Z")
    observations = [
        ("1234567890", today_start - timedelta(seconds=1)),
        ("1234567891", today_start),
        ("1234567892", today_start + timedelta(days=1, seconds=-1)),
        ("1234567893", today_start + timedelta(days=1)),
    ]
    payload = batch("observed-buckets")
    payload["records"]["listings"] = [
        {**product(title=f"Rudolph shirt {index}"), "listingKey": listing_id,
         "url": f"https://www.etsy.com/listing/{listing_id}/test",
         "observedAt": utc_iso(moment)}
        for index, (listing_id, moment) in enumerate(observations)
    ]
    assert sync(client, agent, headers, payload).status_code == 200
    base = "/api/v1/etsy-spy/listings"
    yesterday = (today - timedelta(days=1)).isoformat()
    today_key = today.isoformat()
    tomorrow = (today + timedelta(days=1)).isoformat()
    assert client.get(base, params={"observed_day": yesterday}).json()["total"] == 1
    today_result = client.get(base, params={"observed_day": today_key}).json()
    assert today_result["total"] == 2
    assert {row["listingKey"] for row in today_result["items"]} == {
        "1234567891", "1234567892"}
    assert client.get(base, params={"observed_day": tomorrow}).json()["total"] == 1
    assert client.get(base, params={"observed_day": "not-a-date"}).status_code == 422
    assert client.get(base, params={"observed_day": "2026-02-30"}).status_code == 422
    csv_text = client.get("/api/v1/etsy-spy/export.csv",
                          params={"observed_day": today_key}).text
    assert "1234567891" in csv_text and "1234567892" in csv_text
    assert "1234567890" not in csv_text and "1234567893" not in csv_text

    buckets = client.get("/api/v1/etsy-spy/listings/observed-days")
    assert buckets.status_code == 200, buckets.text
    body = buckets.json()
    assert body["timezone"] == "Asia/Ho_Chi_Minh" and body["start_hour"] == 6
    assert len(body["items"]) == 10
    extended = client.get("/api/v1/etsy-spy/listings/observed-days", params={"day_count": 28})
    assert extended.status_code == 200, extended.text
    assert len(extended.json()["items"]) == 28
    assert extended.json()["items"][:10] == body["items"]
    assert len({entry["day"] for entry in extended.json()["items"]}) == 28
    assert client.get("/api/v1/etsy-spy/listings/observed-days",
                      params={"day_count": 29}).status_code == 422
    assert body["items"][0] == {"day": today_key, "count": 2, "pickedCount": 0}
    assert body["items"][1] == {"day": yesterday, "count": 1, "pickedCount": 0}
    assert len({entry["day"] for entry in body["items"]}) == 10

    # A Pick removes the listing from both the daily card and Eligible listings.
    picked = client.put(base + "/1234567891/pick", json={"picked": True})
    assert picked.status_code == 200, picked.text
    assert client.get(base, params={"observed_day": today_key}).json()["total"] == 1
    # Freeze the Pick action within this 06:00 business day. Running the test
    # between midnight and 06:00 local time otherwise assigns it to yesterday.
    pick_record = db.get(EtsySpyPicked, ("boostgame", "1234567891"))
    assert pick_record is not None
    pick_record.picked_at = today_start
    db.commit()
    assert client.get(base, params={
        "observed_day": today_key, "pick_state": "picked"}).json()["total"] == 1
    updated = client.get(base + "/observed-days").json()["items"]
    assert updated[0] == {"day": today_key, "count": 1, "pickedCount": 1}
    assert updated[1] == {"day": yesterday, "count": 1, "pickedCount": 0}
    # Pick time, not original product observation, determines the Pick bucket.
    pick_record.picked_at = today_start - timedelta(microseconds=1)
    db.commit()
    boundary = client.get(base + "/observed-days").json()["items"]
    assert boundary[0]["pickedCount"] == 0
    assert boundary[1]["pickedCount"] == 1
    pick_record.picked_at = today_start
    db.commit()

    # Blacklist hides eligible observations but never erases the Pick decision.
    assert client.post("/api/v1/etsy-spy/blacklist",
                       json={"phrases": ["Rudolph"]}).status_code == 200
    blacklisted_bucket = client.get(base + "/observed-days").json()["items"][0]
    assert blacklisted_bucket["count"] == 0
    assert blacklisted_bucket["pickedCount"] == 1
    assert client.get(base, params={"observed_day": today_key}).json()["total"] == 0
    assert client.delete("/api/v1/etsy-spy/blacklist/rudolph").status_code == 200
    assert client.get(base + "/observed-days").json()["items"][0]["count"] == 1
    assert client.put(base + "/1234567891/pick", json={"picked": False}).status_code == 200
    assert client.get(base + "/observed-days").json()["items"][0]["pickedCount"] == 0



def test_daily_topic_badges_count_unique_listings_and_filter_by_day(scenario):
    client, db, principal = scenario
    agent, headers = pair(client, db)
    vn = ZoneInfo("Asia/Ho_Chi_Minh")
    today = (datetime.now(vn) - timedelta(hours=6)).date()
    start = datetime.combine(today, time(6), tzinfo=vn).astimezone(timezone.utc)
    observed_at = (start + timedelta(hours=1)).isoformat()
    rows = [
        ("1234567890", "Santa's Favorite Sweatshirt", "Santa Shirt"),
        ("1234567891", "Christmas Film Shirt", "White Christmas Movie"),
        ("1234567892", "Family Thanksgiving shirt", "Family"),
        ("1234567893", "Reading Bookworm Tee", "Bookworm"),
        ("1234567894", "Gaming Shirt", "Video Games Shirt"),
        ("1234567895", "Silly Goose Graphic", "Goose"),
        ("1234567896", "Unknown Illustrated Tee", "Abstract design shirt"),
    ]
    payload = batch("day-group-primary")
    payload["records"]["listings"] = [
        {**product(title=title, keyword=keyword), "listingKey": key,
         "url": f"https://www.etsy.com/listing/{key}/test",
         "observedAt": observed_at, "updatedAt": observed_at}
        for key, title, keyword in rows
    ]
    assert sync(client, agent, headers, payload).status_code == 200
    duplicate = batch("day-group-repeat")
    duplicate["records"]["listings"] = [
        {**product(title="Unknown Illustrated Tee", keyword="Christmas T-shirt",
                   session="second-source"), "listingKey": "1234567896",
         "url": "https://www.etsy.com/listing/1234567896/test",
         "observedAt": observed_at, "updatedAt": observed_at},
    ]
    assert sync(client, agent, headers, duplicate).status_code == 200

    day = today.isoformat()
    path = "/api/v1/etsy-spy/listings"
    grouped = client.get(path + "/observed-day-groups", params={"day": day})
    assert grouped.status_code == 200, grouped.text
    data = grouped.json()
    assert data["day"] == day and data["total"] == 6
    counts = {entry["key"]: entry["count"] for entry in data["items"]}
    assert counts == {
        "christmas": 3, "books": 1,
        "gaming": 1, "animals": 1,
    }
    # Seasonal titles are automatically routed to Later, not Eligible.
    later_grouped = client.get(path + "/observed-day-groups", params={
        "day": day, "pick_state": "later"}).json()
    assert later_grouped["total"] == 1
    assert {entry["key"]: entry["count"] for entry in later_grouped["items"]} == {
        "thanksgiving": 1,
    }
    assert sum(counts.values()) == data["total"]
    # /listings can return repeated Search/Shop rows. Daily cards and
    # topic badges deliberately count distinct Etsy Listing IDs.
    unfiltered = client.get(path, params={"observed_day": day}).json()
    assert len({entry["listingKey"] for entry in unfiltered["items"]}) == 6
    christmas = client.get(path, params={
        "observed_day": day, "group": "christmas"}).json()
    assert christmas["total"] >= 3  # One listing may have multiple source rows.
    assert {item["listingKey"] for item in christmas["items"]} == {
        "1234567890", "1234567891", "1234567896"}
    assert "1234567892" not in {item["listingKey"] for item in christmas["items"]}
    csv = client.get("/api/v1/etsy-spy/export.csv", params={
        "observed_day": day, "group": "books"})
    assert csv.status_code == 200 and "1234567893" in csv.text
    assert "1234567890" not in csv.text
    all_christmas = client.get(path, params={"group": "christmas"})
    assert all_christmas.status_code == 200, all_christmas.text
    assert {item["listingKey"] for item in all_christmas.json()["items"]} == {
        "1234567890", "1234567891", "1234567896"}
    assert client.get(path, params={"observed_day": day, "group": "fake"}).status_code == 422
    assert client.get(path + "/observed-day-groups", params={
        "day": "not-a-date"}).status_code == 422
    assert client.put(path + "/1234567890/pick",
                      json={"picked": True}).status_code == 200
    after_pick = client.get(path + "/observed-day-groups",
                            params={"day": day}).json()
    assert after_pick["total"] == 5
    assert {g["key"]: g["count"] for g in after_pick["items"]}["christmas"] == 2
    # Future Scout inventory pushes inherit the same deterministic category
    # rules immediately, without any manual categorization/backfill job.
    fresh_batch = batch("day-group-future-sync")
    fresh_batch["records"]["listings"] = [
        {**product(title="Merry Christmas Reindeer Tee",
                   keyword="Christmas reindeer artwork"),
         "listingKey": "1234567897",
         "url": "https://www.etsy.com/listing/1234567897/test",
         "observedAt": observed_at, "updatedAt": observed_at},
        {**product(title="Abstract Contemporary Illustrated Tee",
                   keyword="Minimal design print"),
         "listingKey": "1234567898",
         "url": "https://www.etsy.com/listing/1234567898/test",
         "observedAt": observed_at, "updatedAt": observed_at},
    ]
    assert sync(client, agent, headers, fresh_batch).status_code == 200
    after_sync = client.get(path + "/observed-day-groups",
                            params={"day": day}).json()
    assert after_sync["total"] == 7
    latest_groups = {item["key"]: item["count"] for item in after_sync["items"]}
    assert latest_groups["christmas"] == 3
    assert latest_groups["other"] == 1
    assert sum(latest_groups.values()) == after_sync["total"]
    christmas_latest = client.get(path, params={
        "observed_day": day, "group": "christmas"}).json()
    assert "1234567897" in {item["listingKey"] for item in christmas_latest["items"]}
    other_latest = client.get(path, params={
        "observed_day": day, "group": "other"}).json()
    assert {item["listingKey"] for item in other_latest["items"]} == {"1234567898"}

    # Classification and visibility are tenant-scoped.
    principal.active_tenant_id = "other-tenant"
    assert client.get(path + "/observed-day-groups",
                      params={"day": day}).json()["items"] == []


def test_valentine_occasion_badge_filters_real_daily_listings(scenario):
    client, db, _principal = scenario
    agent, headers = pair(client, db)
    vn = ZoneInfo("Asia/Ho_Chi_Minh")
    today = (datetime.now(vn) - timedelta(hours=6)).date()
    observed = (datetime.combine(today, time(6), tzinfo=vn)
                + timedelta(hours=1)).astimezone(timezone.utc).isoformat()
    payload = batch("valentine-occasion")
    payload["records"]["listings"] = [
        {**product(title="Valentine Cat Shirt", keyword="Valentine shirt"),
         "listingKey": "1234567890",
         "url": "https://www.etsy.com/listing/1234567890/test",
         "observedAt": observed, "updatedAt": observed},
        {**product(title="Cat Shirt", keyword="Cat shirt"),
         "listingKey": "1234567891",
         "url": "https://www.etsy.com/listing/1234567891/test",
         "observedAt": observed, "updatedAt": observed},
    ]
    assert sync(client, agent, headers, payload).status_code == 200
    path = "/api/v1/etsy-spy/listings"
    groups = client.get(path + "/observed-day-groups", params={"day": today.isoformat()})
    assert groups.status_code == 200
    assert {g["key"]: g["count"] for g in groups.json()["items"]} == {
        "valentine": 1, "animals": 1,
    }
    filtered = client.get(path, params={"observed_day": today.isoformat(), "group": "valentine"})
    assert filtered.status_code == 200
    assert {row["listingKey"] for row in filtered.json()["items"]} == {"1234567890"}
    assert filtered.json()["items"][0]["occasions"] == [
        {"key": "valentine", "label": "Valentine", "primary": True},
        {"key": "animals", "label": "Animals", "primary": False},
    ]
    unfiltered = client.get(path, params={"observed_day": today.isoformat()}).json()["items"]
    by_key = {row["listingKey"]: row["occasions"] for row in unfiltered}
    assert by_key["1234567890"] == filtered.json()["items"][0]["occasions"]
    assert by_key["1234567891"] == [{"key": "animals", "label": "Animals", "primary": True}]


def test_picked_and_later_date_groups_follow_parent_state_and_action_time(scenario):
    """Parent -> day -> theme -> listing must use one consistent scoped dataset."""
    client, db, principal = scenario
    agent, headers = pair(client, db)
    vn = ZoneInfo("Asia/Ho_Chi_Minh")
    today = (datetime.now(vn) - timedelta(hours=6)).date()
    start = datetime.combine(today, time(6), tzinfo=vn).astimezone(timezone.utc)
    yesterday = (today - timedelta(days=1)).isoformat()
    today_key = today.isoformat()
    earlier = start - timedelta(hours=1)
    later = start + timedelta(hours=1)
    rows = [
        ("1234600001", "Santa Christmas Favorite", "Santa Gift", earlier),
        ("1234600002", "Bookworm Reading Tee", "Reading Club", later),
        ("1234600003", "Silly Goose Graphic", "Goose Gift", earlier),
        ("1234600004", "Thanksgiving Turkey Day", "Thanksgiving", later),
    ]
    payload = batch("parent-scoped-dates")
    payload["records"]["listings"] = [
        {**product(title=title, keyword=keyword), "listingKey": key,
         "url": f"https://www.etsy.com/listing/{key}/test",
         "observedAt": observed.isoformat(), "updatedAt": observed.isoformat()}
        for key, title, keyword, observed in rows
    ]
    # The same Etsy ID in a second source must not double a date or group.
    payload["records"]["listings"].append({
        **product(title="Santa Christmas Favorite", keyword="Santa Gift (Shop)"),
        "listingKey": "1234600001", "sourceKind": "shop",
        "url": "https://www.etsy.com/listing/1234600001/test",
        "observedAt": earlier.isoformat(), "updatedAt": earlier.isoformat(),
    })
    assert sync(client, agent, headers, payload).status_code == 200
    path = "/api/v1/etsy-spy/listings"
    for key in ("1234600001", "1234600002"):
        assert client.put(path + "/" + key + "/pick", json={"picked": True}).status_code == 200
    db.get(EtsySpyPicked, ("boostgame", "1234600001")).picked_at = later
    db.get(EtsySpyPicked, ("boostgame", "1234600002")).picked_at = earlier
    db.add(EtsySpyLaterMatch(tenant_id="boostgame", listing_key="1234600003",
        score=90, reason="Goose theme", state="matched", updated_at=later))
    db.add(EtsySpyLaterMatch(tenant_id="boostgame", listing_key="1234600004",
        score=90, reason="Thanksgiving", state="matched", updated_at=earlier))
    db.commit()

    picked_days = client.get(path + "/observed-days", params={"pick_state": "picked"})
    later_days = client.get(path + "/observed-days", params={"pick_state": "later"})
    assert picked_days.status_code == 200 and later_days.status_code == 200
    assert picked_days.json()["pick_state"] == "picked"
    assert later_days.json()["pick_state"] == "later"
    assert [day["count"] for day in picked_days.json()["items"][:2]] == [1, 1]
    assert [day["count"] for day in later_days.json()["items"][:2]] == [1, 1]

    for state, day, category, expected in [
        ("picked", today_key, "christmas", {"1234600001"}),
        ("picked", yesterday, "books", {"1234600002"}),
        ("later", today_key, "animals", {"1234600003"}),
        ("later", yesterday, "thanksgiving", {"1234600004"}),
    ]:
        group = client.get(path + "/observed-day-groups", params={
            "day": day, "pick_state": state,
        })
        assert group.status_code == 200, group.text
        result = group.json()
        assert result["pick_state"] == state and result["day"] == day
        assert result["total"] == 1
        assert {item["key"]: item["count"] for item in result["items"]} == {category: 1}
        listing_response = client.get(path, params={
            "pick_state": state, "observed_day": day, "group": category,
        })
        assert listing_response.status_code == 200, listing_response.text
        assert {item["listingKey"] for item in listing_response.json()["items"]} == expected
        # The exact same date and group in another parent cannot leak records.
        other = "later" if state == "picked" else "picked"
        mismatched = client.get(path, params={
            "pick_state": other, "observed_day": day, "group": category,
        }).json()
        assert mismatched["total"] == 0

    # All days covers the entire parent, with the same unique group membership.
    for state, expected in [
        ("picked", {"christmas": "1234600001", "books": "1234600002"}),
        ("later", {"animals": "1234600003", "thanksgiving": "1234600004"}),
    ]:
        params = {"day": "all", "pick_state": state}
        if state == "picked":
            params["listing_ideas"] = "active"
        response = client.get(path + "/observed-day-groups", params=params)
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["day"] == "all" and result["total"] == 2
        assert {x["key"]: x["count"] for x in result["items"]} == {x: 1 for x in expected}
        for group, key in expected.items():
            filters = {k: v for k, v in params.items() if k != "day"}
            result = client.get(path, params={**filters, "group": group})
            assert result.status_code == 200, result.text
            assert {x["listingKey"] for x in result.json()["items"]} == {key}

    # The selected parent is still the authority when a user Picks a Later match.
    assert client.put(path + "/1234600003/pick", json={"picked": True}).status_code == 200
    assert client.get(path + "/observed-day-groups", params={
        "day": today_key, "pick_state": "later",
    }).json()["total"] == 0
    assert client.get(path, params={
        "pick_state": "later", "observed_day": today_key, "group": "animals",
    }).json()["total"] == 0

    for endpoint in (path + "/observed-days", path + "/observed-day-groups"):
        assert client.get(endpoint, params={"pick_state": "unknown",
            **({"day": today_key} if endpoint.endswith("groups") else {})}).status_code == 422
    principal.active_tenant_id = "other-tenant"
    assert client.get(path + "/observed-days", params={
        "pick_state": "picked",
    }).json()["items"][0]["count"] == 0
    assert client.get(path + "/observed-day-groups", params={
        "day": today_key, "pick_state": "later",
    }).json()["total"] == 0


def test_later_is_topic_seed_with_related_current_and_future_listing_ids(scenario):
    client, db, principal = scenario
    agent, headers = pair(client, db)
    initial = batch("later-existing")
    initial["records"]["listings"] = [
        {**product(keyword="houseplant collection",
                   title="Oops I Got Another Plant Shirt Gardening Sweatshirt"),
         "listingKey": "1234500001"},
        {**product(keyword="potted plant shirts",
                   title="Botanical Succulent Lover Apparel Cute Tee"),
         "listingKey": "1234500002"},
        {**product(keyword="books gifts",
                   title="Cozy Book Lover Shirt Fall Teacher Gift"),
         "listingKey": "1234500003"},
        {**product(keyword="shirt template",
                   title="Comfort Colors Gildan Funny Graphic Tee Gift"),
         "listingKey": "1234500004"},
    ]
    for item in initial["records"]["listings"]:
        item["url"] = "https://www.etsy.com/listing/" + item["listingKey"]
    assert sync(client, agent, headers, initial).status_code == 200
    endpoint = "/api/v1/etsy-spy/listings"
    assert client.get(endpoint).json()["total"] == 4
    created = client.put(endpoint + "/1234500001/later", json={"later": True})
    assert created.status_code == 200, created.text

    summary = client.get("/api/v1/etsy-spy/summary").json()
    assert summary["later"] == 2 and summary["later_seeds"] == 1
    assert summary["listings"] == 2 and summary["picked"] == 0
    result = client.get(endpoint, params={"pick_state": "later"}).json()
    assert result["total"] == 2
    items = {item["listingKey"]: item for item in result["items"]}
    assert set(items) == {"1234500001", "1234500002"}
    assert items["1234500001"]["laterManual"] is True
    assert items["1234500002"]["laterManual"] is False
    assert "chủ đề" in items["1234500002"]["laterReason"]
    assert client.get(endpoint, params={"pick_state": "eligible"}).json()["total"] == 2

    # One future listing comes back via two different keywords and source
    # observations, but has exactly one Later table row.
    fresh = batch("later-future")
    fresh["records"]["listings"] = [
        {**product(keyword="plant obsession",
                   title="Gardener Houseplant Obsession Sweatshirt"),
         "listingKey": "1234500005"},
        {**product(keyword="botanical gift",
                   title="Gardener Houseplant Obsession Sweatshirt"),
         "listingKey": "1234500005", "sourceKind": "shop"},
        {**product(keyword="general gift",
                   title="Christmas Family Matching Gift Funny Shirt"),
         "listingKey": "1234500006"},
    ]
    for item in fresh["records"]["listings"]:
        item["url"] = "https://www.etsy.com/listing/" + item["listingKey"]
    assert sync(client, agent, headers, fresh).status_code == 200
    future = client.get(endpoint, params={"pick_state": "later"}).json()
    assert future["total"] == 3
    assert len({row["listingKey"] for row in future["items"]}) == 3
    assert "1234500006" not in {row["listingKey"] for row in future["items"]}
    # Picking is a higher-priority decision than Later.
    assert client.put(endpoint + "/1234500005/pick", json={"picked": True}).status_code == 200
    assert client.get(endpoint, params={"pick_state": "later"}).json()["total"] == 2
    assert client.get(endpoint, params={"pick_state": "picked"}).json()["total"] == 1  # one row per Etsy ID
    # Future syncing does not erase matching metadata or user Pick decisions.
    assert sync(client, agent, headers, batch("later-other")).status_code == 200
    assert client.get(endpoint, params={"pick_state": "later"}).json()["total"] == 2
    # Automatically added result may be dismissed permanently.
    assert client.put(endpoint + "/1234500002/later", json={"later": False}).status_code == 200
    assert client.get(endpoint, params={"pick_state": "later"}).json()["total"] == 1
    assert sync(client, agent, headers, batch("later-different")).status_code == 200
    assert client.get(endpoint, params={"pick_state": "later"}).json()["total"] == 1
    # Removing a manual seed dissolves its derived group.
    assert client.put(endpoint + "/1234500001/later", json={"later": False}).status_code == 200
    assert client.get(endpoint, params={"pick_state": "later"}).json()["total"] == 0
    assert client.get("/api/v1/etsy-spy/summary").json()["later_seeds"] == 0
    assert client.get(endpoint, params={"pick_state": "picked"}).json()["total"] == 1  # one row per Etsy ID
    principal.active_tenant_id = "another-tenant"
    assert client.get("/api/v1/etsy-spy/summary").json()["later"] == 0
    assert client.get(endpoint, params={"pick_state": "later"}).json()["total"] == 0


def test_removed_or_picked_later_seed_releases_its_topic(scenario):
    client, db, principal = scenario
    agent, headers = pair(client, db)

    def plant_batch(name):
        data = batch(name)
        data["records"]["listings"] = [
            {**product(keyword="houseplant collection",
                       title="Oops I Got Another Plant Shirt Gardening Sweatshirt"),
             "listingKey": "1234510001"},
            {**product(keyword="potted plant shirts",
                       title="Botanical Succulent Lover Apparel Cute Tee"),
             "listingKey": "1234510002"},
            {**product(keyword="plant obsession",
                       title="Gardener Houseplant Obsession Sweatshirt"),
             "listingKey": "1234510003"},
        ]
        for item in data["records"]["listings"]:
            item["url"] = "https://www.etsy.com/listing/" + item["listingKey"]
        return data

    assert sync(client, agent, headers, plant_batch("later-lifecycle-1")).status_code == 200
    endpoint = "/api/v1/etsy-spy/listings"

    def later():
        result = client.get(endpoint, params={"pick_state": "later"})
        assert result.status_code == 200, result.text
        return {row["listingKey"] for row in result.json()["items"]}

    assert client.put(endpoint + "/1234510001/later", json={"later": True}).status_code == 200
    assert client.put(endpoint + "/1234510002/later", json={"later": True}).status_code == 200
    assert later() == {"1234510001", "1234510002", "1234510003"}

    # Removing a seed that still resembles another seed takes it out of Later.
    assert client.put(endpoint + "/1234510002/later", json={"later": False}).status_code == 200
    assert later() == {"1234510001", "1234510003"}
    eligible = {row["listingKey"] for row in client.get(endpoint).json()["items"]}
    assert "1234510002" in eligible
    # A future Windows sync does not silently bring the removed seed back.
    assert sync(client, agent, headers, plant_batch("later-lifecycle-2")).status_code == 200
    assert later() == {"1234510001", "1234510003"}
    # An explicit Later can always re-seed it.
    assert client.put(endpoint + "/1234510002/later", json={"later": True}).status_code == 200
    assert "1234510002" in later()
    assert client.put(endpoint + "/1234510002/later", json={"later": False}).status_code == 200

    # Picking a seed releases its topic, so its grouped products leave Later.
    assert client.put(endpoint + "/1234510001/pick", json={"picked": True}).status_code == 200
    assert later() == set()
    assert db.query(EtsySpyLaterSeed).count() == 0
    assert client.get(endpoint, params={"pick_state": "picked"}).json()["total"] == 1
    # Unpick returns the product to Eligible instead of resurrecting Later.
    assert client.put(endpoint + "/1234510001/pick", json={"picked": False}).status_code == 200
    assert later() == set()
    eligible = {row["listingKey"] for row in client.get(endpoint).json()["items"]}
    assert {"1234510001", "1234510003"} <= eligible


def test_later_rejects_invalid_scope_and_can_reseed_dismissed_product(scenario):
    client, db, principal = scenario
    agent, headers = pair(client, db)
    assert sync(client, agent, headers, batch("later-permissions")).status_code == 200
    endpoint = "/api/v1/etsy-spy/listings"
    assert client.put(endpoint + "/abc/later", json={"later": True}).status_code == 422
    assert client.put(endpoint + "/1234567890/later", json={"later": "yes"}).status_code == 422
    assert client.put(endpoint + "/9999999999/later", json={"later": True}).status_code == 404
    principal.active_tenant_id = "another-tenant"
    assert client.put(endpoint + "/1234567890/later", json={"later": True}).status_code == 404
    principal.active_tenant_id = "boostgame"
    assert client.put(endpoint + "/1234567890/later", json={"later": True}).status_code == 200
    assert client.put(endpoint + "/1234567890/later", json={"later": False}).status_code == 200
    assert client.put(endpoint + "/1234567890/later", json={"later": True}).status_code == 200
    assert client.get(endpoint, params={"pick_state": "later"}).json()["total"] == 1
    assert client.put(endpoint + "/1234567890/pick", json={"picked": True}).status_code == 200
    assert client.get(endpoint, params={"pick_state": "later"}).json()["total"] == 0
    assert client.put(endpoint + "/1234567890/later", json={"later": True}).status_code == 409


def test_later_topic_matching_ignores_shirt_brand_marketing_noise():
    from app.modules.etsy_spy.later_matching import analyze_title, match_title
    assert match_title("Oops I Got Another Plant Shirt", "Botanical Succulent Lover Tee")
    assert match_title("Silly Goose on the Loose Shirt", "Funny Geese Sweatshirt")
    assert match_title("I Wish I Lacked Critical Thinking Skills",
                       "Anxious Overthinker Shirt")
    assert match_title("Rudolph Nose Boop Sweatshirt", "Reindeer Booping Gift Tee")
    assert match_title("Talarico Hinojosa Victory Shirt", "Talarico Hinojosa Texas Tee")
    assert match_title("Comfort Colors Gildan Funny Shirt", "Graphic Tee Gift") is None
    assert match_title("Christmas Family Gift Shirt", "Christmas Funny Teacher Tee") is None
    assert match_title("Halloween Ghost Shirt", "Christmas Ghost Shirt") is None
    assert match_title("Halloween Ghost Shirt", "Ghost Graphic Shirt") is None
    assert match_title("Halloween Moonlit Ghost Shirt",
                       "Halloween Moonlit Ghost Hoodie") is not None
    assert match_title("Spooky Ghost Sweatshirt", "Ghost Graphic Tee") is None
    assert match_title("Plant Shirt", "Goose Shirt") is None
    # Cat/dog are broad animal categories, not proof of the same artwork.
    assert match_title("Embroidered Ghost Cat Sweatshirt, Halloween",
                       "Black Cat Reading Shirt, Cozy Reader") is None
    assert match_title("Vintage 90s Cartoon Dog Shirt",
                       "Dachshund Christmas Shirt, Through the Snow") is None
    assert match_title("Black Cat Reading Shirt, Moonlit Book",
                       "Cat Reading Book Sweatshirt, Moonlit Book") is not None
    assert match_title("Dog Dachshund Snow Shirt",
                       "Dachshund Snow Dog Sweatshirt") is not None
    assert not analyze_title("Comfort Colors Gildan Shirt Gift Tee").terms


def test_later_topic_matching_ignores_generic_identity_and_filler_words():
    from app.modules.etsy_spy.later_matching import match_title
    # Two generic slogan words are not evidence of the same artwork.
    assert match_title("Dog Mom Era Vibes Shirt", "Teacher Era Vibes Sweatshirt") is None
    assert match_title("Grandma Life Club Sweatshirt", "Nurse Life Club Tee") is None
    assert match_title("Coffee Lover Crewneck", "Book Lover Crewneck Pullover") is None
    assert match_title("Game Day Football Mom", "Game Day Basketball Mom") is None
    # Specific shared design evidence still groups related designs.
    assert match_title("Silly Goose Club Sweatshirt", "Silly Goose Crewneck") is not None
    assert match_title("Moonlit Dachshund Snow Shirt", "Dachshund Snow Moonlit Mug") is not None


@pytest.mark.parametrize("title,keyword,expected", [
    ("Halloween Shirt", "holiday tee", "Halloween"),
    ("Witchy Graphic Shirt", "fall outfits", None),
    ("Cozy Pumpkin Sweatshirt", "autumn", None),
    ("Spooky Ghost Tee", "trick-or-treat", None),
    ("Haunted House Hoodie", "hocus pocus", None),
    ("Harvest Shirt", "GOBBLE GOBBLE turkey day", None),
    ("Friendsgiving Comfort Tee", "family", "Thanksgiving"),
    ("Thanksgiving Graphic Tee", "gifts", "Thanksgiving"),
    ("Halloweentown Tee", "pumpkinhead", None),
    ("Illustrated Plant Tee", "pumpkinhead holiday", None),
    ("Holiday Pumpkin Tee", "summer", None),
    ("Ghost Christmas Shirt", "halloween gift", None),
    ("Christmas Halloween Mix Sweatshirt", "halloween", None),
    ("Christmas Ghost Shirt", "ghost", None),
    ("Halloween Ghost Tee", "christmas shirt", "Halloween"),
    ("Trick-or-Treat Sweatshirt", "christmas", "Halloween"),
    ("Turkey Day Fall Shirt", "christmas", "Thanksgiving"),
])
def test_auto_later_matches_exact_topic_badge_vocabulary(title, keyword, expected):
    from app.modules.etsy_spy.auto_later_keywords import match_auto_later
    assert match_auto_later("boostgame", title, keyword) == expected
    assert match_auto_later("creative-assets-prod", title, keyword) == expected
    assert match_auto_later("other-tenant", title, keyword) is None


def test_auto_later_uses_listing_title_not_source_keyword_or_broad_motif(scenario):
    """Search/Shop aliases and occasion SEO must not hide unrelated products."""
    from app.modules.etsy_spy.auto_later_keywords import batch_auto_later_labels
    assert batch_auto_later_labels("boostgame", [
        ("x", "Halloween Ghost Hoodie", "halloween shirt"),
        ("x", "Christmas Ghost Hoodie", "halloween shirt"),
        ("y", "Happy Thanksgiving Tee", "fall gift"),
        ("y", "Cute Graphic Tee", "friendsgiving"),
        ("z", "Pumpkin Botanical Shirt", "halloween"),
    ]) == {"y": "Thanksgiving"}
    client, db, _ = scenario
    agent, headers = pair(client, db)
    payload = batch("occasion-scope-contrast")
    payload["records"]["listings"] = [
        {**product(title="Christmas Ghost Tee", keyword="halloween spooky shirt"),
         "listingKey": "1234501401"},
        {**product(title="Cute Ghost Sweatshirt", keyword="halloween"),
         "listingKey": "1234501402"},
        {**product(title="Halloween Trick or Treat Hoodie", keyword="holiday"),
         "listingKey": "1234501403"},
        {**product(title="Halloween Ghost Shirt", keyword="halloween"),
         "listingKey": "1234501404"},
        {**product(title="Christmas Ghost Shirt", keyword="winter"),
         "listingKey": "1234501404",
         "sourceKind": "shop"},
        {**product(title="Happy Thanksgiving Shirt", keyword="fall"),
         "listingKey": "1234501405"},
        {**product(title="Pumpkin Botanical Shirt", keyword="Halloween"),
         "listingKey": "1234501406"},
    ]
    for item in payload["records"]["listings"]:
        item["url"] = "https://www.etsy.com/listing/" + item["listingKey"]
    assert sync(client, agent, headers, payload).status_code == 200
    base = "/api/v1/etsy-spy/listings"
    eligible = client.get(base, params={"pick_state": "eligible"})
    later = client.get(base, params={"pick_state": "later"})
    assert eligible.status_code == 200 and later.status_code == 200
    assert {row["listingKey"] for row in eligible.json()["items"]} == {
        "1234501401", "1234501402", "1234501404", "1234501406",
    }
    assert {row["listingKey"] for row in later.json()["items"]} == {
        "1234501403", "1234501405",
    }
    assert {row["laterAutoKeyword"] for row in later.json()["items"]} == {
        "Halloween", "Thanksgiving",
    }


def test_auto_later_badge_groups_leave_eligible_and_follow_day_after_sync(scenario):
    client, db, _ = scenario
    agent, headers = pair(client, db)
    vn = ZoneInfo("Asia/Ho_Chi_Minh")
    day = (datetime.now(vn) - timedelta(hours=6)).date()
    at = (datetime.combine(day, time(6), tzinfo=vn)
          .astimezone(timezone.utc) + timedelta(hours=1)).isoformat()
    payload = batch("auto-season-day-badges")
    payload["records"]["listings"] = [
        {**product(title="Funny Turkey Day Shirt", keyword="fall harvest"),
         "listingKey": "1234500901", "observedAt": at, "updatedAt": at},
        {**product(title="Spooky Ghost Tee", keyword="autumn clothes"),
         "listingKey": "1234500902", "observedAt": at, "updatedAt": at},
        {**product(title="Pumpkin Lover Tee", keyword="autumn"),
         "listingKey": "1234500903", "observedAt": at, "updatedAt": at},
        {**product(title="Botanical Illustration Shirt", keyword="plant"),
         "listingKey": "1234500904", "observedAt": at, "updatedAt": at},
    ]
    for listing in payload["records"]["listings"]:
        listing["url"] = "https://www.etsy.com/listing/" + listing["listingKey"]
    assert sync(client, agent, headers, payload).status_code == 200
    base = "/api/v1/etsy-spy/listings"
    day_params = {"day": day.isoformat()}
    eligible = client.get(base + "/observed-day-groups", params=day_params).json()
    assert eligible["total"] == 3
    assert {item["key"]: item["count"] for item in eligible["items"]} == {
        "halloween": 2, "nature": 1,
    }
    later = client.get(base + "/observed-day-groups", params={
        **day_params, "pick_state": "later",
    }).json()
    assert later["total"] == 1
    assert {item["key"]: item["count"] for item in later["items"]} == {
        "thanksgiving": 1,
    }
    for group, expected in [("thanksgiving", {"1234500901"})]:
        results = client.get(base, params={
            "pick_state": "later", "observed_day": day.isoformat(), "group": group,
        })
        assert results.status_code == 200
        assert {row["listingKey"] for row in results.json()["items"]} == expected


def test_automatic_season_keyword_later_routes_existing_and_future_without_unpick(scenario):
    """Thanksgiving/Halloween are CAM review routing rules, not Scout blacklist."""
    client, db, principal = scenario
    agent, headers = pair(client, db)
    payload = batch("season-current")
    payload["records"]["listings"] = [
        {**product(title="Witchy Graphic Shirt", keyword="witch illustration"),
         "listingKey": "1234500201"},
        {**product(title="Autumn Harvest Tee", keyword="Turkey Day harvest gifts"),
         "listingKey": "1234500202"},
        {**product(title="Classical Friendsgiving Sweatshirt", keyword="fall gifts"),
         "listingKey": "1234500203"},
        {**product(title="Cozy Pumpkin Tee", keyword="autumn collection"),
         "listingKey": "1234500204"},
        {**product(title="Classic Plant Lover Shirt", keyword="botanical tees"),
         "listingKey": "1234500205"},
        # Same Listing ID with no season in this alias: it must NOT leak to Eligible.
        {**product(title="Illustrated Graphic Tee", keyword="minimal illustration"),
         "listingKey": "1234500201", "sourceKind": "shop"},
    ]
    for row in payload["records"]["listings"]:
        row["url"] = "https://www.etsy.com/listing/" + row["listingKey"]
    assert sync(client, agent, headers, payload).status_code == 200
    url = "/api/v1/etsy-spy/listings"
    summary = client.get("/api/v1/etsy-spy/summary").json()
    assert summary["later"] == 1 and summary["listings"] == 4
    later = client.get(url, params={"pick_state": "later"}).json()
    assert later["total"] == 1
    assert {row["listingKey"] for row in later["items"]} == {"1234500203"}
    assert all(row["later"] and not row["picked"] for row in later["items"])
    assert {row["laterAutoKeyword"] for row in later["items"]} == {"Thanksgiving"}
    eligible = client.get(url, params={"pick_state": "eligible"}).json()
    assert eligible["total"] == summary["listings"] == 4
    assert len({row["listingKey"] for row in eligible["items"]}) == 4

    # Existing manual Pick is recoverable but has effective Later visibility;
    # no direct deletion of Picked or extraction/related production records.
    db.add(EtsySpyPicked(tenant_id="boostgame", listing_key="1234500203"))
    db.add(EtsySpyPicked(tenant_id="boostgame", listing_key="1234500205"))
    db.commit()
    assert db.get(EtsySpyPicked, ("boostgame", "1234500203")) is not None
    assert client.get(url, params={"pick_state": "picked"}).json()["total"] == 1
    assert client.get(url, params={"pick_state": "later"}).json()["total"] == 1
    feed = client.get(f"/api/v1/etsy-spy/agents/{agent.id}/picked-listings",
                      headers=headers)
    assert feed.status_code == 200
    assert {row["listingId"] for row in feed.json()["items"]} == {"1234500205"}
    assert client.put(url + "/1234500203/pick", json={"picked": True}).status_code == 409
    assert client.put(url + "/1234500203/later", json={"later": False}).status_code == 409
    assert client.put(url + "/1234500203/later", json={"later": True}).json()["auto"]

    # A later Windows sync automatically brings a new qualified topic into Later.
    future = batch("season-future")
    future["records"]["listings"] = [
        {**product(title="Hocus Pocus Spooky Sweatshirt", keyword="autumn harvest"),
         "listingKey": "1234500206"},
        {**product(title="Hocus Pocus Spooky Sweatshirt", keyword="seasonal art"),
         "listingKey": "1234500206", "sourceKind": "shop"},
        {**product(title="Book Reading Shirt", keyword="literature"),
         "listingKey": "1234500207"},
    ]
    for row in future["records"]["listings"]:
        row["url"] = "https://www.etsy.com/listing/" + row["listingKey"]
    assert sync(client, agent, headers, future).status_code == 200
    assert client.get(url, params={"pick_state": "later"}).json()["total"] == 1
    eligible = client.get(url, params={"pick_state": "eligible"}).json()
    assert eligible["total"] == 5
    assert len({row["listingKey"] for row in eligible["items"]}) == 5
    assert client.get(url, params={"pick_state": "picked"}).json()["total"] == 1

    # No cross-tenant leakage: even the same words stay Eligible elsewhere.
    principal.active_tenant_id = "separate-tenant"
    other_agent, other_headers = pair(client, db, tenant="separate-tenant")
    other_payload = batch("season-other-tenant")
    other_payload["records"]["listings"] = [
        {**product(title="Thanksgiving Turkey Shirt", keyword="Thanksgiving"),
         "listingKey": "1234500208"},
    ]
    assert sync(client, other_agent, other_headers, other_payload).status_code == 200
    assert client.get(url, params={"pick_state": "later"}).json()["total"] == 0
    assert client.get(url, params={"pick_state": "eligible"}).json()["total"] == 1


def test_bad_credentials_custom_titles_oversize_and_separate_permissions(scenario):
    client, db, principal = scenario
    agent, headers = pair(client, db)
    assert sync(client, agent, {"Authorization": "Bearer invalid"}, batch()).status_code == 401
    bad_custom = batch()
    bad_custom["records"]["listings"][0]["pageTitle"] = "Custom Personalized Shirt"
    assert sync(client, agent, headers, bad_custom).status_code == 422
    assert client.get("/api/v1/etsy-spy/listings").json()["total"] == 0
    oversized = b" " * (2*1024*1024+1)
    assert client.post(f"/api/v1/etsy-spy/agents/{agent.id}/sync",
        content=oversized, headers=headers).status_code == 413
    principal.effective_permissions = frozenset({"etsy_spy.read"})
    assert client.post(f"/api/v1/etsy-spy/agents/{agent.id}/rotate").status_code == 403


def test_tm_lookup_uses_cached_title_evidence_only(scenario):
    client, db, principal = scenario
    agent, headers = pair(client, db)
    assert sync(client, agent, headers, batch()).status_code == 200
    response = client.post("/api/v1/etsy-spy/trademarks/lookup", json={
        "queries": ["Rudolph"], "mode": "exactMatch",
    })
    assert response.status_code == 200
    assert response.json()["total"] == 1
    unknown = client.post("/api/v1/etsy-spy/trademarks/lookup", json={
        "queries": ["Unrelated"], "mode": "partialMatch",
    })
    assert unknown.status_code == 200 and unknown.json()["total"] == 0
    assert client.post("/api/v1/etsy-spy/trademarks/lookup", json={
        "queries": ["a"] * 31, "mode": "exactMatch",
    }).status_code == 422

def _inventory(agent, headers, client, listings, timestamp="2026-11-06T02:01:00Z"):
    return client.post(f"/api/v1/etsy-spy/agents/{agent.id}/listing-inventory",
        json={"schema_version": 1, "snapshot_at": timestamp, "listings": listings},
        headers=headers)


def test_listing_inventory_matches_windows_unique_products_search_shop_and_tm(scenario):
    client, db, _ = scenario
    agent, headers = pair(client, db)
    fresh = product()
    fresh["sourceKinds"] = ["search", "shop"]
    older = {**product(session="old-session", keyword="Rudolph vintage shirt"),
             "sourceKind": "shop", "badge": "Bestseller", "searchBadge": None,
             "sourceKinds": ["shop"], "observedAt": "2026-11-05T00:00:00Z"}
    payload = batch("historical-two", title="Rudolph T-Shirt")
    payload["records"]["listings"] = [fresh, older]
    # Hundreds of keyword TM checks may be pending; they must NOT appear in
    # the dashboard's pending *product* TM count.
    payload["records"]["trademarks"].append({
        "checkId": "keyword_" + "b" * 64, "kind": "keyword",
        "keyword": "unrelated keyword", "status": "pending",
        "matched": [], "source": "USPTO local bulk",
    })
    assert sync(client, agent, headers, payload).status_code == 200
    before = client.get("/api/v1/etsy-spy/summary").json()
    assert before["listings"] == 1
    assert (before["search"], before["shop"]) == (1, 1)
    assert before["tm_pending"] == 0 and before["tm_checked"] == 1
    listed = client.get("/api/v1/etsy-spy/listings").json()
    assert listed["total"] == before["listings"] == 1
    assert listed["items"][0]["keyword"] == fresh["keyword"]
    older_only = client.get("/api/v1/etsy-spy/listings", params={"q": "vintage"}).json()
    assert older_only["total"] == 1
    assert older_only["items"][0]["keyword"] == older["keyword"]

    current = [{
        "sessionId": fresh["sessionId"], "keyword": fresh["keyword"],
        "sourceKind": fresh["sourceKind"], "listingKey": fresh["listingKey"],
    }]
    response = _inventory(agent, headers, client, current)
    assert response.status_code == 200, response.text
    assert response.json()["count"] == 1
    assert response.json()["retired"] == 1

    item_page = client.get("/api/v1/etsy-spy/listings").json()
    assert item_page["total"] == 1
    assert len(item_page["items"]) == 1
    assert set(item_page["items"][0]["sourceKinds"]) == {"shop", "search"}
    assert item_page["items"][0]["tm"] == "LIVE"
    assert item_page["items"][0]["tmSource"] == "TMHunt"
    for kind in ("search", "shop"):
        assert client.get("/api/v1/etsy-spy/listings", params={"source": kind}).json()["total"] == 1
    summary = client.get("/api/v1/etsy-spy/summary").json()
    assert (summary["listings"], summary["search"], summary["shop"]) == (1, 1, 1)
    assert summary["tm_pending"] == 0
    assert summary["last_inventory_at"] is not None
    # Historical rows remain in PostgreSQL. No DELETE is ever issued.
    retained = db.query(EtsySpyListing).all()
    assert len(retained) == 2
    assert len([row for row in retained if row.is_current]) == 1


def test_inventory_is_atomic_rejects_missing_duplicates_stale_and_foreign_tenant(scenario):
    client, db, _ = scenario
    agent, headers = pair(client, db)
    assert sync(client, agent, headers, batch()).status_code == 200
    identity = {
        "sessionId": "session-1", "keyword": "Santa Claus Rudolph boop shirt",
        "sourceKind": "search", "listingKey": "1234567890",
    }
    valid = _inventory(agent, headers, client, [identity])
    assert valid.status_code == 200
    older = _inventory(agent, headers, client, [], "2026-11-06T01:00:00Z")
    assert older.status_code == 200 and older.json()["replayed"] is True
    assert client.get("/api/v1/etsy-spy/summary").json()["listings"] == 1
    missing = _inventory(agent, headers, client, [
        {**identity, "listingKey": "9999999999"},
    ], "2026-11-06T02:03:00Z")
    assert missing.status_code == 409
    assert client.get("/api/v1/etsy-spy/summary").json()["listings"] == 1
    duplicate = _inventory(agent, headers, client, [identity, identity],
                           "2026-11-06T02:04:00Z")
    assert duplicate.status_code == 422
    assert db.get(EtsySpyAgent, agent.id).last_inventory_count == 1
    assert db.query(EtsySpyListing).count() == 1
    invalid = client.post(
        f"/api/v1/etsy-spy/agents/{agent.id}/listing-inventory",
        json={"schema_version": 1, "snapshot_at": "2026-11-06T02:05:00Z",
              "listings": [identity]},
        headers={"Authorization": "Bearer invalid"})
    assert invalid.status_code == 401

    agent2, headers2 = pair(client, db, "another-tenant")
    assert sync(client, agent2, headers2, batch("tenant-b")).status_code == 200
    # An empty snapshot on tenant B may never retire tenant A data.
    empty = _inventory(agent2, headers2, client, [],
                       "2026-11-06T02:06:00Z")
    assert empty.status_code == 200
    assert client.get("/api/v1/etsy-spy/summary").json()["listings"] == 1

def test_blacklist_hides_old_and_future_products_and_restores_on_delete(scenario):
    client, db, principal = scenario
    agent, headers = pair(client, db)
    assert sync(client, agent, headers, batch()).status_code == 200
    initial = client.get("/api/v1/etsy-spy/summary").json()
    assert initial["listings"] == 1

    # Whole phrase is normalized, not a raw wildcard or unsafe substring.
    added = client.post("/api/v1/etsy-spy/blacklist",
        json={"phrases": ["RUDOLPH!!", "cat"]})
    assert added.status_code == 200, added.text
    assert added.json()["phrases"] == ["cat", "rudolph"]
    assert added.json()["visible_products"] == 0
    assert client.get("/api/v1/etsy-spy/summary").json()["listings"] == 0
    assert client.get("/api/v1/etsy-spy/listings").json()["total"] == 0
    assert "Rudolph T-Shirt" not in client.get(
        "/api/v1/etsy-spy/export.csv").text

    # Windows can obtain the same tenant-scoped blacklist using only its agent token.
    pulled = client.get(f"/api/v1/etsy-spy/agents/{agent.id}/blacklist",
                        headers=headers)
    assert pulled.status_code == 200
    assert pulled.json()["phrases"] == ["cat", "rudolph"]
    assert client.get(f"/api/v1/etsy-spy/agents/{agent.id}/blacklist",
        headers={"Authorization": "Bearer invalid"}).status_code == 401

    # A later sync cannot reintroduce a blocked listing in CAM.
    later = batch("batch-future")
    later["records"]["listings"][0]["pageTitle"] = "New Rudolph Sweatshirt"
    later["records"]["listings"][0]["listingKey"] = "9876543210"
    later["records"]["listings"][0]["url"] = "https://www.etsy.com/listing/9876543210/new"
    assert sync(client, agent, headers, later).status_code == 200
    assert client.get("/api/v1/etsy-spy/listings").json()["total"] == 0

    # 'cat' cannot remove the unrelated word caterpillar.
    not_a_cat = batch("batch-caterpillar")
    not_a_cat["records"]["listings"][0]["listingKey"] = "4567890123"
    not_a_cat["records"]["listings"][0]["pageTitle"] = "Caterpillar Sweatshirt"
    not_a_cat["records"]["listings"][0]["url"] = "https://www.etsy.com/listing/4567890123/caterpillar"
    assert sync(client, agent, headers, not_a_cat).status_code == 200
    assert client.get("/api/v1/etsy-spy/listings").json()["total"] == 1

    principal.effective_permissions = frozenset({"etsy_spy.read"})
    assert client.post("/api/v1/etsy-spy/blacklist",
        json={"phrases": ["unapproved"]}).status_code == 403
    assert client.delete("/api/v1/etsy-spy/blacklist/rudolph").status_code == 403
    principal.effective_permissions = frozenset({"etsy_spy.read", "etsy_spy.manage"})

    removed = client.delete("/api/v1/etsy-spy/blacklist/rudolph")
    assert removed.status_code == 200
    assert removed.json()["phrases"] == ["cat"]
    assert client.get("/api/v1/etsy-spy/listings").json()["total"] == 3
    assert client.get("/api/v1/etsy-spy/summary").json()["listings"] == 3
def test_carts_20_plus_or_views_above_five_require_source_badge(scenario):
    client, db, _ = scenario
    agent, headers = pair(client, db)
    payload = batch("batch-badge-views-or-carts")
    variants = [
        # source, Search badge, Shop badge, views, bought24h, carts, qualifies
        ("search", "", "", 19, None, 8, False),
        ("search", "Bestseller", "Bestseller", 5, 30, 100, True),
        ("search", "Bestseller", "Bestseller", 6, None, 0, True),
        ("search", "Popular now", "Popular now", 19, None, 8, True),
        ("search", "", "Bestseller", 19, None, 8, False),
        ("shop", "", "Popular now", 6, None, 8, True),
        ("shop", "Bestseller", "", 19, None, 8, False),
        ("search", "Etsy's Pick", "Etsy's Pick", 19, None, 8, False),
        ("search", "Popular now", "Popular now", 5, 30, 19, False),
        ("search", "Popular now", "Popular now", 5, None, 20, True),
        ("shop", "", "Bestseller", None, None, 20, True),
        ("shop", "", "Popular now", 0, 30, 19, False),
        ("shop", "", "", 0, None, 50, False),
        ("shop", "", "Bestseller", None, 30, 19, False),
        ("search", "Popular now", "Popular now", None, None, 20, True),
        ("search", "Bestseller", "Bestseller", None, 30, 19, False),
    ]
    products = []
    for i, (source, search_badge, shop_badge, views, bought, carts, _) in enumerate(variants):
        row = product(title=f"Winter Snow Shirt Variant {i}")
        row["sourceKind"] = source
        row["listingKey"] = str(1234567910 + i)
        row["url"] = f"https://www.etsy.com/listing/{row['listingKey']}/winter-shirt"
        row["searchBadge"] = search_badge
        row["badge"] = shop_badge
        row["views24h"] = views
        row["bought24h"] = bought
        row["inCarts"] = carts
        products.append(row)
    payload["records"]["listings"] = products
    sent = sync(client, agent, headers, payload)
    assert sent.status_code == 200, sent.text
    overview = client.get("/api/v1/etsy-spy/summary").json()
    assert overview["listings"] == 7
    assert overview["search"] == 5
    assert overview["shop"] == 2
    result = client.get("/api/v1/etsy-spy/listings", params={"page_size": 50}).json()
    assert result["total"] == 7
    actual_keys = {item["listingKey"] for item in result["items"]}
    expected_keys = {products[i]["listingKey"] for i, row in enumerate(variants) if row[-1]}
    assert actual_keys == expected_keys
    assert all(
        (item["views24h"] is not None and item["views24h"] > 5)
        or (item["inCarts"] is not None and item["inCarts"] >= 20)
        for item in result["items"]
    )
    assert client.get("/api/v1/etsy-spy/listings", params={"source": "search"}).json()["total"] == 5
    assert client.get("/api/v1/etsy-spy/listings", params={"source": "shop"}).json()["total"] == 2
    csv_text = client.get("/api/v1/etsy-spy/export.csv").text
    for i, row in enumerate(variants):
        title = products[i]["pageTitle"]
        assert (title in csv_text) is row[-1]

def test_pick_moves_eligible_listing_and_unpick_restores_without_touching_sync(scenario):
    client, db, principal = scenario
    agent, headers = pair(client, db)
    assert sync(client, agent, headers, batch()).status_code == 200
    listing_id = "1234567890"
    endpoint = f"/api/v1/etsy-spy/listings/{listing_id}/pick"
    assert client.get("/api/v1/etsy-spy/summary").json()["listings"] == 1
    assert client.get("/api/v1/etsy-spy/summary").json()["picked"] == 0
    assert client.get("/api/v1/etsy-spy/listings").json()["total"] == 1
    assert client.get("/api/v1/etsy-spy/listings?pick_state=picked").json()["total"] == 0

    assert client.put(endpoint, json={"picked": True}).json() == {
        "listingKey": listing_id, "picked": True, "targetGarments": ["C1717"],
    }
    assert client.put(endpoint, json={"picked": True}).status_code == 200
    assert db.query(EtsySpyPicked).filter_by(
        tenant_id="boostgame", listing_key=listing_id).count() == 1
    def check_daily_picks(expected):
        days = "/api/v1/etsy-spy/listings/observed-days"
        eligible = client.get(days, params={"pick_state": "eligible"}).json()["items"]
        picked = client.get(days, params={"pick_state": "picked"}).json()["items"]
        assert {d["day"]: d["pickedCount"] for d in eligible} == {d["day"]: d["count"] for d in picked}
        assert sum(d["pickedCount"] for d in eligible) == expected

    check_daily_picks(1)
    after = client.get("/api/v1/etsy-spy/summary").json()
    assert after["listings"] == 0
    assert after["picked"] == 1
    assert client.get("/api/v1/etsy-spy/listings").json()["items"] == []
    chosen = client.get("/api/v1/etsy-spy/listings?pick_state=picked").json()
    assert chosen["total"] == 1 and chosen["items"][0]["picked"] is True
    assert chosen["items"][0]["listingKey"] == listing_id
    assert listing_id not in client.get("/api/v1/etsy-spy/export.csv").text
    assert listing_id in client.get(
        "/api/v1/etsy-spy/export.csv?pick_state=picked").text
    assert client.get("/api/v1/etsy-spy/listings?pick_state=invalid").status_code == 422

    # New Windows batch for the same Etsy ID does not reset the user's decision.
    later = batch("batch-after-pick")
    later["records"]["listings"][0]["inCarts"] = 28
    assert sync(client, agent, headers, later).status_code == 200
    assert client.get("/api/v1/etsy-spy/listings?pick_state=picked").json()["total"] == 1
    assert client.get("/api/v1/etsy-spy/summary").json()["listings"] == 0
    # Unauthorized readers may see but never change selections.
    principal.effective_permissions = frozenset({"etsy_spy.read"})
    assert client.put(endpoint, json={"picked": False}).status_code == 403
    assert client.get("/api/v1/etsy-spy/listings?pick_state=picked").status_code == 200
    principal.effective_permissions = frozenset({"etsy_spy.read", "etsy_spy.manage"})
    assert client.put(endpoint, json={"picked": False}).status_code == 200
    assert client.put(endpoint, json={"picked": False}).status_code == 200
    check_daily_picks(0)
    final = client.get("/api/v1/etsy-spy/summary").json()
    assert final["listings"] == 1 and final["picked"] == 0
    assert client.get("/api/v1/etsy-spy/listings?pick_state=picked").json()["total"] == 0
    assert client.get("/api/v1/etsy-spy/listings").json()["total"] == 1
    assert client.put(endpoint, json={"picked": "yes"}).status_code == 422
    assert client.put("/api/v1/etsy-spy/listings/not-an-id/pick",
                      json={"picked": True}).status_code == 422
    assert client.put("/api/v1/etsy-spy/listings/9999999999/pick",
                      json={"picked": True}).status_code == 404


def test_pick_is_tenant_scoped_across_sources_and_blacklist(scenario):
    client, db, principal = scenario
    first_agent, first_headers = pair(client, db)
    assert sync(client, first_agent, first_headers, batch()).status_code == 200
    endpoint = "/api/v1/etsy-spy/listings/1234567890/pick"
    assert client.put(endpoint, json={"picked": True}).status_code == 200

    # An independent Shop observation of the same product must follow the same Pick.
    shop = batch("batch-shop-same-product")
    row = shop["records"]["listings"][0]
    row.update({"sourceKind": "shop", "keyword": "Rudolph sweatshirt",
                "badge": "Popular now", "searchBadge": ""})
    assert sync(client, first_agent, first_headers, shop).status_code == 200
    assert client.get("/api/v1/etsy-spy/listings").json()["total"] == 0
    assert client.get("/api/v1/etsy-spy/listings?pick_state=picked").json()["total"] >= 1

    other_agent, other_headers = pair(client, db, tenant="other-tenant")
    assert sync(client, other_agent, other_headers, batch("other-batch")).status_code == 200
    principal.active_tenant_id = "other-tenant"
    assert client.get("/api/v1/etsy-spy/summary").json()["picked"] == 0
    assert client.get("/api/v1/etsy-spy/listings").json()["total"] == 1
    principal.active_tenant_id = "boostgame"
    # Blacklist blocks NEW discovery, but cannot hide an explicit Pick or
    # its historical PNG from the owner who needs to review/unpick it.
    assert client.post("/api/v1/etsy-spy/blacklist",
                       json={"phrases": ["rudolph"]}).status_code == 200
    assert client.get("/api/v1/etsy-spy/listings").json()["total"] == 0
    assert client.get("/api/v1/etsy-spy/summary").json()["picked"] == 1
    assert client.get("/api/v1/etsy-spy/listings?pick_state=picked").json()["total"] == 1
    assert db.get(EtsySpyPicked, ("boostgame", "1234567890")) is not None
    assert client.delete("/api/v1/etsy-spy/blacklist/rudolph").status_code == 200
    assert client.get("/api/v1/etsy-spy/summary").json()["picked"] == 1

def test_picked_enqueues_external_image_agent_only_and_preserves_codex(scenario, monkeypatch, tmp_path):
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_WORKER_ENABLED", "1")
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_STORAGE_ROOT", str(tmp_path))
    client, db, principal = scenario
    agent, headers = pair(client, db)
    payload = batch("pick-extraction")
    payload["records"]["listings"][0]["fullImageUrl"] = (
        "https://i.etsystatic.com/123/il_fullxfull.design.jpg"
    )
    assert sync(client, agent, headers, payload).status_code == 200
    endpoint = "/api/v1/etsy-spy/listings/1234567890"
    first = client.put(endpoint + "/pick", json={"picked": True})
    assert first.status_code == 200, first.text
    data = client.get(endpoint + "/extraction").json()
    assert data["status"] == "pending" and data["job_id"]
    job = db.get(ProcessingJobModel, data["job_id"])
    assert job is not None
    assert job.tenant_id == "boostgame"
    assert job.job_type == "etsy_design_extract"
    assert job.job_type not in JOB_TYPES
    assert job.provider_key == "windows_image_agent"
    assert job.payload_json["engine"] == "auto"
    assert job.payload_json["rights_status"] == "unverified"
    assert job.payload_json["manual_qa_required"] is True
    assert job.payload_json["source"]["url"] == payload["records"]["listings"][0]["fullImageUrl"]
    assert client.get(endpoint + "/extraction").json()["job_id"] == job.id
    again = client.put(endpoint + "/pick", json={"picked": True})
    assert client.get(endpoint + "/extraction").json()["job_id"] == job.id
    assert db.query(ProcessingJobModel).filter_by(job_type="etsy_design_extract").count() == 1
    assert client.put(endpoint + "/pick", json={"picked": False}).status_code == 200
    db.refresh(job)
    assert job.cancellation_requested is True
    assert client.get(endpoint + "/extraction").json()["status"] == "not_picked"
    repick = client.put(endpoint + "/pick", json={"picked": True})
    assert repick.status_code == 200
    fresh = client.get(endpoint + "/extraction").json()["job_id"]
    assert fresh != job.id
    db.refresh(job)
    assert job.cancellation_requested is True
    assert db.get(ProcessingJobModel, fresh).cancellation_requested is False
    assert db.query(ProcessingJobModel).filter_by(job_type="etsy_design_extract").count() == 2
    principal.active_tenant_id = "other-tenant"
    assert client.get(endpoint + "/extraction").json()["status"] == "not_picked"


def test_design_retry_uses_current_image_agent_and_preserves_old_png(
    scenario, monkeypatch, tmp_path,
):
    client, db, principal = scenario
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_WORKER_ENABLED", "1")
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_STORAGE_ROOT", str(tmp_path))
    monkeypatch.setenv("CAM_ETSY_IMAGE_ORCHESTRATOR_ENABLED", "1")
    monkeypatch.setattr(
        "app.modules.etsy_spy.image_agent.design_storage_capacity",
        lambda: {"ready": True, "reason": "test_connected"},
    )
    agent, headers = pair(client, db)
    source = batch("retry-design-from-verified-original")
    source["records"]["listings"][0]["fullImageUrl"] = (
        "https://i.etsystatic.com/123/il_fullxfull.retryoriginal.jpg")
    assert sync(client, agent, headers, source).status_code == 200
    endpoint = "/api/v1/etsy-spy/listings/1234567890"
    assert client.put(endpoint + "/pick", json={"picked": True}).status_code == 200
    original = db.query(ProcessingJobModel).filter_by(
        job_type="etsy_design_extract").one()
    old_payload = dict(original.payload_json)
    old_payload["result"] = {"status": "needs_review", "output_sha256": "a"*64}
    original.payload_json = old_payload
    original.status = "completed"
    db.commit()
    route = endpoint + "/extraction/retry"
    body = {"job_id": original.id, "asset_id": "fast",
            "output_sha256": "a"*64}

    assert client.post(route, json={"job_id": original.id}).status_code == 422
    assert client.post(route, json={**body, "unexpected": 1}).status_code == 422
    assert client.post(route, json={**body, "output_sha256": "b"*64}).status_code == 409
    assert client.post(route, json={**body, "asset_id": "candidate"}).status_code == 409
    principal.active_tenant_id = "other-tenant"
    assert client.post(route, json=body).status_code == 404
    principal.active_tenant_id = "boostgame"
    created = client.post(route, json=body)
    assert created.status_code == 200, created.text
    assert created.json()["status"] == "pending"
    assert created.json()["already_queued"] is False
    retry_id = created.json()["job_id"]
    assert retry_id != original.id
    again = client.post(route, json=body)
    assert again.status_code == 200 and again.json()["already_queued"] is True
    assert again.json()["job_id"] == retry_id
    assert db.query(ProcessingJobModel).filter_by(
        job_type="etsy_design_extract").count() == 2
    retry = db.get(ProcessingJobModel, retry_id)
    assert retry.provider_key == "windows_image_agent"
    assert retry.priority == 30
    assert retry.payload_json["engine"] == "auto"
    assert retry.payload_json["source"] == old_payload["source"]
    assert retry.payload_json["retry"] == {
        "source_job_id": original.id, "asset_id": "fast",
        "output_sha256": "a"*64, "position": "unknown", "variant": 1,
    }
    assert retry.payload_json["rights_status"] == "unverified"
    assert retry.payload_json["manual_qa_required"] is True
    assert retry.payload_json["print_ready"] is False

    def visible():
        response = client.get("/api/v1/etsy-spy/listings",
                              params={"pick_state": "picked"})
        assert response.status_code == 200
        return response.json()["items"][0]
    during = visible()
    assert during["extraction"]["job_id"] == retry_id
    assert during["designs"][0]["job_id"] == original.id
    assert during["designs"][0]["output_sha256"] == "a"*64

    # The new verified result takes over the Picked gallery without deleting
    # the immutable original, and old uploads remain tenant-scoped.
    retry.status = "completed"
    retry.payload_json = {
        **retry.payload_json,
        "result": {"status": "needs_review", "output_sha256": "b"*64},
    }
    db.commit()
    updated = visible()
    assert updated["designs"][0]["job_id"] == retry_id
    assert updated["designs"][0]["output_sha256"] == "b"*64
    assert len(updated["designs"]) == 1
    assert db.get(ProcessingJobModel, original.id).payload_json["result"]["output_sha256"] == "a"*64

    # A subsequent user retry is a fresh generation, not a mutation of the
    # completed job; idempotency only deduplicates in-flight retries.
    newer = client.post(route, json={
        "job_id": retry_id, "asset_id": "fast", "output_sha256": "b"*64})
    assert newer.status_code == 200 and newer.json()["job_id"] != retry_id
    assert client.put(endpoint + "/pick", json={"picked": False}).status_code == 200
    assert client.post(route, json=body).status_code == 404


def test_backfill_previously_picked_is_preview_first_and_idempotent(
    scenario, monkeypatch, tmp_path,
):
    client, db, principal = scenario
    agent, headers = pair(client, db)
    payload = batch("historic-picked-for-extraction")
    payload["records"]["listings"][0]["fullImageUrl"] = (
        "https://i.etsystatic.com/123/il_fullxfull.owned.jpg"
    )
    assert sync(client, agent, headers, payload).status_code == 200
    endpoint = "/api/v1/etsy-spy/listings/1234567890"
    # Previously picked while the Windows extraction queue was disabled.
    assert client.put(endpoint + "/pick", json={"picked": True}).status_code == 200
    assert db.query(ProcessingJobModel).filter_by(job_type="etsy_design_extract").count() == 0
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_WORKER_ENABLED", "1")
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_STORAGE_ROOT", str(tmp_path))
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_DAILY_CAP", "1")
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_MIN_FREE_BYTES", "22000000")
    backfill = "/api/v1/etsy-spy/extractions/backfill"
    preview = client.post(backfill, json={"limit": 1})
    assert preview.status_code == 200, preview.text
    assert preview.json()["dry_run"] is True
    assert preview.json()["ready"] == 1
    assert preview.json()["created"] == 0
    assert db.query(ProcessingJobModel).filter_by(job_type="etsy_design_extract").count() == 0

    applied = client.post(backfill, json={"limit": 1, "dry_run": False})
    assert applied.status_code == 200, applied.text
    assert applied.json()["created"] == 1
    assert applied.json()["rights_status"] == "unverified"
    job = db.query(ProcessingJobModel).filter_by(job_type="etsy_design_extract").one()
    assert job.job_type == "etsy_design_extract"
    assert job.payload_json["manual_qa_required"] is True
    assert job.payload_json["print_ready"] is False
    again = client.post(backfill, json={"limit": 1, "dry_run": False})
    assert again.json()["created"] == 0
    assert again.json()["blocked"] == "pilot_job_pending"
    assert db.query(ProcessingJobModel).filter_by(job_type="etsy_design_extract").count() == 1
    principal.active_tenant_id = "other-tenant"
    assert client.post(backfill, json={"limit": 1}).json()["ready"] == 0


def test_backfill_refuses_disabled_worker_and_invalid_limit(
    scenario, monkeypatch, tmp_path,
):
    client, _db, _principal = scenario
    backfill = "/api/v1/etsy-spy/extractions/backfill"
    monkeypatch.delenv("CAM_ETSY_EXTRACTION_WORKER_ENABLED", raising=False)
    assert client.post(backfill, json={"limit": 1}).status_code == 503
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_WORKER_ENABLED", "1")
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_STORAGE_ROOT", str(tmp_path))
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_MIN_FREE_BYTES", "22000000")
    for limit in (0, 201, True, "200"):
        assert client.post(backfill, json={"limit": limit}).status_code == 422


def test_picked_without_verified_source_never_invents_an_image(scenario, monkeypatch, tmp_path):
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_WORKER_ENABLED", "1")
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_STORAGE_ROOT", str(tmp_path))
    client, db, _principal = scenario
    agent, headers = pair(client, db)
    assert sync(client, agent, headers, batch("pick-no-image")).status_code == 200
    reply = client.put("/api/v1/etsy-spy/listings/1234567890/pick", json={"picked": True})
    assert reply.status_code == 200
    assert client.get("/api/v1/etsy-spy/listings/1234567890/extraction").json()["status"] == "source_missing"
    assert db.query(ProcessingJobModel).count() == 0
    assert db.get(EtsySpyPicked, ("boostgame", "1234567890")) is not None


def test_image_agent_claim_fences_expired_own_job_before_new_work(
    scenario, monkeypatch, tmp_path,
):
    """Two tabs on one device cannot silently orphan an expired first job."""
    from app.modules.etsy_spy.extraction import EXTRACTION_ENGINE, EXTRACTION_JOB_TYPE
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_WORKER_ENABLED", "1")
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_STORAGE_ROOT", str(tmp_path))
    client, db, _ = scenario
    paired = client.post("/api/v1/etsy-spy/image-agents",
                         json={"name": "Claim Fencing Device"}).json()
    root = "/api/v1/etsy-spy/image-agents/" + paired["agent_id"]
    auth = {"Authorization": "Bearer " + paired["token"]}

    db.add(EtsySpyPicked(tenant_id="boostgame", listing_key="item-first"))
    first = ProcessingJobModel(
        tenant_id="boostgame", job_type=EXTRACTION_JOB_TYPE,
        entity_type="etsy_listing", entity_id="item-first",
        idempotency_key="claim-fencing-first", provider_key=EXTRACTION_ENGINE,
        status="pending", priority=1, payload_json={"source": {"type": "etsy_cdn"}},
    )
    db.add(first)
    db.commit()
    initial = client.post(root + "/claim", headers=auth)
    assert initial.status_code == 200, initial.text
    one = initial.json()
    assert one["task"]["id"] == first.id
    assert one["task"]["attempt_count"] == 1

    db.add(EtsySpyPicked(tenant_id="boostgame", listing_key="item-second"))
    second = ProcessingJobModel(
        tenant_id="boostgame", job_type=EXTRACTION_JOB_TYPE,
        entity_type="etsy_listing", entity_id="item-second",
        idempotency_key="claim-fencing-second", provider_key=EXTRACTION_ENGINE,
        status="pending", priority=100, payload_json={"source": {"type": "etsy_cdn"}},
    )
    db.add(second)
    db.commit()
    repeat = client.post(root + "/claim", headers=auth).json()
    assert repeat["task"]["id"] == first.id
    assert repeat["lease_token"] == one["lease_token"]

    db.refresh(first)
    first.lease_expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db.commit()
    recovered = client.post(root + "/claim", headers=auth)
    assert recovered.status_code == 200, recovered.text
    reissued = recovered.json()
    assert reissued["task"]["id"] == first.id
    assert reissued["task"]["attempt_count"] == 2
    assert reissued["lease_token"] != one["lease_token"]
    db.refresh(second)
    assert second.status == "pending"

    stale = client.post(root + "/result", headers=auth, json={
        "job_id": first.id, "lease_token": one["lease_token"],
        "status": "needs_ai", "engine": "ai_review",
    })
    assert stale.status_code == 403
    valid = client.post(root + "/check-job", headers=auth, json={
        "job_id": first.id, "lease_token": reissued["lease_token"],
    })
    assert valid.status_code == 200
    assert valid.json()["attempt_count"] == 2
    done = client.post(root + "/result", headers=auth, json={
        "job_id": first.id, "lease_token": reissued["lease_token"],
        "status": "needs_ai", "engine": "ai_review",
    })
    assert done.status_code == 200, done.text
    next_job = client.post(root + "/claim", headers=auth).json()
    assert next_job["task"]["id"] == second.id


def test_image_agent_conflicting_owned_claims_block_new_dispatch(scenario, monkeypatch, tmp_path):
    from app.modules.etsy_spy.extraction import EXTRACTION_ENGINE, EXTRACTION_JOB_TYPE
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_WORKER_ENABLED", "1")
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_STORAGE_ROOT", str(tmp_path))
    client, db, _ = scenario
    paired = client.post("/api/v1/etsy-spy/image-agents",
                         json={"name": "Conflicting Claims Device"}).json()
    owner = "etsy-image:" + paired["agent_id"]
    root = "/api/v1/etsy-spy/image-agents/" + paired["agent_id"]
    now = datetime.now(timezone.utc)
    for idx in range(2):
        key = f"item-{idx}"
        db.add(EtsySpyPicked(tenant_id="boostgame", listing_key=key))
        db.add(ProcessingJobModel(
            tenant_id="boostgame", job_type=EXTRACTION_JOB_TYPE,
            entity_type="etsy_listing", entity_id=key,
            idempotency_key=f"legacy-duplicate-claim-{idx}",
            provider_key=EXTRACTION_ENGINE,
            status="processing", claimed_by=owner,
            claimed_at=now, lease_expires_at=now + timedelta(minutes=10),
            attempt_count=1, max_attempts=5,
            payload_json={"source": {"type": "etsy_cdn"}},
        ))
    db.commit()
    response = client.post(root + "/claim", headers={
        "Authorization": "Bearer " + paired["token"],
    })
    assert response.status_code == 200, response.text
    assert response.json() == {
        "task": None, "pause_reason": "conflicting_processing_claims",
    }
    assert db.query(ProcessingJobModel).filter_by(status="processing").count() == 2


def test_image_agent_claim_lock_uses_one_postgres_transaction_scope():
    """Use no extra real database: prove the production SQL lock contract."""
    from sqlalchemy.dialects import postgresql
    from app.modules.etsy_spy.image_agent import _serialize_image_claim

    class PostgreSQLSessionStub:
        def __init__(self):
            self.queries = []

        def get_bind(self):
            return SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

        def scalar(self, statement):
            self.queries.append(statement)
            return None

    fake = PostgreSQLSessionStub()
    _serialize_image_claim(fake, "boostgame")
    _serialize_image_claim(fake, "boostgame")
    _serialize_image_claim(fake, "another-tenant")
    assert len(fake.queries) == 3
    for statement in fake.queries:
        sql = str(statement.compile(dialect=postgresql.dialect()))
        assert "pg_advisory_xact_lock" in sql
    keys = [list(query.compile(dialect=postgresql.dialect()).params.values())[0]
            for query in fake.queries]
    assert keys[0] == keys[1] and keys[0] != keys[2]
    assert all(-(2 ** 63) <= key < 2 ** 63 for key in keys)


def test_image_agent_dedicated_token_claim_and_receipt_idempotency(scenario, monkeypatch, tmp_path):
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_WORKER_ENABLED", "1")
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_STORAGE_ROOT", str(tmp_path))
    client, db, principal = scenario
    agent, spy_headers = pair(client, db)
    image = batch("image-agent-pilot")
    image["records"]["listings"][0]["fullImageUrl"] = "https://i.etsystatic.com/123/il_fullxfull.art.jpg"
    assert sync(client, agent, spy_headers, image).status_code == 200
    assert client.put("/api/v1/etsy-spy/listings/1234567890/pick", json={"picked": True}).status_code == 200
    created = client.post("/api/v1/etsy-spy/image-agents", json={"name": "Windows CPU Pilot"})
    assert created.status_code == 201, created.text
    agent_id, token = created.json()["agent_id"], created.json()["token"]
    assert created.json()["tenant_id"] == "boostgame"
    path = f"/api/v1/etsy-spy/image-agents/{agent_id}"
    auth = {"Authorization": "Bearer " + token}
    monkeypatch.delenv("CAM_ETSY_EXTRACTION_WORKER_ENABLED", raising=False)
    assert client.post(path + "/claim", headers=auth).status_code == 503
    assert client.post(path + "/claim", headers=spy_headers).status_code == 401
    assert client.post(f"/api/v1/etsy-spy/agents/{agent_id}/sync",
                       json={}, headers=auth).status_code == 403
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_WORKER_ENABLED", "1")
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_STORAGE_ROOT", str(tmp_path))
    first = client.post(path + "/claim", headers=auth)
    assert first.status_code == 200, first.text
    claim = first.json()
    assert claim["task"]["tenant_id"] == "boostgame"
    assert claim["task"]["attempt_count"] == 1
    assert claim["task"]["source"]["type"] == "etsy_cdn"
    assert claim["task"]["rights_status"] == "unverified"
    replay = client.post(path + "/claim", headers=auth).json()
    assert replay["task"]["id"] == claim["task"]["id"]
    assert replay["lease_token"] == claim["lease_token"]
    # Windows may have been offline beyond the 30-minute lease. Only the
    # originally paired device may renew the same token for the same task.
    leased = db.get(ProcessingJobModel, claim["task"]["id"])
    leased.lease_expires_at = datetime.now(timezone.utc) - timedelta(hours=1)
    db.commit()
    check = client.post(path + "/check-job", json={
        "job_id": leased.id, "lease_token": claim["lease_token"],
    }, headers=auth)
    assert check.status_code == 200, check.text
    assert check.json()["status"] == "processing"
    assert check.json()["attempt_count"] == 1
    assert client.post(path + "/check-job", json={
        "job_id": leased.id, "lease_token": "bad",
    }, headers=auth).status_code == 409
    db.refresh(leased)
    assert leased.lease_expires_at.replace(tzinfo=timezone.utc) > datetime.now(timezone.utc)
    pending = {
        "job_id": claim["task"]["id"], "lease_token": claim["lease_token"],
        "status": "needs_ai", "engine": "ai_review",
    }
    assert client.post(path + "/result", json={**pending,
                "lease_token": "invalid"}, headers=auth).status_code == 403
    result = client.post(path + "/result", json=pending, headers=auth)
    assert result.status_code == 200, result.text
    assert result.json()["ok"] and result.json()["receipt_id"]
    identical = client.post(path + "/result", json=pending, headers=auth)
    assert identical.status_code == 200
    assert identical.json()["receipt_id"] == result.json()["receipt_id"]
    completed = client.post(path + "/check-job", json={
        "job_id": claim["task"]["id"], "lease_token": claim["lease_token"]
    }, headers=auth)
    assert completed.status_code == 200
    assert completed.json()["status"] == "completed"
    assert completed.json()["receipt_id"] == result.json()["receipt_id"]
    listing = client.get("/api/v1/etsy-spy/listings",
                         params={"pick_state": "picked"}).json()["items"][0]
    assert listing["extraction"]["status"] == "needs_ai"
    assert listing["extraction"]["manual_qa_required"] is True
    assert client.post(path + "/claim", headers=auth).json()["task"] is None
    principal.active_tenant_id = "foreign"
    assert client.get("/api/v1/etsy-spy/image-agents").json()["items"] == []
    assert client.get("/api/v1/etsy-spy/image-agents/assets/" + claim["task"]["id"]).status_code == 404


def test_needs_ai_candidate_is_private_review_only_and_keeps_original_receipt(
    scenario, monkeypatch, tmp_path,
):
    import base64
    import binascii
    import hashlib
    import struct
    import zlib

    monkeypatch.setenv("CAM_ETSY_EXTRACTION_WORKER_ENABLED", "1")
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_STORAGE_ROOT", str(tmp_path))
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_DAILY_CAP", "1")
    client, db, principal = scenario
    scout, scout_auth = pair(client, db)
    payload = batch("review-candidate-pilot")
    payload["records"]["listings"][0]["fullImageUrl"] = (
        "https://i.etsystatic.com/123/il_fullxfull.art.jpg")
    assert sync(client, scout, scout_auth, payload).status_code == 200
    listing_path = "/api/v1/etsy-spy/listings/1234567890"
    assert client.put(listing_path + "/pick", json={"picked": True}).status_code == 200
    first = client.post("/api/v1/etsy-spy/image-agents",
                        json={"name": "Recovery Candidate Pilot"}).json()
    other = client.post("/api/v1/etsy-spy/image-agents",
                        json={"name": "Unrelated Paired Device"}).json()
    base = "/api/v1/etsy-spy/image-agents/"
    worker = base + first["agent_id"]
    auth = {"Authorization": "Bearer " + first["token"]}
    other_auth = {"Authorization": "Bearer " + other["token"]}
    task = client.post(worker + "/claim", headers=auth).json()
    job_id = task["task"]["id"]
    original = client.post(worker + "/result", headers=auth, json={
        "job_id": job_id, "lease_token": task["lease_token"],
        "status": "needs_ai", "engine": "ai_review",
        "source_sha256": "a" * 64,
        "reason": "textured_or_nonuniform_background",
    })
    assert original.status_code == 200
    original_receipt = original.json()["receipt_id"]
    assert db.get(ProcessingJobModel, job_id).status == "completed"

    def chunk(kind, data):
        data_to_sign = kind + data
        return (struct.pack(">I", len(data)) + data_to_sign
                + struct.pack(">I", binascii.crc32(data_to_sign) & 0xFFFFFFFF))

    header = struct.pack(">IIBBBBB", 4500, 5400, 8, 6, 0, 0, 0)
    scanline = bytes(1 + 4500 * 4)
    png = (bytes([137, 80, 78, 71, 13, 10, 26, 10])
           + chunk(b"IHDR", header)
           + chunk(b"IDAT", zlib.compress(scanline * 5400, 6))
           + chunk(b"IEND", b""))
    digest = hashlib.sha256(png).hexdigest()
    request = {
        "job_id": job_id,
        "method": "colour_layer_preview_not_ai",
        "source_sha256": "a" * 64,
        "output_sha256": digest,
        "png_base64": base64.b64encode(png).decode(),
        "qa": {
            "source_width": 2500, "source_height": 2389,
            "native_artwork_width": 941, "native_artwork_height": 1133,
            "upscale_factor": 3.81, "foreground_pixels": 356791,
            "manual_visual_review_required": True,
            "not_an_ai_model": True, "ocr_verified": False,
            "print_ready": False, "rights_verified": False,
        },
    }
    endpoint = worker + "/review-candidate"
    assert client.post(endpoint, json=request, headers=other_auth).status_code in (401, 403, 409)
    assert client.post(endpoint, json={**request,
        "source_sha256": "b" * 64}, headers=auth).status_code == 422
    invalid = {**request, "qa": {**request["qa"], "rights_verified": True}}
    assert client.post(endpoint, json=invalid, headers=auth).status_code == 422
    good = client.post(endpoint, json=request, headers=auth)
    assert good.status_code == 200, good.text
    assert good.json()["candidate_ready"] is True
    assert good.json()["original_result_status"] == "needs_ai"
    assert good.json()["print_ready"] is False
    assert client.post(endpoint, json=request, headers=auth).status_code == 200
    assert client.post(endpoint, json={**request,
        "output_sha256": "f" * 64}, headers=auth).status_code == 409
    row = db.get(ProcessingJobModel, job_id)
    db.refresh(row)
    assert row.status == "completed"
    assert row.payload_json["result"]["status"] == "needs_ai"
    assert row.payload_json["result"]["receipt_id"] == original_receipt
    assert row.payload_json["review_candidate"]["output_sha256"] == digest
    assert row.payload_json["review_candidate"]["qa"]["not_an_ai_model"] is True
    status = client.get(listing_path + "/extraction").json()
    assert status["status"] == "needs_ai"
    assert status["candidate_ready"] is True
    assert status["candidate_upscale_factor"] == 3.81
    picked = client.get("/api/v1/etsy-spy/listings",
                        params={"pick_state": "picked"}).json()["items"][0]
    assert picked["extraction"]["candidate_ready"] is True
    assert picked["extraction"]["status"] == "needs_ai"
    assert len(picked["designs"]) == 1
    assert picked["designs"][0]["source"] == "legacy_candidate"
    assert picked["designs"][0]["position"] == "unknown"
    assert picked["designs"][0]["output_sha256"] == digest
    assert picked["designs"][0]["print_ready"] is False
    assert client.get(picked["designs"][0]["original_url"]).content == png
    assert client.get(picked["designs"][0]["thumbnail_url"]).status_code == 200
    assert client.get(base + "assets/" + job_id).status_code == 404
    candidate = client.get(base + "candidates/" + job_id)
    assert candidate.status_code == 200 and candidate.content == png
    assert candidate.headers["cache-control"] == "private, no-store"
    # Candidate upload is not a fresh claim and does not consume another daily slot.
    assert client.post(worker + "/claim", headers=auth).json()["pause_reason"] == "daily_cap_reached"
    principal.active_tenant_id = "foreign"
    assert client.get(base + "candidates/" + job_id).status_code == 404
    principal.active_tenant_id = "boostgame"
    assert client.put(listing_path + "/pick", json={"picked": False}).status_code == 200
    assert client.get(base + "candidates/" + job_id).status_code == 404


def test_image_agent_valid_png_asset_and_unpick_revocation(scenario, monkeypatch, tmp_path):
    import zlib
    import struct
    import binascii
    import base64 as b64
    import hashlib as hashmod
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_WORKER_ENABLED", "1")
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_STORAGE_ROOT", str(tmp_path))
    client, db, _principal = scenario
    agent, headers = pair(client, db)
    payload = batch("image-agent-png")
    payload["records"]["listings"][0]["fullImageUrl"] = "https://i.etsystatic.com/123/il_fullxfull.art.jpg"
    assert sync(client, agent, headers, payload).status_code == 200
    base = "/api/v1/etsy-spy/listings/1234567890"
    assert client.put(base + "/pick", json={"picked": True}).status_code == 200
    created = client.post("/api/v1/etsy-spy/image-agents", json={"name": "RGBA Pilot"}).json()
    auth = {"Authorization": "Bearer " + created["token"]}
    remote = "/api/v1/etsy-spy/image-agents/" + created["agent_id"]
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_WORKER_ENABLED", "1")
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_STORAGE_ROOT", str(tmp_path))
    task = client.post(remote + "/claim", headers=auth).json()
    claim_id = task["task"]["id"]
    def chunk(kind, data):
        payload = kind + data
        return struct.pack(">I", len(data)) + payload + struct.pack(">I", binascii.crc32(payload) & 0xFFFFFFFF)
    # A valid 4500x5400 RGBA image, compressed as zero-filled scanlines.
    header = struct.pack(">IIBBBBB", 4500, 5400, 8, 6, 0, 0, 0)
    scanline = bytes(1 + 4500 * 4)
    compressed = zlib.compress(scanline * 5400, 6)
    png = (bytes([137, 80, 78, 71, 13, 10, 26, 10])
           + chunk(b"IHDR", header) + chunk(b"IDAT", compressed) + chunk(b"IEND", b""))
    request = {
        "job_id": claim_id, "lease_token": task["lease_token"],
        "status": "needs_review", "engine": "fast_cpu",
        "png_base64": b64.b64encode(png).decode(),
        "output_sha256": hashmod.sha256(png).hexdigest(),
        "reason": "quality_gate_pending",
        "qa": {
            "source_resolution": [1400, 1400],
            "cropped_artwork": [650, 720],
            "foreground_coverage": 0.24,
            "border_noise": 2,
            "upscale_factor": 6.23,
            "review_flags": ["upscaled_preview"],
            "print_ready": False, "ocr_verified": False,
            "rights_verified": False,
        },
    }
    rejected_qa = {**request, "qa": {**request["qa"], "rights_verified": True}}
    assert client.post(remote + "/result", json=rejected_qa, headers=auth).status_code == 422
    assert db.get(ProcessingJobModel, claim_id).status == "processing"
    invalid = {**request, "output_sha256": "0" * 64}
    assert client.post(remote + "/result", json=invalid, headers=auth).status_code == 422
    # When the quota is exhausted, keep the lease and the local PNG intact:
    # the agent can retry the exact same result after an operator adds space.
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_STORAGE_QUOTA_BYTES", "22000000")
    occupied = tmp_path / "occupied"
    occupied.mkdir()
    filler = occupied / "reserved.png"
    with filler.open("wb") as file:
        file.truncate(22_000_000)
    assert client.post(remote + "/result", json=request, headers=auth).status_code == 507
    assert db.get(ProcessingJobModel, claim_id).status == "processing"
    filler.unlink()
    # A previous interrupted upload may have left a partial temp file.
    # Replaying the same job should repair that file, not fail forever.
    tenant_dir = tmp_path / hashmod.sha256(b"boostgame").hexdigest()[:24]
    tenant_dir.mkdir()
    pending = tenant_dir / (claim_id + ".pending")
    pending.write_bytes(b"partial-upload")
    receipt = client.post(remote + "/result", json=request, headers=auth)
    assert not pending.exists()
    assert receipt.status_code == 200, receipt.text
    db.refresh(db.get(ProcessingJobModel, claim_id))
    saved_result = db.get(ProcessingJobModel, claim_id).payload_json["result"]
    assert saved_result["reason"] == "quality_gate_pending"
    assert saved_result["qa"]["upscale_factor"] == 6.23
    assert saved_result["qa"]["review_flags"] == ["upscaled_preview"]
    assert saved_result["qa"]["rights_verified"] is False
    status = client.get(base + "/extraction").json()
    assert status["status"] == "needs_review"
    assert status["job_status"] == "completed"
    assert status["review_flags"] == ["upscaled_preview"]
    assert status["upscale_factor"] == 6.23
    assert status["rights_status"] == "unverified"
    assert status["print_ready"] is False
    list_item = client.get("/api/v1/etsy-spy/listings",
                           params={"pick_state": "picked"}).json()["items"][0]
    assert list_item["extraction"]["review_flags"] == ["upscaled_preview"]
    assert list_item["extraction"]["rights_status"] == "unverified"
    image = client.get("/api/v1/etsy-spy/image-agents/assets/" + claim_id)
    assert image.status_code == 200 and image.content == png
    assert image.headers["cache-control"] == "private, no-store"
    assert client.put(base + "/pick", json={"picked": False}).status_code == 200
    assert client.get(base + "/extraction").json()["status"] == "not_picked"
    abandoned = client.post(remote + "/check-job", json={
        "job_id": claim_id, "lease_token": task["lease_token"]
    }, headers=auth)
    assert abandoned.status_code == 200
    assert abandoned.json()["status"] == "cancelled"

def test_extraction_feature_off_never_creates_backlog(scenario, monkeypatch):
    monkeypatch.delenv("CAM_ETSY_EXTRACTION_WORKER_ENABLED", raising=False)
    monkeypatch.delenv("CAM_ETSY_EXTRACTION_STORAGE_ROOT", raising=False)
    client, db, _principal = scenario
    agent, headers = pair(client, db)
    image = batch("image-agent-disabled")
    image["records"]["listings"][0]["fullImageUrl"] = (
        "https://i.etsystatic.com/123/il_fullxfull.art.jpg"
    )
    assert sync(client, agent, headers, image).status_code == 200
    assert client.put("/api/v1/etsy-spy/listings/1234567890/pick",
                      json={"picked": True}).status_code == 200
    assert db.query(ProcessingJobModel).filter_by(job_type="etsy_design_extract").count() == 0
    assert client.get("/api/v1/etsy-spy/listings/1234567890/extraction").json()["status"] == "disabled"


def test_unpick_repick_gets_fresh_generation_and_rejects_old_lease(scenario, monkeypatch, tmp_path):
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_WORKER_ENABLED", "1")
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_STORAGE_ROOT", str(tmp_path))
    client, db, _ = scenario
    scout, scout_auth = pair(client, db)
    sample = batch("repick-new-generation")
    sample["records"]["listings"][0]["fullImageUrl"] = (
        "https://i.etsystatic.com/123/il_fullxfull.art.jpg"
    )
    assert sync(client, scout, scout_auth, sample).status_code == 200
    listing = "/api/v1/etsy-spy/listings/1234567890"
    assert client.put(listing + "/pick", json={"picked": True}).status_code == 200
    original = client.get(listing + "/extraction").json()["job_id"]
    assert original
    # Repeated Pick *without* Unpick is idempotent, including SQLite naive date.
    assert client.put(listing + "/pick", json={"picked": True}).status_code == 200
    assert client.get(listing + "/extraction").json()["job_id"] == original
    paired = client.post("/api/v1/etsy-spy/image-agents",
                         json={"name": "Replay Isolation"}).json()
    device_url = "/api/v1/etsy-spy/image-agents/" + paired["agent_id"]
    auth = {"Authorization": "Bearer " + paired["token"]}
    claim = client.post(device_url + "/claim", headers=auth).json()
    assert claim["task"]["id"] == original
    lease = claim["lease_token"]
    assert client.put(listing + "/pick", json={"picked": False}).status_code == 200
    assert client.put(listing + "/pick", json={"picked": True}).status_code == 200
    fresh = client.get(listing + "/extraction").json()
    assert fresh["job_id"] != original
    old = db.get(ProcessingJobModel, original)
    db.refresh(old)
    assert old.cancellation_requested is True
    check = client.post(device_url + "/check-job", headers=auth,
                        json={"job_id": original, "lease_token": lease})
    assert check.status_code == 200
    assert check.json()["status"] == "cancelled"
    assert client.post(device_url + "/result", headers=auth, json={
        "job_id": original, "lease_token": lease,
        "status": "needs_ai", "engine": "ai_review",
    }).status_code == 409
    next_claim = client.post(device_url + "/claim", headers=auth)
    assert next_claim.status_code == 200
    assert next_claim.json()["task"]["id"] == fresh["job_id"]


def test_expired_image_lease_reclaimed_only_with_new_token(scenario, monkeypatch, tmp_path):
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_WORKER_ENABLED", "1")
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_STORAGE_ROOT", str(tmp_path))
    client, db, _ = scenario
    scout, scout_auth = pair(client, db)
    sample = batch("expired-image-claim")
    sample["records"]["listings"][0]["fullImageUrl"] = (
        "https://i.etsystatic.com/123/il_fullxfull.art.jpg"
    )
    assert sync(client, scout, scout_auth, sample).status_code == 200
    listing = "/api/v1/etsy-spy/listings/1234567890"
    assert client.put(listing + "/pick", json={"picked": True}).status_code == 200
    one = client.post("/api/v1/etsy-spy/image-agents",
                      json={"name": "First Device"}).json()
    two = client.post("/api/v1/etsy-spy/image-agents",
                      json={"name": "Recovery Device"}).json()
    endpoint1 = "/api/v1/etsy-spy/image-agents/" + one["agent_id"]
    endpoint2 = "/api/v1/etsy-spy/image-agents/" + two["agent_id"]
    auth1 = {"Authorization": "Bearer " + one["token"]}
    auth2 = {"Authorization": "Bearer " + two["token"]}
    initial = client.post(endpoint1 + "/claim", headers=auth1).json()
    assert initial["task"]
    job = db.get(ProcessingJobModel, initial["task"]["id"])
    assert job.attempt_count == 1
    # Never steal a still-valid lease.
    assert client.post(endpoint2 + "/claim", headers=auth2).json()["task"] is None
    job.lease_expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db.commit()
    recovered = client.post(endpoint2 + "/claim", headers=auth2)
    assert recovered.status_code == 200, recovered.text
    payload = recovered.json()
    assert payload["task"]["id"] == job.id
    assert payload["lease_token"] != initial["lease_token"]
    assert payload["task"]["attempt_count"] == 2
    db.refresh(job)
    assert job.attempt_count == 2
    assert job.claimed_by == "etsy-image:" + two["agent_id"]
    assert client.post(endpoint1 + "/check-job", headers=auth1, json={
        "job_id": job.id, "lease_token": initial["lease_token"],
    }).status_code == 409
    assert client.post(endpoint1 + "/result", headers=auth1, json={
        "job_id": job.id, "lease_token": initial["lease_token"],
        "status": "needs_ai", "engine": "ai_review",
    }).status_code == 403
    assert client.post(endpoint2 + "/check-job", headers=auth2, json={
        "job_id": job.id, "lease_token": payload["lease_token"],
    }).json()["status"] == "processing"


def test_image_agent_daily_cap_and_tenant_overview(scenario, monkeypatch, tmp_path):
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_WORKER_ENABLED", "1")
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_STORAGE_ROOT", str(tmp_path))
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_DAILY_CAP", "1")
    client, db, principal = scenario
    scout, scout_auth = pair(client, db)
    data = batch("cap-200-day")
    data["records"]["listings"][0]["fullImageUrl"] = (
        "https://i.etsystatic.com/123/il_fullxfull.art.jpg"
    )
    assert sync(client, scout, scout_auth, data).status_code == 200
    listing = "/api/v1/etsy-spy/listings/1234567890"
    assert client.put(listing + "/pick", json={"picked": True}).status_code == 200
    paired = client.post("/api/v1/etsy-spy/image-agents",
                         json={"name": "Daily Cap Device"}).json()
    endpoint = "/api/v1/etsy-spy/image-agents/" + paired["agent_id"]
    auth = {"Authorization": "Bearer " + paired["token"]}
    first = client.post(endpoint + "/claim", headers=auth).json()
    assert first["task"]
    result = client.post(endpoint + "/result", headers=auth, json={
        "job_id": first["task"]["id"], "lease_token": first["lease_token"],
        "status": "needs_ai", "engine": "ai_review",
    })
    assert result.status_code == 200
    assert client.put(listing + "/pick", json={"picked": False}).status_code == 200
    assert client.put(listing + "/pick", json={"picked": True}).status_code == 200
    limited = client.post(endpoint + "/claim", headers=auth)
    assert limited.status_code == 200
    assert limited.json()["task"] is None
    assert limited.json()["pause_reason"] == "daily_cap_reached"
    overview = client.get("/api/v1/etsy-spy/image-agents/overview")
    assert overview.status_code == 200
    info = overview.json()
    assert info["daily_cap"] == 1
    assert info["claimed_today"] == 1
    assert info["remaining_today"] == 0
    assert info["queued"] == 1
    assert info["needs_ai_today"] == 1
    principal.active_tenant_id = "other-tenant"
    assert client.get("/api/v1/etsy-spy/image-agents/overview").json()["claimed_today"] == 0


def test_image_agent_storage_guard_and_scout_identity_isolation(scenario, monkeypatch, tmp_path):
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_WORKER_ENABLED", "1")
    root = tmp_path / "persistent"
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_STORAGE_ROOT", str(root))
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_STORAGE_QUOTA_BYTES", "22000000")
    client, db, _ = scenario
    scout, scout_auth = pair(client, db)
    source = batch("storage-one-slot")
    source["records"]["listings"][0]["fullImageUrl"] = (
        "https://i.etsystatic.com/123/il_fullxfull.art.jpg"
    )
    assert sync(client, scout, scout_auth, source).status_code == 200
    listing = "/api/v1/etsy-spy/listings/1234567890"
    assert client.put(listing + "/pick", json={"picked": True}).status_code == 200
    paired = client.post("/api/v1/etsy-spy/image-agents",
                         json={"name": "Independent Image Pilot"}).json()
    claim_url = "/api/v1/etsy-spy/image-agents/" + paired["agent_id"] + "/claim"
    headers = {"Authorization": "Bearer " + paired["token"]}
    # Image devices do not appear in Scout agent counts or Scout pairing UI.
    scouts = client.get("/api/v1/etsy-spy/agents").json()["items"]
    assert len(scouts) == 1 and scouts[0]["id"] == scout.id
    summary = client.get("/api/v1/etsy-spy/summary").json()
    assert summary["agent_count"] == 1
    state = client.get("/api/v1/etsy-spy/image-agents/overview").json()
    assert state["storage"]["ready"] is False
    assert state["storage"]["reason"] == "storage_not_provisioned"
    response = client.post(claim_url, headers=headers)
    assert response.status_code == 200
    assert response.json()["pause_reason"] == "storage_not_provisioned"
    assert response.json()["task"] is None
    root.mkdir()
    reserved = root / "reserved"
    reserved.mkdir()
    filler = reserved / "already.png"
    with filler.open("wb") as file:
        file.truncate(22_000_000)
    assert client.post(claim_url, headers=headers).json()["pause_reason"] == "storage_quota_reached"
    filler.unlink()
    ready = client.get("/api/v1/etsy-spy/image-agents/overview").json()
    assert ready["storage"]["ready"] is True
    claim = client.post(claim_url, headers=headers)
    assert claim.status_code == 200 and claim.json()["task"] is not None
    assert claim.json()["task"]["rights_status"] == "unverified"


def test_offline_hashed_image_agent_pairing_and_read_only_probe(scenario, monkeypatch):
    from hashlib import sha256
    from uuid import uuid4
    from app.modules.etsy_spy.image_agent_pairing import register_hashed_image_agent
    client, db, _ = scenario
    agent_id = str(uuid4())
    token = "A" * 64
    digest = sha256(token.encode()).hexdigest()
    assert register_hashed_image_agent(db, agent_id=agent_id, token_sha256=digest) == "paired"
    assert register_hashed_image_agent(db, agent_id=agent_id, token_sha256=digest) == "already_paired"
    assert client.get("/api/v1/etsy-spy/agents").json()["items"] == []
    assert client.get("/api/v1/etsy-spy/image-agents").json()["items"][0]["id"] == agent_id
    route = "/api/v1/etsy-spy/image-agents/" + agent_id + "/probe"
    assert client.get(route).status_code == 401
    probe = client.get(route, headers={"Authorization": "Bearer " + token})
    assert probe.status_code == 200, probe.text
    data = probe.json()
    assert data["paired"] is True and data["tenant_id"] == "boostgame"
    assert data["transport_enabled"] is False
    assert data["lease_protocol"] == "v1"
    assert db.get(EtsySpyAgent, agent_id).last_seen_at is not None
    assert client.post("/api/v1/etsy-spy/agents/" + agent_id + "/heartbeat",
        json={}, headers={"Authorization": "Bearer " + token}).status_code == 403
    from pytest import raises
    with raises(ValueError, match="device_id_collision_or_revoked"):
        register_hashed_image_agent(db, agent_id=agent_id, token_sha256="0" * 64)
    with raises(ValueError, match="unauthorized_tenant"):
        register_hashed_image_agent(
            db, agent_id=str(uuid4()), token_sha256=digest, tenant_id="other"
        )
    with raises(ValueError, match="duplicate_device_credential"):
        register_hashed_image_agent(db, agent_id=str(uuid4()), token_sha256=digest)

def test_image_agent_copy_config_is_bound_to_active_tenant(scenario):
    client, db, principal = scenario
    principal.active_tenant_id = "creative-assets-prod"
    response = client.post("/api/v1/etsy-spy/image-agents",
                           json={"name": "Tenant-scoped config"})
    assert response.status_code == 201, response.text
    data = response.json()
    assert data["tenant_id"] == "creative-assets-prod"
    assert db.get(EtsySpyAgent, data["agent_id"]).tenant_id == "creative-assets-prod"
    principal.active_tenant_id = "boostgame"
    assert all(agent["id"] != data["agent_id"] for agent in
               client.get("/api/v1/etsy-spy/image-agents").json()["items"])


def test_offline_image_agent_production_tenant_isolated_from_legacy_tenant(scenario):
    from hashlib import sha256
    from uuid import uuid4
    from pytest import raises
    from app.modules.etsy_spy.image_agent_pairing import register_hashed_image_agent
    client, db, principal = scenario
    device_id = str(uuid4())
    token = "Z" * 64
    digest = sha256(token.encode()).hexdigest()
    assert register_hashed_image_agent(db, agent_id=device_id,
        token_sha256=digest, tenant_id="creative-assets-prod") == "paired"
    # A bearer credential may probe its own tenant, not read arbitrary CAM records.
    response = client.get("/api/v1/etsy-spy/image-agents/" + device_id + "/probe",
        headers={"Authorization": "Bearer " + token})
    assert response.status_code == 200
    assert response.json()["tenant_id"] == "creative-assets-prod"
    assert all(a["id"] != device_id for a in
               client.get("/api/v1/etsy-spy/image-agents").json()["items"])
    with raises(ValueError, match="device_id_collision_or_revoked"):
        register_hashed_image_agent(db, agent_id=device_id,
            token_sha256=digest, tenant_id="boostgame")
    with raises(ValueError, match="duplicate_device_credential"):
        register_hashed_image_agent(db, agent_id=str(uuid4()),
            token_sha256=digest, tenant_id="boostgame")


def test_bulk_pick_later_selected_listings_idempotent_and_guarded(scenario):
    client, db, principal = scenario
    agent, headers = pair(client, db)
    source = batch("bulk-listings")
    source["records"]["listings"] = [
        {**product(title="Mountain Hiking Sweatshirt"), "listingKey": "1234580001"},
        {**product(title="Botanical Flowers Shirt"), "listingKey": "1234580002"},
        {**product(title="Halloween Witch Shirt"), "listingKey": "1234580003"},
        {**product(title="Gecko Lizards Sweatshirt"), "listingKey": "1234580004"},
    ]
    for item in source["records"]["listings"]:
        item["url"] = "https://www.etsy.com/listing/" + item["listingKey"]
    assert sync(client, agent, headers, source).status_code == 200
    endpoint = "/api/v1/etsy-spy/listings/bulk"

    # Validate the entire list before making a single mutation.
    for body in [
        {"action": "pick", "listingKeys": []},
        {"action": "pick", "listingKeys": ["1234580001", "1234580001"]},
        {"action": "pick", "listingKeys": ["1234580001", "bad-id"]},
        {"action": "later", "listingKeys": ["1234580001"] * 201},
        {"action": "delete", "listingKeys": ["1234580001"]},
    ]:
        assert client.post(endpoint, json=body).status_code == 422
    assert db.query(EtsySpyPicked).count() == 0
    assert db.query(EtsySpyLaterSeed).count() == 0
    principal.effective_permissions = frozenset({"etsy_spy.read"})
    assert client.post(endpoint, json={
        "action": "pick", "listingKeys": ["1234580001"],
    }).status_code == 403
    principal.effective_permissions = frozenset({"etsy_spy.read", "etsy_spy.manage"})

    picked = client.post(endpoint, json={
        "action": "pick", "listingKeys": ["1234580001", "1234580003", "1234580004"],
    })
    assert picked.status_code == 200, picked.text
    result = picked.json()
    assert result["applied"] == 2
    assert result["appliedListingKeys"] == ["1234580001", "1234580004"]
    assert result["skipped"] == [{"listingKey": "1234580003",
                                  "reason": "automatic_later"}]
    assert db.query(EtsySpyPicked).count() == 2
    feed = client.get(f"/api/v1/etsy-spy/agents/{agent.id}/picked-listings",
                      headers=headers).json()
    assert feed["complete"] and feed["total"] == 2
    assert {item["listingId"] for item in feed["items"]} == {
        "1234580001", "1234580004"}
    again = client.post(endpoint, json={"action": "pick", "listingKeys": ["1234580001"]})
    assert again.status_code == 200
    assert again.json()["applied"] == 0
    assert again.json()["skipped"][0]["reason"] == "already_picked"
    assert db.query(EtsySpyPicked).count() == 2

    later = client.post(endpoint, json={
        "action": "later", "listingKeys": ["1234580001", "1234580002", "1234580003"],
    })
    assert later.status_code == 200, later.text
    result = later.json()
    assert result["applied"] == 1
    assert result["appliedListingKeys"] == ["1234580002"]
    assert {item["reason"] for item in result["skipped"]} == {
        "must_unpick_first", "automatic_later"}
    assert db.query(EtsySpyLaterSeed).count() == 1
    assert client.post(endpoint, json={
        "action": "later", "listingKeys": ["1234580002"],
    }).json()["skipped"][0]["reason"] == "already_later"
    principal.active_tenant_id = "another-tenant"
    assert client.post(endpoint, json={
        "action": "pick", "listingKeys": ["1234580002"],
    }).json()["skipped"][0]["reason"] == "not_eligible"
    assert client.get("/api/v1/etsy-spy/summary").json()["picked"] == 0


def test_multiple_designs_are_mapped_by_position_to_one_picked_listing(
    scenario, monkeypatch, tmp_path,
):
    import base64
    import binascii
    import hashlib as hashing
    import struct
    import zlib

    monkeypatch.setenv("CAM_ETSY_EXTRACTION_WORKER_ENABLED", "1")
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_STORAGE_ROOT", str(tmp_path))
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_DAILY_CAP", "1")
    # This historical test predates Drive-only mapped PNG storage. Simulate
    # the currently supported remote media contract entirely in memory.
    from app.modules.etsy_spy import imagegen_drive as drive_module
    stored = {}

    async def fake_store_design_to_drive(*, tenant_id, job_id, asset_id,
                                         digest, png, native_master):
        assert tenant_id == "boostgame"
        assert hashing.sha256(png).hexdigest() == digest
        original_id, thumbnail_id = "test-original-" + asset_id, "test-thumb-" + asset_id
        stored[original_id] = png
        stored[thumbnail_id] = png
        return {
            "storage_provider": "google_drive_managed",
            "drive_file_id": original_id,
            "drive_thumbnail_id": thumbnail_id,
            "thumbnail_sha256": digest,
            "storage_folder_id": "test-private-folder",
            "storage_size_bytes": len(png),
            "artwork_kind": "print_png_v1",
        }

    async def fake_read_design_from_drive(*, tenant_id, asset_id, remote_id,
                                          sha256, max_bytes):
        assert tenant_id == "boostgame" and asset_id
        body = stored[remote_id]
        assert len(body) <= max_bytes
        assert hashing.sha256(body).hexdigest() == sha256
        return body

    monkeypatch.setattr(drive_module, "store_design_to_drive", fake_store_design_to_drive)
    monkeypatch.setattr(drive_module, "read_design_from_drive", fake_read_design_from_drive)
    client, db, principal = scenario
    scout, scout_auth = pair(client, db)
    incoming = batch("multi-design-sample")
    incoming["records"]["listings"][0]["fullImageUrl"] = (
        "https://i.etsystatic.com/123/il_fullxfull.multi.jpg")
    assert sync(client, scout, scout_auth, incoming).status_code == 200
    listing = "/api/v1/etsy-spy/listings/1234567890"
    assert client.put(listing + "/pick", json={"picked": True}).status_code == 200
    device = client.post("/api/v1/etsy-spy/image-agents",
                         json={"name": "Multi-position QA"}).json()
    other_device = client.post("/api/v1/etsy-spy/image-agents",
                               json={"name": "Other device"}).json()
    base = "/api/v1/etsy-spy/image-agents"
    worker = base + "/" + device["agent_id"]
    auth = {"Authorization": "Bearer " + device["token"]}
    other_auth = {"Authorization": "Bearer " + other_device["token"]}
    claimed = client.post(worker + "/claim", headers=auth).json()
    job_id = claimed["task"]["id"]
    assert client.post(worker + "/result", headers=auth, json={
        "job_id": job_id, "lease_token": claimed["lease_token"],
        "status": "needs_ai", "engine": "ai_review",
        "source_sha256": "a" * 64,
        "reason": "textured_or_nonuniform_background",
    }).status_code == 200

    def chunk(kind, raw):
        signed = kind + raw
        return (struct.pack(">I", len(raw)) + signed +
                struct.pack(">I", binascii.crc32(signed) & 0xFFFFFFFF))

    head = struct.pack(">IIBBBBB", 4500, 5400, 8, 6, 0, 0, 0)
    pixel_line = bytes(4500 * 4 + 1)
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head)
           + chunk(b"IDAT", zlib.compress(pixel_line * 5400, 6))
           + chunk(b"IEND", b""))
    hash_png = hashing.sha256(png).hexdigest()
    request = {
        "job_id": job_id, "source_sha256": "a" * 64,
        "output_sha256": hash_png,
        "png_base64": base64.b64encode(png).decode(),
        "position": "front", "position_verified": True,
        "variant": 1, "method": "local_layered",
        "print_ready": False, "rights_verified": False, "ocr_verified": False,
    }
    endpoint = worker + "/designs"
    assert client.post(endpoint, headers=other_auth, json=request).status_code in (401, 403, 409)
    assert client.post(endpoint, headers=auth,
        json={**request, "position_verified": False}).status_code == 422
    assert client.post(endpoint, headers=auth,
        json={**request, "rights_verified": True}).status_code == 422
    assert client.post(endpoint, headers=auth,
        json={**request, "source_sha256": "f" * 64}).status_code == 422
    one = client.post(endpoint, headers=auth, json=request)
    assert one.status_code == 200, one.text
    assert one.json()["already_mapped"] is False
    assert client.post(endpoint, headers=auth, json=request).json()["already_mapped"] is True
    two = client.post(endpoint, headers=auth,
                      json={**request, "position": "back"})
    assert two.status_code == 200, two.text
    assert two.json()["design_id"] != one.json()["design_id"]

    mapped = client.get("/api/v1/etsy-spy/listings",
                        params={"pick_state": "picked"}).json()["items"][0]
    designs = mapped["designs"]
    assert [d["position"] for d in designs] == ["front", "back"]
    assert all(d["print_ready"] is False and
               d["rights_status"] == "unverified" for d in designs)
    assert all(d["listing_key"] == "1234567890" and
               d["job_id"] == job_id for d in designs)
    assert mapped["extraction"]["status"] == "needs_ai"
    image = client.get(designs[0]["original_url"])
    assert image.status_code == 200 and image.content == png
    thumb = client.get(designs[0]["thumbnail_url"])
    assert thumb.status_code == 200 and thumb.content.startswith(b"\x89PNG")
    assert thumb.headers["cache-control"] == "private, max-age=300, must-revalidate"
    assert client.get(listing + "/extraction").json()["status"] == "needs_ai"
    db.refresh(db.get(ProcessingJobModel, job_id))
    assert db.get(ProcessingJobModel, job_id).payload_json["result"]["status"] == "needs_ai"
    assert len(db.get(ProcessingJobModel, job_id).payload_json["design_assets"]) == 2
    assert client.post(worker + "/claim", headers=auth).json()["pause_reason"] == "daily_cap_reached"

    principal.active_tenant_id = "other-tenant"
    assert client.get(designs[0]["original_url"]).status_code == 404
    principal.active_tenant_id = "boostgame"
    assert client.put(listing + "/pick", json={"picked": False}).status_code == 200
    assert client.get(designs[0]["original_url"]).status_code == 404

def test_stale_picked_listing_keeps_mapped_png_and_deduplicates_observations(
    scenario, monkeypatch, tmp_path,
):
    """A Scout inactive marker must not hide a Picked design already in CAM."""
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_WORKER_ENABLED", "1")
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_STORAGE_ROOT", str(tmp_path))
    client, db, principal = scenario
    scout, auth = pair(client, db)
    incoming = batch("picked-stale-design")
    incoming["records"]["listings"][0]["fullImageUrl"] = (
        "https://i.etsystatic.com/123/il_fullxfull.design.jpg")
    assert sync(client, scout, auth, incoming).status_code == 200
    endpoint = "/api/v1/etsy-spy/listings"
    assert client.put(endpoint + "/1234567890/pick",
                      json={"picked": True}).status_code == 200
    job = db.query(ProcessingJobModel).filter_by(
        tenant_id=principal.active_tenant_id,
        job_type="etsy_design_extract",
        entity_id="1234567890",
    ).one()
    job.status = "completed"
    job.payload_json = {
        **job.payload_json,
        "result": {"status": "needs_ai", "source_sha256": "b" * 64},
        "design_assets": [{
            "id": "a" * 24, "position": "unknown", "variant": 1,
            "method": "imagegen", "output_sha256": "c" * 64,
            "status": "needs_review",
        }],
    }
    historic = db.query(EtsySpyListing).filter_by(
        tenant_id=principal.active_tenant_id,
        listing_key="1234567890",
    ).one()
    historic.is_current = False
    # A keyword blacklisted after Pick must stop new discovery, but must
    # not erase an already-selected product or its reviewed PNG history.
    db.add(EtsySpyBlacklist(tenant_id=principal.active_tenant_id,
                            phrase="rudolph"))
    db.commit()

    response = client.get(endpoint, params={"pick_state": "picked"})
    assert response.status_code == 200, response.text
    rows = response.json()["items"]
    assert len(rows) == 1
    assert rows[0]["listingKey"] == "1234567890"
    assert len(rows[0]["designs"]) == 1
    assert rows[0]["designs"][0]["method"] == "imagegen"
    assert rows[0]["extraction"]["status"] == "needs_ai"
    # The listing ID is also searchable directly from the Picked table.
    searched = client.get(endpoint, params={"pick_state": "picked", "q": "1234567890"})
    assert searched.status_code == 200
    assert [row["listingKey"] for row in searched.json()["items"]] == ["1234567890"]
    # New observations cannot duplicate the Picked row or its PNG.
    duplicate = {column.name: getattr(historic, column.name)
                 for column in EtsySpyListing.__table__.columns}
    duplicate.update(source_session_id="session-new", keyword="Etsy recent result",
                     is_current=True)
    db.add(EtsySpyListing(**duplicate))
    db.commit()
    latest = client.get(endpoint, params={"pick_state": "picked"}).json()
    assert latest["total"] == 1
    assert latest["items"][0]["listingKey"] == "1234567890"
    assert len(latest["items"][0]["designs"]) == 1
    assert client.get(endpoint, params={"pick_state": "eligible"}).json()["total"] == 0
    principal.active_tenant_id = "other-tenant"
    assert client.get(endpoint, params={"pick_state": "picked"}).json()["total"] == 0


def test_queue_only_backfill_preserves_pilot_claim_cap_and_existing_jobs(
    scenario, monkeypatch, tmp_path,
):
    client, db, principal = scenario
    agent, headers = pair(client, db)
    original = batch("backfill-existing-job")
    original["records"]["listings"][0]["fullImageUrl"] = (
        "https://i.etsystatic.com/123/il_fullxfull.initial.jpg")
    assert sync(client, agent, headers, original).status_code == 200

    monkeypatch.setenv("CAM_ETSY_EXTRACTION_WORKER_ENABLED", "1")
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_STORAGE_ROOT", str(tmp_path))
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_DAILY_CAP", "1")
    assert client.put("/api/v1/etsy-spy/listings/1234567890/pick",
                      json={"picked": True}).status_code == 200

    # A second listing was picked earlier, without extraction enabled.
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_WORKER_ENABLED", "0")
    second = batch("backfill-second-source")
    second["records"]["listings"][0].update({
        "listingKey": "1234567888",
        "url": "https://www.etsy.com/listing/1234567888/other",
        "pageTitle": "Other Design Sweatshirt",
        "fullImageUrl": "https://i.etsystatic.com/123/il_fullxfull.other.jpg",
    })
    assert sync(client, agent, headers, second).status_code == 200
    assert client.put("/api/v1/etsy-spy/listings/1234567888/pick",
                      json={"picked": True}).status_code == 200
    assert db.query(ProcessingJobModel).filter_by(job_type="etsy_design_extract").count() == 1
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_WORKER_ENABLED", "1")
    backfill = "/api/v1/etsy-spy/extractions/backfill"
    # Existing pilot behavior remains unchanged.
    assert client.post(backfill, json={"limit": 50, "dry_run": False}).json()["blocked"] == "pilot_job_pending"
    assert client.post(backfill, json={"queue_only": "yes"}).status_code == 422
    preview = client.post(backfill, json={"limit": 200, "queue_only": True}).json()
    assert preview["ready"] == 1 and preview["created"] == 0
    applied = client.post(backfill, json={
        "limit": 200, "queue_only": True, "dry_run": False,
    })
    assert applied.status_code == 200, applied.text
    assert applied.json()["created"] == 1
    assert applied.json()["queue_only"] is True
    assert db.query(ProcessingJobModel).filter_by(job_type="etsy_design_extract").count() == 2
    assert client.post(backfill, json={
        "limit": 200, "queue_only": True, "dry_run": False,
    }).json()["created"] == 0
    assert db.query(ProcessingJobModel).filter_by(job_type="etsy_design_extract").count() == 2

def test_orchestrator_v1_opt_in_and_isolated_chatgpt_receipt(scenario, monkeypatch, tmp_path):
    from app.modules.etsy_spy import image_agent as image_agent_module
    # No live Google Drive or production uploads in the in-memory SQLite test.
    monkeypatch.setattr(image_agent_module, "design_storage_capacity",
                        lambda: {"ready": True, "reason": "test_drive_configured"})
    import base64
    import binascii
    import hashlib
    import struct
    import zlib

    monkeypatch.setenv("CAM_ETSY_EXTRACTION_WORKER_ENABLED", "1")
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_STORAGE_ROOT", str(tmp_path))
    monkeypatch.delenv("CAM_ETSY_IMAGE_ORCHESTRATOR_ENABLED", raising=False)
    client, db, principal = scenario
    spy, headers = pair(client, db)
    initial = batch("orchestrator-claim")
    initial["records"]["listings"][0]["fullImageUrl"] = "https://i.etsystatic.com/123/il_fullxfull.art.jpg"
    assert sync(client, spy, headers, initial).status_code == 200
    assert client.put("/api/v1/etsy-spy/listings/1234567890/pick", json={"picked": True}).status_code == 200
    agent = client.post("/api/v1/etsy-spy/image-agents", json={"name": "Orchestrator"}).json()
    route = "/api/v1/etsy-spy/image-agents/" + agent["agent_id"]
    auth = {"Authorization": "Bearer " + agent["token"]}
    orchestrator = {**auth, "X-CAM-Image-Worker": "orchestrator-v1"}
    assert client.post(route + "/claim", headers=orchestrator).json()["pause_reason"] == "orchestrator_not_enabled"
    monkeypatch.setenv("CAM_ETSY_IMAGE_ORCHESTRATOR_ENABLED", "1")
    assert client.post(route + "/claim", headers=auth).json()["pause_reason"] == "orchestrator_device_upgrade_required"
    claim = client.post(route + "/claim", headers=orchestrator).json()
    assert claim["task"]["execution_mode"] == "orchestrator_v1"
    assert client.post(route + "/claim", headers=orchestrator).json()["lease_token"] == claim["lease_token"]
    assert client.post(route + "/claim", headers=auth).json()["pause_reason"] == "existing_mode_task_requires_completion"

    def chunk(name, data):
        blob = name + data
        return struct.pack(">I", len(data)) + blob + struct.pack(">I", binascii.crc32(blob) & 0xffffffff)

    ihdr = struct.pack(">IIBBBBB", 4500, 5400, 8, 6, 0, 0, 0)
    png = (bytes.fromhex("89504e470d0a1a0a") + chunk(b"IHDR", ihdr)
           + chunk(b"IDAT", zlib.compress(bytes(1 + 4500*4) * 5400))
           + chunk(b"IEND", b""))
    qa = {"schema": "cam-image-orchestrator-qa-v1", "method": "chatgpt_assisted",
          "width": 4500, "height": 5400, "dpi": 300,
          "alpha_pixel_verified": True, "transparent_fraction": 0.5,
          "border_transparent_fraction": 0.9, "qa_status": "needs_review",
          "review_flags": [], "manual_text_review_required": True,
          "manual_artwork_review_required": True, "print_ready": False,
          "ocr_verified": False, "rights_verified": False}
    payload = {"job_id": claim["task"]["id"], "lease_token": claim["lease_token"],
               "status": "needs_review", "engine": "chatgpt_assisted",
               "png_base64": base64.b64encode(png).decode(),
               "output_sha256": hashlib.sha256(png).hexdigest(),
               "source_sha256": "a" * 64, "qa": qa}
    for changed in (
        {**payload, "qa": {**qa, "rights_verified": True}},
        {**payload, "qa": {**qa, "alpha_pixel_verified": False}},
        {**payload, "qa": {**qa, "method": "fast_cpu"}},
        {**payload, "qa": {**qa, "border_transparent_fraction": 0.0}},
        {**payload, "source_sha256": ""},
    ):
        assert client.post(route + "/result", json=changed, headers=auth).status_code == 422
    assert db.get(ProcessingJobModel, payload["job_id"]).status == "processing"
    accepted = client.post(route + "/result", json=payload, headers=auth)
    assert accepted.status_code == 200, accepted.text
    assert client.post(route + "/result", json=payload, headers=auth).json() == accepted.json()
    stored = db.get(ProcessingJobModel, payload["job_id"]).payload_json["result"]
    assert stored["engine"] == "chatgpt_assisted"
    assert stored["manual_qa_required"] is True
    assert stored["print_ready"] is False
    assert stored["rights_status"] == "unverified"

def test_orchestrator_claim_opt_in_and_legacy_receipt_isolation(scenario, monkeypatch, tmp_path):
    """Legacy workers never accidentally claim a v1 job or spoof ImageGen output."""
    from app.modules.etsy_spy import image_agent as image_agent_module
    monkeypatch.setattr(image_agent_module, "design_storage_capacity",
                        lambda: {"ready": True, "reason": "test_drive_configured"})
    import base64
    import binascii
    import hashlib
    import struct
    import zlib

    monkeypatch.setenv("CAM_ETSY_EXTRACTION_WORKER_ENABLED", "1")
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_STORAGE_ROOT", str(tmp_path))
    monkeypatch.delenv("CAM_ETSY_IMAGE_ORCHESTRATOR_ENABLED", raising=False)
    client, db, principal = scenario
    agent, spy_headers = pair(client, db)
    original = batch("orchestrator-worker-contract")
    original["records"]["listings"][0]["fullImageUrl"] = (
        "https://i.etsystatic.com/123/il_fullxfull.art.jpg")
    assert sync(client, agent, spy_headers, original).status_code == 200
    assert client.put("/api/v1/etsy-spy/listings/1234567890/pick",
                      json={"picked": True}).status_code == 200
    paired = client.post("/api/v1/etsy-spy/image-agents",
                         json={"name": "Orchestrator Pilot"}).json()
    base = "/api/v1/etsy-spy/image-agents/" + paired["agent_id"]
    auth = {"Authorization": "Bearer " + paired["token"]}
    newer = {**auth, "X-CAM-Image-Worker": "orchestrator-v1"}

    not_enabled = client.post(base + "/claim", headers=newer)
    assert not_enabled.status_code == 200
    assert not_enabled.json() == {
        "task": None, "pause_reason": "orchestrator_not_enabled"}
    assert db.query(ProcessingJobModel).filter(
        ProcessingJobModel.status == "processing").count() == 0

    monkeypatch.setenv("CAM_ETSY_IMAGE_ORCHESTRATOR_ENABLED", "1")
    old_client = client.post(base + "/claim", headers=auth)
    assert old_client.status_code == 200
    assert old_client.json()["pause_reason"] == "orchestrator_device_upgrade_required"
    claimed = client.post(base + "/claim", headers=newer).json()
    assert claimed["task"]["execution_mode"] == "orchestrator_v1"
    assert claimed["task"]["engine"] == "auto"
    assert claimed["task"]["rights_status"] == "unverified"
    assert client.post(base + "/claim", headers=newer).json()["lease_token"] == claimed["lease_token"]
    assert client.post(base + "/claim", headers=auth).json()["pause_reason"] == "existing_mode_task_requires_completion"

    def chunk(kind, data):
        block = kind + data
        return struct.pack(">I", len(data)) + block + struct.pack(">I", binascii.crc32(block) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", 4500, 5400, 8, 6, 0, 0, 0)
    scanline = bytes(1 + 4500 * 4)
    png = (bytes([137, 80, 78, 71, 13, 10, 26, 10])
           + chunk(b"IHDR", header)
           + chunk(b"IDAT", zlib.compress(scanline * 5400, 6))
           + chunk(b"IEND", b""))
    qa = {
        "schema": "cam-image-orchestrator-qa-v1",
        "method": "chatgpt_assisted", "width": 4500, "height": 5400,
        "dpi": 300, "alpha_pixel_verified": True,
        "transparent_fraction": 0.5,
        "border_transparent_fraction": 0.9,
        "qa_status": "needs_review", "review_flags": [],
        "manual_artwork_review_required": True,
        "manual_text_review_required": True,
        "print_ready": False, "ocr_verified": False,
        "rights_verified": False,
    }
    request = {
        "job_id": claimed["task"]["id"], "lease_token": claimed["lease_token"],
        "status": "needs_review", "engine": "chatgpt_assisted",
        "png_base64": base64.b64encode(png).decode(),
        "output_sha256": hashlib.sha256(png).hexdigest(),
        "source_sha256": "f" * 64,
        "qa": qa,
    }
    for bad in (
        {**request, "qa": {**qa, "rights_verified": True}},
        {**request, "qa": {**qa, "alpha_pixel_verified": False}},
        {**request, "qa": {**qa, "method": "fast_cpu"}},
        {**request, "qa": {**qa, "border_transparent_fraction": 0.0}},
        {**request, "source_sha256": ""},
    ):
        assert client.post(base + "/result", json=bad, headers=auth).status_code == 422
    assert db.get(ProcessingJobModel, request["job_id"]).status == "processing"
    accepted = client.post(base + "/result", json=request, headers=auth)
    assert accepted.status_code == 200, accepted.text
    assert client.post(base + "/result", json=request, headers=auth).json() == accepted.json()
    stored = db.get(ProcessingJobModel, request["job_id"]).payload_json["result"]
    assert stored["engine"] == "chatgpt_assisted"
    assert stored["qa"]["alpha_pixel_verified"] is True
    assert stored["rights_status"] == "unverified"
    assert stored["print_ready"] is False
    assert stored["manual_qa_required"] is True

def test_tiktok_skill_auto_on_pick_idempotent_status_and_unpick(scenario, monkeypatch):
    """A picked listing queues one draft; no provider executes in the HTTP request."""
    from sqlalchemy import select
    from app.modules.etsy_spy import tiktok_skill
    import importlib
    spy_router = importlib.import_module("app.modules.etsy_spy.router")
    monkeypatch.setattr(tiktok_skill, "is_enabled", lambda: True)
    monkeypatch.setattr(tiktok_skill, "auto_on_pick_enabled", lambda: True)
    monkeypatch.setattr(spy_router, "tiktok_skill_enabled", lambda: True)
    monkeypatch.setattr(spy_router, "tiktok_auto_on_pick_enabled", lambda: True)
    client, db, principal = scenario
    agent, headers = pair(client, db)
    assert sync(client, agent, headers, batch()).status_code == 200
    listing = db.scalar(select(EtsySpyListing).where(
        EtsySpyListing.tenant_id == "boostgame",
        EtsySpyListing.listing_key == "1234567890"))
    listing.metadata_json = {"fullImageUrl": "https://i.etsystatic.com/12345/il_fullxfull.abc.jpg"}
    db.commit()
    picked = "/api/v1/etsy-spy/listings/1234567890/pick"
    assert client.put(picked, json={"picked": True}).status_code == 200
    jobs = db.scalars(select(ProcessingJobModel).where(
        ProcessingJobModel.job_type == tiktok_skill.JOB_TYPE)).all()
    assert len(jobs) == 1 and jobs[0].status == "pending"
    status = client.get("/api/v1/etsy-spy/listings?pick_state=picked")
    assert status.status_code == 200
    assert status.json()["items"][0]["tiktokListing"]["status"] == "pending"
    detail = client.get("/api/v1/etsy-spy/listings/1234567890/tiktok-listing")
    assert detail.status_code == 200 and detail.json()["draft_only"] is True
    assert detail.json()["enabled"] is True
    assert client.post("/api/v1/etsy-spy/listings/1234567890/tiktok-listing/queue").status_code == 200
    assert db.query(ProcessingJobModel).filter(
        ProcessingJobModel.job_type == tiktok_skill.JOB_TYPE).count() == 1
    overview = client.get("/api/v1/etsy-spy/tiktok-listings/overview").json()
    assert overview["counts"]["pending"] == 1
    assert overview["keyword_source"] == "ytrends_etsy_context"
    assert overview["version"] == tiktok_skill.PROFILE_VERSION
    assert overview["ytrends_enabled"] is True
    assert client.put(picked, json={"picked": False}).status_code == 200
    db.refresh(jobs[0])
    assert jobs[0].cancellation_requested is True
    assert client.get("/api/v1/etsy-spy/listings/1234567890/tiktok-listing").status_code == 404


def test_tiktok_ytrends_refresh_preserves_existing_draft_without_gemini(scenario, monkeypatch):
    from sqlalchemy import select
    from app.modules.etsy_spy import tiktok_skill
    import importlib
    spy_router = importlib.import_module("app.modules.etsy_spy.router")
    client, db, principal = scenario
    agent, headers = pair(client, db)
    assert sync(client, agent, headers, batch()).status_code == 200
    listing = db.scalar(select(EtsySpyListing).where(
        EtsySpyListing.tenant_id == "boostgame",
        EtsySpyListing.listing_key == "1234567890"))
    listing.metadata_json = {"fullImageUrl": "https://i.etsystatic.com/12345/il_fullxfull.abc.jpg"}
    db.commit()
    monkeypatch.setattr(tiktok_skill, "is_enabled", lambda: True)
    monkeypatch.setattr(spy_router, "tiktok_skill_enabled", lambda: True)
    monkeypatch.setattr(spy_router, "tiktok_auto_on_pick_enabled", lambda: False)
    assert client.put("/api/v1/etsy-spy/listings/1234567890/pick",
                      json={"picked": True}).status_code == 200
    base = "/api/v1/etsy-spy/listings/1234567890/tiktok-listing"
    assert client.post(base + "/queue").status_code == 200
    job = db.scalar(select(ProcessingJobModel).where(
        ProcessingJobModel.job_type == tiktok_skill.JOB_TYPE))
    assert job is not None
    job.status = "completed"
    original = {"title": "Existing draft title", "description": "Existing description",
                "highlights": ["One", "Two", "Three"], "search_terms": ["original"],
                "warnings": ["tiktok_keyword_metrics_unverified"],
                "qa_status": "needs_fact_check", "ytrends_status": "unavailable",
                "published": False}
    job.payload_json = {**job.payload_json, "result": original}
    db.commit()
    base = "/api/v1/etsy-spy/listings/1234567890/tiktok-listing"
    async def provider_unavailable(title, **kwargs):
        return {"status": "unavailable", "source": "trends.ytuong.ai",
                "marketplace": "etsy", "query": "oh holy night",
                "keywords": [{"keyword": "oh holy night", "status": "unavailable",
                              "listings": None, "as_of_date": None}]}
    monkeypatch.setattr(spy_router, "research_etsy_keyword_set", provider_unavailable)
    unavailable = client.post(base + "/ytrends/refresh")
    assert unavailable.status_code == 503
    db.refresh(job)
    assert job.payload_json["result"] == original  # No overwrite on 0/1.
    calls = []
    async def researched(title, **kwargs):
        calls.append({"title": title, "force": kwargs.get("force_refresh")})
        count = 36 if len(calls) == 1 else 38
        return {"status": "connected", "source": "trends.ytuong.ai",
                "marketplace": "etsy", "query": "oh holy night",
                "as_of_date": "2026-11-12", "median_data_age_days": 78,
                "total_listings": count, "total_sellers": 31,
                "competition_level": "medium", "opportunity_score": 54.5,
                "keywords": [
                    {"keyword": "oh holy night", "status": "connected",
                     "listings": count, "competition": "medium",
                     "as_of_date": "2026-11-12"}],
                "dataset_note": "Indexed Etsy subset; not TikTok Shop search data."}
    monkeypatch.setattr(spy_router, "research_etsy_keyword_set", researched)
    refreshed = client.post(base + "/ytrends/refresh")
    assert refreshed.status_code == 200, refreshed.text
    result = refreshed.json()["result"]
    assert result["title"] == original["title"]
    assert result["description"] == original["description"]
    assert result["search_terms"] == original["search_terms"]
    assert result["ytrends_status"] == "connected"
    assert result["ytrends_evidence"]["total_listings"] == 36
    assert result["published"] is False
    assert len(calls) == 1 and calls[0]["force"] is True
    assert db.query(ProcessingJobModel).filter(
        ProcessingJobModel.job_type == tiktok_skill.JOB_TYPE).count() == 1
    second = client.post(base + "/ytrends/refresh")
    assert second.status_code == 200
    assert second.json()["result"]["ytrends_evidence"]["total_listings"] == 38
    assert len(calls) == 2 and all(call["force"] for call in calls)
    assert len([v for v in second.json()["result"]["warnings"]
                if v == "ytrends_etsy_snapshot_not_tiktok_search"]) == 1
    assert client.post("/api/v1/etsy-spy/listings/9999999999/tiktok-listing/ytrends/refresh").status_code == 404


def test_tiktok_regenerate_completed_draft_keeps_old_result_and_researches_again(
    scenario, monkeypatch,
):
    from sqlalchemy import select
    from app.modules.etsy_spy import tiktok_skill
    import importlib
    spy_router = importlib.import_module("app.modules.etsy_spy.router")
    client, db, principal = scenario
    agent, headers = pair(client, db)
    assert sync(client, agent, headers, batch()).status_code == 200
    listing = db.scalar(select(EtsySpyListing).where(
        EtsySpyListing.tenant_id == "boostgame",
        EtsySpyListing.listing_key == "1234567890"))
    listing.metadata_json = {
        "fullImageUrl": "https://i.etsystatic.com/12345/il_fullxfull.abc.jpg",
    }
    db.commit()
    monkeypatch.setattr(tiktok_skill, "is_enabled", lambda: True)
    monkeypatch.setattr(spy_router, "tiktok_skill_enabled", lambda: True)
    monkeypatch.setattr(spy_router, "tiktok_auto_on_pick_enabled", lambda: False)
    assert client.put("/api/v1/etsy-spy/listings/1234567890/pick",
                      json={"picked": True}).status_code == 200
    base = "/api/v1/etsy-spy/listings/1234567890/tiktok-listing"
    assert client.post(base + "/queue").status_code == 200
    original = db.scalar(select(ProcessingJobModel).where(
        ProcessingJobModel.job_type == tiktok_skill.JOB_TYPE))
    draft = {
        "title": "Original Holy Night Draft", "description": "Existing description",
        "highlights": ["Design", "Gift", "Occasion"], "search_terms": ["holy night"],
        "warnings": ["ytrends_mcp_unavailable"],
        "qa_status": "needs_fact_check", "ytrends_status": "unavailable",
        "published": False,
    }
    original.status = "completed"
    original.payload_json = {**original.payload_json, "result": draft}
    db.commit()
    before = client.get(base).json()
    assert before["status"] == "needs_fact_check"
    assert before["can_regenerate"] is True
    queued = client.post(base + "/regenerate")
    assert queued.status_code == 200, queued.text
    assert queued.json()["status"] == "pending"
    assert queued.json()["job_id"] != original.id
    repeated = client.post(base + "/regenerate")
    assert repeated.status_code == 200
    assert repeated.json()["job_id"] == queued.json()["job_id"]
    detail = client.get(base).json()
    assert detail["status"] == "pending"
    assert detail["previous_job_id"] == original.id
    assert detail["previous_draft"] == draft
    assert db.query(ProcessingJobModel).filter(
        ProcessingJobModel.job_type == tiktok_skill.JOB_TYPE).count() == 2
    db.refresh(original)
    assert original.payload_json["result"] == draft
    assert client.post(
        "/api/v1/etsy-spy/listings/9999999999/tiktok-listing/regenerate"
    ).status_code == 404


def test_tiktok_skill_backfill_dry_run_and_feature_off(scenario, monkeypatch):
    from sqlalchemy import select
    from app.modules.etsy_spy import tiktok_skill
    import importlib
    spy_router = importlib.import_module("app.modules.etsy_spy.router")
    client, db, principal = scenario
    agent, headers = pair(client, db)
    assert sync(client, agent, headers, batch()).status_code == 200
    listing = db.scalar(select(EtsySpyListing).where(
        EtsySpyListing.tenant_id == "boostgame",
        EtsySpyListing.listing_key == "1234567890"))
    listing.metadata_json = {"thumbnailUrl": "https://i.etsystatic.com/12345/il_340x270.abc.jpg"}
    db.commit()
    monkeypatch.setattr(tiktok_skill, "is_enabled", lambda: False)
    monkeypatch.setattr(spy_router, "tiktok_skill_enabled", lambda: False)
    assert client.put("/api/v1/etsy-spy/listings/1234567890/pick",
                      json={"picked": True}).status_code == 200
    assert client.post("/api/v1/etsy-spy/tiktok-listings/backfill",
                       json={"limit": 10, "dry_run": False}).status_code == 503
    assert db.query(ProcessingJobModel).filter(
        ProcessingJobModel.job_type == tiktok_skill.JOB_TYPE).count() == 0
    monkeypatch.setattr(tiktok_skill, "is_enabled", lambda: True)
    monkeypatch.setattr(spy_router, "tiktok_skill_enabled", lambda: True)
    preview = client.post("/api/v1/etsy-spy/tiktok-listings/backfill",
                          json={"limit": 5, "dry_run": True})
    assert preview.status_code == 200 and preview.json()["ready"] == 1
    assert db.query(ProcessingJobModel).filter(
        ProcessingJobModel.job_type == tiktok_skill.JOB_TYPE).count() == 0
    backfill = client.post("/api/v1/etsy-spy/tiktok-listings/backfill",
                          json={"limit": 5, "dry_run": False})
    assert backfill.status_code == 200 and backfill.json()["created"] == 1
    again = client.post("/api/v1/etsy-spy/tiktok-listings/backfill",
                        json={"limit": 5, "dry_run": False})
    assert again.status_code == 200 and again.json()["created"] == 0
    principal.active_tenant_id = "other-tenant"
    assert client.get("/api/v1/etsy-spy/listings/1234567890/tiktok-listing").status_code == 404

def test_tiktok_manual_pilot_does_not_auto_enqueue_and_can_retry(scenario, monkeypatch):
    from sqlalchemy import select
    from app.modules.etsy_spy import tiktok_skill
    import importlib
    spy_router = importlib.import_module("app.modules.etsy_spy.router")
    client, db, _principal = scenario
    agent, headers = pair(client, db)
    assert sync(client, agent, headers, batch()).status_code == 200
    listing = db.scalar(select(EtsySpyListing).where(
        EtsySpyListing.tenant_id == "boostgame",
        EtsySpyListing.listing_key == "1234567890"))
    listing.metadata_json = {"fullImageUrl": "https://i.etsystatic.com/12345/il_fullxfull.abc.jpg"}
    db.commit()
    monkeypatch.setattr(tiktok_skill, "is_enabled", lambda: True)
    monkeypatch.setattr(tiktok_skill, "auto_on_pick_enabled", lambda: False)
    monkeypatch.setattr(spy_router, "tiktok_skill_enabled", lambda: True)
    monkeypatch.setattr(spy_router, "tiktok_auto_on_pick_enabled", lambda: False)
    picked_url = "/api/v1/etsy-spy/listings/1234567890/pick"
    assert client.put(picked_url, json={"picked": True}).status_code == 200
    assert db.query(ProcessingJobModel).filter(
        ProcessingJobModel.job_type == tiktok_skill.JOB_TYPE).count() == 0
    overview = client.get("/api/v1/etsy-spy/tiktok-listings/overview").json()
    assert overview["enabled"] is True and overview["auto_on_pick"] is False
    queue = "/api/v1/etsy-spy/listings/1234567890/tiktok-listing/queue"
    assert client.post(queue).status_code == 200
    assert client.post(queue).status_code == 200
    job = db.scalar(select(ProcessingJobModel).where(
        ProcessingJobModel.job_type == tiktok_skill.JOB_TYPE))
    assert job is not None
    assert db.query(ProcessingJobModel).filter(
        ProcessingJobModel.job_type == tiktok_skill.JOB_TYPE).count() == 1
    job.status = "failed"
    job.attempt_count = job.max_attempts
    job.last_error_code = "tiktok_listing_invalid_output"
    db.commit()
    retry = "/api/v1/etsy-spy/listings/1234567890/tiktok-listing/retry"
    response = client.post(retry)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "pending"
    assert db.get(ProcessingJobModel, job.id).payload_json["manual_retry_count"] == 1
    assert client.post("/api/v1/etsy-spy/tiktok-listings/backfill",
                       json={"limit": 6, "dry_run": False}).status_code == 422

def _session_fenced_orchestrator_job(scenario, monkeypatch, tmp_path):
    """Use only existing in-memory scenario tables; never touch production DB."""
    from uuid import uuid4
    from app.modules.etsy_spy import image_agent as image_module

    monkeypatch.setenv("CAM_ETSY_EXTRACTION_WORKER_ENABLED", "1")
    monkeypatch.setenv("CAM_ETSY_IMAGE_ORCHESTRATOR_ENABLED", "1")
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_STORAGE_ROOT", str(tmp_path))
    monkeypatch.setenv("CAM_AGENT_HARNESS_EXECUTOR_SESSION_FENCE_ENABLED", "1")
    monkeypatch.setattr(image_module, "design_storage_capacity",
                        lambda: {"ready": True, "reason": "test_drive"})
    client, db, _ = scenario
    scout, scout_auth = pair(client, db)
    sample = batch("image-session-fence")
    sample["records"]["listings"][0]["fullImageUrl"] = (
        "https://i.etsystatic.com/123/il_fullxfull.art.jpg"
    )
    assert sync(client, scout, scout_auth, sample).status_code == 200
    assert client.put("/api/v1/etsy-spy/listings/1234567890/pick",
                      json={"picked": True}).status_code == 200
    paired = client.post("/api/v1/etsy-spy/image-agents",
                         json={"name": "Session Bound Device"}).json()
    root = "/api/v1/etsy-spy/image-agents/" + paired["agent_id"]
    base_headers = {
        "Authorization": "Bearer " + paired["token"],
        "X-CAM-Image-Worker": "orchestrator-v1",
    }
    first_session, other_session = str(uuid4()), str(uuid4())
    return (
        client, db, root, base_headers,
        {**base_headers, "X-CAM-Executor-Session": first_session},
        {**base_headers, "X-CAM-Executor-Session": other_session},
        first_session,
    )


def test_session_fenced_claim_blocks_other_tab_and_result_replay(
    scenario, monkeypatch, tmp_path,
):
    from app.modules.agent_harness.executor_session_fence import SESSION_FENCE_FIELD

    client, db, root, base, a, b, session_id = _session_fenced_orchestrator_job(
        scenario, monkeypatch, tmp_path,
    )
    probe = client.get(root + "/probe", headers=base)
    assert probe.status_code == 200
    assert probe.json()["harness_executor_session_fence_ready"] is True
    assert client.post(root + "/claim", headers=base).status_code == 422
    assert client.post(root + "/claim", headers={
        **base, "X-CAM-Executor-Session": "not-a-uuid",
    }).status_code == 422
    assert db.query(ProcessingJobModel).filter_by(status="processing").count() == 0

    first_response = client.post(root + "/claim", headers=a)
    assert first_response.status_code == 200, first_response.text
    first = first_response.json()
    assert first["task"] and first["task"]["attempt_count"] == 1
    job = db.get(ProcessingJobModel, first["task"]["id"])
    assert SESSION_FENCE_FIELD in job.payload_json
    assert session_id not in str(job.payload_json)
    assert client.post(root + "/claim", headers=a).json()["lease_token"] == first["lease_token"]
    assert client.post(root + "/claim", headers=b).json() == {
        "task": None, "pause_reason": "executor_session_conflict",
    }

    request = {"job_id": job.id, "lease_token": first["lease_token"]}
    assert client.post(root + "/check-job", headers=b, json=request).status_code == 409
    assert client.post(root + "/check-job", headers=base, json=request).status_code == 409
    assert client.post(root + "/result", headers=b, json={
        **request, "status": "needs_ai", "engine": "ai_review",
    }).status_code == 409

    monkeypatch.setenv("CAM_AGENT_HARNESS_EXTERNAL_HEARTBEAT_ENABLED", "1")
    monkeypatch.setenv("CAM_AGENT_HARNESS_EXTERNAL_HEARTBEAT_SIGNING_KEY", "a" * 64)
    heartbeat = {
        "protocol": "cam-agent-external-hb-v1",
        **request, "attempt_count": 1,
    }
    assert client.post(root + "/harness-heartbeat",
                       headers=b, json=heartbeat).status_code == 409
    assert client.post(root + "/harness-heartbeat",
                       headers=a, json=heartbeat).status_code == 200
    assert client.post(root + "/check-job", headers=a, json=request).json()["status"] == "processing"
    good = client.post(root + "/result", headers=a, json={
        **request, "status": "needs_ai", "engine": "ai_review",
    })
    assert good.status_code == 200, good.text
    assert client.post(root + "/result", headers=b, json={
        **request, "status": "needs_ai", "engine": "ai_review",
    }).status_code == 409
    assert db.query(ProcessingJobModel).filter_by(status="completed").count() == 1


def test_expired_fenced_attempt_reclaims_with_new_session_and_token(
    scenario, monkeypatch, tmp_path,
):
    from app.modules.agent_harness.executor_session_fence import SESSION_FENCE_FIELD

    client, db, root, base, a, b, _ = _session_fenced_orchestrator_job(
        scenario, monkeypatch, tmp_path,
    )
    first = client.post(root + "/claim", headers=a).json()
    job = db.get(ProcessingJobModel, first["task"]["id"])
    old_digest = job.payload_json[SESSION_FENCE_FIELD]["session_digest"]
    job.lease_expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db.commit()

    second_response = client.post(root + "/claim", headers=b)
    assert second_response.status_code == 200, second_response.text
    second = second_response.json()
    assert second["task"]["id"] == job.id
    assert second["task"]["attempt_count"] == 2
    assert second["lease_token"] != first["lease_token"]
    db.refresh(job)
    assert job.payload_json[SESSION_FENCE_FIELD]["session_digest"] != old_digest
    assert db.query(ProcessingJobModel).filter_by(job_type="etsy_design_extract").count() == 1
    assert client.post(root + "/check-job", headers=a, json={
        "job_id": job.id, "lease_token": second["lease_token"],
    }).status_code == 409
    assert client.post(root + "/check-job", headers=a, json={
        "job_id": job.id, "lease_token": first["lease_token"],
    }).status_code == 409
    assert client.post(root + "/check-job", headers=b, json={
        "job_id": job.id, "lease_token": second["lease_token"],
    }).json()["status"] == "processing"

    # Turning the rollout flag off cannot bypass an already-bound live lease.
    monkeypatch.delenv("CAM_AGENT_HARNESS_EXECUTOR_SESSION_FENCE_ENABLED")
    assert client.post(root + "/claim", headers=base).json()["pause_reason"] == (
        "executor_session_conflict"
    )
    assert client.post(root + "/check-job", headers=base, json={
        "job_id": job.id, "lease_token": second["lease_token"],
    }).status_code == 409

def test_eligible_extraction_claim_preserves_pick_identity(scenario, monkeypatch, tmp_path):
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_WORKER_ENABLED", "1")
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_STORAGE_ROOT", str(tmp_path))
    monkeypatch.setenv("CAM_ETSY_ELIGIBLE_EXTRACTION_ENABLED", "1")
    monkeypatch.delenv("CAM_ETSY_IMAGE_ORCHESTRATOR_ENABLED", raising=False)
    client, db, principal = scenario
    scout, headers = pair(client, db)
    payload = batch("eligible-extraction")
    payload["records"]["listings"][0]["fullImageUrl"] = "https://i.etsystatic.com/123/il_fullxfull.art.jpg"
    assert sync(client, scout, headers, payload).status_code == 200
    base = "/api/v1/etsy-spy/listings/1234567890"
    paired = client.post("/api/v1/etsy-spy/image-agents", json={"name": "Eligible extraction"}).json()
    path = "/api/v1/etsy-spy/image-agents/" + paired["agent_id"]
    auth = {"Authorization": "Bearer " + paired["token"]}
    assert client.get(base + "/extraction").json()["status"] == "not_queued"
    q = client.get(path + "/extraction-queue", headers=auth).json()
    assert q["eligible_enabled"] is True and q["eligible_available"] == 1
    assert q["waiting"] == 0
    claim_response = client.post(path + "/claim", headers=auth)
    assert claim_response.status_code == 200, claim_response.text
    claim = claim_response.json()
    job_id = claim["task"]["id"]
    assert claim["task"]["source_scope"] == "eligible"
    assert db.query(EtsySpyPicked).count() == 0
    assert db.query(ProcessingJobModel).filter_by(job_type="etsy_design_extract").count() == 1
    eligible = client.get("/api/v1/etsy-spy/listings?pick_state=eligible").json()["items"][0]
    assert eligible["extraction"]["job_id"] == job_id
    assert eligible["extraction"]["status"] == "processing"
    assert not eligible["picked"] and eligible["designs"] == []
    assert "tiktokListing" not in eligible and "videoUgc" not in eligible
    assert client.get(base + "/extraction").json()["job_id"] == job_id
    assert client.post(path + "/check-job", headers=auth, json={
        "job_id": job_id, "lease_token": claim["lease_token"]}).json()["status"] == "processing"
    assert client.put(base + "/pick", json={"picked": True}).status_code == 200
    assert client.get(base + "/extraction").json()["job_id"] == job_id
    assert db.query(ProcessingJobModel).filter_by(job_type="etsy_design_extract").count() == 1
    assert client.put(base + "/pick", json={"picked": False}).status_code == 200
    db.refresh(db.get(ProcessingJobModel, job_id))
    assert db.get(ProcessingJobModel, job_id).cancellation_requested is False
    result = client.post(path + "/result", headers=auth, json={
        "job_id": job_id, "lease_token": claim["lease_token"], "status": "needs_ai", "engine": "ai_review"})
    assert result.status_code == 200, result.text
    assert client.get(base + "/extraction").json()["status"] == "needs_ai"
    assert client.post(path + "/claim", headers=auth).json()["task"] is None
    principal.active_tenant_id = "other-tenant"
    assert client.get(base + "/extraction").json()["status"] == "not_picked"


def test_eligible_extraction_excludes_stale_and_preserves_picked_priority(scenario, monkeypatch, tmp_path):
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_WORKER_ENABLED", "1")
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_STORAGE_ROOT", str(tmp_path))
    monkeypatch.setenv("CAM_ETSY_ELIGIBLE_EXTRACTION_ENABLED", "1")
    monkeypatch.delenv("CAM_ETSY_IMAGE_ORCHESTRATOR_ENABLED", raising=False)
    client, db, _ = scenario
    scout, headers = pair(client, db)
    payload = batch("eligible-priority")
    first = payload["records"]["listings"][0]
    first["fullImageUrl"] = "https://i.etsystatic.com/123/il_fullxfull.first.jpg"
    second = {**first, "listingKey": "1234567888", "pageTitle": "Second Shirt",
              "url": "https://www.etsy.com/listing/1234567888/second",
              "fullImageUrl": "https://i.etsystatic.com/123/il_fullxfull.second.jpg"}
    payload["records"]["listings"].append(second)
    assert sync(client, scout, headers, payload).status_code == 200
    assert client.put("/api/v1/etsy-spy/listings/1234567890/pick", json={"picked": True}).status_code == 200
    paired = client.post("/api/v1/etsy-spy/image-agents", json={"name": "Eligible priority"}).json()
    path = "/api/v1/etsy-spy/image-agents/" + paired["agent_id"]
    auth = {"Authorization": "Bearer " + paired["token"]}
    claim = client.post(path + "/claim", headers=auth).json()
    assert claim["task"]["listing_key"] == "1234567890"
    assert claim["task"]["source_scope"] == "picked"
    assert client.post(path + "/result", headers=auth, json={
        "job_id": claim["task"]["id"], "lease_token": claim["lease_token"], "status": "needs_ai", "engine": "ai_review"}).status_code == 200
    claim = client.post(path + "/claim", headers=auth).json()
    assert claim["task"]["listing_key"] == "1234567888" and claim["task"]["source_scope"] == "eligible"
    row = db.query(EtsySpyListing).filter_by(listing_key="1234567888").one()
    row.is_current = False
    db.commit()
    assert client.post(path + "/check-job", headers=auth, json={
        "job_id": claim["task"]["id"], "lease_token": claim["lease_token"]}).json()["status"] == "cancelled"
    assert client.post(path + "/result", headers=auth, json={
        "job_id": claim["task"]["id"], "lease_token": claim["lease_token"], "status": "needs_ai", "engine": "ai_review"}).status_code == 409
    assert client.post(path + "/claim", headers=auth).json()["task"] is None


@pytest.mark.parametrize("blocked", ["ready", "delayed", "active"])
def test_strict_picked_first_blocks_materialized_eligible_retry(scenario, monkeypatch, tmp_path, blocked):
    from app.modules.etsy_spy.extraction import create_extraction_on_pick

    monkeypatch.setenv("CAM_ETSY_EXTRACTION_WORKER_ENABLED", "1")
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_STORAGE_ROOT", str(tmp_path))
    monkeypatch.setenv("CAM_ETSY_ELIGIBLE_EXTRACTION_ENABLED", "1")
    monkeypatch.delenv("CAM_ETSY_IMAGE_ORCHESTRATOR_ENABLED", raising=False)
    client, db, _ = scenario
    scout, headers = pair(client, db)
    payload = batch("strict-picked-first")
    first = payload["records"]["listings"][0]
    first["fullImageUrl"] = "https://i.etsystatic.com/123/il_fullxfull.first.jpg"
    second = {**first, "listingKey": "1234567888", "pageTitle": "Second Shirt",
              "url": "https://www.etsy.com/listing/1234567888/second",
              "fullImageUrl": "https://i.etsystatic.com/123/il_fullxfull.second.jpg"}
    payload["records"]["listings"].append(second)
    assert sync(client, scout, headers, payload).status_code == 200
    # Both jobs originally arrived from Eligible. Pick promotes the first by
    # actual membership, even though its immutable source_scope is eligible.
    for key in ("1234567890", "1234567888"):
        listing = db.query(EtsySpyListing).filter_by(listing_key=key).one()
        assert create_extraction_on_pick(db, "boostgame", listing, datetime.now(timezone.utc), source_scope="eligible") is not None
    db.commit()
    assert client.put("/api/v1/etsy-spy/listings/1234567890/pick", json={"picked": True}).status_code == 200
    picked = db.query(ProcessingJobModel).filter_by(entity_id="1234567890", job_type="etsy_design_extract").one()
    eligible = db.query(ProcessingJobModel).filter_by(entity_id="1234567888", job_type="etsy_design_extract").one()
    assert picked.payload_json["source_scope"] == "eligible"
    eligible.priority = 30
    eligible.status = "retry"
    now = datetime.now(timezone.utc)
    if blocked == "delayed":
        picked.status = "retry"
        picked.next_attempt_at = now + timedelta(minutes=10)
    elif blocked == "active":
        picked.status = "processing"
        picked.claimed_by = "etsy-image:other-worker"
        picked.claimed_at = now
        picked.lease_expires_at = now + timedelta(minutes=10)
    db.commit()
    paired = client.post("/api/v1/etsy-spy/image-agents", json={"name": "Strict Picked first"}).json()
    path = "/api/v1/etsy-spy/image-agents/" + paired["agent_id"]
    auth = {"Authorization": "Bearer " + paired["token"]}
    response = client.post(path + "/claim", headers=auth)
    assert response.status_code == 200, response.text
    if blocked == "ready":
        claim = response.json()
        assert claim["task"]["listing_key"] == "1234567890"
        assert client.post(path + "/result", headers=auth, json={
            "job_id": claim["task"]["id"], "lease_token": claim["lease_token"], "status": "needs_ai", "engine": "ai_review"}).status_code == 200
    else:
        assert response.json()["task"] is None
        db.refresh(picked)
        picked.status = "completed"
        db.commit()
    db.refresh(eligible)
    assert eligible.status == "retry"
    claim = client.post(path + "/claim", headers=auth).json()
    assert claim["task"]["listing_key"] == "1234567888"


@pytest.mark.parametrize("scope", ["eligible", "picked"])
def test_thumbnail_override_reextract_preserves_design_and_scope(scenario, monkeypatch, tmp_path, scope):
    client, db, principal = scenario
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_WORKER_ENABLED", "1")
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_STORAGE_ROOT", str(tmp_path))
    monkeypatch.setenv("CAM_ETSY_ELIGIBLE_EXTRACTION_ENABLED", "1")
    monkeypatch.setenv("CAM_ETSY_IMAGE_ORCHESTRATOR_ENABLED", "1")
    monkeypatch.setattr("app.modules.etsy_spy.image_agent.design_storage_capacity", lambda: {"ready": True})
    agent, headers = pair(client, db)
    original_url = "https://i.etsystatic.com/123/il_fullxfull.original.jpg"
    new_url = "https://i.etsystatic.com/123/il_fullxfull.replacement.jpg"
    later_url = "https://i.etsystatic.com/123/il_fullxfull.later.jpg"
    source = batch("thumbnail-override-1")
    source["records"]["listings"][0]["fullImageUrl"] = original_url
    assert sync(client, agent, headers, source).status_code == 200
    base = "/api/v1/etsy-spy/listings/1234567890"
    if scope == "picked":
        assert client.put(base + "/pick", json={"picked": True}).status_code == 200
    else:
        from app.modules.etsy_spy.extraction import enqueue_next_eligible
        assert enqueue_next_eligible(db, "boostgame") is not None
        db.commit()
    old = db.query(ProcessingJobModel).filter_by(job_type="etsy_design_extract").one()
    old.status = "completed"
    old.payload_json = {**old.payload_json, "result": {"status": "needs_review", "output_sha256": "a"*64}}
    db.commit()
    route = base + "/thumbnail/reextract"
    for invalid in ("http://i.etsystatic.com/a.jpg", "https://evil.example/a.jpg",
                    "https://i.etsystatic.com.evil.example/a.jpg", "https://i.etsystatic.com/a.jpg?x=1"):
        assert client.post(route, json={"image_url": invalid}).status_code == 422
    principal.active_tenant_id = "another-tenant"
    assert client.post(route, json={"image_url": new_url}).status_code == 404
    principal.active_tenant_id = "boostgame"
    principal.effective_permissions = frozenset({"etsy_spy.read"})
    assert client.post(route, json={"image_url": new_url}).status_code == 403
    principal.effective_permissions = frozenset({"etsy_spy.read", "etsy_spy.manage"})
    response = client.post(route, json={"image_url": new_url})
    assert response.status_code == 200, response.text
    first = response.json()
    assert first["thumbnailUrl"] == new_url and first["status"] == "pending"
    retry = db.get(ProcessingJobModel, first["job_id"])
    assert retry.payload_json["source"]["url"] == new_url
    assert retry.payload_json["source_scope"] == scope
    assert retry.payload_json["retry"]["kind"] == "thumbnail_override"
    assert retry.priority == 30
    again = client.post(route, json={"image_url": new_url}).json()
    assert again["already_queued"] is True and again["job_id"] == retry.id
    row = client.get("/api/v1/etsy-spy/listings", params={"pick_state": scope}).json()["items"][0]
    assert row["thumbnailUrl"] == row["fullImageUrl"] == row["thumbnailOverrideUrl"] == new_url
    assert row["designs"][0]["job_id"] == old.id
    # Another source replaces an unclaimed job without touching old PNGs.
    replaced = client.post(route, json={"image_url": later_url})
    assert replaced.status_code == 200, replaced.text
    active = db.get(ProcessingJobModel, replaced.json()["job_id"])
    db.refresh(retry)
    assert retry.cancellation_requested is True
    active.status = "processing"
    db.commit()
    assert client.post(route, json={"image_url": new_url}).status_code == 409
    active.status = "completed"
    active.payload_json = {**active.payload_json, "result": {"status": "needs_review", "output_sha256": "b"*64}}
    db.commit()
    row = client.get("/api/v1/etsy-spy/listings", params={"pick_state": scope}).json()["items"][0]
    assert row["thumbnailUrl"] == later_url
    assert [asset["job_id"] for asset in row["designs"]] == [active.id]
    assert old.payload_json["result"]["output_sha256"] == "a"*64
    if scope == "eligible":
        assert db.query(EtsySpyPicked).count() == 0
        assert client.put(base + "/pick", json={"picked": True}).status_code == 200
        assert db.query(ProcessingJobModel).filter_by(job_type="etsy_design_extract").count() == 3
        row = client.get("/api/v1/etsy-spy/listings?pick_state=picked").json()["items"][0]
        assert row["thumbnailUrl"] == later_url

def test_saved_image_gallery_recent_sort_includes_seasonal_later_without_unpick(scenario):
    client, db, _ = scenario
    agent, headers = pair(client, db)
    seasonal, ordinary, empty, unpicked = ("1234500901", "1234500902", "1234500903", "1234500904")
    payload = batch("image-gallery-scope")
    payload["records"]["listings"] = [
        {**product(title=title), "listingKey":key,
         "url":f"https://www.etsy.com/listing/{key}/test"}
        for key,title in [(seasonal,"Friendsgiving Thanksgiving Shirt"),
                          (ordinary,"Cat Lover Shirt"),(empty,"Flower Shirt"),
                          (unpicked,"Book Shirt")]]
    assert sync(client,agent,headers,payload).status_code==200
    for key in (seasonal,ordinary,empty):
        db.add(EtsySpyPicked(tenant_id="boostgame",listing_key=key))
    now=datetime.now(timezone.utc)
    for tenant,key,created in [
        ("boostgame",seasonal,now),
        ("boostgame",ordinary,now-timedelta(hours=2)),
        ("boostgame",unpicked,now+timedelta(hours=1)),
        ("other-tenant",empty,now+timedelta(hours=2)),
    ]:
        db.add(EtsySpyListingImage(
            tenant_id=tenant,listing_key=key,pack_id="sp-"+"a"*40,slot=1,
            garment_code="C1717",design_sha256="a"*64,source_sha256="b"*64,
            placement="front",drive_folder_id="folder",drive_thumbnail_folder_id="thumb",
            output_sha256="c"*64,thumbnail_sha256="d"*64,drive_file_id="original",
            drive_thumbnail_id="thumbnail",created_at=created,
            source_job_id="cam-image-pack-test",native_width=1600,native_height=1600))
    db.commit()
    url="/api/v1/etsy-spy/listings"
    normal=client.get(url,params={"pick_state":"picked","sort":"listingImageRecent"}).json()
    assert [i["listingKey"] for i in normal["items"]]==[ordinary,empty]
    assert db.get(EtsySpyPicked,("boostgame",seasonal)) is not None
    for direction,expected in [("desc",[seasonal,ordinary]),("asc",[ordinary,seasonal])]:
        seen=[]
        for page in (1,2):
            r=client.get(url,params={"pick_state":"picked","image_gallery":"true",
                "sort":"listingImageRecent","dir":direction,"page":page,"page_size":1})
            assert r.status_code==200,r.text
            result=r.json()
            assert result["total"]==2
            item=result["items"][0]
            seen.append(item["listingKey"])
            assert item["galleryLater"]==(item["listingKey"]==seasonal)
            assert item["listingImages"][0]["generationCounts"]["muse"]==1
        assert seen==expected
    for extra in ({"pick_state":"eligible"},{"observed_day":"2026-12-02"},{"group":"sports"}):
        params={"pick_state":"picked","image_gallery":"true",**extra}
        assert client.get(url,params=params).status_code==422
    assert client.get(url,params={"pick_state":"later"}).json()["items"][0]["listingKey"]==seasonal

def test_shop_review_discovery_preserves_explicit_source_and_existing_demand_gate(scenario):
    client, db, _ = scenario
    agent, headers = pair(client, db)
    rows = [
        ("1234567890", {}, True),
        ("2234567890", {"shopReviewStars": 3}, False),
        ("3234567890", {"shopReviewPage": 0}, False),
        ("4234567890", {"itemReviews": 3}, False),
        ("5234567890", {"cartLowerBound": False}, False),
        ("6234567890", {"sourceKind": "search", "sourceKinds": ["search"]}, False),
        ("7234567890", {"sourceShopUrl": "https://www.etsy.com/listing/7234567890/shirt"}, False),
        ("8234567890", {"shopReviewPage": 2, "shopReviewStars": 4}, True),
    ]
    for key, extra, _ in rows:
        source = batch(batch_id="shop-review-discovery-" + key, title="Vintage Puppy Sweatshirt")
        source["records"]["listings"][0].update({
            "keyword": "Vintage Puppy Sweatshirt", "sourceKind": "shop", "sourceKinds": ["shop"],
            "listingKey": key, "url": "https://www.etsy.com/listing/" + key + "/shirt",
            "badge": None, "searchBadge": None, "views24h": None, "inCarts": 20,
            "cartLowerBound": True, "itemReviews": 4, "shopPosition": None,
            "shopReviewPage": 3, "shopReviewStars": 5,
            "sourceShopUrl": "https://www.etsy.com/shop/PrintStudio",
            **extra,
        })
        result = sync(client, agent, headers, source)
        assert result.status_code == 200, result.text
    result = client.get("/api/v1/etsy-spy/listings?pick_state=eligible")
    assert result.status_code == 200, result.text
    eligible = {row["listingKey"]: row for row in result.json()["items"]}
    assert set(eligible) == {key for key, _, valid in rows if valid}
    assert eligible["1234567890"]["shopPosition"] is None
    assert eligible["1234567890"]["shopReviewDiscovery"] == {"version": 1, "page": 3, "stars": 5}
    assert eligible["8234567890"]["shopReviewDiscovery"]["stars"] == 4

@pytest.mark.parametrize("materialized", [False, True])
def test_image_fleet_alternates_new_claims_across_workers(scenario, monkeypatch, tmp_path, materialized):
    from uuid import uuid4
    from app.modules.etsy_spy import image_agent
    from app.modules.etsy_spy.extraction import create_extraction_on_pick, EXTRACTION_JOB_TYPE

    for flag in ("EXTRACTION_WORKER", "ELIGIBLE_EXTRACTION", "IMAGE_ORCHESTRATOR", "GEMINI_WEB"):
        monkeypatch.setenv(f"CAM_ETSY_{flag}_ENABLED", "1")
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_STORAGE_ROOT", str(tmp_path))
    monkeypatch.setenv("CAM_AGENT_HARNESS_EXECUTOR_SESSION_FENCE_ENABLED", "1")
    monkeypatch.setattr(image_agent, "design_storage_capacity", lambda: {"ready": True})
    client, db, _ = scenario
    scout, headers = pair(client, db)
    payload = batch("balanced-claims")
    keys = [str(1234567890 + i) for i in range(8)]
    first = payload["records"]["listings"][0]
    payload["records"]["listings"] = [
        {**first, "listingKey": key, "pageTitle": "Shirt " + key,
         "url": f"https://www.etsy.com/listing/{key}/shirt",
         "fullImageUrl": f"https://i.etsystatic.com/123/il_fullxfull.{key}.jpg"}
        for key in keys
    ]
    assert sync(client, scout, headers, payload).status_code == 200
    base = "/api/v1/etsy-spy"
    now = datetime.now(timezone.utc)
    # Promote an Eligible job to Picked without rewriting its source metadata.
    queued = keys[:1] + (keys[4:] if materialized else [])
    for key in queued:
        listing = db.query(EtsySpyListing).filter_by(listing_key=key).one()
        job = create_extraction_on_pick(db, "boostgame", listing, now, source_scope="eligible")
        job.priority = 90 if key == keys[0] else 100
    db.commit()
    for key in keys[:4]:
        assert client.put(f"{base}/listings/{key}/pick", json={"picked": True}).status_code == 200

    workers = []
    for i in range(4):
        name = "DESKTOP-3FR0LF0-Gemini-Web" if i == 1 else f"Balanced worker {i}"
        device = client.post(base + "/image-agents", json={"name": name}).json()
        auth = {"Authorization": "Bearer " + device["token"], "X-CAM-Executor-Session": str(uuid4()),
                "X-CAM-Image-Worker": "gemini-web-v1" if i == 1 else "orchestrator-v1"}
        workers.append((base + "/image-agents/" + device["agent_id"] + "/claim", auth))

    claimed = []
    for order in ((0, 1, 2, 3), (3, 0, 2, 1)):
        for index in order:
            endpoint, auth = workers[index]
            claim = client.post(endpoint, headers=auth).json()
            task = claim["task"]
            assert task, claim
            if not claimed:
                assert task["listing_key"] == keys[0] and task["source_scope"] == "eligible"
            claimed.append(task["listing_key"])
            assert client.post(endpoint, headers=auth).json()["lease_token"] == claim["lease_token"]
        assert [key in keys[:4] for key in claimed[-4:]] == [True, False, True, False]
        db.query(ProcessingJobModel).filter_by(job_type=EXTRACTION_JOB_TYPE, status="processing").update(
            {"status": "completed", "completed_at": datetime.now(timezone.utc), "lease_expires_at": None})
        db.commit()
    assert sorted(claimed) == keys
    assert db.query(EtsySpyPicked).count() == 4
    assert db.query(ProcessingJobModel).filter_by(job_type=EXTRACTION_JOB_TYPE).count() == 8


@pytest.mark.parametrize("gemini_index", [0, 3])
@pytest.mark.parametrize("materialized", [False, True])
def test_image_fleet_keeps_four_distinct_leases(scenario, monkeypatch, tmp_path, gemini_index, materialized):
    """One ready Picked, a future retry, and a mixed pool of four workers."""
    from uuid import uuid4
    from app.modules.etsy_spy import image_agent
    from app.modules.etsy_spy.extraction import create_extraction_on_pick, EXTRACTION_JOB_TYPE

    for flag in ("EXTRACTION_WORKER", "ELIGIBLE_EXTRACTION", "IMAGE_ORCHESTRATOR", "GEMINI_WEB"):
        monkeypatch.setenv(f"CAM_ETSY_{flag}_ENABLED", "1")
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_STORAGE_ROOT", str(tmp_path))
    monkeypatch.setenv("CAM_AGENT_HARNESS_EXECUTOR_SESSION_FENCE_ENABLED", "1")
    monkeypatch.setattr(image_agent, "design_storage_capacity", lambda: {"ready": True})
    client, db, _ = scenario
    scout, headers = pair(client, db)
    payload = batch("fleet-claim")
    listings = payload["records"]["listings"]
    listings[0]["fullImageUrl"] = "https://i.etsystatic.com/123/il_fullxfull.art.jpg"
    keys = ["1234567890", "1234567881", "1234567882", "1234567883", "1234567884"]
    for key in keys[1:]:
        listings.append({**listings[0], "listingKey": key, "pageTitle": "Shirt " + key,
                         "url": f"https://www.etsy.com/listing/{key}/shirt",
                         "fullImageUrl": f"https://i.etsystatic.com/123/il_fullxfull.{key}.jpg"})
    assert sync(client, scout, headers, payload).status_code == 200
    base = "/api/v1/etsy-spy"
    for key in keys[:2]:
        assert client.put(f"{base}/listings/{key}/pick", json={"picked": True}).status_code == 200
    now = datetime.now(timezone.utc)
    jobs = db.query(ProcessingJobModel).filter_by(job_type=EXTRACTION_JOB_TYPE)
    delayed = jobs.filter_by(entity_id=keys[1]).one()
    delayed.status = "retry"
    delayed.next_attempt_at = now + timedelta(minutes=20)
    if materialized:
        for key in keys[2:]:
            listing = db.query(EtsySpyListing).filter_by(listing_key=key).one()
            eligible = create_extraction_on_pick(db, "boostgame", listing, now, source_scope="eligible")
            eligible.priority = 100
    db.commit()
    workers = []
    for i in range(4):
        gemini = i == gemini_index
        name = "DESKTOP-3FR0LF0-Gemini-Web" if gemini else f"ChatGPT worker {i}"
        device = client.post(base + "/image-agents", json={"name": name}).json()
        endpoint = base + "/image-agents/" + device["agent_id"] + "/claim"
        auth = {"Authorization": "Bearer " + device["token"], "X-CAM-Executor-Session": str(uuid4()),
                "X-CAM-Image-Worker": "gemini-web-v1" if gemini else "orchestrator-v1"}
        response = client.post(endpoint, headers=auth)
        assert response.status_code == 200, response.text
        claim = response.json()
        assert claim["task"], claim
        workers.append((endpoint, auth, claim))
    assigned = [claim["task"]["listing_key"] for _, _, claim in workers]
    assert assigned[0] == keys[0]
    assert set(assigned[1:]) == set(keys[2:])
    assert len({claim["task"]["id"] for _, _, claim in workers}) == 4
    for endpoint, auth, claim in reversed(workers):
        replay = client.post(endpoint, headers=auth).json()
        assert replay["task"]["id"] == claim["task"]["id"]
        assert replay["lease_token"] == claim["lease_token"]
    db.expire_all()
    assert delayed.status == "retry" and delayed.claimed_by is None
    assert jobs.filter_by(status="processing").count() == 4


def test_gemini_web_dedicated_worker_provider_and_lease_fence(scenario, monkeypatch, tmp_path):
    from uuid import uuid4
    from app.modules.etsy_spy import image_agent as image_agent_module
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_WORKER_ENABLED", "1")
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_STORAGE_ROOT", str(tmp_path))
    monkeypatch.setenv("CAM_ETSY_IMAGE_ORCHESTRATOR_ENABLED", "1")
    monkeypatch.setenv("CAM_ETSY_GEMINI_WEB_ENABLED", "0")
    monkeypatch.delenv("CAM_AGENT_HARNESS_EXECUTOR_SESSION_FENCE_ENABLED", raising=False)
    monkeypatch.setattr(image_agent_module, "design_storage_capacity",
                        lambda: {"ready": True, "reason": "test_drive_configured"})
    client, db, _ = scenario
    scout, headers = pair(client, db)
    original = batch("gemini-web-contract")
    original["records"]["listings"][0]["fullImageUrl"] = "https://i.etsystatic.com/123/il_fullxfull.art.jpg"
    assert sync(client, scout, headers, original).status_code == 200
    assert client.put("/api/v1/etsy-spy/listings/1234567890/pick", json={"picked": True}).status_code == 200
    def device(label):
        a = client.post("/api/v1/etsy-spy/image-agents", json={"name": label}).json()
        return "/api/v1/etsy-spy/image-agents/" + a["agent_id"], {"Authorization": "Bearer " + a["token"]}
    route, auth = device("DESKTOP-3FR0LF0-Gemini-Web")
    other_route, other_auth = device("ChatGPT worker")
    session = str(uuid4())
    gemini = {**auth, "X-CAM-Image-Worker": "gemini-web-v1", "X-CAM-Executor-Session": session}
    other = {**other_auth, "X-CAM-Image-Worker": "orchestrator-v1"}
    probe = client.get(route + "/probe", headers=auth).json()
    assert probe["gemini_web_supported"] is True and probe["gemini_web_contract"] == "v1"
    assert probe["gemini_web_claim_ready"] is False
    assert client.get(other_route + "/probe", headers=other_auth).json()["gemini_web_supported"] is False
    assert client.post(route + "/claim", headers=gemini).json()["pause_reason"] == "gemini_web_not_enabled"
    assert client.post(route + "/claim", headers=auth).status_code == 403
    assert client.post(other_route + "/claim", headers={**other, "X-CAM-Image-Worker": "gemini-web-v1"}).status_code == 403
    monkeypatch.delenv("CAM_ETSY_GEMINI_WEB_ENABLED", raising=False)
    assert client.get(route + "/probe", headers=auth).json()["gemini_web_claim_ready"] is True
    assert client.post(route + "/claim", headers={**auth, "X-CAM-Image-Worker": "gemini-web-v1"}).status_code == 422
    response = client.post(route + "/claim", headers=gemini)
    assert response.status_code == 200, response.text
    claim = response.json()
    assert claim["task"]["execution_provider"] == "gemini_web"
    assert claim["task"]["execution_mode"] == "orchestrator_v1"
    job_id = claim["task"]["id"]
    assert client.post(route + "/claim", headers=gemini).json()["lease_token"] == claim["lease_token"]
    wrong_session = {**gemini, "X-CAM-Executor-Session": str(uuid4())}
    assert client.post(route + "/claim", headers=wrong_session).json()["pause_reason"] == "executor_session_conflict"
    job = db.get(ProcessingJobModel, job_id)
    job.lease_expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db.commit()
    assert client.post(other_route + "/claim", headers=other).json()["task"] is None
    repeated = client.post(route + "/claim", headers=gemini).json()
    assert repeated["lease_token"] == claim["lease_token"]
    assert repeated["task"]["attempt_count"] == claim["task"]["attempt_count"]
    receipt = {"job_id": job_id, "lease_token": claim["lease_token"],
               "status": "needs_ai", "engine": "ai_review",
               "source_sha256": "a" * 64, "reason": "gemini_web_review"}
    assert client.post(route + "/check-job", headers=wrong_session, json=receipt).status_code == 409
    assert client.post(route + "/check-job", headers=gemini, json=receipt).json()["status"] == "processing"
    assert client.post(route + "/result", headers=gemini, json={**receipt, "engine": "chatgpt_assisted"}).status_code == 422
    assert client.post(route + "/result", headers=gemini, json={**receipt, "source_sha256": ""}).status_code == 422
    accepted = client.post(route + "/result", headers=gemini, json=receipt)
    assert accepted.status_code == 200, accepted.text
    assert client.post(route + "/result", headers=gemini, json=receipt).json() == accepted.json()
    assert client.post(route + "/result", headers=gemini, json={**receipt, "source_sha256": "b" * 64}).status_code == 409
    db.refresh(job)
    assert job.payload_json["result"]["execution_provider"] == "gemini_web"
    assert job.payload_json["result"]["print_ready"] is False

    # Validate actual production mapping contract, including source evidence,
    # provider provenance, lost ACK replay and session ownership.
    from app.modules.etsy_spy import imagegen_drive as drive_module
    from hashlib import sha256
    import base64
    from io import BytesIO
    from PIL import Image, ImageDraw
    stored = []
    async def store(*, tenant_id, job_id, asset_id, digest, png, native_master):
        assert tenant_id == "boostgame" and native_master
        assert sha256(png).hexdigest() == digest
        stored.append(asset_id)
        return {"storage_provider": "google_drive_managed",
                "drive_file_id": "original-" + asset_id,
                "drive_thumbnail_id": "thumb-" + asset_id,
                "thumbnail_sha256": digest, "storage_folder_id": "test-folder",
                "storage_size_bytes": len(png), "artwork_kind": "native_master_v2",
                "native_width": 1200, "native_height": 1200}
    monkeypatch.setattr(drive_module, "store_design_to_drive", store)
    im = Image.new("RGBA", (1200, 1200))
    ImageDraw.Draw(im).rectangle((280, 300, 919, 899), fill=(30, 90, 160, 255))
    buf = BytesIO()
    im.save(buf, format="PNG")
    raw = buf.getvalue()
    bbox = [.1, .2, .4, .7]
    evidence = sha256(json.dumps(["cam-design-evidence-v3", "a" * 64, "front_center",
        [1000, 2000, 4000, 7000]], separators=(",", ":")).encode()).hexdigest()
    inventory = {"inventory_version": 3, "listing_type": "single_design",
                 "design_evidence_id": evidence, "artwork_id": "D01", "ink_variant_id": "I01",
                 "garment_group_id": "G01", "set_id": None, "view_id": "V01",
                 "view_side": "front", "region": "front_center", "crop_sha256": "a" * 64,
                 "bbox_normalized": bbox, "crop_bbox_normalized": [0, 0, 1, 1],
                 "observations": [{"observation_id": "O01", "view_id": "V01",
                     "garment_group_id": "G01", "set_id": None, "view_side": "front",
                     "bbox_normalized": bbox}]}
    mapping = {"job_id": job_id, "source_sha256": "a" * 64,
               "output_sha256": sha256(raw).hexdigest(), "png_base64": base64.b64encode(raw).decode(),
               "position": "front", "position_verified": True, "variant": 1, "method": "imagegen",
               "artwork_kind": "native_master_v2", "inventory_v3": inventory,
               "execution_provider": "gemini_web", "print_ready": False,
               "rights_verified": False, "ocr_verified": False}
    assert client.post(route + "/designs", headers=wrong_session, json=mapping).status_code == 409
    assert client.post(route + "/designs", headers=gemini,
        json={**mapping, "execution_provider": "chatgpt"}).status_code == 422
    assert client.post(route + "/designs", headers=gemini,
        json={**mapping, "print_ready": True}).status_code == 422
    out = client.post(route + "/designs", headers=gemini, json=mapping)
    assert out.status_code == 200, out.text
    assert out.json()["execution_provider"] == "gemini_web"
    assert out.json()["output_sha256"] == mapping["output_sha256"]
    assert out.json()["print_ready"] is False
    assert client.post(route + "/designs", headers=gemini, json=mapping).json()["already_mapped"] is True
    assert len(stored) == 1
    db.refresh(job)
    assert job.payload_json["design_assets"][0]["execution_provider"] == "gemini_web"
    from app.modules.etsy_spy.design_artifacts import project_design_assets
    assert project_design_assets(job)[0]["execution_provider"] == "gemini_web"

def test_sms_discard_blocks_eligible_extraction_claim(scenario, monkeypatch, tmp_path):
    from datetime import datetime, timezone
    from uuid import uuid4
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_WORKER_ENABLED", "1")
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_STORAGE_ROOT", str(tmp_path))
    monkeypatch.setenv("CAM_ETSY_ELIGIBLE_EXTRACTION_ENABLED", "1")
    monkeypatch.delenv("CAM_ETSY_IMAGE_ORCHESTRATOR_ENABLED", raising=False)
    client, db, principal = scenario
    scout, headers = pair(client, db)
    payload = batch("sms-discard-extraction")
    payload["records"]["listings"][0]["fullImageUrl"] = "https://i.etsystatic.com/123/il_fullxfull.art.jpg"
    assert sync(client, scout, headers, payload).status_code == 200
    db.add(EtsySpyListingIdeaLifecycle(tenant_id="boostgame", listing_key="1234567890",
        idea_id=str(uuid4()),idea_code="I123",status="discarded",
        evidence="sms_discarded_list", observed_at=datetime.now(timezone.utc)))
    db.commit()
    paired = client.post("/api/v1/etsy-spy/image-agents", json={"name": "Discard test"}).json()
    path = "/api/v1/etsy-spy/image-agents/" + paired["agent_id"]
    auth = {"Authorization": "Bearer " + paired["token"]}
    response=client.post(path+"/claim",headers=auth)
    assert response.status_code==200,response.text
    assert response.json()["task"] is None
    assert db.query(ProcessingJobModel).filter_by(job_type="etsy_design_extract").count()==0


def test_scout_progress_bound_to_paired_tenant_and_owner(scenario):
    from app.modules.etsy_spy.scout_dispatch import owner
    client, db, principal = scenario
    now = datetime.now(timezone.utc)
    pairs = [pair(client, db), pair(client, db), pair(client, db, tenant="other")]
    for index, (agent, headers) in enumerate(pairs, 1):
        value = batch("scout-station-" + str(index))
        value["records"]["sessions"][0].update(mode="tree", status="running", startedAt=now.isoformat())
        value["records"]["keywords"][0].update(keyword="Blue Tee", depth=0, status="done")
        value["records"]["logs"] = [{
            "eventId": "sample", "at": now.isoformat(), "sessionId": "session-1",
            "category": "scout_progress", "action": "snapshot", "level": "info",
            "message": json.dumps({"observedAt": now.isoformat(), "station": index}),
        }]
        assert sync(client, agent, headers, value).status_code == 200
    for tenant, name in [("boostgame", "Blue Tee"), ("other", "Private Tee")]:
        db.add(EtsySpyParentKeyword(tenant_id=tenant, keyword_key=name.lower(), keyword=name,
                                    source="manual", created_at=datetime(2026,12,18,8,tzinfo=timezone.utc)))
    db.commit()
    base = "/api/v1/etsy-spy"
    for index, (agent, headers) in enumerate(pairs[:2], 1):
        path = f"{base}/agents/{agent.id}/parent-keywords"
        assert client.get(path, headers=pairs[2][1]).status_code == 401
        plan = client.get(path, headers=headers).json()["fleetPlan"]
        assert plan["station"] == index
        assert plan["roots"] == [{"keyword": "Blue Tee", "owner": owner("Blue Tee"), "batch": True}]
    machines = client.get(base + "/scout-progress").json()["machines"]
    assert len(machines) == 2 and all(m["applied"] for m in machines)
    assert all(m["status"] == "running" for m in machines)
    assert [r["status"] for m in machines for r in m["roots"]] == ["done"]
    principal.effective_permissions = frozenset()
    assert client.get(base + "/scout-progress").status_code == 403


def test_later_index_preserves_best_seed_ties_and_theme_only_hits(scenario, monkeypatch):
    from app.modules.etsy_spy import later_queue
    from app.modules.etsy_spy.later_matching import match_title

    client, db, principal = scenario
    agent, headers = pair(client, db)
    tenant = principal.active_tenant_id
    samples = ["Critical thinking shirt", "Overthinking tee", "Goose tee",
               "Reading club shirt", "Geese tee", "Christmas goose",
               "Summer reading club", "Goose party", "Plain tee"]
    data = batch("later-index")
    data["records"]["listings"] = [
        {**product(title=title), "listingKey": str(9000000 + i),
         "url": f"https://www.etsy.com/listing/{9000000 + i}"}
        for i, title in enumerate(samples)
    ]
    assert sync(client, agent, headers, data).status_code == 200
    seeds = [0, 2, 3, 4]
    for i in seeds:
        db.add(EtsySpyLaterSeed(tenant_id=tenant, listing_key=str(9000000 + i),
               title=samples[i], analysis_json={}, created_at=datetime.now(timezone.utc)))
    db.flush()
    seen = []
    prepare = later_queue.prepare_title

    def counted(title):
        seen.append(title)
        return prepare(title)

    monkeypatch.setattr(later_queue, "prepare_title", counted)
    later_queue.refresh_later_matches(db, tenant)
    db.flush()
    assert len(seen) == len(samples)
    for i, title in enumerate(samples):
        if i in seeds:
            continue
        choices = [(j, match_title(samples[j], title)) for j in seeds]
        best = max(((j, m) for j, m in choices if m), key=lambda x: x[1].score, default=None)
        row = db.get(EtsySpyLaterMatch, (tenant, str(9000000 + i)))
        if best is None:
            assert row is None
        else:
            assert (row.seed_listing_key, row.score, row.reason) == (
                str(9000000 + best[0]), best[1].score, best[1].reason)


def test_offline_screen_then_sms_scoped_and_idempotent(scenario, tmp_path, monkeypatch):
    from app.modules.etsy_spy import title_screening as tm
    from sqlalchemy.orm import sessionmaker
    import sqlite3
    c, db, principal = scenario
    agent, headers = pair(c, db)
    other, headers2 = pair(c, db, "other")
    data = batch()
    data["records"]["trademarks"] = []
    listings = data["records"]["listings"]
    titles = [
        "Rudolph T-Shirt",
        "Pine Grove Athletic Tee",
        "Girl Dinner Retro Tee",
        "River Rocks Tee",
        "Comfort Colors Shirt",
        "Love Mom Shirt",
    ]
    for n, title in enumerate(titles):
        if n:
            listings.append(dict(product(title=title), listingKey=str(1234567890+n), tmKey="abcdef"[n]*64))
    listings[-1].pop("tmKey")
    assert sync(c, agent, headers, data).status_code == 200
    assert sync(c, other, headers2, data).status_code == 200
    idx = tmp_path.joinpath("marks_v2.sqlite")
    with sqlite3.connect(idx) as sql:
        sql.executescript(
            "create table marks(phrase,serial,state,code,registered,std_char,draw_cd);"
            "create table meta(asof,total,version,schema_version);"
        )
        sql.execute("insert into meta values(?,?,?,?)", (tm.now().date().isoformat(), 500000, "rev1", "v2"))
        sql.executemany("insert into marks values(?,?,?,?,?,?,?)", [
            ("rudolph", "12345678", "LIVE", "700", 1, 1, "4"),
            ("pine grove", "12345679", "DEAD", "710", 1, 1, "4"),
            ("girl dinner", "98301192", "LIVE", "654", 0, 1, "4"),
            ("river rock", "12345672", "LIVE", "700", 1, 1, "4"),
            ("love", "12345673", "LIVE", "700", 1, 1, "4"),
            ("mom", "12345674", "LIVE", "700", 1, 1, "4"),
        ])
        _, risk, marks = tm.match_index(sql, "Love Rudolph Tee")
        assert risk == "potential_conflict" and marks[0]["markText"] == "rudolph"
        # Single common dictionary words ("love", "mom") must NEVER trigger false-positive LIVE
        _, clean_risk, clean_marks = tm.match_index(sql, "Love Mom Shirt")
        assert clean_risk == "no_match" and clean_marks == []
    monkeypatch.setattr(tm, "INDEX", idx)
    config = dict(enabled=True, agent_id=agent.id, as_of=tm.now().isoformat(), dropped={"1234567893": "R-652"})
    path = tmp_path.joinpath("feed.json")
    monkeypatch.setattr(tm, "FEED", path)
    path.write_text(json.dumps(config))
    path.chmod(0o600)
    assert tm.feed() == config
    factory = sessionmaker(bind=db.get_bind(), expire_on_commit=False)
    assert tm.sweep(factory, config) == 6
    assert tm.sweep(factory, config) == 0
    db.expire_all()
    url = "/api/v1/etsy-spy/listings?pick_state=eligible"
    items = {x["listingKey"]: x for x in c.get(url).json()["items"]}
    assert [items[str(1234567890+i)]["tm"] for i in range(6)] == [
        "LIVE", "DEAD", "review", "no_match", "no_match", "no_match",
    ]
    assert items["1234567893"]["tmSms"]["code"] == "R-652"
    for key, n in {"sms": 1, "attention": 3, "LIVE": 1, "hide_live": 4, "DEAD": 1, "no_match": 3, "review": 1, "pending": 0}.items():
        assert c.get(url + "&tm=" + key).json()["total"] == n
    principal.active_tenant_id = "other"
    assert c.get(url + "&tm=sms").json()["total"] == 0
    assert all(i["tm"] == "pending" and "tmSms" not in i for i in c.get(url).json()["items"])
    agent.active = False
    db.commit()
    assert not tm.sms_flags(db, "boostgame", ["1234567893"])
    assert tm.sweep(factory, config) == 0


def test_screening_data_guardrails(tmp_path, monkeypatch):
    from app.modules.etsy_spy import title_screening as tm
    import sqlite3
    p = tmp_path.joinpath("feed.json")
    monkeypatch.setattr(tm, "FEED", p)
    assert tm.feed() is None
    p.write_text('{"enabled":true}')
    assert tm.feed() is None
    p.write_text("malformed")
    assert tm.feed() is None
    assert "cat" not in tm.terms("Caterpillar Shirt")
    assert "sky bird" in tm.terms("Sky-Bird Tee")
    assert "sky bird" not in tm.terms("Sky, Bird Tee")
    assert not tm.terms("Comfort Colors 1717 shirt")
    assert len(tm.terms(" ".join(["words"+str(i) for i in range(200)]))) <= 180
    monkeypatch.setattr(tm, "INDEX", tmp_path.joinpath("absent.sqlite"))
    with pytest.raises(sqlite3.OperationalError):
        tm.open_index()
    assert not tm.INDEX.exists()
