"""One-shot, reviewed hierarchy-only search recovery after a failed V1 attempt.

This is deliberately separate from V1. Never reset an old job, reopen a
parked queue, write Elasticsearch, or transition a pipeline to completed.
The caller owns the PostgreSQL transaction and advisory lock.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from typing import Mapping
from uuid import UUID


MARKER = "search-failed-recovery-v2-canary"
HIERARCHY = frozenset({"parent_id", "ancestor_ids"})
HISTORICAL_MESSAGE = "bulk indexing failed for 1 item(s)"


@dataclass(frozen=True, slots=True)
class CanaryReceipt:
    pipeline_id: str
    outcome: str
    job_id: str | None = None
    review_token: str | None = None


def canonical_uuid(value):
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except (ValueError, TypeError):
        return False


def prior_matches(prior, pipeline, prior_id):
    """Only the exact, released and exhausted historical V1 failure."""
    payload = getattr(prior, "payload_json", None)
    return bool(
        prior is not None and prior.id == prior_id
        and prior.tenant_id == pipeline.tenant_id
        and prior.entity_id == pipeline.id and prior.entity_type == "asset_pipeline"
        and prior.job_type == "asset_index" and prior.status == "failed"
        and prior.attempt_count == prior.max_attempts == 1
        and prior.last_error_code == "ElasticsearchV3RequestError"
        and prior.last_error_message == HISTORICAL_MESSAGE
        and prior.completed_at is not None
        and prior.claimed_by is None and prior.claimed_at is None
        and prior.lease_expires_at is None
        and prior.concurrency_accounted is False
        and prior.cancellation_requested is False
        and isinstance(payload, dict) and payload.get("recovery") == "search-failed-v1"
        and payload.get("pipeline_id") == pipeline.id
        and payload.get("analysis_id") == pipeline.analysis_id
    )


def hierarchy_review(*, tenant_id, asset_id, pipeline_id, prior_id,
                     projection_checksum, release, expected, hit):
    """Bind review to exact current documents and Elasticsearch revision.

    Return no document values. A hash is evidence binding, not authorization.
    """
    if not isinstance(expected, Mapping) or not isinstance(hit, Mapping):
        return None
    actual = hit.get("_source")
    if not isinstance(actual, Mapping) or hit.get("found") is not True:
        return None
    if (expected.get("tenant_id") != tenant_id or actual.get("tenant_id") != tenant_id
            or expected.get("asset_id") != asset_id or actual.get("asset_id") != asset_id
            or hit.get("_id") != asset_id):
        return None
    seq, term = hit.get("_seq_no"), hit.get("_primary_term")
    index = hit.get("_index")
    if (type(seq) is not int or seq < 0 or type(term) is not int or term < 1
            or not isinstance(index, str) or not index):
        return None
    missing = object()
    difference = {k for k in expected.keys() | actual.keys()
                  if expected.get(k, missing) != actual.get(k, missing)}
    if not difference or not difference <= HIERARCHY:
        return None
    # Require valid keyword shapes and bound the only fields that will differ.
    def valid_keyword(value):
        return isinstance(value, str) and len(value.encode("utf-8")) <= 32766
    if (not valid_keyword(expected.get("parent_id"))
            or not isinstance(expected.get("ancestor_ids"), list)
            or len(expected["ancestor_ids"]) > 1024
            or not all(valid_keyword(v) for v in expected["ancestor_ids"])):
        return None
    evidence = {"schema": MARKER, "tenant": tenant_id, "asset": asset_id,
                "pipeline": pipeline_id, "prior": prior_id,
                "projection": projection_checksum, "release": release,
                "index": index, "seq": seq, "term": term,
                "expected": dict(expected), "actual": dict(actual)}
    return hashlib.sha256(json.dumps(evidence, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def queue_reviewed_canary(session, settings, *, tenant_id, pipeline_id, prior_id,
                          release, read_index_document, review_token=None, apply=False):
    """Return one receipt; use the normal repository/state machine.

    Caller must hold the shared tenant recovery advisory lock for apply.
    The live worker, not this operator, performs indexing and completion.
    """
    if not all(canonical_uuid(v) for v in (pipeline_id, prior_id)):
        raise ValueError("one explicit canonical pipeline and V1 job ID required")
    if not tenant_id or len(release) != 40 or any(c not in "0123456789abcdef" for c in release):
        raise ValueError("tenant and pinned release required")
    if apply and (not isinstance(review_token, str) or len(review_token) != 64):
        raise ValueError("fresh preview token required")
    from sqlalchemy import and_, select
    from app.modules.ai_metadata.model import AssetAiAnalysisModel as A
    from app.modules.pipeline.repository import AssetPipelineRepository
    from app.modules.pipeline.search_failed_recovery import _projection_matches, _recovery_key
    from app.modules.pipeline.service import PRIORITY_FOR_JOB, PROVIDER_FOR_JOB
    from app.modules.pipeline.state import PipelineState
    from app.modules.processing.model import ProcessingJobModel as J
    from app.modules.processing.repository import ProcessingRepository
    from app.modules.processing_policy.model import TenantProcessingPolicyModel, TenantProviderPolicyModel
    from app.modules.search.index_types import build_search_index_document
    from app.modules.search.source_index import SearchSourceIndexResolver
    from dataclasses import asdict

    def deny(reason, job_id=None):
        return CanaryReceipt(pipeline_id, reason, job_id)

    if (not settings.PROCESSING_JOBS_ENABLED or not settings.SEARCH_V3_ENABLED
            or settings.DETERMINISTIC_ACTIVE_ANALYSIS_ENABLED
            or settings.DRIVE_METADATA_SIDECAR_ENABLED):
        return deny("unsupported_settings")
    policy = session.get(TenantProcessingPolicyModel, tenant_id)
    if not policy or not policy.pipeline_enabled or policy.processing_paused or not policy.search_v2_enabled:
        return deny("tenant_disabled")
    provider = session.scalar(select(TenantProviderPolicyModel).where(
        TenantProviderPolicyModel.tenant_id == tenant_id,
        TenantProviderPolicyModel.provider_key == "elasticsearch",
        TenantProviderPolicyModel.provider_scope == "search"))
    if provider is not None and (not provider.processing_enabled or provider.processing_paused or provider.emergency_stop):
        return deny("provider_disabled")
    pipelines, jobs = AssetPipelineRepository(session), ProcessingRepository(session)
    p = pipelines.get(tenant_id, pipeline_id, for_update=apply)
    if (p is None or p.state != PipelineState.SEARCH_FAILED.value
            or p.last_error_code != "ElasticsearchV3RequestError"
            or p.failure_retryable is not True or not p.analysis_id or not canonical_uuid(p.asset_id)):
        return deny("not_retryable_search_failure")
    a = session.get(A, p.analysis_id)
    if not _projection_matches(p, a):
        return deny("projection_not_verified")
    # A stable, single-use key for the pipeline, even if its projection changes.
    key = f"pipeline:{p.id}:asset_index:{MARKER}"
    old_canary = jobs.get_job_by_key(tenant_id, key)
    if old_canary is not None:
        return deny("canary_already_attempted", old_canary.id)
    # No simultaneous canaries and no further canary after any failure.
    outstanding = session.scalar(select(J.id).where(
        J.tenant_id == tenant_id, J.job_type == "asset_index",
        J.idempotency_key.like(f"%:{MARKER}"), J.status != "completed").limit(1))
    if outstanding is not None:
        return deny("previous_canary_not_completed")
    prior = jobs.get_job_by_key(tenant_id, _recovery_key(p))
    if not prior_matches(prior, p, prior_id):
        return deny("prior_failure_not_verified")
    latest = session.scalar(select(J.id).where(
        J.tenant_id == tenant_id, J.entity_id == p.id,
        J.entity_type == "asset_pipeline", J.job_type == "asset_index",
    ).order_by(J.created_at.desc(), J.id.desc()).limit(1))
    if latest != prior_id:
        return deny("prior_not_latest")
    newer = session.scalar(select(A.id).where(
        A.tenant_id == tenant_id, A.asset_id == p.asset_id, A.id != a.id,
        A.status == "completed", A.completed_at >= a.completed_at).limit(1))
    if newer is not None:
        return deny("newer_analysis_present")
    parked = and_(J.entity_type == "asset", J.entity_id == p.asset_id,
        J.job_type.in_(("search_index_sync", "visual_index_sync")), J.status == "pending",
        J.next_attempt_at >= datetime(2098, 12, 31, tzinfo=timezone.utc))
    identities = tuple(dict.fromkeys(v for v in
        (p.id, p.asset_id, p.analysis_id, p.source_asset_id, p.origin_id) if v))
    active = session.scalar(select(J.id).where(
        J.tenant_id == tenant_id, J.entity_id.in_(identities),
        J.status.in_(("pending", "retry", "processing")), ~parked).limit(1))
    if active is not None:
        return deny("active_related_job")
    expected = build_search_index_document(a, **asdict(
        SearchSourceIndexResolver(session, point_lookup=True).for_asset(
            tenant_id=tenant_id, asset_id=p.asset_id))).to_document()
    token = hierarchy_review(tenant_id=tenant_id, asset_id=p.asset_id, pipeline_id=p.id,
        prior_id=prior_id, projection_checksum=p.projection_checksum, release=release,
        expected=expected, hit=read_index_document(p.asset_id))
    if token is None:
        return deny("hierarchy_review_failed")
    if not apply:
        return CanaryReceipt(p.id, "eligible", review_token=token)
    if token != review_token:
        return deny("review_changed")
    provider_key, provider_scope = PROVIDER_FOR_JOB["asset_index"]
    job, created = jobs.create_job_once(tenant_id=tenant_id, job_type="asset_index",
        entity_type="asset_pipeline", entity_id=p.id, idempotency_key=key, max_attempts=1,
        priority=PRIORITY_FOR_JOB["asset_index"], provider_key=provider_key,
        provider_scope=provider_scope, payload={"pipeline_id": p.id,
        "correlation_id": p.correlation_id, "analysis_id": p.analysis_id,
        "recovery": MARKER, "prior_job_id": prior_id})
    if not created:
        return deny("canary_already_attempted", job.id)
    pipelines.transition(p, PipelineState.SEARCH_PENDING)
    return CanaryReceipt(p.id, "queued", job.id, token)
