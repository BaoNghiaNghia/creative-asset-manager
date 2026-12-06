"""Positive-only managed Drive reconciliation: synthetic GETs; no DB or source."""
import asyncio
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from app.domain.providers.contracts import StoreAssetInput, StorageProviderError
from app.providers.google.storage import GoogleDriveAssetStorage

SHA = "a" * 64
FOLDER = "managed-root"
REMOTE = "remote-1"


async def no_source():
    raise AssertionError("source bytes must not be read")
    yield b""


def target(**changes):
    return StoreAssetInput(**{
        "tenant_id": "tenant-a", "asset_id": "asset-a",
        "content_hash": SHA, "size_bytes": 3, "body": no_source(),
        "destination_folder_id": FOLDER, **changes,
    })


def metadata(**changes):
    return {"id": REMOTE, "parents": [FOLDER], "trashed": False,
            "size": "3", "sha256Checksum": SHA,
            "appProperties": {"cam_tenant_id": "tenant-a", "cam_asset_id": "asset-a",
                              "cam_content_hash": SHA}, **changes}


def fixture(*, pages=None, remote=None, status=200):
    calls = []
    pages = list(pages if pages is not None else [{"files": [{"id": REMOTE}]}])
    remote = metadata() if remote is None else remote

    def handler(request):
        calls.append(request)
        assert request.method == "GET"
        assert request.url.host == "www.googleapis.com"
        assert request.url.params.get("alt") is None
        if request.url.path == "/drive/v3/files":
            assert "'managed-root' in parents" in request.url.params["q"]
            assert "tenant-a" in request.url.params["q"]
            assert "asset-a" in request.url.params["q"]
            page = pages.pop(0)
            if isinstance(page, Exception):
                raise page
            if isinstance(page, httpx.Response):
                return page
            return httpx.Response(200, json=page)
        assert request.url.path == "/drive/v3/files/" + REMOTE
        assert "sha256Checksum" in request.url.params["fields"]
        return httpx.Response(status, json=remote)

    provider = GoogleDriveAssetStorage(
        "test-token", root_folder_id=FOLDER, transport=httpx.MockTransport(handler),
    )
    return provider, calls


def test_positive_receipt_requires_complete_lookup_and_exact_metadata():
    p, calls = fixture(pages=[
        {"files": [], "nextPageToken": "next"},
        {"files": [{"id": REMOTE, "size": "999", "webViewLink": "https://invalid.example"}]},
    ])
    result = asyncio.run(p.probe_existing_asset(target(), expected_remote_file_id=REMOTE))
    assert result.remote_file_id == REMOTE
    assert result.remote_folder_id == FOLDER
    assert result.size_bytes == 3
    assert result.content_hash == SHA
    assert result.storage_provider == p.provider_name
    assert result.web_url is None
    assert len(calls) == 3
    assert calls[1].url.params["pageToken"] == "next"


@pytest.mark.parametrize("changes", [
    {"destination_folder_id": None}, {"destination_folder_id": "other"},
    {"content_hash": "invalid"}, {"content_hash": "A"*64},
    {"size_bytes": 0}, {"size_bytes": None}, {"size_bytes": True},
    {"size_bytes": 25_000_001}, {"tenant_id": ""}, {"asset_id": ""},
])
def test_untrusted_input_cannot_start_provider_request(changes):
    p, calls = fixture()
    with pytest.raises(StorageProviderError) as exc:
        asyncio.run(p.probe_existing_asset(target(**changes)))
    assert exc.value.code == "managed_storage_reconciliation_identity_unverified"
    assert not calls


@pytest.mark.parametrize("pages,code", [
    ([{"files": []}], "managed_storage_reconciliation_required"),
    ([{"files": [{"id": REMOTE}], "incompleteSearch": True}], "managed_storage_lookup_incomplete"),
    ([{"files": [{"id": REMOTE}, {"id": "other"}]}], "managed_storage_remote_identity_mismatch"),
    ([{"files": [{"id": "../bad"}]}], "managed_storage_remote_identity_mismatch"),
    ([{"files": [], "nextPageToken": "x"}, {"files": [], "nextPageToken": "x"}],
     "managed_storage_lookup_incomplete"),
])
def test_no_positive_evidence_never_returns_a_receipt(pages, code):
    p, calls = fixture(pages=pages)
    with pytest.raises(StorageProviderError) as exc:
        asyncio.run(p.probe_existing_asset(target()))
    assert exc.value.code == code
    assert all(request.url.path == "/drive/v3/files" for request in calls)


@pytest.mark.parametrize("changes,code", [
    ({"sha256Checksum": None}, "managed_storage_checksum_unavailable"),
    ({"sha256Checksum": "b"*64}, "managed_storage_remote_identity_mismatch"),
    ({"size": "4"}, "managed_storage_remote_identity_mismatch"),
    ({"size": True}, "managed_storage_remote_identity_mismatch"),
    ({"parents": ["other"]}, "managed_storage_remote_identity_mismatch"),
    ({"trashed": True}, "managed_storage_remote_identity_mismatch"),
    ({"id": "other"}, "managed_storage_remote_identity_mismatch"),
    ({"appProperties": {"cam_tenant_id": "other"}}, "managed_storage_remote_identity_mismatch"),
])
def test_independent_metadata_conflict_or_unavailable_checksum(changes, code):
    p, calls = fixture(remote=metadata(**changes))
    with pytest.raises(StorageProviderError) as exc:
        asyncio.run(p.probe_existing_asset(target()))
    assert exc.value.code == code
    assert len(calls) == 2


def test_known_remote_id_cannot_be_replaced_by_another_match():
    p, calls = fixture()
    with pytest.raises(StorageProviderError) as exc:
        asyncio.run(p.probe_existing_asset(target(), expected_remote_file_id="other"))
    assert exc.value.code == "managed_storage_remote_identity_mismatch"
    assert len(calls) == 1


def test_network_and_invalid_json_fail_closed():
    for page in (httpx.ConnectTimeout("timeout"), httpx.Response(200, text="invalid")):
        p, calls = fixture(pages=[page])
        with pytest.raises(StorageProviderError) as exc:
            asyncio.run(p.probe_existing_asset(target()))
        assert exc.value.code == "managed_storage_reconciliation_unavailable"
        assert exc.value.retryable
        assert len(calls) == 1


def test_probe_preserves_cancellation():
    p, calls = fixture()
    with patch.object(p, "_get_access_token", AsyncMock(side_effect=asyncio.CancelledError)):
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(p.probe_existing_asset(target()))
    assert not calls
