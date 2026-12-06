"""Draft lease-fenced persistence of verified revision read metadata.

No handler is registered and no job is enqueued here. Caller must use a
fresh, short PostgreSQL transaction and commit/rollback explicitly.
No bytes are stored in JSON and no asset link, pipeline state or job
status is changed. Replaying a metadata receipt is NOT proof that the
bytes are durable; a new read requires fresh verified staging.
"""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.domain.processing.handlers import ClaimedJob
from app.modules.assets.model import AssetSourceLinkModel, ExternalSourceModel, SourceAssetModel
from app.modules.pipeline.model import AssetPipelineModel
from app.modules.pipeline.revision_evidence import RevisionEvidenceError, RevisionSnapshot, require_handoff_snapshot
from app.modules.pipeline.revision_staging import VerifiedRevisionBytes
from app.modules.processing.model import ProcessingJobModel

REVISION_JOB_TYPE = "source_revision_ingest"
REVISION_ORIGIN_TYPE = "source_revision"
RECEIPT_KEY = "revision_read_v1"


def _owned_job_query(job: ClaimedJob):
    return (
        select(ProcessingJobModel)
        .where(
            ProcessingJobModel.id == job.id,
            ProcessingJobModel.tenant_id == job.tenant_id,
            ProcessingJobModel.job_type == REVISION_JOB_TYPE,
            ProcessingJobModel.entity_type == "asset_pipeline",
            ProcessingJobModel.entity_id == job.entity_id,
            ProcessingJobModel.status == "processing",
            ProcessingJobModel.claimed_by == job.lease_owner,
            ProcessingJobModel.attempt_count == job.attempt_count,
            ProcessingJobModel.lease_expires_at > func.clock_timestamp(),
            ProcessingJobModel.cancellation_requested.is_(False),
        )
        .with_for_update(nowait=True)
        .execution_options(populate_existing=True)
    )


def record_verified_read(session: Session, *, job: ClaimedJob,
                         staged: VerifiedRevisionBytes) -> bool:
    """Persist once or accept an exact replay while source/link/lease agree.

    Returns True for new metadata, False for exact replay. Caller controls
    the transaction. A lock conflict is an error to roll back, not authority
    to proceed without a lock. Locks are held only during local DB work;
    do not perform network reads or decoding within this transaction.
    """
    if not isinstance(job, ClaimedJob) or not isinstance(staged, VerifiedRevisionBytes):
        raise RevisionEvidenceError("verified stage and claimed revision job required")
    snapshot = staged.receipt.snapshot
    identity = snapshot.identity
    if (
        job.job_type != REVISION_JOB_TYPE or job.entity_type != "asset_pipeline"
        or job.tenant_id != identity.tenant_id or not job.lease_owner
        or type(job.attempt_count) is not int or job.attempt_count < 1
        or staged.receipt.proof_kind != "approved_sha256"
    ):
        raise RevisionEvidenceError("revision claim identity mismatch")

    owned = session.scalar(_owned_job_query(job))
    if owned is None:
        raise RevisionEvidenceError("revision lease not owned")
    payload = owned.payload_json
    origin_id = identity.origin_id
    if (
        owned.idempotency_key != f"source-revision-ingest:{origin_id}"
        or not isinstance(payload, dict)
        or payload.get("revision_origin_id") != origin_id
        or payload.get("source_asset_id") != identity.source_asset_id
        or "expected_previous_asset_id" not in payload
        or not isinstance(payload.get("oauth_connection_id"), str)
        or not payload["oauth_connection_id"]
    ):
        raise RevisionEvidenceError("revision job payload mismatch")
    previous = payload["expected_previous_asset_id"]
    if previous is not None and (not isinstance(previous, str) or not previous):
        raise RevisionEvidenceError("invalid previous link identity")

    pipeline = session.scalar(
        select(AssetPipelineModel)
        .where(
            AssetPipelineModel.tenant_id == identity.tenant_id,
            AssetPipelineModel.id == job.entity_id,
            AssetPipelineModel.origin_type == REVISION_ORIGIN_TYPE,
            AssetPipelineModel.origin_id == origin_id,
            AssetPipelineModel.source_asset_id == identity.source_asset_id,
            AssetPipelineModel.state == "downloading",
            AssetPipelineModel.asset_id.is_(None),
            AssetPipelineModel.content_hash.is_(None),
        )
        .with_for_update(nowait=True)
        .execution_options(populate_existing=True)
    )
    if pipeline is None:
        raise RevisionEvidenceError("revision pipeline unavailable")

    row = session.execute(
        select(SourceAssetModel, ExternalSourceModel)
        .join(ExternalSourceModel,
              (ExternalSourceModel.tenant_id == SourceAssetModel.tenant_id)
              & (ExternalSourceModel.id == SourceAssetModel.external_source_id))
        .where(
            SourceAssetModel.tenant_id == identity.tenant_id,
            SourceAssetModel.id == identity.source_asset_id,
            SourceAssetModel.external_source_id == identity.external_source_id,
            SourceAssetModel.external_asset_id == identity.external_asset_id,
            SourceAssetModel.deleted_at.is_(None),
            SourceAssetModel.is_folder.is_(False),
            ExternalSourceModel.tenant_id == identity.tenant_id,
            ExternalSourceModel.id == identity.external_source_id,
            ExternalSourceModel.status == "active",
            ExternalSourceModel.source_type == identity.provider,
            ExternalSourceModel.oauth_connection_id == payload["oauth_connection_id"],
        )
        .with_for_update(nowait=True)
        .execution_options(populate_existing=True)
    ).one_or_none()
    if row is None:
        raise RevisionEvidenceError("revision source binding unavailable")
    source, external = row
    if (
        source.provider_version != identity.marker
        or external.oauth_connection_id != payload["oauth_connection_id"]
    ):
        raise RevisionEvidenceError("revision marker or credential binding changed")
    current = RevisionSnapshot(identity, source.size_bytes, source.provider_checksum)
    # The source row lock serializes existing link_source_asset operations.
    # Also lock an existing link explicitly and fail on a concurrent writer.
    link = session.scalar(
        select(AssetSourceLinkModel)
        .where(
            AssetSourceLinkModel.tenant_id == identity.tenant_id,
            AssetSourceLinkModel.source_asset_id == identity.source_asset_id,
        )
        .with_for_update(nowait=True)
        .execution_options(populate_existing=True)
    )
    require_handoff_snapshot(
        staged.receipt, current, expected_previous_asset_id=previous,
        current_asset_id=link.asset_id if link is not None else None,
    )
    evidence = {
        "schema": "cam-revision-read-v1",
        "origin_id": origin_id,
        "source_asset_id": identity.source_asset_id,
        "job_id": job.id,
        "expected_previous_asset_id": previous,
        "oauth_connection_id": payload["oauth_connection_id"],
        "content_sha256": staged.receipt.content_sha256,
        "size_bytes": staged.receipt.size_bytes,
        "width": staged.width,
        "height": staged.height,
        "mime_type": staged.mime_type,
        "proof_kind": staged.receipt.proof_kind,
    }
    status = pipeline.status_data_json
    if not isinstance(status, dict):
        raise RevisionEvidenceError("invalid revision pipeline metadata")
    if RECEIPT_KEY in status:
        if status[RECEIPT_KEY] != evidence:
            raise RevisionEvidenceError("revision read receipt is immutable")
        if session.scalar(_owned_job_query(job)) is None:
            raise RevisionEvidenceError("revision lease expired")
        return False
    # Use wall clock rather than transaction start time. No commit here:
    # the future transaction owner must commit promptly, and revalidate
    # the same lease and receipt again at the separate handoff.
    if session.scalar(_owned_job_query(job)) is None:
        raise RevisionEvidenceError("revision lease expired")
    pipeline.status_data_json = {**status, RECEIPT_KEY: evidence}
    session.flush()
    return True
