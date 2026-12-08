"""Durable provider submission fence, using only existing business JSON.

Internal CAM execution code, not a worker-facing API. No scheduler or new
storage. Only an independently admitted exclusive CAM dispatcher may call
this module. The claim receivers and provider enrollment remain separate.
"""
from __future__ import annotations

import hashlib
import json
import re
import asyncio
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlalchemy import select
from app.modules.processing.model import ProcessingJobModel
from app.modules.render_resources import service as res
from .model import CamMuseCommand, CamMuseJob
from .muse2api_adapter import Media, TaskRef, TaskSnapshot, TransportError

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
        job = db.scalar(select(CamMuseJob).where(
            CamMuseJob.tenant_id == work.tenant, CamMuseJob.listing_key == row.listing_key
        ).with_for_update().execution_options(populate_existing=True))
        _require(job is not None, "gateway_submission_job_missing")
        if active:
            _require(row.status == job.status == "claimed"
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
            from .router import _verified_video_ratios, _story_lite_pin, _pinned_story_v33
            if work.unit.endswith("/final"):
                _require(_story_lite_pin(_pinned_story_v33(job))
                         and not receipts.get("story_action_v1"),
                         "gateway_video_direct_final_required")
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
        # Readback is still an external account operation. A new physical
        # identity on the same slot/port must never see the old task ID.
        binding = res._claim_binding(environ, work.tenant, work.worker, work.flow)
        _require(binding is not None and
                 (binding.account_id,binding.resource_id,binding.binding_sha256) ==
                 (pin.account_id,pin.resource_id,pin.binding_sha256),
                 "gateway_account_binding_changed")
        resource = res._lock(db, work.tenant, pin.resource_id, test_sqlite)
        _require(resource.integration_verified and resource.shared_with_video,
                 "resource_integration_unverified")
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


def _provider_gate(db, work, pin, now, environ, *, fresh=False):
    """Check account-scoped provider traffic, not business ACK/heartbeat.

    General rate limits defer all network traffic. A video-only budget
    defers new video rendering, but never image or known-task readback.
    Missing/corrupt persistent cooldown state fails closed.
    """
    from .worker_accounts import WorkerAccountConfigError
    from .worker_failover import cooldown_status
    binding=res._claim_binding(environ,work.tenant,work.worker,work.flow)
    _require(binding is not None and
             (binding.account_id,binding.resource_id,binding.binding_sha256) ==
             (pin.account_id,pin.resource_id,pin.binding_sha256),
             "gateway_account_binding_changed")
    reason=res._paired_cooldown_reason(db,work.tenant,binding,work.flow,now,environ)
    if reason:
        raise res.ResourceConflict(reason)
    if fresh and work.flow=="video":
        try:
            status=cooldown_status(environ,binding.video_worker_id,
                now=datetime.fromtimestamp(now,timezone.utc),read_only=True)
        except WorkerAccountConfigError:
            raise res.ResourceConflict("gateway_account_cooldown_unavailable") from None
        _require(not status["cooldownActive"],"gateway_account_cooldown")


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
    _provider_gate(db,work,pin,now,environ,fresh=True)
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


def direct_import_work(db, work, sha, now, *, environ, test_sqlite=False):
    """Require exact fetched bytes for an existing direct-output journal entry.

    No new journal is created by a receipt receiver. The caller has already
    authenticated and locked the existing business operation. An observed
    provider task is not a storage receipt. Keep unknown or transformed
    journaled output held until its distinct trusted lineage is supported.
    """
    _, _, _, pin, entries = _load(db, work, now, environ, active=False,
                                  test_sqlite=test_sqlite)
    if _key(work) not in entries:
        return None
    item = _entry(work, pin, entries)
    _require(item.get("state") in ("succeeded", "imported")
             and isinstance(item.get("taskId"), str) and _TASK.fullmatch(item["taskId"])
             and isinstance(sha, str) and _SHA.fullmatch(sha)
             and item.get("mediaSha256") == sha,
             "gateway_submission_import_lineage_unverified")
    return work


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
    if item.get("state") != "imported":
        entries[_key(work)] = {**item, "state": "imported", "importVerifiedAt": now}
        _save(db, row, field, data, entries)


def _native_video_receipts(db, work, row, data, pin):
    """Only direct native-video output; never infer two-take lineage."""
    from . import router as muse
    job = db.scalar(select(CamMuseJob).where(
        CamMuseJob.tenant_id == work.tenant, CamMuseJob.listing_key == row.listing_key
    ).with_for_update().execution_options(populate_existing=True))
    _require(job is not None and job.artwork_sha256 == row.artwork_sha256
             and isinstance(job.output_receipts, dict), "gateway_video_scope_changed")
    receipts = job.output_receipts
    scope = receipts.get("videoWorkScope") or {}
    required = muse._pinned_work_aspects(data)
    _require(muse._story_lite_pin(muse._pinned_story_v33(job))
             and not receipts.get("story_action_v1")
             and receipts.get("museWorkerOwner") == work.worker
             and receipts.get(res.ACCOUNT_LEASE_KEY) == pin.to_record()
             and scope.get("commandId") == work.operation
             and scope.get("commandClaimAttempt") == work.business_epoch
             and scope.get("requiredVideoAspectRatios") == required,
             "gateway_video_scope_changed")
    return job, receipts, required, muse._verified_video_ratios(job)


def _native_video_receipt(receipts, verified, ratio, item):
    from .story_lite import LITE_OUTPUT, LITE_SOURCE, LITE_POLICY
    upload = (receipts.get("drive_uploads") or {}).get(ratio)
    _require(ratio in verified and isinstance(upload, dict)
             and upload.get("aspectRatio") == ratio
             and upload.get("contentType") == "video/mp4"
             and upload.get("nativeBytesPreserved") is True
             and upload.get("mediaProcessing") == "none"
             and upload.get("storyOutputContract") == LITE_OUTPUT
             and upload.get("storySourceContract") == LITE_SOURCE
             and upload.get("creativePolicy") == LITE_POLICY
             and bool(upload.get("drive_file_id")) and bool(upload.get("drive_folder_id"))
             and isinstance(item.get("mediaSha256"), str)
             and _SHA.fullmatch(item["mediaSha256"])
             and upload.get("sha256") == item["mediaSha256"],
             "gateway_video_import_unverified")
    return upload


def guard_native_video_upload(db, work, sha, now, *, environ, listing_id,
                              artwork_sha, lease_hash, expected_pin, test_sqlite=False):
    """Lock parent -> child -> resource and recheck exact native import scope.

    Do not keep these locks across Drive or provider calls. The receiver
    repeats this check before saving its business receipt. Strict story,
    transformed output and absent direct journals are not inferred as
    provider lineage.
    """
    row, _, data, pin, _ = _load(db, work, now, environ, active=False,
                                  test_sqlite=test_sqlite)
    job, receipts, required, _ = _native_video_receipts(db, work, row, data, pin)
    _require(row.status == "claimed" and job.status == "claimed"
             and _expiry(row.lease_expires_at) > now
             and _expiry(job.lease_expires_at) > now
             and row.listing_key == listing_id and job.artwork_sha256 == artwork_sha
             and job.lease_hash == lease_hash and pin.to_record() == expected_pin
             and work.unit.split("/")[0] in required,
             "gateway_video_scope_changed")
    return direct_import_work(db, work, sha, now, environ=environ,
                              test_sqlite=test_sqlite)


def confirm_native_video_import(db, work, now, *, environ, test_sqlite=False):
    """Match the exact fetched final MP4 to the existing verified Drive receipt.

    This does not create receipts, mark visual QA passed, alter duration or
    authorize the strict two-take contract. The original upload path must
    already have accepted the actual media under its pinned contract.
    """
    _require(work.flow == "video" and work.unit.endswith("/final"),
             "gateway_video_direct_final_required")
    row, field, data, pin, entries = _load(db, work, now, environ, active=False,
                                          test_sqlite=test_sqlite)
    item = _entry(work, pin, entries)
    _require(item.get("state") in ("succeeded", "imported"),
             "gateway_submission_media_missing")
    _, receipts, required, verified = _native_video_receipts(db, work, row, data, pin)
    ratio = work.unit.split("/")[0]
    _require(ratio in required, "gateway_video_scope_changed")
    _native_video_receipt(receipts, verified, ratio, item)
    if item.get("state") != "imported":
        entries[_key(work)] = {**item, "state": "imported", "importVerifiedAt": now}
        _save(db, row, field, data, entries)


async def _provider_call(sessions, work, adapter, call, *, environ, clock, test_sqlite,
                         fresh=False):
    """Record observed account throttling, never infer a rejected submission.

    The existing shared cooldown state remains authoritative. Recheck the
    exact current owner and physical binding before persisting the 429.
    Do not reset the journal or release a resource on any transport error.
    Network awaits occur outside the CAM transaction; no coroutine is
    constructed until the gate has passed.
    """
    now=clock()
    with sessions() as db, db.begin():
        _, _, _, pin, _ = _load(db,work,now,environ,active=fresh,
                              test_sqlite=test_sqlite)
        _require(pin.account_id==adapter.account_id,"gateway_submission_account_mismatch")
        _provider_gate(db,work,pin,now,environ,fresh=fresh)
    try:
        return await call()
    except TransportError as exc:
        if exc.status_code == 429:
            from .worker_accounts import WorkerAccountConfigError
            from .worker_failover import report_provider_cooldown
            now=clock()
            with sessions() as db, db.begin():
                _, _, _, pin, _ = _load(db, work, now, environ, active=False,
                                          test_sqlite=test_sqlite)
                _require(pin.account_id == adapter.account_id,
                         "gateway_submission_account_mismatch")
                binding=res._claim_binding(environ,work.tenant,work.worker,work.flow)
                _require(binding is not None and binding.binding_sha256==pin.binding_sha256,
                         "gateway_account_binding_changed")
                try:
                    report_provider_cooldown(environ,binding.video_worker_id,
                        provider_status=429,reason="provider_rate_limit",
                        retry_after_seconds=exc.retry_after_seconds or 120,
                        now=datetime.fromtimestamp(now,timezone.utc))
                except WorkerAccountConfigError:
                    raise res.ResourceConflict("gateway_account_cooldown_unavailable") from None
        raise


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
    snapshot = await _provider_call(sessions,work,adapter,lambda: adapter._submit(work.flow,payload),
        environ=environ,clock=clock,test_sqlite=test_sqlite,fresh=True)
    with sessions() as db, db.begin():
        attach_task(db, work, snapshot, clock(), environ=environ, test_sqlite=test_sqlite)
        observe(db, work, snapshot, clock(), environ=environ, test_sqlite=test_sqlite)
    return snapshot


async def poll_once(sessions, work, adapter, *, environ, clock=_epoch_now,
                    fetch=False, test_sqlite=False):
    """Read the recorded task only; optional download is not an import."""
    with sessions() as db, db.begin():
        ref = known_task(db, work, adapter, clock(), environ=environ, test_sqlite=test_sqlite)
    snapshot = await _provider_call(sessions,work,adapter,lambda: adapter.poll(ref),
            environ=environ,clock=clock,test_sqlite=test_sqlite)
    with sessions() as db, db.begin():
        observe(db, work, snapshot, clock(), environ=environ, test_sqlite=test_sqlite)
    if not fetch or snapshot.status != "succeeded":
        return snapshot, None
    media = await _provider_call(sessions,work,adapter,lambda: adapter.fetch_media(snapshot),
        environ=environ,clock=clock,test_sqlite=test_sqlite)
    with sessions() as db, db.begin():
        observe(db, work, snapshot, clock(), environ=environ, media_sha=media.sha256,
                test_sqlite=test_sqlite)
    return snapshot, media


@dataclass(frozen=True)
class DispatchStep:
    """One bounded outcome; downloaded bytes are not a verified import."""
    state: str
    task: TaskRef | None = None
    snapshot: TaskSnapshot | None = None
    media: Media | None = None


async def advance_once(sessions, work, adapter, *, environ, render=None,
                       clock=_epoch_now, fetch=True, test_sqlite=False):
    """Advance an exact already-claimed unit through the existing journal.

    The admitted runner supplies the existing CAM-pinned render parameters
    only for a fresh unit. There is no new claim, queue, retry loop, or
    account fallback here. Repeated calls after a restart use the journaled
    task ID, never the supplied render payload. An ambiguous POST must
    remain held even if the provider later reports itself idle.
    """
    with sessions() as db, db.begin():
        _, _, _, pin, entries = _load(db, work, clock(), environ, active=False,
                                     test_sqlite=test_sqlite)
        _require(adapter.account_id == pin.account_id,
                 "gateway_submission_account_mismatch")
        if _key(work) in entries:
            item = _entry(work, pin, entries)
            state = item.get("state")
            task = item.get("taskId")
            if state == "submitting":
                _require(task is None, "gateway_submission_state_invalid")
                return DispatchStep("reconciliation_required")
            _require(isinstance(task, str) and _TASK.fullmatch(task),
                     "gateway_submission_reconciliation_required")
            ref = TaskRef(pin.account_id, work.flow, task)
            if state == "imported":
                _require(isinstance(item.get("mediaSha256"), str)
                         and _SHA.fullmatch(item["mediaSha256"]),
                         "gateway_submission_import_unverified")
                return DispatchStep("imported", ref)
            if state in ("failed", "cancelled"):
                return DispatchStep("reconciliation_required", ref)
            _require(state in ("accepted", "queued", "running", "succeeded"),
                     "gateway_submission_state_invalid")
        else:
            ref = None
    if ref is None:
        _require(isinstance(render, dict), "gateway_submission_render_required")
        # begin() reacquires the exact business and account locks and
        # refuses an already-journaled or unresolved unit before POST.
        snapshot = await submit_once(sessions, work, adapter, environ=environ,
                                     clock=clock, test_sqlite=test_sqlite, **render)
        return DispatchStep("submitted", snapshot.ref, snapshot)
    snapshot, media = await poll_once(sessions, work, adapter, environ=environ,
                                      clock=clock, fetch=fetch, test_sqlite=test_sqlite)
    state = ("reconciliation_required" if snapshot.needs_reconciliation else
             "media_pending_import" if media is not None else snapshot.status)
    return DispatchStep(state, snapshot.ref, snapshot, media)


@dataclass(frozen=True)
class OwnedOperation:
    tenant: str
    worker: str
    flow: str
    operation: str
    business_epoch: int

    def matches(self,work):
        return isinstance(work,Work) and (
            work.tenant,work.worker,work.flow,work.operation,work.business_epoch
        ) == (self.tenant,self.worker,self.flow,self.operation,self.business_epoch)


@dataclass(frozen=True)
class OwnedDispatch:
    """Bounded restart result, not a fresh work grant."""
    state: str
    work: Work | None = None
    step: DispatchStep | None = None
    release: dict | None = None
    owner: OwnedOperation | None = None


def _image_completion_candidate(db,row,data,current,entries):
    """Existing exact receipts are necessary, not sufficient for a success ACK."""
    if row.job_type=="cam_muse_image_worker_driven":
        recorded=data.get("receipts")
        required={str(n) for n in range(1,14)}
        if not isinstance(recorded,dict) or set(recorded)!=required:
            return False
        from app.modules.image_orchestrator import worker_driven as wd
        saved,retired,tombstones=wd.receipt_state(db,row)
        intents=data.get("intents",{})
        _require(set(saved)==required and not retired and not tombstones
                 and isinstance(intents,dict) and set(intents)==required
                 and all(isinstance(v,dict) and v.get("busyUntil")==0
                         and v.get("imageSha256")==saved[k].get("imageSha256")
                         for k,v in intents.items()),"gateway_completion_outbox_unresolved")
    else:
        receipt,intent,storage=(data.get("stagedReceipt"),data.get("intent"),data.get("stagedStorage"))
        if receipt is None:
            return False
        _require(isinstance(receipt,dict) and isinstance(intent,dict)
                 and isinstance(storage,dict) and receipt.get("published") is False
                 and receipt.get("role")==data.get("slot")
                 and isinstance(storage.get("drive_file_id"),str) and bool(storage["drive_file_id"])
                 and intent.get("busyUntil")==0 and intent.get("imageSha256")==receipt.get("imageSha256"),
                 "gateway_completion_outbox_unresolved")
        saved={str(data["slot"]):receipt}
    for work in current:
        item=entries[_key(work)]
        receipt=saved.get(str(int(work.unit[-2:])))
        _require(isinstance(receipt,dict) and receipt.get("storageVerified") is True
                 and receipt.get("workerId")==work.worker
                 and receipt.get("imageSha256")==item.get("mediaSha256")
                 and isinstance(item.get("taskId"),str) and _TASK.fullmatch(item["taskId"]),
                 "gateway_completion_receipt_changed")
    return True


def _video_completion_candidate(cmd,child,scope,receipts,current,entries,now):
    from . import router as muse
    required=muse._pinned_work_aspects(cmd.details)
    ratios={w.unit.split("/")[0] for w in current}
    if ratios!=set(required) or not all(w.unit.endswith("/final") for w in current):
        return False
    _require(cmd.artwork_sha256==child.artwork_sha256
             and scope.get("requiredVideoAspectRatios")==required
             and muse._story_lite_pin(muse._pinned_story_v33(child))
             and not receipts.get("story_action_v1")
             and isinstance(cmd.lease_hash,str) and _SHA.fullmatch(cmd.lease_hash)
             and (child.status=="claimed" and _expiry(child.lease_expires_at)>now
                  or child.status=="submitted" and child.lease_hash is None
                     and child.lease_expires_at is None),
             "gateway_completion_video_scope_changed")
    verified=muse._verified_video_ratios(child)
    for work in current:
        item=entries[_key(work)]
        _require(isinstance(item.get("taskId"),str) and _TASK.fullmatch(item["taskId"]),
                 "gateway_completion_receipt_changed")
        _native_video_receipt(receipts,verified,work.unit.split("/")[0],item)
    if len(required)==2:
        videos=receipts.get("videos")
        _require(child.status=="submitted" and isinstance(videos,list) and len(videos)==2
                 and all(isinstance(v,dict) for v in videos)
                 and {v.get("aspectRatio") for v in videos}==set(required)
                 and all(v==(receipts.get("drive_uploads") or {}).get(v["aspectRatio"])
                         for v in videos),"gateway_completion_receipt_changed")
    return True


def discover_owned_dispatch(db, tenant, account_id, *, environ, now=None):
    """Recover the exact journaled unit using the existing resource owner.

    Never guess a next role/aspect, obtain a new lease, select another
    account or authorize submission. A read-only snapshot is followed by
    advance_once's transactional exact-owner checks before a known-task GET.
    """
    from .worker_accounts import (gateway_account_bindings, gateway_claim_binding,
                                  WorkerAccountConfigError)
    from app.modules.render_resources.model import RenderResource

    held = OwnedDispatch("reconciliation_required")
    now = _epoch_now() if now is None else now
    try:
        binding = next((b for b in gateway_account_bindings(environ, tenant)
                        if b.account_id == account_id), None)
        if binding is None or gateway_claim_binding(
                environ, tenant, binding.video_worker_id, "video") != binding:
            return OwnedDispatch("not_admitted")
    except WorkerAccountConfigError:
        return held
    resource = db.get(RenderResource, (tenant, binding.resource_id), populate_existing=True)
    if resource is None or not resource.integration_verified or not resource.shared_with_video:
        return held
    if resource.owner_flow is None:
        return (OwnedDispatch("idle") if all(v is None for v in
                (resource.owner_worker, resource.owner_operation, resource.expires_at)) else held)
    flow = resource.owner_flow
    worker = {"image": binding.image_worker_id, "video": binding.video_worker_id}.get(flow)
    if (worker is None or resource.owner_worker != worker or not resource.owner_operation
            or resource.epoch <= 0):
        return held
    operation = resource.owner_operation
    pin = res.BoundAccountLease(binding.account_id, binding.resource_id, resource.epoch,
                                binding.binding_sha256).to_record()
    if flow == "image":
        row = db.scalar(select(ProcessingJobModel).where(
            ProcessingJobModel.tenant_id == tenant,
            ProcessingJobModel.id == operation).execution_options(populate_existing=True))
        if (row is None or row.job_type not in _IMAGE_TYPES or row.claimed_by != worker
                or not isinstance(row.payload_json, dict)
                or row.payload_json.get("protocol") != _IMAGE_TYPES[row.job_type]):
            return held
        data = row.payload_json
        epoch = data.get("epoch")
        business_active = (row.status == "processing" and not row.cancellation_requested
                           and _expiry(row.lease_expires_at) > now)
    else:
        row = db.get(CamMuseCommand, (tenant, operation), populate_existing=True)
        if (row is None or row.phase != "create_video" or not isinstance(row.details, dict)
                or row.details.get("museWorkerOwner") != worker):
            return held
        data, epoch = row.details, row.attempts
        child = db.get(CamMuseJob, (tenant, row.listing_key), populate_existing=True)
        receipts = child.output_receipts if child is not None else None
        scope = receipts.get("videoWorkScope") if isinstance(receipts, dict) else None
        # Parent and child are two real existing receivers. A lost response
        # between them cannot justify a second parent claim or a provider POST.
        if (data.get(res.ACCOUNT_LEASE_KEY)==pin and type(epoch) is int and epoch>0
                and resource.expires_at is not None and resource.expires_at>now):
            from .router import _gateway_pending_video_child
            if _gateway_pending_video_child(row,child,datetime.fromtimestamp(now,timezone.utc)):
                return OwnedDispatch("await_video_job_claim",
                    owner=OwnedOperation(tenant,worker,flow,operation,epoch))
        if (not isinstance(scope, dict) or receipts.get(res.ACCOUNT_LEASE_KEY) != pin
                or receipts.get("museWorkerOwner") != worker
                or scope.get("commandId") != operation or scope.get("commandClaimAttempt") != epoch):
            return held
        business_active = (row.status == child.status == "claimed"
                           and _expiry(row.lease_expires_at) > now
                           and _expiry(child.lease_expires_at) > now)
    if (data.get(res.ACCOUNT_LEASE_KEY) != pin or type(epoch) is not int or epoch <= 0):
        return held
    owner=OwnedOperation(tenant,worker,flow,operation,epoch)
    business_active=business_active and resource.expires_at is not None and resource.expires_at>now
    entries = data.get(JOURNAL, {})
    if not isinstance(entries, dict) or len(entries) > _MAX_ENTRIES:
        return held
    if not entries:
        # The existing business receiver/runner owns the next render contract.
        # A resource owner alone is never permission to reconstruct it.
        return OwnedDispatch("await_render_contract",owner=owner) if business_active else held
    current = []
    pending = []
    for key, item in entries.items():
        if not isinstance(key, str) or not isinstance(item, dict):
            return held
        prefix, sep, unit = key.partition(":")
        if not sep or not re.fullmatch(r"[1-9][0-9]{0,9}",prefix) or int(prefix) > epoch:
            return held
        if int(prefix) != epoch:
            if item.get("state") != "imported":
                return held
            continue
        work = Work(tenant, worker, flow, operation, epoch, unit)
        try:
            work.validate()
            _entry(work, res.BoundAccountLease.from_record(pin), entries)
        except res.ResourceConflict:
            return held
        if flow == "image" and row.job_type == "cam_muse_image_slot_rerun":
            if data.get("slot") != int(unit[-2:]):
                return held
        if flow == "video":
            ratios = scope.get("requiredVideoAspectRatios")
            if not isinstance(ratios, list) or unit.split("/")[0] not in ratios:
                return held
        current.append(work)
        state = item.get("state")
        if state == "imported":
            if (not isinstance(item.get("mediaSha256"), str)
                    or not _SHA.fullmatch(item["mediaSha256"])):
                return held
        else:
            pending.append((work, item))
    if not pending:
        if not current:
            return OwnedDispatch("await_render_contract",owner=owner) if business_active else held
        try:
            if flow=="image" and business_active and _image_completion_candidate(
                    db,row,data,current,entries):
                return OwnedDispatch("await_operation_completion",current[0],owner=owner)
            # The existing final two-aspect upload closes the child lease
            # before the parent command ACK. Do not treat that as an expired
            # live render or ask prepare_unit to invent another unit.
            if (flow=="video" and row.status=="claimed" and _expiry(row.lease_expires_at)>now
                    and resource.expires_at is not None and resource.expires_at>now
                    and _video_completion_candidate(row,child,scope,receipts,current,entries,now)):
                return OwnedDispatch("await_operation_completion",current[0],owner=owner)
        except res.ResourceConflict:
            return held
        if business_active:
            return OwnedDispatch("await_next_unit_or_release",owner=owner)
        if flow == "image" and row.status == "completed":
            return OwnedDispatch("release_completed_image", current[0])
        if (flow == "video" and row.status == "receipt_submitted"
                and all(w.unit.endswith("/final") for w in current)):
            return OwnedDispatch("release_completed_native_video", current[0])
        return held
    if len(pending) != 1:
        return held
    work, item = pending[0]
    state, task = item.get("state"), item.get("taskId")
    if (state not in ("accepted", "queued", "running", "succeeded")
            or not isinstance(task, str) or not _TASK.fullmatch(task)):
        return OwnedDispatch("reconciliation_required", work)
    return OwnedDispatch("poll_known_task", work)


def _confirm_existing_import(db, work, adapter, now, *, environ, test_sqlite=False):
    """Recover an already persisted exact receipt without a second upload.

    Missing receipt leaves the known task pollable. A present but conflicting
    receipt is never permission to overwrite. Transformed/two-take lineage
    must use its own independently verified import contract.
    """
    row, _, data, pin, entries = _load(db, work, now, environ, active=False,
                                      test_sqlite=test_sqlite)
    item = _entry(work, pin, entries)
    _require(adapter.account_id == pin.account_id, "gateway_submission_account_mismatch")
    if item.get("state") not in ("succeeded", "imported"):
        return None
    if not isinstance(item.get("mediaSha256"), str) or not _SHA.fullmatch(item["mediaSha256"]):
        return None
    if work.flow == "image":
        if row.job_type == "cam_muse_image_slot_rerun":
            saved = data.get("stagedReceipt")
        else:
            receipts = data.get("receipts", {})
            _require(isinstance(receipts, dict), "gateway_submission_import_unverified")
            saved = receipts.get(str(int(work.unit[-2:])))
        if saved is None:
            return None
        confirm_image_import(db, work, now, environ=environ, test_sqlite=test_sqlite)
    elif work.unit.endswith("/final"):
        _, receipts, _, _ = _native_video_receipts(db, work, row, data, pin)
        uploads = receipts.get("drive_uploads") or {}
        _require(isinstance(uploads,dict), "gateway_video_import_unverified")
        if uploads.get(work.unit.split("/")[0]) is None:
            return None
        confirm_native_video_import(db, work, now, environ=environ, test_sqlite=test_sqlite)
    else:
        return None
    return DispatchStep("imported", TaskRef(pin.account_id, work.flow, item["taskId"]))


async def resume_account_once(sessions, tenant, adapter, *, environ, clock=_epoch_now,
                              fetch=True, test_sqlite=False):
    """One admitted existing-account recovery tick; never submit fresh work.

    Resume the exact known task, recover an already committed direct receipt,
    or invoke the existing strict terminal reconciliation. The caller must
    already be the independently verified exclusive dispatcher.
    """
    with sessions() as db, db.begin():
        plan = discover_owned_dispatch(db, tenant, adapter.account_id,
                                       environ=environ, now=clock())
        if plan.state == "poll_known_task":
            imported = _confirm_existing_import(db,plan.work,adapter,clock(),
                                                 environ=environ,test_sqlite=test_sqlite)
            if imported is not None:
                return OwnedDispatch("imported", plan.work, imported)
    if plan.state == "release_completed_image":
        release = await reconcile_completed_image(sessions, plan.work, adapter,
                    environ=environ, clock=clock, test_sqlite=test_sqlite)
        return OwnedDispatch("released", plan.work, release=release)
    if plan.state == "release_completed_native_video":
        release = await reconcile_completed_native_video(sessions, plan.work, adapter,
                    environ=environ, clock=clock, test_sqlite=test_sqlite)
        return OwnedDispatch("released", plan.work, release=release)
    if plan.state != "poll_known_task":
        return plan
    step = await advance_once(sessions, plan.work, adapter, environ=environ,
                              clock=clock, fetch=fetch, test_sqlite=test_sqlite)
    return OwnedDispatch(step.state, plan.work, step)


@dataclass(frozen=True)
class PreparedUnit:
    """Exact render contract resolved by the existing admitted runner.

    Never log or serialize reference bytes or prompt text from this object.
    """
    work: Work
    render: dict = field(repr=False)


@dataclass(frozen=True)
class RoundTimeouts:
    """Internal cooperating callback deadlines, never a lease or retry grant."""
    claim: float = 30
    prepare: float = 90
    upload: float = 180

    def validate(self):
        _require(all(type(v) in (int,float) and math.isfinite(v) and 0<v<=300
                     for v in (self.claim,self.prepare,self.upload)),
                 "gateway_runner_deadline_invalid")


class RunnerCallbackDeadline(RuntimeError):
    """Sanitized local state; a timed-out callback may have committed."""


async def _bounded_callback(callback, seconds, *args):
    # Trusted existing-runner callbacks must use cancellation-cooperative
    # async I/O. Cancellation does not revoke a remote write or a lease.
    deadline=asyncio.timeout(seconds)
    try:
        async with deadline:
            value=await callback(*args)
    except TimeoutError:
        raise RunnerCallbackDeadline("gateway_runner_callback_timeout") from None
    # A callback that suppresses cancellation is not authority to advance.
    if deadline.expired():
        raise RunnerCallbackDeadline("gateway_runner_callback_timeout")
    return value


async def _advance_owned_account(sessions,tenant,adapter,*,environ,clock,prepare_unit,
                                 import_media,test_sqlite=False,claimed=None,
                                 timeouts=RoundTimeouts(),claim_video_job=None,
                                 complete_operation=None):
    """One bounded owner step, not a new scheduler or a public API.

    prepare_unit and import_media are trusted existing-runner callbacks.
    They resolve the real current business grant, reference/QA contract and
    authenticated existing upload receiver; this module never invents these.
    """
    result=claimed if claimed is not None else await resume_account_once(
        sessions,tenant,adapter,environ=environ,clock=clock,test_sqlite=test_sqlite)
    if result.state=="await_video_job_claim":
        if claim_video_job is None:
            return result
        _require(result.owner is not None,"gateway_runner_scope_changed")
        await _bounded_callback(claim_video_job,timeouts.claim,result.owner)
        with sessions() as db:
            fresh=discover_owned_dispatch(db,tenant,adapter.account_id,environ=environ,now=clock())
        _require(fresh.owner==result.owner and fresh.state in
                 ("await_video_job_claim","await_render_contract"),
                 "gateway_runner_claim_mismatch")
        # Even after a successful child claim, defer render preparation to
        # the next invocation. Existing runner must retain the real grant.
        return fresh
    if result.state=="await_operation_completion":
        if complete_operation is None:
            return result
        _require(result.owner is not None and result.work is not None,
                 "gateway_runner_scope_changed")
        # The trusted existing runner owns real lease tokens and outbox/QA
        # acknowledgement. Do not construct its success/idle report here.
        await _bounded_callback(complete_operation,timeouts.claim,result.owner)
        with sessions() as db:
            fresh=discover_owned_dispatch(db,tenant,adapter.account_id,environ=environ,now=clock())
        _require(fresh.work==result.work and fresh.state in (
            "await_operation_completion","release_completed_image","release_completed_native_video"),
            "gateway_runner_completion_mismatch")
        # A success callback alone is not completion. Even the persisted
        # completion state is not provider-idle proof; release next round.
        return fresh
    if result.state in ("await_render_contract","await_next_unit_or_release"):
        prepared=await _bounded_callback(prepare_unit,timeouts.prepare,result.owner)
        if prepared is None:
            return result
        _require(isinstance(prepared,PreparedUnit) and result.owner is not None
                 and result.owner.matches(prepared.work) and isinstance(prepared.render,dict),
                 "gateway_runner_scope_changed")
        # This integration is direct-output only. Do not start a strict
        # two-take job without its reviewed transformation/import contract.
        if prepared.work.flow=="video" and not prepared.work.unit.endswith("/final"):
            return OwnedDispatch("lineage_required",prepared.work)
        step=await advance_once(sessions,prepared.work,adapter,environ=environ,
                                render=prepared.render,clock=clock,test_sqlite=test_sqlite)
        result=OwnedDispatch(step.state,prepared.work,step,owner=result.owner)
    if result.state!="media_pending_import":
        return result
    work,step=result.work,result.step
    _require(work is not None and step is not None and step.media is not None,
             "gateway_runner_media_missing")
    media=step.media
    if ((work.flow=="image" and media.mime!="image/png")
            or (work.flow=="video" and (media.mime!="video/mp4" or not work.unit.endswith("/final")))):
        return OwnedDispatch("lineage_required",work)
    with sessions() as db,db.begin():
        # Readback after expiry is legal, starting a new upload is not.
        _load(db,work,clock(),environ,active=True,test_sqlite=test_sqlite)
        direct_import_work(db,work,media.sha256,clock(),environ=environ,test_sqlite=test_sqlite)
    await _bounded_callback(import_media,timeouts.upload,work,media)
    # Never accept a callback's claimed success as storage/QA proof.
    with sessions() as db,db.begin():
        confirmed=_confirm_existing_import(db,work,adapter,clock(),environ=environ,
                                            test_sqlite=test_sqlite)
    return (OwnedDispatch("imported",work,confirmed) if confirmed is not None
            else OwnedDispatch("media_pending_import",work))


def _matches_claimed_offer(db,tenant,adapter,offer,*,environ,now):
    """Check the actual persisted grant, not a callback return or worker name."""
    from .command_queue import video_offer_id
    plan=discover_owned_dispatch(db,tenant,adapter.account_id,environ=environ,now=now)
    owner=plan.owner
    if (plan.state not in ("await_render_contract","await_video_job_claim") or owner is None
            or (owner.worker,owner.flow)!=(offer.worker_id,offer.flow)):
        return None
    if offer.flow=="image":
        from app.modules.image_orchestrator.worker_driven import new_offer_id
        row=db.scalar(select(ProcessingJobModel).where(
            ProcessingJobModel.tenant_id==tenant,ProcessingJobModel.id==owner.operation))
        if row is None:
            return None
        if offer.work_id.startswith("new-"):
            return plan if (row.job_type=="cam_muse_image_worker_driven"
                    and new_offer_id(row.entity_id,row.payload_json)==offer.work_id) else None
        prefix="rerun-" if row.job_type=="cam_muse_image_slot_rerun" else "retry-"
        return plan if offer.work_id==prefix+row.id else None
    row=db.get(CamMuseCommand,(tenant,owner.operation))
    if row is None:
        return None
    matched=video_offer_id({"phase":row.phase,"status":"pending",
        "commandId":row.command_id,"listingId":row.listing_key,
        "artworkSha256":row.artwork_sha256,"attempts":row.attempts-1})==offer.work_id
    return plan if matched else None


@dataclass(frozen=True)
class RoundAccountResult:
    account_id: str
    state: str
    operation: str | None = None


async def dispatch_round_once(sessions,tenant,adapters,polls_by_account,*,environ,
                              claim_offer,prepare_unit,import_media,clock=_epoch_now,
                              test_sqlite=False,timeouts=RoundTimeouts(),claim_video_job=None,
                              complete_operation=None):
    """One internal round for the existing independently admitted runner.

    Inputs must be real authenticated discovery responses and per-account
    adapters resolved from protected server config. The caller owns exclusive
    runner admission, policy ACK, provider identity/readiness, actual business
    claim/replay, reference preparation and QA. No timer, scheduler, new queue,
    route or credential loading is installed by this function.

    Recover before matching fresh work. Do not retry a failed callback within
    the same round. An ambiguous claim is read from durable ownership next
    round, never transferred. Errors are isolated by physical account.
    """
    from .command_queue import decode_gateway_polls, plan_gateway_dispatch
    from .muse2api_adapter import INSTANCE_ORIGINS
    _require(isinstance(adapters,dict) and 0<len(adapters)<=4
             and set(adapters)<=set(INSTANCE_ORIGINS)
             and all(a.account_id==key for key,a in adapters.items())
             and isinstance(polls_by_account,dict)
             and set(polls_by_account)<=set(adapters),
             "gateway_runner_accounts_invalid")
    _require(isinstance(timeouts,RoundTimeouts),"gateway_runner_deadline_invalid")
    timeouts.validate()
    _require(all(cb is None or callable(cb) for cb in (claim_video_job,complete_operation)),
             "gateway_runner_callback_invalid")
    async def guarded(account,call):
        try:
            result=await call()
            op=result.work.operation if result.work else result.owner.operation if result.owner else None
            return RoundAccountResult(account,result.state,op)
        except res.ResourceConflict as exc:
            # Fixed state categories only, never arbitrary callback messages.
            state="cooldown" if str(exc)=="gateway_account_cooldown" else "hold"
            return RoundAccountResult(account,state)
        except TransportError as exc:
            return RoundAccountResult(account,"cooldown" if exc.status_code==429 else "hold")
        except RunnerCallbackDeadline:
            return RoundAccountResult(account,"callback_timeout")
        except Exception:
            return RoundAccountResult(account,"runner_error")

    async def owned(account):
        return await _advance_owned_account(sessions,tenant,adapters[account],
            environ=environ,clock=clock,prepare_unit=prepare_unit,import_media=import_media,
            test_sqlite=test_sqlite,timeouts=timeouts,claim_video_job=claim_video_job,
            complete_operation=complete_operation)

    keys=sorted(adapters)
    results=dict(zip(keys,await asyncio.gather(*(guarded(a,lambda a=a:owned(a)) for a in keys))))
    offers=[]
    for account in keys:
        if results[account].state!="idle":
            continue
        try:
            polls=polls_by_account.get(account,())
            _require(isinstance(polls,(tuple,list)) and len(polls)<=2,
                     "gateway_runner_poll_invalid")
            own=decode_gateway_polls(polls)
            _require(all(o.account_id==account and o.ready_since<=clock() for o in own),
                     "gateway_runner_poll_identity_changed")
            offers.extend(own)
        except (ValueError,res.ResourceConflict):
            results[account]=RoundAccountResult(account,"poll_invalid")
    # A conflicting snapshot must not allocate that job. Other independently
    # eligible jobs and accounts remain available in this round.
    metadata={}
    conflicts=set()
    for offer in offers:
        prior=metadata.setdefault(offer.key,offer.metadata)
        if prior!=offer.metadata:
            conflicts.add(offer.key)
    offers=[o for o in offers if o.key not in conflicts]
    if not offers:
        return tuple(results[a] for a in keys)
    with sessions() as db:
        selected=plan_gateway_dispatch(db,tenant,offers,clock(),environ=environ)

    async def claim_and_advance(offer):
        account=offer.account_id
        adapter=adapters[account]
        # Callback uses the existing exact-offer claim receiver, and must
        # retain the actual grant/lease through the existing runner outbox.
        await _bounded_callback(claim_offer,timeouts.claim,offer)
        with sessions() as db:
            claimed=_matches_claimed_offer(db,tenant,adapter,offer,environ=environ,now=clock())
            _require(claimed is not None,"gateway_runner_claim_mismatch")
        # Use the exact verified owner, not a second unrestricted discovery.
        # A subsequent changed owner/epoch cannot authorize its provider call.
        return await _advance_owned_account(sessions,tenant,adapter,environ=environ,
            clock=clock,prepare_unit=prepare_unit,import_media=import_media,
            test_sqlite=test_sqlite,claimed=claimed,timeouts=timeouts,claim_video_job=claim_video_job,
            complete_operation=complete_operation)

    claimed=await asyncio.gather(*(guarded(o.account_id,lambda o=o:claim_and_advance(o))
                                  for o in selected))
    results.update({r.account_id:r for r in claimed})
    return tuple(results[a] for a in keys)


RELEASE_RECEIPT = "gatewayAccountRelease"


def _completed_image_evidence(db, work, adapter, now, environ, test_sqlite):
    """Read the exact immutable completion scope under the business/resource locks.

    This is deliberately limited to completed Image jobs with directly
    attributable output bytes. No worker-provided rendererIdle flag is proof.
    A verified, exclusive CAM-owned provider transport is a prerequisite.
    """
    _require(work.flow == "image", "gateway_release_scope_unsupported")
    row, field, data, pin, entries = _load(db, work, now, environ, active=False,
                                          test_sqlite=test_sqlite)
    binding = res._claim_binding(environ, work.tenant, work.worker, work.flow)
    _require(binding is not None and binding.binding_sha256 == pin.binding_sha256
             and binding.account_id == pin.account_id == adapter.account_id
             and binding.resource_id == pin.resource_id,
             "gateway_release_binding_changed")
    _require(row.status == "completed" and row.completed_at is not None
             and row.lease_expires_at is None and not row.cancellation_requested
             and row.claimed_by == work.worker
             and not (data.get("camReceiptCompletion") or {}).get("localReconciliationPending"),
             "gateway_release_business_not_reconciled")
    _require(entries and all(item.get("state") == "imported" for item in entries.values()),
             "gateway_release_journal_unresolved")
    if row.job_type == "cam_muse_image_worker_driven":
        from app.modules.image_orchestrator import worker_driven as wd
        saved, retired, tombstones = wd.receipt_state(db, row)
        intents = data.get("intents", {})
        _require(set(saved) == {str(n) for n in range(1,14)}
                 and not retired and not tombstones and set(intents) == set(saved)
                 and all(isinstance(v, dict) and v.get("busyUntil") == 0
                         and v.get("imageSha256") == saved[k].get("imageSha256")
                         for k, v in intents.items()),
                 "gateway_release_outbox_unresolved")
    else:
        from app.modules.image_orchestrator import slot_rerun as sr
        receipt, intent, storage = (data.get("stagedReceipt"), data.get("intent"),
                                    data.get("stagedStorage"))
        role = data.get("slot")
        _require(type(role) is int and 1 <= role <= 13 and isinstance(receipt, dict)
                 and isinstance(intent, dict) and isinstance(storage, dict)
                 and receipt.get("published") is True
                 and receipt.get("role") == role
                 and receipt.get("storageVerified") is True
                 and receipt.get("workerId") == work.worker
                 and intent.get("busyUntil") == 0
                 and isinstance(receipt.get("imageSha256"), str)
                 and _SHA.fullmatch(receipt["imageSha256"])
                 and intent.get("imageSha256") == receipt["imageSha256"],
                 "gateway_release_outbox_unresolved")
        gallery = sr.target(db, work.tenant, row.entity_id, data["packId"], role,
                            receipt["imageSha256"], lock=True)
        _require(gallery.source_job_id == "cam-image-rerun-" + row.id
                 and isinstance(storage.get("drive_file_id"), str)
                 and bool(storage["drive_file_id"])
                 and gallery.drive_file_id == storage["drive_file_id"]
                 and gallery.native_width == receipt.get("width")
                 and gallery.native_height == receipt.get("height"),
                 "gateway_release_receipt_changed")
        saved = {str(role): receipt}
    refs = []
    roles = set()
    for key, entry in sorted(entries.items()):
        # Older imported epochs remain in the journal. Only the current
        # resource epoch/attempt can be used as evidence for releasing this lease.
        if not key.startswith(str(work.business_epoch) + ":"):
            continue
        unit = key.split(":", 1)[1]
        _require(_ROLE.fullmatch(unit) and entry.get("lease") == pin.to_record()
                 and entry.get("worker") == work.worker and entry.get("flow") == "image"
                 and isinstance(entry.get("taskId"), str) and _TASK.fullmatch(entry["taskId"])
                 and isinstance(entry.get("mediaSha256"), str) and _SHA.fullmatch(entry["mediaSha256"]),
                 "gateway_release_journal_unresolved")
        role = str(int(unit[-2:]))
        receipt = saved.get(role)
        _require(isinstance(receipt, dict) and receipt.get("storageVerified") is True
                 and receipt.get("workerId") == work.worker
                 and receipt.get("imageSha256") == entry["mediaSha256"],
                 "gateway_release_receipt_changed")
        roles.add(role)
        refs.append(TaskRef(pin.account_id, "image", entry["taskId"]))
    _require(refs and len(set(refs)) == len(refs) and len(roles) == len(refs),
             "gateway_release_journal_unresolved")
    # Include the receipt/outbox and exact journal in the CAS. No network
    # access while holding CAM database locks.
    snapshot = {
        "lease": pin.to_record(), "businessEpoch": work.business_epoch,
        "worker": work.worker, "operation": work.operation,
        "completedAt": row.completed_at.isoformat(),
        "receipts": saved, "journal": entries,
        "bindingReceiptSha256": binding.verification_receipt_sha256,
        "outbox": data.get("intents") if row.job_type == "cam_muse_image_worker_driven"
                  else data.get("intent"),
    }
    digest = hashlib.sha256(json.dumps(snapshot, sort_keys=True, separators=(",", ":"),
                                       ensure_ascii=False).encode()).hexdigest()
    return row, field, data, pin, tuple(refs), digest


async def reconcile_completed_image(sessions, work, adapter, *, environ,
                                    clock=_epoch_now, test_sqlite=False):
    """Internal exact-image release after provider readback and ledger CAS.

    Requires a previously verified exclusive dispatcher/account binding.
    Not a route, not a way to release legacy work from a raw idle report,
    and not evidence for composited images or two-take video. Missing/failed
    upstream tasks or unavailable readiness retain the original owner.
    """
    with sessions() as db, db.begin():
        _, _, _, pin, refs, digest = _completed_image_evidence(
            db, work, adapter, clock(), environ, test_sqlite)
    for ref in refs:
        snapshot = await _provider_call(sessions,work,adapter,lambda: adapter.poll(ref),
            environ=environ,clock=clock,test_sqlite=test_sqlite)
        _require(snapshot.ref == ref and snapshot.status == "succeeded",
                 "gateway_release_provider_task_unresolved")
    _require(await _provider_call(sessions,work,adapter,adapter.ready,
        environ=environ,clock=clock,test_sqlite=test_sqlite), "gateway_release_provider_not_idle")
    observed_at = clock()
    with sessions() as db, db.begin():
        row, field, data, current, current_refs, current_digest = _completed_image_evidence(
            db, work, adapter, clock(), environ, test_sqlite)
        _require((current, current_refs, current_digest) == (pin, refs, digest),
                 "gateway_release_evidence_changed")
        res.release(db, work.tenant, pin.resource_id, work.flow, work.worker,
                    work.operation, pin.epoch, verified_idle=True, test_sqlite=test_sqlite)
        # Keep the original account/epoch and all provider/asset receipts.
        # Remove only the active pin after the exact resource owner was cleared.
        updated = dict(data)
        updated.pop(res.ACCOUNT_LEASE_KEY)
        updated[RELEASE_RECEIPT] = {
            "lease": pin.to_record(), "businessEpoch": work.business_epoch,
            "worker": work.worker, "evidenceSha256": digest,
            "providerTaskIds": [ref.task_id for ref in refs],
            "providerObservedAt": observed_at, "releasedAt": clock(),
        }
        setattr(row, field, updated)
        db.flush()
        return updated[RELEASE_RECEIPT]

def _completed_native_video_evidence(db, work, adapter, now, environ, test_sqlite):
    _require(work.flow == "video" and work.unit.endswith("/final"),
             "gateway_release_scope_unsupported")
    # Always acquire command -> video job -> resource in the same order as
    # claim and heartbeat; avoid lock inversion during terminal reconciliation.
    row, field, data, pin, entries = _load(db, work, now, environ, active=False,
                                          test_sqlite=test_sqlite)
    job, receipts, required, verified = _native_video_receipts(db, work, row, data, pin)
    binding = res._claim_binding(environ, work.tenant, work.worker, work.flow)
    _require(binding is not None and binding.binding_sha256 == pin.binding_sha256
             and binding.account_id == pin.account_id == adapter.account_id
             and binding.resource_id == pin.resource_id, "gateway_release_binding_changed")
    _require(row.status == "receipt_submitted" and row.finished_at is not None
             and row.lease_hash is None and row.lease_expires_at is None
             and data.get("outcome") == "success" and data.get("completedPhase") == "create_video"
             and job.status in ("pending", "submitted", "completed")
             and job.lease_hash is None and job.lease_expires_at is None
             and set(required) <= verified, "gateway_release_business_not_reconciled")
    _require(entries and all(item.get("state") == "imported" for item in entries.values()),
             "gateway_release_journal_unresolved")
    refs, saved = [], {}
    for key, entry in sorted(entries.items()):
        if not key.startswith(str(work.business_epoch) + ":"):
            continue
        unit = key.split(":", 1)[1]
        _require(_VIDEO.fullmatch(unit) and unit.endswith("/final")
                 and entry.get("lease") == pin.to_record()
                 and entry.get("worker") == work.worker and entry.get("flow") == "video"
                 and isinstance(entry.get("taskId"), str) and _TASK.fullmatch(entry["taskId"]),
                 "gateway_release_journal_unresolved")
        ratio = unit.split("/")[0]
        _require(ratio in required and ratio not in saved, "gateway_video_scope_changed")
        saved[ratio] = _native_video_receipt(receipts, verified, ratio, entry)
        refs.append(TaskRef(pin.account_id, "video", entry["taskId"]))
    _require(set(saved) == set(required) and len(set(refs)) == len(refs),
             "gateway_release_journal_unresolved")
    snapshot = {"lease": pin.to_record(), "businessEpoch": work.business_epoch,
                "worker": work.worker, "operation": work.operation,
                "completedAt": row.finished_at.isoformat(),
                "jobStatus": job.status, "jobReceipts": receipts, "journal": entries,
                "commandDetails": data,
                "bindingReceiptSha256": binding.verification_receipt_sha256}
    digest = hashlib.sha256(json.dumps(snapshot, sort_keys=True, separators=(",", ":"),
                                      ensure_ascii=False).encode()).hexdigest()
    return row, job, data, receipts, pin, tuple(refs), digest


async def reconcile_completed_native_video(sessions, work, adapter, *, environ,
                                           clock=_epoch_now, test_sqlite=False):
    """Release direct native-video work after exact terminal and receipt readback.

    Only for an independently verified exclusive CAM-owned dispatcher.
    Both parent and child pins clear atomically; the verified Drive assets
    and all journal/QA history remain unchanged. No worker idle assertion.
    """
    with sessions() as db, db.begin():
        _, _, _, _, pin, refs, digest = _completed_native_video_evidence(
            db, work, adapter, clock(), environ, test_sqlite)
    for ref in refs:
        snapshot = await _provider_call(sessions,work,adapter,lambda: adapter.poll(ref),
            environ=environ,clock=clock,test_sqlite=test_sqlite)
        _require(snapshot.ref == ref and snapshot.status == "succeeded",
                 "gateway_release_provider_task_unresolved")
    _require(await _provider_call(sessions,work,adapter,adapter.ready,
        environ=environ,clock=clock,test_sqlite=test_sqlite), "gateway_release_provider_not_idle")
    observed_at = clock()
    with sessions() as db, db.begin():
        row, job, data, receipts, current, current_refs, current_digest = (
            _completed_native_video_evidence(db, work, adapter, clock(), environ, test_sqlite))
        _require((current, current_refs, current_digest) == (pin, refs, digest),
                 "gateway_release_evidence_changed")
        res.release(db, work.tenant, pin.resource_id, work.flow, work.worker,
                    work.operation, pin.epoch, verified_idle=True, test_sqlite=test_sqlite)
        release = {"lease": pin.to_record(), "businessEpoch": work.business_epoch,
                   "worker": work.worker, "evidenceSha256": digest,
                   "providerTaskIds": [ref.task_id for ref in refs],
                   "providerObservedAt": observed_at, "releasedAt": clock()}
        updated = dict(data)
        updated.pop(res.ACCOUNT_LEASE_KEY)
        updated[RELEASE_RECEIPT] = release
        child = dict(receipts)
        child.pop(res.ACCOUNT_LEASE_KEY)
        # Keep the existing per-listing release history while a later
        # command takes the second aspect.
        previous = child.get("gatewayAccountReleases", {})
        _require(isinstance(previous, dict) and work.operation not in previous,
                 "gateway_release_history_conflict")
        child["gatewayAccountReleases"] = {**previous, work.operation: release}
        row.details = updated
        job.output_receipts = child
        db.flush()
        return release
