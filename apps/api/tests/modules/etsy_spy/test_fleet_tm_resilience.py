"""Fleet admission and trademark discovery regressions. No live provider calls."""
import asyncio
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import OperationalError
from starlette.requests import Request

from app.modules.etsy_spy import design_tm_screening as tm
from app.modules.etsy_spy import image_agent, picked_fleet as pf


def test_tm_filter_visible_in_generic_postgres_plan():
    query = str(tm._recent_extractions().compile(
        dialect=postgresql.dialect(), compile_kwargs={"render_postcompile": True}
    ))
    assert "job_type = 'etsy_design_extract'" in query
    assert "status = 'completed'" in query
    assert "cancellation_requested IS false" in query
    assert "processing_jobs.id DESC" in query


@pytest.mark.parametrize("stage", ["design", "mockup"])
def test_tm_timeout_keeps_other_batch_without_retry(monkeypatch, caplog, stage):
    calls = []

    def discover(name):
        def read(factory, limit):
            calls.append(name)
            if name == stage:
                raise OperationalError("private-sql", {}, SimpleNamespace(sqlstate="57014"))
            return [("tenant", name)]
        return read

    for name in ("design", "mockup"):
        monkeypatch.setattr(tm, f"_discover_next_{name}_batch", discover(name))
    batches = asyncio.run(tm._discover_batches(None))
    assert batches == [[] if name == stage else [("tenant", name)] for name in ("design", "mockup")]
    assert sorted(calls) == ["design", "mockup"]
    assert "57014" in caplog.text and "private-sql" not in caplog.text


def test_tm_cancellation_propagates(monkeypatch):
    def cancel(*args):
        raise asyncio.CancelledError()

    monkeypatch.setattr(tm, "_discover_next_design_batch", cancel)
    monkeypatch.setattr(tm, "_discover_next_mockup_batch", lambda *args: [])
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(tm._discover_batches(None))


def test_picked_aborted_body_never_executes(monkeypatch):
    async def disconnected():
        return {"type": "http.disconnect"}

    monkeypatch.setattr(image_agent, "_authenticate", lambda *args: object())
    monkeypatch.setattr(image_agent, "_enabled", lambda: None)
    monkeypatch.setattr(image_agent, "orchestrator_enabled", lambda: True)
    monkeypatch.setattr(image_agent, "_gemini_web_agent", lambda _: False)
    monkeypatch.setattr(image_agent, "_picked_transaction", lambda *args: pytest.fail("dispatch"))
    request = Request({"type": "http", "headers": []}, receive=disconnected)
    response = asyncio.run(image_agent.picked_fleet_command("agent", request, "auth", None))
    assert response.status_code == 499


def test_bulk_gallery_excludes_exact_retired_pairs_only():
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import Session

    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE processing_jobs (id TEXT, tenant_id TEXT, job_type TEXT, "
                             "entity_type TEXT, cancellation_requested BOOLEAN, entity_id TEXT, payload_json JSON)")
        conn.exec_driver_sql("CREATE TABLE etsy_spy_listing_images (listing_key TEXT, pack_id TEXT, "
                             "slot INTEGER, garment_code TEXT, output_sha256 TEXT, tenant_id TEXT)")
        conn.exec_driver_sql("INSERT INTO processing_jobs VALUES (?, ?, ?, ?, ?, ?, ?)", [
            ("1", "a", pf.KIND, pf.HISTORY, False, "old", '{"listing":"1"}'),
            ("2", "b", pf.KIND, pf.HISTORY, False, "old", '{"listing":"2"}'),
            ("3", "a", pf.KIND, pf.HISTORY, True, "new", '{"listing":"1"}'),
        ])
        conn.exec_driver_sql("INSERT INTO etsy_spy_listing_images VALUES (?, ?, 1, 'C1717', 'sha', ?)",
                             [("1", "old", "a"), ("2", "old", "a"), ("1", "new", "a"),
                              ("1", "other", "b")])
    with Session(engine) as db:
        active = pf._gallery(db, "a", {"1", "2"}, slots_only=True)
        assert {k: [i.pack_id for i in v] for k, v in active.items()} == {"1": ["new"], "2": ["old"]}
    stmt = select(pf.Image.listing_key).where(pf._active_gallery_image("a"))
    assert "AS MATERIALIZED" in str(stmt.compile(dialect=postgresql.dialect()))


def test_tm_filters_inaccessible_and_obsolete_jobs_before_limit(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from app.core.database import Base

    job = tm.ProcessingJobModel
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine, tables=[
        job.__table__, tm.EtsySpyPicked.__table__, tm.EtsySpyTrademark.__table__,
    ])
    factory = sessionmaker(engine)
    now = datetime.now(timezone.utc)
    with factory() as db:
        db.add(tm.EtsySpyPicked(tenant_id="a", listing_key="800"))
        # A denied head page and an older job outside the screener's four
        # attempts must never mask the next accessible, uncached Picked job.
        for i, key in enumerate([str(k) for k in range(10)] + ["700", "300", "800"]):
            db.add(job(id=str(i), tenant_id="a", entity_type="etsy_listing", entity_id=key,
                       job_type=tm.EXTRACTION_JOB_TYPE, idempotency_key="old-" + key,
                       status="completed", created_at=now - timedelta(days=1),
                       updated_at=now - timedelta(seconds=i), payload_json={"scan": True}))
        for i in range(4):
            db.add(job(id="new-" + str(i), tenant_id="a", entity_type="etsy_listing", entity_id="700",
                       job_type=tm.EXTRACTION_JOB_TYPE, idempotency_key="new-" + str(i),
                       status="processing", created_at=now, payload_json={}))
        db.add(job(id="b", tenant_id="b", entity_type="etsy_listing", entity_id="800",
                   job_type=tm.EXTRACTION_JOB_TYPE, idempotency_key="other",
                   status="completed", updated_at=now, payload_json={"scan": True}))
        db.commit()

    monkeypatch.setattr(tm, "_select_scannable_assets", lambda j: [{"output_sha256": "a" * 64}])
    calls = []
    def access(tenant, *, db, listing_keys):
        calls.append(tenant)
        return job.entity_id.in_(["300", "700", "800"] if tenant == "a" else [])
    monkeypatch.setattr(tm, "extraction_access_condition", access)
    assert tm._discover_next_design_batch(factory, 2) == [("a", "800"), ("a", "300")]
    assert sorted(calls) == ["a", "b"]


def test_amazon_mockup_discovery_and_fetch_use_the_same_verified_columns(monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from app.core.database import Base
    from app.modules.amazon_spy import eligibility
    from app.modules.amazon_spy.model import AmazonSpyListing
    from app.modules.amazon_spy.redesign_bridge import asin_to_redesign_key

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine, tables=[
        AmazonSpyListing.__table__, tm.EtsySpyListing.__table__, tm.EtsySpyTrademark.__table__,
    ])
    factory = sessionmaker(engine)
    full = "https://m.media-amazon.com/images/I/71ACDEF123L.jpg"
    thumb = "https://m.media-amazon.com/images/I/61ACDEF123L.jpg"
    invalid = "https://example.test/unsafe.jpg"
    asin = "B0DRPEP123"
    key = asin_to_redesign_key(asin)
    monkeypatch.setattr(eligibility, "is_amazon_row_eligible", lambda row: True)
    with factory() as db:
        for tenant, url in (("full", full), ("thumb", invalid), ("blocked", invalid)):
            db.add(AmazonSpyListing(
                tenant_id=tenant, listing_key=asin, agent_id="agent", source_session_id="session",
                keyword="shirt", title="Sample", full_image_url=url,
                thumbnail_url=thumb if tenant != "blocked" else invalid,
            ))
        db.commit()
        assert set(tm._discover_next_mockup_batch(factory)) == {("full", key), ("thumb", key)}
        assert tm._resolve_listing_title_and_mockup_url(db, "full", key) == ("Sample", full)
        assert tm._resolve_listing_title_and_mockup_url(db, "thumb", key) == ("Sample", thumb)
        assert tm._resolve_listing_title_and_mockup_url(db, "blocked", key) is None


def test_picked_conflict_keeps_rollback_and_private_details(monkeypatch, caplog):
    import logging
    from fastapi import HTTPException

    steps = []
    db = SimpleNamespace(
        get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name="sqlite")),
        rollback=lambda: steps.append("rollback"),
    )
    def conflict(*args):
        raise HTTPException(409, "private listing 1234")
    monkeypatch.setattr(pf, "command", conflict)
    with caplog.at_level(logging.INFO, logger="uvicorn.error"), pytest.raises(HTTPException) as caught:
        image_agent._picked_transaction(db, None, pf.Command(op="claim"))
    assert caught.value.status_code == 409 and steps == ["rollback"]
    assert "op=claim reason=conflict" in caplog.text and "1234" not in caplog.text


def test_preview_rejection_codes_keep_private_data_and_validation_intact(caplog):
    import base64
    import hashlib
    import io
    import logging
    from fastapi import HTTPException
    from PIL import Image
    from app.modules.etsy_spy import internal_review

    buf = io.BytesIO()
    Image.new("RGB", (512, 384), "blue").save(buf, "PNG")
    encoded = base64.b64encode(buf.getvalue()).decode()
    digest = hashlib.sha256(buf.getvalue()).hexdigest()
    for expected, reason in [("0" * 64, "sha_mismatch"), (digest, "non_square")]:
        caplog.clear()
        item = {"kind": "picked_preview", "output_sha256": expected}
        with caplog.at_level(logging.INFO, logger="uvicorn.error"), pytest.raises(HTTPException) as caught:
            internal_review._decode(encoded, item)
        assert caught.value.status_code == 422
        assert "image=" + reason in caplog.text
        assert digest not in caplog.text and encoded[:32] not in caplog.text
        assert "width" not in item
