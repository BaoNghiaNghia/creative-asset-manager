"""Explicit, root-operated enrollment of one tenant's SMS service identity.

Do not print or export the API key. This command uses existing application RBAC
services, creates no OAuth identity and grants no platform role.
"""
from __future__ import annotations

import argparse
import grp
import hashlib
import json
import os
import secrets
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import select

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.modules.auth_persistence.model import AuthAuditEventModel, TenantModel, UserModel
from app.modules.auth_persistence.tenant_membership import TenantMembershipService
from app.modules.authorization.model import RoleModel
from app.modules.authorization.service import TenantAuthorizationService
from app.modules.authorization.sms_sync_service_auth import (
    CREDENTIAL_PATH, TOKEN_PATH, PERMISSIONS, ROLE_KEY, read_credential,
)


def _write_new(path: Path, value: bytes, *, mode: int, gid: int,
               created: list[Path]) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    created.append(path)
    with os.fdopen(fd, "wb") as file:
        os.fchown(file.fileno(), 0, gid)
        file.write(value)
        file.flush()
        os.fsync(file.fileno())
        os.fchmod(file.fileno(), mode)


def provision(*, tenant_id: str, days: int, reason: str) -> dict:
    settings = get_settings()
    if (os.geteuid() != 0 or settings.APP_ENV.strip().lower() not in {"production", "prod"}
            or not (settings.DATABASE_URL or "").startswith("postgresql")
            or not 1 <= days <= 90 or not reason.strip()):
        raise ValueError("Explicit production operator authorization is required")
    parent = CREDENTIAL_PATH.parent
    info = parent.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != 0
            or stat.S_IMODE(info.st_mode) & 0o022
            or TOKEN_PATH.parent != parent):
        raise ValueError("Unsafe credential directory")
    if os.path.lexists(CREDENTIAL_PATH) or os.path.lexists(TOKEN_PATH):
        raise ValueError("Credential files already exist; refusing to overwrite")
    gid = grp.getgrnam("creative-assets").gr_gid
    expires = datetime.now(timezone.utc) + timedelta(days=days)
    key = "cam_sms_" + secrets.token_urlsafe(32)
    created: list[Path] = []
    with SessionLocal() as db:
        try:
            tenant = db.get(TenantModel, tenant_id)
            if tenant is None or tenant.status != "active":
                raise ValueError("Tenant must be active")
            if db.scalar(select(RoleModel.id).where(
                RoleModel.tenant_id == tenant_id, RoleModel.role_key == ROLE_KEY
            )) is not None:
                raise ValueError("Existing service role requires manual review")
            user = UserModel(display_name="CAM SMS Sync Service", status="active")
            db.add(user)
            db.flush()
            membership = TenantMembershipService(db).add_member(
                tenant_id=tenant_id, user_id=user.id, status="active",
            )
            auth = TenantAuthorizationService(db)
            role = auth.create_custom_role(
                tenant_id=tenant_id, role_key=ROLE_KEY, name="CAM SMS Sync Service",
                permission_keys=set(PERMISSIONS),
                description="Non-interactive VPS service; API credential limited to four SMS routes.",
                actor_id="vps:sms-sync-enrollment", reason=reason,
            )
            auth.assign_role(tenant_id=tenant_id, membership_id=membership.id,
                             role_id=role.id, actor_id="vps:sms-sync-enrollment",
                             reason=reason)
            db.flush()
            effective = auth.get_effective_permissions(tenant_id=tenant_id, user_id=user.id)
            if effective.roles != frozenset({ROLE_KEY}) or effective.permissions != PERMISSIONS:
                raise ValueError("Unexpected service RBAC scope")
            db.add(AuthAuditEventModel(
                tenant_id=tenant_id, actor_id="vps:sms-sync-enrollment",
                action="sms_sync_service_enrolled",
                detail_json={"service_user_id": user.id, "role_id": role.id,
                             "expires_at": expires.isoformat(), "reason": reason[:500]},
            ))
            db.flush()
            _write_new(TOKEN_PATH, key.encode("ascii") + b"\n", mode=0o600,
                       gid=0, created=created)
            _write_new(CREDENTIAL_PATH, json.dumps({
                "version": 1, "tenant_id": tenant_id, "user_id": user.id,
                "sha256": hashlib.sha256(key.encode("ascii")).hexdigest(),
                "expires_at": expires.isoformat(),
            }).encode("utf-8") + b"\n", mode=0o640, gid=gid, created=created)
            db.commit()
        except Exception:
            db.rollback()
            for path in reversed(created):
                path.unlink(missing_ok=True)
            raise
    return {"state": "enrolled", "tenant_id": tenant_id,
            "expires_at": expires.isoformat(), "scope": "sms_sync_only"}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("status", "provision"))
    parser.add_argument("--tenant")
    parser.add_argument("--days", type=int, default=90)
    parser.add_argument("--reason", default="")
    parser.add_argument("--confirm-provision", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "status":
        credential = read_credential()
        print(json.dumps({"credential_configured": credential is not None,
                          "scope": "sms_sync_only"}))
        return 0
    if not args.confirm_provision or not args.tenant or not args.reason.strip():
        parser.error("provision requires --tenant, --reason and --confirm-provision")
    try:
        result = provision(tenant_id=args.tenant, days=args.days, reason=args.reason)
    except Exception as exc:
        # Do not expose database connection strings, key material or file content.
        print(json.dumps({"state": "blocked", "error_type": type(exc).__name__}))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
