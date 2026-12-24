from __future__ import annotations

import re
from typing import Any
import uuid

from fastapi import HTTPException

from app.modules.asset_details.router import bounded
from app.modules.auth_persistence.model import AuthAuditEventModel
from app.modules.authorization.principal import CurrentPrincipal
from app.modules.etsy_spy import router as etsy_router
from app.modules.etsy_spy.model import EtsySpyParentKeyword
from app.modules.mcp.auth import McpAuthContext
from app.modules.mcp.etsy_spy_tools import _translate_http_exc, sanitize_mcp_payload
from app.modules.mcp.mutation_gate import McpMutationGateError, execute_mutation_gate_async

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
    "lookup_trademark",
)


class _JsonBodyRequest:
    def __init__(self, body: Any) -> None:
        self._body = body

    async def json(self) -> Any:
        return self._body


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


def _req_listing_key(arguments: dict[str, Any]) -> str:
    from app.modules.mcp.tools import McpToolExecutionError

    listing_key = str(arguments.get("listing_key") or "").strip()
    if not re.fullmatch(r"[0-9]{5,20}", listing_key):
        raise McpToolExecutionError(
            "invalid_arguments",
            "'listing_key' must be a valid numeric Etsy Listing ID (5..20 digits).",
        )
    return listing_key


def etsy_spy_action_tool_definitions() -> list[dict[str, Any]]:
    return [
        {
            "name": "cam_etsy_spy_action",
            "description": (
                "Execute Etsy Spy workflow operations in the active CAM tenant: Pick / Unpick / "
                "Later single or bulk listings (up to 200), manage Blacklist phrases, Win Keywords, "
                "and Parent Keyword priorities, replace/re-extract listing thumbnails, retry or "
                "backfill Design extractions, queue/retry/regenerate/refresh TikTok Shop SEO "
                "listing drafts, and run cached USPTO trademark batch lookups. Requires an MCP key "
                "with allow_mutations=true and etsy_spy.manage."
            ),
            "annotations": ETSY_SPY_ACTION_ANNOTATIONS,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": list(ETSY_SPY_ACTIONS),
                        "description": "Which Etsy Spy operation to execute.",
                    },
                    "listing_key": {
                        "type": "string",
                        "maxLength": 24,
                        "description": "Numeric Etsy Listing ID (for single-listing Pick/Unpick/Later/extraction/TikTok actions).",
                    },
                    "listing_keys": {
                        "type": "array",
                        "items": {"type": "string", "maxLength": 24},
                        "maxItems": 200,
                        "description": "1–200 numeric Etsy Listing IDs for bulk_listing_decision.",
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
                        "description": "Direct HTTPS Etsy CDN image URL for reextract_thumbnail.",
                    },
                    "job_id": {
                        "type": "string",
                        "maxLength": 64,
                        "description": "Completed extraction ProcessingJob UUID for retry_extraction.",
                    },
                    "asset_id": {
                        "type": "string",
                        "maxLength": 40,
                        "description": "Extracted design asset slot ('fast', 'candidate', or 24-hex ID) for retry_extraction.",
                    },
                    "output_sha256": {
                        "type": "string",
                        "maxLength": 64,
                        "description": "64-hex SHA-256 of the saved extracted design for retry_extraction.",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 200,
                        "default": 1,
                        "description": "Max jobs (1..200) for backfill_extractions.",
                    },
                    "queue_only": {
                        "type": "boolean",
                        "default": False,
                        "description": "Enqueue metadata jobs up to limit for backfill_extractions.",
                    },
                    "backfill_dry_run": {
                        "type": "boolean",
                        "default": False,
                        "description": "Preview count without creating jobs inside backfill_extractions.",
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
                    "idempotency_key": {
                        "type": "string",
                        "maxLength": 255,
                        "description": "Optional idempotency key (<= 255 chars) to safely replay without duplicating side effects.",
                    },
                    "dry_run": {
                        "type": "boolean",
                        "default": False,
                        "description": "When true, validates permissions/arguments and returns a non-mutating preview.",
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
        raw = etsy_router._write_pick(session, tenant, lk, {"picked": True})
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
                "'listing_keys' must contain 1–200 unique numeric Etsy Listing IDs.",
            )
        ids = [str(x).strip() for x in raw_ids]
        if any(not re.fullmatch(r"[0-9]{5,20}", item) for item in ids) or len(set(ids)) != len(ids):
            raise McpToolExecutionError(
                "invalid_arguments",
                "Invalid or duplicate Etsy Listing ID in 'listing_keys'.",
            )
        raw = etsy_router._write_bulk(session, tenant, bulk_act, ids)
        return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", **raw}))

    if action == "add_blacklist":
        phrases = list(arguments.get("phrases") or [])
        if not phrases and arguments.get("phrase"):
            phrases = [str(arguments["phrase"])]
        raw = await etsy_router.add_blacklist(
            request=_JsonBodyRequest({"phrases": phrases}),  # type: ignore[arg-type]
            principal=principal,
            db=session,
        )
        return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", **raw}))

    if action == "remove_blacklist":
        phrase = str(arguments.get("phrase") or "").strip()
        if not phrase:
            raise McpToolExecutionError("invalid_arguments", "'phrase' is required for remove_blacklist.")
        raw = etsy_router.remove_blacklist(phrase=phrase, principal=principal, db=session)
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
        lk = _req_listing_key(arguments)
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
        lk = _req_listing_key(arguments)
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
        lk = _req_listing_key(arguments)
        raw = etsy_router.queue_listing_tiktok_skill(listing_key=lk, principal=principal, db=session)
        return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", **raw}))

    if action == "retry_tiktok_listing":
        lk = _req_listing_key(arguments)
        raw = etsy_router.retry_listing_tiktok_skill(listing_key=lk, principal=principal, db=session)
        return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", **raw}))

    if action == "regenerate_tiktok_listing":
        lk = _req_listing_key(arguments)
        raw = etsy_router.regenerate_listing_tiktok_skill(listing_key=lk, principal=principal, db=session)
        return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", **raw}))

    if action == "refresh_tiktok_ytrends":
        lk = _req_listing_key(arguments)
        raw = await etsy_router.refresh_listing_tiktok_ytrends(
            listing_key=lk, principal=principal, db=session
        )
        return bounded(sanitize_mcp_payload({"action": action, "workspace": "etsy-spy", **(raw or {})}))

    # lookup_trademark
    queries = list(arguments.get("queries") or [])
    if not queries and arguments.get("keyword"):
        queries = [str(arguments["keyword"])]
    mode = str(arguments.get("mode") or "partialMatch").strip()
    raw = await etsy_router.trademark_lookup(
        request=_JsonBodyRequest({"queries": queries, "mode": mode}),  # type: ignore[arg-type]
        principal=principal,
        db=session,
    )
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
