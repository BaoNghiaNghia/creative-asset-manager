"""Tenant-bound, VPS-only SMS integration credential.

This is a narrowly scoped alternative to a browser session, not a general
Etsy Spy bearer credential. Durable user, membership, and RBAC are checked on
every request; no principal caching or platform-admin fallback is permitted.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import stat
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

HEADER = "x-cam-sms-sync-key"
ROLE_KEY = "cam_sms_sync_service"
PERMISSIONS = frozenset({"etsy_spy.read", "etsy_spy.manage"})
CREDENTIAL_PATH = Path("/etc/creative-asset-manager/sms-sync-auth.json")
TOKEN_PATH = Path("/etc/creative-asset-manager/sms-sync.key")
_TOKEN = re.compile(r"cam_sms_[A-Za-z0-9_-]{43}")
_SHA = re.compile(r"[0-9a-f]{64}")
_TENANT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,254}")
_PATH = re.compile(
    r"/api/v1/etsy-spy/listings/[0-9]{5,20}/"
    r"(listing-idea-preflight|sms-sync-readback|"
    r"sms-mockups-incremental-prepare|sms-mockups-incremental-readback)"
)
_ROUTE_PERMISSIONS = {
    ("GET", "listing-idea-preflight"): "etsy_spy.read",
    ("POST", "sms-sync-readback"): "etsy_spy.manage",
    ("POST", "sms-mockups-incremental-prepare"): "etsy_spy.manage",
    ("POST", "sms-mockups-incremental-readback"): "etsy_spy.manage",
}


@dataclass(frozen=True, slots=True)
class SmsSyncCredential:
    tenant_id: str
    user_id: str
    sha256: str
    expires_at: datetime


def read_credential(path: Path | None = None) -> SmsSyncCredential | None:
    """Fail closed when absent, malformed, expired, or not root controlled."""
    path = CREDENTIAL_PATH if path is None else path
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as file:
            info = os.fstat(file.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
                    or stat.S_IMODE(info.st_mode) & ~0o640
                    or info.st_size > 4096):
                return None
            raw = file.read(4097)
        if len(raw) > 4096:
            return None
        value = json.loads(raw)
        if not isinstance(value, dict) or set(value) != {
            "version", "tenant_id", "user_id", "sha256", "expires_at"
        } or type(value["version"]) is not int or value["version"] != 1:
            return None
        tenant, user, digest = value["tenant_id"], value["user_id"], value["sha256"]
        if (not isinstance(tenant, str) or not _TENANT.fullmatch(tenant)
                or not isinstance(user, str) or str(UUID(user)) != user
                or not isinstance(digest, str) or not _SHA.fullmatch(digest)):
            return None
        expires = datetime.fromisoformat(value["expires_at"])
        if expires.tzinfo is None or expires <= datetime.now(timezone.utc):
            return None
        return SmsSyncCredential(tenant, user, digest, expires)
    except (OSError, ValueError, TypeError, AttributeError, OverflowError):
        return None


def has_service_header(request) -> bool:
    headers = getattr(request, "headers", None)
    return headers is not None and HEADER in headers


def route_permission(request) -> str | None:
    scope = getattr(request, "scope", {})
    path = scope.get("path", "")
    if path == "/api/v1/etsy-spy/sms-listing-ideas/snapshot":
        return {"GET": "etsy_spy.read", "POST": "etsy_spy.manage"}.get(scope.get("method"))
    match = _PATH.fullmatch(path)
    if not match:
        return None
    return _ROUTE_PERMISSIONS.get((scope.get("method"), match.group(1)))


class SmsSyncAuthError(PermissionError):
    def __init__(self, status: int, message: str):
        self.status = status
        super().__init__(message)


def verify_service_request(request) -> tuple[SmsSyncCredential, str, str]:
    def unauthorized():
        return SmsSyncAuthError(401, "Invalid or unavailable SMS service credential")

    values = request.headers.getlist(HEADER)
    if len(values) != 1 or not _TOKEN.fullmatch(values[0]):
        raise unauthorized()
    credential = read_credential()
    if credential is None:
        raise unauthorized()
    presented = hashlib.sha256(values[0].encode("ascii")).hexdigest()
    if not hmac.compare_digest(presented, credential.sha256):
        raise unauthorized()
    # Never accept the service credential through a proxied/browser request.
    # The actual peer AND the absence of forwarding headers are checked.
    if (getattr(getattr(request, "client", None), "host", None)
            not in {"127.0.0.1", "::1"}
            or any(name == "forwarded" or name.startswith("x-forwarded-")
                   or name in {"x-real-ip", "origin", "sec-fetch-site"}
                   for name in request.headers.keys())):
        raise SmsSyncAuthError(403, "SMS service credential requires direct VPS access")
    permission = route_permission(request)
    if permission is None:
        raise SmsSyncAuthError(403, "SMS service credential is not authorized for this route")
    return credential, permission, presented


def service_rbac_allowed(effective, permission: str, *, has_oauth: bool,
                         platform_admin: bool) -> bool:
    return bool(
        effective.membership_id
        and effective.roles == frozenset({ROLE_KEY})
        and effective.permissions.issubset(PERMISSIONS)
        and permission in effective.permissions
        and not has_oauth
        and not platform_admin
        # This service uses explicit role permissions, never navbar-derived
        # permissions (which can expand a role's grants).
        and effective.navigation_modules is None
    )


def authenticate_sms_sync_service(request):
    # Late imports avoid a central principal dependency cycle and keep the
    # credential parser and route policy independently testable.
    from sqlalchemy import select
    from app.core.database import SessionLocal
    from app.modules.auth_persistence.model import UserIdentityModel
    from app.modules.authorization.platform_admin import PlatformAdminService
    from app.modules.authorization.service import TenantAuthorizationService
    from app.modules.authorization.principal import CurrentPrincipal, authorization_error

    try:
        credential, permission, presented = verify_service_request(request)
    except SmsSyncAuthError as exc:
        raise authorization_error(
            exc.status, "authentication_required" if exc.status == 401 else "permission_required",
            str(exc),
        ) from None
    with SessionLocal() as database:
        effective = TenantAuthorizationService(database).get_effective_permissions(
            tenant_id=credential.tenant_id, user_id=credential.user_id,
        )
        has_oauth = database.scalar(select(UserIdentityModel.id).where(
            UserIdentityModel.user_id == credential.user_id
        ).limit(1)) is not None
        if not service_rbac_allowed(
            effective, permission, has_oauth=has_oauth,
            platform_admin=PlatformAdminService(database).is_platform_admin(credential.user_id),
        ):
            raise authorization_error(403, "permission_required",
                                       "SMS service membership or permission is inactive")
    return CurrentPrincipal(
        user_id=credential.user_id,
        active_tenant_id=credential.tenant_id,
        membership_id=effective.membership_id,
        external_identity=None,
        effective_roles=effective.roles,
        effective_permissions=effective.permissions,
        platform_admin=False,
        session_id=presented,
        authorization_source="sms_sync_service_key_v1",
        navigation_modules=effective.navigation_modules,
    )
