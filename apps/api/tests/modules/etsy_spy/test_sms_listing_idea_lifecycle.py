"""Snapshot lifecycle contract; no external service or production database."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.database import Base
from app.modules.etsy_spy.model import EtsySpyPicked, EtsySpyListing, EtsySpyListingIdeaLifecycle
from app.modules.etsy_spy.sms_listing_idea_lifecycle import ingest, export_links, project
from app.modules.etsy_spy.listing_sms_sync import RECEIPT_KEY, SHOP

KEY = "4595915792"
IDEA = "609e5489-92cb-4c18-d7ab-08df4e80b1a3"
OTHER = "33a73672-bc87-417c-d7be-08df4e80b1a3"


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine, tables=[x.__table__ for x in
        (EtsySpyPicked, EtsySpyListing, EtsySpyListingIdeaLifecycle)])
    with Session(engine) as session:
        session.add(EtsySpyPicked(tenant_id="boostgame", listing_key=KEY,
            listing_idea_draft={RECEIPT_KEY: {"etsy_id": KEY, "idea_id": IDEA, "idea_code": "I1871"}}))
        session.commit()
        yield session
    engine.dispose()


def snapshot(status="open", at=None, idea=IDEA, **overrides):
    evidence = {"open": "sms_open_list", "discarded": "sms_discarded_list",
                "deleted": "sms_explicit_delete_event", "unverified": "sms_direct_not_found"}
    row = {"idea_id": idea, "idea_code": "I1871", "status": status,
           "workflow": "idea" if status == "open" else None, "evidence": evidence[status]}
    row.update(overrides)
    return {"shop": SHOP, "observed_at": (at or datetime.now(timezone.utc)).isoformat(), "ideas": [row]}


def test_receipt_backfill_and_state_order(db):
    now = datetime.now(timezone.utc)
    assert project(db, "boostgame", [KEY])[KEY][0]["status"] == "reported"
    assert ingest(db, "boostgame", snapshot(at=now - timedelta(minutes=5)))["matched"] == 1
    db.commit()
    assert project(db, "boostgame", [KEY])[KEY][0]["status"] == "open"
    assert ingest(db, "boostgame", snapshot("discarded", at=now))["changed"] == 1
    db.commit()
    assert ingest(db, "boostgame", snapshot(at=now - timedelta(minutes=1)))["changed"] == 0
    assert project(db, "boostgame", [KEY])[KEY][0]["status"] == "discarded"
    assert project(db, "other-tenant", [KEY]) == {}
    assert len(export_links(db, "boostgame")["items"]) == 1
    assert ingest(db, "other-tenant", snapshot())["matched"] == 0


def test_unresolved_and_explicit_delete_only(db):
    assert ingest(db, "boostgame", snapshot(idea=OTHER))["unresolved_idea_ids"] == [OTHER]
    assert ingest(db, "boostgame", snapshot("unverified", at=datetime.now(timezone.utc)-timedelta(seconds=1)))["matched"] == 1
    db.commit()
    assert project(db, "boostgame", [KEY])[KEY][0]["status"] == "unverified"
    with pytest.raises(ValueError):
        ingest(db, "boostgame", snapshot("deleted", evidence="sms_direct_not_found"))
    assert ingest(db, "boostgame", snapshot("deleted"))["matched"] == 1
    db.commit()
    assert project(db, "boostgame", [KEY])[KEY][0]["status"] == "deleted"


def test_reject_source_and_identity_conflicts(db):
    with pytest.raises(ValueError):
        ingest(db, "boostgame", snapshot(etsy_id=KEY, source_ref="https://example.com/listing/" + KEY))
    with pytest.raises(ValueError):
        ingest(db, "boostgame", snapshot(idea_code="I42"))
    with pytest.raises(ValueError):
        ingest(db, "boostgame", snapshot(at=datetime.now(timezone.utc) + timedelta(days=1)))

def test_verified_discard_render_guard_reopen_and_tenant_scope(db):
    from app.modules.etsy_spy.sms_listing_idea_lifecycle import render_allowed, render_blocked
    from sqlalchemy import select
    now = datetime.now(timezone.utc)
    assert not render_blocked(db, "boostgame", KEY)
    assert ingest(db, "boostgame", snapshot("discarded", at=now))["changed"] == 1
    db.commit()
    assert render_blocked(db, "boostgame", KEY)
    assert not render_blocked(db, "other-tenant", KEY)
    assert not render_blocked(db, "boostgame", "1234567890")
    assert not list(db.scalars(select(EtsySpyPicked.listing_key).where(
        EtsySpyPicked.tenant_id == "boostgame",
        render_allowed("boostgame", EtsySpyPicked.listing_key))))
    assert ingest(db, "boostgame", snapshot("open", at=now-timedelta(minutes=1)))["changed"] == 0
    assert render_blocked(db, "boostgame", KEY)
    assert ingest(db, "boostgame", snapshot("open", at=now+timedelta(seconds=1)))["changed"] == 1
    db.commit()
    assert not render_blocked(db, "boostgame", KEY)
