"""Durable provider submission fence, using only existing business JSON.

Internal CAM execution code, not a worker-facing API. No scheduler or new
storage. Only an independently admitted exclusive CAM dispatcher may call
this module. The claim receivers and provider enrollment remain separate.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select
from app.modules.processing.model import ProcessingJobModel
from app.modules.render_resources import service as res
from .model import CamMuseCommand, CamMuseJob
from .muse2api_adapter import TaskRef, TransportError

JOURNAL = "gatewayProviderSubmissions"
_IMAGE_TYPES = {"cam_muse_image_worker_driven": "CAM_MUSE_IMAGE_WORKER_DRIVEN_V1",
                "cam_muse_image_slot_rerun": "CAM_MUSE_IMAGE_SLOT_RERUN_V1"}
_MAX_ENTRIES = 80
_ROLE = re.compile(r"role-(?:0[1-9]|1[0-3])\Z")
_VIDEO = re.compile(r"(9:16|16:9)/(take-[12]|final)\Z")
_SHA = re.compile(r"[a-f0-9]{64}\Z")
_TASK = re.compile(r"task_[a-f0-9]{16}\Z")


def _require(ok, code):
    if not ok:
        raise res.ResourceConflict(code)


def _epoch_now():
    return int(datetime.now(timezone.utc).timestamp())


def _expiry(value):
    if value is None:
        return 0
    return int(value.replace(tzinfo=value.tzinfo or timezone.utc).timestamp())


@dataclass(frozen=True)
class Work:
    tenant: str
    worker: str
    flow: str
    operation: str
    business_epoch: int
    unit: str

    def validate(self):
        _require(self.flow in ("image", "video")
                 and type(self.business_epoch) is int and self.business_epoch > 0
                 and isinstance(self.unit, str)
                 and (_ROLE.fullmatch(self.unit) if self.flow == "image" else
                      _VIDEO.fullmatch(self.unit)), "gateway_submission_scope_invalid")


def _load(db, work, now, environ, *, active, test_sqlite=False):
    """Lock business parent, paired video job, then the existing account row."""
    work.validate()
    _require(db.in_transaction() and (db.get_bind().dialect.name == "postgresql"
        or (test_sqlite and db.get_bind().dialect.name == "sqlite")),
        "postgresql_locking_required")
    if work.flow == "image":
        row = db.scalar(select(ProcessingJobModel).where(
            ProcessingJobModel.tenant_id == work.tenant,
            ProcessingJobModel.id == work.operation
        ).with_for_update().execution_options(populate_existing=True))
        _require(row is not None and row.job_type in _IMAGE_TYPES,
                 "gateway_submission_job_missing")
        data = row.payload_json
        _require(isinstance(data, dict) and data.get("protocol") == _IMAGE_TYPES[row.job_type]
                 and data.get("epoch") == work.business_epoch,
                 "gateway_submission_owner_changed")
        if active:
            _require(row.claimed_by == work.worker and row.status == "processing"
                     and not row.cancellation_requested and _expiry(row.lease_expires_at) > now,
                     "gateway_submission_owner_changed")
            if row.job_type == "cam_muse_image_slot_rerun":
                _require(data.get("slot") == int(work.unit[-2:]), "gateway_submission_unit_invalid")
            else:
                _require(str(int(work.unit[-2:])) not in data.get("receipts", {}),
                         "gateway_submission_unit_already_saved")
        field = "payload_json"
    else:
        row = db.scalar(select(CamMuseCommand).where(
            CamMuseCommand.tenant_id == work.tenant, CamMuseCommand.command_id == work.operation
        ).with_for_update().execution_options(populate_existing=True))
        _require(row is not None and row.phase == "create_video",
                 "gateway_submission_job_missing")
        data = row.details
        _require(isinstance(data, dict) and data.get("museWorkerOwner") == work.worker
                 and row.attempts == work.business_epoch, "gateway_submission_owner_changed")
        if active:
            job = db.scalar(select(CamMuseJob).where(
                CamMuseJob.tenant_id == work.tenant, CamMuseJob.listing_key == row.listing_key
            ).with_for_update().execution_options(populate_existing=True))
            _require(job is not None and row.status == job.status == "claimed"
                     and _expiry(row.lease_expires_at) > now and _expiry(job.lease_expires_at) > now,
                     "gateway_submission_owner_changed")
            receipts = job.output_receipts or {}
            scope = receipts.get("videoWorkScope") or {}
            ratio = work.unit.split("/")[0]
            _require(receipts.get("museWorkerOwner") == work.worker
                     and receipts.get(res.ACCOUNT_LEASE_KEY) == data.get(res.ACCOUNT_LEASE_KEY)
                     and scope.get("commandId") == work.operation
                     and scope.get("commandClaimAttempt") == work.business_epoch
                     and ratio in scope.get("requiredVideoAspectRatios", ()),
                     "gateway_submission_owner_changed")
            from .router import _verified_video_ratios
            _require(ratio not in _verified_video_ratios(job), "gateway_submission_unit_already_saved")
        field = "details"
    pin = res.BoundAccountLease.from_record(data.get(res.ACCOUNT_LEASE_KEY))
    if active:
        res.check_claim_account(db, work.tenant, work.worker, work.flow,
                                work.operation, pin.to_record(), now, environ=environ,
                                test_sqlite=test_sqlite)
    else:
        # Keep collecting exact-attempt evidence after a timeout, without
        # granting rendering permission or extending the expired lease.
        resource = res._lock(db, work.tenant, pin.resource_id, test_sqlite)
        res._owned(resource, work.flow, work.worker, work.operation, pin.epoch)
    entries = data.get(JOURNAL, {})
    _require(isinstance(entries, dict) and len(entries) <= _MAX_ENTRIES
             and all(isinstance(v, dict) for v in entries.values()),
             "gateway_submission_journal_invalid")
    return row, field, data, pin, dict(entries)


def _key(work):
    return str(work.business_epoch) + ":" + work.unit


def _save(db, row, field, data, entries):
    setattr(row, field, {**data, JOURNAL: entries})
    db.flush()


def _entry(work, pin, entries):
    item = entries.get(_key(work))
    _require(isinstance(item, dict) and item.get("lease") == pin.to_record()
             and item.get("worker") == work.worker and item.get("flow") == work.flow,
             "gateway_submission_intent_missing")
    return dict(item)


def begin(db, work, adapter, payload, now, *, environ, test_sqlite=False):
    """One durable intent per unit/attempt. Commit BEFORE any provider POST."""
    row, field, data, pin, entries = _load(db, work, now, environ, active=True,
                                          test_sqlite=test_sqlite)
    _require(adapter.account_id == pin.account_id, "gateway_submission_account_mismatch")
    _require(_key(work) not in entries, "gateway_submission_already_journaled")
    # Unknown, failed, or downloaded-but-unimported output is never a
    # retry authorization. The old entry remains available for reconciliation.
    _require(all(v.get("state") == "imported" for v in entries.values()),
             "gateway_submission_reconciliation_required")
    _require(len(entries) < _MAX_ENTRIES, "gateway_submission_journal_full")
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"),
                                       ensure_ascii=False).encode()).hexdigest()
    item = {"lease": pin.to_record(), "worker": work.worker, "flow": work.flow,
            "requestSha256": digest, "state": "submitting", "createdAt": now}
    entries[_key(work)] = item
    _save(db, row, field, data, entries)
    return digest


def attach_task(db, work, snapshot, now, *, environ, test_sqlite=False):
    """Persist the exact returned task even if the business lease has expired."""
    row, field, data, pin, entries = _load(db, work, now, environ, active=False,
                                          test_sqlite=test_sqlite)
    item = _entry(work, pin, entries)
    ref = snapshot.ref
    _require(ref.account_id == pin.account_id and ref.flow == work.flow
             and isinstance(ref.task_id, str) and _TASK.fullmatch(ref.task_id),
             "gateway_submission_task_mismatch")
    if item.get("taskId") is not None:
        _require(item["taskId"] == ref.task_id, "gateway_submission_task_mismatch")
        return ref
    _require(item["state"] == "submitting", "gateway_submission_state_invalid")
    _require(not any(key != _key(work) and prior.get("taskId") == ref.task_id
                     and (prior.get("lease") or {}).get("accountId") == pin.account_id
                     for key, prior in entries.items()), "gateway_submission_task_reused")
    entries[_key(work)] = {**item, "taskId": ref.task_id, "state": "accepted",
                            "taskObservedAt": now}
    _save(db, row, field, data, entries)
    return ref


def known_task(db, work, adapter, now, *, environ, test_sqlite=False):
    _, _, _, pin, entries = _load(db, work, now, environ, active=False,
                                  test_sqlite=test_sqlite)
    item = _entry(work, pin, entries)
    _require(adapter.account_id == pin.account_id and isinstance(item.get("taskId"), str)
             and _TASK.fullmatch(item["taskId"]), "gateway_submission_reconciliation_required")
    return TaskRef(pin.account_id, work.flow, item["taskId"])


def observe(db, work, snapshot, now, *, environ, media_sha=None, test_sqlite=False):
    row, field, data, pin, entries = _load(db, work, now, environ, active=False,
                                          test_sqlite=test_sqlite)
    item = _entry(work, pin, entries)
    _require(snapshot.ref == TaskRef(pin.account_id, work.flow, item.get("taskId")),
             "gateway_submission_task_mismatch")
    _require(snapshot.status in ("queued", "running", "succeeded", "failed", "cancelled"),
             "gateway_submission_state_invalid")
    if item["state"] in ("succeeded", "failed", "cancelled", "imported"):
        _require(snapshot.status == ("succeeded" if item["state"] == "imported"
                                      else item["state"]), "gateway_submission_terminal_changed")
    if item["state"] == "running":
        _require(snapshot.status != "queued", "gateway_submission_state_invalid")
    if media_sha is not None:
        _require(snapshot.status == "succeeded" and isinstance(media_sha, str)
                 and _SHA.fullmatch(media_sha) and item.get("mediaSha256", media_sha) == media_sha,
                 "gateway_submission_media_mismatch")
        item["mediaSha256"] = media_sha
    if item["state"] != "imported":
        item["state"] = snapshot.status
    item["observedAt"] = now
    entries[_key(work)] = item
    _save(db, row, field, data, entries)


def confirm_image_import(db, work, now, *, environ, test_sqlite=False):
    """Confirm bytes via existing CAM receipts, not an external 'idle' flag.

    The output SHA must match the fetched provider media exactly. Any
    compositor transformation needs separate verified lineage integration.
    This does NOT release the account lease or mark the pack complete.
    """
    _require(work.flow == "image", "gateway_submission_scope_invalid")
    row, field, data, pin, entries = _load(db, work, now, environ, active=False,
                                          test_sqlite=test_sqlite)
    item = _entry(work, pin, entries)
    _require(item["state"] in ("succeeded", "imported") and
             isinstance(item.get("mediaSha256"), str) and _SHA.fullmatch(item["mediaSha256"]),
             "gateway_submission_media_missing")
    role = int(work.unit[-2:])
    if row.job_type == "cam_muse_image_slot_rerun":
        receipt = data.get("stagedReceipt")
        storage = data.get("stagedStorage")
        _require(isinstance(storage, dict) and isinstance(storage.get("drive_file_id"), str)
                 and bool(storage["drive_file_id"]), "gateway_submission_import_unverified")
    else:
        from app.modules.image_orchestrator import worker_driven
        receipt = worker_driven.receipt_state(db, row)[0].get(str(role))
    _require(isinstance(receipt, dict) and receipt.get("role") == role
             and receipt.get("storageVerified") is True
             and receipt.get("workerId") == work.worker
             and receipt.get("imageSha256") == item["mediaSha256"],
             "gateway_submission_import_unverified")
    entries[_key(work)] = {**item, "state": "imported", "importVerifiedAt": now}
    _save(db, row, field, data, entries)


async def submit_once(sessions, work, adapter, *, environ, clock=_epoch_now,
                      test_sqlite=False, **render):
    """Internal one-shot submission: durable commit, then exactly one POST.

    Crash after the commit (including before POST) leaves a conservative
    submitting hold. A lost response must be reconciled, never resubmitted.
    """
    work.validate()
    payload = (adapter.image_payload(**render) if work.flow == "image"
               else adapter.video_payload(**render))
    with sessions() as db, db.begin():
        begin(db, work, adapter, payload, clock(), environ=environ, test_sqlite=test_sqlite)
    snapshot = await adapter._submit(work.flow, payload)
    with sessions() as db, db.begin():
        attach_task(db, work, snapshot, clock(), environ=environ, test_sqlite=test_sqlite)
        observe(db, work, snapshot, clock(), environ=environ, test_sqlite=test_sqlite)
    return snapshot


async def poll_once(sessions, work, adapter, *, environ, clock=_epoch_now,
                    fetch=False, test_sqlite=False):
    """Read the recorded task only; optional download is not an import."""
    with sessions() as db, db.begin():
        ref = known_task(db, work, adapter, clock(), environ=environ, test_sqlite=test_sqlite)
    snapshot = await adapter.poll(ref)
    with sessions() as db, db.begin():
        observe(db, work, snapshot, clock(), environ=environ, test_sqlite=test_sqlite)
    if not fetch or snapshot.status != "succeeded":
        return snapshot, None
    media = await adapter.fetch_media(snapshot)
    with sessions() as db, db.begin():
        observe(db, work, snapshot, clock(), environ=environ, media_sha=media.sha256,
                test_sqlite=test_sqlite)
    return snapshot, media
