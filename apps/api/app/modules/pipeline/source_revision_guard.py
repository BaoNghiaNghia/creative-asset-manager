"""Narrow fail-closed guard for legacy source download no-op completion.

This is not revision ingestion or recovery. It leaves historical pipelines
and asset links unchanged. Metadata drift is a diagnostic, never a hash.
"""
from __future__ import annotations

from sqlalchemy import and_, func, select

from app.domain.processing.handlers import ClaimedJob
from app.modules.assets.model import AssetModel, SourceAssetModel
from app.modules.pipeline.model import AssetPipelineModel
from app.modules.processing.model import ProcessingJobModel


def current_revision_size_drift(
    *, source_asset_id: str, job_key: str, checksum: str | None,
    version: str | None, hashed_checksum: str | None,
    hashed_version: str | None, source_size: int | None,
    asset_size: int | None,
) -> bool:
    """Only flag a current-marker job with positive, unequal recorded sizes.

    Unknown metadata and same-size changes remain outside this narrow guard.
    This predicate does not prove what bytes the provider will return.
    """
    marker = checksum or version
    previous = hashed_checksum or hashed_version
    if not marker or marker == "initial-import-v2" or marker == previous:
        return False
    if job_key != f"source-asset-download:{source_asset_id}:{marker}":
        return False
    return (
        type(source_size) is int and source_size > 0
        and type(asset_size) is int and asset_size > 0
        and source_size != asset_size
    )


def legacy_download_revision_required(session, job: ClaimedJob, pipeline: AssetPipelineModel) -> bool:
    """Inspect the owned sync job and current metadata without writing rows.

    Scope is the existing non-download-state early return. Explicit pipeline
    jobs, initial imports, superseded markers, and ingestion items keep their
    existing behavior. Do not enqueue or reset any historical work here.
    """
    if (
        job.job_type != "source_asset_download"
        or job.entity_type != "source_asset"
        or job.payload.get("pipeline_id")
        or job.payload.get("source_asset_id") != job.entity_id
        or pipeline.tenant_id != job.tenant_id
        or pipeline.origin_type != "source_asset"
        or pipeline.origin_id != job.entity_id
        or pipeline.source_asset_id != job.entity_id
        or not pipeline.asset_id
        or not pipeline.content_hash
    ):
        return False

    row = session.execute(
        select(
            SourceAssetModel.provider_checksum,
            SourceAssetModel.provider_version,
            SourceAssetModel.hashed_provider_checksum,
            SourceAssetModel.hashed_provider_version,
            SourceAssetModel.size_bytes,
            AssetModel.size_bytes,
            ProcessingJobModel.idempotency_key,
        )
        .select_from(SourceAssetModel)
        .join(
            AssetModel,
            and_(
                AssetModel.tenant_id == SourceAssetModel.tenant_id,
                AssetModel.id == pipeline.asset_id,
                AssetModel.content_hash == pipeline.content_hash,
            ),
        )
        .join(
            ProcessingJobModel,
            and_(
                ProcessingJobModel.tenant_id == SourceAssetModel.tenant_id,
                ProcessingJobModel.entity_id == SourceAssetModel.id,
                ProcessingJobModel.id == job.id,
            ),
        )
        .where(
            SourceAssetModel.tenant_id == job.tenant_id,
            SourceAssetModel.id == job.entity_id,
            SourceAssetModel.deleted_at.is_(None),
            ProcessingJobModel.job_type == "source_asset_download",
            ProcessingJobModel.entity_type == "source_asset",
            ProcessingJobModel.status == "processing",
            ProcessingJobModel.claimed_by == job.lease_owner,
            ProcessingJobModel.attempt_count == job.attempt_count,
            ProcessingJobModel.lease_expires_at > func.now(),
            ProcessingJobModel.cancellation_requested.is_(False),
        )
    ).one_or_none()
    if row is None:
        return False
    checksum, version, hashed_checksum, hashed_version, source_size, asset_size, job_key = row
    return current_revision_size_drift(
        source_asset_id=job.entity_id, job_key=job_key,
        checksum=checksum, version=version, hashed_checksum=hashed_checksum,
        hashed_version=hashed_version, source_size=source_size, asset_size=asset_size,
    )
