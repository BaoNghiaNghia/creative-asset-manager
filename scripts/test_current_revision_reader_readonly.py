"""Current-revision reader integration tests with fake OAuth/DB/provider IO."""
import asyncio
import hashlib
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.domain.providers.contracts import AssetDownloadStream
from app.modules.pipeline.revision_evidence import (
    ApprovedDigestEvidence, RevisionEvidenceError, RevisionIdentity, RevisionSnapshot,
)
from app.modules.pipeline.current_revision_reader import CurrentRevisionReader
from app.providers.microsoft.onedrive_mapper import make_item_id

DATA = b"abcdef"
SHA = hashlib.sha256(DATA).hexdigest()
DRIVE_ID = "abcdef0123456789"


def fixture(provider="onedrive", **identity_overrides):
    graph = provider == "onedrive"
    identity = RevisionIdentity(**{
        "tenant_id": "tenant-a", "external_source_id": "source-a",
        "source_asset_id": "asset-source-a",
        "external_asset_id": make_item_id(DRIVE_ID, "item-a") if graph else "file-a",
        "provider": provider, "marker_kind": "graph_etag" if graph else "drive_head_revision_id",
        "marker": "rev-a", **identity_overrides,
    })
    checksum = "a" * 64 if graph else SHA
    snapshot = RevisionSnapshot(identity, len(DATA), checksum)
    metadata = (
        {"id": "item-a", "parentReference": {"driveId": DRIVE_ID.upper()},
         "eTag": "rev-a", "cTag": "rev-a", "size": 6,
         "file": {"mimeType": "image/png", "hashes": {"sha256Hash": checksum}}}
        if graph else
        {"id": "file-a", "headRevisionId": "rev-a", "size": "6", "trashed": False,
         "mimeType": "image/png", "sha256Checksum": SHA}
    )
    source = NS(oauth_connection_id="connection-a")
    asset = NS(provider_version="rev-a", size_bytes=6, provider_checksum=checksum)
    db = MagicMock()
    db.__enter__.return_value = db
    db.execute.return_value.one_or_none.return_value = (asset, source)
    sessions = MagicMock(return_value=db)
    access = NS(external_source_id="source-a", source_type=provider,
                oauth_connection_id="connection-a",
                provider="microsoft" if graph else "google",
                connection_purpose="onedrive_source" if graph else "google_drive_source",
                access_token="synthetic-token")
    resolver = NS(resolve=AsyncMock(return_value=access))
    access_factory = MagicMock(return_value=resolver)
    adapter = MagicMock()
    adapter.__aenter__ = AsyncMock(return_value=adapter)
    adapter.__aexit__ = AsyncMock(return_value=None)
    adapter.source_type = provider
    adapter.client._get = AsyncMock(side_effect=[metadata, metadata])
    close = AsyncMock()

    async def chunks():
        yield DATA[:2]
        yield DATA[2:]

    adapter.open_download_stream = AsyncMock(return_value=AssetDownloadStream(
        chunks(), close, status_code=200, content_type="image/png",
    ))
    factory = MagicMock(return_value=adapter)
    reader = CurrentRevisionReader(sessions, provider_factory=factory,
                                   access_resolver_factory=access_factory)
    return NS(reader=reader, target=snapshot, db=db, asset=asset, source=source,
              access=access, resolver=resolver, factory=factory, adapter=adapter,
              metadata=metadata, close=close,
              approved=ApprovedDigestEvidence(identity, SHA))


def run(f, **kwargs):
    return asyncio.run(f.reader.verify(f.target, **kwargs))


def test_onedrive_verified_current_read_uses_bound_existing_client():
    f = fixture()
    receipt = run(f, approved_digest=f.approved)
    assert receipt.content_sha256 == SHA and receipt.size_bytes == 6
    f.resolver.resolve.assert_awaited_once_with(tenant_id="tenant-a", external_source_id="source-a")
    f.factory.assert_called_once_with("onedrive", "synthetic-token")
    assert f.adapter.client._get.await_count == 2
    assert all(c.args[0] == "/me/drive/items/item-a" for c in f.adapter.client._get.await_args_list)
    request = f.adapter.open_download_stream.await_args.args[0]
    assert request.source_id == "source-a" and request.external_asset_id == f.target.identity.external_asset_id
    assert request.range_header is None
    f.close.assert_awaited_once()
    f.adapter.__aexit__.assert_awaited_once()
    assert f.db.execute.call_count == 2
    f.db.commit.assert_not_called()
    f.db.flush.assert_not_called()
    sql = str(f.db.execute.call_args.args[0].compile())
    for field in ("source_assets.tenant_id", "source_assets.external_source_id",
                  "source_assets.external_asset_id", "source_assets.deleted_at",
                  "external_sources.tenant_id", "external_sources.status"):
        assert field in sql


def test_onedrive_hex64_is_never_automatically_approved():
    f = fixture()
    with pytest.raises(RevisionEvidenceError, match="independently approved"):
        run(f)
    f.db.execute.assert_not_called()
    f.factory.assert_not_called()


def test_drive_fresh_typed_checksum_can_verify_current_bytes():
    f = fixture("google_drive")
    receipt = run(f)
    assert receipt.content_sha256 == SHA
    f.factory.assert_called_once_with("google-drive", "synthetic-token")
    assert all(c.args[0] == "/files/file-a" for c in f.adapter.client._get.await_args_list)
    f.close.assert_awaited_once()


def test_drive_sha1_or_opaque_checksum_not_substituted_for_sha256():
    f = fixture("google_drive")
    f.metadata.pop("sha256Checksum")
    f.metadata["sha1Checksum"] = SHA
    with pytest.raises(RevisionEvidenceError, match="trusted Drive"):
        run(f)
    f.adapter.open_download_stream.assert_not_awaited()


@pytest.mark.parametrize("field,value", [
    ("oauth_connection_id", "other"),
    ("external_source_id", "other"),
    ("source_type", "google_drive"),
    ("provider", "google"),
    ("connection_purpose", "other"),
])
def test_wrong_access_binding_stops_before_provider(field, value):
    f = fixture()
    setattr(f.access, field, value)
    with pytest.raises(RevisionEvidenceError, match="access binding"):
        run(f, approved_digest=f.approved)
    f.factory.assert_not_called()


def test_source_row_missing_stops_before_oauth():
    f = fixture()
    f.db.execute.return_value.one_or_none.return_value = None
    with pytest.raises(RevisionEvidenceError, match="binding unavailable"):
        run(f, approved_digest=f.approved)
    f.resolver.resolve.assert_not_awaited()


@pytest.mark.parametrize("field,value", [
    ("provider_version", "rev-b"), ("size_bytes", 7), ("provider_checksum", "other"),
])
def test_stale_persisted_snapshot_rejected(field, value):
    f = fixture()
    setattr(f.asset, field, value)
    with pytest.raises(RevisionEvidenceError, match="persisted source"):
        run(f, approved_digest=f.approved)
    f.resolver.resolve.assert_not_awaited()


@pytest.mark.parametrize("changes", [
    {"id": "other"}, {"parentReference": {"driveId": "other"}},
    {"folder": {}}, {"deleted": {}}, {"file": {"mimeType": "text/plain"}},
    {"eTag": "rev-b"}, {"size": 7},
])
def test_remote_metadata_mismatch_prevents_download(changes):
    f = fixture()
    f.adapter.client._get.side_effect = [{**f.metadata, **changes}]
    with pytest.raises(RevisionEvidenceError):
        run(f, approved_digest=f.approved)
    f.adapter.open_download_stream.assert_not_awaited()
    f.adapter.__aexit__.assert_awaited_once()


def test_drift_after_read_discards_receipt_and_closes_stream():
    f = fixture()
    f.adapter.client._get.side_effect = [f.metadata, {**f.metadata, "eTag": "rev-b"}]
    with pytest.raises(RevisionEvidenceError):
        run(f, approved_digest=f.approved)
    f.close.assert_awaited_once()


def test_connection_changed_after_read_discards_receipt():
    f = fixture()
    f.db.execute.return_value.one_or_none.side_effect = [
        (f.asset, f.source), (f.asset, NS(oauth_connection_id="connection-b")),
    ]
    with pytest.raises(RevisionEvidenceError, match="binding changed"):
        run(f, approved_digest=f.approved)
    f.close.assert_awaited_once()


def test_wrong_digest_same_size_rejected_and_closed():
    f = fixture()
    with pytest.raises(RevisionEvidenceError, match="SHA-256 mismatch"):
        run(f, approved_digest=ApprovedDigestEvidence(f.target.identity, "b" * 64))
    f.close.assert_awaited_once()


def test_no_historical_selector_fallback():
    f = fixture(marker_kind="graph_version_id")
    with pytest.raises(RevisionEvidenceError, match="current revision selector"):
        run(f, approved_digest=f.approved)
    f.db.execute.assert_not_called()


@pytest.mark.parametrize("external_id", ["../file", "a%2Fb", "https://example.com/x", ".."])
def test_drive_path_segments_rejected_before_metadata(external_id):
    f = fixture("google_drive", external_asset_id=external_id)
    with pytest.raises(RevisionEvidenceError, match="identifier"):
        run(f)
    f.adapter.client._get.assert_not_awaited()


def test_byte_cap_and_partial_response_rejected():
    f = fixture()
    with pytest.raises(RevisionEvidenceError, match="byte limit"):
        run(f, approved_digest=f.approved, max_bytes=5)
    f.db.execute.assert_not_called()
    f = fixture()
    f.adapter.open_download_stream.return_value.status_code = 206
    with pytest.raises(RevisionEvidenceError, match="complete"):
        run(f, approved_digest=f.approved)
    f.close.assert_awaited_once()


def test_deadline_closes_stream_on_cancel():
    f = fixture()

    async def delayed():
        await asyncio.sleep(10)
        yield DATA

    f.adapter.open_download_stream.return_value.body = delayed()
    with pytest.raises(TimeoutError):
        run(f, approved_digest=f.approved, timeout_seconds=0.01)
    f.close.assert_awaited_once()
    f.adapter.__aexit__.assert_awaited_once()
