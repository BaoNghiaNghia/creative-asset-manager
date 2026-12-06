"""Database-free route contracts for source-bound watermark HOLD.

Uses the actual router functions, mock sessions and synthetic identities.
CI forbids SQLAlchemy engine connections for the entire test run.
"""
import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from app.modules.etsy_spy import image_agent as api
from app.modules.etsy_spy import router as routes
from app.modules.etsy_spy.source_review import (
    REASON, parse_source_review, prepare_source_review_payload,
)
from test_watermark_source_review_readonly import request_body, original_payload


def fixture_job(held=False):
    body = request_body()
    payload = original_payload()
    if held:
        payload = prepare_source_review_payload(payload, parse_source_review(body)[2], "time-1")
    return NS(id=body["job_id"], tenant_id="tenant-a", entity_id=body["listing_key"],
              entity_type="etsy_listing", job_type=api.EXTRACTION_JOB_TYPE,
              status="completed", claimed_by="etsy-image:agent-a",
              cancellation_requested=False, payload_json=payload)


def report(job, body=None, allowed=True, db=None):
    db = db if db is not None else MagicMock()
    db.scalar.return_value = job
    agent = NS(id="agent-a", tenant_id="tenant-a")
    with patch.object(api, "_authenticate", return_value=agent), \
         patch.object(api, "_bounded_json", new=AsyncMock(return_value=body if body is not None else request_body())), \
         patch.object(api, "extraction_job_allowed", return_value=allowed):
        return asyncio.run(api.report_extraction_source_review(
            agent.id, NS(), "synthetic", db))


def test_authenticated_receipt_tenant_scope_and_idempotent_replay():
    job = fixture_job()
    db = MagicMock()
    original = job.payload_json["result"]
    first = report(job, db=db)
    assert first["ok"] is True and first["reason"] == REASON
    assert job.payload_json["result"] is original
    query = db.scalar.call_args.args[0]
    compiled = query.compile()
    sql = str(compiled)
    for field in ("tenant_id", "job_type", "entity_type", "entity_id"):
        assert "processing_jobs." + field + " =" in sql
    for value in ("tenant-a", api.EXTRACTION_JOB_TYPE, "etsy_listing", request_body()["listing_key"]):
        assert value in compiled.params.values()
    assert query._for_update_arg is not None
    db.commit.assert_called_once()
    snapshot = job.payload_json
    second = report(job, db=db)
    assert second == first and job.payload_json is snapshot
    db.commit.assert_called_once()


@pytest.mark.parametrize("field,bad", [
    ("status", "processing"),
    ("claimed_by", "etsy-image:other"),
    ("cancellation_requested", True),
])
def test_reject_non_owned_or_non_terminal_job(field, bad):
    job, db = fixture_job(), MagicMock()
    setattr(job, field, bad)
    with pytest.raises(HTTPException) as exc:
        report(job, db=db)
    assert exc.value.status_code == 409
    assert "source_review" not in job.payload_json
    db.commit.assert_not_called()


def test_reject_removed_listing_scope():
    job, db = fixture_job(), MagicMock()
    with pytest.raises(HTTPException) as exc:
        report(job, allowed=False, db=db)
    assert exc.value.status_code == 409
    db.commit.assert_not_called()


def test_not_found_does_not_write():
    db = MagicMock()
    with pytest.raises(HTTPException) as exc:
        report(None, db=db)
    assert exc.value.status_code == 404
    db.commit.assert_not_called()


def test_invalid_receipt_fails_before_lookup():
    db = MagicMock()
    with pytest.raises(HTTPException) as exc:
        report(fixture_job(), body={**request_body(), "job_id": "-" * 36}, db=db)
    assert exc.value.status_code == 422
    db.scalar.assert_not_called()
    db.commit.assert_not_called()


def test_source_hash_mismatch_does_not_mutate_receipt():
    job, db = fixture_job(), MagicMock()
    with pytest.raises(HTTPException) as exc:
        report(job, body={**request_body(), "source_sha256": "f" * 64}, db=db)
    assert exc.value.status_code == 409
    assert "source_review" not in job.payload_json
    db.commit.assert_not_called()


def test_conflicting_replay_does_not_mutate_hold():
    job, db = fixture_job(held=True), MagicMock()
    previous = job.payload_json
    with pytest.raises(HTTPException) as exc:
        report(job, body={**request_body(), "prompt_sha256": "e" * 64}, db=db)
    assert exc.value.status_code == 409
    assert job.payload_json is previous
    db.commit.assert_not_called()


def test_unauthenticated_report_rejected_before_body_or_database():
    db = MagicMock()
    with patch.object(api, "_authenticate", side_effect=HTTPException(401, "denied")), \
         patch.object(api, "_bounded_json", new=AsyncMock()) as body:
        with pytest.raises(HTTPException) as exc:
            asyncio.run(api.report_extraction_source_review("agent-a", NS(), None, db))
    assert exc.value.status_code == 401
    body.assert_not_awaited()
    db.scalar.assert_not_called()
    db.commit.assert_not_called()


@pytest.mark.parametrize("handler", [api.submit_review_candidate, api.upload_design_mapping])
def test_hold_blocks_new_png_before_decode_or_storage(handler):
    db = MagicMock()
    job = fixture_job(held=True)
    db.scalar.return_value = job
    agent = NS(id="agent-a", tenant_id="tenant-a")
    with patch.object(api, "_authenticate", return_value=agent), \
         patch.object(api, "_bounded_json", new=AsyncMock(return_value=request_body())), \
         patch.object(api, "_enabled"), \
         patch.object(api, "extraction_job_allowed", return_value=True), \
         patch.object(api, "_verify_png", side_effect=AssertionError("must not decode")), \
         patch.object(api, "_storage_path", side_effect=AssertionError("must not access storage")):
        with pytest.raises(HTTPException) as exc:
            asyncio.run(handler(agent.id, NS(), "synthetic", db))
    assert exc.value.status_code == 409 and "authorized replacement" in exc.value.detail
    db.commit.assert_not_called()


def test_held_saved_design_retry_is_locked_and_blocked():
    job, db = fixture_job(held=True), MagicMock()
    db.scalar.side_effect = [NS(), job]
    principal = NS(active_tenant_id="tenant-a")
    request = NS(json=AsyncMock(return_value={
        "job_id": job.id, "asset_id": "candidate", "output_sha256": "a" * 64,
    }))
    with patch.object(routes, "extraction_enabled", return_value=True), \
         patch.object(routes, "lock_extraction_queue"), \
         patch.object(api, "orchestrator_enabled", return_value=False), \
         patch.object(api, "storage_capacity", return_value={"ready": True}), \
         patch.object(routes, "project_design_assets", side_effect=AssertionError("must not select artifact")), \
         patch.object(routes, "create_extraction_retry", side_effect=AssertionError("must not enqueue")):
        with pytest.raises(HTTPException) as exc:
            asyncio.run(routes.retry_picked_design_extraction(job.entity_id, request, principal, db))
    assert exc.value.status_code == 409 and "authorized replacement" in exc.value.detail
    assert db.scalar.call_args.args[0]._for_update_arg is not None
    db.commit.assert_not_called()
