from __future__ import annotations

import logging
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.domain.processing.types import JobStatus
from app.domain.providers.contracts import AssetStorageProvider, DeleteStoredAssetInput, StorageProviderError
from app.modules.ai_batch.model import AiBatchItemModel, AiBatchJobModel, BATCH_TERMINAL_STATUSES, ITEM_TERMINAL_STATUSES
from app.modules.ai_metadata.model import AssetAiAnalysisModel
from app.modules.image_generation.model import ImageGenerationRunModel
from app.modules.pipeline.model import AssetPipelineModel
from app.modules.pipeline.state import PipelineState
from app.modules.processing.model import ProcessingJobModel
from app.modules.storage.model import AssetStorageObjectModel
from app.modules.storage.repository import ManagedStorageRepository

logger = logging.getLogger("cam.managed_storage_cleanup")
UTC = timezone.utc
ACTIVE_ANALYSIS_STATES = frozenset({"pending", "running", "budget_blocked"})
ACTIVE_JOB_STATES = frozenset({JobStatus.PENDING.value, JobStatus.PROCESSING.value, JobStatus.RETRY.value})


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class ManagedStorageCleanupResult:
    selected: int = 0
    eligible: int = 0
    eligible_completed: int = 0
    eligible_failed: int = 0
    deleted: int = 0
    already_missing: int = 0
    skipped_active: int = 0
    skipped_not_ready: int = 0
    failed: int = 0
    capacity_pressure: int = 0

    def document(self) -> dict[str, int]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class _CleanupItemResult:
    # The locked eligibility decision and the execution outcome are distinct.
    # Dry runs have an eligibility decision but no deletion outcome.
    eligibility: str | None = None
    outcome: str | None = None


class ManagedStorageCleanupService:
    """Safely removes only expired Creative AI managed-storage binaries."""

    def __init__(
        self,
        session_factory: Callable[[], Session],
        settings: Settings,
        provider: AssetStorageProvider,
    ) -> None:
        self.session_factory = session_factory
        self.settings = settings
        self.provider = provider

    async def execute(
        self,
        *,
        tenant_id: str | None = None,
        limit: int | None = None,
        dry_run: bool = False,
        now: datetime | None = None,
    ) -> ManagedStorageCleanupResult:
        bounded = min(
            max(1, limit or self.settings.MANAGED_STORAGE_CLEANUP_BATCH_SIZE),
            self.settings.MANAGED_STORAGE_CLEANUP_MAX_ITEMS_PER_RUN,
        )
        current = now or datetime.now(UTC)
        active_folder_id = str(
            self.settings.GOOGLE_MANAGED_STORAGE_ROOT_FOLDER_ID or ""
        ).strip()
        if not active_folder_id:
            return ManagedStorageCleanupResult()
        with self.session_factory() as session:
            repository = ManagedStorageRepository(session)
            candidate_ids = repository.list_cleanup_candidate_ids(
                tenant_id=tenant_id, remote_folder_id=active_folder_id, limit=bounded,
                prefilter_terminal_analysis=True,
            )
            maximum = self.settings.MANAGED_STORAGE_STAGING_MAX_BYTES
            used = repository.staging_bytes_used(remote_folder_id=active_folder_id)
            # Enter emergency retention bypass before the hard 10 GiB admission
            # ceiling is reached. Otherwise new asset_store jobs are rejected at
            # the ceiling while cleanup still waits for normal retention, which
            # can deadlock the staging pipeline near 100% utilization.
            capacity_pressure = (
                maximum > 0
                and used * 100
                >= maximum * self.settings.MANAGED_STORAGE_CLEANUP_CRITICAL_PERCENT
            )
        result = ManagedStorageCleanupResult(
            selected=len(candidate_ids), capacity_pressure=int(capacity_pressure)
        )
        for storage_id in candidate_ids:
            outcome = await self._process_one(
                storage_id,
                dry_run=dry_run,
                now=current,
                force_completed_cleanup=capacity_pressure,
            )
            values = result.document()
            if outcome.eligibility is not None:
                values[outcome.eligibility] += 1
                values["eligible"] += 1
            if outcome.outcome is not None:
                values[outcome.outcome] += 1
            result = ManagedStorageCleanupResult(**values)
        return result

    async def _process_one(
        self,
        storage_id: str,
        *,
        dry_run: bool,
        now: datetime,
        force_completed_cleanup: bool,
    ) -> _CleanupItemResult:
        eligibility = None
        with self.session_factory() as session:
            try:
                record = ManagedStorageRepository(session).get_for_cleanup(storage_id)
                active_folder_id = str(
                    self.settings.GOOGLE_MANAGED_STORAGE_ROOT_FOLDER_ID or ""
                ).strip()
                if (record is None or record.status != "stored"
                        or not record.remote_file_id
                        or record.remote_folder_id != active_folder_id):
                    session.rollback()
                    return _CleanupItemResult(outcome="skipped_not_ready")
                decision = self._eligibility(
                    session, record, now, force_completed_cleanup=force_completed_cleanup
                )
                if decision not in {"eligible_completed", "eligible_failed"}:
                    if dry_run:
                        session.rollback()
                    else:
                        # Rotate checked rows so they cannot starve eligible backlog.
                        record.updated_at = now
                        session.commit()
                    return _CleanupItemResult(outcome=decision)
                eligibility = decision
                if dry_run:
                    session.rollback()
                    return _CleanupItemResult(eligibility=eligibility)
                try:
                    await self.provider.delete_asset(
                        DeleteStoredAssetInput(
                            tenant_id=record.tenant_id,
                            asset_id=record.asset_id,
                            remote_file_id=record.remote_file_id,
                        )
                    )
                    remote_missing = False
                except StorageProviderError as exc:
                    if exc.code == "managed_storage_object_missing" or exc.status_code == 404:
                        remote_missing = True
                    else:
                        session.rollback()
                        logger.warning(
                            "managed_storage_cleanup_failed",
                            extra={
                                "tenant_id": record.tenant_id,
                                "asset_id": record.asset_id,
                                "storage_provider": record.storage_provider,
                                "error_code": exc.code,
                                "retryable": exc.retryable,
                            },
                        )
                        return _CleanupItemResult(eligibility=eligibility, outcome="failed")
                # The record is still locked; eligibility was checked directly before remote delete.
                ManagedStorageRepository(session).delete_record(record)
                session.commit()
                logger.info(
                    "managed_storage_cleanup_remote_missing" if remote_missing else "managed_storage_cleanup_deleted",
                    extra={
                        "tenant_id": record.tenant_id,
                        "asset_id": record.asset_id,
                        "storage_provider": record.storage_provider,
                        "reason": decision,
                    },
                )
                return _CleanupItemResult(
                    eligibility=eligibility,
                    outcome="already_missing" if remote_missing else "deleted",
                )
            except Exception:
                session.rollback()
                logger.exception("managed_storage_cleanup_failed", extra={"storage_id": storage_id})
                return _CleanupItemResult(eligibility=eligibility, outcome="failed")

    def _eligibility(
        self,
        session: Session,
        record: AssetStorageObjectModel,
        now: datetime,
        *,
        force_completed_cleanup: bool = False,
    ) -> str:
        # Cleanup only needs lifecycle metadata. Avoid materializing analysis JSON
        # and search projections for each candidate in the bounded cleanup sweep.
        analyses = tuple(session.execute(select(
            AssetAiAnalysisModel.id,
            AssetAiAnalysisModel.status,
            AssetAiAnalysisModel.failure_retryable,
            AssetAiAnalysisModel.completed_at,
        ).where(
            AssetAiAnalysisModel.tenant_id == record.tenant_id,
            AssetAiAnalysisModel.asset_id == record.asset_id,
            AssetAiAnalysisModel.content_hash == record.content_hash,
        )))
        if any(
            analysis.status in ACTIVE_ANALYSIS_STATES
            or (analysis.status == "failed" and bool(analysis.failure_retryable))
            for analysis in analyses
        ):
            return "skipped_active"
        analysis_ids = tuple(analysis.id for analysis in analyses)
        if self._has_active_jobs(session, record, analysis_ids):
            return "skipped_active"
        if self._has_active_batch(session, record, analysis_ids):
            return "skipped_active"
        if record.stored_at is None:
            return "skipped_not_ready"
        # Later idempotent staging uploads may follow a completed AI analysis.
        # Only a fully completed pipeline permits reclaiming that binary.
        # Keep pipeline and generation-output reference checks in one statement
        # and snapshot, without reading payloads or introducing another query.
        pipeline = select(AssetPipelineModel.id).where(
            AssetPipelineModel.tenant_id == record.tenant_id,
            AssetPipelineModel.asset_id == record.asset_id,
        )
        generation_output = select(ImageGenerationRunModel.id).where(
            ImageGenerationRunModel.tenant_id == record.tenant_id,
            ImageGenerationRunModel.output_asset_id == record.asset_id,
        )
        complete, incomplete, generated_output = session.execute(select(
            pipeline.where(AssetPipelineModel.state == PipelineState.COMPLETED.value).exists(),
            pipeline.where(AssetPipelineModel.state != PipelineState.COMPLETED.value).exists(),
            generation_output.exists(),
        )).one()
        # Image generation may reuse an asset by content hash. A committed
        # output reference protects its only stored binary, even when an
        # independent AI analysis of that asset has completed. Never override
        # this protection under capacity pressure. Do not migrate storage here.
        if generated_output:
            return "skipped_not_ready"
        prior_completion_safe = complete and not incomplete
        relevant = tuple(
            analysis for analysis in analyses
            if analysis.completed_at is not None and (
                _utc(analysis.completed_at) >= _utc(record.stored_at)
                or prior_completion_safe
            )
        )
        completed = tuple(analysis for analysis in relevant if analysis.status == "completed")
        if completed and (
            force_completed_cleanup
            or max(_utc(value.completed_at) for value in completed) <= now - timedelta(
                hours=self.settings.MANAGED_STORAGE_COMPLETED_RETENTION_HOURS
            )
        ):
            return "eligible_completed"
        failed = tuple(
            analysis for analysis in relevant
            if analysis.status == "failed" and not bool(analysis.failure_retryable)
        )
        if failed and max(_utc(value.completed_at) for value in failed) <= now - timedelta(
            hours=self.settings.MANAGED_STORAGE_FAILED_RETENTION_HOURS
        ):
            return "eligible_failed"
        return "skipped_not_ready"

    @staticmethod
    def _has_active_jobs(
        session: Session,
        record: AssetStorageObjectModel,
        analysis_ids: tuple[str, ...],
    ) -> bool:
        active_pipeline_ids = tuple(session.scalars(select(AssetPipelineModel.id).where(
            AssetPipelineModel.tenant_id == record.tenant_id,
            AssetPipelineModel.asset_id == record.asset_id,
            AssetPipelineModel.state != PipelineState.COMPLETED.value,
        )))
        # Pipeline-attached jobs protect staging only while that pipeline is
        # incomplete. A completed pipeline has durably finished every stage
        # that consumes the managed binary, so a legacy/index retry cannot
        # retain the temporary object indefinitely. Direct asset and analysis
        # jobs remain protective regardless of pipeline completion.
        identities = (record.asset_id, *analysis_ids, *active_pipeline_ids)
        job_filters = (
            ProcessingJobModel.tenant_id == record.tenant_id,
            ProcessingJobModel.entity_id.in_(identities),
            ProcessingJobModel.status.in_(ACTIVE_JOB_STATES),
        )
        # Any matching active job protects an incomplete pipeline. Fetch at
        # most one scalar, rather than loading every job and its JSON payload.
        if active_pipeline_ids:
            return session.scalar(
                select(ProcessingJobModel.id).where(*job_filters).limit(1)
            ) is not None

        # For assets without incomplete pipelines, inspect only the metadata
        # needed for the existing completed-pipeline indexing exceptions.
        jobs = tuple(session.execute(select(
            ProcessingJobModel.entity_id,
            ProcessingJobModel.entity_type,
            ProcessingJobModel.job_type,
            ProcessingJobModel.status,
            ProcessingJobModel.next_attempt_at,
        ).where(*job_filters)))
        if not jobs:
            return False
        completed_pipeline_exists = (
            session.scalar(select(AssetPipelineModel.id).where(
                AssetPipelineModel.tenant_id == record.tenant_id,
                AssetPipelineModel.asset_id == record.asset_id,
                AssetPipelineModel.state == PipelineState.COMPLETED.value,
            ).limit(1)) is not None
        )
        return any(
            not (
                completed_pipeline_exists
                and job.entity_id == record.asset_id
                and job.entity_type == "asset"
                and (
                    job.job_type == "visual_index_sync"
                    or (
                        # These legacy search-index repair jobs were
                        # intentionally parked until 2099 during the index
                        # migration. They only read search metadata, not the
                        # managed image binary, and cannot keep completed
                        # staging objects alive indefinitely.
                        job.job_type == "search_index_sync"
                        and job.status == JobStatus.PENDING.value
                        and job.next_attempt_at is not None
                        # Midnight 2099 in UTC+07 is Dec 31 2098 UTC.
                        # Comparing UTC.year incorrectly leaves those
                        # intentionally parked jobs protecting staging.
                        and _utc(job.next_attempt_at)
                        >= datetime(2098, 12, 31, tzinfo=UTC)
                    )
                )
            )
            for job in jobs
        )

    @staticmethod
    def _has_active_batch(
        session: Session,
        record: AssetStorageObjectModel,
        analysis_ids: tuple[str, ...],
    ) -> bool:
        if not analysis_ids:
            return False
        return session.scalar(
            select(AiBatchItemModel.id)
            .join(AiBatchJobModel, AiBatchJobModel.id == AiBatchItemModel.batch_job_id)
            .where(
                AiBatchItemModel.tenant_id == record.tenant_id,
                AiBatchItemModel.analysis_id.in_(analysis_ids),
                (
                    ~AiBatchItemModel.status.in_(ITEM_TERMINAL_STATUSES)
                    | ~AiBatchJobModel.status.in_(BATCH_TERMINAL_STATUSES)
                ),
            ).limit(1)
        ) is not None