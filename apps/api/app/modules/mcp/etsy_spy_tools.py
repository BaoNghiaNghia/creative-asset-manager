from __future__ import annotations

from datetime import date, datetime
import os
import re
from typing import Any

from fastapi import HTTPException, Response
from sqlalchemy import desc, func, or_, select

from app.modules.amazon_spy import router as amazon_router
from app.modules.amazon_spy.model import (
    AmazonSpyAgent,
    AmazonSpyBatch,
    AmazonSpyBlacklist,
    AmazonSpyLater,
    AmazonSpyListing,
    AmazonSpyPicked,
    AmazonSpySession,
    AmazonSpyTrademark,
)
from app.modules.amazon_spy.service import freshness as amazon_freshness
from app.modules.asset_details.router import bounded
from app.modules.authorization.principal import CurrentPrincipal
from app.modules.etsy_spy import internal_review
from app.modules.etsy_spy import router as etsy_router
from app.modules.etsy_spy.design_artifacts import project_design_assets
from app.modules.etsy_spy.extraction import latest_extraction_job
from app.modules.etsy_spy.garment_bundles import (
    VALID_GARMENTS,
    VALID_GARMENTS_SET,
    picked_garments,
    project_picked_garment_bundles,
)
from app.modules.etsy_spy.groups import CATEGORY_GROUPS, GROUP_LABELS, OTHER_GROUP_KEY
from app.modules.etsy_spy.listing_images import _read_galleries, listing_badges
from app.modules.etsy_spy.model import (
    EtsySpyAgent,
    EtsySpyBatch,
    EtsySpyBlacklist,
    EtsySpyColorFeedback,
    EtsySpyLaterMatch,
    EtsySpyLaterSeed,
    EtsySpyListing,
    EtsySpyListingIdeaLifecycle,
    EtsySpyListingImageDeletion,
    EtsySpyParentKeyword,
    EtsySpyPicked,
    EtsySpyReviewReceipt,
    EtsySpySession,
    EtsySpySmsStatus,
    EtsySpyTrademark,
    EtsySpyWinKeyword,
)
from app.modules.etsy_spy.service import IMAGE_AGENT_NAME_PREFIX
from app.modules.etsy_spy.unified_marketplace import (
    UnifiedAmazonRowAdapter,
    _amazon_tables_present,
    combined_blacklist_phrases,
    normalize_marketplace,
    resolve_amazon_identity,
    serialize_amazon_unified_item,
)
from app.modules.image_orchestrator import slot_rerun
from app.modules.muse_bridge.model import CamMuseCommand, CamMuseJob
from app.modules.muse_bridge.ui import video_ugc_view, video_ugc_views
from app.modules.processing.model import ProcessingJobModel

_FORBIDDEN_KEYS = frozenset(
    {
        "token_hash",
        "secret_hash",
        "scout_token_hash",
        "scout_token",
        "agent_token",
        "api_key",
        "lease_token",
        "lease_hash",
        "access_token",
        "refresh_token",
        "client_secret",
        "bearer_token",
        "fleet_ticket",
        "drive_file_id",
        "drive_thumbnail_id",
        "drive_folder_id",
        "drive_thumbnail_folder_id",
        "drive_manifest_id",
    }
)

ETSY_SPY_DATASETS = (
    "overview",
    "listings",
    "observed_days",
    "keywords",
    "parent_keywords",
    "win_keywords",
    "blacklist",
    "later_seeds",
    "sessions",
    "trademarks",
    "ip_memory",
    "sms_ideas",
    "media_audit",
    "garment_options",
    "garment_colors",
    "image_reruns",
    "agents_and_muse",
    "tiktok_trending_music",
    "logs",
)


def _collect_gallery_urls(node: Any, out: list[str] | None = None) -> list[str]:
    acc = out if out is not None else []
    if isinstance(node, dict):
        url = node.get("originalUrl") or node.get("previewUrl")
        if isinstance(url, str) and url and url not in acc:
            acc.append(url)
        for val in node.values():
            if isinstance(val, (dict, list)):
                _collect_gallery_urls(val, acc)
    elif isinstance(node, list):
        for item in node:
            _collect_gallery_urls(item, acc)
    return acc


def sanitize_mcp_payload(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<binary:{len(value)}_bytes>"
    if isinstance(value, dict):
        return {
            str(k): sanitize_mcp_payload(v)
            for k, v in value.items()
            if str(k).strip().lower() not in _FORBIDDEN_KEYS
        }
    if isinstance(value, (list, tuple, set, frozenset)):
        return [sanitize_mcp_payload(item) for item in value]
    return value


def require_etsy_spy_access(principal: CurrentPrincipal) -> None:
    from app.modules.mcp.tools import McpToolExecutionError, _require_tool_permission

    _require_tool_permission(principal, "etsy_spy.read")
    if (
        not principal.platform_admin
        and principal.navigation_modules is not None
        and "etsy-spy" not in principal.navigation_modules
    ):
        raise McpToolExecutionError(
            "navigation_access_required",
            "MCP credential owner is not assigned the 'etsy-spy' workspace module.",
            required_permission="etsy_spy.read",
        )


def etsy_spy_tool_definitions(read_only_annotations: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "name": "cam_etsy_spy_query",
            "description": (
                "Read-only query across all Tiktok Spy (unified Etsy & Amazon) datasets for the active CAM tenant: "
                "dashboard overview & Scout progress, Eligible, Picked, and Later listings (Etsy numeric IDs & 10-char Amazon ASINs) "
                "with multi-garment sequential bundles (C1717, G180, G185, G500), designs, TikTok SEO drafts, Video UGC, and SMS lifecycle, "
                "observed VN day buckets & occasion groups, keyword tree, parent & win keywords, blacklist phrases, "
                "later seeds, Scout sessions, USPTO trademark checks & cached lookup, SMS listing ideas, "
                "media integrity audit, garment options & SMS garment color palettes, single-slot image reruns, "
                "Etsy & Amazon Scout/Image agents & Muse queue status, US Commercial Trending Music, and redacted system logs."
            ),
            "annotations": read_only_annotations,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "dataset": {
                        "type": "string",
                        "enum": list(ETSY_SPY_DATASETS),
                        "default": "overview",
                        "description": "Which Tiktok Spy (Etsy & Amazon) dataset or dashboard projection to read.",
                    },
                    "marketplace": {
                        "type": "string",
                        "enum": ["all", "etsy", "amazon"],
                        "default": "all",
                        "description": "Marketplace scope ('all' unified Etsy+Amazon, 'etsy', or 'amazon').",
                    },
                    "pick_state": {
                        "type": "string",
                        "enum": ["eligible", "picked", "later"],
                        "default": "eligible",
                        "description": "Listing queue state for dataset='listings' or 'observed_days'.",
                    },
                    "listing_key": {
                        "type": "string",
                        "maxLength": 24,
                        "description": "Optional Etsy Listing ID or 10-char Amazon ASIN filter (e.g. for dataset='image_reruns').",
                    },
                    "garment_code": {
                        "type": "string",
                        "enum": list(VALID_GARMENTS),
                        "description": "Optional garment SKU ('C1717', 'G180', 'G185', 'G500') for dataset='garment_colors'.",
                    },
                    "query": {
                        "type": "string",
                        "maxLength": 200,
                        "description": "Search text (title, keyword, phrase, Etsy listing_key, or 10-char Amazon ASIN).",
                    },
                    "observed_day": {
                        "type": "string",
                        "description": "YYYY-MM-DD (06:00 Asia/Ho_Chi_Minh bucket) or 'all'.",
                    },
                    "day_count": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 28,
                        "default": 14,
                        "description": "Number of VN days for dataset='observed_days'.",
                    },
                    "group": {
                        "type": "string",
                        "maxLength": 64,
                        "description": "Occasion group key filter for listings or Amazon keywords (e.g. christmas, halloween, other).",
                    },
                    "source": {
                        "type": "string",
                        "maxLength": 80,
                        "description": "For listings: 'search' or 'shop'. For logs: log source filter.",
                    },
                    "badge": {
                        "type": "string",
                        "maxLength": 70,
                        "description": "Badge or fulfillment filter for dataset='listings' (e.g. 'bestseller', 'popular now', 'MERCH_ON_DEMAND').",
                    },
                    "tm": {
                        "type": "string",
                        "enum": ["", "LIVE", "hide_live", "DEAD", "no_match", "pending", "unverified", "review", "attention", "common_word"],
                        "description": "Trademark status filter for dataset='listings' ('hide_live' hides confirmed red LIVE conflicts).",
                    },
                    "session_id": {
                        "type": "string",
                        "maxLength": 150,
                        "description": "Scout source_session_id filter for listings, keywords, sessions, or logs.",
                    },
                    "status": {
                        "type": "string",
                        "maxLength": 50,
                        "description": "Status filter for keywords, sessions, trademarks, sms_ideas, image_reruns, or agents_and_muse.",
                    },
                    "kind": {
                        "type": "string",
                        "maxLength": 30,
                        "description": "Trademark check kind ('product', 'keyword', 'term') for dataset='trademarks'.",
                    },
                    "image_gallery": {
                        "type": "boolean",
                        "default": False,
                        "description": "When true with pick_state='picked', filter to Picked listings with saved ImageGen outputs.",
                    },
                    "listing_ideas": {
                        "type": "string",
                        "enum": ["", "all", "unlisted", "listed", "discarded"],
                        "description": "SMS Listing Ideas lifecycle filter when pick_state='picked'.",
                    },
                    "trademark_queries": {
                        "type": "array",
                        "items": {"type": "string", "minLength": 1, "maxLength": 160},
                        "maxItems": 30,
                        "description": "Optional 1..30 phrases to run a cached trademark lookup when dataset='trademarks'.",
                    },
                    "trademark_mode": {
                        "type": "string",
                        "enum": ["exactMatch", "partialMatch"],
                        "default": "partialMatch",
                        "description": "Match mode when trademark_queries is supplied.",
                    },
                    "level": {
                        "type": "string",
                        "maxLength": 25,
                        "description": "Log level filter ('error', 'warn', 'info') for dataset='logs'.",
                    },
                    "phase": {
                        "type": "string",
                        "maxLength": 100,
                        "description": "Scout phase filter for dataset='logs' or 'sessions'.",
                    },
                    "keyword": {
                        "type": "string",
                        "maxLength": 160,
                        "description": "Keyword filter for dataset='logs'.",
                    },
                    "sort": {
                        "type": "string",
                        "maxLength": 40,
                        "description": "Sort field (e.g. observedAt, bought24h, views24h, inCarts, demandScore, updatedAt, design, listingImage, videoUgc, tiktokListing, listingIdeas).",
                    },
                    "dir": {
                        "type": "string",
                        "enum": ["asc", "desc"],
                        "default": "desc",
                    },
                    "cursor": {
                        "type": "string",
                        "maxLength": 64,
                        "description": "Keyset cursor ('after' listing_key) for dataset='media_audit'.",
                    },
                    "page": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 10000,
                        "default": 1,
                    },
                    "page_size": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 100,
                        "default": 25,
                    },
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "cam_etsy_spy_get_listing",
            "description": (
                "Fetch the complete 360-degree Tiktok Spy (Etsy & Amazon) dossier for a single numeric Etsy listing_key "
                "or 10-character Amazon ASIN in the active CAM tenant: Search & Shop observations & metrics, trademark "
                "matches, Picked & Later queue state, multi-garment sequential bundle progress (C1717, G180, G185, G500), "
                "design extraction & Design Inventory V3 artifacts, internal review previews, color feedback tallies, "
                "10-slot Listing Image packs & garment color observations, slot rerun queue state, TikTok Shop SEO draft "
                "& YTrends evidence, Muse Video UGC renders, and SMS sync & Listing Idea preflight."
            ),
            "annotations": read_only_annotations,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "listing_key": {
                        "type": "string",
                        "description": "Numeric Etsy Listing ID (e.g. '1234567890') or 10-character Amazon ASIN (e.g. 'B09ABCDEF1').",
                    },
                    "include_preflight": {
                        "type": "boolean",
                        "default": True,
                        "description": "Include full SMS Listing Idea preflight, media integrity, and mockup pack plan when Picked.",
                    },
                    "garment_code": {
                        "type": "string",
                        "enum": list(VALID_GARMENTS),
                        "description": "Optional target garment SKU ('C1717', 'G180', 'G185', 'G500') to scope TikTok draft, preflight, and image forensics.",
                    },
                    "include_image_forensics": {
                        "type": "boolean",
                        "default": False,
                        "description": "When true on a Picked listing, inspects raw Google Drive PNG EXIF/XMP/C2PA caBX chunks vs sanitized PTS/Canva exports in read-only mode.",
                    },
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
                "required": ["listing_key"],
                "additionalProperties": False,
            },
        },
    ]


def _parse_observed_day(raw: Any) -> date | None:
    from app.modules.mcp.tools import McpToolExecutionError

    if raw is None:
        return None
    val = str(raw).strip()
    if not val or val.lower() == "all":
        return None
    try:
        return date.fromisoformat(val)
    except ValueError as exc:
        raise McpToolExecutionError(
            "invalid_arguments",
            "'observed_day' must be YYYY-MM-DD or 'all'.",
        ) from exc


def _translate_http_exc(exc: HTTPException):
    from app.modules.mcp.tools import McpToolExecutionError

    if isinstance(exc.detail, dict):
        code = str(exc.detail.get("code") or f"http_{exc.status_code}")
        msg = str(exc.detail.get("message") or exc.detail.get("code") or "Tiktok Spy operation failed.")
    else:
        code = f"http_{exc.status_code}"
        msg = str(exc.detail or "Tiktok Spy operation failed.")
    return McpToolExecutionError(code, msg)


def _normalize_listing_key_input(raw: Any, *, min_digits: int = 4) -> str:
    from app.modules.mcp.tools import McpToolExecutionError

    val = str(raw or "").strip()
    if re.fullmatch(rf"[0-9]{{{min_digits},20}}", val):
        return val
    if re.fullmatch(r"[A-Za-z0-9]{10}", val):
        return val.upper()
    raise McpToolExecutionError(
        "invalid_arguments",
        f"'listing_key' must be a numeric Etsy Listing ID ({min_digits}..20 digits) or 10-character Amazon ASIN.",
    )


def execute_etsy_spy_query(arguments: dict[str, Any], principal: CurrentPrincipal) -> dict[str, Any]:
    from app.modules.mcp import tools as mcp_tools
    from app.modules.mcp.tools import McpToolExecutionError, _clamp_int

    require_etsy_spy_access(principal)
    dataset = str(arguments.get("dataset") or "overview").strip()
    if dataset not in ETSY_SPY_DATASETS:
        raise McpToolExecutionError(
            "invalid_arguments",
            f"Unsupported Tiktok Spy dataset '{dataset}'.",
        )

    try:
        marketplace = normalize_marketplace(arguments.get("marketplace"))
    except HTTPException as exc:
        raise McpToolExecutionError("invalid_arguments", "marketplace must be 'all', 'etsy', or 'amazon'.") from exc

    page = _clamp_int(arguments.get("page"), default=1, minimum=1, maximum=10000, field_name="page")
    page_size = _clamp_int(
        arguments.get("page_size"), default=25, minimum=1, maximum=100, field_name="page_size"
    )
    query = str(arguments.get("query") or "").strip()
    pick_state = str(arguments.get("pick_state") or "eligible").strip().lower()
    if pick_state not in {"eligible", "picked", "later"}:
        raise McpToolExecutionError("invalid_arguments", "'pick_state' must be eligible, picked, or later.")
    sort_dir = str(arguments.get("dir") or "desc").strip().lower()
    if sort_dir not in {"asc", "desc"}:
        raise McpToolExecutionError("invalid_arguments", "'dir' must be 'asc' or 'desc'.")
    sort = str(arguments.get("sort") or "").strip()
    session_id = str(arguments.get("session_id") or "").strip() or None
    status = str(arguments.get("status") or "").strip()
    tenant = principal.active_tenant_id

    try:
        with mcp_tools.SessionLocal() as session:
            has_amz = _amazon_tables_present(session)

            if dataset == "overview":
                sum_data = etsy_router.summary(marketplace=marketplace, principal=principal, db=session)
                prog_data = etsy_router.scout_progress(principal=principal, db=session)
                tt_data = etsy_router.tiktok_skill_overview(principal=principal, db=session)
                garment_opts = etsy_router.list_garment_options(principal=principal)
                blacklist_count = int(
                    session.scalar(
                        select(func.count()).select_from(EtsySpyBlacklist).where(
                            EtsySpyBlacklist.tenant_id == tenant
                        )
                    )
                    or 0
                )
                combined_bl_count = len(combined_blacklist_phrases(session, tenant))
                win_count = int(
                    session.scalar(
                        select(func.count()).select_from(EtsySpyWinKeyword).where(
                            EtsySpyWinKeyword.tenant_id == tenant
                        )
                    )
                    or 0
                )
                parent_count = int(
                    session.scalar(
                        select(func.count()).select_from(EtsySpyParentKeyword).where(
                            EtsySpyParentKeyword.tenant_id == tenant
                        )
                    )
                    or 0
                )
                image_agent_count = int(
                    session.scalar(
                        select(func.count()).select_from(EtsySpyAgent).where(
                            EtsySpyAgent.tenant_id == tenant,
                            EtsySpyAgent.name.startswith(IMAGE_AGENT_NAME_PREFIX),
                        )
                    )
                    or 0
                )
                amz_agent_count = (
                    int(
                        session.scalar(
                            select(func.count()).select_from(AmazonSpyAgent).where(
                                AmazonSpyAgent.tenant_id == tenant
                            )
                        )
                        or 0
                    )
                    if has_amz
                    else 0
                )
                muse_counts = {
                    st: int(cnt)
                    for st, cnt in session.execute(
                        select(CamMuseJob.status, func.count())
                        .where(CamMuseJob.tenant_id == tenant)
                        .group_by(CamMuseJob.status)
                    ).all()
                }
                groups_catalog = [
                    {"key": code, "label": label} for code, label, _ in CATEGORY_GROUPS
                ] + [{"key": OTHER_GROUP_KEY, "label": GROUP_LABELS[OTHER_GROUP_KEY]}]
                out = {
                    "dataset": "overview",
                    "marketplace": marketplace,
                    "tenant_id": tenant,
                    "summary": sum_data,
                    "scout_progress": prog_data,
                    "tiktok_listings": tt_data,
                    "garment_options": garment_opts,
                    "muse_video_jobs_by_status": muse_counts,
                    "configuration_counts": {
                        "blacklist_phrases": blacklist_count,
                        "combined_blacklist_phrases": combined_bl_count,
                        "win_keywords": win_count,
                        "configured_parent_keywords": parent_count,
                        "paired_image_agents": image_agent_count,
                        "paired_amazon_scout_agents": amz_agent_count,
                    },
                    "occasion_groups": groups_catalog,
                }
                return bounded(sanitize_mcp_payload(out))

            if dataset == "listings":
                obs_day = _parse_observed_day(arguments.get("observed_day"))
                source = str(arguments.get("source") or "").strip()
                badge = str(arguments.get("badge") or "").strip()
                tm = str(arguments.get("tm") or "").strip()
                group = str(arguments.get("group") or "").strip()
                image_gallery = bool(arguments.get("image_gallery", False))
                listing_ideas = str(arguments.get("listing_ideas") or "").strip()
                res = etsy_router.listings(
                    page=page,
                    page_size=page_size,
                    q=query,
                    session_id=session_id,
                    source=source,
                    badge=badge,
                    tm=tm,
                    sort=sort or "observedAt",
                    dir=sort_dir,
                    pick_state=pick_state,
                    observed_day=obs_day,
                    group_key=group,
                    image_gallery=image_gallery,
                    listing_ideas=listing_ideas,
                    marketplace=marketplace,
                    principal=principal,
                    db=session,
                )
                if pick_state == "picked" and isinstance(res.get("items"), list) and res["items"]:
                    p_keys = [
                        str(it.get("listingKey") or it.get("listing_key") or "")
                        for it in res["items"]
                        if isinstance(it, dict) and (it.get("listingKey") or it.get("listing_key"))
                    ]
                    if p_keys:
                        gal_by_key = {
                            str(g.get("listingKey") or ""): _collect_gallery_urls(g)
                            for g in _read_galleries(session, tenant, p_keys)
                            if isinstance(g, dict)
                        }
                        for it in res["items"]:
                            if isinstance(it, dict):
                                lk = str(it.get("listingKey") or it.get("listing_key") or "")
                                it["listing_image_urls"] = gal_by_key.get(lk, [])
                return bounded(
                    sanitize_mcp_payload(
                        {"dataset": "listings", "marketplace": marketplace, "pick_state": pick_state, **res}
                    )
                )

            if dataset == "observed_days":
                day_count = _clamp_int(
                    arguments.get("day_count"), default=14, minimum=1, maximum=28, field_name="day_count"
                )
                obs_day = _parse_observed_day(arguments.get("observed_day"))
                listing_ideas = str(arguments.get("listing_ideas") or "").strip()
                days_res = etsy_router.listing_observed_days(
                    pick_state=pick_state,
                    day_count=day_count,
                    marketplace=marketplace,
                    principal=principal,
                    db=session,
                )
                groups_res = etsy_router.listing_observed_day_groups(
                    day=obs_day if obs_day is not None else "all",
                    pick_state=pick_state,
                    listing_ideas=listing_ideas,
                    marketplace=marketplace,
                    principal=principal,
                    db=session,
                )
                return bounded(
                    sanitize_mcp_payload(
                        {
                            "dataset": "observed_days",
                            "marketplace": marketplace,
                            "days": days_res,
                            "occasion_groups": groups_res,
                        }
                    )
                )

            if dataset == "keywords":
                group = str(arguments.get("group") or "all").strip() or "all"
                if marketplace == "amazon":
                    amz_kw = (
                        amazon_router.list_keywords(
                            q=query[:160],
                            occasion=group[:64],
                            page=min(page, 500),
                            page_size=max(10, min(page_size, 100)),
                            principal=principal,
                            db=session,
                        )
                        if has_amz
                        else {"items": [], "total": 0, "page": page, "page_size": page_size}
                    )
                    return bounded(
                        sanitize_mcp_payload({"dataset": "keywords", "marketplace": "amazon", **amz_kw})
                    )
                res = etsy_router.keywords(
                    page=page,
                    page_size=page_size,
                    q=query,
                    session_id=session_id,
                    status=status,
                    sort=sort or "updatedAt",
                    dir=sort_dir,
                    principal=principal,
                    db=session,
                )
                extra_amz: dict[str, Any] = {}
                if marketplace == "all" and has_amz:
                    extra_amz["amazon_keywords"] = amazon_router.list_keywords(
                        q=query[:160],
                        occasion=group[:64],
                        page=min(page, 500),
                        page_size=max(10, min(page_size, 100)),
                        principal=principal,
                        db=session,
                    )
                return bounded(
                    sanitize_mcp_payload(
                        {"dataset": "keywords", "marketplace": marketplace, **res, **extra_amz}
                    )
                )

            if dataset == "parent_keywords":
                res = etsy_router.list_parent_keywords(principal=principal, db=session)
                items = list(res.get("items") or [])
                if query:
                    needle = query.casefold()
                    items = [item for item in items if needle in str(item.get("keyword") or "").casefold()]
                total = len(items)
                start = (page - 1) * page_size
                return bounded(
                    sanitize_mcp_payload(
                        {
                            "dataset": "parent_keywords",
                            "revision": res.get("revision"),
                            "total": total,
                            "page": page,
                            "page_size": page_size,
                            "items": items[start : start + page_size],
                        }
                    )
                )

            if dataset == "win_keywords":
                res = etsy_router.list_win_keywords(principal=principal, db=session)
                kws = list(res.get("keywords") or [])
                if query:
                    needle = query.casefold()
                    kws = [kw for kw in kws if needle in kw.casefold()]
                total = len(kws)
                start = (page - 1) * page_size
                return bounded(
                    sanitize_mcp_payload(
                        {
                            "dataset": "win_keywords",
                            "total": total,
                            "page": page,
                            "page_size": page_size,
                            "keywords": kws[start : start + page_size],
                        }
                    )
                )

            if dataset == "blacklist":
                etsy_res = etsy_router.list_blacklist(principal=principal, db=session)
                etsy_phrases = list(etsy_res.get("phrases") or [])
                amz_phrases = (
                    list(
                        session.scalars(
                            select(AmazonSpyBlacklist.phrase)
                            .where(AmazonSpyBlacklist.tenant_id == tenant)
                            .order_by(AmazonSpyBlacklist.phrase.asc())
                        )
                    )
                    if has_amz
                    else []
                )
                if marketplace == "etsy":
                    phrases = etsy_phrases
                elif marketplace == "amazon":
                    phrases = amz_phrases
                else:
                    phrases = combined_blacklist_phrases(session, tenant)
                if query:
                    needle = query.casefold()
                    phrases = [p for p in phrases if needle in p.casefold()]
                    etsy_phrases = [p for p in etsy_phrases if needle in p.casefold()]
                    amz_phrases = [p for p in amz_phrases if needle in p.casefold()]
                return bounded(
                    sanitize_mcp_payload(
                        {
                            "dataset": "blacklist",
                            "marketplace": marketplace,
                            "revision": etsy_res.get("revision"),
                            "count": len(phrases),
                            "phrases": phrases,
                            "etsy_phrases": etsy_phrases,
                            "amazon_phrases": amz_phrases,
                        }
                    )
                )

            if dataset == "later_seeds":
                conds = [EtsySpyLaterSeed.tenant_id == tenant]
                if query:
                    conds.append(
                        or_(
                            EtsySpyLaterSeed.title.ilike(f"%{query[:160]}%"),
                            EtsySpyLaterSeed.listing_key == query[:150],
                        )
                    )
                total = int(
                    session.scalar(select(func.count()).select_from(EtsySpyLaterSeed).where(*conds)) or 0
                )
                rows = list(
                    session.scalars(
                        select(EtsySpyLaterSeed)
                        .where(*conds)
                        .order_by(desc(EtsySpyLaterSeed.created_at), EtsySpyLaterSeed.listing_key)
                        .offset((page - 1) * page_size)
                        .limit(page_size)
                    )
                )
                seed_keys = [r.listing_key for r in rows]
                match_counts: dict[str, int] = {}
                if seed_keys:
                    for sk, cnt in session.execute(
                        select(EtsySpyLaterMatch.seed_listing_key, func.count())
                        .where(
                            EtsySpyLaterMatch.tenant_id == tenant,
                            EtsySpyLaterMatch.state == "matched",
                            EtsySpyLaterMatch.seed_listing_key.in_(seed_keys),
                        )
                        .group_by(EtsySpyLaterMatch.seed_listing_key)
                    ):
                        if sk:
                            match_counts[str(sk)] = int(cnt)
                total_matched = int(
                    session.scalar(
                        select(func.count()).select_from(EtsySpyLaterMatch).where(
                            EtsySpyLaterMatch.tenant_id == tenant,
                            EtsySpyLaterMatch.state == "matched",
                        )
                    )
                    or 0
                )
                amz_later_count = (
                    int(
                        session.scalar(
                            select(func.count()).select_from(AmazonSpyLater).where(
                                AmazonSpyLater.tenant_id == tenant
                            )
                        )
                        or 0
                    )
                    if has_amz
                    else 0
                )
                return bounded(
                    sanitize_mcp_payload(
                        {
                            "dataset": "later_seeds",
                            "total": total,
                            "total_active_later_matches": total_matched,
                            "amazon_manual_later_count": amz_later_count,
                            "page": page,
                            "page_size": page_size,
                            "items": [
                                {
                                    "listing_key": r.listing_key,
                                    "title": r.title,
                                    "analysis": r.analysis_json,
                                    "matched_listings_count": match_counts.get(r.listing_key, 0),
                                    "created_at": r.created_at,
                                }
                                for r in rows
                            ],
                        }
                    )
                )

            if dataset == "sessions":
                phase = str(arguments.get("phase") or "").strip()
                amz_sessions_payload: dict[str, Any] | None = None
                if has_amz and marketplace in {"all", "amazon"}:
                    a_conds = [AmazonSpySession.tenant_id == tenant]
                    if query:
                        a_conds.append(AmazonSpySession.source_session_id.ilike(f"%{query[:150]}%"))
                    if status:
                        a_conds.append(AmazonSpySession.status == status[:50])
                    if session_id:
                        a_conds.append(AmazonSpySession.source_session_id == session_id[:150])
                    if phase:
                        a_conds.append(AmazonSpySession.phase == phase[:80])
                    a_total = int(
                        session.scalar(select(func.count()).select_from(AmazonSpySession).where(*a_conds)) or 0
                    )
                    a_rows = list(
                        session.scalars(
                            select(AmazonSpySession)
                            .where(*a_conds)
                            .order_by(desc(AmazonSpySession.updated_at), AmazonSpySession.source_session_id)
                            .offset((page - 1) * page_size)
                            .limit(page_size)
                        )
                    )
                    a_batch = session.execute(
                        select(
                            func.count(AmazonSpyBatch.batch_id),
                            func.coalesce(func.sum(AmazonSpyBatch.row_count), 0),
                            func.max(AmazonSpyBatch.received_at),
                        ).where(AmazonSpyBatch.tenant_id == tenant)
                    ).one()
                    amz_sessions_payload = {
                        "total": a_total,
                        "sync_batches": {
                            "total_batches": int(a_batch[0] or 0),
                            "total_synced_rows": int(a_batch[1] or 0),
                            "last_batch_received_at": a_batch[2],
                        },
                        "freshness": amazon_freshness(session, tenant),
                        "items": [
                            {
                                "marketplace": "amazon",
                                "session_id": r.source_session_id,
                                "agent_id": r.agent_id,
                                "mode": r.mode,
                                "status": r.status,
                                "phase": r.phase,
                                "delivery_zip": r.delivery_zip,
                                "revision": r.revision,
                                "started_at": r.started_at,
                                "updated_at": r.updated_at,
                            }
                            for r in a_rows
                        ],
                    }
                    if marketplace == "amazon":
                        return bounded(
                            sanitize_mcp_payload(
                                {
                                    "dataset": "sessions",
                                    "marketplace": "amazon",
                                    "page": page,
                                    "page_size": page_size,
                                    **amz_sessions_payload,
                                }
                            )
                        )

                conds = [EtsySpySession.tenant_id == tenant]
                if query:
                    conds.append(
                        or_(
                            EtsySpySession.keyword.ilike(f"%{query[:160]}%"),
                            EtsySpySession.source_session_id.ilike(f"%{query[:150]}%"),
                        )
                    )
                if status:
                    conds.append(EtsySpySession.status == status[:50])
                if session_id:
                    conds.append(EtsySpySession.source_session_id == session_id[:150])
                if phase:
                    conds.append(EtsySpySession.phase == phase[:80])
                total = int(
                    session.scalar(select(func.count()).select_from(EtsySpySession).where(*conds)) or 0
                )
                rows = list(
                    session.scalars(
                        select(EtsySpySession)
                        .where(*conds)
                        .order_by(desc(EtsySpySession.updated_at), EtsySpySession.source_session_id)
                        .offset((page - 1) * page_size)
                        .limit(page_size)
                    )
                )
                batch_stats = session.execute(
                    select(
                        func.count(EtsySpyBatch.id),
                        func.coalesce(func.sum(EtsySpyBatch.row_count), 0),
                        func.max(EtsySpyBatch.received_at),
                    ).where(EtsySpyBatch.tenant_id == tenant)
                ).one()
                return bounded(
                    sanitize_mcp_payload(
                        {
                            "dataset": "sessions",
                            "marketplace": marketplace,
                            "total": total,
                            "page": page,
                            "page_size": page_size,
                            "sync_batches": {
                                "total_batches": int(batch_stats[0] or 0),
                                "total_synced_rows": int(batch_stats[1] or 0),
                                "last_batch_received_at": batch_stats[2],
                            },
                            "freshness": etsy_router.freshness(session, tenant),
                            "items": [
                                {
                                    "marketplace": "etsy",
                                    "session_id": r.source_session_id,
                                    "agent_id": r.agent_id,
                                    "mode": r.mode,
                                    "status": r.status,
                                    "phase": r.phase,
                                    "keyword": r.keyword,
                                    "revision": r.revision,
                                    "started_at": r.started_at,
                                    "updated_at": r.updated_at,
                                }
                                for r in rows
                            ],
                            **({"amazon_sessions": amz_sessions_payload} if amz_sessions_payload is not None else {}),
                        }
                    )
                )

            if dataset == "trademarks":
                tm_queries = arguments.get("trademark_queries")
                if tm_queries is not None:
                    if not isinstance(tm_queries, list) or not (1 <= len(tm_queries) <= 30):
                        raise McpToolExecutionError(
                            "invalid_arguments",
                            "'trademark_queries' must be a list of 1..30 non-empty strings.",
                        )
                    tm_mode = str(arguments.get("trademark_mode") or "partialMatch").strip()
                    if tm_mode not in {"exactMatch", "partialMatch"}:
                        raise McpToolExecutionError(
                            "invalid_arguments",
                            "'trademark_mode' must be 'exactMatch' or 'partialMatch'.",
                        )
                    normalized = [
                        " ".join(re.findall(r"[a-z0-9]+", str(x).casefold())) for x in tm_queries
                    ]
                    if any(not term for term in normalized):
                        raise McpToolExecutionError(
                            "invalid_arguments",
                            "Each trademark query must contain at least one alphanumeric character.",
                        )
                    from app.modules.etsy_spy.phrase_screening_v2 import (
                        ADVISORY_NOTE,
                        SOURCE_V2,
                        lookup_trademark_queries,
                    )

                    seen: dict[str, Any] = {}
                    use_offline_index = (
                        session.get_bind().dialect.name == "postgresql"
                        or bool(os.getenv("CAM_ETSY_TM_INDEX_V2_PATH", "").strip())
                    )
                    if use_offline_index:
                        for match in lookup_trademark_queries([str(x) for x in tm_queries], mode=tm_mode):
                            name = " ".join(
                                re.findall(r"[a-z0-9]+", str(match.get("markText") or "").casefold())
                            )
                            key = f"{match.get('serialNumber') or ''}:{name}:{match.get('liveStatus') or ''}"
                            seen.setdefault(key, match)

                    tm_sources: list[Any] = []
                    if marketplace in {"all", "etsy"}:
                        tm_sources.extend(
                            session.scalars(
                                select(EtsySpyTrademark)
                                .where(
                                    EtsySpyTrademark.tenant_id == tenant,
                                    EtsySpyTrademark.matched_json.is_not(None),
                                )
                                .limit(10_000)
                            ).all()
                        )
                    if has_amz and marketplace in {"all", "amazon"}:
                        tm_sources.extend(
                            session.scalars(
                                select(AmazonSpyTrademark)
                                .where(
                                    AmazonSpyTrademark.tenant_id == tenant,
                                    AmazonSpyTrademark.matched_json.is_not(None),
                                )
                                .limit(10_000)
                            ).all()
                        )
                    for item in tm_sources:
                        for match in item.matched_json or []:
                            if not isinstance(match, dict):
                                continue
                            name = " ".join(
                                re.findall(r"[a-z0-9]+", str(match.get("markText") or "").casefold())
                            )
                            if not name:
                                continue
                            if any(
                                (name == q_norm if tm_mode == "exactMatch" else q_norm in name)
                                for q_norm in normalized
                            ):
                                key = str(
                                    match.get("serialNumber")
                                    or f"{name}:{match.get('liveStatus') or ''}"
                                )
                                seen[key] = match
                    return bounded(
                        sanitize_mcp_payload(
                            {
                                "dataset": "trademarks",
                                "marketplace": marketplace,
                                "lookup_mode": tm_mode,
                                "queries": tm_queries,
                                "total": len(seen),
                                "matched": list(seen.values())[:200],
                                "source": SOURCE_V2,
                                "advisory": ADVISORY_NOTE,
                            }
                        )
                    )
                kind = str(arguments.get("kind") or "").strip()
                if marketplace == "amazon":
                    if not has_amz:
                        return bounded(
                            sanitize_mcp_payload(
                                {
                                    "dataset": "trademarks",
                                    "marketplace": "amazon",
                                    "total": 0,
                                    "page": page,
                                    "page_size": page_size,
                                    "items": [],
                                }
                            )
                        )
                    a_tm_conds = [AmazonSpyTrademark.tenant_id == tenant]
                    if query:
                        a_tm_conds.append(
                            or_(
                                AmazonSpyTrademark.keyword.ilike(f"%{query[:160]}%"),
                                AmazonSpyTrademark.title.ilike(f"%{query[:160]}%"),
                            )
                        )
                    if status:
                        a_tm_conds.append(AmazonSpyTrademark.status == status[:32])
                    if kind:
                        a_tm_conds.append(AmazonSpyTrademark.kind == kind[:32])
                    a_tm_total = int(
                        session.scalar(
                            select(func.count()).select_from(AmazonSpyTrademark).where(*a_tm_conds)
                        )
                        or 0
                    )
                    a_tm_rows = list(
                        session.scalars(
                            select(AmazonSpyTrademark)
                            .where(*a_tm_conds)
                            .order_by(desc(AmazonSpyTrademark.checked_at))
                            .offset((page - 1) * page_size)
                            .limit(page_size)
                        )
                    )
                    return bounded(
                        sanitize_mcp_payload(
                            {
                                "dataset": "trademarks",
                                "marketplace": "amazon",
                                "total": a_tm_total,
                                "page": page,
                                "page_size": page_size,
                                "items": [
                                    {
                                        "marketplace": "amazon",
                                        "check_id": r.check_id,
                                        "kind": r.kind,
                                        "keyword": r.keyword,
                                        "title": r.title,
                                        "status": r.status,
                                        "risk": r.risk,
                                        "live_count": r.live_count,
                                        "dead_count": r.dead_count,
                                        "unknown_count": r.unknown_count,
                                        "matches": r.matched_json or [],
                                        "source": r.source,
                                        "checked_at": r.checked_at,
                                    }
                                    for r in a_tm_rows
                                ],
                            }
                        )
                    )
                res = etsy_router.trademarks(
                    page=page,
                    page_size=page_size,
                    q=query,
                    status=status,
                    kind=kind,
                    sort=sort or "checkedAt",
                    dir=sort_dir,
                    principal=principal,
                    db=session,
                )
                return bounded(sanitize_mcp_payload({"dataset": "trademarks", "marketplace": marketplace, **res}))

            if dataset == "ip_memory":
                mem = etsy_router.list_trademark_ip_memory(principal=principal, db=session)
                items = list(mem.get("items") or [])
                if query:
                    needle = query.casefold()
                    items = [
                        it
                        for it in items
                        if needle in str(it.get("phrase") or "").casefold()
                        or needle in str(it.get("owner") or "").casefold()
                        or needle in str(it.get("reason") or "").casefold()
                    ]
                total = len(items)
                start = (page - 1) * page_size
                return bounded(
                    sanitize_mcp_payload(
                        {
                            "dataset": "ip_memory",
                            "total": total,
                            "page": page,
                            "page_size": page_size,
                            "items": items[start : start + page_size],
                        }
                    )
                )

            if dataset == "sms_ideas":
                snapshot = etsy_router.sms_listing_idea_links(
                    response=Response(), principal=principal, db=session
                )
                conds = [EtsySpyListingIdeaLifecycle.tenant_id == tenant]
                if query:
                    conds.append(
                        or_(
                            EtsySpyListingIdeaLifecycle.listing_key.ilike(f"%{query[:150]}%"),
                            EtsySpyListingIdeaLifecycle.idea_code.ilike(f"%{query[:32]}%"),
                        )
                    )
                if status:
                    conds.append(EtsySpyListingIdeaLifecycle.status == status[:24])
                total = int(
                    session.scalar(
                        select(func.count()).select_from(EtsySpyListingIdeaLifecycle).where(*conds)
                    )
                    or 0
                )
                rows = list(
                    session.scalars(
                        select(EtsySpyListingIdeaLifecycle)
                        .where(*conds)
                        .order_by(
                            desc(EtsySpyListingIdeaLifecycle.observed_at),
                            EtsySpyListingIdeaLifecycle.listing_key,
                        )
                        .offset((page - 1) * page_size)
                        .limit(page_size)
                    )
                )
                sms_push_rows = list(
                    session.scalars(
                        select(EtsySpySmsStatus)
                        .where(EtsySpySmsStatus.tenant_id == tenant)
                        .order_by(desc(EtsySpySmsStatus.updated_at))
                        .limit(page_size)
                    )
                )
                return bounded(
                    sanitize_mcp_payload(
                        {
                            "dataset": "sms_ideas",
                            "total_lifecycle_rows": total,
                            "page": page,
                            "page_size": page_size,
                            "lifecycle_items": [
                                {
                                    "listing_key": r.listing_key,
                                    "idea_id": r.idea_id,
                                    "idea_code": r.idea_code,
                                    "status": r.status,
                                    "workflow": r.workflow,
                                    "evidence": r.evidence,
                                    "observed_at": r.observed_at,
                                }
                                for r in rows
                            ],
                            "recent_sms_push_receipts": [
                                {
                                    "listing_key": s.listing_key,
                                    "status": s.status,
                                    "sms_code": s.sms_code,
                                    "sms_id": s.sms_id,
                                    "sent_at": s.sent_at,
                                    "updated_at": s.updated_at,
                                }
                                for s in sms_push_rows
                            ],
                            "snapshot": snapshot,
                        }
                    )
                )

            if dataset == "media_audit":
                from app.modules.etsy_spy.sms_color_v3 import palette as sms_palette

                after_cursor = str(arguments.get("cursor") or "").strip() or None
                audit = etsy_router.listing_media_audit(
                    response=Response(),
                    after=after_cursor,
                    limit=min(page_size, 50),
                    principal=principal,
                    db=session,
                )
                palettes = {sku: sms_palette(sku) for sku in VALID_GARMENTS}
                return bounded(
                    sanitize_mcp_payload(
                        {
                            "dataset": "media_audit",
                            "audit": audit,
                            "garment_color_palettes": palettes,
                        }
                    )
                )

            if dataset == "garment_options":
                opts = etsy_router.list_garment_options(principal=principal)
                return bounded(sanitize_mcp_payload({"dataset": "garment_options", **opts}))

            if dataset == "garment_colors":
                from app.modules.etsy_spy.sms_color_v3 import palette as sms_palette

                raw_sku = str(arguments.get("garment_code") or "").strip().upper()
                if raw_sku:
                    if raw_sku not in VALID_GARMENTS_SET:
                        raise McpToolExecutionError(
                            "invalid_arguments",
                            f"'garment_code' must be one of {', '.join(VALID_GARMENTS)}.",
                        )
                    return bounded(
                        sanitize_mcp_payload(
                            {
                                "dataset": "garment_colors",
                                "garment_code": raw_sku,
                                "colors": sms_palette(raw_sku),
                                "source": "SMS",
                            }
                        )
                    )
                return bounded(
                    sanitize_mcp_payload(
                        {
                            "dataset": "garment_colors",
                            "palettes": {sku: sms_palette(sku) for sku in VALID_GARMENTS},
                            "source": "SMS",
                        }
                    )
                )

            if dataset == "image_reruns":
                q_stmt = slot_rerun.query(tenant)
                raw_lk = str(arguments.get("listing_key") or query or "").strip()
                if raw_lk:
                    amz_id = resolve_amazon_identity(session, tenant, raw_lk)
                    eff_lk = amz_id[1] if amz_id is not None else raw_lk
                    q_stmt = q_stmt.where(ProcessingJobModel.entity_id == eff_lk)
                if status:
                    q_stmt = q_stmt.where(ProcessingJobModel.status == status[:32])
                rerun_rows = list(
                    session.scalars(
                        q_stmt.order_by(ProcessingJobModel.created_at.desc(), ProcessingJobModel.id)
                        .offset((page - 1) * page_size)
                        .limit(page_size)
                    )
                )
                return bounded(
                    sanitize_mcp_payload(
                        {
                            "dataset": "image_reruns",
                            "protocol": slot_rerun.PROTOCOL,
                            "page": page,
                            "page_size": page_size,
                            "items": [slot_rerun.request_view(j) for j in rerun_rows],
                        }
                    )
                )

            if dataset == "agents_and_muse":
                agents = list(
                    session.scalars(
                        select(EtsySpyAgent)
                        .where(EtsySpyAgent.tenant_id == tenant)
                        .order_by(desc(EtsySpyAgent.created_at))
                    )
                )
                scout_agents = []
                image_agents = []
                for a in agents:
                    entry = {
                        "id": a.id,
                        "marketplace": "etsy",
                        "name": a.name,
                        "machine_label": a.machine_label,
                        "active": a.active,
                        "extension_version": a.extension_version,
                        "local_api_version": a.local_api_version,
                        "last_seen_at": a.last_seen_at,
                        "last_synced_at": a.last_synced_at,
                        "last_inventory_at": a.last_inventory_at,
                        "last_inventory_count": a.last_inventory_count,
                        "last_cursor": a.last_cursor,
                        "last_error": a.last_error,
                        "created_at": a.created_at,
                    }
                    if a.name.startswith(IMAGE_AGENT_NAME_PREFIX):
                        image_agents.append(entry)
                    else:
                        scout_agents.append(entry)

                amazon_scout_agents = []
                if has_amz:
                    for amz_a in session.scalars(
                        select(AmazonSpyAgent)
                        .where(AmazonSpyAgent.tenant_id == tenant)
                        .order_by(desc(AmazonSpyAgent.created_at))
                    ):
                        amazon_scout_agents.append(
                            {
                                "id": amz_a.id,
                                "marketplace": "amazon",
                                "name": amz_a.name,
                                "machine_label": amz_a.machine_label,
                                "active": amz_a.active,
                                "extension_version": amz_a.extension_version,
                                "local_api_version": amz_a.local_api_version,
                                "last_seen_at": amz_a.last_seen_at,
                                "last_synced_at": amz_a.last_synced_at,
                                "last_inventory_at": amz_a.last_inventory_at,
                                "last_inventory_count": amz_a.last_inventory_count,
                                "last_cursor": amz_a.last_cursor,
                                "last_error": amz_a.last_error,
                                "created_at": amz_a.created_at,
                            }
                        )

                muse_conds = [CamMuseJob.tenant_id == tenant]
                if status:
                    muse_conds.append(CamMuseJob.status == status[:24])
                if query:
                    muse_conds.append(
                        or_(
                            CamMuseJob.listing_key == query[:150],
                            CamMuseJob.title.ilike(f"%{query[:160]}%"),
                        )
                    )
                muse_total = int(
                    session.scalar(select(func.count()).select_from(CamMuseJob).where(*muse_conds)) or 0
                )
                muse_rows = list(
                    session.scalars(
                        select(CamMuseJob)
                        .where(*muse_conds)
                        .order_by(desc(CamMuseJob.updated_at), CamMuseJob.listing_key)
                        .offset((page - 1) * page_size)
                        .limit(page_size)
                    )
                )
                ugc_map = video_ugc_views(session, tenant, muse_rows) if muse_rows else {}
                muse_monitor_data = None
                try:
                    muse_monitor_data = etsy_router.read_muse_monitor(
                        response=Response(), principal=principal, db=session
                    )
                except HTTPException:
                    muse_monitor_data = None
                return bounded(
                    sanitize_mcp_payload(
                        {
                            "dataset": "agents_and_muse",
                            "scout_agents": scout_agents,
                            "amazon_scout_agents": amazon_scout_agents,
                            "image_agents": image_agents,
                            "muse_jobs": {
                                "total": muse_total,
                                "page": page,
                                "page_size": page_size,
                                "items": [
                                    {
                                        "listing_key": j.listing_key,
                                        "title": j.title,
                                        "keyword": j.keyword,
                                        "source_state": j.source_state,
                                        "job_status": j.status,
                                        "attempts": j.attempts,
                                        "artwork_sha256": j.artwork_sha256,
                                        "picked_at": j.picked_at,
                                        "submitted_at": j.submitted_at,
                                        "completed_at": j.completed_at,
                                        "updated_at": j.updated_at,
                                        "video_ugc": ugc_map.get(j.listing_key, video_ugc_view(j)),
                                    }
                                    for j in muse_rows
                                ],
                            },
                            "muse_monitor": muse_monitor_data,
                        }
                    )
                )

            if dataset == "tiktok_trending_music":
                from app.modules.etsy_spy import tiktok_music_mcp

                doc = tiktok_music_mcp.query_pool_status(
                    mood=query or None,
                    tenant_id=tenant,
                    limit=min(page_size, 50),
                )
                return bounded(sanitize_mcp_payload({"dataset": "tiktok_trending_music", **doc}))

            # dataset == "logs"
            level = str(arguments.get("level") or "").strip()
            source = str(arguments.get("source") or "").strip()
            phase = str(arguments.get("phase") or "").strip()
            keyword = str(arguments.get("keyword") or "").strip()
            logs_res = etsy_router.logs(
                page=page,
                page_size=page_size,
                q=query,
                level=level,
                source=source,
                phase=phase,
                session_id=session_id,
                keyword=keyword,
                sort=sort or "at",
                dir=sort_dir,
                principal=principal,
                db=session,
            )
            stats_res = etsy_router.log_stats(
                level=level,
                source=source,
                phase=phase,
                session_id=session_id,
                keyword=keyword,
                q=query,
                principal=principal,
                db=session,
            )
            return bounded(
                sanitize_mcp_payload(
                    {
                        "dataset": "logs",
                        "stats": stats_res,
                        **logs_res,
                    }
                )
            )
    except McpToolExecutionError:
        raise
    except HTTPException as exc:
        raise _translate_http_exc(exc) from exc


async def execute_etsy_spy_get_listing(arguments: dict[str, Any], principal: CurrentPrincipal) -> dict[str, Any]:
    from app.modules.mcp import tools as mcp_tools
    from app.modules.mcp.tools import McpToolExecutionError

    require_etsy_spy_access(principal)
    listing_key = _normalize_listing_key_input(arguments.get("listing_key"), min_digits=4)
    include_preflight = bool(arguments.get("include_preflight", True))
    include_image_forensics = bool(arguments.get("include_image_forensics", False))
    raw_garment = str(arguments.get("garment_code") or "").strip().upper()
    if raw_garment and raw_garment not in VALID_GARMENTS_SET:
        raise McpToolExecutionError(
            "invalid_arguments",
            f"'garment_code' must be one of {', '.join(VALID_GARMENTS)}.",
        )
    garment_arg = raw_garment or None
    tenant = principal.active_tenant_id

    try:
        with mcp_tools.SessionLocal() as session:
            amz_identity = resolve_amazon_identity(session, tenant, listing_key)
            is_amazon = amz_identity is not None
            amz_asin: str | None = None
            rep_asin: str | None = None
            amz_later: AmazonSpyLater | None = None
            amz_picked: AmazonSpyPicked | None = None

            if is_amazon:
                assert amz_identity is not None
                amz_asin, redesign_key = amz_identity
                amz_row = session.get(AmazonSpyListing, (tenant, amz_asin))
                amz_picked = session.get(AmazonSpyPicked, (tenant, amz_asin))
                amz_later = session.get(AmazonSpyLater, (tenant, amz_asin))
                effective_key = amz_picked.redesign_listing_key if amz_picked is not None else redesign_key
                picked = session.get(EtsySpyPicked, (tenant, effective_key))
                later_seed = None
                later_match = None
                auto_kw = None

                sms_status = session.get(EtsySpySmsStatus, (tenant, effective_key))
                sms_lifecycle_rows = list(
                    session.scalars(
                        select(EtsySpyListingIdeaLifecycle)
                        .where(
                            EtsySpyListingIdeaLifecycle.tenant_id == tenant,
                            EtsySpyListingIdeaLifecycle.listing_key == effective_key,
                        )
                        .order_by(desc(EtsySpyListingIdeaLifecycle.observed_at))
                    )
                )
                receipts = list(
                    session.scalars(
                        select(EtsySpyReviewReceipt)
                        .where(
                            EtsySpyReviewReceipt.tenant_id == tenant,
                            EtsySpyReviewReceipt.listing_key.in_({listing_key, amz_asin, effective_key}),
                        )
                        .order_by(desc(EtsySpyReviewReceipt.confirmed_at))
                        .limit(50)
                    )
                )

                if (
                    amz_row is None
                    and amz_picked is None
                    and amz_later is None
                    and picked is None
                    and sms_status is None
                    and not sms_lifecycle_rows
                    and not receipts
                ):
                    raise McpToolExecutionError(
                        "listing_not_found",
                        f"Amazon listing '{listing_key}' was not found in the active workspace.",
                    )

                is_picked = picked is not None or amz_picked is not None
                observations = []
                if amz_row is not None:
                    rep_asin = amz_row.representative_asin or amz_row.listing_key
                    amz_tm = (
                        session.scalar(
                            select(AmazonSpyTrademark)
                            .where(
                                AmazonSpyTrademark.tenant_id == tenant,
                                AmazonSpyTrademark.agent_id == amz_row.agent_id,
                                AmazonSpyTrademark.check_id == amz_row.tm_key,
                                AmazonSpyTrademark.kind == "product",
                            )
                            .limit(1)
                        )
                        if amz_row.tm_key
                        else None
                    )
                    adapter = UnifiedAmazonRowAdapter(
                        listing_key=effective_key,
                        raw_asin=amz_row.listing_key,
                        rep_asin=rep_asin,
                        row=amz_row,
                        later_row=amz_later,
                    )
                    obs_item = serialize_amazon_unified_item(adapter, amz_tm, picked=is_picked)
                    obs_item["isCurrent"] = bool(amz_row.is_current)
                    obs_item["occasions"] = etsy_router.listing_occasion_badges(
                        amz_row.title, amz_row.keyword, None
                    )
                    observations.append(obs_item)
                else:
                    rep_asin = amz_asin
            else:
                effective_key = listing_key
                tm_join = (
                    (EtsySpyTrademark.tenant_id == EtsySpyListing.tenant_id)
                    & (EtsySpyTrademark.agent_id == EtsySpyListing.agent_id)
                    & (EtsySpyTrademark.check_id == EtsySpyListing.tm_key)
                    & (EtsySpyTrademark.kind == "product")
                )
                obs_pairs = session.execute(
                    select(EtsySpyListing, EtsySpyTrademark)
                    .outerjoin(EtsySpyTrademark, tm_join)
                    .where(
                        EtsySpyListing.tenant_id == tenant,
                        EtsySpyListing.listing_key == effective_key,
                    )
                    .order_by(
                        EtsySpyListing.is_current.desc(),
                        desc(EtsySpyListing.observed_at),
                        desc(EtsySpyListing.updated_at),
                    )
                ).all()

                picked = session.get(EtsySpyPicked, (tenant, effective_key))
                later_seed = session.get(EtsySpyLaterSeed, (tenant, effective_key))
                later_match = session.get(EtsySpyLaterMatch, (tenant, effective_key))
                sms_status = session.get(EtsySpySmsStatus, (tenant, effective_key))
                sms_lifecycle_rows = list(
                    session.scalars(
                        select(EtsySpyListingIdeaLifecycle)
                        .where(
                            EtsySpyListingIdeaLifecycle.tenant_id == tenant,
                            EtsySpyListingIdeaLifecycle.listing_key == effective_key,
                        )
                        .order_by(desc(EtsySpyListingIdeaLifecycle.observed_at))
                    )
                )
                receipts = list(
                    session.scalars(
                        select(EtsySpyReviewReceipt)
                        .where(
                            EtsySpyReviewReceipt.tenant_id == tenant,
                            EtsySpyReviewReceipt.listing_key == effective_key,
                        )
                        .order_by(desc(EtsySpyReviewReceipt.confirmed_at))
                        .limit(50)
                    )
                )

                if (
                    not obs_pairs
                    and picked is None
                    and later_seed is None
                    and later_match is None
                    and sms_status is None
                    and not sms_lifecycle_rows
                    and not receipts
                ):
                    raise McpToolExecutionError(
                        "listing_not_found",
                        f"Listing '{listing_key}' was not found in the active workspace.",
                    )

                auto_labels = etsy_router._auto_later_labels_for_ids(session, tenant, {effective_key})
                auto_kw = auto_labels.get(effective_key)
                is_picked = picked is not None

                observations = []
                for row, tmcheck in obs_pairs:
                    item = etsy_router._listing_item(
                        row,
                        tmcheck,
                        picked=is_picked,
                        later_match=later_match if (later_match and later_match.state == "matched") else None,
                        later_manual=later_seed is not None,
                        auto_later_keyword=auto_kw,
                    )
                    item["isCurrent"] = bool(row.is_current)
                    item["occasions"] = etsy_router.listing_occasion_badges(
                        row.title, row.keyword, row.occasion_rank_v4
                    )
                    observations.append(item)

            extraction_view = None
            if len(effective_key) >= 5 and effective_key.isdigit():
                extraction_view = etsy_router.listing_extraction_status(
                    listing_key=effective_key, principal=principal, db=session
                )
            ext_job = latest_extraction_job(session, tenant, effective_key)
            designs = (
                project_design_assets(ext_job)
                if ext_job is not None and not ext_job.cancellation_requested
                else []
            )
            if observations:
                from app.modules.etsy_spy.design_tm_screening import (
                    batch_design_checks_by_listing,
                    batch_mockup_checks_by_listing,
                    merge_title_and_design_tm,
                )

                d_chk = batch_design_checks_by_listing(session, tenant, {effective_key}).get(effective_key)
                m_chk = batch_mockup_checks_by_listing(session, tenant, {effective_key}).get(effective_key)
                observations = [
                    merge_title_and_design_tm(
                        obs,
                        design_check=d_chk,
                        has_extracted_design=bool(designs),
                        mockup_check=m_chk,
                    )
                    for obs in observations
                ]
            internal_reviews = [
                {
                    **rev,
                    "thumbnail_url": (
                        f"/api/v1/etsy-spy/image-agents/internal-review/{rev['id']}/thumbnail"
                        if isinstance(rev, dict) and rev.get("id")
                        else None
                    ),
                    "original_url": (
                        f"/api/v1/etsy-spy/image-agents/internal-review/{rev['id']}/original"
                        if isinstance(rev, dict) and rev.get("id")
                        else None
                    ),
                }
                for rev in internal_review.summaries(
                    session, tenant, {effective_key}, designs={effective_key: designs}
                ).get(effective_key, [])
            ]

            feedback_rows = list(
                session.scalars(
                    select(EtsySpyColorFeedback)
                    .where(
                        EtsySpyColorFeedback.tenant_id == tenant,
                        EtsySpyColorFeedback.listing_key == effective_key,
                    )
                    .order_by(desc(EtsySpyColorFeedback.created_at))
                    .limit(200)
                )
            )
            color_feedback = [
                {
                    "event_id": fb.event_id,
                    "job_id": fb.job_id,
                    "asset_id": fb.asset_id,
                    "output_sha256": fb.output_sha256,
                    "color_id": fb.color_id,
                    "action": fb.action,
                    "scope": fb.scope,
                    "print_method": fb.print_method,
                    "created_at": fb.created_at,
                }
                for fb in feedback_rows
            ]

            deleted_slots = [
                {
                    "pack_id": d.pack_id,
                    "slot": d.slot,
                    "output_sha256": d.output_sha256,
                    "deleted_at": d.deleted_at,
                }
                for d in session.scalars(
                    select(EtsySpyListingImageDeletion)
                    .where(
                        EtsySpyListingImageDeletion.tenant_id == tenant,
                        EtsySpyListingImageDeletion.listing_key == effective_key,
                    )
                    .order_by(desc(EtsySpyListingImageDeletion.deleted_at))
                )
            ]

            muse_job = session.get(CamMuseJob, (tenant, effective_key))
            video_ugc = (
                video_ugc_views(session, tenant, [muse_job])[effective_key]
                if muse_job is not None
                else video_ugc_view(None)
            )
            muse_commands = [
                {
                    "command_id": cmd.command_id,
                    "action": cmd.action,
                    "phase": cmd.phase,
                    "status": cmd.status,
                    "attempts": cmd.attempts,
                    "artwork_sha256": cmd.artwork_sha256,
                    "details": cmd.details,
                    "submitted_at": cmd.submitted_at,
                    "finished_at": cmd.finished_at,
                    "created_at": cmd.created_at,
                }
                for cmd in session.scalars(
                    select(CamMuseCommand)
                    .where(
                        CamMuseCommand.tenant_id == tenant,
                        CamMuseCommand.listing_key == effective_key,
                    )
                    .order_by(desc(CamMuseCommand.created_at))
                    .limit(20)
                )
            ]

            gallery = None
            tiktok_detail = None
            preflight_view = None
            bundle_projection = None
            image_reruns: list[dict[str, Any]] = []
            if picked is not None:
                galleries = _read_galleries(session, tenant, [effective_key])
                gallery = (
                    galleries[0]
                    if galleries
                    else {"listingKey": effective_key, "total": 0, "groups": []}
                )
                if len(effective_key) >= 5 and effective_key.isdigit():
                    tiktok_detail = etsy_router.listing_tiktok_skill_detail(
                        listing_key=effective_key,
                        garment=garment_arg or "",
                        principal=principal,
                        db=session,
                    )
                if include_preflight:
                    preflight_view = etsy_router._listing_idea_preflight_view(
                        session, tenant, picked, garment_code=garment_arg
                    )
                bundle_projection = project_picked_garment_bundles(
                    session,
                    tenant,
                    {effective_key},
                    listing_image_badges=listing_badges(session, tenant, {effective_key}),
                    muse_jobs_by_key={effective_key: muse_job} if muse_job is not None else {},
                ).get(effective_key)
                image_reruns = [
                    slot_rerun.request_view(j)
                    for j in session.scalars(
                        slot_rerun.query(tenant)
                        .where(ProcessingJobModel.entity_id == effective_key)
                        .order_by(ProcessingJobModel.created_at.desc(), ProcessingJobModel.id)
                        .limit(50)
                    )
                ]

            forensics_payload = None
            if include_image_forensics:
                if picked is None:
                    forensics_payload = {
                        "available": False,
                        "reason": "Listing is not Picked.",
                    }
                else:
                    from app.modules.etsy_spy.listing_image_exif_sanitizer import (
                        inspect_pack_listing_images_metadata,
                    )

                    try:
                        forensics = await inspect_pack_listing_images_metadata(
                            session,
                            tenant_id=tenant,
                            listing_key=effective_key,
                            garment_code=garment_arg,
                            compact_slots=True,
                        )
                        forensics_payload = {"available": True, **forensics}
                    except HTTPException as f_exc:
                        if f_exc.status_code in (404, 409):
                            forensics_payload = {
                                "available": False,
                                "status_code": f_exc.status_code,
                                "reason": str(f_exc.detail),
                            }
                        else:
                            raise

            picked_at_val = (
                picked.picked_at
                if picked is not None
                else (amz_picked.picked_at if amz_picked is not None else None)
            )
            payload = {
                "tenant_id": tenant,
                "marketplace": "amazon" if is_amazon else "etsy",
                "listing_key": listing_key,
                "effective_listing_key": effective_key,
                **(
                    {
                        "amazon_asin": amz_asin,
                        "redesign_listing_key": effective_key,
                        "amazon_url": f"https://www.amazon.com/dp/{rep_asin or amz_asin}",
                    }
                    if is_amazon
                    else {"etsy_url": f"https://www.etsy.com/listing/{listing_key}"}
                ),
                **({"listing_images_forensics": forensics_payload} if include_image_forensics else {}),
                "primary_observation": observations[0] if observations else None,
                "observation_count": len(observations),
                "observations": observations,
                "queue_state": {
                    "is_picked": is_picked,
                    "picked_at": picked_at_val,
                    "target_garments": picked_garments(picked) if picked is not None else [],
                    "auto_later_keyword": auto_kw,
                    "amazon_later": (
                        {
                            "occasion_lane": amz_later.occasion_lane,
                            "reason": amz_later.reason,
                            "updated_at": amz_later.updated_at,
                        }
                        if amz_later is not None
                        else None
                    ),
                    "later_seed": (
                        {
                            "title": later_seed.title,
                            "analysis": later_seed.analysis_json,
                            "created_at": later_seed.created_at,
                        }
                        if later_seed
                        else None
                    ),
                    "later_match": (
                        {
                            "seed_listing_key": later_match.seed_listing_key,
                            "score": later_match.score,
                            "reason": later_match.reason,
                            "state": later_match.state,
                            "updated_at": later_match.updated_at,
                        }
                        if later_match
                        else None
                    ),
                    "review_receipts": [
                        {
                            "agent_id": r.agent_id,
                            "request_id": r.request_id,
                            "action": r.action,
                            "keyword": r.keyword,
                            "outcome": r.outcome,
                            "confirmed_at": r.confirmed_at,
                        }
                        for r in receipts
                    ],
                },
                "garment_bundles": bundle_projection,
                "extraction": extraction_view,
                "designs": designs,
                "internal_reviews": internal_reviews,
                "color_feedback": color_feedback,
                "listing_gallery": gallery,
                "deleted_image_slots": deleted_slots,
                "image_reruns": image_reruns,
                "tiktok_listing": tiktok_detail,
                "video_ugc": video_ugc,
                "muse_commands": muse_commands,
                "sms_status": (
                    {
                        "status": sms_status.status,
                        "sms_code": sms_status.sms_code,
                        "sms_id": sms_status.sms_id,
                        "sent_at": sms_status.sent_at,
                        "updated_at": sms_status.updated_at,
                    }
                    if sms_status
                    else None
                ),
                "sms_idea_lifecycle": [
                    {
                        "idea_id": row.idea_id,
                        "idea_code": row.idea_code,
                        "status": row.status,
                        "workflow": row.workflow,
                        "evidence": row.evidence,
                        "observed_at": row.observed_at,
                    }
                    for row in sms_lifecycle_rows
                ],
                "listing_idea_preflight": preflight_view,
            }
            return bounded(sanitize_mcp_payload(payload))
    except McpToolExecutionError:
        raise
    except HTTPException as exc:
        raise _translate_http_exc(exc) from exc


def tiktok_music_tool_definitions(read_only_annotations: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "name": "cam_tiktok_trending_music",
            "description": (
                "Inspect the 5-tier CAM Commercial Music pool (Apify MCP US TikTok Trending + zero-key Openverse CC0 & multi-CDN studio backups for US "
                "Outfit & Daily Life feeds with commercial-use clearance and original-voiceover exclusion), "
                "filter cached tracks by story_mood ('energetic', 'playful', 'warm', 'chill'), check 24h "
                "cache freshness, or preview the deterministic 8s background music track selected for a "
                "Tiktok Spy listing_key (Etsy ID or 10-char Amazon ASIN) in Jenca Studio 9:16 videos."
            ),
            "annotations": read_only_annotations,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "mood": {
                        "type": "string",
                        "maxLength": 32,
                        "default": "all",
                        "description": "Optional mood filter ('all', 'energetic', 'playful', 'warm', 'chill', or any CAM story_mood).",
                    },
                    "listing_key": {
                        "type": "string",
                        "maxLength": 24,
                        "description": "Optional numeric Etsy Listing ID or 10-char Amazon ASIN to preview deterministic track selection.",
                    },
                    "garment_code": {
                        "type": "string",
                        "enum": list(VALID_GARMENTS),
                        "default": "C1717",
                        "description": "Optional garment SKU for deterministic track selection preview.",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 50,
                        "default": 25,
                        "description": "Maximum number of cached tracks to return (1..50).",
                    },
                },
                "additionalProperties": False,
            },
        }
    ]


def execute_tiktok_trending_music_query(
    arguments: dict[str, Any],
    principal: CurrentPrincipal,
) -> dict[str, Any]:
    from app.modules.etsy_spy import tiktok_music_mcp
    from app.modules.mcp import tools as mcp_tools
    from app.modules.mcp.tools import McpToolExecutionError, _clamp_int

    require_etsy_spy_access(principal)
    limit = _clamp_int(arguments.get("limit"), default=25, minimum=1, maximum=50, field_name="limit")
    mood = str(arguments.get("mood") or "all").strip().lower()
    if len(mood) > 32 or not re.fullmatch(r"[a-z_]*", mood):
        raise McpToolExecutionError("invalid_arguments", "'mood' contains unsupported characters.")
    raw_lk = str(arguments.get("listing_key") or "").strip()
    listing_key = _normalize_listing_key_input(raw_lk, min_digits=4) if raw_lk else ""
    sku = str(arguments.get("garment_code") or "C1717").strip().upper()
    if sku not in VALID_GARMENTS_SET:
        raise McpToolExecutionError(
            "invalid_arguments",
            f"'garment_code' must be one of {', '.join(VALID_GARMENTS)}.",
        )

    tenant = principal.active_tenant_id
    artwork_sha = ""
    resolved_mood = mood
    effective_key = listing_key
    if listing_key:
        with mcp_tools.SessionLocal() as session:
            amz_id = resolve_amazon_identity(session, tenant, listing_key)
            if amz_id is not None:
                effective_key = amz_id[1]
            mjob = session.get(CamMuseJob, (tenant, effective_key))
            if mjob is not None:
                artwork_sha = str(mjob.artwork_sha256 or "")
                if resolved_mood in ("", "all"):
                    rec = mjob.output_receipts if isinstance(mjob.output_receipts, dict) else {}
                    j_entry = ((rec.get("jencaVideoV1") or {}).get("9:16") or {})
                    saved_mood = str((j_entry.get("direction") or {}).get("storyMood") or "").strip().lower()
                    if saved_mood:
                        resolved_mood = saved_mood

    doc = tiktok_music_mcp.query_pool_status(
        mood=None if mood in ("", "all") and not effective_key else resolved_mood,
        tenant_id=tenant,
        listing_key=effective_key,
        artwork_sha256=artwork_sha,
        garment_code=sku,
        limit=limit,
    )
    return bounded(sanitize_mcp_payload(doc))
