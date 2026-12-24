from __future__ import annotations

from dataclasses import dataclass
from datetime import timezone

from fastapi import HTTPException, Request, Response
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.modules.auth_persistence.model import TenantMembershipModel, TenantModel, UserModel
from app.modules.authorization.principal import CurrentPrincipal, authorization_error
from app.modules.authorization.service import TenantAuthorizationService
from app.modules.mcp.repository import McpCredentialRepository


@dataclass(frozen=True, slots=True)
class McpAuthContext:
    credential_id: str
    tenant_id: str
    user_id: str
    membership_id: str
    key_prefix: str
    allow_mutations: bool
    rate_limit_per_minute: int
    rate_limit_remaining: int
    rate_limit_reset_seconds: int
    principal: CurrentPrincipal
    secret_hash: str = ""
    expires_at_epoch: int | None = None


def _unauthorized() -> HTTPException:
    exc = authorization_error(
        401,
        "invalid_mcp_credential",
        "Valid Bearer MCP credential is required.",
    )
    exc.headers = {"WWW-Authenticate": "Bearer", "Cache-Control": "no-store"}
    return exc


def build_principal_for_mcp_credential(session: Session, credential) -> CurrentPrincipal:
    tenant = session.get(TenantModel, credential.tenant_id)
    if tenant is None or tenant.status != "active":
        raise authorization_error(403, "tenant_inactive", "Tenant is not active.")

    user = session.get(UserModel, credential.user_id)
    if user is None or user.status != "active":
        raise authorization_error(403, "user_disabled", "Application user is disabled.")

    membership = session.get(TenantMembershipModel, credential.membership_id)
    if (
        membership is None
        or membership.tenant_id != credential.tenant_id
        or membership.user_id != credential.user_id
        or membership.status != "active"
    ):
        raise authorization_error(
            403,
            "tenant_membership_required",
            "An active tenant membership is required.",
        )

    effective = TenantAuthorizationService(session).get_effective_permissions(
        tenant_id=credential.tenant_id,
        user_id=credential.user_id,
    )
    allowed_on_key = frozenset(str(p) for p in (credential.allowed_permissions or ()) if p)
    intersected_permissions = effective.permissions & allowed_on_key

    return CurrentPrincipal(
        user_id=user.id,
        active_tenant_id=tenant.id,
        membership_id=membership.id,
        external_identity=None,
        effective_roles=effective.roles,
        effective_permissions=intersected_permissions,
        platform_admin=False,
        session_id=f"mcp:{credential.id}",
        authorization_source="mcp_api_credential",
        navigation_modules=effective.navigation_modules,
    )


def authenticate_mcp_token(
    session: Session,
    raw_token: str,
    *,
    consume_quota: bool = True,
) -> McpAuthContext:
    repository = McpCredentialRepository(session)
    credential = repository.lookup_active_by_token(raw_token)
    if credential is None:
        raise _unauthorized()

    principal = build_principal_for_mcp_credential(session, credential)

    remaining = int(credential.rate_limit_per_minute)
    retry_after = 60
    if consume_quota:
        allowed, remaining, retry_after = repository.consume_rate_limit(credential)
        if not allowed:
            session.commit()
            raise HTTPException(
                status_code=429,
                detail={
                    "code": "mcp_rate_limit_exceeded",
                    "message": "MCP credential rate limit exceeded.",
                },
                headers={
                    "Retry-After": str(retry_after),
                    "X-RateLimit-Limit": str(credential.rate_limit_per_minute),
                    "X-RateLimit-Remaining": "0",
                    "Cache-Control": "no-store",
                },
            )

    exp_epoch: int | None = None
    if credential.expires_at is not None:
        exp_dt = (
            credential.expires_at
            if credential.expires_at.tzinfo is not None
            else credential.expires_at.replace(tzinfo=timezone.utc)
        )
        exp_epoch = int(exp_dt.timestamp())

    return McpAuthContext(
        credential_id=credential.id,
        tenant_id=principal.active_tenant_id,
        user_id=principal.user_id,
        membership_id=principal.membership_id,
        key_prefix=credential.key_prefix,
        allow_mutations=bool(credential.allow_mutations),
        rate_limit_per_minute=int(credential.rate_limit_per_minute),
        rate_limit_remaining=remaining,
        rate_limit_reset_seconds=retry_after,
        principal=principal,
        secret_hash=credential.secret_hash,
        expires_at_epoch=exp_epoch,
    )


def authenticate_mcp_request(request: Request, response: Response) -> McpAuthContext:
    settings = get_settings()
    if not settings.CAM_MCP_ENABLED:
        raise HTTPException(status_code=404, detail="Not Found")

    auth_header = (request.headers.get("authorization") or "").strip()
    scheme, _, raw_token = auth_header.partition(" ")
    if scheme.lower() != "bearer" or not raw_token.strip():
        raise _unauthorized()

    with SessionLocal() as session:
        context = authenticate_mcp_token(session, raw_token.strip(), consume_quota=True)
        session.commit()

    response.headers["Cache-Control"] = "no-store"
    response.headers["X-RateLimit-Limit"] = str(context.rate_limit_per_minute)
    response.headers["X-RateLimit-Remaining"] = str(context.rate_limit_remaining)
    return context
