from __future__ import annotations

import json
import re
from typing import Any
import uuid

from fastapi import HTTPException, Response
from sqlalchemy import select

from app.modules.amazon_spy import router as amazon_router
from app.modules.amazon_spy.model import AmazonSpyBlacklist, AmazonSpyTrademark, utcnow as amazon_utcnow
from app.modules.asset_details.router import bounded
from app.modules.auth_persistence.model import AuthAuditEventModel
from app.modules.authorization.principal import CurrentPrincipal
from app.modules.etsy_spy import listing_images
from app.modules.etsy_spy import router as etsy_router
from app.modules.etsy_spy.garment_bundles import (
    VALID_GARMENTS,
    VALID_GARMENTS_SET,
    normalize_garment_code,
    normalize_garments,
)
from app.modules.etsy_spy.model import (
    EtsySpyListing,
    EtsySpyListingImage,
    EtsySpyParentKeyword,
    EtsySpyPicked,
)
from app.modules.etsy_spy.unified_marketplace import (
    _amazon_tables_present,
    combined_blacklist_phrases,
    resolve_amazon_identity,
)
from app.modules.image_orchestrator import slot_rerun
from app.modules.mcp.auth import McpAuthContext
from app.modules.mcp.etsy_spy_tools import _translate_http_exc, sanitize_mcp_payload
from app.modules.mcp.mutation_gate import McpMutationGateError, execute_mutation_gate_async
from app.modules.muse_bridge.model import CamMuseJob

ETSY_SPY_ACTION_ANNOTATIONS: dict[str, Any] = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": False,
    "openWorldHint": False,
}

ETSY_SPY_ACTIONS = (
    "pick_listing",
    "unpick_listing",
    "set_listing_later",
    "bulk_listing_decision",
    "update_listing_garments",
    "advance_garment_bundle",
    "add_blacklist",
    "remove_blacklist",
    "add_win_keywords",
    "remove_win_keyword",
    "upsert_parent_keyword",
    "remove_parent_keyword",
    "reextract_thumbnail",
    "retry_extraction",
    "backfill_extractions",
    "queue_tiktok_listing",
    "retry_tiktok_listing",
    "regenerate_tiktok_listing",
    "refresh_tiktok_ytrends",
    "backfill_tiktok_listings",
    "lookup_trademark",
    "check_design_trademark",
    "add_ip_memory",
    "remove_ip_memory",
    "set_listing_image_color",
    "delete_listing_image_slot",
    "rerun_listing_image_slot",
    "save_design_color_feedback",
    "regenerate_video_ugc",
    "update_listing_idea_preflight",
    "inspect_listing_images_metadata",
    "sanitize_listing_images_metadata",
    "backfill_clean_listing_images_metadata",
    "prepare_clean_sms_mockups",
    "record_sms_mockups_readback",
    "record_sms_sync_readback",
    "share_sms_video",
    "save_sms_ideas_snapshot",
    "sync_tiktok_trending_music",
    "pair_scout_agent",
    "rotate_scout_agent",
    "revoke_scout_agent",
)


class _JsonBodyRequest:
    def __init__(self, body: Any) -> None:
        self._body = body
        self._encoded = json.dumps(self._body, ensure_ascii=False).encode("utf-8")
        self.headers = {
            "content-type": "application/json",
            "content-length": str(len(self._encoded)),
        }

    async def json(self) -> Any:
        return self._body

    async def body(self) -> bytes:
        return self._encoded

    async def stream(self):
        yield self._encoded


def _require_etsy_spy_module(principal: CurrentPrincipal) -> None:
    from app.modules.mcp.tools import McpToolExecutionError

    if (
        not principal.platform_admin
        and principal.navigation_modules is not None
        and "etsy-spy" not in principal.navigation_modules
    ):
        raise McpToolExecutionError(
            "navigation_access_required",
            "MCP credential owner is not assigned the 'etsy-spy' workspace module.",
            required_permission="etsy_spy.manage",
        )


def _normalize_single_listing_key(raw_value: Any) -> str:
    from app.modules.mcp.tools import McpToolExecutionError

    val = str(raw_value or "").strip()
    if re.fullmatch(r"[0-9]{5,20}", val):
        return val
    if re.fullmatch(r"[A-Za-z0-9]{10}", val):
        return val.upper()
    raise McpToolExecutionError(
        "invalid_arguments",
        "'listing_key' must be a valid numeric Etsy Listing ID (5..20 digits) or 10-character Amazon ASIN.",
    )


def _req_listing_key(arguments: dict[str, Any]) -> str:
    return _normalize_single_listing_key(arguments.get("listing_key"))


def _resolve_downstream_key(session, tenant: str, raw_key: str) -> str:
    if re.fullmatch(r"[0-9]{5,20}", raw_key):
        if session.get(EtsySpyPicked, (tenant, raw_key)) is not None:
            return raw_key
        has_etsy = session.scalar(
            select(EtsySpyListing.listing_key)
            .where(EtsySpyListing.tenant_id == tenant, EtsySpyListing.listing_key == raw_key)
            .limit(1)
        )
        if has_etsy is not None:
            return raw_key
    amz_id = resolve_amazon_identity(session, tenant, raw_key)
    if amz_id is not None:
        return amz_id[1]
    if re.fullmatch(r"[0-9]{5,20}", raw_key):
        return raw_key
    from app.modules.mcp.tools import McpToolExecutionError

    raise McpToolExecutionError(
        "listing_not_found",
        f"Amazon listing '{raw_key}' was not found in the active workspace.",
    )


def _req_slot(arguments: dict[str, Any], *, max_slot: int = 10) -> int:
    from app.modules.mcp.tools import McpToolExecutionError

    raw_slot = arguments.get("slot")
    if isinstance(raw_slot, bool) or not isinstance(raw_slot, int) or not (1 <= raw_slot <= max_slot):
        raise McpToolExecutionError(
            "invalid_arguments",
            f"'slot' must be an integer between 1 and {max_slot}.",
        )
    return raw_slot


def etsy_spy_action_tool_definitions() -> list[dict[str, Any]]:
    return [
        {
            "name": "cam_etsy_spy_action",
            "description": (
                "Execute Tiktok Spy (unified Etsy & Amazon) workflow operations in the active CAM tenant: "
                "Pick, Unpick, and Later single or bulk listings (Etsy numeric IDs & 10-char Amazon ASINs, up to 200) "
                "with multi-garment sequential bundles (C1717, G180, G185, G500), update or append garments on Picked "
                "listings, advance held garment bundles, manage Blacklist phrases (Etsy & Amazon), Win Keywords, and "
                "Parent Keyword priorities, replace or re-extract listing thumbnails, retry or backfill Design extractions, "
                "queue, retry, regenerate, refresh YTrends, or backfill TikTok Shop SEO listing drafts, run cached USPTO "
                "trademark batch lookups, assign SMS garment colors, delete or rerun 10-slot Listing Images, record Design "
                "color feedback, regenerate Muse 9:16 Video UGC, update Listing Idea preflight drafts, inspect or strip "
                "EXIF & C2PA AI metadata (stamping PTS or Canva export metadata), prepare or reconcile SMS mockup & video "
                "shares and lifecycle snapshots, sync US commercial TikTok Trending Music, and pair, rotate, or revoke "
                "Etsy & Amazon Scout agents. Requires an MCP key with allow_mutations=true and etsy_spy.manage."
            ),
            "annotations": ETSY_SPY_ACTION_ANNOTATIONS,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": list(ETSY_SPY_ACTIONS),
                        "description": "Which Tiktok Spy (Etsy & Amazon) operation to execute.",
                    },
                    "marketplace": {
                        "type": "string",
                        "enum": ["all", "etsy", "amazon"],
                        "description": "Marketplace target ('all', 'etsy', or 'amazon') for blacklist, trademark lookup, or Scout agent actions.",
                    },
                    "listing_key": {
                        "type": "string",
                        "maxLength": 24,
                        "description": "Numeric Etsy Listing ID (5..20 digits) or 10-character Amazon ASIN.",
                    },
                    "listing_keys": {
                        "type": "array",
                        "items": {"type": "string", "maxLength": 24},
                        "maxItems": 200,
                        "description": "1–200 numeric Etsy Listing IDs and/or 10-character Amazon ASINs for bulk_listing_decision.",
                    },
                    "garments": {
                        "type": "array",
                        "items": {"type": "string", "enum": list(VALID_GARMENTS)},
                        "minItems": 1,
                        "maxItems": 4,
                        "description": "1–4 sequential garment SKUs ('C1717', 'G180', 'G185', 'G500') for pick_listing, bulk_listing_decision, or update_listing_garments.",
                    },
                    "garment_mode": {
                        "type": "string",
                        "enum": ["set", "append"],
                        "default": "set",
                        "description": "Update mode ('set' or 'append') for update_listing_garments.",
                    },
                    "garment_code": {
                        "type": "string",
                        "enum": list(VALID_GARMENTS),
                        "description": "Target garment SKU ('C1717', 'G180', 'G185', 'G500') for advance_garment_bundle, TikTok drafts, Video UGC, preflight, EXIF sanitize, or SMS mockups.",
                    },
                    "reason": {
                        "type": "string",
                        "maxLength": 240,
                        "description": "Optional reason note for advance_garment_bundle or add_ip_memory.",
                    },
                    "owner": {
                        "type": "string",
                        "maxLength": 140,
                        "description": "Optional IP owner / rights holder for add_ip_memory.",
                    },
                    "force": {
                        "type": "boolean",
                        "default": False,
                        "description": "Force fresh visual AI rescan for check_design_trademark.",
                    },
                    "later": {
                        "type": "boolean",
                        "default": True,
                        "description": "Target Later state (true to add/seed Later, false to remove/dismiss) for set_listing_later.",
                    },
                    "bulk_action": {
                        "type": "string",
                        "enum": ["pick", "later"],
                        "description": "Bulk queue decision ('pick' or 'later') for bulk_listing_decision.",
                    },
                    "phrase": {
                        "type": "string",
                        "maxLength": 150,
                        "description": "Single blacklist phrase for add_blacklist or remove_blacklist.",
                    },
                    "phrases": {
                        "type": "array",
                        "items": {"type": "string", "maxLength": 150},
                        "maxItems": 40,
                        "description": "1–40 phrases for add_blacklist.",
                    },
                    "keyword": {
                        "type": "string",
                        "maxLength": 220,
                        "description": "Keyword text for add_win_keywords, remove_win_keyword, upsert_parent_keyword, or remove_parent_keyword.",
                    },
                    "keywords": {
                        "type": "array",
                        "items": {"type": "string", "maxLength": 220},
                        "maxItems": 40,
                        "description": "1–40 keywords for add_win_keywords.",
                    },
                    "priority": {
                        "type": "integer",
                        "minimum": 0,
                        "maximum": 100,
                        "default": 50,
                        "description": "Parent keyword Scout scheduler priority (0..100, 0 = normal non-prioritized) for upsert_parent_keyword.",
                    },
                    "image_url": {
                        "type": "string",
                        "maxLength": 1000,
                        "description": "Direct HTTPS CDN image URL for reextract_thumbnail.",
                    },
                    "job_id": {
                        "type": "string",
                        "maxLength": 64,
                        "description": "Completed extraction ProcessingJob UUID for retry_extraction or save_design_color_feedback.",
                    },
                    "asset_id": {
                        "type": "string",
                        "maxLength": 40,
                        "description": "Extracted design asset slot ('fast', 'candidate', or 24-hex ID) for retry_extraction or save_design_color_feedback.",
                    },
                    "output_sha256": {
                        "type": "string",
                        "maxLength": 64,
                        "description": "64-hex SHA-256 of the design, image slot, or MP4 video.",
                    },
                    "slot": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 13,
                        "description": "Listing image slot index (1..10 or 1..13) for set_listing_image_color, delete_listing_image_slot, or rerun_listing_image_slot.",
                    },
                    "color_name": {
                        "type": "string",
                        "maxLength": 80,
                        "description": "SMS garment color name (e.g. 'Pepper', 'Black', 'White') for set_listing_image_color.",
                    },
                    "expected_color_revision": {
                        "type": "string",
                        "maxLength": 64,
                        "description": "Optional 64-hex CAS color revision for set_listing_image_color (auto-resolved from current slot when omitted).",
                    },
                    "color_id": {
                        "type": "string",
                        "maxLength": 64,
                        "description": "SMS C1717 color_id slug (e.g. 'pepper', 'black') for save_design_color_feedback.",
                    },
                    "color_action": {
                        "type": "string",
                        "enum": ["selected", "rejected"],
                        "description": "Design color decision ('selected' or 'rejected') for save_design_color_feedback.",
                    },
                    "print_method": {
                        "type": "string",
                        "enum": ["unknown", "dtg", "dtf", "screen"],
                        "default": "unknown",
                        "description": "Print method for save_design_color_feedback.",
                    },
                    "color_scope": {
                        "type": "string",
                        "enum": ["design", "product"],
                        "default": "design",
                        "description": "Feedback scope for save_design_color_feedback.",
                    },
                    "expected_video_sha256": {
                        "type": "object",
                        "additionalProperties": {"type": "string", "maxLength": 64},
                        "description": "Map of aspect ratio ('9:16', '16:9') to current 64-hex video SHA-256 for regenerate_video_ugc (auto-resolved for '9:16' if omitted).",
                    },
                    "video_aspect": {
                        "type": "string",
                        "enum": ["9:16", "16:9"],
                        "default": "9:16",
                        "description": "Video aspect ratio ('9:16' or '16:9') for regenerate_video_ugc or share_sms_video.",
                    },
                    "video_share_action": {
                        "type": "string",
                        "maxLength": 32,
                        "description": "SMS video share operation (e.g. 'share', 'revoke') for share_sms_video.",
                    },
                    "preflight_draft": {
                        "type": "object",
                        "description": "Listing Idea preflight draft payload for update_listing_idea_preflight.",
                    },
                    "readback": {
                        "type": "object",
                        "description": "SMS sync readback payload for record_sms_sync_readback.",
                    },
                    "sms_observations": {
                        "type": "object",
                        "description": "SMS listing idea lifecycle observations batch payload for save_sms_ideas_snapshot.",
                    },
                    "agent_name": {
                        "type": "string",
                        "maxLength": 100,
                        "description": "Display name for pair_scout_agent.",
                    },
                    "agent_id": {
                        "type": "string",
                        "maxLength": 64,
                        "description": "Scout agent UUID for rotate_scout_agent or revoke_scout_agent.",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 200,
                        "default": 1,
                        "description": "Max jobs (1..200) for backfill_extractions or backfill_tiktok_listings, or max packs (1..20) for backfill_clean_listing_images_metadata.",
                    },
                    "queue_only": {
                        "type": "boolean",
                        "default": False,
                        "description": "Enqueue metadata jobs up to limit for backfill_extractions.",
                    },
                    "backfill_dry_run": {
                        "type": "boolean",
                        "default": False,
                        "description": "Preview count without creating jobs inside backfill_extractions, backfill_tiktok_listings, or backfill_clean_listing_images_metadata.",
                    },
                    "queries": {
                        "type": "array",
                        "items": {"type": "string", "maxLength": 160},
                        "maxItems": 30,
                        "description": "1–30 trademark search terms for lookup_trademark.",
                    },
                    "mode": {
                        "type": "string",
                        "enum": ["exactMatch", "partialMatch"],
                        "default": "partialMatch",
                        "description": "Match mode for lookup_trademark.",
                    },
                    "pack_id": {
                        "type": "string",
                        "maxLength": 64,
                        "description": "Listing Image pack_id (sp-<40hex>) for slot color, delete, rerun, EXIF inspect/sanitize, or SMS mockup prepare.",
                    },
                    "metadata_profile": {
                        "type": "string",
                        "enum": [
                            "auto",
                            "photoshop",
                            "pts",
                            "photoshop_win",
                            "photoshop_win_26",
                            "photoshop_win_259",
                            "photoshop_mac",
                            "photoshop_mac_264",
                            "photoshop_mac_2512",
                            "canva",
                            "canvas",
                        ],
                        "default": "auto",
                        "description": "Export metadata software profile ('auto'=70% PTS and 30% Canva per listing, or explicit PTS/Canva).",
                    },
                    "force_reexport": {
                        "type": "boolean",
                        "default": False,
                        "description": "Force re-generating clean PTS/Canva PNGs onto Drive even when cached SHA matches.",
                    },
                    "expected_pack_sha256": {
                        "type": "string",
                        "maxLength": 64,
                        "description": "64-hex review_sha256 of the pack from listing_idea_preflight for prepare_clean_sms_mockups.",
                    },
                    "target_id": {
                        "type": "string",
                        "maxLength": 64,
                        "description": "SMS Listing Idea target UUID for prepare_clean_sms_mockups.",
                    },
                    "shop": {
                        "type": "string",
                        "maxLength": 80,
                        "default": "Tiktok_McGowanshopdesigns",
                        "description": "SMS target shop identifier for prepare_clean_sms_mockups.",
                    },
                    "snapshot": {
                        "type": "object",
                        "description": "Live SMS target snapshot ({files, gallery, colors, color_choices}) for prepare_clean_sms_mockups or record_sms_mockups_readback.",
                    },
                    "allow_low_resolution": {
                        "type": "boolean",
                        "default": True,
                        "description": "Allow <2000px native 10-slot packs during prepare_clean_sms_mockups.",
                    },
                    "operation_id": {
                        "type": "string",
                        "maxLength": 64,
                        "description": "Reserved operation_id from prepare_clean_sms_mockups for record_sms_mockups_readback.",
                    },
                    "outcome": {
                        "type": "string",
                        "enum": ["applied", "partially_applied", "not_applied"],
                        "description": "SMS update_listing_idea outcome for record_sms_mockups_readback.",
                    },
                    "countries": {
                        "type": "array",
                        "items": {"type": "string", "minLength": 2, "maxLength": 2},
                        "maxItems": 3,
                        "description": "1-3 two-letter ISO country codes (default ['US']) for sync_tiktok_trending_music.",
                    },
                    "force_refresh": {
                        "type": "boolean",
                        "default": False,
                        "description": "Bypass 24h TTL cache when true for sync_tiktok_trending_music.",
                    },
                    "max_tracks": {
                        "type": "integer",
                        "minimum": 5,
                        "maximum": 50,
                        "default": 30,
                        "description": "Max verified commercial tracks to cache (5..50) for sync_tiktok_trending_music.",
                    },
                    "idempotency_key": {
                        "type": "string",
                        "maxLength": 255,
                        "description": "Optional idempotency key (<= 255 chars) to safely replay without duplicating side effects.",
                    },
                    "dry_run": {
                        "type": "boolean",
                        "default": False,
                        "description": "When true, validates permissions and arguments and returns a non-mutating preview.",
                    },
                    "confirmed": {
                        "type": "boolean",
                        "default": True,
                        "description": "Set false to request a confirmation preview before mutating.",
                    },
                },
                "required": ["action"],
                "additionalProperties": False,
            },
        }
    ]


async def _run_etsy_spy_action(
    session,
    *,
    tenant: str,
    principal: CurrentPrincipal,
    action: str,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    from app.modules.mcp.tools import McpToolExecutionError

    if action == "pick_listing":
        lk = _req_listing_key(arguments)
        payload: dict[str, Any] = {"picked": True}
        if arguments.get("garments") is not None:
            payload["garments"] = normalize_garments(arguments.get("garments"), allow_none=False)
        raw = etsy_router._write_pick(session, tenant, lk, payload)
        return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", **raw}))

    if action == "unpick_listing":
        lk = _req_listing_key(arguments)
        raw = etsy_router._write_pick(session, tenant, lk, {"picked": False})
        return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", **raw}))

    if action == "set_listing_later":
        lk = _req_listing_key(arguments)
        later_val = arguments.get("later", True)
        if not isinstance(later_val, bool):
            raise McpToolExecutionError("invalid_arguments", "'later' must be a boolean.")
        raw = etsy_router._write_later(session, tenant, lk, {"later": later_val})
        return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", **raw}))

    if action == "bulk_listing_decision":
        bulk_act = str(arguments.get("bulk_action") or "").strip().lower()
        if bulk_act not in {"pick", "later"}:
            raise McpToolExecutionError(
                "invalid_arguments",
                "'bulk_action' must be 'pick' or 'later' for bulk_listing_decision.",
            )
        raw_ids = arguments.get("listing_keys")
        if not isinstance(raw_ids, list) or not 1 <= len(raw_ids) <= 200:
            raise McpToolExecutionError(
                "invalid_arguments",
                "'listing_keys' must contain 1–200 unique Etsy Listing IDs or 10-character Amazon ASINs.",
            )
        ids = [_normalize_single_listing_key(x) for x in raw_ids]
        if len(set(ids)) != len(ids):
            raise McpToolExecutionError(
                "invalid_arguments",
                "Duplicate listing ID or ASIN in 'listing_keys'.",
            )
        garments_arg = None
        if bulk_act == "pick" and arguments.get("garments") is not None:
            garments_arg = normalize_garments(arguments.get("garments"), allow_none=False)
        raw = etsy_router._write_bulk(session, tenant, bulk_act, ids, garments=garments_arg)
        return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", **raw}))

    if action == "update_listing_garments":
        lk = _req_listing_key(arguments)
        requested = normalize_garments(arguments.get("garments"), allow_none=False)
        g_mode = str(arguments.get("garment_mode") or "set").strip().lower()
        if g_mode not in {"set", "append"}:
            raise McpToolExecutionError("invalid_arguments", "'garment_mode' must be 'set' or 'append'.")
        raw = etsy_router._write_picked_garments(session, tenant, lk, requested, g_mode)
        return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", **raw}))

    if action == "advance_garment_bundle":
        lk = _req_listing_key(arguments)
        raw_sku = str(arguments.get("garment_code") or "").strip().upper()
        if not raw_sku or raw_sku not in VALID_GARMENTS_SET:
            raise McpToolExecutionError(
                "invalid_arguments",
                f"'garment_code' is required for advance_garment_bundle ({', '.join(VALID_GARMENTS)}).",
            )
        sku = normalize_garment_code(raw_sku, default="")
        reason = str(arguments.get("reason") or "mcp_operator_advance").strip()[:120] or "mcp_operator_advance"
        raw = etsy_router._write_bundle_advance(session, tenant, lk, sku, reason)
        return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", **raw}))

    if action == "add_blacklist":
        phrases = list(arguments.get("phrases") or [])
        if not phrases and arguments.get("phrase"):
            phrases = [str(arguments["phrase"])]
        mkt = str(arguments.get("marketplace") or "all").strip().lower() or "all"
        if mkt not in {"all", "etsy", "amazon"}:
            raise McpToolExecutionError("invalid_arguments", "'marketplace' must be 'all', 'etsy', or 'amazon'.")
        raw: dict[str, Any] = {}
        if mkt in {"all", "etsy"}:
            raw = await etsy_router.add_blacklist(
                request=_JsonBodyRequest({"phrases": phrases}),  # type: ignore[arg-type]
                principal=principal,
                db=session,
            )
        if mkt in {"all", "amazon"} and _amazon_tables_present(session):
            if not phrases or not 1 <= len(phrases) <= 40:
                raise McpToolExecutionError("invalid_arguments", "Provide 1-40 blacklist phrases.")
            added_amz: list[str] = []
            for p in phrases:
                norm = " ".join(str(p or "").strip().split()).lower()
                if len(norm) < 2 or len(norm) > 120:
                    if mkt == "amazon":
                        raise McpToolExecutionError(
                            "invalid_arguments",
                            "Amazon blacklist phrase must be between 2 and 120 characters.",
                        )
                    continue
                if session.get(AmazonSpyBlacklist, (tenant, norm)) is None:
                    session.add(AmazonSpyBlacklist(tenant_id=tenant, phrase=norm, created_at=amazon_utcnow()))
                    added_amz.append(norm)
            if added_amz:
                session.commit()
            if mkt == "amazon":
                amz_list = amazon_router.list_blacklist(principal=principal, db=session)
                raw = {"marketplace": "amazon", **amz_list}
            else:
                raw["combined_phrases"] = combined_blacklist_phrases(session, tenant)
        return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", **raw}))

    if action == "remove_blacklist":
        phrase = str(arguments.get("phrase") or "").strip()
        if not phrase:
            raise McpToolExecutionError("invalid_arguments", "'phrase' is required for remove_blacklist.")
        mkt = str(arguments.get("marketplace") or "all").strip().lower() or "all"
        if mkt not in {"all", "etsy", "amazon"}:
            raise McpToolExecutionError("invalid_arguments", "'marketplace' must be 'all', 'etsy', or 'amazon'.")
        raw = {}
        if mkt in {"all", "etsy"}:
            raw = etsy_router.remove_blacklist(phrase=phrase, principal=principal, db=session)
        if mkt in {"all", "amazon"} and _amazon_tables_present(session):
            amz_res = amazon_router.remove_blacklist_phrase(phrase=phrase[:120], principal=principal, db=session)
            if mkt == "amazon":
                raw = {
                    "marketplace": "amazon",
                    **amz_res,
                    **amazon_router.list_blacklist(principal=principal, db=session),
                }
            else:
                raw["combined_phrases"] = combined_blacklist_phrases(session, tenant)
        return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", **raw}))

    if action == "add_win_keywords":
        keywords = list(arguments.get("keywords") or [])
        if not keywords and arguments.get("keyword"):
            keywords = [str(arguments["keyword"])]
        raw = await etsy_router.add_win_keywords(
            request=_JsonBodyRequest({"keywords": keywords}),  # type: ignore[arg-type]
            principal=principal,
            db=session,
        )
        return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", **raw}))

    if action == "remove_win_keyword":
        kw = str(arguments.get("keyword") or "").strip()
        if not kw:
            raise McpToolExecutionError("invalid_arguments", "'keyword' is required for remove_win_keyword.")
        raw = await etsy_router.remove_win_keyword(
            request=_JsonBodyRequest({"keyword": kw}),  # type: ignore[arg-type]
            principal=principal,
            db=session,
        )
        return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", **raw}))

    if action == "upsert_parent_keyword":
        kw = str(arguments.get("keyword") or "").strip()
        if not kw:
            raise McpToolExecutionError("invalid_arguments", "'keyword' is required for upsert_parent_keyword.")
        prio = arguments.get("priority", 50)
        raw = await etsy_router._upsert_parent_keyword(
            _JsonBodyRequest({"keyword": kw, "priority": prio}),  # type: ignore[arg-type]
            tenant,
            session,
        )
        return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", **raw}))

    if action == "remove_parent_keyword":
        kw = etsy_router._parent_keyword_name(arguments.get("keyword"))
        key = etsy_router._parent_keyword_key(kw)
        row = session.get(EtsySpyParentKeyword, (tenant, key))
        removed = False
        if row is not None:
            session.delete(row)
            session.commit()
            removed = True
        raw = etsy_router._parent_keyword_items(session, tenant)
        return bounded(
            sanitize_mcp_payload(
                {"action": action, "workspace": "etsy-spy", "removed": removed, **raw}
            )
        )

    if action == "reextract_thumbnail":
        lk = _resolve_downstream_key(session, tenant, _req_listing_key(arguments))
        img_url = str(arguments.get("image_url") or "").strip()
        if not img_url:
            raise McpToolExecutionError("invalid_arguments", "'image_url' is required for reextract_thumbnail.")
        raw = await etsy_router.replace_listing_thumbnail(
            listing_key=lk,
            request=_JsonBodyRequest({"image_url": img_url}),  # type: ignore[arg-type]
            principal=principal,
            db=session,
        )
        return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", **raw}))

    if action == "retry_extraction":
        lk = _resolve_downstream_key(session, tenant, _req_listing_key(arguments))
        body = {
            "job_id": str(arguments.get("job_id") or "").strip(),
            "asset_id": str(arguments.get("asset_id") or "").strip(),
            "output_sha256": str(arguments.get("output_sha256") or "").strip(),
        }
        raw = await etsy_router.retry_picked_design_extraction(
            listing_key=lk,
            request=_JsonBodyRequest(body),  # type: ignore[arg-type]
            principal=principal,
            db=session,
        )
        return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", **raw}))

    if action == "backfill_extractions":
        body = {
            "limit": arguments.get("limit", 1),
            "queue_only": bool(arguments.get("queue_only", False)),
            "dry_run": bool(arguments.get("backfill_dry_run", False)),
        }
        raw = await etsy_router.backfill_picked_extractions(
            request=_JsonBodyRequest(body),  # type: ignore[arg-type]
            principal=principal,
            db=session,
        )
        return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", **raw}))

    if action == "queue_tiktok_listing":
        lk = _resolve_downstream_key(session, tenant, _req_listing_key(arguments))
        g_arg = str(arguments.get("garment_code") or "").strip()
        raw = etsy_router.queue_listing_tiktok_skill(
            listing_key=lk, garment=g_arg, principal=principal, db=session
        )
        return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", **raw}))

    if action == "retry_tiktok_listing":
        lk = _resolve_downstream_key(session, tenant, _req_listing_key(arguments))
        g_arg = str(arguments.get("garment_code") or "").strip()
        raw = etsy_router.retry_listing_tiktok_skill(
            listing_key=lk, garment=g_arg, principal=principal, db=session
        )
        return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", **raw}))

    if action == "regenerate_tiktok_listing":
        lk = _resolve_downstream_key(session, tenant, _req_listing_key(arguments))
        g_arg = str(arguments.get("garment_code") or "").strip()
        raw = etsy_router.regenerate_listing_tiktok_skill(
            listing_key=lk, garment=g_arg, principal=principal, db=session
        )
        return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", **raw}))

    if action == "refresh_tiktok_ytrends":
        lk = _resolve_downstream_key(session, tenant, _req_listing_key(arguments))
        g_arg = str(arguments.get("garment_code") or "").strip()
        raw = await etsy_router.refresh_listing_tiktok_ytrends(
            listing_key=lk, garment=g_arg, principal=principal, db=session
        )
        return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", **(raw or {})}))

    if action == "backfill_tiktok_listings":
        from app.core.config import get_settings

        max_batch = max(1, min(200, get_settings().ETSY_TIKTOK_BACKFILL_MAX_PER_REQUEST))
        raw_lim = arguments.get("limit", min(5, max_batch))
        if isinstance(raw_lim, bool) or not isinstance(raw_lim, int) or not (1 <= raw_lim <= max_batch):
            raise McpToolExecutionError(
                "invalid_arguments",
                f"'limit' must be an integer between 1 and {max_batch} for backfill_tiktok_listings.",
            )
        body = {
            "limit": raw_lim,
            "dry_run": bool(arguments.get("backfill_dry_run", False)),
        }
        raw = await etsy_router.backfill_picked_tiktok_skill(
            request=_JsonBodyRequest(body),  # type: ignore[arg-type]
            principal=principal,
            db=session,
        )
        return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", **raw}))

    if action == "set_listing_image_color":
        from app.modules.etsy_spy.sms_color_v3 import revision as color_revision

        lk = _resolve_downstream_key(session, tenant, _req_listing_key(arguments))
        pack_id = str(arguments.get("pack_id") or "").strip()
        if not pack_id:
            raise McpToolExecutionError("invalid_arguments", "'pack_id' is required for set_listing_image_color.")
        slot_num = _req_slot(arguments, max_slot=10)
        color_name = str(arguments.get("color_name") or "").strip()
        if not color_name:
            raise McpToolExecutionError("invalid_arguments", "'color_name' is required for set_listing_image_color.")

        out_sha = str(arguments.get("output_sha256") or "").strip()
        exp_rev = str(arguments.get("expected_color_revision") or "").strip()
        if not out_sha or not exp_rev:
            img_row = session.scalar(
                select(EtsySpyListingImage).where(
                    EtsySpyListingImage.tenant_id == tenant,
                    EtsySpyListingImage.listing_key == lk,
                    EtsySpyListingImage.pack_id == pack_id,
                    EtsySpyListingImage.slot == slot_num,
                )
            )
            if img_row is None:
                raise McpToolExecutionError("not_found", "Listing image slot not found.")
            if not out_sha:
                out_sha = str(img_row.output_sha256 or "")
            if not exp_rev:
                exp_rev = str(color_revision(img_row) or "")

        body = {
            "confirm": True,
            "output_sha256": out_sha,
            "expected_color_revision": exp_rev,
            "color_name": color_name,
        }
        raw = await listing_images.assign_listing_color(
            listing_key=lk,
            pack_id=pack_id,
            slot=slot_num,
            request=_JsonBodyRequest(body),  # type: ignore[arg-type]
            response=Response(),
            principal=principal,
            db=session,
        )
        return bounded(
            sanitize_mcp_payload(
                {"action": action, "workspace": "etsy-spy", "listing_key": lk, "pack_id": pack_id, "slot": slot_num, **raw}
            )
        )

    if action == "delete_listing_image_slot":
        lk = _resolve_downstream_key(session, tenant, _req_listing_key(arguments))
        pack_id = str(arguments.get("pack_id") or "").strip()
        if not pack_id:
            raise McpToolExecutionError("invalid_arguments", "'pack_id' is required for delete_listing_image_slot.")
        slot_num = _req_slot(arguments, max_slot=10)
        out_sha = str(arguments.get("output_sha256") or "").strip()
        if not out_sha:
            img_row = session.scalar(
                select(EtsySpyListingImage).where(
                    EtsySpyListingImage.tenant_id == tenant,
                    EtsySpyListingImage.listing_key == lk,
                    EtsySpyListingImage.pack_id == pack_id,
                    EtsySpyListingImage.slot == slot_num,
                )
            )
            if img_row is None:
                raise McpToolExecutionError("not_found", "Listing image slot not found.")
            out_sha = str(img_row.output_sha256 or "")
        raw = await listing_images.delete_listing_image(
            listing_key=lk,
            pack_id=pack_id,
            slot=slot_num,
            sha256=out_sha,
            principal=principal,
            db=session,
        )
        return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", "listing_key": lk, **raw}))

    if action == "rerun_listing_image_slot":
        lk = _resolve_downstream_key(session, tenant, _req_listing_key(arguments))
        pack_id = str(arguments.get("pack_id") or "").strip()
        if not pack_id:
            raise McpToolExecutionError("invalid_arguments", "'pack_id' is required for rerun_listing_image_slot.")
        slot_num = _req_slot(arguments, max_slot=13)
        out_sha = str(arguments.get("output_sha256") or "").strip()
        if not out_sha:
            img_row = session.scalar(
                select(EtsySpyListingImage).where(
                    EtsySpyListingImage.tenant_id == tenant,
                    EtsySpyListingImage.listing_key == lk,
                    EtsySpyListingImage.pack_id == pack_id,
                    EtsySpyListingImage.slot == slot_num,
                )
            )
            if img_row is None:
                raise McpToolExecutionError("not_found", "Listing image slot not found.")
            out_sha = str(img_row.output_sha256 or "")
        raw = slot_rerun.queue_request(session, principal, lk, pack_id, slot_num, out_sha)
        session.commit()
        return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", **raw}))

    if action == "save_design_color_feedback":
        lk = _resolve_downstream_key(session, tenant, _req_listing_key(arguments))
        color_act = str(arguments.get("color_action") or "").strip().lower()
        if color_act not in {"selected", "rejected"}:
            raise McpToolExecutionError(
                "invalid_arguments",
                "'color_action' must be 'selected' or 'rejected' for save_design_color_feedback.",
            )
        body = {
            "job_id": str(arguments.get("job_id") or "").strip(),
            "asset_id": str(arguments.get("asset_id") or "").strip(),
            "output_sha256": str(arguments.get("output_sha256") or "").strip(),
            "color_id": str(arguments.get("color_id") or "").strip(),
            "action": color_act,
            "print_method": str(arguments.get("print_method") or "unknown").strip(),
            "scope": str(arguments.get("color_scope") or "design").strip(),
        }
        raw = await etsy_router.save_design_color_feedback(
            listing_key=lk,
            request=_JsonBodyRequest(body),  # type: ignore[arg-type]
            principal=principal,
            db=session,
        )
        return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", "listing_key": lk, **raw}))

    if action == "regenerate_video_ugc":
        lk = _resolve_downstream_key(session, tenant, _req_listing_key(arguments))
        g_arg = str(arguments.get("garment_code") or "").strip().upper()
        if g_arg and g_arg not in VALID_GARMENTS_SET:
            raise McpToolExecutionError(
                "invalid_arguments",
                f"'garment_code' must be one of {', '.join(VALID_GARMENTS)}.",
            )
        raw_expected = arguments.get("expected_video_sha256")
        expected_map: dict[str, str] = {}
        if isinstance(raw_expected, dict) and raw_expected:
            expected_map = {str(k).strip(): str(v).strip() for k, v in raw_expected.items()}
        elif arguments.get("output_sha256"):
            aspect = str(arguments.get("video_aspect") or "9:16").strip()
            expected_map = {aspect: str(arguments["output_sha256"]).strip()}
        else:
            mjob = session.get(CamMuseJob, (tenant, lk))
            uploads = ((mjob.output_receipts or {}).get("drive_uploads") or {}) if mjob is not None else {}
            aspect = str(arguments.get("video_aspect") or "9:16").strip()
            cand = uploads.get(aspect) if isinstance(uploads, dict) else None
            if isinstance(cand, dict) and isinstance(cand.get("sha256"), str):
                expected_map = {aspect: cand["sha256"]}
        if not expected_map:
            raise McpToolExecutionError(
                "invalid_arguments",
                "Provide 'expected_video_sha256' (e.g. {'9:16': '<sha256>'}) or 'output_sha256' for regenerate_video_ugc.",
            )
        raw = await etsy_router.regenerate_muse_ugc_video(
            listing_id=lk,
            expected=expected_map,
            garment=g_arg,
            principal=principal,
            db=session,
        )
        return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", "listing_key": lk, **raw}))

    if action == "update_listing_idea_preflight":
        lk = _resolve_downstream_key(session, tenant, _req_listing_key(arguments))
        draft_obj = arguments.get("preflight_draft")
        if not isinstance(draft_obj, dict):
            raise McpToolExecutionError(
                "invalid_arguments",
                "'preflight_draft' object is required for update_listing_idea_preflight.",
            )
        g_arg = str(arguments.get("garment_code") or "").strip().upper()
        raw = await etsy_router.save_listing_idea_preflight(
            listing_key=lk,
            request=_JsonBodyRequest(draft_obj),  # type: ignore[arg-type]
            garment=g_arg,
            principal=principal,
            db=session,
        )
        return bounded(
            sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", "listing_key": lk, "preflight": raw})
        )

    if action == "inspect_listing_images_metadata":
        from app.modules.etsy_spy.listing_image_exif_sanitizer import (
            inspect_pack_listing_images_metadata,
        )

        lk = _resolve_downstream_key(session, tenant, _req_listing_key(arguments))
        pack_id = str(arguments.get("pack_id") or "").strip() or None
        garment_arg = str(arguments.get("garment_code") or "").strip() or None
        raw = await inspect_pack_listing_images_metadata(
            session,
            tenant_id=tenant,
            listing_key=lk,
            pack_id=pack_id,
            garment_code=garment_arg,
        )
        return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", **raw}))

    if action == "sanitize_listing_images_metadata":
        from app.modules.etsy_spy.listing_image_exif_sanitizer import (
            ensure_pack_sms_clean_exports,
            normalize_profile_choice,
            public_clean_export_summary,
        )

        lk = _resolve_downstream_key(session, tenant, _req_listing_key(arguments))
        pack_id = str(arguments.get("pack_id") or "").strip() or None
        garment_arg = str(arguments.get("garment_code") or "").strip() or None
        try:
            prof = normalize_profile_choice(str(arguments.get("metadata_profile") or "auto"))
        except ValueError as exc:
            raise McpToolExecutionError("invalid_arguments", str(exc)) from exc
        force_reexport = bool(arguments.get("force_reexport", False))
        clean_state = await ensure_pack_sms_clean_exports(
            session,
            tenant_id=tenant,
            listing_key=lk,
            pack_id=pack_id,
            garment_code=garment_arg,
            requested_profile=prof,
            force_reexport=force_reexport,
        )
        summary = public_clean_export_summary(clean_state, pack_id=clean_state.get("pack_id")) or {}
        return bounded(
            sanitize_mcp_payload(
                {
                    "action": action,
                    "workspace": "etsy-spy",
                    "listing_key": lk,
                    "newly_sanitized_slots": clean_state.get("newly_sanitized_slots", []),
                    "reused_clean_slots": clean_state.get("reused_clean_slots", []),
                    "sms_clean_exports": summary,
                }
            )
        )

    if action == "backfill_clean_listing_images_metadata":
        from app.modules.etsy_spy.listing_image_exif_sanitizer import (
            backfill_clean_exports_batch,
            normalize_profile_choice,
        )

        garment_arg = str(arguments.get("garment_code") or "").strip() or None
        try:
            prof = normalize_profile_choice(str(arguments.get("metadata_profile") or "auto"))
        except ValueError as exc:
            raise McpToolExecutionError("invalid_arguments", str(exc)) from exc
        batch_limit = int(arguments.get("limit") or 5)
        if not 1 <= batch_limit <= 20:
            raise McpToolExecutionError(
                "invalid_arguments",
                "'limit' must be between 1 and 20 for backfill_clean_listing_images_metadata.",
            )
        raw = await backfill_clean_exports_batch(
            session,
            tenant_id=tenant,
            limit=batch_limit,
            garment_code=garment_arg,
            requested_profile=prof,
            dry_run=bool(arguments.get("backfill_dry_run", False)),
        )
        return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", **raw}))

    if action == "prepare_clean_sms_mockups":
        lk = _resolve_downstream_key(session, tenant, _req_listing_key(arguments))
        body = {
            "confirm": True,
            "pack_id": str(arguments.get("pack_id") or "").strip(),
            "garment_code": str(arguments.get("garment_code") or "").strip(),
            "expected_pack_sha256": str(arguments.get("expected_pack_sha256") or "").strip(),
            "target_id": str(arguments.get("target_id") or "").strip(),
            "shop": str(arguments.get("shop") or "Tiktok_McGowanshopdesigns").strip(),
            "snapshot": arguments.get("snapshot"),
            "allow_low_resolution": bool(arguments.get("allow_low_resolution", True)),
            "metadata_profile": str(arguments.get("metadata_profile") or "auto").strip(),
        }
        raw = await etsy_router.prepare_sms_mockups_incremental(
            listing_key=lk,
            request=_JsonBodyRequest(body),  # type: ignore[arg-type]
            response=Response(),
            principal=principal,
            db=session,
        )
        return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", **raw}))

    if action == "record_sms_mockups_readback":
        lk = _resolve_downstream_key(session, tenant, _req_listing_key(arguments))
        body = {
            "confirm": True,
            "operation_id": str(arguments.get("operation_id") or "").strip(),
            "outcome": str(arguments.get("outcome") or "").strip(),
            "snapshot": arguments.get("snapshot"),
        }
        raw = await etsy_router.report_sms_mockups_incremental(
            listing_key=lk,
            request=_JsonBodyRequest(body),  # type: ignore[arg-type]
            response=Response(),
            principal=principal,
            db=session,
        )
        return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", **raw}))

    if action == "record_sms_sync_readback":
        lk = _resolve_downstream_key(session, tenant, _req_listing_key(arguments))
        readback_obj = arguments.get("readback")
        if not isinstance(readback_obj, dict):
            raise McpToolExecutionError(
                "invalid_arguments",
                "'readback' object is required for record_sms_sync_readback.",
            )
        raw = await etsy_router.report_sms_sync_readback(
            listing_key=lk,
            request=_JsonBodyRequest(readback_obj),  # type: ignore[arg-type]
            response=Response(),
            principal=principal,
            db=session,
        )
        return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", **raw}))

    if action == "share_sms_video":
        lk = _resolve_downstream_key(session, tenant, _req_listing_key(arguments))
        share_act = str(arguments.get("video_share_action") or "share").strip()
        aspect = str(arguments.get("video_aspect") or "9:16").strip()
        v_sha = str(arguments.get("output_sha256") or "").strip()
        if not v_sha:
            raise McpToolExecutionError("invalid_arguments", "'output_sha256' is required for share_sms_video.")
        body = {"confirm": True, "action": share_act, "aspect": aspect, "sha256": v_sha}
        raw = await etsy_router.sms_video_share(
            listing_key=lk,
            request=_JsonBodyRequest(body),  # type: ignore[arg-type]
            response=Response(),
            principal=principal,
            db=session,
        )
        return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", **raw}))

    if action == "save_sms_ideas_snapshot":
        obs_obj = arguments.get("sms_observations")
        if not isinstance(obs_obj, dict):
            raise McpToolExecutionError(
                "invalid_arguments",
                "'sms_observations' object is required for save_sms_ideas_snapshot.",
            )
        raw = await etsy_router.sms_listing_idea_observations(
            request=_JsonBodyRequest(obs_obj),  # type: ignore[arg-type]
            response=Response(),
            principal=principal,
            db=session,
        )
        return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", **raw}))

    if action == "sync_tiktok_trending_music":
        import asyncio
        from app.modules.etsy_spy import tiktok_music_mcp

        raw_countries = arguments.get("countries")
        if raw_countries is None:
            countries_arg = ["US"]
        else:
            if not isinstance(raw_countries, list) or not (1 <= len(raw_countries) <= 3):
                raise McpToolExecutionError(
                    "invalid_arguments",
                    "'countries' must contain 1 to 3 two-letter ISO country codes.",
                )
            countries_arg = [str(c).strip().upper() for c in raw_countries]
            if any(not re.fullmatch(r"[A-Z]{2}", c) for c in countries_arg):
                raise McpToolExecutionError(
                    "invalid_arguments",
                    "Each country code in 'countries' must be two uppercase ASCII letters (e.g. 'US').",
                )
        raw_max = arguments.get("max_tracks", 30)
        if isinstance(raw_max, bool) or not isinstance(raw_max, int) or not (5 <= raw_max <= 50):
            raise McpToolExecutionError(
                "invalid_arguments",
                "'max_tracks' must be an integer between 5 and 50.",
            )
        force_ref = arguments.get("force_refresh", False)
        if not isinstance(force_ref, bool):
            raise McpToolExecutionError("invalid_arguments", "'force_refresh' must be a boolean.")
        try:
            sync_res = await asyncio.to_thread(
                tiktok_music_mcp.sync_trending_music_pool,
                countries=countries_arg,
                force_refresh=force_ref,
                max_tracks=raw_max,
            )
        except tiktok_music_mcp.MusicSyncError as exc:
            raise McpToolExecutionError(exc.code, exc.message) from exc
        return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", **sync_res}))

    if action in {"pair_scout_agent", "rotate_scout_agent", "revoke_scout_agent"}:
        mkt = str(arguments.get("marketplace") or "etsy").strip().lower() or "etsy"
        if mkt not in {"etsy", "amazon"}:
            raise McpToolExecutionError(
                "invalid_arguments",
                "'marketplace' must be 'etsy' or 'amazon' for Scout agent actions.",
            )
        if action == "pair_scout_agent":
            agent_name = str(arguments.get("agent_name") or "").strip()
            if not agent_name:
                raise McpToolExecutionError("invalid_arguments", "'agent_name' is required for pair_scout_agent.")
            if mkt == "amazon":
                raw = await amazon_router.pair_agent(
                    request=_JsonBodyRequest({"name": agent_name}),  # type: ignore[arg-type]
                    response=Response(),
                    principal=principal,
                    db=session,
                )
            else:
                raw = await etsy_router.pair_agent(
                    request=_JsonBodyRequest({"name": agent_name}),  # type: ignore[arg-type]
                    principal=principal,
                    db=session,
                )
            one_time_key = str(raw.get("token") or "") or None
            out = bounded(
                sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", "marketplace": mkt, **raw})
            )
            if one_time_key:
                out["one_time_pairing_key"] = one_time_key
            return out

        agent_id = str(arguments.get("agent_id") or "").strip()
        if not agent_id:
            raise McpToolExecutionError("invalid_arguments", f"'agent_id' is required for {action}.")
        if action == "rotate_scout_agent":
            if mkt == "amazon":
                raw = amazon_router.rotate_agent(
                    agent_id=agent_id, response=Response(), principal=principal, db=session
                )
            else:
                raw = etsy_router.rotate_agent(agent_id=agent_id, principal=principal, db=session)
            one_time_key = str(raw.get("token") or "") or None
            out = bounded(
                sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", "marketplace": mkt, **raw})
            )
            if one_time_key:
                out["one_time_pairing_key"] = one_time_key
            return out

        # revoke_scout_agent
        if mkt == "amazon":
            raw = amazon_router.revoke_agent(agent_id=agent_id, principal=principal, db=session)
        else:
            raw = etsy_router.revoke_agent(agent_id=agent_id, principal=principal, db=session)
        return bounded(
            sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", "marketplace": mkt, **raw})
        )

    if action == "check_design_trademark":
        from app.modules.amazon_spy.redesign_bridge import ASIN_RE, asin_to_redesign_key

        raw_id = str(arguments.get("listing_key") or arguments.get("asin") or "").strip()
        if not raw_id:
            raise McpToolExecutionError("invalid_arguments", "'listing_key' (or 'asin') is required for check_design_trademark.")
        target_key = asin_to_redesign_key(raw_id.upper()) if ASIN_RE.fullmatch(raw_id.upper()) else raw_id
        res = await etsy_router.trademark_check_extracted_design(
            listing_key=target_key,
            force=bool(arguments.get("force", False)),
            principal=principal,
            db=session,
        )
        return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", **res}))

    if action == "add_ip_memory":
        phrase = str(arguments.get("phrase") or "").strip()
        if not phrase:
            raise McpToolExecutionError("invalid_arguments", "'phrase' is required for add_ip_memory.")
        body = {
            "phrase": phrase,
            "owner": str(arguments.get("owner") or "").strip(),
            "reason": str(arguments.get("reason") or "").strip(),
            "listingKey": str(arguments.get("listing_key") or "").strip(),
        }
        raw = await etsy_router.add_trademark_ip_memory(
            request=_JsonBodyRequest(body),  # type: ignore[arg-type]
            principal=principal,
            db=session,
        )
        return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", **raw}))

    if action == "remove_ip_memory":
        phrase = str(arguments.get("phrase") or "").strip()
        if not phrase:
            raise McpToolExecutionError("invalid_arguments", "'phrase' is required for remove_ip_memory.")
        raw = etsy_router.remove_trademark_ip_memory(
            phrase=phrase,
            principal=principal,
            db=session,
        )
        return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", **raw}))

    # lookup_trademark
    queries = list(arguments.get("queries") or [])
    if not queries and arguments.get("keyword"):
        queries = [str(arguments["keyword"])]
    mode = str(arguments.get("mode") or "partialMatch").strip()
    mkt = str(arguments.get("marketplace") or "all").strip().lower() or "all"
    if mkt not in {"all", "etsy", "amazon"}:
        raise McpToolExecutionError("invalid_arguments", "'marketplace' must be 'all', 'etsy', or 'amazon'.")
    raw = await etsy_router.trademark_lookup(
        request=_JsonBodyRequest({"queries": queries, "mode": mode}),  # type: ignore[arg-type]
        principal=principal,
        db=session,
    )
    if mkt in {"all", "amazon"} and _amazon_tables_present(session):
        normalized = [" ".join(re.findall(r"[a-z0-9]+", str(x).casefold())) for x in queries]
        seen = {
            str(
                m.get("serialNumber")
                or (" ".join(re.findall(r"[a-z0-9]+", str(m.get("markText") or "").casefold())) + ":" + str(m.get("liveStatus") or ""))
            ): m
            for m in (raw.get("matched") or [])
            if isinstance(m, dict)
        }
        for item in session.scalars(
            select(AmazonSpyTrademark)
            .where(
                AmazonSpyTrademark.tenant_id == tenant,
                AmazonSpyTrademark.matched_json.is_not(None),
            )
            .limit(10_000)
        ):
            for match in item.matched_json or []:
                if not isinstance(match, dict):
                    continue
                name = " ".join(re.findall(r"[a-z0-9]+", str(match.get("markText") or "").casefold()))
                if not name:
                    continue
                if any(name == q_norm if mode == "exactMatch" else q_norm in name for q_norm in normalized):
                    key = str(match.get("serialNumber") or f"{name}:{match.get('liveStatus') or ''}")
                    seen[key] = match
        raw["matched"] = list(seen.values())[:200]
        raw["total"] = len(seen)
        raw["marketplace"] = mkt
    return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", **raw}))


async def execute_etsy_spy_action(
    *,
    arguments: dict[str, Any],
    context: McpAuthContext,
) -> dict[str, Any]:
    from app.modules.mcp import tools as mcp_tools
    from app.modules.mcp.tools import McpToolExecutionError

    _require_etsy_spy_module(context.principal)
    action = str(arguments.get("action") or "").strip()
    if action not in ETSY_SPY_ACTIONS:
        raise McpToolExecutionError(
            "invalid_arguments",
            f"Unsupported action '{action}' for tool 'cam_etsy_spy_action'.",
        )

    raw_idem = str(arguments.get("idempotency_key") or "").strip()
    idem_key = raw_idem if raw_idem else f"auto:{uuid.uuid4()}"
    dry_run = bool(arguments.get("dry_run", False))
    confirmed = False if dry_run else bool(arguments.get("confirmed", True))
    canonical_payload = {
        k: v for k, v in arguments.items() if k not in {"idempotency_key", "dry_run", "confirmed"}
    }
    principal = context.principal
    tenant = principal.active_tenant_id

    try:
        with mcp_tools.SessionLocal() as session:

            def _preview() -> dict[str, Any]:
                return {
                    "tool": "cam_etsy_spy_action",
                    "action": action,
                    "workspace": "etsy-spy",
                    "tenant_id": tenant,
                    "required_permission": "etsy_spy.manage",
                    "arguments_summary": sanitize_mcp_payload(canonical_payload),
                }

            async def _commit() -> dict[str, Any]:
                return await _run_etsy_spy_action(
                    session,
                    tenant=tenant,
                    principal=principal,
                    action=action,
                    arguments=arguments,
                )

            gated = await execute_mutation_gate_async(
                session,
                context=context,
                tool_name="cam_etsy_spy_action",
                required_permission="etsy_spy.manage",
                idempotency_key=idem_key,
                confirmed=confirmed,
                payload=canonical_payload,
                preview_fn=_preview,
                commit_fn=_commit,
            )
            if gated.get("status") == "committed" and not gated.get("idempotent_replay"):
                session.add(
                    AuthAuditEventModel(
                        tenant_id=tenant,
                        actor_id=context.user_id,
                        action="mcp_etsy_spy_mutation",
                        detail_json={
                            "credential_id": context.credential_id,
                            "tool": "cam_etsy_spy_action",
                            "etsy_spy_action": action,
                            "idempotency_key": idem_key[:120],
                        },
                    )
                )
            session.commit()
            return bounded(gated)
    except McpToolExecutionError:
        raise
    except McpMutationGateError as exc:
        raise McpToolExecutionError(exc.code, exc.message) from exc
    except HTTPException as exc:
        raise _translate_http_exc(exc) from exc
