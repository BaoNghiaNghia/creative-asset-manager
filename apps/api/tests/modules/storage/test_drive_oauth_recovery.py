"""Exercise root-specific OAuth, refresh failure and admin-only recovery."""
import asyncio
from contextlib import contextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.database import Base
from app.domain.providers.contracts import StorageProviderError
from app.modules.auth import router as routes
from app.modules.auth_persistence.encryption import TokenCipher
from app.modules.auth_persistence.repository import AuthPersistenceRepository
from app.modules.storage import managed_oauth as oauth
from app.providers.google import drive_io


def settings(root):
    return SimpleNamespace(GOOGLE_MANAGED_STORAGE_ROOT_FOLDER_ID=root,
                           PERSISTENT_AUTH_ENABLED=True, AUTH_REFRESH_LEASE_SECONDS=30,
                           GOOGLE_CLIENT_ID="test", GOOGLE_CLIENT_SECRET="test")


@pytest.fixture
def store(tmp_path, monkeypatch):
    engine = create_engine("sqlite:///" + str(tmp_path / "oauth.db"))
    Base.metadata.create_all(engine)
    cipher = TokenCipher({"test": b"x" * 32}, "test")

    @contextmanager
    def repository():
        with Session(engine) as session:
            yield AuthPersistenceRepository(session, cipher)
            session.commit()

    monkeypatch.setattr(oauth, "auth_repository", repository)
    yield repository
    engine.dispose()


def save(root, value):
    oauth._persist_validated_connection(
        tenant_id="test", initiating_user_id="operator", root_folder_id=root,
        account_id="same-subject", account_email="operator@example.org",
        access_token="initial", refresh_token=value, expires_at=datetime.now(timezone.utc),
        scopes=["drive"])


def test_same_google_user_can_rotate_one_destination_without_replacing_other(store):
    save("managed", "first")
    save("image", "second")
    old = oauth.load_managed_storage_connection(settings("image"))
    with store() as repo:
        assert repo.claim_refresh(tenant_id="test", connection_id=old.connection_id,
                                  owner="previous", lease_seconds=30)
    save("image", "replacement")
    assert oauth.resolve_managed_storage_credential(settings("managed")).refresh_token == "first"
    new = oauth.load_managed_storage_connection(settings("image"))
    assert new.connection_id == old.connection_id
    assert new.refresh_token == "replacement"
    with store() as repo:
        assert oauth._owned_row(repo, old.connection_id, "previous") is None
        with pytest.raises(StorageProviderError):
            oauth._load_pinned(repo, settings("image"), old.connection_id, old.refresh_token)


@pytest.mark.parametrize("status,error,reconnect,expected", [
    (400, "invalid_grant", True, "managed_storage_refresh_rejected"),
    (401, "invalid_client", False, "managed_storage_client_invalid"),
    (503, "unavailable", False, "managed_storage_refresh_transient"),
])
def test_rejection_vs_transient_failure(store, monkeypatch, status, error, reconnect, expected):
    save("image", "sample-value")
    cfg = settings("image")
    old = oauth.load_managed_storage_connection(cfg)
    monkeypatch.setattr(drive_io, "transport", lambda: httpx.MockTransport(
        lambda req: httpx.Response(status, json={"error": error})))
    with pytest.raises(StorageProviderError):
        asyncio.run(oauth.get_managed_storage_access_token(cfg, old.connection_id, old.refresh_token))
    result = oauth.managed_storage_oauth_status(cfg)
    assert result["reconnect_required"] is reconnect
    assert result["connected"] is not reconnect
    assert "sample-value" not in str(result)
    assert result["account_email"] == "o***@example.org"
    assert result["error_code"] == expected
    save("image", "replacement")
    assert oauth.managed_storage_oauth_status(cfg)["connected"]


def test_status_unavailable_does_not_prompt_consent():
    with patch.object(oauth, "auth_repository", side_effect=RuntimeError):
        result = oauth.managed_storage_oauth_status(settings("image"))
        assert not result["reconnect_required"]
        assert not result["connected"]
        assert result["credential_state"] == "status_unavailable"


def test_live_readiness_and_admin_boundary(monkeypatch):
    from app.modules.etsy_spy import imagegen_drive as drive
    app = FastAPI()
    app.include_router(routes.router, prefix="/api")
    client = TestClient(app)
    path = "/api/auth/google/imagegen-drive/status"
    monkeypatch.setenv("CAM_ETSY_IMAGEGEN_DRIVE_FOLDER_ID", "a" * 30)
    monkeypatch.setenv("CAM_ETSY_IMAGEGEN_DRIVE_OWNER_EMAIL", "owner@example.com")

    def deny():
        raise HTTPException(403)

    app.dependency_overrides[routes.require_platform_admin] = deny
    for endpoint in (path, "/api/auth/google/connect-imagegen-drive", "/api/auth/google/managed-storage/status"):
        assert client.get(endpoint).status_code == 403
    app.dependency_overrides[routes.require_platform_admin] = lambda: object()
    status = dict(connected=True, reconnect_required=False, account_email="o***@example.com")
    denied = dict(status, connected=False, reconnect_required=True, error_code="google_refresh_token_rejected")
    monkeypatch.setattr(drive, "provider_and_folder", lambda: (object(), "a" * 30))
    verify = AsyncMock(side_effect=[HTTPException(503, "do not forward"), "link_viewer"])
    monkeypatch.setattr(drive, "verify_private_drive_destination", verify)
    with patch.object(routes, "managed_storage_oauth_status", side_effect=[status, denied, status]):
        resp = client.get(path)
        assert resp.headers["cache-control"] == "no-store"
        assert resp.json()["reconnect_required"] is True
        assert not resp.json()["upload_ready"]
        assert "owner@example.com" not in resp.text and "do not forward" not in resp.text
        assert client.get(path).json()["upload_ready"]
    monkeypatch.delenv("CAM_ETSY_IMAGEGEN_DRIVE_OWNER_EMAIL")
    assert not client.get(path).json()["reconnect_required"]



def test_cancelled_drive_consent_returns_to_recovery_without_echoing_provider_input():
    app = FastAPI()
    app.include_router(routes.router, prefix="/api")
    with patch.object(routes, "consume_state_details", return_value=(None, "imagegen_storage_connect:t:u")):
        response = TestClient(app).get("/api/auth/google/callback", params={
            "state": "bound", "error": "access_denied", "error_description": "private detail"
        }, follow_redirects=False)
    target = response.headers["location"]
    assert "managed_storage=imagegen_error" in target
    assert target.endswith("#imagegen-drive-oauth")
    assert "private" not in target and "bound" not in target


@pytest.mark.parametrize("email,writable,root,expected_match", [
    ("owner@example.com", True, "m" * 30, True),
    ("other@example.com", True, "m" * 30, False),
    ("owner@example.com", False, "m" * 30, True),
    ("owner@example.com", True, "i" * 30, True),
])
def test_managed_folder_identity_is_live_and_not_inferred_from_masked_email(monkeypatch, email, writable, root, expected_match):
    from app.modules.storage import provider_factory
    from app.providers.google.storage import GoogleDriveAssetStorage
    cfg = settings(root)
    original = dict(root_folder_configured=True, connected=True, reconnect_required=False, account_email=None)
    monkeypatch.setattr(oauth, "managed_storage_oauth_status", lambda _: dict(original))
    provider = GoogleDriveAssetStorage("test-access", root_folder_id=root)
    monkeypatch.setattr(provider_factory, "build_managed_storage_provider", lambda _: provider)
    seen = []
    def google(req):
        seen.append(req.method)
        if req.url.path.endswith("/about"):
            return httpx.Response(200, json={"user": {"emailAddress": email}})
        assert req.url.path.endswith("/files/" + root)
        return httpx.Response(200, json={"id": root, "name": "Managed test folder",
            "mimeType": oauth.GOOGLE_DRIVE_FOLDER_MIME_TYPE,
            "trashed": False, "capabilities": {"canAddChildren": writable}})
    monkeypatch.setattr(drive_io, "transport", lambda: httpx.MockTransport(google))
    result = asyncio.run(oauth.managed_storage_folder_status(cfg, imagegen_root="i" * 30, expected_email="OWNER@example.com"))
    assert result["identity_verified"] is True
    assert result["account_matches_imagegen_owner"] is expected_match
    assert result["folder_write_ready"] is writable
    assert result["distinct_from_imagegen"] is (root != "i" * 30)
    assert result["folder_name"] == "Managed test folder"
    assert result["folder_url"].endswith(root)
    assert result["account_email"] == email[0] + "***@example.com"
    assert email not in str(result)
    assert "test-access" not in str(result)
    assert seen == ["GET", "GET"]


def test_managed_folder_check_does_not_infer_account_on_network_failure(monkeypatch):
    from app.modules.storage import provider_factory
    from app.providers.google.storage import GoogleDriveAssetStorage
    cfg = settings("m" * 30)
    monkeypatch.setattr(oauth, "managed_storage_oauth_status", lambda _: dict(
        connected=True, reconnect_required=False, account_email="o***@example.com"))
    provider = GoogleDriveAssetStorage("test-access", root_folder_id="m" * 30)
    monkeypatch.setattr(provider_factory, "build_managed_storage_provider", lambda _: provider)
    async def unavailable(*args, **kwargs):
        raise httpx.ConnectError("temporary outage")
    monkeypatch.setattr(drive_io, "get", unavailable)
    result = asyncio.run(oauth.managed_storage_folder_status(cfg, imagegen_root="i" * 30, expected_email="owner@example.com"))
    assert result["connected"] is True
    assert result["reconnect_required"] is False
    assert result["identity_verified"] is False
    assert result["account_matches_imagegen_owner"] is None
    assert result["folder_write_ready"] is False


def test_legacy_manual_credential_routes_require_admin_and_cannot_replace_grant(monkeypatch):
    app = FastAPI()
    app.include_router(routes.router, prefix="/api")
    client = TestClient(app)
    paths = [("POST", "/api/auth/google/managed-storage/credential/test"),
             ("PUT", "/api/auth/google/managed-storage/credential")]
    def deny():
        raise HTTPException(403)
    app.dependency_overrides[routes.require_platform_admin] = deny
    for method, path in paths:
        assert client.request(method, path, json={"refresh_token": "synthetic-old-client-token"}).status_code == 403
    app.dependency_overrides[routes.require_platform_admin] = lambda: object()
    for method, path in paths:
        result = client.request(method, path, json={"refresh_token": "synthetic-old-client-token"})
        assert result.status_code == 410
        assert "synthetic-old-client-token" not in result.text
        assert "Reconnect Google Drive" in result.text
