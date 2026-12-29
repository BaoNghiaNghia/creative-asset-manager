from __future__ import annotations

from datetime import datetime
import json
from typing import Any, get_args
from urllib.parse import quote

from fastapi import HTTPException, Request
from pydantic import ValidationError
from sqlalchemy import func, select

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.modules.ai_metadata.model import AssetAiAnalysisModel, MetadataProfileModel
from app.modules.asset_details.router import (
    MAX_JSON_DEPTH,
    MAX_JSON_NODES,
    analysis_doc,
    bounded,
    iso,
    related_ids,
    safe_url,
    source_preview_url,
    source_provider,
)
from app.modules.assets.model import (
    AssetModel,
    AssetSourceLinkModel,
    ExternalSourceModel,
    SourceAssetModel,
)
from app.modules.assets.source_url import resolve_source_web_url
from app.modules.assets.status_service import AssetProcessingStatusService
from app.modules.authorization.folder_scope import ViewerFolderScopeService
from app.modules.authorization.principal import CurrentPrincipal, is_pure_viewer
from app.modules.explorer.breadcrumb import resolve_breadcrumb
from app.modules.explorer.folder_notes import FolderNoteModel
from app.modules.explorer.media_types import infer_media_type, is_previewable_media
from app.modules.explorer.tenant_source import TenantSourceResolver
from app.modules.mcp.ai_operations_tools import (
    ai_operations_tool_definitions,
    execute_ai_operations_action,
    execute_ai_operations_query,
)
from app.modules.mcp.auth import McpAuthContext
from app.modules.mcp.review_board_tools import (
    execute_review_board_action,
    execute_review_board_query,
    review_board_tool_definitions,
)
from app.modules.mcp.media_links import sign_mcp_media_urls_in_payload
from app.modules.mcp.etsy_spy_actions import (
    etsy_spy_action_tool_definitions,
    execute_etsy_spy_action,
)
from app.modules.mcp.etsy_spy_tools import (
    etsy_spy_tool_definitions,
    execute_etsy_spy_get_listing,
    execute_etsy_spy_query,
    execute_tiktok_trending_music_query,
    tiktok_music_tool_definitions,
)
from app.modules.mcp.explorer_actions import (
    execute_explorer_asset_action,
    explorer_action_tool_definitions,
)
from app.modules.mcp.gatorhats_actions import (
    GATORHATS_ACTION_TOOL_NAMES,
    execute_gatorhats_action,
    gatorhats_action_tool_definitions,
)
from app.modules.mcp.gatorhats_tools import (
    execute_gatorhats_get_item,
    execute_gatorhats_query,
    gatorhats_tool_definitions,
)
from app.modules.metadata.asset_service import AssetMetadataService
from app.modules.pipeline.model import AssetPipelineModel
from app.modules.processing.model import ProcessingJobModel
from app.modules.search.router import (
    EXAMPLES as SEARCH_EXAMPLES,
    _search_generation,
    search as search_v3_endpoint,
    search_config,
    suggestions as search_suggestions_endpoint,
)
from app.modules.search.schema import DesignType, SearchCoreFilters, SearchV3Request
from app.modules.storage.model import AssetStorageObjectModel
from app.modules.tag.cache import tag_catalog_cache
from app.modules.tag.service import TagService
from app.modules.video_search.router import VideoSearchRequest, video_search as video_search_endpoint
from app.modules.visual_search.router import find_similar_by_asset as visual_search_by_asset_endpoint
from app.modules.visual_search.schema import VisualSearchByAssetRequest
from app.providers.source_factory import create_source_provider


class McpToolExecutionError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        required_permission: str | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.required_permission = required_permission


_TOOL_PERMISSION_NAV_MODULES: dict[str, frozenset[str]] = {
    "assets.read": frozenset({"assets"}),
    "search.read": frozenset({"assets"}),
    "public_review.read": frozenset({"review-board"}),
    "ai_operations.read": frozenset({"operations", "queue", "branding-dna"}),
    "ai_budget.read": frozenset({"operations"}),
}

_TOOL_AUTH_RULES: dict[str, tuple[tuple[str, ...], frozenset[str] | None, bool]] = {
    "cam_list_sources": (("assets.read",), frozenset({"assets"}), False),
    "cam_search_assets": (("search.read",), frozenset({"assets"}), False),
    "cam_get_asset": (("assets.read",), frozenset({"assets"}), False),
    "cam_browse_explorer": (("assets.read",), frozenset({"assets"}), False),
    "cam_list_tags": (("assets.read",), frozenset({"assets"}), False),
    "cam_get_asset_metadata_batch": (("assets.read",), frozenset({"assets"}), False),
    "cam_explorer_asset_action": (("assets.manage",), frozenset({"assets"}), True),
    "cam_gatorhats_query": (("realistic_review_ugc.read",), frozenset({"realistic-review-ugc"}), False),
    "cam_gatorhats_get_item": (("realistic_review_ugc.read",), frozenset({"realistic-review-ugc"}), False),
    "cam_gatorhats_keyword_action": (
        ("realistic_review_ugc.run", "typography_generate.run"),
        frozenset({"realistic-review-ugc"}),
        True,
    ),
    "cam_gatorhats_products_action": (
        ("realistic_review_ugc.run", "realistic_review_ugc.configure", "assets.generate"),
        frozenset({"realistic-review-ugc"}),
        True,
    ),
    "cam_gatorhats_reviews_and_ops_action": (
        (
            "realistic_review_ugc.run",
            "realistic_review_ugc.configure",
            "typography_reference.upload",
            "typography_reference.manage",
        ),
        frozenset({"realistic-review-ugc"}),
        True,
    ),
    "cam_etsy_spy_query": (("etsy_spy.read",), frozenset({"etsy-spy"}), False),
    "cam_etsy_spy_get_listing": (("etsy_spy.read",), frozenset({"etsy-spy"}), False),
    "cam_tiktok_trending_music": (("etsy_spy.read",), frozenset({"etsy-spy"}), False),
    "cam_etsy_spy_action": (("etsy_spy.manage",), frozenset({"etsy-spy"}), True),
    "cam_review_board_query": (
        ("public_review.read", "public_review.manage"),
        frozenset({"review-board"}),
        False,
    ),
    "cam_review_board_action": (
        ("public_review.resolve", "public_review.manage"),
        frozenset({"review-board"}),
        True,
    ),
    "cam_ai_operations_query": (
        ("ai_operations.read",),
        frozenset({"operations", "queue", "branding-dna"}),
        False,
    ),
    "cam_ai_operations_action": (
        ("ai_jobs.retry", "ai_jobs.cancel"),
        frozenset({"operations", "queue"}),
        True,
    ),
}


def is_tool_authorized_for_context(
    tool_name: str,
    context: McpAuthContext,
) -> tuple[bool, str | None]:
    rule = _TOOL_AUTH_RULES.get(tool_name)
    if rule is None:
        return False, "unknown_tool"
    any_perms, nav_modules, requires_mutations = rule
    if requires_mutations and not context.allow_mutations:
        return False, "mutations_disabled"
    principal = context.principal
    if not principal.effective_permissions.intersection(any_perms):
        return False, f"missing_permission:{'|'.join(any_perms)}"
    if (
        nav_modules is not None
        and not principal.platform_admin
        and principal.navigation_modules is not None
        and not nav_modules.intersection(principal.navigation_modules)
    ):
        return False, "navigation_access_required"
    return True, None


def _require_tool_permission(principal: CurrentPrincipal, permission_key: str) -> None:
    if permission_key not in principal.effective_permissions:
        raise McpToolExecutionError(
            "permission_required",
            f"MCP credential lacks required permission '{permission_key}'.",
            required_permission=permission_key,
        )
    required_modules = _TOOL_PERMISSION_NAV_MODULES.get(permission_key)
    if (
        required_modules
        and not principal.platform_admin
        and principal.navigation_modules is not None
        and not (required_modules & frozenset(principal.navigation_modules))
    ):
        raise McpToolExecutionError(
            "navigation_access_required",
            f"MCP credential owner is not assigned a workspace module required for '{permission_key}'.",
            required_permission=permission_key,
        )


def _clamp_int(value: Any, *, default: int, minimum: int, maximum: int, field_name: str) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise McpToolExecutionError("invalid_arguments", f"'{field_name}' must be an integer.")
    if value < minimum or value > maximum:
        raise McpToolExecutionError(
            "invalid_arguments",
            f"'{field_name}' must be between {minimum} and {maximum}.",
        )
    return value


def _to_plain(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    return value


def _explorer_media_urls(
    *,
    provider: str,
    external_source_id: str | None,
    external_asset_id: str | None,
    filename: str | None,
    mime_type: str | None,
    deleted: bool = False,
) -> dict[str, str | None]:
    if deleted or not external_source_id or not external_asset_id:
        return {"preview_url": None, "image_url": None, "media_url": None}
    eff_mime = infer_media_type(filename, mime_type)
    norm_mime = (eff_mime or "").split(";", 1)[0].strip().lower()
    q_item = quote(str(external_asset_id), safe="")
    q_src = f"provider={provider}&external_source_id={quote(str(external_source_id), safe='')}"
    media_url = f"/api/explorer/media/{q_item}?{q_src}"
    previewable = is_previewable_media(filename, eff_mime)
    preview_ep = "thumbnail" if provider in {"google-drive", "onedrive"} else "media"
    preview_url = f"/api/explorer/{preview_ep}/{q_item}?{q_src}" if previewable else None
    if norm_mime == "image/avif" or str(filename or "").lower().endswith(".avif"):
        image_url: str | None = f"/api/explorer/preview/{q_item}?{q_src}"
    elif norm_mime in {"image/heic", "image/heif"}:
        image_url = preview_url
    elif norm_mime.startswith("image/"):
        image_url = media_url
    else:
        image_url = None
    return {
        "preview_url": preview_url,
        "image_url": image_url,
        "media_url": media_url,
    }


def _enrich_search_items_media(
    plain: Any,
    *,
    default_provider: str | None,
    default_external_source_id: str | None,
) -> Any:
    if not isinstance(plain, dict) or not isinstance(plain.get("items"), list):
        return plain
    for item in plain["items"]:
        if not isinstance(item, dict):
            continue
        ext_item_id = item.get("id") or item.get("external_asset_id")
        ext_src_id = item.get("external_source_id") or default_external_source_id
        if not ext_item_id or not ext_src_id:
            continue
        prov = str(item.get("provider") or default_provider or "google-drive")
        urls = _explorer_media_urls(
            provider=prov,
            external_source_id=str(ext_src_id),
            external_asset_id=str(ext_item_id),
            filename=item.get("name") or item.get("filename"),
            mime_type=item.get("mime_type"),
        )
        if not item.get("thumbnail_url") and urls["preview_url"]:
            item["thumbnail_url"] = urls["preview_url"]
        item.setdefault("preview_url", item.get("thumbnail_url") or urls["preview_url"])
        item.setdefault("image_url", urls["image_url"])
        item.setdefault("media_url", urls["media_url"])
    return plain


def list_tool_definitions() -> list[dict[str, Any]]:
    read_only_annotations = {
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }
    return [
        {
            "name": "cam_list_sources",
            "description": (
                "List active connected asset sources (Google Drive, OneDrive, SharePoint, external) "
                "for the current CAM tenant, permitted root folder scopes, and Search V3 capabilities."
            ),
            "annotations": read_only_annotations,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "include_search_capabilities": {
                        "type": "boolean",
                        "default": True,
                        "description": "Include Search V3 readiness, configured facet names, and query examples.",
                    }
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "cam_search_assets",
            "description": (
                "Search tenant assets in Creative Asset Manager using Search V3 text/facet query, "
                "autocomplete suggestions, video content search, or visual similarity by asset_id."
            ),
            "annotations": read_only_annotations,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "mode": {
                        "type": "string",
                        "enum": ["text", "suggest", "video", "visual_similar"],
                        "default": "text",
                    },
                    "query": {"type": "string", "maxLength": 500},
                    "reference_asset_id": {
                        "type": "string",
                        "description": "Required when mode='visual_similar'.",
                    },
                    "external_source_id": {"type": "string"},
                    "source_provider": {
                        "type": "string",
                        "enum": ["google-drive", "onedrive", "sharepoint"],
                    },
                    "folder_id": {"type": "string"},
                    "design_types": {
                        "type": "array",
                        "items": {"type": "string"},
                        "maxItems": 3,
                    },
                    "facets": {
                        "type": "object",
                        "additionalProperties": {"type": "array", "items": {"type": "string"}},
                    },
                    "media_kind": {
                        "type": "array",
                        "items": {"type": "string", "enum": ["image", "video", "pdf", "document"]},
                    },
                    "mime_type": {"type": "array", "items": {"type": "string"}},
                    "extension": {"type": "array", "items": {"type": "string"}},
                    "has_visible_text": {"type": "boolean"},
                    "has_ai_metadata": {"type": "boolean"},
                    "source_modified_from": {"type": "string"},
                    "source_modified_to": {"type": "string"},
                    "file_size_min": {"type": "integer", "minimum": 0},
                    "file_size_max": {"type": "integer", "minimum": 0},
                    "sort": {
                        "type": "string",
                        "enum": ["relevance", "newest", "oldest", "name_asc", "name_desc"],
                        "default": "relevance",
                    },
                    "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20},
                    "offset": {"type": "integer", "minimum": 0, "maximum": 500, "default": 0},
                    "cursor": {"type": "string"},
                    "include_facets": {"type": "boolean", "default": True},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "cam_get_asset",
            "description": (
                "Fetch full tenant-scoped asset details from PostgreSQL (source links, active AI analysis, "
                "tags, rating, lifecycle status, and optional jobs/history) by asset_id, content_hash, "
                "or (external_source_id, external_asset_id)."
            ),
            "annotations": read_only_annotations,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "asset_id": {"type": "string"},
                    "content_hash": {"type": "string"},
                    "external_source_id": {"type": "string"},
                    "external_asset_id": {"type": "string"},
                    "include_analysis_history": {"type": "boolean", "default": False},
                    "include_pipeline_and_jobs": {"type": "boolean", "default": True},
                    "include_inline_image": {
                        "type": "boolean",
                        "default": False,
                        "description": "When true, appends <=512px WebP MCP image content block(s) for direct multimodal AI vision inspection.",
                    },
                    "max_inline_images": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 4,
                        "default": 1,
                        "description": "Maximum inline WebP image blocks to attach when include_inline_image=true (1..4).",
                    },
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "cam_browse_explorer",
            "description": (
                "Browse folders and files inside a connected tenant source with viewer folder scope "
                "enforcement, breadcrumb trail, linked internal asset IDs, and folder notes."
            ),
            "annotations": read_only_annotations,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "external_source_id": {"type": "string"},
                    "folder_id": {"type": "string"},
                    "source_mode": {
                        "type": "string",
                        "enum": ["indexed", "live_provider"],
                        "default": "indexed",
                    },
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 50},
                    "offset": {"type": "integer", "minimum": 0, "maximum": 10000, "default": 0},
                    "cursor": {"type": "string"},
                    "include_folder_note": {"type": "boolean", "default": True},
                },
                "required": ["external_source_id"],
                "additionalProperties": False,
            },
        },
        {
            "name": "cam_list_tags",
            "description": (
                "List the CAM tag catalog and active tenant metadata profile schemas/facets "
                "for accurate search filtering and classification."
            ),
            "annotations": read_only_annotations,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "include_metadata_profiles": {"type": "boolean", "default": True}
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "cam_get_asset_metadata_batch",
            "description": (
                "Batch-read lightweight metadata (tags, rating, lifecycle status, design_type, AI summary) "
                "for up to 50 tenant assets in a single request."
            ),
            "annotations": read_only_annotations,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "asset_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "maxItems": 50,
                    },
                    "external_items": {
                        "type": "array",
                        "maxItems": 50,
                        "items": {
                            "type": "object",
                            "properties": {
                                "external_source_id": {"type": "string"},
                                "external_asset_id": {"type": "string"},
                            },
                            "required": ["external_source_id", "external_asset_id"],
                            "additionalProperties": False,
                        },
                    },
                },
                "additionalProperties": False,
            },
        },
        *explorer_action_tool_definitions(),
        *etsy_spy_tool_definitions(read_only_annotations),
        *tiktok_music_tool_definitions(read_only_annotations),
        *etsy_spy_action_tool_definitions(),
        *gatorhats_tool_definitions(read_only_annotations),
        *gatorhats_action_tool_definitions(),
        *review_board_tool_definitions(read_only_annotations),
        *ai_operations_tool_definitions(read_only_annotations),
    ]


async def _dispatch_mcp_tool_raw(
    *,
    name: str,
    arguments: dict[str, Any],
    context: McpAuthContext,
    request: Request,
) -> dict[str, Any]:
    if name == "cam_list_sources":
        return _tool_list_sources(arguments, context.principal)
    if name == "cam_search_assets":
        return await _tool_search_assets(arguments, context.principal, request)
    if name == "cam_get_asset":
        return _tool_get_asset(arguments, context.principal)
    if name == "cam_browse_explorer":
        return await _tool_browse_explorer(arguments, context.principal)
    if name == "cam_list_tags":
        return _tool_list_tags(arguments, context.principal)
    if name == "cam_get_asset_metadata_batch":
        return _tool_get_asset_metadata_batch(arguments, context.principal)
    if name == "cam_etsy_spy_query":
        return execute_etsy_spy_query(arguments, context.principal)
    if name == "cam_etsy_spy_get_listing":
        return await execute_etsy_spy_get_listing(arguments, context.principal)
    if name == "cam_tiktok_trending_music":
        return execute_tiktok_trending_music_query(arguments, context.principal)
    if name == "cam_gatorhats_query":
        return execute_gatorhats_query(arguments, context.principal)
    if name == "cam_gatorhats_get_item":
        return execute_gatorhats_get_item(arguments, context.principal)
    if name == "cam_etsy_spy_action":
        return await execute_etsy_spy_action(
            arguments=arguments,
            context=context,
        )
    if name == "cam_explorer_asset_action":
        return await execute_explorer_asset_action(
            arguments=arguments,
            context=context,
        )
    if name == "cam_review_board_query":
        return execute_review_board_query(arguments, context.principal)
    if name == "cam_review_board_action":
        return await execute_review_board_action(arguments=arguments, context=context)
    if name == "cam_ai_operations_query":
        return await execute_ai_operations_query(arguments, context.principal)
    if name == "cam_ai_operations_action":
        return await execute_ai_operations_action(arguments=arguments, context=context)
    if name in GATORHATS_ACTION_TOOL_NAMES:
        return await execute_gatorhats_action(
            name=name,
            arguments=arguments,
            context=context,
            request=request,
        )
    raise McpToolExecutionError("unknown_tool", f"Unknown MCP tool '{name}'.")


async def execute_mcp_tool(
    *,
    name: str,
    arguments: dict[str, Any],
    context: McpAuthContext,
    request: Request,
) -> dict[str, Any]:
    raw_output = await _dispatch_mcp_tool_raw(
        name=name,
        arguments=arguments,
        context=context,
        request=request,
    )
    return sign_mcp_media_urls_in_payload(
        raw_output,
        context=context,
        request=request,
    )


def _tool_list_sources(arguments: dict[str, Any], principal: CurrentPrincipal) -> dict[str, Any]:
    _require_tool_permission(principal, "assets.read")
    include_caps = bool(arguments.get("include_search_capabilities", True))
    tenant = principal.active_tenant_id
    settings = get_settings()

    with SessionLocal() as session:
        rows = list(
            session.scalars(
                select(ExternalSourceModel)
                .where(ExternalSourceModel.tenant_id == tenant)
                .order_by(ExternalSourceModel.created_at.asc(), ExternalSourceModel.id.asc())
            )
        )
        scope_service = ViewerFolderScopeService(session)
        sources_out: list[dict[str, Any]] = []
        for source in rows:
            access = scope_service.access(
                tenant_id=tenant,
                membership_id=principal.membership_id,
                roles=principal.effective_roles,
                external_source_id=source.id,
            )
            meta = source.source_metadata if isinstance(source.source_metadata, dict) else {}
            default_root = str(meta.get("root_folder_id") or meta.get("folder_id") or "root")
            permitted_roots = sorted(access.folder_ids) if access.restricted else [default_root]
            sources_out.append(
                {
                    "external_source_id": source.id,
                    "source_key": source.source_key,
                    "source_type": source.source_type,
                    "source_provider": source_provider(source.source_type),
                    "display_name": source.display_name or source.source_key,
                    "status": source.status,
                    "viewer_folder_restricted": access.restricted,
                    "permitted_root_folder_ids": permitted_roots,
                    "updated_at": iso(source.updated_at),
                }
            )

        payload: dict[str, Any] = {
            "tenant_id": tenant,
            "sources": sources_out,
        }
        if include_caps:
            _, facets = search_config(session, tenant)
            readiness = _search_generation(session, tenant, settings)
            payload["search_capabilities"] = {
                "selected_version": "v3",
                "readiness": readiness,
                "search_available": readiness in {"ready", "verification_unknown"},
                "visual_search_enabled": bool(settings.VISUAL_SEARCH_ENABLED),
                "video_search_enabled": bool(settings.VIDEO_SEARCH_ENABLED),
                "facet_names": facets,
                "design_types": list(get_args(DesignType)),
                "examples": list(SEARCH_EXAMPLES),
            }
        session.commit()
    return payload


async def _tool_search_assets(
    arguments: dict[str, Any],
    principal: CurrentPrincipal,
    request: Request,
) -> dict[str, Any]:
    _require_tool_permission(principal, "search.read")
    mode = str(arguments.get("mode") or "text").strip().lower()
    if mode not in {"text", "suggest", "video", "visual_similar"}:
        raise McpToolExecutionError("invalid_arguments", "Unsupported search mode.")

    limit = _clamp_int(arguments.get("limit"), default=20, minimum=1, maximum=50, field_name="limit")
    offset = _clamp_int(arguments.get("offset"), default=0, minimum=0, maximum=500, field_name="offset")
    query = str(arguments.get("query") or "").strip() or None
    external_source_id = str(arguments.get("external_source_id") or "").strip() or None
    provider = str(arguments.get("source_provider") or "").strip() or None

    try:
        if mode == "suggest":
            if not query or len(query) < 2:
                raise McpToolExecutionError(
                    "invalid_arguments",
                    "mode='suggest' requires a 'query' with at least 2 characters.",
                )
            res = await search_suggestions_endpoint(
                q=query,
                source_provider=provider,
                external_source_id=external_source_id,
                limit=min(limit, 10),
                principal=principal,
            )
            return bounded(_to_plain(res))

        if mode == "video":
            if not query:
                raise McpToolExecutionError("invalid_arguments", "mode='video' requires a non-empty 'query'.")
            video_req = VideoSearchRequest(
                query=query,
                limit=limit,
                offset=offset,
                external_source_id=external_source_id,
                design_types=list(arguments.get("design_types") or []),
            )
            with SessionLocal() as session:
                res = await video_search_endpoint(video_req, session=session, principal=principal)
                session.commit()
            return bounded(
                _enrich_search_items_media(
                    _to_plain(res),
                    default_provider=provider,
                    default_external_source_id=external_source_id,
                )
            )

        core_filters = SearchCoreFilters(
            media_kind=list(arguments.get("media_kind") or []),
            mime_type=list(arguments.get("mime_type") or []),
            extension=list(arguments.get("extension") or []),
            source_modified_from=arguments.get("source_modified_from"),
            source_modified_to=arguments.get("source_modified_to"),
            file_size_min=arguments.get("file_size_min"),
            file_size_max=arguments.get("file_size_max"),
            has_visible_text=arguments.get("has_visible_text"),
            has_ai_metadata=arguments.get("has_ai_metadata"),
        )

        if mode == "visual_similar":
            ref_id = str(arguments.get("reference_asset_id") or "").strip()
            if not ref_id:
                raise McpToolExecutionError(
                    "invalid_arguments",
                    "mode='visual_similar' requires 'reference_asset_id'.",
                )
            folder_id = str(arguments.get("folder_id") or "").strip() or None
            scope = "folder" if folder_id else ("source" if external_source_id else "all")
            vis_req = VisualSearchByAssetRequest(
                asset_id=ref_id,
                text=query,
                scope=scope,
                source_provider=provider,
                external_source_id=external_source_id,
                folder_id=folder_id,
                filters=core_filters,
                cursor=arguments.get("cursor"),
                limit=limit,
            )
            res = await visual_search_by_asset_endpoint(
                request=request,
                body=vis_req,
                principal=principal,
            )
            return bounded(
                _enrich_search_items_media(
                    _to_plain(res),
                    default_provider=provider,
                    default_external_source_id=external_source_id,
                )
            )

        v3_req = SearchV3Request(
            query=query,
            source_provider=provider,
            external_source_id=external_source_id,
            facets=dict(arguments.get("facets") or {}),
            filters=core_filters,
            offset=offset if not arguments.get("cursor") else 0,
            design_types=list(arguments.get("design_types") or []),
            cursor=arguments.get("cursor"),
            limit=limit,
            include_facets=bool(arguments.get("include_facets", True)),
            sort=str(arguments.get("sort") or "relevance"),
            debug=False,
        )
        res = await search_v3_endpoint(v3_req, principal=principal)
        return bounded(
            _enrich_search_items_media(
                _to_plain(res),
                default_provider=provider,
                default_external_source_id=external_source_id,
            )
        )
    except McpToolExecutionError:
        raise
    except ValidationError as exc:
        safe_locs = [".".join(str(part) for part in err.get("loc", ())) for err in exc.errors()[:5]]
        raise McpToolExecutionError(
            "invalid_arguments",
            "Invalid search parameters: " + (", ".join(safe_locs) or "validation_failed"),
        ) from exc
    except HTTPException as exc:
        if isinstance(exc.detail, dict):
            code = str(exc.detail.get("code") or f"http_{exc.status_code}")
            msg = str(exc.detail.get("message") or "Search request failed.")
        else:
            code = f"http_{exc.status_code}"
            msg = str(exc.detail or "Search request failed.")
        raise McpToolExecutionError(code, msg) from exc


def _resolve_asset_in_tenant(
    session,
    *,
    tenant: str,
    arguments: dict[str, Any],
) -> AssetModel:
    asset_id = str(arguments.get("asset_id") or "").strip()
    content_hash = str(arguments.get("content_hash") or "").strip().lower()
    ext_source_id = str(arguments.get("external_source_id") or "").strip()
    ext_asset_id = str(arguments.get("external_asset_id") or "").strip()

    if asset_id:
        asset = session.scalar(
            select(AssetModel).where(AssetModel.tenant_id == tenant, AssetModel.id == asset_id)
        )
    elif content_hash:
        asset = session.scalar(
            select(AssetModel).where(
                AssetModel.tenant_id == tenant,
                AssetModel.content_hash == content_hash,
            )
        )
    elif ext_source_id and ext_asset_id:
        asset = session.scalar(
            select(AssetModel)
            .join(
                AssetSourceLinkModel,
                (AssetSourceLinkModel.tenant_id == AssetModel.tenant_id)
                & (AssetSourceLinkModel.asset_id == AssetModel.id),
            )
            .join(
                SourceAssetModel,
                (SourceAssetModel.tenant_id == AssetSourceLinkModel.tenant_id)
                & (SourceAssetModel.id == AssetSourceLinkModel.source_asset_id),
            )
            .where(
                AssetModel.tenant_id == tenant,
                SourceAssetModel.tenant_id == tenant,
                SourceAssetModel.external_source_id == ext_source_id,
                SourceAssetModel.external_asset_id == ext_asset_id,
                SourceAssetModel.deleted_at.is_(None),
            )
        )
    else:
        raise McpToolExecutionError(
            "invalid_arguments",
            "Provide 'asset_id', 'content_hash', or both 'external_source_id' and 'external_asset_id'.",
        )

    if asset is None:
        raise McpToolExecutionError("asset_not_found", "Asset not found.")
    return asset


def _tool_get_asset(arguments: dict[str, Any], principal: CurrentPrincipal) -> dict[str, Any]:
    _require_tool_permission(principal, "assets.read")
    tenant = principal.active_tenant_id
    include_history = bool(arguments.get("include_analysis_history", False))
    include_jobs = bool(arguments.get("include_pipeline_and_jobs", True))
    include_cost = bool(
        {"ai_operations.read", "ai_budget.read"}.intersection(principal.effective_permissions)
    )

    with SessionLocal() as session:
        asset = _resolve_asset_in_tenant(session, tenant=tenant, arguments=arguments)
        source_rows = session.execute(
            select(SourceAssetModel, ExternalSourceModel)
            .join(
                AssetSourceLinkModel,
                (AssetSourceLinkModel.tenant_id == SourceAssetModel.tenant_id)
                & (AssetSourceLinkModel.source_asset_id == SourceAssetModel.id),
            )
            .join(
                ExternalSourceModel,
                (ExternalSourceModel.tenant_id == SourceAssetModel.tenant_id)
                & (ExternalSourceModel.id == SourceAssetModel.external_source_id),
            )
            .where(
                AssetSourceLinkModel.tenant_id == tenant,
                AssetSourceLinkModel.asset_id == asset.id,
                SourceAssetModel.tenant_id == tenant,
                ExternalSourceModel.tenant_id == tenant,
            )
            .order_by(SourceAssetModel.created_at.asc())
        ).all()

        scope_service = ViewerFolderScopeService(session)
        visible_rows: list[tuple[SourceAssetModel, ExternalSourceModel]] = []
        for src_asset, ext_source in source_rows:
            access = scope_service.access(
                tenant_id=tenant,
                membership_id=principal.membership_id,
                roles=principal.effective_roles,
                external_source_id=ext_source.id,
            )
            if not access.restricted or scope_service.allows_external_asset(
                tenant_id=tenant,
                access=access,
                external_asset_id=src_asset.external_asset_id,
            ):
                visible_rows.append((src_asset, ext_source))

        if (source_rows and not visible_rows) or (is_pure_viewer(principal) and not visible_rows):
            raise McpToolExecutionError(
                "viewer_folder_scope_denied",
                "Asset is outside the permitted viewer folder scope.",
            )

        meta_service = AssetMetadataService(session)
        tag_ids: set[str] = set()
        rating: int | None = None
        sources_payload: list[dict[str, Any]] = []
        for src_asset, ext_source in visible_rows:
            prov = source_provider(ext_source.source_type)
            meta_items = meta_service.list(
                tenant,
                prov,
                [src_asset.external_asset_id],
                processing_tenant_id=tenant,
                external_source_id=ext_source.id,
            )
            if meta_items:
                tag_ids.update(meta_items[0].tag_ids)
                if rating is None and meta_items[0].rating is not None:
                    rating = meta_items[0].rating
            src_urls = _explorer_media_urls(
                provider=prov,
                external_source_id=src_asset.external_source_id,
                external_asset_id=src_asset.external_asset_id,
                filename=src_asset.filename,
                mime_type=src_asset.mime_type or asset.mime_type,
                deleted=src_asset.deleted_at is not None,
            )
            sources_payload.append(
                {
                    "source_asset_id": src_asset.id,
                    "external_source_id": src_asset.external_source_id,
                    "external_asset_id": src_asset.external_asset_id,
                    "source_type": ext_source.source_type,
                    "source_provider": prov,
                    "display_name": ext_source.display_name,
                    "filename": src_asset.filename,
                    "mime_type": src_asset.mime_type or asset.mime_type,
                    "size_bytes": src_asset.size_bytes,
                    "preview_url": source_preview_url(src_asset, ext_source, asset.mime_type)
                    or src_urls["preview_url"],
                    "image_url": src_urls["image_url"],
                    "media_url": src_urls["media_url"],
                    "web_url": resolve_source_web_url(
                        provider=prov,
                        external_asset_id=src_asset.external_asset_id,
                        source_metadata=src_asset.source_metadata,
                    ),
                    "deleted": src_asset.deleted_at is not None,
                    "created_at": iso(src_asset.source_created_at),
                    "modified_at": iso(src_asset.source_modified_at),
                }
            )

        analysis_limit = 20 if include_history else 1
        analyses = list(
            session.scalars(
                select(AssetAiAnalysisModel)
                .where(
                    AssetAiAnalysisModel.tenant_id == tenant,
                    AssetAiAnalysisModel.asset_id == asset.id,
                )
                .order_by(AssetAiAnalysisModel.created_at.desc(), AssetAiAnalysisModel.id.desc())
                .limit(analysis_limit)
            )
        )
        pipeline_rows = list(
            session.scalars(
                select(AssetPipelineModel)
                .where(
                    AssetPipelineModel.tenant_id == tenant,
                    AssetPipelineModel.asset_id == asset.id,
                )
                .order_by(AssetPipelineModel.updated_at.desc())
            )
        )
        lifecycle = (
            pipeline_rows[0].state
            if pipeline_rows
            else ("metadata_ready" if analyses and analyses[0].status == "completed" else "discovered")
        )

        storage_payload = [
            {
                "id": row.id,
                "provider": row.storage_provider,
                "status": row.status,
                "web_url": safe_url(row.web_url),
                "verified": row.status == "stored" and bool(row.remote_file_id),
                "stored_at": iso(row.stored_at),
            }
            for row in session.scalars(
                select(AssetStorageObjectModel)
                .where(
                    AssetStorageObjectModel.tenant_id == tenant,
                    AssetStorageObjectModel.asset_id == asset.id,
                )
                .order_by(AssetStorageObjectModel.updated_at.desc())
                .limit(10)
            )
        ]

        primary_src_view = next((s for s in sources_payload if not s.get("deleted")), None)
        payload: dict[str, Any] = {
            "asset": {
                "id": asset.id,
                "content_hash": asset.content_hash,
                "analysis_image_hash": asset.analysis_image_hash,
                "mime_type": asset.mime_type,
                "size_bytes": asset.size_bytes,
                "preview_url": primary_src_view.get("preview_url") if primary_src_view else None,
                "image_url": primary_src_view.get("image_url") if primary_src_view else None,
                "media_url": primary_src_view.get("media_url") if primary_src_view else None,
                "created_at": iso(asset.created_at),
                "updated_at": iso(asset.updated_at),
            },
            "tag_ids": sorted(tag_ids),
            "rating": rating,
            "lifecycle_status": lifecycle,
            "sources": sources_payload,
            "storage": storage_payload,
            "active_analysis": analysis_doc(analyses[0], include_cost) if analyses else None,
            "limits": {"max_json_nodes": MAX_JSON_NODES, "max_json_depth": MAX_JSON_DEPTH},
        }
        if include_history:
            payload["analysis_history"] = [analysis_doc(item, include_cost) for item in analyses]
        if include_jobs:
            aids, pids, sids = related_ids(session, tenant, asset.id)
            entity_ids = {asset.id, *aids, *pids, *sids}
            jobs = [
                {
                    "id": row.id,
                    "job_type": row.job_type,
                    "entity_type": row.entity_type,
                    "status": row.status,
                    "attempt_count": row.attempt_count,
                    "last_error_code": row.last_error_code,
                    "last_error_message": row.last_error_message,
                    "created_at": iso(row.created_at),
                    "completed_at": iso(row.completed_at),
                }
                for row in session.scalars(
                    select(ProcessingJobModel)
                    .where(
                        ProcessingJobModel.tenant_id == tenant,
                        ProcessingJobModel.entity_id.in_(entity_ids),
                    )
                    .order_by(ProcessingJobModel.created_at.desc())
                    .limit(25)
                )
            ]
            payload["pipelines"] = [
                {
                    "id": row.id,
                    "state": row.state,
                    "origin_type": row.origin_type,
                    "last_error_code": row.last_error_code,
                    "failure_retryable": row.failure_retryable,
                    "updated_at": iso(row.updated_at),
                }
                for row in pipeline_rows[:10]
            ]
            payload["jobs"] = jobs
        session.commit()
    return bounded(payload)


async def _tool_browse_explorer(
    arguments: dict[str, Any],
    principal: CurrentPrincipal,
) -> dict[str, Any]:
    _require_tool_permission(principal, "assets.read")
    tenant = principal.active_tenant_id
    ext_source_id = str(arguments.get("external_source_id") or "").strip()
    if not ext_source_id:
        raise McpToolExecutionError("invalid_arguments", "'external_source_id' is required.")

    source_mode = str(arguments.get("source_mode") or "indexed").strip().lower()
    if source_mode not in {"indexed", "live_provider"}:
        raise McpToolExecutionError("invalid_arguments", "source_mode must be 'indexed' or 'live_provider'.")
    limit = _clamp_int(arguments.get("limit"), default=50, minimum=1, maximum=100, field_name="limit")
    offset = _clamp_int(arguments.get("offset"), default=0, minimum=0, maximum=10000, field_name="offset")
    if arguments.get("cursor") and not arguments.get("offset"):
        try:
            offset = max(0, int(str(arguments["cursor"])))
        except ValueError as exc:
            raise McpToolExecutionError("invalid_arguments", "Invalid numeric cursor.") from exc
    include_note = bool(arguments.get("include_folder_note", True))

    with SessionLocal() as session:
        ext_source = session.scalar(
            select(ExternalSourceModel).where(
                ExternalSourceModel.tenant_id == tenant,
                ExternalSourceModel.id == ext_source_id,
            )
        )
        if ext_source is None:
            raise McpToolExecutionError("source_not_found", "External source was not found.")

        scope_service = ViewerFolderScopeService(session)
        access = scope_service.access(
            tenant_id=tenant,
            membership_id=principal.membership_id,
            roles=principal.effective_roles,
            external_source_id=ext_source.id,
        )
        source_meta = ext_source.source_metadata if isinstance(ext_source.source_metadata, dict) else {}
        source_root_id = str(source_meta.get("root_folder_id") or source_meta.get("folder_id") or "root")

        requested_folder = str(arguments.get("folder_id") or "").strip() or None
        if access.restricted:
            if not access.folder_ids:
                raise McpToolExecutionError(
                    "viewer_folder_scope_denied",
                    "No permitted folders are assigned for this viewer on the selected source.",
                )
            if requested_folder is not None:
                if not scope_service.allows_external_asset(
                    tenant_id=tenant,
                    access=access,
                    external_asset_id=requested_folder,
                ):
                    raise McpToolExecutionError(
                        "viewer_folder_scope_denied",
                        "Requested folder is outside the permitted viewer folder scope.",
                    )
                target_folder_id = requested_folder
            elif len(access.folder_ids) == 1:
                target_folder_id = next(iter(access.folder_ids))
            else:
                # Return the viewer's permitted root folders directly.
                root_rows = list(
                    session.scalars(
                        select(SourceAssetModel)
                        .where(
                            SourceAssetModel.tenant_id == tenant,
                            SourceAssetModel.external_source_id == ext_source.id,
                            SourceAssetModel.external_asset_id.in_(sorted(access.folder_ids)),
                            SourceAssetModel.deleted_at.is_(None),
                        )
                        .order_by(SourceAssetModel.filename.asc())
                    )
                )
                return {
                    "external_source_id": ext_source.id,
                    "folder_id": None,
                    "source_mode": "indexed",
                    "breadcrumb": [],
                    "folder_note": None,
                    "folders": [
                        {
                            "external_asset_id": r.external_asset_id,
                            "name": r.filename or r.external_asset_id,
                            "modified_at": iso(r.source_modified_at),
                        }
                        for r in root_rows
                    ],
                    "files": [],
                    "next_cursor": None,
                }
        else:
            target_folder_id = requested_folder or source_root_id

        provider_name = source_provider(ext_source.source_type)

        # Build breadcrumb from synchronized folder hierarchy.
        folder_rows = list(
            session.scalars(
                select(SourceAssetModel).where(
                    SourceAssetModel.tenant_id == tenant,
                    SourceAssetModel.external_source_id == ext_source.id,
                    SourceAssetModel.is_folder.is_(True),
                    SourceAssetModel.deleted_at.is_(None),
                )
            )
        )
        folder_map = {
            str(r.external_asset_id): {
                "name": r.filename or "Folder",
                "parent_id": r.parent_external_id,
            }
            for r in folder_rows
        }
        folder_map.setdefault(
            source_root_id,
            {"name": ext_source.display_name or "Root", "parent_id": None},
        )
        target_info = folder_map.get(target_folder_id)
        breadcrumb = resolve_breadcrumb(
            item_id=target_folder_id,
            parent_id=target_info["parent_id"] if target_info else None,
            folders=folder_map,
            source_root_id=source_root_id,
            permitted_root_ids=set(access.folder_ids) if access.restricted else None,
        )

        note_payload = None
        if include_note and target_folder_id:
            note = session.scalar(
                select(FolderNoteModel).where(
                    FolderNoteModel.tenant_id == tenant,
                    FolderNoteModel.external_source_id == ext_source.id,
                    FolderNoteModel.folder_external_id == target_folder_id,
                )
            )
            if note is not None:
                note_payload = {
                    "folder_external_id": note.folder_external_id,
                    "content_markdown": bounded(note.content_markdown),
                    "updated_at": iso(note.updated_at),
                }

        if source_mode == "live_provider":
            return await _browse_live_provider(
                session=session,
                tenant=tenant,
                ext_source=ext_source,
                provider_name=provider_name,
                target_folder_id=target_folder_id,
                limit=limit,
                cursor=str(arguments.get("cursor") or "") or None,
                breadcrumb=breadcrumb,
                note_payload=note_payload,
            )

        children = list(
            session.scalars(
                select(SourceAssetModel)
                .where(
                    SourceAssetModel.tenant_id == tenant,
                    SourceAssetModel.external_source_id == ext_source.id,
                    SourceAssetModel.parent_external_id == target_folder_id,
                    SourceAssetModel.deleted_at.is_(None),
                )
                .order_by(
                    SourceAssetModel.is_folder.desc(),
                    func.lower(func.coalesce(SourceAssetModel.filename, "")).asc(),
                    SourceAssetModel.id.asc(),
                )
                .offset(offset)
                .limit(limit + 1)
            )
        )
        has_more = len(children) > limit
        page = children[:limit]

        file_rows = [row for row in page if not row.is_folder]
        link_map: dict[str, str] = {}
        status_map: dict[str, str] = {}
        if file_rows:
            links = session.execute(
                select(AssetSourceLinkModel.source_asset_id, AssetSourceLinkModel.asset_id).where(
                    AssetSourceLinkModel.tenant_id == tenant,
                    AssetSourceLinkModel.source_asset_id.in_([r.id for r in file_rows]),
                )
            ).all()
            link_map = {str(sa_id): str(a_id) for sa_id, a_id in links}
            status_map = AssetProcessingStatusService(session).list(
                tenant,
                provider_name,
                [r.external_asset_id for r in file_rows],
                external_source_id=ext_source.id,
            )

        folders_out: list[dict[str, Any]] = []
        files_out: list[dict[str, Any]] = []
        for row in page:
            if row.is_folder:
                folders_out.append(
                    {
                        "source_asset_id": row.id,
                        "external_asset_id": row.external_asset_id,
                        "name": row.filename or "Folder",
                        "web_url": resolve_source_web_url(
                            provider=provider_name,
                            external_asset_id=row.external_asset_id,
                            source_metadata=row.source_metadata,
                        ),
                        "modified_at": iso(row.source_modified_at),
                    }
                )
            else:
                f_urls = _explorer_media_urls(
                    provider=provider_name,
                    external_source_id=ext_source.id,
                    external_asset_id=row.external_asset_id,
                    filename=row.filename,
                    mime_type=row.mime_type,
                )
                files_out.append(
                    {
                        "source_asset_id": row.id,
                        "external_asset_id": row.external_asset_id,
                        "asset_id": link_map.get(row.id),
                        "name": row.filename or "Untitled",
                        "mime_type": infer_media_type(row.filename, row.mime_type),
                        "size_bytes": row.size_bytes,
                        "processing_status": status_map.get(row.external_asset_id, "discovered"),
                        "preview_url": f_urls["preview_url"],
                        "image_url": f_urls["image_url"],
                        "media_url": f_urls["media_url"],
                        "web_url": resolve_source_web_url(
                            provider=provider_name,
                            external_asset_id=row.external_asset_id,
                            source_metadata=row.source_metadata,
                        ),
                        "modified_at": iso(row.source_modified_at),
                    }
                )

        session.commit()
        return {
            "external_source_id": ext_source.id,
            "folder_id": target_folder_id,
            "source_mode": "indexed",
            "breadcrumb": breadcrumb,
            "folder_note": note_payload,
            "folders": folders_out,
            "files": files_out,
            "has_more": has_more,
            "next_cursor": str(offset + limit) if has_more else None,
        }


async def _browse_live_provider(
    *,
    session,
    tenant: str,
    ext_source: ExternalSourceModel,
    provider_name: str,
    target_folder_id: str,
    limit: int,
    cursor: str | None,
    breadcrumb: list[dict[str, str]],
    note_payload: dict[str, Any] | None,
) -> dict[str, Any]:
    resolver = TenantSourceResolver(session)
    try:
        if provider_name == "google-drive":
            resolved = await resolver.google_drive(tenant_id=tenant, external_source_id=ext_source.id)
        elif provider_name == "onedrive":
            resolved = await resolver.onedrive(tenant_id=tenant, external_source_id=ext_source.id)
        else:
            raise McpToolExecutionError(
                "live_provider_unsupported",
                f"Live provider browsing is not supported for '{provider_name}'; use source_mode='indexed'.",
            )
        async with create_source_provider(provider_name, resolved.access_token) as client:
            listing = await client.list_children(target_folder_id, page_size=limit, page_token=cursor)
    except McpToolExecutionError:
        raise
    except HTTPException as exc:
        raise McpToolExecutionError("source_provider_unavailable", "Source provider token is unavailable.") from exc
    except Exception as exc:
        raise McpToolExecutionError("source_provider_error", "Unable to list folder from live provider.") from exc

    folders_out = []
    files_out = []
    for item in getattr(listing, "items", ()):
        if getattr(item, "kind", "") == "folder" or getattr(item, "is_folder", False):
            folders_out.append(
                {
                    "external_asset_id": item.id,
                    "name": item.name,
                    "web_url": getattr(item, "web_url", None),
                    "modified_at": iso(getattr(item, "modified_at", None)),
                }
            )
        else:
            live_urls = _explorer_media_urls(
                provider=provider_name,
                external_source_id=ext_source.id,
                external_asset_id=item.id,
                filename=item.name,
                mime_type=getattr(item, "mime_type", None),
            )
            files_out.append(
                {
                    "external_asset_id": item.id,
                    "name": item.name,
                    "mime_type": getattr(item, "mime_type", None),
                    "size_bytes": getattr(item, "size_bytes", None),
                    "preview_url": live_urls["preview_url"],
                    "image_url": live_urls["image_url"],
                    "media_url": live_urls["media_url"],
                    "web_url": getattr(item, "web_url", None),
                    "modified_at": iso(getattr(item, "modified_at", None)),
                }
            )
    return {
        "external_source_id": ext_source.id,
        "folder_id": target_folder_id,
        "source_mode": "live_provider",
        "breadcrumb": breadcrumb,
        "folder_note": note_payload,
        "folders": folders_out,
        "files": files_out,
        "has_more": bool(getattr(listing, "next_page_token", None)),
        "next_cursor": getattr(listing, "next_page_token", None),
    }


def _tool_list_tags(arguments: dict[str, Any], principal: CurrentPrincipal) -> dict[str, Any]:
    _require_tool_permission(principal, "assets.read")
    include_profiles = bool(arguments.get("include_metadata_profiles", True))
    tenant = principal.active_tenant_id

    with SessionLocal() as session:
        cached = tag_catalog_cache.get("system")
        if cached is not None:
            tags = [tag.model_copy(deep=True) for tag in cached]
        else:
            tags = TagService(session).list_tags()
            tag_catalog_cache.put("system", tuple(tag.model_copy(deep=True) for tag in tags))

        payload: dict[str, Any] = {
            "tags": [_to_plain(tag) for tag in tags],
        }
        if include_profiles:
            profiles = list(
                session.scalars(
                    select(MetadataProfileModel)
                    .where(
                        MetadataProfileModel.tenant_id == tenant,
                        MetadataProfileModel.active.is_(True),
                    )
                    .order_by(MetadataProfileModel.profile_name.asc(), MetadataProfileModel.profile_version.asc())
                )
            )
            payload["metadata_profiles"] = [
                {
                    "id": profile.id,
                    "profile_name": profile.profile_name,
                    "profile_version": profile.profile_version,
                    "facet_paths": list((profile.search_config_json or {}).get("facet_paths") or []),
                    "field_aliases": bounded((profile.search_config_json or {}).get("field_aliases") or {}),
                    "json_schema": bounded(profile.optional_json_schema),
                }
                for profile in profiles
            ]
        session.commit()
    return payload


def _tool_get_asset_metadata_batch(
    arguments: dict[str, Any],
    principal: CurrentPrincipal,
) -> dict[str, Any]:
    _require_tool_permission(principal, "assets.read")
    tenant = principal.active_tenant_id

    raw_asset_ids = [
        str(item).strip()
        for item in (arguments.get("asset_ids") or [])
        if str(item).strip()
    ]
    raw_external = list(arguments.get("external_items") or [])
    total_requested = len(raw_asset_ids) + len(raw_external)
    if total_requested == 0:
        raise McpToolExecutionError(
            "invalid_arguments",
            "Provide at least one entry in 'asset_ids' or 'external_items'.",
        )
    if total_requested > 50:
        raise McpToolExecutionError(
            "invalid_arguments",
            "Batch size cannot exceed 50 items per call.",
        )

    with SessionLocal() as session:
        resolved_ids: list[str] = list(dict.fromkeys(raw_asset_ids))
        for entry in raw_external:
            if not isinstance(entry, dict):
                continue
            ext_src = str(entry.get("external_source_id") or "").strip()
            ext_item = str(entry.get("external_asset_id") or "").strip()
            if not ext_src or not ext_item:
                continue
            found_id = session.scalar(
                select(AssetSourceLinkModel.asset_id)
                .join(
                    SourceAssetModel,
                    (SourceAssetModel.tenant_id == AssetSourceLinkModel.tenant_id)
                    & (SourceAssetModel.id == AssetSourceLinkModel.source_asset_id),
                )
                .where(
                    AssetSourceLinkModel.tenant_id == tenant,
                    SourceAssetModel.tenant_id == tenant,
                    SourceAssetModel.external_source_id == ext_src,
                    SourceAssetModel.external_asset_id == ext_item,
                    SourceAssetModel.deleted_at.is_(None),
                )
            )
            if found_id and str(found_id) not in resolved_ids:
                resolved_ids.append(str(found_id))

        if not resolved_ids:
            return {"items": [], "count": 0}

        assets = {
            row.id: row
            for row in session.scalars(
                select(AssetModel).where(
                    AssetModel.tenant_id == tenant,
                    AssetModel.id.in_(resolved_ids),
                )
            )
        }
        if not assets:
            return {"items": [], "count": 0}

        link_rows = session.execute(
            select(AssetSourceLinkModel.asset_id, SourceAssetModel, ExternalSourceModel)
            .join(
                SourceAssetModel,
                (SourceAssetModel.tenant_id == AssetSourceLinkModel.tenant_id)
                & (SourceAssetModel.id == AssetSourceLinkModel.source_asset_id),
            )
            .join(
                ExternalSourceModel,
                (ExternalSourceModel.tenant_id == SourceAssetModel.tenant_id)
                & (ExternalSourceModel.id == SourceAssetModel.external_source_id),
            )
            .where(
                AssetSourceLinkModel.tenant_id == tenant,
                AssetSourceLinkModel.asset_id.in_(list(assets)),
                SourceAssetModel.tenant_id == tenant,
                ExternalSourceModel.tenant_id == tenant,
                SourceAssetModel.deleted_at.is_(None),
            )
            .order_by(SourceAssetModel.created_at.asc())
        ).all()

        scope_service = ViewerFolderScopeService(session)
        viewer_restricted = is_pure_viewer(principal)
        visible_sources_by_asset: dict[str, list[tuple[SourceAssetModel, ExternalSourceModel]]] = {}
        for aid, src_asset, ext_source in link_rows:
            access = scope_service.access(
                tenant_id=tenant,
                membership_id=principal.membership_id,
                roles=principal.effective_roles,
                external_source_id=ext_source.id,
            )
            if not access.restricted or scope_service.allows_external_asset(
                tenant_id=tenant,
                access=access,
                external_asset_id=src_asset.external_asset_id,
            ):
                visible_sources_by_asset.setdefault(str(aid), []).append((src_asset, ext_source))

        authorized_ids = [
            aid
            for aid in resolved_ids
            if aid in assets and (not viewer_restricted or bool(visible_sources_by_asset.get(aid)))
        ]
        if not authorized_ids:
            return {"items": [], "count": 0}

        latest_analysis: dict[str, AssetAiAnalysisModel] = {}
        for row in session.scalars(
            select(AssetAiAnalysisModel)
            .where(
                AssetAiAnalysisModel.tenant_id == tenant,
                AssetAiAnalysisModel.asset_id.in_(authorized_ids),
            )
            .order_by(AssetAiAnalysisModel.created_at.desc(), AssetAiAnalysisModel.id.desc())
        ):
            latest_analysis.setdefault(row.asset_id, row)

        latest_pipeline: dict[str, AssetPipelineModel] = {}
        for row in session.scalars(
            select(AssetPipelineModel)
            .where(
                AssetPipelineModel.tenant_id == tenant,
                AssetPipelineModel.asset_id.in_(authorized_ids),
            )
            .order_by(AssetPipelineModel.updated_at.desc())
        ):
            latest_pipeline.setdefault(row.asset_id, row)

        meta_service = AssetMetadataService(session)
        items_out: list[dict[str, Any]] = []
        for aid in authorized_ids:
            asset = assets[aid]
            src_pairs = visible_sources_by_asset.get(aid, [])
            primary_src = src_pairs[0][0] if src_pairs else None
            primary_ext = src_pairs[0][1] if src_pairs else None

            tag_ids: set[str] = set()
            rating: int | None = None
            for src_asset, ext_source in src_pairs:
                prov = source_provider(ext_source.source_type)
                meta_list = meta_service.list(
                    tenant,
                    prov,
                    [src_asset.external_asset_id],
                    processing_tenant_id=tenant,
                    external_source_id=ext_source.id,
                )
                if meta_list:
                    tag_ids.update(meta_list[0].tag_ids)
                    if rating is None and meta_list[0].rating is not None:
                        rating = meta_list[0].rating

            analysis = latest_analysis.get(aid)
            pipeline = latest_pipeline.get(aid)
            meta_json = (analysis.metadata_json or {}) if (analysis and isinstance(analysis.metadata_json, dict)) else {}
            lifecycle = (
                pipeline.state
                if pipeline is not None
                else ("metadata_ready" if analysis and analysis.status == "completed" else "discovered")
            )
            batch_urls = (
                _explorer_media_urls(
                    provider=source_provider(primary_ext.source_type),
                    external_source_id=primary_ext.id,
                    external_asset_id=primary_src.external_asset_id,
                    filename=primary_src.filename,
                    mime_type=primary_src.mime_type or asset.mime_type,
                    deleted=primary_src.deleted_at is not None,
                )
                if primary_src is not None and primary_ext is not None
                else {"preview_url": None, "image_url": None, "media_url": None}
            )
            items_out.append(
                {
                    "asset_id": aid,
                    "external_source_id": primary_ext.id if primary_ext else None,
                    "external_asset_id": primary_src.external_asset_id if primary_src else None,
                    "filename": primary_src.filename if primary_src else None,
                    "mime_type": (primary_src.mime_type if primary_src else None) or asset.mime_type,
                    "preview_url": batch_urls["preview_url"],
                    "image_url": batch_urls["image_url"],
                    "media_url": batch_urls["media_url"],
                    "tag_ids": sorted(tag_ids),
                    "rating": rating,
                    "lifecycle_status": lifecycle,
                    "has_active_analysis": bool(analysis and analysis.status == "completed"),
                    "design_type": meta_json.get("design_type"),
                    "color_metadata": bounded(meta_json.get("color_metadata") or meta_json.get("colors")),
                    "ai_summary": bounded(meta_json.get("summary") or meta_json.get("description")),
                }
            )
        session.commit()
    return {"items": items_out, "count": len(items_out)}
