"""Real Picked rows and simulated provider calls. Never connects to Jenca."""
from datetime import timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.modules.muse_bridge import jenca_pack as gate
from app.operations import jenca_batch as batch
from tests import test_muse_claim_atomic as fx

f = gate.fleet


def seed(engine):
    for model in (f.Picked, f.Image):
        model.__table__.create(engine, checkfirst=True)
    with Session(engine) as db:
        db.add(f.Picked(tenant_id=fx.TENANT, listing_key=fx.LID, picked_at=fx.NOW))
        plan = dict(pack="active", state="complete", design=fx.SHA, placement="front",
                    source="e"*64, picked_at=fx.NOW.isoformat(), qa={}, saved={})
        for n in range(1, 11):
            sha = {1: "d"*64, 4: "c"*64}.get(n, f"{n:064x}")
            plan["saved"][str(n)] = [None, None, f"worker-{n}", sha]
            plan["qa"][str(n)] = sha
            db.add(f.Image(tenant_id=fx.TENANT, listing_key=fx.LID, pack_id="active", slot=n,
                           garment_code="C1717", placement="front", design_sha256=fx.SHA,
                           source_sha256=plan["source"], source_job_id=f"worker-{n}",
                           output_sha256=sha, thumbnail_sha256="b"*64, drive_folder_id="p",
                           drive_thumbnail_folder_id="t", drive_file_id=f"original-{n}",
                           drive_thumbnail_id=f"thumb-{n}"))
        f.record(db, fx.TENANT, f.PLAN, fx.LID, plan)
        db.commit()


@pytest.fixture
def operator():
    from tests.test_jenca_portrait import OperatorTests
    case = OperatorTests()
    try:
        case.setUp()
        yield case
    finally:
        case.doCleanups()


def photo(db, n):
    return db.get(f.Image, (fx.TENANT, fx.LID, "active", n))


def ready(db):
    return gate.complete(db, fx.TENANT, fx.LID, fx.SHA)


@pytest.mark.parametrize("count", [0, 1, 2, 5, 7, 9, 10])
def test_only_complete_set_can_start(operator, count):
    db = operator.db
    for slot in (1, 4, 2, 5, 6, 7, 8, 9, 10, 3)[count:]:
        db.delete(photo(db, slot))
    db.commit()
    job = db.get(batch.Job, (fx.TENANT, fx.LID))
    assert ready(db) == (count == 10)
    assert batch.eligible(db, fx.TENANT, job) == (count == 10)
    if count == 10:
        operator.send()
        operator.client.create.assert_called_once()
    else:
        with pytest.raises(HTTPException):
            operator.send()
        operator.client.prepare.assert_not_called()
        operator.client.create.assert_not_called()


@pytest.mark.parametrize("change", ["archived", "repicked", "review", "other_design", "duplicate",
                                      "stale_qa", "missing_receipt", "mixed", "thumbnail", "other_tenant"])
def test_incomplete_or_stale_generation(operator, change):
    db = operator.db
    assert ready(db)
    row = f.tracked(db, fx.TENANT, fx.LID)
    data = row.payload_json
    last = photo(db, 10)
    if change == "archived":
        f.record(db, fx.TENANT, f.HISTORY, "active", {"listing": fx.LID})
    elif change == "repicked":
        db.get(f.Picked, (fx.TENANT, fx.LID)).picked_at += timedelta(days=1)
    elif change == "review":
        row.payload_json = dict(data, state="review")
    elif change == "other_design":
        last.design_sha256 = "9"*64
    elif change == "duplicate":
        last.drive_file_id = photo(db, 1).drive_file_id
    elif change == "stale_qa":
        row.payload_json = dict(data, qa={**data["qa"], "10": "9"*64})
    elif change == "missing_receipt":
        row.payload_json = dict(data, saved={})
    elif change == "mixed":
        last.pack_id = "old"
    elif change == "thumbnail":
        last.drive_file_id = last.drive_thumbnail_id
    else:
        last.tenant_id = "other"
    db.commit()
    assert not ready(db)


def test_slot_lost_during_quote_cannot_be_charged(operator):
    def lose_slot(*args):
        operator.db.delete(photo(operator.db, 3))
        operator.db.commit()
        return {}, 480
    operator.client.prepare.side_effect = lose_slot
    with pytest.raises(HTTPException):
        operator.send()
    operator.client.prepare.assert_called_once()
    operator.client.create.assert_not_called()
    assert not batch.item(operator.db.get(batch.Job, (fx.TENANT, fx.LID)))


def test_completion_releases_held_listing_and_collection_is_not_gated(operator):
    db = operator.db
    third = photo(db, 3)
    third.pack_id = "pending"
    db.commit()
    assert not ready(db)
    third.pack_id = "active"
    db.commit()
    assert ready(db)
    operator.send()
    db.delete(photo(db, 3))
    db.commit()
    assert not ready(db)
    assert batch.op.collect(db, operator.auth, operator.a)
    operator.client.create.assert_called_once()
