import asyncio
import hashlib
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch

import pytest

from app.domain.providers.contracts import AssetDownloadStream
from app.modules.pipeline.errors import StorageSourceIdentityMismatch
from app.modules.pipeline.mime_types import SourceContentTooLarge
from app.modules.pipeline.model import AssetPipelineModel
from app.modules.pipeline.stages import ProviderStorageStage


class SourceResolver:
    def __init__(self, data, status=200, stalled=False):
        self.data = data
        self.status = status
        self.stalled = stalled
        self.closed = False

    @asynccontextmanager
    async def open(self, **kwargs):
        async def body():
            if self.stalled:
                await asyncio.Event().wait()
            yield self.data[:3]
            yield self.data[3:]
        async def close():
            self.closed = True
        yield AssetDownloadStream(body=body(), close=close,
                                  status_code=self.status, content_type="image/png")


def pipeline(raw):
    return AssetPipelineModel(tenant_id="tenant-a", asset_id="asset-a",
                              source_asset_id="source-a",
                              content_hash=hashlib.sha256(raw).hexdigest())


@pytest.mark.parametrize("actual,status", [(b"changed",200),(b"original",206),(b"",200)])
def test_mismatch_never_opens_storage_session(actual, status):
    resolver = SourceResolver(actual, status)
    def no_session():
        raise AssertionError("No storage write for a changed or partial source")
    stage = ProviderStorageStage(no_session, resolver, object())
    with pytest.raises(StorageSourceIdentityMismatch):
        asyncio.run(stage.execute(tenant_id="tenant-a", pipeline=pipeline(b"original")))
    assert resolver.closed


def test_verified_immutable_snapshot_sent_to_storage():
    from contextlib import nullcontext
    raw = b"original"
    resolver = SourceResolver(raw)
    session = object()
    provider = object()
    stage = ProviderStorageStage(lambda:nullcontext(session), resolver, provider)
    async def store(input, given_provider):
        assert resolver.closed
        assert given_provider is provider
        assert input.replay_bytes == raw
        assert input.size_bytes == len(raw)
        assert input.content_hash == hashlib.sha256(raw).hexdigest()
        assert b"".join([chunk async for chunk in input.body]) == raw
    with patch("app.modules.pipeline.stages.ManagedAssetStorageService") as service:
        service.return_value.store = AsyncMock(side_effect=store)
        asyncio.run(stage.execute(tenant_id="tenant-a", pipeline=pipeline(raw)))
        service.return_value.store.assert_awaited_once()


def test_source_limit_and_timeout_do_not_call_storage():
    for resolver, kwargs, error in [
        (SourceResolver(b"original"), {"max_source_bytes": 3}, SourceContentTooLarge),
        (SourceResolver(b"original", stalled=True), {"download_timeout_seconds": .01}, asyncio.TimeoutError),
    ]:
        def no_session():
            raise AssertionError("No storage session before source verification")
        stage = ProviderStorageStage(no_session, resolver, object(), **kwargs)
        with pytest.raises(error):
            asyncio.run(stage.execute(tenant_id="tenant-a", pipeline=pipeline(b"original")))
        assert resolver.closed
