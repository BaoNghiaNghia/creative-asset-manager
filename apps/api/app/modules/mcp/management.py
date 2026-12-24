from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.core.request_capacity import resolve_mcp_slots
from app.modules.auth_persistence.model import (
    AuthAuditEventModel,
    TenantMembershipModel,
    TenantModel,
    UserModel,
)
from app.modules.authorization.principal import (
    CurrentPrincipal,
    authorization_error,
    require_authenticated_principal,
)
from app.modules.mcp.model import McpApiCredentialModel
from app.modules.mcp.protocol import SUPPORTED_PROTOCOL_VERSIONS
from app.modules.mcp.repository import McpCredentialRepository, _as_utc

management_router = APIRouter(tags=["mcp"])

MAX_ACTIVE_KEYS_PER_USER = 20
MAX_USER_RATE_LIMIT_PER_MINUTE = 120
MAX_ADMIN_RATE_LIMIT_PER_MINUTE = 600
DEFAULT_MCP_PERMISSIONS = (
    "assets.read",
    "search.read",
    "realistic_review_ugc.read",
    "etsy_spy.read",
    "typography_reference.read",
)
DEFAULT_MCP_MUTATION_PERMISSIONS = (
    "realistic_review_ugc.run",
    "realistic_review_ugc.configure",
    "assets.generate",
    "typography_generate.run",
    "typography_reference.upload",
    "typography_reference.manage",
    "etsy_spy.manage",
    "assets.manage",
)
MCP_MUTATION_PERMISSION_KEYS = frozenset(DEFAULT_MCP_MUTATION_PERMISSIONS)

MCP_SELECTABLE_PERMISSIONS: tuple[tuple[str, str], ...] = (
    (
        "assets.read",
        "Browse connected sources, folders, tags, metadata profiles, and asset details (plus GatorHats Stage 3 videos).",
    ),
    (
        "search.read",
        "Run Unified Search V3 (keyword, suggest, video transcript or scene, visual similarity).",
    ),
    (
        "assets.manage",
        "Curate Asset Explorer tags, 1–5 star ratings, and Markdown folder notes via MCP.",
    ),
    (
        "realistic_review_ugc.read",
        "Read all GatorHats Products & Reviews data (keywords, research, briefs, products, source plans, Stage 1–5 jobs, Loox reviews, Cap Stack).",
    ),
    (
        "realistic_review_ugc.run",
        "Run GatorHats UI workflows (resolve/pick keywords, research, Creative Briefs & V3, Stage 1–5 jobs, products, blueprints, campaigns, candidates, Cap Stack, Scout pairing).",
    ),
    (
        "realistic_review_ugc.configure",
        "Configure GatorHats Hat Stock archives and Stage 1/Stage 2 workflow skill registry & defaults.",
    ),
    (
        "assets.generate",
        "Create and cancel GatorHats Products Stage 3 Seedance videos from completed colorway outputs.",
    ),
    (
        "etsy_spy.read",
        "Read all Etsy Spy data (Eligible/Picked/Later listings, keywords, trademarks, design inventory, color analysis, TikTok drafts, Video UGC, SMS ideas).",
    ),
    (
        "etsy_spy.manage",
        "Run Etsy Spy UI actions (Pick/Unpick/Later single & bulk, Blacklist/Win/Parent keywords, extraction retry/thumbnail, TikTok drafts, trademark lookup).",
    ),
    (
        "typography_reference.read",
        "Read GatorHats Typography V2 reference library, pilot shortlist, Style Lab options/previews, and Style DNA.",
    ),
    (
        "typography_generate.run",
        "Preview, save reviewed batches, and hand off GatorHats Typography V2 Style Lab outputs to Stage 2.",
    ),
    (
        "typography_reference.upload",
        "Upload new reference images to the GatorHats Typography V2 library.",
    ),
    (
        "typography_reference.manage",
        "Edit, vote, analyze, review Style DNA, manage pilot shortlist, and archive GatorHats Typography V2 references.",
    ),
    (
        "ai_operations.read",
        "Include AI analysis token and cost usage metadata on asset detail reads.",
    ),
    (
        "ai_budget.read",
        "Include AI budget and cost usage metadata on asset detail reads.",
    ),
)

MCP_SELECTABLE_KEYS = frozenset(key for key, _ in MCP_SELECTABLE_PERMISSIONS)

_MCP_PERMISSION_NAV_MODULES: dict[str, frozenset[str]] = {
    "assets.read": frozenset({"assets"}),
    "assets.manage": frozenset({"assets"}),
    "search.read": frozenset({"assets"}),
    "realistic_review_ugc.read": frozenset({"realistic-review-ugc"}),
    "realistic_review_ugc.run": frozenset({"realistic-review-ugc"}),
    "realistic_review_ugc.configure": frozenset({"realistic-review-ugc"}),
    "assets.generate": frozenset({"realistic-review-ugc"}),
    "typography_reference.read": frozenset({"realistic-review-ugc"}),
    "typography_generate.run": frozenset({"realistic-review-ugc"}),
    "typography_reference.upload": frozenset({"realistic-review-ugc"}),
    "typography_reference.manage": frozenset({"realistic-review-ugc"}),
    "etsy_spy.read": frozenset({"etsy-spy"}),
    "etsy_spy.manage": frozenset({"etsy-spy"}),
    "ai_operations.read": frozenset({"operations", "queue", "branding-dna"}),
    "ai_budget.read": frozenset({"operations"}),
}

MCP_TOOL_SUMMARIES: tuple[dict[str, Any], ...] = (
    {
        "name": "cam_list_sources",
        "required_permission": "assets.read",
        "read_only": True,
        "description": "Discover connected sources, permitted root folders, and Search V3 capabilities.",
    },
    {
        "name": "cam_search_assets",
        "required_permission": "search.read",
        "read_only": True,
        "description": "Search assets via Search V3 (text, suggest, video, visual_similar).",
    },
    {
        "name": "cam_get_asset",
        "required_permission": "assets.read",
        "read_only": True,
        "description": "Read authoritative PostgreSQL asset details by ID, SHA-256 hash, or external ID.",
    },
    {
        "name": "cam_browse_explorer",
        "required_permission": "assets.read",
        "read_only": True,
        "description": "Browse indexed or live provider folders and files with viewer folder scope.",
    },
    {
        "name": "cam_list_tags",
        "required_permission": "assets.read",
        "read_only": True,
        "description": "List system tag catalog and active tenant metadata profile schemas.",
    },
    {
        "name": "cam_get_asset_metadata_batch",
        "required_permission": "assets.read",
        "read_only": True,
        "description": "Batch read tags, rating, lifecycle state, design_type, and AI summary (up to 50 assets).",
    },
    {
        "name": "cam_explorer_asset_action",
        "required_permission": "assets.manage",
        "read_only": False,
        "description": "Assign/remove/set asset tags, set 1–5 star ratings, and update Markdown folder notes with viewer folder scope.",
    },
    {
        "name": "cam_gatorhats_query",
        "required_permission": "realistic_review_ugc.read",
        "read_only": True,
        "description": "Query all GatorHats Products & Reviews datasets (keywords, suggestions, search intelligence, briefs, products, source plans, Stage 1–5 jobs, Loox export, Cap Stack, skills, Typography V2).",
    },
    {
        "name": "cam_gatorhats_get_item",
        "required_permission": "realistic_review_ugc.read",
        "read_only": True,
        "description": "Fetch full 360-degree GatorHats detail for any keyword (by UUID or exact keyword text), product, source_plan, campaign, candidate, job, or typography_reference.",
    },
    {
        "name": "cam_gatorhats_keyword_action",
        "required_permission": "realistic_review_ugc.run",
        "read_only": False,
        "description": "Run GatorHats Stage 0 keyword resolve/pick/feedback/source-image, Research Inbox, Creative Brief & V3, Stage 1 artwork, and Typography V2 Style Lab & Stage 2 handoff actions.",
    },
    {
        "name": "cam_gatorhats_products_action",
        "required_permission": "realistic_review_ugc.run",
        "read_only": False,
        "description": "Run GatorHats Product Registry, placement blueprints, Hat Stock ZIP, Source Plan sync, Stage 2 Ecommerce/Scene/Run-All/UGC Scout, 13-Colorway, and Stage 3 Seedance video actions.",
    },
    {
        "name": "cam_gatorhats_reviews_and_ops_action",
        "required_permission": "realistic_review_ugc.run",
        "read_only": False,
        "description": "Run GatorHats Reviews campaigns, candidates, Stage 4 UGC queue/jobs, Stage 5 Loox reviews, review tasks/exports/deliveries, Cap Stack, references, Typography library, Scout agents, and skills.",
    },
    {
        "name": "cam_etsy_spy_query",
        "required_permission": "etsy_spy.read",
        "read_only": True,
        "description": "Query all Etsy Spy datasets (overview, Eligible/Picked/Later listings, observed VN days & groups, keywords, trademarks, SMS ideas, media audit, Muse, logs).",
    },
    {
        "name": "cam_etsy_spy_get_listing",
        "required_permission": "etsy_spy.read",
        "read_only": True,
        "description": "Fetch full 360-degree Etsy Spy dossier for a single listing_key (observations, designs, color analysis, 10-slot packs, TikTok draft, Video UGC, SMS preflight).",
    },
    {
        "name": "cam_etsy_spy_action",
        "required_permission": "etsy_spy.manage",
        "read_only": False,
        "description": "Run Etsy Spy Pick/Unpick/Later (single & bulk), Blacklist/Win/Parent keywords, extraction & TikTok draft queues, and trademark lookups.",
    },
)


def _can_grant_mcp_permission(principal: CurrentPrincipal, permission_key: str) -> bool:
    if permission_key not in principal.effective_permissions:
        return False
    nav_modules = _MCP_PERMISSION_NAV_MODULES.get(permission_key)
    if (
        nav_modules is not None
        and not principal.platform_admin
        and principal.navigation_modules is not None
        and not nav_modules.intersection(principal.navigation_modules)
    ):
        return False
    return True


class CreateMcpKeyRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    allowed_permissions: list[str] | None = Field(default=None, max_length=24)
    allow_mutations: bool | None = Field(default=None)
    rate_limit_per_minute: int = Field(default=60, ge=1, le=MAX_ADMIN_RATE_LIMIT_PER_MINUTE)
    expires_in_days: int | None = Field(default=90, ge=1, le=365)
    reason: str = Field(default="", max_length=300)


class RevokeMcpKeyRequest(BaseModel):
    reason: str = Field(default="", max_length=300)


def _iso(value: datetime | None) -> str | None:
    return _as_utc(value).isoformat() if value is not None else None


def _require_interactive_principal(
    principal: CurrentPrincipal = Depends(require_authenticated_principal),
) -> CurrentPrincipal:
    if (
        principal.authorization_source in {"mcp_api_credential", "sms_sync_service"}
        or str(principal.session_id or "").startswith("mcp:")
    ):
        raise authorization_error(
            403,
            "interactive_session_required",
            "MCP credentials can only be managed from an interactive user session.",
        )
    if not principal.active_tenant_id or not principal.membership_id:
        raise authorization_error(
            403,
            "tenant_membership_required",
            "An active tenant membership is required.",
        )
    return principal


def _endpoint_url(settings) -> str:
    default_host = "https:" + chr(47) + chr(47) + "creative-assets.ddns.net"
    public_url = (settings.PUBLIC_APP_URL or default_host).rstrip(chr(47))
    return f"{public_url}/api/v1/mcp"


def _effective_mcp_concurrency(settings) -> int:
    capacity = max(1, int(settings.DATABASE_POOL_SIZE) + int(settings.DATABASE_MAX_OVERFLOW))
    quarter = int(capacity / 4)
    request_slots = max(1, capacity - max(1, quarter))
    return resolve_mcp_slots(capacity, request_slots, settings.CAM_MCP_MAX_CONCURRENT)


def _serialize_credential(
    record: McpApiCredentialModel,
    *,
    user_map: dict[str, UserModel],
    now: datetime,
) -> dict[str, Any]:
    owner = user_map.get(record.user_id)
    is_expired = record.expires_at is not None and _as_utc(record.expires_at) <= now
    return {
        "credential_id": record.id,
        "tenant_id": record.tenant_id,
        "user_id": record.user_id,
        "user_email": owner.primary_email if owner is not None else None,
        "user_display_name": owner.display_name if owner is not None else None,
        "name": record.name,
        "key_prefix": record.key_prefix,
        "allowed_permissions": list(record.allowed_permissions or []),
        "allow_mutations": bool(record.allow_mutations),
        "rate_limit_per_minute": int(record.rate_limit_per_minute),
        "status": record.status,
        "is_expired": bool(is_expired),
        "expires_at": _iso(record.expires_at),
        "last_used_at": _iso(record.last_used_at),
        "created_at": _iso(record.created_at),
        "revoked_at": _iso(record.revoked_at),
    }


@management_router.get("/mcp/keys")
def list_mcp_keys(
    scope: Literal["mine", "tenant"] = Query(default="mine"),
    principal: CurrentPrincipal = Depends(_require_interactive_principal),
) -> JSONResponse:
    settings = get_settings()
    can_manage_tenant = "tenant_members.manage" in principal.effective_permissions
    if scope == "tenant" and not can_manage_tenant:
        raise authorization_error(
            403,
            "permission_required",
            "Required permission is missing",
            required_permission="tenant_members.manage",
        )

    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        tenant = session.get(TenantModel, principal.active_tenant_id)
        repo = McpCredentialRepository(session)
        records = repo.list_credentials(
            tenant_id=principal.active_tenant_id,
            user_id=None if scope == "tenant" else principal.user_id,
        )
        owner_ids = {record.user_id for record in records} | {principal.user_id}
        users = list(session.scalars(select(UserModel).where(UserModel.id.in_(owner_ids))))
        user_map = {user.id: user for user in users}
        serialized = [
            _serialize_credential(record, user_map=user_map, now=now)
            for record in records
        ]

    grantable = [
        {
            "key": key,
            "description": desc,
            "is_mutation": key in MCP_MUTATION_PERMISSION_KEYS,
        }
        for key, desc in MCP_SELECTABLE_PERMISSIONS
        if _can_grant_mcp_permission(principal, key)
    ]
    defaults = [
        key for key in DEFAULT_MCP_PERMISSIONS if _can_grant_mcp_permission(principal, key)
    ]
    mutation_defaults = [
        key
        for key in DEFAULT_MCP_MUTATION_PERMISSIONS
        if _can_grant_mcp_permission(principal, key)
    ]
    max_rate = MAX_ADMIN_RATE_LIMIT_PER_MINUTE if can_manage_tenant else MAX_USER_RATE_LIMIT_PER_MINUTE

    return JSONResponse(
        status_code=200,
        content={
            "enabled": bool(settings.CAM_MCP_ENABLED),
            "endpoint_url": _endpoint_url(settings),
            "transport": "streamable-http",
            "protocol_versions": list(SUPPORTED_PROTOCOL_VERSIONS),
            "max_concurrent": _effective_mcp_concurrency(settings),
            "queue_wait_seconds": float(settings.CAM_MCP_QUEUE_WAIT_SECONDS),
            "active_tenant_id": principal.active_tenant_id,
            "active_tenant_name": tenant.name if tenant is not None else principal.active_tenant_id,
            "user_id": principal.user_id,
            "scope": scope,
            "can_manage_tenant_keys": can_manage_tenant,
            "max_active_keys_per_user": MAX_ACTIVE_KEYS_PER_USER,
            "max_rate_limit_per_minute": max_rate,
            "grantable_permissions": grantable,
            "default_permissions": defaults,
            "mutation_permissions": mutation_defaults,
            "tools": list(MCP_TOOL_SUMMARIES),
            "credentials": serialized,
        },
        headers={"Cache-Control": "no-store"},
    )


@management_router.post("/mcp/keys", status_code=201)
def create_mcp_key(
    body: CreateMcpKeyRequest,
    principal: CurrentPrincipal = Depends(_require_interactive_principal),
) -> JSONResponse:
    settings = get_settings()
    if not settings.CAM_MCP_ENABLED:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "mcp_disabled",
                "message": "CAM MCP server is currently disabled.",
            },
        )

    normalized_name = body.name.strip()
    if not normalized_name:
        raise HTTPException(
            status_code=422,
            detail={"code": "invalid_name", "message": "Key name must not be empty."},
        )

    can_manage_tenant = "tenant_members.manage" in principal.effective_permissions
    max_rate = MAX_ADMIN_RATE_LIMIT_PER_MINUTE if can_manage_tenant else MAX_USER_RATE_LIMIT_PER_MINUTE
    if body.rate_limit_per_minute > max_rate:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "rate_limit_too_high",
                "message": f"Rate limit cannot exceed {max_rate} requests per minute for your role.",
            },
        )

    if body.allowed_permissions is None:
        default_pool = (
            (*DEFAULT_MCP_PERMISSIONS, *DEFAULT_MCP_MUTATION_PERMISSIONS)
            if body.allow_mutations is True
            else DEFAULT_MCP_PERMISSIONS
        )
        requested = sorted(
            {p for p in default_pool if _can_grant_mcp_permission(principal, p)}
        )
        if not requested:
            raise authorization_error(
                403,
                "permission_required",
                "Your account does not hold any permissions eligible for MCP access in this workspace.",
                required_permission="assets.read|search.read|realistic_review_ugc.read|etsy_spy.read",
            )
        if body.allow_mutations is True and not MCP_MUTATION_PERMISSION_KEYS.intersection(
            requested
        ):
            raise authorization_error(
                403,
                "permission_required",
                "Your account or workspace module assignment does not hold any workflow action permissions.",
                required_permission="realistic_review_ugc.run|etsy_spy.manage|assets.manage",
            )
    else:
        requested = sorted({str(item).strip() for item in body.allowed_permissions if str(item).strip()})
        if not requested:
            raise HTTPException(
                status_code=422,
                detail={"code": "empty_permissions", "message": "Select at least one MCP permission."},
            )
        disallowed = [p for p in requested if p not in MCP_SELECTABLE_KEYS]
        if disallowed:
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "invalid_mcp_permission",
                    "message": "Unsupported MCP permission(s): " + ", ".join(disallowed),
                },
            )
        missing = [p for p in requested if not _can_grant_mcp_permission(principal, p)]
        if missing:
            raise authorization_error(
                403,
                "permission_required",
                "You cannot grant MCP permissions that your account or workspace module assignment does not hold.",
                required_permission=",".join(missing),
            )
        if body.allow_mutations is True and not MCP_MUTATION_PERMISSION_KEYS.intersection(
            requested
        ):
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "mutation_permission_required",
                    "message": "Select at least one workflow action permission when allow_mutations is true.",
                },
            )

    has_mutation_scopes = bool(MCP_MUTATION_PERMISSION_KEYS.intersection(requested))
    gator_mut_keys = {
        "realistic_review_ugc.run",
        "realistic_review_ugc.configure",
        "assets.generate",
        "typography_generate.run",
        "typography_reference.upload",
        "typography_reference.manage",
    }
    typo_mut_keys = {
        "typography_generate.run",
        "typography_reference.upload",
        "typography_reference.manage",
    }
    req_set = set(requested)
    if (
        req_set.intersection(gator_mut_keys)
        and "realistic_review_ugc.read" not in req_set
        and _can_grant_mcp_permission(principal, "realistic_review_ugc.read")
    ):
        req_set.add("realistic_review_ugc.read")
    if (
        req_set.intersection(typo_mut_keys)
        and "typography_reference.read" not in req_set
        and _can_grant_mcp_permission(principal, "typography_reference.read")
    ):
        req_set.add("typography_reference.read")
    if (
        "etsy_spy.manage" in req_set
        and "etsy_spy.read" not in req_set
        and _can_grant_mcp_permission(principal, "etsy_spy.read")
    ):
        req_set.add("etsy_spy.read")
    if (
        "assets.manage" in req_set
        and "assets.read" not in req_set
        and _can_grant_mcp_permission(principal, "assets.read")
    ):
        req_set.add("assets.read")
    requested = sorted(req_set)

    effective_allow_mutations = (
        has_mutation_scopes
        if body.allow_mutations is None
        else (bool(body.allow_mutations) and has_mutation_scopes)
    )

    now = datetime.now(timezone.utc)
    expires_at = (
        now + timedelta(days=int(body.expires_in_days))
        if body.expires_in_days is not None
        else None
    )

    with SessionLocal() as session:
        tenant = session.get(TenantModel, principal.active_tenant_id)
        if tenant is None or tenant.status != "active":
            raise authorization_error(403, "tenant_inactive", "Tenant is not active.")
        user = session.get(UserModel, principal.user_id)
        if user is None or user.status != "active":
            raise authorization_error(403, "user_disabled", "Application user is disabled.")
        membership = session.scalar(
            select(TenantMembershipModel).where(
                TenantMembershipModel.id == principal.membership_id,
                TenantMembershipModel.tenant_id == principal.active_tenant_id,
                TenantMembershipModel.user_id == principal.user_id,
                TenantMembershipModel.status == "active",
            )
        )
        if membership is None:
            raise authorization_error(
                403,
                "tenant_membership_required",
                "An active tenant membership is required.",
            )

        repo = McpCredentialRepository(session)
        active_count = repo.count_active_credentials(
            tenant_id=principal.active_tenant_id,
            user_id=principal.user_id,
            now=now,
        )
        if active_count >= MAX_ACTIVE_KEYS_PER_USER:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "mcp_active_key_limit_reached",
                    "message": f"You already have {MAX_ACTIVE_KEYS_PER_USER} active MCP keys in this workspace. Revoke an unused key first.",
                },
            )

        record, raw_token = repo.create_credential(
            tenant_id=principal.active_tenant_id,
            user_id=principal.user_id,
            membership_id=membership.id,
            name=normalized_name,
            allowed_permissions=requested,
            allow_mutations=effective_allow_mutations,
            rate_limit_per_minute=int(body.rate_limit_per_minute),
            expires_at=expires_at,
            created_by_user_id=principal.user_id,
        )
        session.add(
            AuthAuditEventModel(
                tenant_id=principal.active_tenant_id,
                actor_id=principal.user_id,
                action="mcp_credential_created",
                detail_json={
                    "credential_id": record.id,
                    "owner_user_id": record.user_id,
                    "key_prefix": record.key_prefix,
                    "name": record.name,
                    "allowed_permissions": requested,
                    "allow_mutations": effective_allow_mutations,
                    "rate_limit_per_minute": int(body.rate_limit_per_minute),
                    "expires_at": _iso(expires_at),
                    "source": "self_service_ui",
                    "reason": (body.reason.strip() or "self_service_ui")[:300],
                },
            )
        )
        session.commit()
        serialized = _serialize_credential(record, user_map={user.id: user}, now=now)

    return JSONResponse(
        status_code=201,
        content={
            "endpoint_url": _endpoint_url(settings),
            "api_key": raw_token,
            "credential": serialized,
        },
        headers={"Cache-Control": "no-store"},
    )


@management_router.post("/mcp/keys/{credential_id}/revoke")
def revoke_mcp_key(
    credential_id: str,
    body: RevokeMcpKeyRequest | None = Body(default=None),
    principal: CurrentPrincipal = Depends(_require_interactive_principal),
) -> JSONResponse:
    can_manage_tenant = "tenant_members.manage" in principal.effective_permissions
    reason = ((body.reason if body is not None else "") or "").strip()[:300] or "self_service_revoke"
    now = datetime.now(timezone.utc)

    with SessionLocal() as session:
        repo = McpCredentialRepository(session)
        record = repo.get_credential(
            credential_id=credential_id,
            tenant_id=principal.active_tenant_id,
        )
        if record is None:
            raise HTTPException(
                status_code=404,
                detail={
                    "code": "mcp_credential_not_found",
                    "message": "MCP credential not found in the active workspace.",
                },
            )
        if record.user_id != principal.user_id and not can_manage_tenant:
            raise authorization_error(
                403,
                "permission_required",
                "You can only revoke your own MCP credentials.",
                required_permission="tenant_members.manage",
            )

        was_active = record.status != "revoked"
        record = repo.revoke_credential(
            credential_id=record.id,
            tenant_id=principal.active_tenant_id,
            now=now,
        )
        if was_active:
            session.add(
                AuthAuditEventModel(
                    tenant_id=principal.active_tenant_id,
                    actor_id=principal.user_id,
                    action="mcp_credential_revoked",
                    detail_json={
                        "credential_id": record.id,
                        "owner_user_id": record.user_id,
                        "key_prefix": record.key_prefix,
                        "source": "self_service_ui",
                        "reason": reason,
                    },
                )
            )
        owner = session.get(UserModel, record.user_id)
        session.commit()
        user_map = {owner.id: owner} if owner is not None else {}
        serialized = _serialize_credential(record, user_map=user_map, now=now)

    return JSONResponse(
        status_code=200,
        content={"credential": serialized},
        headers={"Cache-Control": "no-store"},
    )
