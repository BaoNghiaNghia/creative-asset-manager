from __future__ import annotations

from datetime import datetime
from typing import Any, Mapping

from app.modules.processing.model import OutboxEventModel, ProcessingJobModel
from app.modules.processing.repository import ProcessingRepository


class ProcessingJobService:
    """Transaction boundary for worker state transitions."""

    def __init__(self, repository: ProcessingRepository):
        self.repository = repository

    def enqueue_job(self, **kwargs: Any) -> ProcessingJobModel:
        job = self.repository.create_job(**kwargs)
        self.repository.session.commit()
        return job

    def enqueue_job_with_outbox(
        self,
        *,
        job: Mapping[str, Any],
        event: Mapping[str, Any],
    ) -> tuple[ProcessingJobModel, OutboxEventModel]:
        queued_job = self.repository.create_job(**job)
        outbox_event = self.repository.create_outbox_event(**event)
        self.repository.session.commit()
        return queued_job, outbox_event

    def claim_next(
        self, *, worker_id: str, lease_seconds: int, now: datetime | None = None,
        enforce_tenant_policy: bool = False,
        allowed_job_types: tuple[str, ...] | None = None,
        preferred_job_types: tuple[str, ...] = (),
        worker_role: str = "all",
    ) -> ProcessingJobModel | None:
        job = self.repository.claim_next_job(
            worker_id=worker_id, lease_seconds=lease_seconds, now=now,
            enforce_tenant_policy=enforce_tenant_policy,
            allowed_job_types=allowed_job_types or (),
            preferred_job_types=preferred_job_types,
            worker_role=worker_role,
        )
        self.repository.session.commit()
        return job

    def complete(self, *, job_id: str, worker_id: str) -> ProcessingJobModel:
        job = self.repository.complete_job(job_id=job_id, worker_id=worker_id)
        self.repository.session.commit()
        return job

    def fail(
        self,
        *,
        job_id: str,
        worker_id: str,
        error_code: str,
        error_message: str,
    ) -> ProcessingJobModel:
        job = self.repository.fail_job(
            job_id=job_id,
            worker_id=worker_id,
            error_code=error_code,
            error_message=error_message,
        )
        self.repository.session.commit()
        return job

    def renew_lease(
        self, *, job_id: str, worker_id: str, lease_seconds: int
    ) -> ProcessingJobModel:
        job = self.repository.renew_job_lease(
            job_id=job_id,
            worker_id=worker_id,
            lease_seconds=lease_seconds,
        )
        self.repository.session.commit()
        return job

    def fail_non_retryable(
        self,
        *,
        job_id: str,
        worker_id: str,
        error_code: str,
        error_message: str,
    ) -> ProcessingJobModel:
        job = self.repository.fail_job_non_retryable(
            job_id=job_id,
            worker_id=worker_id,
            error_code=error_code,
            error_message=error_message,
        )
        # The repository flushed the owned job's terminal transition. Project
        # only independently persisted, identity-matched allowlisted analysis
        # failures before committing that same transaction.
        if job.job_type == "asset_analyze" and job.last_error_code == "analysis_image_invalid":
            from app.modules.pipeline.terminal_analysis import (
                reconcile_terminal_invalid_image_pipeline,
            )

            reconcile_terminal_invalid_image_pipeline(self.repository.session, job)
        elif job.job_type == "asset_analyze":
            from app.modules.pipeline.terminal_analysis import (
                TERMINAL_SOURCE_CODES, reconcile_terminal_analysis_pipeline,
            )

            if job.last_error_code in TERMINAL_SOURCE_CODES:
                reconcile_terminal_analysis_pipeline(self.repository.session, job)
        self.repository.session.commit()
        return job

    def release(
        self,
        *,
        job_id: str,
        worker_id: str,
        error_code: str = "worker_interrupted",
        error_message: str = "Worker released the job during shutdown.",
    ) -> ProcessingJobModel:
        job = self.repository.release_job(
            job_id=job_id,
            worker_id=worker_id,
            error_code=error_code,
            error_message=error_message,
        )
        self.repository.session.commit()
        return job

    def defer(
        self,
        *,
        job_id: str,
        worker_id: str,
        retry_at: datetime,
        reason_code: str,
        reason_message: str,
    ) -> ProcessingJobModel:
        job = self.repository.defer_job(
            job_id=job_id,
            worker_id=worker_id,
            retry_at=retry_at,
            reason_code=reason_code,
            reason_message=reason_message,
        )
        self.repository.session.commit()
        return job