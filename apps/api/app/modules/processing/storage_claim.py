"""Generation-aware, row-locked lease checks for source storage jobs."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.domain.processing.handlers import ClaimedJob
from app.modules.processing.model import ProcessingJobModel
from app.modules.processing.repository import JobOwnershipError


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def is_storage_claim(claim: ClaimedJob) -> bool:
    return claim.job_type == "asset_store" and claim.entity_type == "asset_pipeline"


def validate_storage_claim(row, claim: ClaimedJob, now: datetime, *, allow_cancelled: bool = False) -> None:
    """Validate the immutable claim generation, not just the worker name."""
    if (
        not is_storage_claim(claim)
        or not claim.lease_owner
        or type(claim.attempt_count) is not int or claim.attempt_count < 1
        or claim.payload.get("pipeline_id") != claim.entity_id
        or row is None
        or row.id != claim.id
        or row.tenant_id != claim.tenant_id
        or row.job_type != claim.job_type
        or row.entity_type != claim.entity_type
        or row.entity_id != claim.entity_id
        or (row.payload_json or {}).get("pipeline_id") != claim.entity_id
        or row.status != "processing"
        or row.claimed_by != claim.lease_owner
        or row.attempt_count != claim.attempt_count
        or row.lease_expires_at is None
        or _aware(row.lease_expires_at) <= _aware(now)
        or (not allow_cancelled and row.cancellation_requested is not False)
    ):
        raise JobOwnershipError("Storage job claim is no longer current.")


def fence_storage_claim(session: Session, claim: ClaimedJob, *, allow_cancelled: bool = False) -> None:
    # Lock in the caller's transaction; never hold this lock across provider I/O.
    # Refresh the identity map and read the PostgreSQL clock AFTER lock acquisition.
    row = session.scalar(
        select(ProcessingJobModel).where(
            ProcessingJobModel.id == claim.id,
            ProcessingJobModel.tenant_id == claim.tenant_id,
        ).with_for_update().execution_options(populate_existing=True)
    )
    now = (
        session.scalar(select(func.clock_timestamp()))
        if session.get_bind().dialect.name == "postgresql"
        else datetime.now(timezone.utc)
    )
    validate_storage_claim(row, claim, now, allow_cancelled=allow_cancelled)
