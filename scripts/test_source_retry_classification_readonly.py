"""Database-free regression tests for source provider transient classification.

Use a mocked session and provider only. Never create an engine connection,
database, test deployment, or remote provider request.
"""
import asyncio
import os
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, Mock, patch

if os.environ.get("DATABASE_URL") != "postgresql+psycopg://offline@127.0.0.1:1/offline_no_database":
    raise RuntimeError("Standalone contract requires explicitly offline DATABASE_URL")

import httpx
from sqlalchemy.engine import Engine

with patch.object(Engine, "connect", side_effect=AssertionError("DB I/O forbidden")), \
     patch.object(Engine, "raw_connection", side_effect=AssertionError("DB I/O forbidden")):
    from app.modules.assets.content_resolver import (
        SourceAssetContentResolver, SourceAssetContentTransient,
        SourceAssetContentUnavailable,
    )
    from app.modules.pipeline.content_resolver import SourceAssetPipelineContentResolver
    from app.modules.pipeline.errors import InvalidPipelineContent, TransientPipelineContent
    from app.providers.microsoft.onedrive import OneDriveDownloadError


def response_error(status):
    request = httpx.Request("GET", "https://example.invalid/item")
    response = httpx.Response(status, request=request)
    return httpx.HTTPStatusError("synthetic provider response", request=request, response=response)


class SourceRetryContract(unittest.TestCase):
    def setUp(self):
        self.connect = self.enterContext(patch.object(
            Engine, "connect", side_effect=AssertionError("DB I/O forbidden")
        ))
        self.raw_connection = self.enterContext(patch.object(
            Engine, "raw_connection", side_effect=AssertionError("DB I/O forbidden")
        ))

    def tearDown(self):
        self.connect.assert_not_called()
        self.raw_connection.assert_not_called()

    def scenario(self, *, deleted=True, metadata_error=None, stream_error=None, token_error=None):
        session = MagicMock()
        source_asset = SimpleNamespace(external_asset_id="item-a", deleted_at=object() if deleted else None)
        source = SimpleNamespace(source_type="onedrive", id="source-a", oauth_connection_id="connection-a")
        session.execute.return_value.one_or_none.return_value = (source_asset, source)
        cm = MagicMock()
        cm.__enter__.return_value = session
        provider = MagicMock()
        provider.__aenter__ = AsyncMock(return_value=provider)
        provider.__aexit__ = AsyncMock(return_value=False)
        provider.get_asset = AsyncMock(side_effect=metadata_error)
        provider.open_download_stream = AsyncMock(side_effect=stream_error)
        token = AsyncMock(return_value="synthetic-token", side_effect=token_error)
        factory = Mock(return_value=provider)
        resolver = SourceAssetPipelineContentResolver(
            Mock(return_value=cm), token_resolver=token, source_provider_factory=factory
        )
        pipeline = SimpleNamespace(tenant_id="tenant-a", source_asset_id="asset-a")

        async def consume():
            async with resolver.open(tenant_id="tenant-a", pipeline=pipeline):
                self.fail("error case must not expose a stream")

        return consume, session, provider, token, factory

    def test_httpx_status_and_typed_provider_status(self):
        classify = SourceAssetContentResolver._is_transient_provider_error
        for status in (408, 429, 500, 502, 503, 504, 599, 400, 401, 403, 404, 410):
            expected = status in (408, 429) or 500 <= status <= 599
            with self.subTest(status=status):
                self.assertEqual(classify(response_error(status)), expected)
                self.assertEqual(classify(OneDriveDownloadError(
                    status_code=status, graph_code=None, message="synthetic"
                )), expected)
        self.assertTrue(classify(httpx.ReadTimeout("synthetic")))
        self.assertTrue(classify(ConnectionError("synthetic")))
        self.assertFalse(classify(LookupError("synthetic")))

    def test_deleted_source_metadata_transient_remains_retryable(self):
        for error in (response_error(429), response_error(503), response_error(408), httpx.ReadTimeout("synthetic")):
            with self.subTest(error=type(error).__name__, detail=str(error)):
                consume, session, provider, token, factory = self.scenario(metadata_error=error)
                with self.assertRaisesRegex(TransientPipelineContent, "source metadata is temporarily unavailable"):
                    asyncio.run(consume())
                token.assert_awaited_once_with("connection-a")
                factory.assert_called_once_with("onedrive", "synthetic-token")
                provider.get_asset.assert_awaited_once()
                provider.__aexit__.assert_awaited_once()
                provider.open_download_stream.assert_not_awaited()
                session.scalar.assert_not_called()
                session.commit.assert_not_called()

    def test_ambiguous_missing_or_auth_keeps_existing_unavailable_contract(self):
        for error in (response_error(404), response_error(410), response_error(401), response_error(403), LookupError("synthetic")):
            with self.subTest(error=type(error).__name__):
                consume, session, provider, _, _ = self.scenario(metadata_error=error)
                with self.assertRaisesRegex(InvalidPipelineContent, "source asset is unavailable"):
                    asyncio.run(consume())
                provider.open_download_stream.assert_not_awaited()
                session.commit.assert_not_called()

    def test_live_source_stream_open_transient_is_not_invalid(self):
        for status in (429, 502):
            with self.subTest(status=status):
                consume, session, provider, _, _ = self.scenario(deleted=False, stream_error=response_error(status))
                with self.assertRaisesRegex(TransientPipelineContent, "source provider is temporarily unavailable"):
                    asyncio.run(consume())
                provider.get_asset.assert_not_awaited()
                provider.open_download_stream.assert_awaited_once()
                session.commit.assert_not_called()

    def test_oauth_transient_is_not_invalid(self):
        consume, session, provider, token, factory = self.scenario(token_error=response_error(503))
        with self.assertRaisesRegex(TransientPipelineContent, "source OAuth connection is temporarily unavailable"):
            asyncio.run(consume())
        token.assert_awaited_once_with("connection-a")
        factory.assert_not_called()
        provider.get_asset.assert_not_awaited()
        session.commit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
