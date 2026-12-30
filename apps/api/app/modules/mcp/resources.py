from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import unquote

from fastapi import Request

from app.modules.mcp.auth import McpAuthContext
from app.modules.mcp.tools import (
    McpToolExecutionError,
    execute_mcp_tool,
    is_tool_authorized_for_context,
    list_tool_definitions,
)


class McpResourceError(Exception):
    def __init__(self, code: int, message: str, *, data: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


_ASSET_TEMPLATE_RE = re.compile(r"^cam://explorer/assets/(?P<asset_id>[^/?#\s]{1,128})$")
_GATOR_TEMPLATE_RE = re.compile(
    r"^cam://gatorhats/(?P<item_type>keyword|product|source_plan|campaign|candidate|job|typography_reference)/(?P<item_id>[^?#]+)$"
)
_ETSY_TEMPLATE_RE = re.compile(r"^cam://etsy-spy/listings/(?P<listing_key>[^/?#\s]{1,150})$")
_REVIEW_TEMPLATE_RE = re.compile(r"^cam://review-board/issues/(?P<issue_id>[^/?#\s]{1,64})$")


def _can_access(
    context: McpAuthContext,
    permission_key: str,
    nav_modules: frozenset[str] | None = None,
) -> bool:
    principal = context.principal
    if permission_key not in principal.effective_permissions:
        return False
    if (
        nav_modules is not None
        and not principal.platform_admin
        and principal.navigation_modules is not None
        and not nav_modules.intersection(principal.navigation_modules)
    ):
        return False
    return True


def list_mcp_resources(context: McpAuthContext) -> list[dict[str, Any]]:
    resources: list[dict[str, Any]] = [
        {
            "uri": "cam://workspace/overview",
            "name": "CAM Workspace & Credential Overview",
            "description": (
                "Active tenant workspace, credential rate-limit status, granted MCP scopes, "
                "and exact list of authorized vs restricted CAM tools for this key."
            ),
            "mimeType": "application/json",
        }
    ]
    if _can_access(context, "assets.read", frozenset({"assets"})):
        resources.extend(
            [
                {
                    "uri": "cam://explorer/sources",
                    "name": "Asset Explorer Connected Sources",
                    "description": "Connected Google Drive, OneDrive, and SharePoint sources, folder scopes, and Search V3 readiness.",
                    "mimeType": "application/json",
                },
                {
                    "uri": "cam://explorer/tags",
                    "name": "Asset Explorer Tag Catalog & Metadata Schemas",
                    "description": "System tags and active tenant metadata profile schemas for search and curation.",
                    "mimeType": "application/json",
                },
            ]
        )
    if _can_access(context, "realistic_review_ugc.read", frozenset({"realistic-review-ugc"})):
        resources.append(
            {
                "uri": "cam://gatorhats/overview",
                "name": "GatorHats Workspace Overview",
                "description": "Live GatorHats Stage 0–5 pipeline snapshot, products count, colorway catalog, and active skills.",
                "mimeType": "application/json",
            }
        )
    if _can_access(context, "etsy_spy.read", frozenset({"etsy-spy"})):
        resources.append(
            {
                "uri": "cam://etsy-spy/overview",
                "name": "Tiktok Spy (Etsy & Amazon) Workspace Overview",
                "description": "Live Tiktok Spy (unified Etsy & Amazon) Eligible, Picked, and Later listing counts, multi-garment options, observed VN days, occasion groups, and Scout agents.",
                "mimeType": "application/json",
            }
        )
    if _can_access(context, "public_review.read", frozenset({"review-board"})):
        resources.append(
            {
                "uri": "cam://review-board/stats",
                "name": "Review Board Issue Statistics",
                "description": "Open and resolved Review Board issue counts, resolution rate, and active shares.",
                "mimeType": "application/json",
            }
        )
    if _can_access(context, "ai_operations.read", frozenset({"operations", "queue", "branding-dna"})):
        resources.append(
            {
                "uri": "cam://ai-operations/summary",
                "name": "AI Operations & Processing Queue Summary",
                "description": "30-day AI job summary, success/failure rates, latency, and processing throughput.",
                "mimeType": "application/json",
            }
        )
    return resources


def list_mcp_resource_templates(context: McpAuthContext) -> list[dict[str, Any]]:
    templates: list[dict[str, Any]] = []
    if _can_access(context, "assets.read", frozenset({"assets"})):
        templates.append(
            {
                "uriTemplate": "cam://explorer/assets/{asset_id}",
                "name": "Asset Explorer Asset Dossier",
                "description": "Full authoritative PostgreSQL asset details, AI metadata, tags, rating, and signed 24h media URLs.",
                "mimeType": "application/json",
            }
        )
    if _can_access(context, "realistic_review_ugc.read", frozenset({"realistic-review-ugc"})):
        templates.append(
            {
                "uriTemplate": "cam://gatorhats/{item_type}/{item_id}",
                "name": "GatorHats 360-Degree Entity Dossier",
                "description": "Full GatorHats detail for item_type in (keyword, product, source_plan, campaign, candidate, job, typography_reference).",
                "mimeType": "application/json",
            }
        )
    if _can_access(context, "etsy_spy.read", frozenset({"etsy-spy"})):
        templates.append(
            {
                "uriTemplate": "cam://etsy-spy/listings/{listing_key}",
                "name": "Tiktok Spy 360-Degree Listing Dossier (Etsy ID or Amazon ASIN)",
                "description": "Full Tiktok Spy dossier for an Etsy numeric listing_key or 10-char Amazon ASIN including observations, multi-garment bundles, extracted designs, 10-slot packs, TikTok SEO draft, and Video UGC.",
                "mimeType": "application/json",
            }
        )
    if _can_access(context, "public_review.read", frozenset({"review-board"})):
        templates.append(
            {
                "uriTemplate": "cam://review-board/issues/{issue_id}",
                "name": "Review Board Annotation Issue Detail",
                "description": "Full Review Board annotation thread, pin coordinates, and signed 24h asset preview link.",
                "mimeType": "application/json",
            }
        )
    return templates


def build_workspace_overview_document(context: McpAuthContext) -> dict[str, Any]:
    authorized_tools: list[str] = []
    restricted_tools: list[dict[str, str]] = []
    for tool_def in list_tool_definitions():
        tname = str(tool_def["name"])
        ok, reason = is_tool_authorized_for_context(tname, context)
        if ok:
            authorized_tools.append(tname)
        else:
            restricted_tools.append({"name": tname, "reason": reason or "permission_required"})

    return {
        "tenant_id": context.tenant_id,
        "user_id": context.user_id,
        "credential": {
            "credential_id": context.credential_id,
            "key_prefix": context.key_prefix,
            "allow_mutations": context.allow_mutations,
            "rate_limit_per_minute": context.rate_limit_per_minute,
            "rate_limit_remaining": context.rate_limit_remaining,
            "expires_at_epoch": context.expires_at_epoch,
        },
        "effective_permissions": sorted(context.principal.effective_permissions),
        "navigation_modules": (
            sorted(context.principal.navigation_modules)
            if context.principal.navigation_modules is not None
            else None
        ),
        "authorized_tools": authorized_tools,
        "restricted_tools": restricted_tools,
    }


async def read_mcp_resource(
    uri: str,
    *,
    context: McpAuthContext,
    request: Request,
) -> dict[str, Any]:
    clean_uri = (uri or "").strip()
    if not clean_uri:
        raise McpResourceError(-32602, "Invalid params: 'uri' must be a non-empty string.")

    try:
        if clean_uri == "cam://workspace/overview":
            doc = build_workspace_overview_document(context)
        elif clean_uri == "cam://explorer/sources":
            doc = await execute_mcp_tool(
                name="cam_list_sources",
                arguments={"include_search_capabilities": True},
                context=context,
                request=request,
            )
        elif clean_uri == "cam://explorer/tags":
            doc = await execute_mcp_tool(
                name="cam_list_tags",
                arguments={"include_metadata_profiles": True},
                context=context,
                request=request,
            )
        elif clean_uri == "cam://gatorhats/overview":
            doc = await execute_mcp_tool(
                name="cam_gatorhats_query",
                arguments={"dataset": "overview"},
                context=context,
                request=request,
            )
        elif clean_uri == "cam://etsy-spy/overview":
            doc = await execute_mcp_tool(
                name="cam_etsy_spy_query",
                arguments={"dataset": "overview"},
                context=context,
                request=request,
            )
        elif clean_uri == "cam://review-board/stats":
            doc = await execute_mcp_tool(
                name="cam_review_board_query",
                arguments={"dataset": "stats"},
                context=context,
                request=request,
            )
        elif clean_uri == "cam://ai-operations/summary":
            doc = await execute_mcp_tool(
                name="cam_ai_operations_query",
                arguments={"dataset": "summary", "days": 30},
                context=context,
                request=request,
            )
        elif m_asset := _ASSET_TEMPLATE_RE.match(clean_uri):
            doc = await execute_mcp_tool(
                name="cam_get_asset",
                arguments={"asset_id": unquote(m_asset.group("asset_id"))},
                context=context,
                request=request,
            )
        elif m_gator := _GATOR_TEMPLATE_RE.match(clean_uri):
            doc = await execute_mcp_tool(
                name="cam_gatorhats_get_item",
                arguments={
                    "item_type": m_gator.group("item_type"),
                    "item_id": unquote(m_gator.group("item_id")),
                },
                context=context,
                request=request,
            )
        elif m_etsy := _ETSY_TEMPLATE_RE.match(clean_uri):
            doc = await execute_mcp_tool(
                name="cam_etsy_spy_get_listing",
                arguments={"listing_key": unquote(m_etsy.group("listing_key"))},
                context=context,
                request=request,
            )
        elif m_rev := _REVIEW_TEMPLATE_RE.match(clean_uri):
            doc = await execute_mcp_tool(
                name="cam_review_board_query",
                arguments={
                    "dataset": "issue_detail",
                    "issue_id": unquote(m_rev.group("issue_id")),
                },
                context=context,
                request=request,
            )
        else:
            raise McpResourceError(
                -32002,
                f"Resource not found: '{clean_uri}'.",
                data={"uri": clean_uri},
            )
    except McpToolExecutionError as exc:
        if exc.code in {"asset_not_found", "not_found", "review_issue_not_found", "listing_not_found"}:
            raise McpResourceError(-32002, exc.message, data={"uri": clean_uri, "code": exc.code}) from exc
        raise McpResourceError(-32603, exc.message, data={"uri": clean_uri, "code": exc.code}) from exc

    return {
        "contents": [
            {
                "uri": clean_uri,
                "mimeType": "application/json",
                "text": json.dumps(doc, ensure_ascii=False, default=str),
            }
        ]
    }


_COMPLETION_CANDIDATES: dict[str, tuple[str, ...]] = {
    "workspace": ("gatorhats", "etsy-spy", "explorer", "review-board"),
    "marketplace": ("all", "etsy", "amazon"),
    "garment_code": ("C1717", "G180", "G185", "G500"),
    "color_key": (
        "natural-black",
        "black",
        "navy",
        "forest-green",
        "khaki",
        "stone",
        "charcoal",
        "maroon",
        "royal-blue",
        "olive",
        "brown",
        "pink",
        "white",
    ),
    "group": ("all", "christmas", "halloween", "thanksgiving", "valentines", "mothers-day", "fathers-day", "other"),
    "status": ("open", "resolved", "all", "failed", "running", "queued", "pending", "retrying"),
    "item_type": (
        "keyword",
        "product",
        "source_plan",
        "campaign",
        "candidate",
        "job",
        "typography_reference",
    ),
    "job_type": ("asset_analyze", "image_generate", "ai_batch_prepare", "ai_batch_submit", "ai_batch_poll", "ai_batch_import", "ai_batch_retry_items"),
}


def complete_mcp_reference(
    ref: dict[str, Any],
    argument: dict[str, Any],
) -> dict[str, Any]:
    ref_type = str(ref.get("type") or "").strip()
    if ref_type not in {"ref/prompt", "ref/resource"}:
        raise McpResourceError(-32602, "Invalid params: ref.type must be 'ref/prompt' or 'ref/resource'.")
    arg_name = str(argument.get("name") or "").strip()
    prefix = str(argument.get("value") or "").strip().lower()
    pool = _COMPLETION_CANDIDATES.get(arg_name, ())
    matches = [item for item in pool if item.lower().startswith(prefix)][:50]
    return {
        "completion": {
            "values": matches,
            "total": len(matches),
            "hasMore": False,
        }
    }
