"""Database-free regression for cancellation-safe download cleanup.

Only synthetic files created by pytest's per-test temp directory are used.
No database, network, production temp paths or existing files are touched.
"""
import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.domain.providers.contracts import AssetDownloadStream
from app.modules.pipeline.errors import InvalidPipelineContent
from app.modules.pipeline.mime_types import SourceContentTooLarge
from app.modules.pipeline.stages import ProviderDownloadStage


def stage(tmp_path, **kwargs):
    return ProviderDownloadStage(
        MagicMock(), MagicMock(), temp_directory=str(tmp_path), **kwargs
    )


def files(root):
    return sorted(root.glob("cam-pipeline-*.asset"))


async def chunks(*values):
    for value in values:
        yield value


def test_timeout_cleans_partial_copy_before_ownership_transfer(tmp_path):
    reader = stage(tmp_path)
    async def stalled():
        yield b"partial"
        await asyncio.Event().wait()
    async def run():
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(reader._copy_to_local_temp_file(stalled()), timeout=0.02)
    asyncio.run(run())
    assert files(tmp_path) == []


def test_direct_task_cancel_cleans_partial_and_preserves_cancellation(tmp_path):
    reader = stage(tmp_path)
    async def run():
        entered = asyncio.Event()
        async def stalled():
            yield b"partial"
            entered.set()
            await asyncio.Event().wait()
        task = asyncio.create_task(reader._copy_to_local_temp_file(stalled()))
        await entered.wait()
        assert len(files(tmp_path)) == 1
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(run())
    assert files(tmp_path) == []


@pytest.mark.parametrize("kind", ["provider", "empty", "oversize"])
def test_failed_copy_removes_owned_file_only(tmp_path, kind):
    unrelated = tmp_path / "cam-pipeline-unrelated.asset"
    unrelated.write_bytes(b"unrelated")
    reader = stage(tmp_path, max_bytes=5)
    async def body():
        if kind == "provider":
            yield b"abc"
            raise RuntimeError("provider failed")
        if kind == "oversize":
            yield b"abcdef"
    expected = {"provider": RuntimeError, "empty": InvalidPipelineContent,
                "oversize": SourceContentTooLarge}[kind]
    with pytest.raises(expected):
        asyncio.run(reader._copy_to_local_temp_file(body()))
    assert files(tmp_path) == [unrelated]
    assert unrelated.read_bytes() == b"unrelated"


def test_completed_copy_transfers_ownership_to_caller(tmp_path):
    reader = stage(tmp_path)
    path, size = asyncio.run(reader._copy_to_local_temp_file(chunks(b"abc", b"def")))
    assert size == 6
    assert path.read_bytes() == b"abcdef"
    assert files(tmp_path) == [path]
    path.unlink()


def test_cleanup_failure_does_not_mask_original_copy_error(tmp_path, caplog):
    reader = stage(tmp_path)
    async def body():
        yield b"abc"
        raise RuntimeError("original provider failure")
    with patch.object(Path, "unlink", side_effect=PermissionError("private/path")):
        with pytest.raises(RuntimeError, match="original provider failure"):
            asyncio.run(reader._copy_to_local_temp_file(body()))
    assert "Pipeline temporary file cleanup failed (PermissionError)" in caplog.text
    assert "private/path" not in caplog.text
    assert len(files(tmp_path)) == 1


def make_resolver(body, close):
    @asynccontextmanager
    async def opened(**_kwargs):
        yield AssetDownloadStream(body=body, close=close, content_type="image/png")
    return NS(open=opened)


def test_execute_timeout_cleans_partial_and_closes_stream(tmp_path):
    reader = stage(tmp_path, download_timeout_seconds=0.02)
    async def stalled():
        yield b"partial"
        await asyncio.Event().wait()
    close = AsyncMock()
    reader.resolver = make_resolver(stalled(), close)
    pipeline = NS(source_asset_id="source-a")
    with pytest.raises(TimeoutError):
        asyncio.run(reader.execute(tenant_id="tenant-a", pipeline=pipeline))
    close.assert_awaited_once()
    reader.session_factory.assert_not_called()
    assert files(tmp_path) == []


@pytest.mark.parametrize("close_failure", [False, True])
def test_execute_validation_failure_still_removes_complete_temp_file(tmp_path, close_failure):
    reader = stage(tmp_path)
    close = AsyncMock(side_effect=OSError("private/url") if close_failure else None)
    reader.resolver = make_resolver(chunks(b"bad"), close)
    pipeline = NS(source_asset_id=None)
    with pytest.raises(InvalidPipelineContent, match="unsupported file signature"):
        asyncio.run(reader.execute(tenant_id="tenant-a", pipeline=pipeline))
    close.assert_awaited_once()
    reader.session_factory.assert_not_called()
    assert files(tmp_path) == []


def test_execute_cancel_during_close_removes_complete_temp_file(tmp_path):
    reader = stage(tmp_path)
    close = AsyncMock(side_effect=asyncio.CancelledError())
    reader.resolver = make_resolver(chunks(b"bad"), close)
    pipeline = NS(source_asset_id=None)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(reader.execute(tenant_id="tenant-a", pipeline=pipeline))
    assert files(tmp_path) == []


@pytest.mark.parametrize("close_failure", [False, True])
def test_execute_success_cleans_file_even_if_final_close_fails(tmp_path, close_failure):
    reader = stage(tmp_path)
    close = AsyncMock(side_effect=OSError("close failed") if close_failure else None)
    reader.resolver = make_resolver(chunks(b"verified"), close)
    pipeline = NS(source_asset_id="source-a")
    repo = MagicMock()
    repo.find_linked_asset.return_value = None
    asset = NS(id="asset-a", content_hash="a" * 64)

    async def ingest(**kwargs):
        assert b"".join([chunk async for chunk in kwargs["content_stream"]]) == b"verified"
        assert len(files(tmp_path)) == 1
        return NS(asset=asset, reused_asset=False)

    with patch.object(reader, "_validate", return_value="image/png"), \
         patch.object(reader, "_source_asset_mime_type", return_value="image/png"), \
         patch("app.modules.pipeline.stages.AssetRegistryRepository", return_value=repo), \
         patch("app.modules.pipeline.stages.ContentDeduplicationService",
               return_value=NS(ingest=ingest)):
        if close_failure:
            with pytest.raises(OSError, match="close failed"):
                asyncio.run(reader.execute(tenant_id="tenant-a", pipeline=pipeline))
        else:
            result = asyncio.run(reader.execute(tenant_id="tenant-a", pipeline=pipeline))
            assert result.asset_id == "asset-a" and result.content_hash == asset.content_hash
    close.assert_awaited_once()
    assert files(tmp_path) == []
