from __future__ import annotations

from datetime import datetime, timedelta, timezone
from math import ceil
from time import perf_counter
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
from app.modules.mcp.auth import McpAuthContext, authenticate_mcp_token
from app.modules.mcp.model import McpApiCredentialModel
from app.modules.mcp.prompts import list_prompt_definitions
from app.modules.mcp.protocol import SUPPORTED_PROTOCOL_VERSIONS
from app.modules.mcp.repository import McpCredentialRepository, _as_utc
from app.modules.mcp.resources import list_mcp_resource_templates, list_mcp_resources
from app.modules.mcp.tools import is_tool_authorized_for_context, list_tool_definitions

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
    "public_review.read",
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
    "public_review.resolve",
    "public_review.manage",
    "ai_jobs.retry",
    "ai_jobs.cancel",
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
        "Read all Tiktok Spy (Etsy & Amazon) data: Eligible/Picked/Later listings, multi-garment bundles (C1717, G180, G185, G500), keywords, trademarks, designs, 10-slot images & palettes, TikTok drafts, Video UGC, Trending Music, and SMS ideas.",
    ),
    (
        "etsy_spy.manage",
        "Run all Tiktok Spy (Etsy & Amazon) actions: Pick, Unpick, Later (single & bulk with multi-garment bundles), garment updates & bundle advance, Blacklist, Win & Parent keywords, extraction & TikTok SEO queues and backfill, listing image color, delete & rerun, Video UGC regen, SMS sync, and Scout agents.",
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
        "public_review.read",
        "Read Review Board annotation issues, pinned comments, reply threads, and board resolution statistics.",
    ),
    (
        "public_review.resolve",
        "Resolve and reopen Review Board annotation issues via MCP.",
    ),
    (
        "public_review.manage",
        "List, create, update, rotate secrets, and revoke Public Review folder share links.",
    ),
    (
        "ai_operations.read",
        "Query AI Operations summary, Processing Job Queue, error hotspots, Search V3 coverage, and asset AI cost metadata.",
    ),
    (
        "ai_budget.read",
        "Include tenant AI budget caps and spend status on AI Operations and asset detail reads.",
    ),
    (
        "ai_jobs.retry",
        "Retry failed or eligible Processing Queue jobs (single job or bulk by error_code) via MCP.",
    ),
    (
        "ai_jobs.cancel",
        "Cancel pending or running Processing Queue jobs via MCP.",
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
    "public_review.read": frozenset({"review-board"}),
    "public_review.resolve": frozenset({"review-board"}),
    "public_review.manage": frozenset({"review-board"}),
    "ai_operations.read": frozenset({"operations", "queue", "branding-dna"}),
    "ai_budget.read": frozenset({"operations"}),
    "ai_jobs.retry": frozenset({"operations", "queue"}),
    "ai_jobs.cancel": frozenset({"operations", "queue"}),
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
        "description": "Read authoritative PostgreSQL asset details by ID, SHA-256 hash, or external ID (supports inline vision).",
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
        "description": "Fetch full 360-degree GatorHats detail for any keyword (by UUID or exact keyword text), product, source_plan, campaign, candidate, job, or typography_reference (supports inline vision).",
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
        "description": "Query all Tiktok Spy (Etsy & Amazon) datasets: overview, Eligible, Picked & Later listings, observed VN days & groups, garment options & palettes, image reruns, keywords, trademarks, SMS ideas, media audit, Scout & Muse status, and logs.",
    },
    {
        "name": "cam_etsy_spy_get_listing",
        "required_permission": "etsy_spy.read",
        "read_only": True,
        "description": "Fetch full 360-degree Tiktok Spy dossier for any Etsy Listing ID or 10-char Amazon ASIN (observations, designs, multi-garment bundles, listing image packs & reruns, TikTok SEO draft, Video UGC, SMS preflight; supports inline vision).",
    },
    {
        "name": "cam_tiktok_trending_music",
        "required_permission": "etsy_spy.read",
        "read_only": True,
        "description": "Inspect the 5-tier US Commercial TikTok Trending & CC0 Studio Music pool (mood buckets, active tracks, audio hygiene, and sync telemetry).",
    },
    {
        "name": "cam_etsy_spy_action",
        "required_permission": "etsy_spy.manage",
        "read_only": False,
        "description": "Execute all Tiktok Spy (Etsy & Amazon) workflow actions: Pick, Unpick & Later (single & bulk with multi-garment bundles), garment updates & bundle advance, Blacklist, Win & Parent keywords, extraction & TikTok SEO queues and backfill, listing image color, delete & rerun, design color feedback, Video UGC regen, SMS sync, Trending Music sync, and Scout agents.",
    },
    {
        "name": "cam_review_board_query",
        "required_permission": "public_review.read",
        "read_only": True,
        "description": "Query Review Board stats, annotation issues, full pinned comment threads (with inline asset vision), and Public Review shares.",
    },
    {
        "name": "cam_review_board_action",
        "required_permission": "public_review.resolve",
        "read_only": False,
        "description": "Resolve/reopen Review Board annotation issues and create, update, rotate, or revoke Public Review share links.",
    },
    {
        "name": "cam_ai_operations_query",
        "required_permission": "ai_operations.read",
        "read_only": True,
        "description": "Query AI Operations summary, Processing Job Queue, error hotspots, daily/provider usage, Search V3 coverage, and AI budget status.",
    },
    {
        "name": "cam_ai_operations_action",
        "required_permission": "ai_jobs.retry",
        "read_only": False,
        "description": "Retry failed Processing Queue jobs (single job_id or bulk by error_code) and cancel stuck jobs.",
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


def _normalize_and_validate_requested_permissions(
    principal: CurrentPrincipal,
    *,
    allowed_permissions: list[str] | None,
    allow_mutations: bool | None,
) -> tuple[list[str], bool]:
    if allowed_permissions is None:
        default_pool = (
            (*DEFAULT_MCP_PERMISSIONS, *DEFAULT_MCP_MUTATION_PERMISSIONS)
            if allow_mutations is True
            else DEFAULT_MCP_PERMISSIONS
        )
        requested = sorted({p for p in default_pool if _can_grant_mcp_permission(principal, p)})
        if not requested:
            raise authorization_error(
                403,
                "permission_required",
                "Your account does not hold any permissions eligible for MCP access in this workspace.",
                required_permission="assets.read|search.read|realistic_review_ugc.read|etsy_spy.read|public_review.read",
            )
        if allow_mutations is True and not MCP_MUTATION_PERMISSION_KEYS.intersection(requested):
            raise authorization_error(
                403,
                "permission_required",
                "Your account or workspace module assignment does not hold any workflow action permissions.",
                required_permission="realistic_review_ugc.run|etsy_spy.manage|assets.manage|public_review.resolve|ai_jobs.retry",
            )
    else:
        requested = sorted(
            {str(item).strip() for item in allowed_permissions if str(item).strip()}
        )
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
        if allow_mutations is True and not MCP_MUTATION_PERMISSION_KEYS.intersection(requested):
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
    review_mut_keys = {"public_review.resolve", "public_review.manage"}
    ai_ops_mut_keys = {"ai_jobs.retry", "ai_jobs.cancel"}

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
    if (
        req_set.intersection(review_mut_keys)
        and "public_review.read" not in req_set
        and _can_grant_mcp_permission(principal, "public_review.read")
    ):
        req_set.add("public_review.read")
    if (
        req_set.intersection(ai_ops_mut_keys)
        and "ai_operations.read" not in req_set
        and _can_grant_mcp_permission(principal, "ai_operations.read")
    ):
        req_set.add("ai_operations.read")

    effective_allow_mutations = (
        has_mutation_scopes
        if allow_mutations is None
        else (bool(allow_mutations) and has_mutation_scopes)
    )
    return sorted(req_set), effective_allow_mutations


class CreateMcpKeyRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    allowed_permissions: list[str] | None = Field(default=None, max_length=32)
    allow_mutations: bool | None = Field(default=None)
    rate_limit_per_minute: int = Field(default=60, ge=1, le=MAX_ADMIN_RATE_LIMIT_PER_MINUTE)
    expires_in_days: int | None = Field(default=90, ge=1, le=365)
    reason: str = Field(default="", max_length=300)


class UpdateMcpKeyRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    allowed_permissions: list[str] | None = Field(default=None, max_length=32)
    allow_mutations: bool | None = Field(default=None)
    rate_limit_per_minute: int | None = Field(default=None, ge=1, le=MAX_ADMIN_RATE_LIMIT_PER_MINUTE)
    expires_in_days: int | None = Field(default=None, ge=1, le=365)
    update_expiration: bool = Field(default=False)
    reason: str = Field(default="", max_length=300)


class RotateMcpKeyRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    expires_in_days: int | None = Field(default=90, ge=1, le=365)
    clear_expiration: bool = Field(default=False)
    grace_period_minutes: int = Field(default=0, ge=0, le=1440)
    reason: str = Field(default="", max_length=300)


class RevokeMcpKeyRequest(BaseModel):
    reason: str = Field(default="", max_length=300)


class McpDiagnosticsRequest(BaseModel):
    api_key: str | None = Field(default=None, max_length=512)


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
    usage_map: dict[str, dict[str, int]] | None = None,
) -> dict[str, Any]:
    owner = user_map.get(record.user_id)
    exp_utc = _as_utc(record.expires_at) if record.expires_at is not None else None
    is_expired = exp_utc is not None and exp_utc <= now
    days_remaining: int | None = None
    if exp_utc is not None:
        days_remaining = max(0, ceil((exp_utc - now).total_seconds() / 86400)) if not is_expired else 0
    usage = (usage_map or {}).get(record.id) or {}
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
        "requests_last_hour": int(usage.get("requests_last_hour", 0)),
        "requests_current_minute": int(usage.get("requests_current_minute", 0)),
        "expires_in_days_remaining": days_remaining,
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
        usage_map = repo.get_usage_counts([r.id for r in records], now=now)
        owner_ids = {record.user_id for record in records} | {principal.user_id}
        users = list(session.scalars(select(UserModel).where(UserModel.id.in_(owner_ids))))
        user_map = {user.id: user for user in users}
        serialized = [
            _serialize_credential(record, user_map=user_map, now=now, usage_map=usage_map)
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
            "prompts_count": len(list_prompt_definitions()),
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

    requested, effective_allow_mutations = _normalize_and_validate_requested_permissions(
        principal,
        allowed_permissions=body.allowed_permissions,
        allow_mutations=body.allow_mutations,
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


@management_router.patch("/mcp/keys/{credential_id}")
def update_mcp_key(
    credential_id: str,
    body: UpdateMcpKeyRequest,
    principal: CurrentPrincipal = Depends(_require_interactive_principal),
) -> JSONResponse:
    can_manage_tenant = "tenant_members.manage" in principal.effective_permissions
    max_rate = MAX_ADMIN_RATE_LIMIT_PER_MINUTE if can_manage_tenant else MAX_USER_RATE_LIMIT_PER_MINUTE
    if body.rate_limit_per_minute is not None and body.rate_limit_per_minute > max_rate:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "rate_limit_too_high",
                "message": f"Rate limit cannot exceed {max_rate} requests per minute for your role.",
            },
        )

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
                "You can only edit your own MCP credentials.",
                required_permission="tenant_members.manage",
            )
        if record.status != "active" or record.revoked_at is not None:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "mcp_credential_revoked",
                    "message": "Revoked MCP credentials cannot be edited.",
                },
            )

        next_name = record.name
        if body.name is not None:
            next_name = body.name.strip()
            if not next_name:
                raise HTTPException(
                    status_code=422,
                    detail={"code": "invalid_name", "message": "Key name must not be empty."},
                )

        if body.allowed_permissions is not None or body.allow_mutations is not None:
            perms_input = (
                body.allowed_permissions
                if body.allowed_permissions is not None
                else list(record.allowed_permissions or [])
            )
            next_perms, next_allow_mut = _normalize_and_validate_requested_permissions(
                principal,
                allowed_permissions=perms_input,
                allow_mutations=body.allow_mutations,
            )
        else:
            next_perms = list(record.allowed_permissions or [])
            next_allow_mut = bool(record.allow_mutations)

        next_rate = (
            int(body.rate_limit_per_minute)
            if body.rate_limit_per_minute is not None
            else int(record.rate_limit_per_minute)
        )
        next_expires = record.expires_at
        if body.update_expiration or body.expires_in_days is not None:
            next_expires = (
                now + timedelta(days=int(body.expires_in_days))
                if body.expires_in_days is not None
                else None
            )

        record = repo.update_credential(
            credential_id=record.id,
            tenant_id=principal.active_tenant_id,
            name=next_name,
            allowed_permissions=next_perms,
            allow_mutations=next_allow_mut,
            rate_limit_per_minute=next_rate,
            expires_at=next_expires,
        )
        session.add(
            AuthAuditEventModel(
                tenant_id=principal.active_tenant_id,
                actor_id=principal.user_id,
                action="mcp_credential_updated",
                detail_json={
                    "credential_id": record.id,
                    "owner_user_id": record.user_id,
                    "key_prefix": record.key_prefix,
                    "name": record.name,
                    "allowed_permissions": next_perms,
                    "allow_mutations": next_allow_mut,
                    "rate_limit_per_minute": next_rate,
                    "expires_at": _iso(next_expires),
                    "source": "self_service_ui",
                    "reason": (body.reason.strip() or "self_service_update")[:300],
                },
            )
        )
        usage_map = repo.get_usage_counts([record.id], now=now)
        owner = session.get(UserModel, record.user_id)
        session.commit()
        user_map = {owner.id: owner} if owner is not None else {}
        serialized = _serialize_credential(record, user_map=user_map, now=now, usage_map=usage_map)

    return JSONResponse(
        status_code=200,
        content={"credential": serialized},
        headers={"Cache-Control": "no-store"},
    )


@management_router.post("/mcp/keys/{credential_id}/rotate", status_code=201)
def rotate_mcp_key(
    credential_id: str,
    body: RotateMcpKeyRequest | None = Body(default=None),
    principal: CurrentPrincipal = Depends(_require_interactive_principal),
) -> JSONResponse:
    settings = get_settings()
    if not settings.CAM_MCP_ENABLED:
        raise HTTPException(
            status_code=503,
            detail={"code": "mcp_disabled", "message": "CAM MCP server is currently disabled."},
        )

    req = body or RotateMcpKeyRequest()
    can_manage_tenant = "tenant_members.manage" in principal.effective_permissions
    now = datetime.now(timezone.utc)

    with SessionLocal() as session:
        repo = McpCredentialRepository(session)
        old_record = repo.get_credential(
            credential_id=credential_id,
            tenant_id=principal.active_tenant_id,
        )
        if old_record is None:
            raise HTTPException(
                status_code=404,
                detail={
                    "code": "mcp_credential_not_found",
                    "message": "MCP credential not found in the active workspace.",
                },
            )
        if old_record.user_id != principal.user_id:
            raise authorization_error(
                403,
                "permission_required",
                "Only the credential owner can rotate an MCP key into a new Bearer secret.",
            )
        if old_record.status != "active" or old_record.revoked_at is not None:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "mcp_credential_revoked",
                    "message": "Revoked MCP credentials cannot be rotated; create a new key instead.",
                },
            )

        next_perms, next_allow_mut = _normalize_and_validate_requested_permissions(
            principal,
            allowed_permissions=list(old_record.allowed_permissions or []),
            allow_mutations=bool(old_record.allow_mutations),
        )
        max_rate = MAX_ADMIN_RATE_LIMIT_PER_MINUTE if can_manage_tenant else MAX_USER_RATE_LIMIT_PER_MINUTE
        next_rate = min(max_rate, max(1, int(old_record.rate_limit_per_minute)))
        next_name = (req.name.strip() if req.name else old_record.name) or old_record.name
        if req.clear_expiration:
            new_expires_at = None
        elif req.expires_in_days is not None:
            new_expires_at = now + timedelta(days=int(req.expires_in_days))
        else:
            new_expires_at = old_record.expires_at

        grace_mins = int(req.grace_period_minutes)
        if grace_mins > 0:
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
                        "message": f"Cannot rotate with a grace period while at {MAX_ACTIVE_KEYS_PER_USER} active keys. Use immediate rotation (0m) or revoke an unused key.",
                    },
                )
            grace_deadline = now + timedelta(minutes=grace_mins)
            if old_record.expires_at is not None and _as_utc(old_record.expires_at) < grace_deadline:
                grace_deadline = _as_utc(old_record.expires_at)
            repo.update_credential(
                credential_id=old_record.id,
                tenant_id=principal.active_tenant_id,
                expires_at=grace_deadline,
            )
        else:
            repo.revoke_credential(
                credential_id=old_record.id,
                tenant_id=principal.active_tenant_id,
                now=now,
            )

        new_record, raw_token = repo.create_credential(
            tenant_id=principal.active_tenant_id,
            user_id=principal.user_id,
            membership_id=principal.membership_id,
            name=next_name,
            allowed_permissions=next_perms,
            allow_mutations=next_allow_mut,
            rate_limit_per_minute=next_rate,
            expires_at=new_expires_at,
            created_by_user_id=principal.user_id,
        )
        session.add(
            AuthAuditEventModel(
                tenant_id=principal.active_tenant_id,
                actor_id=principal.user_id,
                action="mcp_credential_rotated",
                detail_json={
                    "old_credential_id": old_record.id,
                    "old_key_prefix": old_record.key_prefix,
                    "new_credential_id": new_record.id,
                    "new_key_prefix": new_record.key_prefix,
                    "grace_period_minutes": grace_mins,
                    "reason": (req.reason.strip() or "self_service_rotate")[:300],
                },
            )
        )
        owner = session.get(UserModel, principal.user_id)
        session.commit()
        user_map = {owner.id: owner} if owner is not None else {}
        serialized_new = _serialize_credential(new_record, user_map=user_map, now=now)
        serialized_old = _serialize_credential(old_record, user_map=user_map, now=now)

    return JSONResponse(
        status_code=201,
        content={
            "endpoint_url": _endpoint_url(settings),
            "api_key": raw_token,
            "credential": serialized_new,
            "previous_credential": serialized_old,
            "grace_period_minutes": grace_mins,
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


@management_router.post("/mcp/diagnostics")
def run_mcp_diagnostics(
    body: McpDiagnosticsRequest | None = Body(default=None),
    principal: CurrentPrincipal = Depends(_require_interactive_principal),
) -> JSONResponse:
    started = perf_counter()
    settings = get_settings()
    raw_token = ((body.api_key if body is not None else "") or "").strip()

    probe_mode = "token" if raw_token else "account"
    token_check: dict[str, Any] | None = None

    if raw_token:
        with SessionLocal() as session:
            try:
                ctx = authenticate_mcp_token(session, raw_token, consume_quota=False)
                if ctx.tenant_id != principal.active_tenant_id:
                    token_check = {
                        "valid": False,
                        "reason": "wrong_workspace",
                        "message": "This Bearer key belongs to a different CAM workspace.",
                    }
                    probe_ctx = None
                else:
                    usage_map = McpCredentialRepository(session).get_usage_counts([ctx.credential_id])
                    u = usage_map.get(ctx.credential_id) or {}
                    token_check = {
                        "valid": True,
                        "credential_id": ctx.credential_id,
                        "key_prefix": ctx.key_prefix,
                        "allow_mutations": ctx.allow_mutations,
                        "rate_limit_per_minute": ctx.rate_limit_per_minute,
                        "requests_current_minute": int(u.get("requests_current_minute", 0)),
                        "requests_last_hour": int(u.get("requests_last_hour", 0)),
                        "effective_permissions": sorted(ctx.principal.effective_permissions),
                    }
                    probe_ctx = ctx
            except HTTPException as exc:
                detail = exc.detail if isinstance(exc.detail, dict) else {}
                token_check = {
                    "valid": False,
                    "reason": str(detail.get("code") or f"http_{exc.status_code}"),
                    "message": str(detail.get("message") or "Invalid, expired, or revoked MCP Bearer key."),
                }
                probe_ctx = None
    else:
        has_mut = any(
            _can_grant_mcp_permission(principal, k) for k in DEFAULT_MCP_MUTATION_PERMISSIONS
        )
        probe_ctx = McpAuthContext(
            credential_id="diagnostics-preview",
            tenant_id=principal.active_tenant_id,
            user_id=principal.user_id,
            membership_id=principal.membership_id or "",
            key_prefix="cam_mcp_diag",
            allow_mutations=has_mut,
            rate_limit_per_minute=60,
            rate_limit_remaining=60,
            rate_limit_reset_seconds=60,
            principal=principal,
        )

    all_tools = list_tool_definitions()
    authorized_tools: list[str] = []
    if probe_ctx is not None:
        for t in all_tools:
            if is_tool_authorized_for_context(str(t["name"]), probe_ctx)[0]:
                authorized_tools.append(str(t["name"]))
        resources = list_mcp_resources(probe_ctx)
        templates = list_mcp_resource_templates(probe_ctx)
    else:
        resources = []
        templates = []

    prompts = list_prompt_definitions()
    duration_ms = round((perf_counter() - started) * 1000, 2)

    return JSONResponse(
        status_code=200,
        content={
            "ok": bool(settings.CAM_MCP_ENABLED) and (token_check is None or token_check.get("valid") is True),
            "enabled": bool(settings.CAM_MCP_ENABLED),
            "mode": probe_mode,
            "endpoint_url": _endpoint_url(settings),
            "protocol_versions": list(SUPPORTED_PROTOCOL_VERSIONS),
            "capabilities": ["tools", "prompts", "resources", "completions", "logging"],
            "max_concurrent": _effective_mcp_concurrency(settings),
            "queue_wait_seconds": float(settings.CAM_MCP_QUEUE_WAIT_SECONDS),
            "latency_ms": duration_ms,
            "total_tools_count": len(all_tools),
            "authorized_tools_count": len(authorized_tools),
            "authorized_tools": authorized_tools,
            "resources_count": len(resources),
            "resource_templates_count": len(templates),
            "prompts_count": len(prompts),
            "prompt_names": [str(p["name"]) for p in prompts],
            "token_check": token_check,
        },
        headers={"Cache-Control": "no-store"},
    )
