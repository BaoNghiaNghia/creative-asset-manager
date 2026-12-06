from __future__ import annotations

from app.domain.providers.contracts import OpenStoredAssetInput, StorageProviderError, StoredAssetReadStream
from app.modules.assets.content_resolver import SourceAssetContentTransient, SourceAssetContentUnavailable
from app.modules.pipeline.errors import InvalidPipelineContent, TransientPipelineContent
from app.modules.pipeline.model import AssetPipelineModel


_SOURCE_ERRORS = (SourceAssetContentUnavailable, InvalidPipelineContent, TransientPipelineContent)


def _source_read_error(exc: Exception) -> StorageProviderError:
    retryable = isinstance(exc, (SourceAssetContentTransient, TransientPipelineContent))
    return StorageProviderError(
        "Source asset could not be read.",
        code="analysis_source_temporarily_unavailable" if retryable else "analysis_source_unavailable",
        retryable=retryable,
    )


class PipelineSourceAssetStorage:
    """Read-only analysis input backed by the tenant-authorized source asset."""

    def __init__(self, resolver, *, tenant_id: str, pipeline: AssetPipelineModel):
        if pipeline.tenant_id != tenant_id or not pipeline.asset_id or not pipeline.source_asset_id:
            raise ValueError("tenant-scoped source pipeline identity is required")
        self.resolver = resolver
        self.tenant_id = tenant_id
        self.pipeline = pipeline

    async def open_asset(self, input: OpenStoredAssetInput) -> StoredAssetReadStream:
        if input.tenant_id != self.tenant_id or input.asset_id != self.pipeline.asset_id:
            raise ValueError("source analysis asset identity mismatch")
        context = self.resolver.open(tenant_id=self.tenant_id, pipeline=self.pipeline)
        try:
            stream = await context.__aenter__()
        except _SOURCE_ERRORS as exc:
            raise _source_read_error(exc) from exc
        closed = False

        async def body():
            # The underlying async context does not see iteration exceptions
            # when closed explicitly. Classify provider-body failures here.
            try:
                async for block in stream.body:
                    yield block
            except _SOURCE_ERRORS as exc:
                raise _source_read_error(exc) from exc

        async def close() -> None:
            nonlocal closed
            if closed:
                return
            closed = True
            try:
                await context.__aexit__(None, None, None)
            except _SOURCE_ERRORS as exc:
                raise _source_read_error(exc) from exc

        return StoredAssetReadStream(
            body=body(),
            close=close,
            content_type=stream.content_type,
            size_bytes=input.size_bytes,
        )