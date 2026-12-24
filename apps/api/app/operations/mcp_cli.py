from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
from typing import Any, Sequence

from sqlalchemy import func, select

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.modules.assets.model import ExternalSourceModel
from app.modules.auth_persistence.model import (
    AuthAuditEventModel,
    TenantMembershipModel,
    TenantModel,
    UserModel,
)
from app.modules.authorization.model import MembershipRoleModel, RoleModel
from app.modules.authorization.seed import PERMISSION_DEFINITIONS
from app.modules.mcp.model import McpApiCredentialModel
from app.modules.mcp.repository import McpCredentialRepository

DEFAULT_PHASE1_PERMISSIONS = ("assets.read", "search.read", "realistic_review_ugc.read", "etsy_spy.read")


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _serialize_credential(record: McpApiCredentialModel) -> dict[str, Any]:
    return {
        "credential_id": record.id,
        "tenant_id": record.tenant_id,
        "user_id": record.user_id,
        "membership_id": record.membership_id,
        "name": record.name,
        "key_prefix": record.key_prefix,
        "allowed_permissions": list(record.allowed_permissions or []),
        "allow_mutations": bool(record.allow_mutations),
        "rate_limit_per_minute": int(record.rate_limit_per_minute),
        "status": record.status,
        "expires_at": _iso(record.expires_at),
        "last_used_at": _iso(record.last_used_at),
        "created_at": _iso(record.created_at),
        "revoked_at": _iso(record.revoked_at),
    }


def _validate_permissions(permissions: Sequence[str]) -> list[str]:
    cleaned = sorted({str(item).strip() for item in permissions if str(item).strip()})
    if not cleaned:
        raise ValueError("At least one permission must be specified.")
    unknown = [item for item in cleaned if item not in PERMISSION_DEFINITIONS]
    if unknown:
        raise ValueError("Unknown or disallowed MCP permission(s): " + ", ".join(unknown))
    return cleaned


def _resolve_owner(
    session,
    *,
    tenant_id: str | None = None,
    tenant_slug: str | None = None,
    user_id: str | None = None,
    user_email: str | None = None,
    auto_owner: bool = False,
) -> tuple[TenantModel, UserModel, TenantMembershipModel]:
    tenant: TenantModel | None = None
    if tenant_id:
        tenant = session.get(TenantModel, tenant_id)
    elif tenant_slug:
        tenant = session.scalar(select(TenantModel).where(TenantModel.slug == tenant_slug))
    elif auto_owner:
        default_tid = (get_settings().AUTH_DEFAULT_TENANT_ID or "").strip()
        if default_tid:
            candidate = session.get(TenantModel, default_tid)
            if candidate is not None and candidate.status == "active":
                tenant = candidate
        if tenant is None:
            active_tenants = list(
                session.scalars(
                    select(TenantModel)
                    .where(TenantModel.status == "active")
                    .order_by(TenantModel.created_at.asc())
                )
            )
            if len(active_tenants) == 1:
                tenant = active_tenants[0]
            elif len(active_tenants) > 1:
                # Prefer the active tenant with connected external sources if unambiguous.
                scored = sorted(
                    active_tenants,
                    key=lambda item: (
                        int(
                            session.scalar(
                                select(func.count(ExternalSourceModel.id)).where(
                                    ExternalSourceModel.tenant_id == item.id
                                )
                            )
                            or 0
                        ),
                        -item.created_at.timestamp() if item.created_at else 0.0,
                    ),
                    reverse=True,
                )
                tenant = scored[0]
    else:
        raise ValueError("--tenant-id (or --auto-owner) is required.")

    if tenant is None or tenant.status != "active":
        raise LookupError("Active tenant not found.")

    user: UserModel | None = None
    if user_id:
        user = session.get(UserModel, user_id)
    elif user_email:
        user = session.scalar(
            select(UserModel).where(func.lower(UserModel.primary_email) == user_email.strip().lower())
        )
    elif auto_owner:
        # Prefer an active tenant_admin in this tenant, falling back to the earliest active member.
        admin_user = session.scalar(
            select(UserModel)
            .join(TenantMembershipModel, TenantMembershipModel.user_id == UserModel.id)
            .join(
                MembershipRoleModel,
                (MembershipRoleModel.tenant_id == TenantMembershipModel.tenant_id)
                & (MembershipRoleModel.tenant_membership_id == TenantMembershipModel.id),
            )
            .join(RoleModel, RoleModel.id == MembershipRoleModel.role_id)
            .where(
                TenantMembershipModel.tenant_id == tenant.id,
                TenantMembershipModel.status == "active",
                UserModel.status == "active",
                RoleModel.tenant_id == tenant.id,
                RoleModel.role_key == "tenant_admin",
                RoleModel.status == "active",
            )
            .order_by(TenantMembershipModel.created_at.asc())
        )
        if admin_user is not None:
            user = admin_user
        else:
            user = session.scalar(
                select(UserModel)
                .join(TenantMembershipModel, TenantMembershipModel.user_id == UserModel.id)
                .where(
                    TenantMembershipModel.tenant_id == tenant.id,
                    TenantMembershipModel.status == "active",
                    UserModel.status == "active",
                )
                .order_by(TenantMembershipModel.created_at.asc())
            )
    else:
        raise ValueError("--user-id (or --auto-owner) is required.")

    if user is None or user.status != "active":
        raise LookupError("Active application user not found.")

    membership = session.scalar(
        select(TenantMembershipModel).where(
            TenantMembershipModel.tenant_id == tenant.id,
            TenantMembershipModel.user_id == user.id,
            TenantMembershipModel.status == "active",
        )
    )
    if membership is None:
        raise LookupError("Active tenant membership not found for the selected user.")

    return tenant, user, membership


def create_key(
    *,
    tenant_id: str | None = None,
    user_id: str | None = None,
    name: str,
    permissions: Sequence[str],
    rate_limit_per_minute: int = 60,
    expires_in_days: int | None = None,
    allow_mutations: bool = False,
    reason: str = "",
    dry_run: bool = False,
    confirmed: bool = False,
    tenant_slug: str | None = None,
    user_email: str | None = None,
    auto_owner: bool = False,
) -> dict[str, Any]:
    validated_permissions = _validate_permissions(permissions)
    normalized_name = (name or "").strip()[:120]
    if not normalized_name:
        raise ValueError("Credential --name must not be empty.")
    if rate_limit_per_minute < 1 or rate_limit_per_minute > 1200:
        raise ValueError("--rate-limit must be between 1 and 1200 requests per minute.")
    if expires_in_days is not None and (expires_in_days < 1 or expires_in_days > 3650):
        raise ValueError("--expires-in-days must be between 1 and 3650.")
    if not dry_run and not confirmed:
        raise ValueError("Refusing to mint MCP credential without --confirm (or --dry-run).")

    expires_at = (
        datetime.now(timezone.utc) + timedelta(days=int(expires_in_days))
        if expires_in_days is not None
        else None
    )

    with SessionLocal() as session:
        tenant, user, membership = _resolve_owner(
            session,
            tenant_id=tenant_id,
            tenant_slug=tenant_slug,
            user_id=user_id,
            user_email=user_email,
            auto_owner=auto_owner,
        )
        if dry_run:
            return {
                "dry_run": True,
                "tenant_id": tenant.id,
                "tenant_slug": tenant.slug,
                "user_id": user.id,
                "user_email": user.primary_email,
                "membership_id": membership.id,
                "name": normalized_name,
                "allowed_permissions": validated_permissions,
                "allow_mutations": bool(allow_mutations),
                "rate_limit_per_minute": int(rate_limit_per_minute),
                "expires_at": _iso(expires_at),
                "api_key": None,
            }

        repo = McpCredentialRepository(session)
        record, raw_token = repo.create_credential(
            tenant_id=tenant.id,
            user_id=user.id,
            membership_id=membership.id,
            name=normalized_name,
            allowed_permissions=validated_permissions,
            allow_mutations=bool(allow_mutations),
            rate_limit_per_minute=int(rate_limit_per_minute),
            expires_at=expires_at,
            created_by_user_id=user.id,
        )
        session.add(
            AuthAuditEventModel(
                tenant_id=tenant.id,
                actor_id=user.id,
                action="mcp_credential_created",
                detail_json={
                    "credential_id": record.id,
                    "key_prefix": record.key_prefix,
                    "name": record.name,
                    "allowed_permissions": validated_permissions,
                    "allow_mutations": bool(allow_mutations),
                    "rate_limit_per_minute": int(rate_limit_per_minute),
                    "expires_at": _iso(expires_at),
                    "reason": (reason or "operator_cli")[:500],
                },
            )
        )
        session.commit()
        summary = _serialize_credential(record)
        summary.update(
            {
                "dry_run": False,
                "tenant_slug": tenant.slug,
                "user_email": user.primary_email,
                "api_key": raw_token,
            }
        )
        return summary


def list_keys(*, tenant_id: str | None = None) -> dict[str, Any]:
    with SessionLocal() as session:
        records = McpCredentialRepository(session).list_credentials(tenant_id=tenant_id)
        return {
            "credentials": [_serialize_credential(record) for record in records],
        }


def revoke_key(
    *,
    credential_id: str,
    tenant_id: str | None = None,
    reason: str = "",
    confirmed: bool = False,
) -> dict[str, Any]:
    if not confirmed:
        raise ValueError("Refusing to revoke MCP credential without --confirm.")
    with SessionLocal() as session:
        record = McpCredentialRepository(session).revoke_credential(
            credential_id=credential_id,
            tenant_id=tenant_id,
        )
        session.add(
            AuthAuditEventModel(
                tenant_id=record.tenant_id,
                actor_id=record.user_id,
                action="mcp_credential_revoked",
                detail_json={
                    "credential_id": record.id,
                    "key_prefix": record.key_prefix,
                    "reason": (reason or "operator_revoke")[:500],
                },
            )
        )
        session.commit()
        return _serialize_credential(record)


def _print_pretty_created(payload: dict[str, Any]) -> None:
    if payload.get("dry_run"):
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return
    public_url = (get_settings().PUBLIC_APP_URL or "https://creative-assets.ddns.net").rstrip("/")
    mcp_url = f"{public_url}/api/v1/mcp"
    snippet = {
        "mcpServers": {
            "cam": {
                "serverUrl": mcp_url,
                "headers": {
                    "Authorization": f"Bearer {payload['api_key']}",
                },
            }
        }
    }
    print("=== CAM MCP KEY CREATED (SAVE NOW - SHOWN ONCE ONLY) ===")
    print(f"Credential ID : {payload['credential_id']}")
    print(f"Name          : {payload['name']}")
    print(f"Tenant        : {payload['tenant_id']} ({payload.get('tenant_slug') or '-'})")
    print(f"Owner User    : {payload['user_id']} ({payload.get('user_email') or '-'})")
    print(f"Permissions   : {', '.join(payload['allowed_permissions'])}")
    print(f"Rate Limit    : {payload['rate_limit_per_minute']} req/min")
    print(f"Expires At    : {payload['expires_at'] or 'never'}")
    print(f"MCP Endpoint  : {mcp_url}")
    print(f"Bearer Key    : {payload['api_key']}")
    print("")
    print("--- Copy into mcp_config.json ---")
    print(json.dumps(snippet, indent=2, ensure_ascii=False))


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.operations.mcp_cli")
    sub = parser.add_subparsers(dest="command", required=True)

    create = sub.add_parser("create-key", aliases=["create"])
    create.add_argument("--tenant-id", default=None)
    create.add_argument("--tenant-slug", default=None)
    create.add_argument("--user-id", default=None)
    create.add_argument("--user-email", default=None)
    create.add_argument("--auto-owner", action="store_true")
    create.add_argument("--name", required=True)
    create.add_argument(
        "--permissions",
        default=",".join(DEFAULT_PHASE1_PERMISSIONS),
        help="Comma-separated permission keys (default: assets.read,search.read)",
    )
    create.add_argument("--rate-limit", type=int, default=60)
    create.add_argument("--expires-in-days", type=int, default=None)
    create.add_argument("--allow-mutations", action="store_true")
    create.add_argument("--reason", default="Operator CLI provisioning")
    create.add_argument("--dry-run", action="store_true")
    create.add_argument("--confirm", action="store_true")
    create.add_argument("--pretty", action="store_true")

    listed = sub.add_parser("list-keys", aliases=["list"])
    listed.add_argument("--tenant-id", default=None)

    revoke = sub.add_parser("revoke-key", aliases=["revoke"])
    revoke.add_argument("--credential-id", required=True)
    revoke.add_argument("--tenant-id", default=None)
    revoke.add_argument("--reason", default="Operator CLI revocation")
    revoke.add_argument("--confirm", action="store_true")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.command in {"create-key", "create"}:
        perms = [item.strip() for item in str(args.permissions).split(",") if item.strip()]
        result = create_key(
            tenant_id=args.tenant_id,
            tenant_slug=args.tenant_slug,
            user_id=args.user_id,
            user_email=args.user_email,
            auto_owner=bool(args.auto_owner),
            name=args.name,
            permissions=perms,
            rate_limit_per_minute=args.rate_limit,
            expires_in_days=args.expires_in_days,
            allow_mutations=bool(args.allow_mutations),
            reason=args.reason,
            dry_run=bool(args.dry_run),
            confirmed=bool(args.confirm),
        )
        if args.pretty:
            _print_pretty_created(result)
        else:
            print(json.dumps(result, ensure_ascii=False))
        return 0

    if args.command in {"list-keys", "list"}:
        print(json.dumps(list_keys(tenant_id=args.tenant_id), indent=2, ensure_ascii=False))
        return 0

    if args.command in {"revoke-key", "revoke"}:
        revoked = revoke_key(
            credential_id=args.credential_id,
            tenant_id=args.tenant_id,
            reason=args.reason,
            confirmed=bool(args.confirm),
        )
        print(json.dumps(revoked, ensure_ascii=False))
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
