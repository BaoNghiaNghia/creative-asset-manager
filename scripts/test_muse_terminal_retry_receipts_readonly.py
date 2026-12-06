"""No database, renderer, or storage calls: final receipt acknowledgement."""
from datetime import timedelta
from types import SimpleNamespace as NS
from unittest.mock import MagicMock, patch

from fastapi import HTTPException, Response
import pytest

from app.modules.image_orchestrator import worker_driven as wd


def fixture():
    saved = {str(r): {"role": r, "imageSha256": format(r, "064x"),
                      "storageVerified": True} for r in range(1, 14)}
    job = NS(status="processing", attempt_count=wd.MAX_CLAIMS,
              cancellation_requested=False, claimed_by="muse-image-01",
              lease_expires_at=wd.utc() + timedelta(minutes=5),
              completed_at=None, last_error_code=None,
              payload_json={"epoch": wd.MAX_CLAIMS, "leaseHash": wd.digest("fixture"),
                            "intents": {k: {"imageSha256": v["imageSha256"], "busyUntil": 0}
                                        for k, v in saved.items()}, "receipts": saved})
    body = NS(outcome="retry", errorCode="worker_retry", rendererIdle=True,
              outboxResolved=True, providerCooldown=False, retryAfterSeconds=60,
              epoch=wd.MAX_CLAIMS, token=lambda: "fixture")
    who = NS(worker="muse-image-01", tenant="fixture")
    return job, body, who, saved


def run(job, body, who, saved, *, pool=True, verified=None, source_error=None):
    db = MagicMock()
    result = lambda _db, j: {"status": j.status, "completedRoles": sorted(map(int, saved)),
                             "reconciliationRequired": False}
    with patch.multiple(wd, private=MagicMock(), lock_tenant=MagicMock(),
                        get_job=MagicMock(return_value=job),
                        reconcile_deleted_receipts=MagicMock(return_value=saved),
                        receipt_state=MagicMock(return_value=verified if verified is not None else (saved, {}, {})),
                        source=MagicMock(side_effect=source_error),
                        pool_enabled=MagicMock(return_value=pool), view=result):
        response = wd.complete("fixture", body, Response(), who, db)
    return response, db


def test_terminal_full_retry_completes_and_replays_same_lease():
    job, body, who, saved = fixture()
    result, db = run(job, body, who, saved)
    assert result["status"] == "completed" and job.lease_expires_at is None
    assert job.last_error_code is None and job.attempt_count == wd.MAX_CLAIMS
    assert job.payload_json["receipts"] == saved
    assert job.payload_json["retryReceiptCompletion"]["completedRoles"] == list(range(1, 14))
    assert job.payload_json["leaseHash"] == wd.digest("fixture")
    db.commit.assert_called_once()
    assert run(job, body, who, saved)[0]["status"] == "completed"
    body.token = lambda: "wrong"
    with pytest.raises(HTTPException):
        run(job, body, who, saved)


@pytest.mark.parametrize("case", [
    "missing_role", "invalid_hash", "busy_intent", "wrong_sha", "wrong_role",
    "unverified", "deleted_history", "tombstone", "retired", "source_changed",
    "provider_hold", "provider_cooldown", "stale_reservation", "other_error",
    "pool_disabled", "not_final", "changed_receipt",
])
def test_uncertain_retry_preserves_original_outcome(case):
    job, body, who, saved = fixture()
    kwargs = {}
    if case == "missing_role":
        del saved["13"]
        del job.payload_json["intents"]["13"]
    elif case == "invalid_hash":
        saved["13"]["imageSha256"] = "bad"
    elif case == "busy_intent":
        job.payload_json["intents"]["13"]["busyUntil"] = 1
    elif case == "wrong_sha":
        job.payload_json["intents"]["13"]["imageSha256"] = "f" * 64
    elif case == "wrong_role":
        saved["13"]["role"] = 12
    elif case == "unverified":
        saved["13"]["storageVerified"] = False
    elif case == "deleted_history":
        job.payload_json["deletedReceipts"] = {"old": {}}
    elif case == "tombstone":
        kwargs["verified"] = (saved, {}, {("13", "old"): object()})
    elif case == "retired":
        kwargs["verified"] = (saved, {"13": {}}, {})
    elif case == "source_changed":
        kwargs["source_error"] = HTTPException(409, "image_source_changed")
    elif case == "provider_hold":
        job.payload_json["providerHold"] = {"reason": "hold"}
    elif case == "provider_cooldown":
        job.payload_json["providerCooldown"] = True
    elif case == "stale_reservation":
        job.payload_json["poolStaleReservation"] = {"epoch": 1}
    elif case == "other_error":
        body.errorCode = "worker_upload_retry"
    elif case == "pool_disabled":
        kwargs["pool"] = False
    elif case == "not_final":
        job.attempt_count -= 1
    elif case == "changed_receipt":
        kwargs["verified"] = ({**saved, "13": {**saved["13"], "width": 999}}, {}, {})
    result, _ = run(job, body, who, saved, **kwargs)
    assert result["status"] == ("retry" if case == "not_final" else "failed")
    assert "retryReceiptCompletion" not in job.payload_json
    assert job.payload_json["leaseHash"] is None


@pytest.mark.parametrize("field", ["rendererIdle", "outboxResolved", "providerCooldown", "cancellation_requested"])
def test_required_worker_attestation_and_live_ownership(field):
    job, body, who, saved = fixture()
    if field == "cancellation_requested":
        job.cancellation_requested = True
    else:
        setattr(body, field, field == "providerCooldown")
    with pytest.raises(HTTPException):
        run(job, body, who, saved)
    assert job.status == "processing"
    assert "retryReceiptCompletion" not in job.payload_json
