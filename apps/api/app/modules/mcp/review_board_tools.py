from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
import uuid

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.asset_details.router import bounded, source_provider
from app.modules.assets.model import ExternalSourceModel, SourceAssetModel
from app.modules.auth_persistence.model import AuthAuditEventModel
from app.modules.authorization.folder_scope import ViewerFolderScopeService
from app.modules.authorization.principal import CurrentPrincipal
from app.modules.mcp.auth import McpAuthContext
from app.modules.mcp.etsy_spy_tools import sanitize_mcp_payload
from app.modules.mcp.mutation_gate import McpMutationGateError, execute_mutation_gate
from app.modules.public_review import router as share_router
from app.modules.public_review.board_schema import (
    BoardIssueFilters,
    BoardIssueSort,
    BoardIssueStatus,
)
from app.modules.public_review.board_service import BoardIssueNotFound, BoardService
from app.modules.public_review.repository import PublicReviewRepository
from app.modules.public_review.schema import CreateShareRequest, UpdateShareRequest
from app.modules.public_review.service import PublicReviewService

REVIEW_BOARD_DATASETS = (
    "stats",
    "issues",
    "issue_detail",
    "shares",
    "share_detail",
)

REVIEW_BOARD_ACTIONS = (
    "resolve_issue",
    "reopen_issue",
    "create_share",
    "update_share",
    "revoke_share",
    "rotate_share_secret",
)


def _require_review_board_permission(
    principal: CurrentPrincipal,
    permission_key: str,
) -> None:
    from app.modules.mcp.tools import McpToolExecutionError

    if permission_key not in principal.effective_permissions:
        raise McpToolExecutionError(
            "permission_required",
            f"MCP credential lacks required permission '{permission_key}'.",
            required_permission=permission_key,
        )
    if (
        not principal.platform_admin
        and principal.navigation_modules is not None
        and "review-board" not in principal.navigation_modules
    ):
        raise McpToolExecutionError(
            "navigation_access_required",
            "MCP credential owner is not assigned to the 'review-board' workspace module.",
            required_permission=permission_key,
        )


def _enrich_issue_assets_media(
    session: Session,
    *,
    principal: CurrentPrincipal,
    issues: list[dict[str, Any]],
) -> None:
    from app.modules.mcp.tools import _explorer_media_urls

    if not issues or "assets.read" not in principal.effective_permissions:
        return
    if (
        not principal.platform_admin
        and principal.navigation_modules is not None
        and "assets" not in principal.navigation_modules
    ):
        return

    tenant = principal.active_tenant_id
    src_ids = {
        str(item["asset"]["source_asset_id"])
        for item in issues
        if isinstance(item.get("asset"), dict) and item["asset"].get("source_asset_id")
    }
    if not src_ids:
        return

    rows = session.execute(
        select(SourceAssetModel, ExternalSourceModel)
        .join(
            ExternalSourceModel,
            (ExternalSourceModel.tenant_id == SourceAssetModel.tenant_id)
            & (ExternalSourceModel.id == SourceAssetModel.external_source_id),
        )
        .where(
            SourceAssetModel.tenant_id == tenant,
            ExternalSourceModel.tenant_id == tenant,
            SourceAssetModel.id.in_(src_ids),
        )
    ).all()
    if not rows:
        return

    scope_service = ViewerFolderScopeService(session)
    url_by_source_asset_id: dict[str, dict[str, str | None]] = {}
    for src_asset, ext_source in rows:
        access = scope_service.access(
            tenant_id=tenant,
            membership_id=principal.membership_id,
            roles=principal.effective_roles,
            external_source_id=ext_source.id,
        )
        if access.restricted and not scope_service.allows_external_asset(
            tenant_id=tenant,
            access=access,
            external_asset_id=src_asset.external_asset_id,
        ):
            continue
        url_by_source_asset_id[str(src_asset.id)] = _explorer_media_urls(
            provider=source_provider(ext_source.source_type),
            external_source_id=ext_source.id,
            external_asset_id=src_asset.external_asset_id,
            filename=src_asset.filename,
            mime_type=src_asset.mime_type,
            deleted=src_asset.deleted_at is not None,
        )

    for item in issues:
        asset_dict = item.get("asset")
        if not isinstance(asset_dict, dict):
            continue
        urls = url_by_source_asset_id.get(str(asset_dict.get("source_asset_id") or ""))
        if urls:
            asset_dict["preview_url"] = urls["preview_url"]
            asset_dict["image_url"] = urls["image_url"]
            asset_dict["media_url"] = urls["media_url"]


def review_board_tool_definitions(
    read_only_annotations: dict[str, Any],
) -> list[dict[str, Any]]:
    return [
        {
            "name": "cam_review_board_query",
            "description": (
                "Query Creative Asset Manager Review Board & Public Review Shares: "
                "stats (open/resolved counts & resolution rate), issues (paginated annotation issues "
                "with signed 24h asset preview links), issue_detail (full comment thread, pin coordinates, "
                "and optional inline WebP image vision via include_inline_image=true), shares, and share_detail."
            ),
            "annotations": read_only_annotations,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "dataset": {
                        "type": "string",
                        "enum": list(REVIEW_BOARD_DATASETS),
                        "default": "issues",
                        "description": "Review Board dataset to read.",
                    },
                    "issue_id": {
                        "type": "string",
                        "maxLength": 64,
                        "description": "Annotation issue ID (required for dataset='issue_detail').",
                    },
                    "share_id": {
                        "type": "string",
                        "maxLength": 64,
                        "description": "Share ID filter for issues or target ID for dataset='share_detail'.",
                    },
                    "status": {
                        "type": "string",
                        "enum": ["open", "resolved", "all"],
                        "default": "open",
                        "description": "Issue status filter for dataset='issues'.",
                    },
                    "external_source_id": {
                        "type": "string",
                        "maxLength": 64,
                    },
                    "folder_external_id": {
                        "type": "string",
                        "maxLength": 2048,
                    },
                    "asset_id": {
                        "type": "string",
                        "maxLength": 64,
                    },
                    "reviewer": {
                        "type": "string",
                        "maxLength": 160,
                    },
                    "pinned": {
                        "type": "boolean",
                    },
                    "sort": {
                        "type": "string",
                        "enum": ["newest", "oldest", "recently_updated", "recently_resolved"],
                        "default": "newest",
                    },
                    "page": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 1000,
                        "default": 1,
                    },
                    "page_size": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 100,
                        "default": 25,
                    },
                    "include_share_url": {
                        "type": "boolean",
                        "default": False,
                        "description": "When true on share_detail, recovers the current active public share URL if encryption is configured.",
                    },
                    "include_inline_image": {
                        "type": "boolean",
                        "default": False,
                        "description": "When true on dataset='issue_detail', appends <=512px WebP MCP image block(s) of the reviewed asset.",
                    },
                    "max_inline_images": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 4,
                        "default": 1,
                    },
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "cam_review_board_action",
            "description": (
                "Execute authorized Review Board & Public Review Share actions: "
                "resolve_issue, reopen_issue (requires public_review.resolve), and "
                "create_share, update_share, revoke_share, rotate_share_secret "
                "(requires public_review.manage). Supports dry_run=true preview and idempotency_key."
            ),
            "annotations": {
                "readOnlyHint": False,
                "destructiveHint": False,
                "idempotentHint": True,
                "openWorldHint": False,
            },
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": list(REVIEW_BOARD_ACTIONS),
                    },
                    "issue_id": {
                        "type": "string",
                        "maxLength": 64,
                        "description": "Target annotation issue ID for resolve_issue or reopen_issue.",
                    },
                    "share_id": {
                        "type": "string",
                        "maxLength": 64,
                        "description": "Target public review share ID for update_share, revoke_share, or rotate_share_secret.",
                    },
                    "name": {
                        "type": "string",
                        "maxLength": 255,
                        "description": "Share display name for create_share or update_share.",
                    },
                    "scopes": {
                        "type": "array",
                        "maxItems": 100,
                        "description": "Folder scopes [{external_source_id, folder_external_id, folder_name?}] for create_share or update_share.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "external_source_id": {"type": "string", "maxLength": 36},
                                "folder_external_id": {"type": "string", "maxLength": 2048},
                                "folder_name": {"type": "string", "maxLength": 1024},
                            },
                            "required": ["external_source_id", "folder_external_id"],
                            "additionalProperties": False,
                        },
                    },
                    "allow_comments": {
                        "type": "boolean",
                        "description": "Allow guest annotations/comments on the share (default true on create_share).",
                    },
                    "allow_download": {
                        "type": "boolean",
                        "description": "Allow guests to download original files on the share (default false on create_share).",
                    },
                    "expires_at": {
                        "type": ["string", "null"],
                        "maxLength": 64,
                        "description": "Optional ISO-8601 UTC expiration timestamp (e.g. '2027-01-31T00:00:00Z').",
                    },
                    "idempotency_key": {
                        "type": "string",
                        "maxLength": 255,
                    },
                    "dry_run": {
                        "type": "boolean",
                        "default": False,
                    },
                    "confirmed": {
                        "type": "boolean",
                        "default": True,
                    },
                },
                "required": ["action"],
                "additionalProperties": False,
            },
        },
    ]


def execute_review_board_query(
    arguments: dict[str, Any],
    principal: CurrentPrincipal,
) -> dict[str, Any]:
    from app.modules.mcp import tools as mcp_tools
    from app.modules.mcp.tools import McpToolExecutionError, _clamp_int

    dataset = str(arguments.get("dataset") or "issues").strip()
    if dataset not in REVIEW_BOARD_DATASETS:
        raise McpToolExecutionError(
            "invalid_arguments",
            f"Unsupported Review Board dataset '{dataset}'.",
        )

    tenant = principal.active_tenant_id
    if dataset in {"shares", "share_detail"}:
        _require_review_board_permission(principal, "public_review.manage")
    else:
        _require_review_board_permission(principal, "public_review.read")

    with mcp_tools.SessionLocal() as session:
        if dataset == "stats":
            stats = BoardService(session).stats(tenant_id=tenant).model_dump(mode="json")
            return bounded({"dataset": "stats", "stats": stats})

        if dataset == "issues":
            status_raw = str(arguments.get("status") or "open").strip().lower()
            sort_raw = str(arguments.get("sort") or "newest").strip().lower()
            page = _clamp_int(arguments.get("page"), default=1, minimum=1, maximum=1000, field_name="page")
            page_size = _clamp_int(
                arguments.get("page_size"), default=25, minimum=1, maximum=100, field_name="page_size"
            )
            try:
                filters = BoardIssueFilters(
                    status=BoardIssueStatus(status_raw),
                    share_id=str(arguments["share_id"]).strip() if arguments.get("share_id") else None,
                    external_source_id=(
                        str(arguments["external_source_id"]).strip()
                        if arguments.get("external_source_id")
                        else None
                    ),
                    folder_external_id=(
                        str(arguments["folder_external_id"]).strip()
                        if arguments.get("folder_external_id")
                        else None
                    ),
                    asset_id=str(arguments["asset_id"]).strip() if arguments.get("asset_id") else None,
                    reviewer=str(arguments["reviewer"]).strip() if arguments.get("reviewer") else None,
                    pinned=arguments.get("pinned") if isinstance(arguments.get("pinned"), bool) else None,
                    sort=BoardIssueSort(sort_raw),
                    page=page,
                    page_size=page_size,
                )
            except (ValueError, ValidationError) as exc:
                raise McpToolExecutionError("invalid_arguments", f"Invalid Review Board filters: {exc}") from exc

            dto = BoardService(session).list_issues(tenant_id=tenant, filters=filters).model_dump(mode="json")
            _enrich_issue_assets_media(session, principal=principal, issues=dto.get("items") or [])
            return bounded({"dataset": "issues", **dto})

        if dataset == "issue_detail":
            issue_id = str(arguments.get("issue_id") or "").strip()
            if not issue_id:
                raise McpToolExecutionError(
                    "invalid_arguments",
                    "'issue_id' is required when dataset='issue_detail'.",
                )
            try:
                detail = (
                    BoardService(session)
                    .get_issue(tenant_id=tenant, annotation_id=issue_id)
                    .model_dump(mode="json")
                )
            except BoardIssueNotFound as exc:
                raise McpToolExecutionError("review_issue_not_found", "Review issue not found.") from exc
            _enrich_issue_assets_media(session, principal=principal, issues=[detail])
            return bounded({"dataset": "issue_detail", "issue": detail})

        repo = PublicReviewRepository(session)
        if dataset == "shares":
            items = [
                share_router._document(repo, row)
                for row in repo.list_shares(tenant)
            ]
            return bounded({"dataset": "shares", "items": items, "count": len(items)})

        # share_detail
        share_id = str(arguments.get("share_id") or "").strip()
        if not share_id:
            raise McpToolExecutionError(
                "invalid_arguments",
                "'share_id' is required when dataset='share_detail'.",
            )
        share = repo.get_share(tenant, share_id)
        if share is None:
            raise McpToolExecutionError("public_share_not_found", "Public review share not found.")
        one_time_url: str | None = None
        if bool(arguments.get("include_share_url", False)) and share.is_active_at():
            try:
                secret = share_router._recover_current_secret(share)
                one_time_url = share_router._share_url_for(repo, share, secret)
                repo.audit_share_event(
                    tenant_id=tenant,
                    actor_id=principal.user_id,
                    action="public_review_share_link_retrieved",
                    share_id=share.id,
                )
                session.commit()
            except Exception:
                one_time_url = None
        return bounded({"dataset": "share_detail", "share": share_router._document(repo, share, one_time_url)})


def _parse_optional_utc_iso(raw_val: Any) -> datetime | None:
    from app.modules.mcp.tools import McpToolExecutionError

    if raw_val is None or raw_val == "":
        return None
    text = str(raw_val).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError as exc:
        raise McpToolExecutionError(
            "invalid_arguments",
            "'expires_at' must be a valid ISO-8601 timestamp with timezone.",
        ) from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _run_review_board_mutation(
    session: Session,
    *,
    tenant: str,
    principal: CurrentPrincipal,
    action: str,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    from app.modules.mcp.tools import McpToolExecutionError

    if action in {"resolve_issue", "reopen_issue"}:
        issue_id = str(arguments.get("issue_id") or "").strip()
        if not issue_id:
            raise McpToolExecutionError("invalid_arguments", f"'issue_id' is required for {action}.")
        svc = BoardService(session)
        try:
            if action == "resolve_issue":
                dto = svc.resolve_issue(
                    tenant_id=tenant,
                    annotation_id=issue_id,
                    actor_id=principal.user_id,
                )
            else:
                dto = svc.reopen_issue(
                    tenant_id=tenant,
                    annotation_id=issue_id,
                    actor_id=principal.user_id,
                )
        except BoardIssueNotFound as exc:
            raise McpToolExecutionError("review_issue_not_found", "Review issue not found.") from exc
        return {"action": action, "issue": dto.model_dump(mode="json")}

    repo = PublicReviewRepository(session)
    pub_svc = PublicReviewService(repo)

    if action == "create_share":
        try:
            req = CreateShareRequest(
                name=str(arguments.get("name") or "").strip(),
                scopes=list(arguments.get("scopes") or []),
                allow_comments=bool(arguments.get("allow_comments", True)),
                allow_download=bool(arguments.get("allow_download", False)),
                expires_at=_parse_optional_utc_iso(arguments.get("expires_at")),
            )
            share, secret = pub_svc.create_managed_share(
                tenant_id=tenant,
                actor_id=principal.user_id,
                name=req.name,
                scopes=[s.model_dump() for s in req.scopes],
                allow_comments=req.allow_comments,
                allow_download=req.allow_download,
                expires_at=req.expires_at,
            )
            share = share_router._persist_current_secret(repo, share, secret)
            doc = share_router._document(repo, share, share_router._share_url_for(repo, share, secret))
            return {"action": action, "share": doc}
        except (ValidationError, ValueError) as exc:
            raise McpToolExecutionError("invalid_arguments", str(exc)) from exc

    share_id = str(arguments.get("share_id") or "").strip()
    if not share_id:
        raise McpToolExecutionError("invalid_arguments", f"'share_id' is required for {action}.")

    if action == "update_share":
        patch_fields: dict[str, Any] = {}
        for field_key in ("name", "scopes", "allow_comments", "allow_download"):
            if field_key in arguments and arguments[field_key] is not None:
                patch_fields[field_key] = arguments[field_key]
        if "expires_at" in arguments:
            patch_fields["expires_at"] = _parse_optional_utc_iso(arguments.get("expires_at"))
        try:
            req = UpdateShareRequest(**patch_fields)
            share = pub_svc.update_managed_share(
                tenant_id=tenant,
                actor_id=principal.user_id,
                share_id=share_id,
                changes=req.model_dump(exclude_unset=True, exclude={"scopes"}),
                scopes=None if req.scopes is None else [s.model_dump() for s in req.scopes],
            )
            return {"action": action, "share": share_router._document(repo, share)}
        except LookupError as exc:
            raise McpToolExecutionError("public_share_not_found", "Public review share not found.") from exc
        except (ValidationError, ValueError) as exc:
            raise McpToolExecutionError("invalid_arguments", str(exc)) from exc

    if action == "revoke_share":
        try:
            share = pub_svc.revoke_managed_share(
                tenant_id=tenant,
                actor_id=principal.user_id,
                share_id=share_id,
            )
            return {"action": action, "share": share_router._document(repo, share)}
        except LookupError as exc:
            raise McpToolExecutionError("public_share_not_found", "Public review share not found.") from exc

    # rotate_share_secret
    try:
        share, secret = pub_svc.rotate_managed_share_secret(
            tenant_id=tenant,
            actor_id=principal.user_id,
            share_id=share_id,
        )
        share = share_router._persist_current_secret(repo, share, secret)
        doc = share_router._document(repo, share, share_router._share_url_for(repo, share, secret))
        return {"action": action, "share": doc}
    except LookupError as exc:
        raise McpToolExecutionError("public_share_not_found", "Public review share not found.") from exc
    except ValueError as exc:
        raise McpToolExecutionError("invalid_arguments", str(exc)) from exc


async def execute_review_board_action(
    *,
    arguments: dict[str, Any],
    context: McpAuthContext,
) -> dict[str, Any]:
    from app.modules.mcp import tools as mcp_tools
    from app.modules.mcp.tools import McpToolExecutionError

    action = str(arguments.get("action") or "").strip()
    if action not in REVIEW_BOARD_ACTIONS:
        raise McpToolExecutionError(
            "invalid_arguments",
            f"Unsupported action '{action}' for tool 'cam_review_board_action'.",
        )

    required_perm = (
        "public_review.resolve"
        if action in {"resolve_issue", "reopen_issue"}
        else "public_review.manage"
    )
    _require_review_board_permission(context.principal, required_perm)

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
                    "tool": "cam_review_board_action",
                    "action": action,
                    "workspace": "review-board",
                    "tenant_id": tenant,
                    "required_permission": required_perm,
                    "arguments_summary": sanitize_mcp_payload(canonical_payload),
                }

            def _commit() -> dict[str, Any]:
                return _run_review_board_mutation(
                    session,
                    tenant=tenant,
                    principal=principal,
                    action=action,
                    arguments=arguments,
                )

            gated = execute_mutation_gate(
                session,
                context=context,
                tool_name="cam_review_board_action",
                required_permission=required_perm,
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
                        action="mcp_review_board_mutation",
                        detail_json={
                            "credential_id": context.credential_id,
                            "tool": "cam_review_board_action",
                            "review_board_action": action,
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
        detail = exc.detail if isinstance(exc.detail, dict) else {}
        raise McpToolExecutionError(
            str(detail.get("code") or f"http_{exc.status_code}"),
            str(detail.get("message") or exc.detail or "Review Board action failed."),
        ) from exc
