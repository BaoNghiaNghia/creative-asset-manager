"""Narrow, idempotent projection of a persisted terminal image failure.

No source repair, no requeue, no provider calls, and no transaction commit.
The caller owns the finalized job row and the transaction boundary.
"""
from __future__ import annotations

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.modules.ai_metadata.model import AssetAiAnalysisModel
from app.modules.pipeline.model import AssetPipelineModel
from app.modules.pipeline.repository import AssetPipelineRepository
from app.modules.pipeline.state import PipelineState
from app.modules.processing.model import ProcessingJobModel


INVALID_IMAGE_CODE = "analysis_image_invalid"
TERMINAL_SOURCE_CODES = frozenset({
    "analysis_source_unavailable",
    "analysis_source_identity_mismatch",
    "analysis_source_identity_unverified",
})


def reconcile_terminal_invalid_image_pipeline(
    session: Session, job: ProcessingJobModel, *, apply: bool = True,
) -> bool:
    # Preserve the original operator CLI's exact invalid-image-only scope.
    if job.last_error_code != INVALID_IMAGE_CODE:
        return False
    return reconcile_terminal_analysis_pipeline(session, job, apply=apply)


def reconcile_terminal_analysis_pipeline(
    session: Session, job: ProcessingJobModel, *, apply: bool = True,
) -> bool:
    """Project only an allowlisted, matching, released terminal analysis job.

    Apply requires the caller to hold the job row lock (or have just flushed
    its final transition). Skip locked pipeline/analysis rows: competing work
    must win. A later exact-ID reconciliation can repair a skipped row.
    """
    payload = job.payload_json or {}
    analysis_id = payload.get("analysis_id")
    if (
        job.job_type != "asset_analyze"
        or job.entity_type != "asset_pipeline"
        or job.status != "failed"
        or job.last_error_code not in (TERMINAL_SOURCE_CODES | {INVALID_IMAGE_CODE})
        or job.cancellation_requested
        or job.concurrency_accounted
        or job.claimed_by is not None
        or job.claimed_at is not None
        or job.lease_expires_at is not None
        or job.completed_at is None
        or payload.get("pipeline_id") != job.entity_id
        or not isinstance(analysis_id, str)
        or not analysis_id
    ):
        return False

    pipeline_query = select(AssetPipelineModel).where(
        AssetPipelineModel.tenant_id == job.tenant_id,
        AssetPipelineModel.id == job.entity_id,
    ).execution_options(populate_existing=True)
    if apply:
        pipeline_query = pipeline_query.with_for_update(skip_locked=True)
    pipeline = session.scalar(pipeline_query)
    if (
        pipeline is None
        or pipeline.tenant_id != job.tenant_id
        or pipeline.id != job.entity_id
        or pipeline.analysis_id != analysis_id
        or not pipeline.asset_id
        or not pipeline.content_hash
        or pipeline.state not in {
            PipelineState.ANALYZING.value, PipelineState.ANALYSIS_PENDING.value
        }
        or pipeline.completed_at is not None
        or pipeline.last_error_code is not None
        or pipeline.failure_retryable is not None
    ):
        return False

    analysis_query = select(AssetAiAnalysisModel).where(
        AssetAiAnalysisModel.tenant_id == job.tenant_id,
        AssetAiAnalysisModel.id == analysis_id,
    ).execution_options(populate_existing=True)
    if apply:
        analysis_query = analysis_query.with_for_update(skip_locked=True)
    analysis = session.scalar(analysis_query)
    if (
        analysis is None
        or analysis.tenant_id != job.tenant_id
        or analysis.id != analysis_id
        or analysis.asset_id != pipeline.asset_id
        or analysis.content_hash != pipeline.content_hash
        or analysis.status != "failed"
        or analysis.failure_retryable is not False
        or analysis.last_error_code != job.last_error_code
        or analysis.claimed_by is not None
        or analysis.lease_expires_at is not None
        or analysis.completed_at is None
        or analysis.completed_at > job.completed_at
        or analysis.updated_at > job.completed_at
    ):
        return False

    competing_job = session.scalar(
        select(ProcessingJobModel.id).where(
            ProcessingJobModel.tenant_id == job.tenant_id,
            ProcessingJobModel.entity_type == job.entity_type,
            ProcessingJobModel.entity_id == job.entity_id,
            ProcessingJobModel.id != job.id,
            or_(
                ProcessingJobModel.status.in_(("pending", "retry", "processing")),
                and_(
                    ProcessingJobModel.job_type == "asset_analyze",
                    ProcessingJobModel.created_at >= job.created_at,
                ),
            ),
        ).limit(1)
    )
    if competing_job is not None:
        return False

    if apply:
        AssetPipelineRepository(session).record_failure(
            pipeline, "analysis", error_code=job.last_error_code,
            error_message=analysis.last_error_message or job.last_error_message
            or "Asset analysis input could not be verified.",
            retryable=False,
        )
    return True