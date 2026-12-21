"""P1 capacity-one resource fence. The video adapter is not connected yet.

Do not expose integration_verified or idle proof as worker-controlled input.
No automatic steal on expiration. All calls use the existing CAM DB transaction.
"""
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from .model import RenderResource

_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
TTL = 3600


class ResourceConflict(ValueError):
    pass


def _require(ok, code):
    if not ok:
        raise ResourceConflict(code)


def _lock(db: Session, tenant: str, resource_id: str, test_sqlite: bool):
    _require(db.in_transaction(), "transaction_required")
    dialect = db.get_bind().dialect.name
    _require(dialect == "postgresql" or (test_sqlite and dialect == "sqlite"),
             "postgresql_locking_required")
    r = db.scalar(select(RenderResource).where(
        RenderResource.tenant_id == tenant,
        RenderResource.resource_id == resource_id).with_for_update().execution_options(populate_existing=True))
    _require(r is not None, "resource_unknown")
    return r


def reserve(db: Session, tenant: str, resource_id: str, flow: str, worker: str,
            operation: str, now: int, *, test_sqlite: bool = False,
            require_shared: bool = False, _admission=None) -> int:
    _require(flow in ("image", "video") and all(isinstance(v, str) and _ID.fullmatch(v)
             for v in (worker, operation)), "resource_identity_invalid")
    r = _lock(db, tenant, resource_id, test_sqlite)
    _require(r.integration_verified, "resource_integration_unverified")
    if require_shared:
        _require(r.shared_with_video is True, "resource_not_shared")
        if r.owner_flow is None:
            _require(r.owner_worker is None and r.owner_operation is None
                     and r.expires_at is None, "resource_reconciliation_required")
    _require(r.owner_flow is None, "resource_reconciliation_required"
             if r.expires_at is not None and r.expires_at <= now else "resource_busy")
    if _admission is not None:
        _admission()  # Under the same row lock; no epoch change if denied.
    r.epoch += 1
    r.owner_flow, r.owner_worker, r.owner_operation = flow, worker, operation
    r.expires_at = now + TTL
    db.flush()
    return r.epoch


def _owned(r, flow, worker, operation, epoch):
    _require((r.owner_flow, r.owner_worker, r.owner_operation, r.epoch) ==
             (flow, worker, operation, epoch), "resource_owner_mismatch")
    _require(flow in ("image", "video"), "resource_owner_mismatch")


def renew(db: Session, tenant: str, resource_id: str, flow: str, worker: str,
          operation: str, epoch: int, now: int, *, test_sqlite: bool = False) -> int:
    r = _lock(db, tenant, resource_id, test_sqlite)
    _owned(r, flow, worker, operation, epoch)
    _require(r.expires_at is not None and r.expires_at > now, "resource_lease_expired")
    r.expires_at = max(r.expires_at, now + TTL)
    db.flush()
    return r.expires_at


def release(db: Session, tenant: str, resource_id: str, flow: str, worker: str,
            operation: str, epoch: int, *, verified_idle: bool = False,
            test_sqlite: bool = False):
    """Trusted completion/recovery path; no raw worker flag may prove idle."""
    r = _lock(db, tenant, resource_id, test_sqlite)
    _owned(r, flow, worker, operation, epoch)
    _require(verified_idle is True, "resource_reconciliation_required")
    r.owner_flow = r.owner_worker = r.owner_operation = None
    r.expires_at = None
    db.flush()

@dataclass(frozen=True)
class BoundAccountLease:
    """Persist these fields beside the exact business operation/attempt."""
    account_id: str
    resource_id: str
    epoch: int
    binding_sha256: str

    def to_record(self):
        return {"accountId": self.account_id, "resourceId": self.resource_id,
                "resourceEpoch": self.epoch, "bindingSha256": self.binding_sha256}

    @classmethod
    def from_record(cls, record):
        _require(isinstance(record, dict) and
                 set(record) == {"accountId", "resourceId", "resourceEpoch", "bindingSha256"},
                 "gateway_account_lease_invalid")
        _require(all(isinstance(record[key], str) and _ID.fullmatch(record[key])
                     for key in ("accountId", "resourceId"))
                 and type(record["resourceEpoch"]) is int and record["resourceEpoch"] > 0
                 and isinstance(record["bindingSha256"], str)
                 and re.fullmatch(r"[a-f0-9]{64}", record["bindingSha256"]),
                 "gateway_account_lease_invalid")
        return cls(record["accountId"], record["resourceId"],
                   record["resourceEpoch"], record["bindingSha256"])


def reserve_bound_account(db: Session, tenant: str, worker: str, flow: str,
                          operation: str, now: int, *, environ,
                          test_sqlite: bool = False) -> BoundAccountLease:
    """Use the existing resource row as the sole cross-flow transaction fence.

    Called only after independent account-binding, drain and claim admission.
    The caller must pin the returned lease and commit it with its business
    claim in this SAME transaction. A missing or unverified shared row fails
    closed; no row creation, implicit binding, or expiry-based stealing.
    """
    from app.modules.muse_bridge.worker_accounts import (
        gateway_binding_for, WorkerAccountConfigError)
    try:
        binding = gateway_binding_for(environ, tenant, worker, flow)
    except WorkerAccountConfigError as exc:
        raise ResourceConflict("gateway_account_binding_invalid") from exc
    epoch = reserve(db, tenant, binding.resource_id, flow, worker, operation,
                    now, require_shared=True, test_sqlite=test_sqlite)
    return BoundAccountLease(binding.account_id, binding.resource_id, epoch,
                             binding.binding_sha256)


def require_bound_account(db: Session, tenant: str, worker: str, flow: str,
                          operation: str, lease: BoundAccountLease, now: int,
                          *, environ, test_sqlite: bool = False):
    """Validate a pinned grant on a child claim; never allocate another epoch.

    A changed binding blocks additional rendering. Trusted reconciliation of
    the original operation still uses the old pinned resource and exact owner.
    """
    from app.modules.muse_bridge.worker_accounts import (
        gateway_binding_for, WorkerAccountConfigError)
    try:
        binding = gateway_binding_for(environ, tenant, worker, flow)
    except WorkerAccountConfigError as exc:
        raise ResourceConflict("gateway_account_binding_invalid") from exc
    _require(isinstance(lease, BoundAccountLease)
             and (lease.account_id, lease.resource_id, lease.binding_sha256) ==
             (binding.account_id, binding.resource_id, binding.binding_sha256),
             "gateway_account_binding_changed")
    r = _lock(db, tenant, lease.resource_id, test_sqlite)
    _require(r.integration_verified and r.shared_with_video,
             "resource_integration_unverified")
    _owned(r, flow, worker, operation, lease.epoch)
    _require(r.expires_at is not None and r.expires_at > now,
             "resource_lease_expired")
    return r

# Server-owned pin in the existing command/job JSON. Do not copy it from
# request payloads or infer a new grant from a business lease.
ACCOUNT_LEASE_KEY = "gatewayAccountLease"


def _claim_binding(environ, tenant, worker, flow):
    from app.modules.muse_bridge.worker_accounts import (
        gateway_claim_binding, WorkerAccountConfigError, WORKER_IDS,
        SUPPORTED_POLICY_WORKER_IDS)
    try:
        binding = gateway_claim_binding(environ, tenant, worker, flow)
        # An additional authenticated Video identity never falls back to
        # the legacy unpinned claim protocol, including on config races.
        if (flow == "video" and worker in SUPPORTED_POLICY_WORKER_IDS
                and worker not in WORKER_IDS and binding is None):
            raise ResourceConflict("gateway_account_activation_required")
        return binding
    except WorkerAccountConfigError as exc:
        raise ResourceConflict("gateway_claim_activation_invalid") from exc


def _paired_cooldown_reason(db, tenant, binding, flow, now, environ):
    """Existing provider cooldowns, resolved by verified account binding.

    New grants and provider network calls use this check; no business
    heartbeat or receipt confirmation is blocked. Video's explicitly
    video-only daily budget does not block Image. Image reports an
    unclassified provider cooldown, so conservatively defer provider
    traffic on that account until the recorded deadline.
    """
    current = datetime.fromtimestamp(now, timezone.utc)
    from app.modules.muse_bridge.worker_failover import cooldown_status
    from app.modules.muse_bridge.worker_accounts import WorkerAccountConfigError
    try:
        status = cooldown_status(environ, binding.video_worker_id,
                                 now=current, read_only=True)
    except WorkerAccountConfigError:
        return "gateway_account_cooldown_unavailable"
    # A general provider 429 applies atomically to either flow. The Video
    # HTTP gate retains its existing video-only budget/review exception.
    if status["cooldownActive"] and status.get("reason") == "provider_rate_limit":
        return "gateway_account_cooldown"
    if binding.image_worker_id is None:
        return None
    from app.modules.processing.model import ProcessingJobModel as Job
    cd = Job.payload_json["poolCooldownUntil"][binding.image_worker_id].as_string()
    stamp = db.scalar(select(func.max(cd)).where(
        Job.tenant_id == tenant,
        Job.job_type == "cam_muse_image_worker_driven",
        Job.entity_type == "cam_muse_image"))
    if stamp is None:
        return None
    try:
        until = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        if until.tzinfo is None:
            raise ValueError("timezone missing")
    except (AttributeError, TypeError, ValueError):
        return "gateway_account_cooldown_unavailable"
    return "gateway_account_cooldown" if until > current else None


def reserve_claim_account(db, tenant, worker, flow, operation, now, *,
                          environ, previous=None, related=None, test_sqlite=False):
    """Reserve inside the existing business transaction, if activated.

    An old pin is not a license to transfer work to another account. Keep
    it until trusted reconciliation; the resource may not be stolen after
    a business lease expires or a retry changes its status.
    """
    binding = _claim_binding(environ, tenant, worker, flow)
    for prior in (previous, related):
        if prior is not None:
            old = BoundAccountLease.from_record(prior)
            _require(binding is not None and
                     (old.account_id, old.resource_id, old.binding_sha256) ==
                     (binding.account_id, binding.resource_id, binding.binding_sha256),
                     "gateway_account_reconciliation_required")
    if binding is None:
        return None
    def admission():
        reason = _paired_cooldown_reason(db, tenant, binding, flow, now, environ)
        if reason:
            raise ResourceConflict(reason)
    epoch = reserve(db, tenant, binding.resource_id, flow, worker, operation,
                    now, require_shared=True, test_sqlite=test_sqlite, _admission=admission)
    return BoundAccountLease(binding.account_id, binding.resource_id, epoch,
                             binding.binding_sha256).to_record()


def check_claim_account(db, tenant, worker, flow, operation, record, now, *,
                        environ, test_sqlite=False):
    """Require the parent's exact grant, not a second reservation."""
    binding = _claim_binding(environ, tenant, worker, flow)
    if record is None:
        _require(binding is None, "gateway_account_lease_required")
        return None
    lease = BoundAccountLease.from_record(record)
    _require(binding is not None and
             (lease.account_id, lease.resource_id, lease.binding_sha256) ==
             (binding.account_id, binding.resource_id, binding.binding_sha256),
             "gateway_account_binding_changed")
    row = _lock(db, tenant, lease.resource_id, test_sqlite)
    _require(row.integration_verified and row.shared_with_video,
             "resource_integration_unverified")
    _owned(row, flow, worker, operation, lease.epoch)
    _require(row.expires_at is not None and row.expires_at > now,
             "resource_lease_expired")
    return lease


def renew_claim_account(db, tenant, worker, flow, operation, record, now, *,
                        environ, test_sqlite=False):
    """A pinned business heartbeat renews the same epoch only.

    An unpinned in-flight legacy operation can finish draining. No new
    work is granted by this function, and expiry cannot resurrect a pin.
    """
    if record is None:
        return None
    lease = check_claim_account(db, tenant, worker, flow, operation, record,
                                now, environ=environ, test_sqlite=test_sqlite)
    return renew(db, tenant, lease.resource_id, flow, worker, operation,
                 lease.epoch, now, test_sqlite=test_sqlite)


def reject_unfenced_claim(tenant, worker, flow, *, environ):
    """Stop only new claims through a legacy receiver without shared pins."""
    _require(_claim_binding(environ, tenant, worker, flow) is None,
             "gateway_legacy_claim_disabled")


def claim_block_reason(db, tenant, worker, flow, now, *, environ):
    """Read-only capacity hint for the existing discovery loops.

    Never reserve or clear a resource here. The transaction in reserve()
    remains authoritative even if another flow claims after this read.
    An unactivated worker retains its existing scheduling contract.
    """
    binding = _claim_binding(environ, tenant, worker, flow)
    if binding is None:
        return None
    row = db.scalar(select(RenderResource).where(
        RenderResource.tenant_id == tenant,
        RenderResource.resource_id == binding.resource_id
    ).execution_options(populate_existing=True))
    if row is None:
        return "resource_unknown"
    if not row.integration_verified or not row.shared_with_video:
        return "resource_integration_unverified"
    if row.owner_flow is not None:
        return ("resource_busy" if row.expires_at is not None and row.expires_at > now
                else "resource_reconciliation_required")
    if any(v is not None for v in (row.owner_worker, row.owner_operation, row.expires_at)):
        return "resource_reconciliation_required"
    return _paired_cooldown_reason(db, tenant, binding, flow, now, environ)
