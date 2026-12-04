"""Bounded search-failed recovery for an authorized application transaction.

No index writes or cleanup here. The normal pipeline worker owns indexing and
completion. Callers must provide an explicit, reviewed pipeline allowlist.
Preview is the default; the caller owns commit/rollback.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.modules.ai_metadata.model import AssetAiAnalysisModel
from app.modules.pipeline.model import AssetPipelineModel
from app.modules.pipeline.repository import AssetPipelineRepository
from app.modules.pipeline.service import PRIORITY_FOR_JOB, PROVIDER_FOR_JOB
from app.modules.pipeline.state import PipelineState
from app.modules.processing.model import ProcessingJobModel
from app.modules.processing.repository import ProcessingRepository
from app.modules.processing_policy.model import TenantProcessingPolicyModel, TenantProviderPolicyModel

MAX_BATCH = 2
ACTIVE_STATUSES = ("pending", "retry", "processing")
PARKED_CUTOFF = datetime(2098, 12, 31, tzinfo=timezone.utc)
HISTORICAL_ERRORS = frozenset({"ElasticsearchV3RequestError", "lease_expired"})


@dataclass(frozen=True, slots=True)
class RecoveryReceipt:
    pipeline_id: str
    outcome: str
    job_id: str | None = None


def _projection_matches(pipeline, analysis) -> bool:
    return bool(
        analysis is not None
        and analysis.tenant_id == pipeline.tenant_id
        and analysis.asset_id == pipeline.asset_id
        and analysis.id == pipeline.analysis_id
        and pipeline.content_hash
        and analysis.content_hash == pipeline.content_hash
        and analysis.status == "completed"
        and analysis.completed_at is not None
        and not analysis.validation_errors_json
        and isinstance(analysis.search_projection, dict)
        and analysis.search_projection
        and pipeline.projection_checksum
        and pipeline.projection_version
        and pipeline.projection_checksum == analysis.projection_checksum
        and pipeline.projection_version == analysis.search_projection_version
        and (
            pipeline.indexed_projection_checksum != analysis.projection_checksum
            or pipeline.indexed_projection_version != analysis.search_projection_version
        )
    )


def _recovery_key(pipeline) -> str:
    return (
        f"pipeline:{pipeline.id}:asset_index:search-failed-recovery-v1:"
        f"{pipeline.analysis_id}:{pipeline.projection_version}:{pipeline.projection_checksum}"
    )


def queue_search_failed_recovery(
    session: Session,
    settings: Settings,
    *,
    tenant_id: str,
    pipeline_ids: tuple[str, ...],
    apply: bool = False,
) -> tuple[RecoveryReceipt, ...]:
    if (
        not tenant_id or not 1 <= len(pipeline_ids) <= MAX_BATCH
        or len(set(pipeline_ids)) != len(pipeline_ids)
        or any(not value for value in pipeline_ids)
    ):
        raise ValueError("explicit unique pipeline allowlist of one or two IDs required")
    # Initial recovery path deliberately excludes alternate index generations,
    # active-analysis governance and sidecar scheduling. Do not override flags.
    if (
        not settings.PROCESSING_JOBS_ENABLED or not settings.SEARCH_V3_ENABLED
        or settings.DETERMINISTIC_ACTIVE_ANALYSIS_ENABLED
        or settings.DRIVE_METADATA_SIDECAR_ENABLED
    ):
        raise RuntimeError("production recovery settings not supported")
    policy = session.get(TenantProcessingPolicyModel, tenant_id)
    if (
        policy is None or not policy.pipeline_enabled or policy.processing_paused
        or not policy.search_v2_enabled
    ):
        raise RuntimeError("tenant pipeline or search disabled")
    provider = session.scalar(select(TenantProviderPolicyModel).where(
        TenantProviderPolicyModel.tenant_id == tenant_id,
        TenantProviderPolicyModel.provider_key == "elasticsearch",
        TenantProviderPolicyModel.provider_scope == "search",
    ))
    if provider is not None and (
        not provider.processing_enabled or provider.processing_paused or provider.emergency_stop
    ):
        raise RuntimeError("provider search disabled")
    pipelines = AssetPipelineRepository(session)
    jobs = ProcessingRepository(session)
    receipts: list[RecoveryReceipt] = []
    seen_assets: set[str] = set()
    J = ProcessingJobModel
    A = AssetAiAnalysisModel
    for pipeline_id in sorted(pipeline_ids):
        p = pipelines.get(tenant_id, pipeline_id, for_update=apply)
        if (
            p is None or p.state != PipelineState.SEARCH_FAILED.value
            or p.last_error_code != "ElasticsearchV3RequestError"
            or p.failure_retryable is not True or not p.asset_id or not p.analysis_id
        ):
            receipts.append(RecoveryReceipt(pipeline_id, "not_retryable_search_failure"))
            continue
        if p.asset_id in seen_assets:
            receipts.append(RecoveryReceipt(pipeline_id, "duplicate_asset_in_batch"))
            continue
        seen_assets.add(p.asset_id)
        a = session.get(A, p.analysis_id)
        if not _projection_matches(p, a):
            receipts.append(RecoveryReceipt(pipeline_id, "projection_not_verified"))
            continue
        key = _recovery_key(p)
        prior_recovery = jobs.get_job_by_key(tenant_id, key)
        if prior_recovery is not None:
            receipts.append(RecoveryReceipt(pipeline_id, "already_attempted", prior_recovery.id))
            continue
        previous = session.scalar(select(J).where(
            J.tenant_id == tenant_id, J.entity_id == p.id,
            J.entity_type == "asset_pipeline", J.job_type == "asset_index",
        ).order_by(J.created_at.desc(), J.id.desc()).limit(1))
        payload = previous.payload_json if previous is not None else None
        if (
            previous is None or previous.status != "failed"
            or previous.last_error_code not in HISTORICAL_ERRORS
            or not isinstance(payload, dict) or payload.get("pipeline_id") != p.id
            or payload.get("analysis_id") not in (None, p.analysis_id)
        ):
            receipts.append(RecoveryReceipt(pipeline_id, "historical_job_not_verified"))
            continue
        newer = session.scalar(select(A.id).where(
            A.tenant_id == tenant_id, A.asset_id == p.asset_id,
            A.id != a.id, A.status == "completed", A.completed_at >= a.completed_at,
        ).limit(1))
        if newer is not None:
            receipts.append(RecoveryReceipt(pipeline_id, "newer_analysis_present"))
            continue
        # Ignore only the two known, deliberately parked legacy indexing queues.
        # Leave their rows and timestamps completely unchanged.
        parked = and_(
            J.entity_type == "asset", J.entity_id == p.asset_id,
            J.job_type.in_(("search_index_sync", "visual_index_sync")),
            J.status == "pending", J.next_attempt_at >= PARKED_CUTOFF,
        )
        identities = tuple(dict.fromkeys(
            value for value in (p.id, p.asset_id, p.analysis_id, p.source_asset_id, p.origin_id) if value
        ))
        active = session.scalar(select(J.id).where(
            J.tenant_id == tenant_id, J.entity_id.in_(identities),
            J.status.in_(ACTIVE_STATUSES), ~parked,
        ).limit(1))
        if active is not None:
            receipts.append(RecoveryReceipt(pipeline_id, "active_related_job"))
            continue
        if not apply:
            receipts.append(RecoveryReceipt(pipeline_id, "eligible"))
            continue
        provider_key, provider_scope = PROVIDER_FOR_JOB["asset_index"]
        job, created = jobs.create_job_once(
            tenant_id=tenant_id, job_type="asset_index", entity_type="asset_pipeline",
            entity_id=p.id, idempotency_key=key, max_attempts=1,
            priority=PRIORITY_FOR_JOB["asset_index"],
            provider_key=provider_key, provider_scope=provider_scope,
            payload={
                "pipeline_id": p.id, "correlation_id": p.correlation_id,
                "analysis_id": p.analysis_id, "recovery": "search-failed-v1",
            },
        )
        if not created:
            receipts.append(RecoveryReceipt(pipeline_id, "already_attempted", job.id))
            continue
        pipelines.transition(p, PipelineState.SEARCH_PENDING)
        receipts.append(RecoveryReceipt(pipeline_id, "queued", job.id))
    return tuple(receipts)
