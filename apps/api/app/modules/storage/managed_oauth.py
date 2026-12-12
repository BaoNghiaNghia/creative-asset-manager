from __future__ import annotations

import asyncio
import hashlib
import logging
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

import httpx
from sqlalchemy import select

from app.core.config import Settings
from app.domain.providers.contracts import StorageProviderError
from app.providers.google import drive_io
from app.modules.auth_persistence.model import OAuthConnectionModel
from app.modules.auth_persistence.repository import PersistentOAuthConnection
from app.modules.auth_persistence.service import auth_repository
from app.providers.google.auth import (
    DRIVE_WRITE_SCOPE,
    resolve_granted_scopes,
    validate_granted_scopes,
)


logger = logging.getLogger(__name__)
MANAGED_STORAGE_OAUTH_PROVIDER = "google_managed_storage"
GOOGLE_TOKEN_URI = "https://oauth2.googleapis.com/token"
GOOGLE_DRIVE_FOLDER_MIME_TYPE = "application/vnd.google-apps.folder"


@dataclass(frozen=True, slots=True)
class ManagedStorageCredential:
    access_token: str | None
    refresh_token: str | None
    connection_id: str | None = None


@dataclass(frozen=True, slots=True)
class ManagedStorageCredentialCheck:
    account_email: str | None
    saved: bool


class ManagedStorageCredentialValidationError(ValueError):
    """A supplied refresh token cannot manage the active storage folder."""


class ManagedStorageCredentialUnavailableError(RuntimeError):
    """Google could not be reached to validate a supplied refresh token."""


def _matching_rows(repository, root_folder_id: str, statuses=("active", "refresh_error")):
    rows = repository.session.scalars(
        select(OAuthConnectionModel)
        .where(
            OAuthConnectionModel.provider == MANAGED_STORAGE_OAUTH_PROVIDER,
            OAuthConnectionModel.status.in_(statuses),
        )
        .order_by(OAuthConnectionModel.updated_at.desc())
    )
    return tuple(
        row for row in rows
        if str((row.provider_metadata_json or {}).get("root_folder_id") or "").strip()
        == root_folder_id
    )


def load_managed_storage_connection(
    settings: Settings,
) -> PersistentOAuthConnection | None:
    root_folder_id = str(settings.GOOGLE_MANAGED_STORAGE_ROOT_FOLDER_ID or "").strip()
    if not root_folder_id or not settings.PERSISTENT_AUTH_ENABLED:
        return None
    try:
        with auth_repository() as repository:
            for row in _matching_rows(repository, root_folder_id):
                connection = repository.load_connection(
                    provider=MANAGED_STORAGE_OAUTH_PROVIDER,
                    connection_id=row.id,
                )
                if connection is not None and connection.refresh_token:
                    return connection
    except Exception as exc:
        logger.warning(
            "managed_storage_oauth_load_failed error_type=%s",
            type(exc).__name__,
        )
    return None


def resolve_managed_storage_credential(settings: Settings) -> ManagedStorageCredential:
    connection = load_managed_storage_connection(settings)
    if connection is not None:
        return ManagedStorageCredential(
            access_token=connection.access_token,
            refresh_token=connection.refresh_token,
            connection_id=getattr(connection, "connection_id", None),
        )
    return ManagedStorageCredential(access_token=None, refresh_token=None)


def _refresh_error(retryable, code):
    return StorageProviderError("Managed Drive OAuth temporarily unavailable" if retryable else
                                "Managed Drive OAuth requires reconnection",
                                retryable=retryable, code=code)


def _load_pinned(repository, settings, connection_id, refresh_token):
    # Never reuse a token after the operator changes the managed root/grant.
    row = repository.session.scalar(select(OAuthConnectionModel).where(
        OAuthConnectionModel.id == connection_id,
        OAuthConnectionModel.provider == MANAGED_STORAGE_OAUTH_PROVIDER,
        OAuthConnectionModel.status.in_(("active", "refresh_error")),
    ))
    if row is None or (row.provider_metadata_json or {}).get("root_folder_id") != settings.GOOGLE_MANAGED_STORAGE_ROOT_FOLDER_ID:
        raise _refresh_error(False, "managed_storage_connection_changed")
    conn = repository.load_connection(provider=MANAGED_STORAGE_OAUTH_PROVIDER, connection_id=connection_id)
    if conn is None or conn.refresh_token != refresh_token:
        raise _refresh_error(False, "managed_storage_connection_changed")
    return conn


def _owned_row(repository, connection_id, owner):
    return repository.session.scalar(select(OAuthConnectionModel).where(
        OAuthConnectionModel.id == connection_id,
        OAuthConnectionModel.provider == MANAGED_STORAGE_OAUTH_PROVIDER,
        OAuthConnectionModel.refresh_claimed_by == owner,
    ).with_for_update())


async def get_managed_storage_access_token(settings: Settings, connection_id: str, refresh_token: str, *, rejected_access_token: str | None = None) -> str:
    """Encrypted DB cache plus the existing cross-process OAuth refresh lease.

    Every call checks the pinned connection. Network I/O never holds a DB row
    lock; refresh commit revalidates the owner, credential and destination.
    """
    owner = "managed-drive-" + secrets.token_hex(16)
    deadline = time.monotonic() + 32
    conn = None
    while True:
        with auth_repository() as repository:
            conn = _load_pinned(repository, settings, connection_id, refresh_token)
            if (conn.expires_at > time.time() + 60 and conn.access_token != "pending-refresh"
                    and conn.access_token != rejected_access_token):
                return conn.access_token
            claimed = repository.claim_refresh(tenant_id=conn.tenant_id,
                connection_id=connection_id, owner=owner, lease_seconds=max(60, settings.AUTH_REFRESH_LEASE_SECONDS))
        if claimed:
            break
        if time.monotonic() >= deadline:
            raise _refresh_error(True, "managed_storage_refresh_busy")
        await asyncio.sleep(0.25)
    committed = False
    try:
        with auth_repository() as repository:
            row = _owned_row(repository, connection_id, owner)
            if row is None:
                raise _refresh_error(True, "managed_storage_refresh_lost")
            current = _load_pinned(repository, settings, connection_id, refresh_token)
            if (current.expires_at > time.time() + 60 and current.access_token != "pending-refresh"
                    and current.access_token != rejected_access_token):
                row.refresh_claimed_by = None
                row.refresh_lease_expires_at = None
                committed = True
                return current.access_token
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(12, connect=5),
                                         transport=drive_io.transport()) as client:
                response = await client.post(GOOGLE_TOKEN_URI, data={
                    "client_id": settings.GOOGLE_CLIENT_ID,
                    "client_secret": settings.GOOGLE_CLIENT_SECRET,
                    "refresh_token": refresh_token, "grant_type": "refresh_token",
                })
            payload = response.json()
            if response.status_code >= 400:
                if response.status_code in (400, 401) and payload.get("error") == "invalid_client":
                    raise _refresh_error(True, "managed_storage_client_invalid")
                permanent = response.status_code in (400, 401) and payload.get("error") == "invalid_grant"
                raise _refresh_error(not permanent, "managed_storage_refresh_rejected" if permanent else "managed_storage_refresh_transient")
            token = payload.get("access_token")
            lifetime = float(payload.get("expires_in", 3600))
            if not isinstance(token, str) or not token or not 0 < lifetime <= 86400:
                raise ValueError("invalid token response")
        except (httpx.HTTPError, ValueError, TypeError, AttributeError) as exc:
            raise _refresh_error(True, "managed_storage_refresh_transient") from exc
        with auth_repository() as repository:
            row = _owned_row(repository, connection_id, owner)
            if row is None:
                raise _refresh_error(True, "managed_storage_refresh_lost")
            _load_pinned(repository, settings, connection_id, refresh_token)
            repository.finish_refresh(tenant_id=conn.tenant_id, connection_id=connection_id,
                owner=owner, access_token=token, refresh_token=payload.get("refresh_token") or refresh_token,
                expires_at=datetime.now(timezone.utc) + timedelta(seconds=lifetime), token_type="Bearer")
        committed = True
        return token
    except StorageProviderError as exc:
        with auth_repository() as repository:
            row = _owned_row(repository, connection_id, owner)
            if row is not None:
                try:
                    _load_pinned(repository, settings, connection_id, refresh_token)
                except StorageProviderError:
                    pass
                else:
                    repository.fail_refresh(tenant_id=conn.tenant_id, connection_id=connection_id,
                        owner=owner, code=exc.code, retryable=exc.retryable)
        raise
    finally:
        if not committed:
            # Cancellation, rotation or failure must not leave a stale claim.
            try:
                with auth_repository() as repository:
                    row = _owned_row(repository, connection_id, owner)
                    if row is not None:
                        row.refresh_claimed_by = None
                        row.refresh_lease_expires_at = None
            except Exception:
                logger.warning("managed_storage_refresh_release_failed")


def _masked_email(value: str | None) -> str | None:
    email = str(value or "").strip()
    if not email or "@" not in email:
        return None
    local, domain = email.rsplit("@", 1)
    return f"{local[:1]}***@{domain}"


def mark_managed_storage_reconnect_required(
    settings: Settings, *, code: str = "managed_storage_credentials_rejected"
) -> int:
    """Persist a permanent managed-storage credential failure for operator visibility."""
    root_folder_id = str(settings.GOOGLE_MANAGED_STORAGE_ROOT_FOLDER_ID or "").strip()
    if not root_folder_id or not settings.PERSISTENT_AUTH_ENABLED:
        return 0
    updated = 0
    try:
        with auth_repository() as repository:
            for row in _matching_rows(repository, root_folder_id):
                row.status = "reconnect_required"
                row.refresh_error_json = {
                    "code": str(code or "managed_storage_credentials_rejected")[:100],
                    "retryable": False,
                    "occurred_at": datetime.now(timezone.utc).isoformat(),
                }
                row.updated_at = datetime.now(timezone.utc)
                repository.audit(
                    "reconnect_required",
                    tenant_id=row.tenant_id,
                    provider=row.provider,
                    connection_id=row.id,
                    actor_id=row.provider_account_id,
                    detail={"code": row.refresh_error_json["code"], "retryable": False},
                )
                updated += 1
    except Exception as exc:
        logger.warning(
            "managed_storage_reconnect_mark_failed error_type=%s",
            type(exc).__name__,
        )
    return updated


def managed_storage_oauth_status(settings: Settings) -> dict[str, Any]:
    root_folder_id = str(settings.GOOGLE_MANAGED_STORAGE_ROOT_FOLDER_ID or "").strip()
    result: dict[str, Any] = {
        "root_folder_configured": bool(root_folder_id),
        "connected": False, "source": "none", "account_email": None,
        "updated_at": None, "last_refresh_at": None,
        "reconnect_required": bool(root_folder_id),
        "credential_state": "not_connected", "error_code": None,
    }
    if root_folder_id and not settings.PERSISTENT_AUTH_ENABLED:
        result.update(credential_state="status_unavailable", reconnect_required=False)
    if root_folder_id and settings.PERSISTENT_AUTH_ENABLED:
        try:
            with auth_repository() as repository:
                rows = _matching_rows(repository, root_folder_id)
                rejected = not rows
                if rejected:
                    rows = _matching_rows(repository, root_folder_id, ("reconnect_required",))
                if rows:
                    row = rows[0]
                    connection = None if rejected else repository.load_connection(
                        provider=MANAGED_STORAGE_OAUTH_PROVIDER, connection_id=row.id)
                    connected = bool(connection and connection.refresh_token)
                    err = getattr(row, "refresh_error_json", None)
                    code = err.get("code") if isinstance(err, dict) else None
                    refresh_at = getattr(row, "last_refresh_at", None)
                    result.update({
                        "connected": connected, "source": "database",
                        "account_email": _masked_email(row.account_email),
                        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
                        "last_refresh_at": refresh_at.isoformat() if isinstance(refresh_at, datetime) else None,
                        "reconnect_required": not connected,
                        "credential_state": row.status,
                        "error_code": code if isinstance(code, str) and code in {
                            "google_refresh_token_rejected", "managed_storage_refresh_rejected",
                            "managed_storage_refresh_transient", "managed_storage_credentials_rejected",
                            "token_decryption_failed", "managed_storage_client_invalid",
                        } else None,
                    })
        except Exception as exc:
            logger.warning("managed_storage_oauth_status_failed error_type=%s", type(exc).__name__)
            result["credential_state"] = "status_unavailable"
            result["reconnect_required"] = False
    return result


async def managed_storage_folder_status(settings: Settings, *, imagegen_root: str, expected_email: str) -> dict[str, Any]:
    """Admin-only presentation check. Keep both root-scoped grants independent.

    A stored email (especially a masked email) is not proof of account identity.
    Ask Drive for the actual OAuth identity and exact folder's write capability.
    Never modify sharing, create files or replace tokens to establish identity.
    """
    import re
    from app.modules.storage.provider_factory import build_managed_storage_provider
    from app.providers.google.storage import GoogleDriveAssetStorage

    state = managed_storage_oauth_status(settings)
    root = str(settings.GOOGLE_MANAGED_STORAGE_ROOT_FOLDER_ID or "").strip()
    imagegen_root = str(imagegen_root or "").strip()
    expected = str(expected_email or "").strip().casefold()
    valid = bool(re.fullmatch(r"[A-Za-z0-9_-]{10,128}", root))
    state.update(
        folder_url=f"https://drive.google.com/drive/folders/{root}" if valid else None,
        folder_name=None, folder_write_ready=False, identity_verified=False,
        account_matches_imagegen_owner=None,
        distinct_from_imagegen=bool(valid and re.fullmatch(r"[A-Za-z0-9_-]{10,128}", imagegen_root) and root != imagegen_root),
        folder_check="not_verified",
    )
    if not valid or not state["connected"] or state["reconnect_required"]:
        return state

    async def inspect_folder():
        provider = build_managed_storage_provider(settings)
        if not isinstance(provider, GoogleDriveAssetStorage):
            return
        token = await provider.get_access_token()
        async with httpx.AsyncClient(timeout=httpx.Timeout(8, connect=4), transport=drive_io.transport()) as client:
            headers = {"Authorization": f"Bearer {token}"}
            about, folder = await asyncio.gather(
                drive_io.get(client, "https://www.googleapis.com/drive/v3/about", headers=headers,
                             params={"fields": "user(emailAddress)"}),
                drive_io.get(client, f"https://www.googleapis.com/drive/v3/files/{root}", headers=headers,
                             params={"fields": "id,name,mimeType,trashed,capabilities(canAddChildren)", "supportsAllDrives": "true"}),
            )
        if about.status_code == 200:
            email = str((about.json().get("user") or {}).get("emailAddress") or "").strip().casefold()
            if "@" in email:
                state.update(account_email=_masked_email(email), identity_verified=True,
                             account_matches_imagegen_owner=(email == expected) if "@" in expected else None)
        if folder.status_code == 200:
            value = folder.json()
            exact = value.get("id") == root and value.get("mimeType") == GOOGLE_DRIVE_FOLDER_MIME_TYPE and value.get("trashed") is not True
            if exact:
                state["folder_name"] = str(value.get("name") or "")[:160] or None
                state["folder_write_ready"] = (value.get("capabilities") or {}).get("canAddChildren") is True
            state["folder_check"] = "ready" if state["folder_write_ready"] else "no_write_access"
        elif folder.status_code in (403, 404):
            state["folder_check"] = "no_write_access"

    try:
        await asyncio.wait_for(inspect_folder(), timeout=15)
    except Exception as exc:
        logger.info("managed_storage_folder_check_unavailable type=%s", type(exc).__name__)
    # A rejected token can have changed the persisted connection while checking.
    latest = managed_storage_oauth_status(settings)
    if latest.get("reconnect_required") or not latest.get("connected"):
        state.update(latest, folder_write_ready=False, identity_verified=False,
                     account_matches_imagegen_owner=None, folder_check="not_verified")
    return state


def _persist_validated_connection(
    *,
    tenant_id: str,
    initiating_user_id: str,
    root_folder_id: str,
    account_id: str,
    account_email: str | None,
    access_token: str,
    refresh_token: str,
    expires_at: datetime,
    scopes: Iterable[str],
) -> None:
    # Scope new grants to the destination. Legacy grants remain readable.
    scoped_account_id = "root:" + hashlib.sha256(
        (root_folder_id + chr(0) + account_id).encode()
    ).hexdigest()
    with auth_repository() as repository:
        connection = repository.upsert_connection(
            tenant_id=tenant_id,
            provider=MANAGED_STORAGE_OAUTH_PROVIDER,
            provider_account_id=scoped_account_id,
            connection_purpose="managed_storage",
            account_email=account_email,
            access_token=access_token,
            refresh_token=refresh_token,
            expires_at=expires_at,
            scopes=list(scopes),
            token_type="Bearer",
            provider_metadata={
                "connection_purpose": "managed_storage",
                "root_folder_id": root_folder_id,
                "connected_by_user_id": initiating_user_id,
            },
        )
        # Reconnection supersedes every in-flight refresh of this credential.
        connection.refresh_claimed_by = None
        connection.refresh_lease_expires_at = None
        for row in _matching_rows(repository, root_folder_id):
            if row.id != connection.id:
                row.status = "revoked"
                row.revoked_at = datetime.now(timezone.utc)
                row.refresh_claimed_by = None
                row.refresh_lease_expires_at = None
        repository.session.flush()


async def save_managed_storage_refresh_token_unverified(
    settings: Settings,
    refresh_token: str,
    *,
    tenant_id: str,
    initiating_user_id: str,
) -> ManagedStorageCredentialCheck:
    """Persist a manually supplied token without making a Google API request.

    The worker will refresh this token on its first storage operation. Use the
    explicit test endpoint to validate Drive-folder access before enabling
    cleanup or relying on managed storage.
    """
    token = str(refresh_token or "").strip()
    root_folder_id = str(settings.GOOGLE_MANAGED_STORAGE_ROOT_FOLDER_ID or "").strip()
    if not settings.PERSISTENT_AUTH_ENABLED:
        raise ManagedStorageCredentialValidationError(
            "Persistent authentication is not enabled."
        )
    if not root_folder_id:
        raise ManagedStorageCredentialValidationError(
            "Managed Storage root folder is not configured."
        )
    if len(token) < 16 or len(token) > 4096:
        raise ManagedStorageCredentialValidationError(
            "Refresh token format is invalid."
        )
    _persist_validated_connection(
        tenant_id=tenant_id,
        initiating_user_id=initiating_user_id,
        root_folder_id=root_folder_id,
        account_id="managed-storage-manual",
        account_email=None,
        access_token="pending-refresh",
        refresh_token=token,
        expires_at=datetime.now(timezone.utc),
        scopes=(DRIVE_WRITE_SCOPE,),
    )
    return ManagedStorageCredentialCheck(account_email=None, saved=True)


async def check_managed_storage_refresh_token(
    settings: Settings,
    refresh_token: str,
    *,
    tenant_id: str,
    initiating_user_id: str,
    save: bool,
) -> ManagedStorageCredentialCheck:
    """Validate a manually supplied token and optionally persist it encrypted."""
    token = str(refresh_token or "").strip()
    root_folder_id = str(settings.GOOGLE_MANAGED_STORAGE_ROOT_FOLDER_ID or "").strip()
    client_id = str(settings.GOOGLE_CLIENT_ID or "").strip()
    client_secret = str(settings.GOOGLE_CLIENT_SECRET or "").strip()
    if not settings.PERSISTENT_AUTH_ENABLED:
        raise ManagedStorageCredentialValidationError(
            "Persistent authentication is not enabled."
        )
    if not root_folder_id or not client_id or not client_secret:
        raise ManagedStorageCredentialValidationError(
            "Managed Storage OAuth configuration is incomplete."
        )
    if len(token) < 16 or len(token) > 4096:
        raise ManagedStorageCredentialValidationError(
            "Refresh token format is invalid."
        )
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(25, connect=8)) as client:
            token_response = await client.post(
                GOOGLE_TOKEN_URI,
                data={
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "refresh_token": token,
                    "grant_type": "refresh_token",
                },
            )
            if token_response.status_code in {408, 425, 429, 500, 502, 503, 504}:
                raise ManagedStorageCredentialUnavailableError(
                    "Google token validation is temporarily unavailable."
                )
            if token_response.status_code >= 400:
                raise ManagedStorageCredentialValidationError(
                    "Google rejected the refresh token."
                )
            token_payload = token_response.json()
            access_token = str(token_payload.get("access_token") or "").strip()
            if not access_token:
                raise ManagedStorageCredentialUnavailableError(
                    "Google returned no access token."
                )
            granted_scopes = tuple(
                scope for scope in str(token_payload.get("scope") or "").split()
                if scope
            )
            if granted_scopes and DRIVE_WRITE_SCOPE not in granted_scopes:
                raise ManagedStorageCredentialValidationError(
                    "The refresh token does not include Google Drive write access."
                )
            headers = {"Authorization": f"Bearer {access_token}"}
            about_response = await client.get(
                "https://www.googleapis.com/drive/v3/about",
                params={"fields": "user(displayName,emailAddress,permissionId)"},
                headers=headers,
            )
            folder_response = await client.get(
                f"https://www.googleapis.com/drive/v3/files/{root_folder_id}",
                params={
                    "fields": "id,mimeType,trashed,capabilities(canAddChildren)",
                    "supportsAllDrives": "true",
                },
                headers=headers,
            )
    except (httpx.TimeoutException, httpx.NetworkError) as exc:
        raise ManagedStorageCredentialUnavailableError(
            "Google token validation is temporarily unavailable."
        ) from exc
    for response in (about_response, folder_response):
        if response.status_code in {408, 425, 429, 500, 502, 503, 504}:
            raise ManagedStorageCredentialUnavailableError(
                "Google Drive validation is temporarily unavailable."
            )
        if response.status_code >= 400:
            raise ManagedStorageCredentialValidationError(
                "The refresh token cannot access the active storage folder."
            )
    user = about_response.json().get("user") or {}
    account_id = str(user.get("permissionId") or "").strip()
    account_email = str(user.get("emailAddress") or "").strip() or None
    folder = folder_response.json()
    capabilities = folder.get("capabilities") or {}
    if (
        not account_id
        or folder.get("mimeType") != GOOGLE_DRIVE_FOLDER_MIME_TYPE
        or bool(folder.get("trashed"))
        or not bool(capabilities.get("canAddChildren"))
    ):
        raise ManagedStorageCredentialValidationError(
            "The selected Google account cannot manage files in the active storage folder."
        )
    try:
        lifetime = max(0, int(token_payload.get("expires_in", 3600)))
    except (TypeError, ValueError):
        lifetime = 3600
    scopes = granted_scopes or (DRIVE_WRITE_SCOPE,)
    if save:
        _persist_validated_connection(
            tenant_id=tenant_id,
            initiating_user_id=initiating_user_id,
            root_folder_id=root_folder_id,
            account_id=account_id,
            account_email=account_email,
            access_token=access_token,
            refresh_token=token,
            expires_at=datetime.now(timezone.utc) + timedelta(seconds=lifetime),
            scopes=scopes,
        )
    return ManagedStorageCredentialCheck(
        account_email=_masked_email(account_email),
        saved=save,
    )


async def persist_managed_storage_connection(
    credentials,
    *,
    tenant_id: str,
    initiating_user_id: str,
    root_folder_id: str,
    granted_scopes: Iterable[str] | None = None,
) -> dict[str, Any]:
    scopes = tuple(granted_scopes or resolve_granted_scopes(credentials))
    validate_granted_scopes(credentials, require_write=True, scopes=scopes)
    refresh_token = str(credentials.refresh_token or "").strip()
    if not refresh_token:
        raise PermissionError(
            "Google did not return a refresh token. Revoke the previous grant and reconnect."
        )
    async with httpx.AsyncClient(timeout=20) as client:
        headers = {"Authorization": f"Bearer {credentials.token}"}
        profile_response = await client.get(
            "https://openidconnect.googleapis.com/v1/userinfo",
            headers=headers,
        )
        profile_response.raise_for_status()
        profile = profile_response.json()
        folder_response = await client.get(
            f"https://www.googleapis.com/drive/v3/files/{root_folder_id}",
            params={
                "fields": "id,mimeType,trashed,capabilities(canAddChildren)",
                "supportsAllDrives": "true",
            },
            headers=headers,
        )
        folder_response.raise_for_status()
        folder = folder_response.json()
    capabilities = folder.get("capabilities") or {}
    if (
        folder.get("mimeType") != GOOGLE_DRIVE_FOLDER_MIME_TYPE
        or bool(folder.get("trashed"))
        or not bool(capabilities.get("canAddChildren"))
    ):
        raise PermissionError(
            "The selected Google account cannot manage files in the active storage folder."
        )
    account_id = str(profile.get("sub") or "").strip()
    if not account_id:
        raise ValueError("Google profile has no account identity")
    expiry = credentials.expiry or datetime.now(timezone.utc) + timedelta(seconds=3500)
    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=timezone.utc)
    _persist_validated_connection(
        tenant_id=tenant_id, initiating_user_id=initiating_user_id,
        root_folder_id=root_folder_id, account_id=account_id,
        account_email=profile.get("email"), access_token=credentials.token,
        refresh_token=refresh_token, expires_at=expiry,
        scopes=scopes or (DRIVE_WRITE_SCOPE,),
    )
    return {
        "connected": True,
        "account_email": _masked_email(profile.get("email")),
    }