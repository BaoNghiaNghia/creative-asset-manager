from __future__ import annotations

from typing import Any
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.asset_details.router import bounded, iso, source_provider
from app.modules.assets.model import (
    AssetModel,
    AssetSourceLinkModel,
    ExternalSourceModel,
    SourceAssetModel,
)
from app.modules.auth_persistence.model import AuthAuditEventModel
from app.modules.authorization.folder_scope import ViewerFolderScopeService
from app.modules.authorization.principal import CurrentPrincipal, is_pure_viewer
from app.modules.explorer.folder_notes import (
    FOLDER_NOTE_MAX_LENGTH,
    FolderNoteModel,
    product_folder_kind,
)
from app.modules.mcp.auth import McpAuthContext
from app.modules.mcp.etsy_spy_tools import sanitize_mcp_payload
from app.modules.mcp.mutation_gate import McpMutationGateError, execute_mutation_gate_async
from app.modules.metadata.asset_service import AssetMetadataService
from app.modules.metadata.repository import AssetMetadataRepository
from app.modules.tag.repository import TagRepository
from app.modules.tag.service import TagService, UnknownTagError

EXPLORER_ACTION_ANNOTATIONS: dict[str, Any] = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": False,
    "openWorldHint": False,
}

EXPLORER_ASSET_ACTIONS = (
    "assign_tags",
    "remove_tags",
    "set_tags",
    "set_rating",
    "update_folder_note",
)


def _require_assets_module(principal: CurrentPrincipal) -> None:
    from app.modules.mcp.tools import McpToolExecutionError

    if (
        not principal.platform_admin
        and principal.navigation_modules is not None
        and "assets" not in principal.navigation_modules
    ):
        raise McpToolExecutionError(
            "navigation_access_required",
            "MCP credential owner is not assigned the 'assets' (Asset Explorer) workspace module.",
            required_permission="assets.manage",
        )


def explorer_action_tool_definitions() -> list[dict[str, Any]]:
    return [
        {
            "name": "cam_explorer_asset_action",
            "description": (
                "Execute Asset Explorer organization and curation mutations for the active CAM "
                "tenant: assign, remove, or replace catalog tags on up to 50 assets, set or clear "
                "1–5 star asset ratings, and create/update/clear Markdown folder notes on Explorer "
                "folders (enforcing ViewerFolderScopeService). Requires an MCP key with "
                "allow_mutations=true and assets.manage."
            ),
            "annotations": EXPLORER_ACTION_ANNOTATIONS,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": list(EXPLORER_ASSET_ACTIONS),
                        "description": "Which Asset Explorer curation operation to execute.",
                    },
                    "asset_id": {
                        "type": "string",
                        "maxLength": 64,
                        "description": "Single CAM internal asset_id target.",
                    },
                    "asset_ids": {
                        "type": "array",
                        "items": {"type": "string", "maxLength": 64},
                        "maxItems": 50,
                        "description": "Up to 50 CAM internal asset_ids to tag or rate.",
                    },
                    "external_source_id": {
                        "type": "string",
                        "maxLength": 64,
                        "description": "Connected source UUID (required when targeting external_asset_id/external_asset_ids or update_folder_note).",
                    },
                    "external_asset_id": {
                        "type": "string",
                        "maxLength": 256,
                        "description": "Single provider item ID within external_source_id.",
                    },
                    "external_asset_ids": {
                        "type": "array",
                        "items": {"type": "string", "maxLength": 256},
                        "maxItems": 50,
                        "description": "Up to 50 provider item IDs within external_source_id.",
                    },
                    "tag_id": {
                        "type": "string",
                        "maxLength": 80,
                        "description": "Single system tag ID from cam_list_tags.",
                    },
                    "tag_ids": {
                        "type": "array",
                        "items": {"type": "string", "maxLength": 80},
                        "maxItems": 30,
                        "description": "Tag IDs to assign, remove, or set (from cam_list_tags).",
                    },
                    "rating": {
                        "type": ["integer", "null"],
                        "minimum": 1,
                        "maximum": 5,
                        "description": "Star rating 1..5, or null to clear rating (for set_rating).",
                    },
                    "folder_id": {
                        "type": "string",
                        "maxLength": 256,
                        "description": "Provider folder external_asset_id for update_folder_note.",
                    },
                    "content_markdown": {
                        "type": "string",
                        "maxLength": FOLDER_NOTE_MAX_LENGTH,
                        "description": "Markdown text for update_folder_note (empty string deletes the note).",
                    },
                    "idempotency_key": {
                        "type": "string",
                        "maxLength": 255,
                        "description": "Optional idempotency key (<= 255 chars) to safely replay without duplicating side effects.",
                    },
                    "dry_run": {
                        "type": "boolean",
                        "default": False,
                        "description": "When true, validates permissions/scope and returns a non-mutating preview.",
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


def _resolve_target_source_items(
    session: Session,
    *,
    tenant: str,
    principal: CurrentPrincipal,
    arguments: dict[str, Any],
) -> tuple[dict[str, list[str]], list[dict[str, Any]]]:
    """Return ({provider: [external_asset_id, ...]}, target_descriptors) after folder-scope checks."""
    from app.modules.mcp.tools import McpToolExecutionError

    raw_aids: list[str] = []
    if arguments.get("asset_id"):
        raw_aids.append(str(arguments["asset_id"]).strip())
    for item in arguments.get("asset_ids") or []:
        if str(item).strip():
            raw_aids.append(str(item).strip())
    unique_aids = list(dict.fromkeys(a for a in raw_aids if a))

    ext_src_id = str(arguments.get("external_source_id") or "").strip()
    raw_ext_ids: list[str] = []
    if arguments.get("external_asset_id"):
        raw_ext_ids.append(str(arguments["external_asset_id"]).strip())
    for item in arguments.get("external_asset_ids") or []:
        if str(item).strip():
            raw_ext_ids.append(str(item).strip())
    unique_ext_ids = list(dict.fromkeys(e for e in raw_ext_ids if e))

    if raw_ext_ids and not ext_src_id:
        raise McpToolExecutionError(
            "invalid_arguments",
            "'external_source_id' is required when using 'external_asset_id' or 'external_asset_ids'.",
        )
    total = len(unique_aids) + len(unique_ext_ids)
    if total == 0:
        raise McpToolExecutionError(
            "invalid_arguments",
            "Provide 'asset_id'/'asset_ids' or 'external_source_id' + 'external_asset_id'/'external_asset_ids'.",
        )
    if total > 50:
        raise McpToolExecutionError(
            "invalid_arguments",
            "Batch size cannot exceed 50 target assets per action.",
        )

    scope_service = ViewerFolderScopeService(session)
    by_provider: dict[str, list[str]] = {}
    descriptors: list[dict[str, Any]] = []

    if unique_aids:
        found_assets = {
            row.id: row
            for row in session.scalars(
                select(AssetModel).where(
                    AssetModel.tenant_id == tenant,
                    AssetModel.id.in_(unique_aids),
                )
            )
        }
        missing = [aid for aid in unique_aids if aid not in found_assets]
        if missing:
            raise McpToolExecutionError(
                "asset_not_found",
                f"Asset(s) not found in active workspace: {', '.join(missing[:5])}.",
            )
        links = session.execute(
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
                AssetSourceLinkModel.asset_id.in_(unique_aids),
                SourceAssetModel.tenant_id == tenant,
                ExternalSourceModel.tenant_id == tenant,
                SourceAssetModel.deleted_at.is_(None),
            )
            .order_by(SourceAssetModel.created_at.asc())
        ).all()
        by_aid: dict[str, list[tuple[SourceAssetModel, ExternalSourceModel]]] = {}
        for aid, src_asset, ext_source in links:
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
                by_aid.setdefault(str(aid), []).append((src_asset, ext_source))

        for aid in unique_aids:
            pairs = by_aid.get(aid, [])
            if not pairs:
                if is_pure_viewer(principal):
                    raise McpToolExecutionError(
                        "viewer_folder_scope_denied",
                        f"Asset '{aid}' is outside the permitted viewer folder scope.",
                    )
                raise McpToolExecutionError(
                    "source_link_required",
                    f"Asset '{aid}' has no active Explorer source item for metadata tagging/rating.",
                )
            for src_asset, ext_source in pairs:
                prov = source_provider(ext_source.source_type)
                bucket = by_provider.setdefault(prov, [])
                if src_asset.external_asset_id not in bucket:
                    bucket.append(src_asset.external_asset_id)
                descriptors.append(
                    {
                        "asset_id": aid,
                        "external_source_id": ext_source.id,
                        "external_asset_id": src_asset.external_asset_id,
                        "provider": prov,
                    }
                )

    if unique_ext_ids:
        ext_source = session.scalar(
            select(ExternalSourceModel).where(
                ExternalSourceModel.tenant_id == tenant,
                ExternalSourceModel.id == ext_src_id,
            )
        )
        if ext_source is None:
            raise McpToolExecutionError("source_not_found", "External source was not found.")
        access = scope_service.access(
            tenant_id=tenant,
            membership_id=principal.membership_id,
            roles=principal.effective_roles,
            external_source_id=ext_source.id,
        )
        prov = source_provider(ext_source.source_type)
        src_rows = {
            row.external_asset_id: row
            for row in session.scalars(
                select(SourceAssetModel).where(
                    SourceAssetModel.tenant_id == tenant,
                    SourceAssetModel.external_source_id == ext_source.id,
                    SourceAssetModel.external_asset_id.in_(unique_ext_ids),
                    SourceAssetModel.deleted_at.is_(None),
                )
            )
        }
        for ext_item_id in unique_ext_ids:
            if ext_item_id not in src_rows:
                raise McpToolExecutionError(
                    "asset_not_found",
                    f"Source item '{ext_item_id}' was not found in source '{ext_source.id}'.",
                )
            if access.restricted and not scope_service.allows_external_asset(
                tenant_id=tenant,
                access=access,
                external_asset_id=ext_item_id,
            ):
                raise McpToolExecutionError(
                    "viewer_folder_scope_denied",
                    f"Source item '{ext_item_id}' is outside the permitted viewer folder scope.",
                )
            bucket = by_provider.setdefault(prov, [])
            if ext_item_id not in bucket:
                bucket.append(ext_item_id)
            descriptors.append(
                {
                    "asset_id": None,
                    "external_source_id": ext_source.id,
                    "external_asset_id": ext_item_id,
                    "provider": prov,
                }
            )

    return by_provider, descriptors


def _collect_tag_ids(arguments: dict[str, Any], *, allow_empty: bool = False) -> list[str]:
    from app.modules.mcp.tools import McpToolExecutionError

    raw: list[str] = []
    if arguments.get("tag_id"):
        raw.append(str(arguments["tag_id"]).strip())
    if isinstance(arguments.get("tag_ids"), list):
        for t in arguments["tag_ids"]:
            if str(t).strip():
                raw.append(str(t).strip())
    unique = list(dict.fromkeys(t for t in raw if t))
    if not unique and not allow_empty:
        raise McpToolExecutionError(
            "invalid_arguments",
            "Provide at least one tag ID in 'tag_id' or 'tag_ids'.",
        )
    if len(unique) > 30:
        raise McpToolExecutionError("invalid_arguments", "Cannot specify more than 30 tag IDs.")
    return unique


def _resolve_indexed_note_owner(
    session: Session,
    *,
    tenant: str,
    ext_source: ExternalSourceModel,
    folder_id: str,
) -> tuple[str, str | None]:
    """Walk indexed folder ancestors to find nearest Amazon/Etsy product folder owner if any."""
    folder_rows = {
        row.external_asset_id: row
        for row in session.scalars(
            select(SourceAssetModel).where(
                SourceAssetModel.tenant_id == tenant,
                SourceAssetModel.external_source_id == ext_source.id,
                SourceAssetModel.is_folder.is_(True),
                SourceAssetModel.deleted_at.is_(None),
            )
        )
    }
    meta = ext_source.source_metadata if isinstance(ext_source.source_metadata, dict) else {}
    root_id = str(meta.get("root_folder_id") or meta.get("folder_id") or "root")
    if folder_id != root_id and folder_id not in folder_rows:
        from app.modules.mcp.tools import McpToolExecutionError

        raise McpToolExecutionError(
            "folder_not_found",
            f"Indexed folder '{folder_id}' was not found in source '{ext_source.id}'.",
        )

    cur_id: str | None = folder_id
    visited: set[str] = set()
    for _ in range(64):
        if not cur_id or cur_id in visited:
            break
        visited.add(cur_id)
        row = folder_rows.get(cur_id)
        if row is None:
            break
        kind = product_folder_kind(row.filename or "")
        if kind:
            return row.external_asset_id, kind
        cur_id = row.parent_external_id
    return folder_id, None


def _run_explorer_action(
    session: Session,
    *,
    tenant: str,
    principal: CurrentPrincipal,
    action: str,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    from app.modules.mcp.tools import McpToolExecutionError

    if action == "update_folder_note":
        ext_src_id = str(arguments.get("external_source_id") or "").strip()
        folder_id = str(arguments.get("folder_id") or "").strip()
        if not ext_src_id or not folder_id:
            raise McpToolExecutionError(
                "invalid_arguments",
                "'external_source_id' and 'folder_id' are required for update_folder_note.",
            )
        if "content_markdown" not in arguments or not isinstance(arguments.get("content_markdown"), str):
            raise McpToolExecutionError(
                "invalid_arguments",
                "'content_markdown' (string) is required for update_folder_note.",
            )
        content = arguments["content_markdown"]
        if len(content) > FOLDER_NOTE_MAX_LENGTH:
            raise McpToolExecutionError(
                "invalid_arguments",
                f"'content_markdown' cannot exceed {FOLDER_NOTE_MAX_LENGTH} characters.",
            )

        ext_source = session.scalar(
            select(ExternalSourceModel).where(
                ExternalSourceModel.tenant_id == tenant,
                ExternalSourceModel.id == ext_src_id,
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
        if access.restricted and not scope_service.allows_external_asset(
            tenant_id=tenant,
            access=access,
            external_asset_id=folder_id,
        ):
            raise McpToolExecutionError(
                "viewer_folder_scope_denied",
                "Requested folder is outside the permitted viewer folder scope.",
            )

        owner_id, prod_kind = _resolve_indexed_note_owner(
            session, tenant=tenant, ext_source=ext_source, folder_id=folder_id
        )
        note = session.scalar(
            select(FolderNoteModel).where(
                FolderNoteModel.tenant_id == tenant,
                FolderNoteModel.external_source_id == ext_source.id,
                FolderNoteModel.folder_external_id == owner_id,
            )
        )
        if not content.strip():
            deleted = False
            if note is not None:
                session.delete(note)
                session.flush()
                deleted = True
            return {
                "action": action,
                "workspace": "assets",
                "external_source_id": ext_source.id,
                "requested_folder_id": folder_id,
                "owner_folder_id": owner_id,
                "product_folder_kind": prod_kind,
                "deleted": deleted,
                "folder_note": None,
            }

        actor = principal.user_id or principal.actor_id
        if note is None:
            note = FolderNoteModel(
                tenant_id=tenant,
                external_source_id=ext_source.id,
                folder_external_id=owner_id,
                content_markdown=content,
                updated_by=actor,
            )
            session.add(note)
        else:
            note.content_markdown = content
            note.updated_by = actor
        session.flush()
        return {
            "action": action,
            "workspace": "assets",
            "external_source_id": ext_source.id,
            "requested_folder_id": folder_id,
            "owner_folder_id": owner_id,
            "product_folder_kind": prod_kind,
            "deleted": False,
            "folder_note": {
                "folder_external_id": note.folder_external_id,
                "content_markdown": bounded(note.content_markdown),
                "updated_by": note.updated_by,
                "updated_at": iso(note.updated_at),
            },
        }

    by_provider, descriptors = _resolve_target_source_items(
        session, tenant=tenant, principal=principal, arguments=arguments
    )
    meta_service = AssetMetadataService(session)
    meta_repo = AssetMetadataRepository(session)
    tag_repo = TagRepository(session)

    if action == "set_rating":
        if "rating" not in arguments:
            raise McpToolExecutionError(
                "invalid_arguments",
                "'rating' (integer 1..5 or null) is required for set_rating.",
            )
        rating_val = arguments.get("rating")
        if rating_val is not None and (
            isinstance(rating_val, bool) or not isinstance(rating_val, int) or not 1 <= rating_val <= 5
        ):
            raise McpToolExecutionError(
                "invalid_arguments",
                "'rating' must be an integer from 1 to 5, or null to clear.",
            )
        updated_items = []
        for prov, item_ids in by_provider.items():
            res = meta_service.set_rating(tenant, prov, item_ids, rating_val)
            updated_items.extend([r.model_dump(mode="json") for r in res])
        return bounded(
            {
                "action": action,
                "workspace": "assets",
                "rating": rating_val,
                "targets": descriptors,
                "items": updated_items,
            }
        )

    if action == "assign_tags":
        tag_ids = _collect_tag_ids(arguments, allow_empty=False)
        tag_service = TagService(session)
        updated_map: dict[tuple[str, str], dict[str, Any]] = {}
        try:
            for prov, item_ids in by_provider.items():
                for tid in tag_ids:
                    res = tag_service.assign(tenant, item_ids, tid, prov)
                    for r in res:
                        updated_map[(prov, r.item_id)] = r.model_dump(mode="json")
        except UnknownTagError as exc:
            raise McpToolExecutionError("unknown_tag", str(exc)) from exc
        return bounded(
            {
                "action": action,
                "workspace": "assets",
                "tag_ids": tag_ids,
                "targets": descriptors,
                "items": list(updated_map.values()),
            }
        )

    if action == "remove_tags":
        remove_set = set(_collect_tag_ids(arguments, allow_empty=False))
        updated_items = []
        for prov, item_ids in by_provider.items():
            for item_id in item_ids:
                meta = meta_repo.get_or_create(tenant, prov, item_id)
                meta.tags = [t for t in meta.tags if t.id not in remove_set]
            session.flush()
            listed = meta_service.list(tenant, prov, item_ids, processing_tenant_id=tenant)
            updated_items.extend([r.model_dump(mode="json") for r in listed])
        return bounded(
            {
                "action": action,
                "workspace": "assets",
                "removed_tag_ids": sorted(remove_set),
                "targets": descriptors,
                "items": updated_items,
            }
        )

    # set_tags
    tag_ids = _collect_tag_ids(arguments, allow_empty=True)
    resolved_tags = []
    seen_groups: set[str] = set()
    for tid in tag_ids:
        tag_obj = tag_repo.get(tid)
        if tag_obj is None:
            raise McpToolExecutionError("unknown_tag", f"Unknown tag: {tid}")
        if tag_obj.group_key:
            if tag_obj.group_key in seen_groups:
                resolved_tags = [t for t in resolved_tags if t.group_key != tag_obj.group_key]
            seen_groups.add(tag_obj.group_key)
        resolved_tags.append(tag_obj)

    updated_items = []
    for prov, item_ids in by_provider.items():
        for item_id in item_ids:
            meta = meta_repo.get_or_create(tenant, prov, item_id)
            meta.tags = list(resolved_tags)
        session.flush()
        listed = meta_service.list(tenant, prov, item_ids, processing_tenant_id=tenant)
        updated_items.extend([r.model_dump(mode="json") for r in listed])
    return bounded(
        {
            "action": action,
            "workspace": "assets",
            "tag_ids": [t.id for t in resolved_tags],
            "targets": descriptors,
            "items": updated_items,
        }
    )


async def execute_explorer_asset_action(
    *,
    arguments: dict[str, Any],
    context: McpAuthContext,
) -> dict[str, Any]:
    from app.modules.mcp import tools as mcp_tools
    from app.modules.mcp.tools import McpToolExecutionError

    _require_assets_module(context.principal)
    action = str(arguments.get("action") or "").strip()
    if action not in EXPLORER_ASSET_ACTIONS:
        raise McpToolExecutionError(
            "invalid_arguments",
            f"Unsupported action '{action}' for tool 'cam_explorer_asset_action'.",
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
                    "tool": "cam_explorer_asset_action",
                    "action": action,
                    "workspace": "assets",
                    "tenant_id": tenant,
                    "required_permission": "assets.manage",
                    "arguments_summary": sanitize_mcp_payload(canonical_payload),
                }

            def _commit() -> dict[str, Any]:
                return _run_explorer_action(
                    session,
                    tenant=tenant,
                    principal=principal,
                    action=action,
                    arguments=arguments,
                )

            gated = await execute_mutation_gate_async(
                session,
                context=context,
                tool_name="cam_explorer_asset_action",
                required_permission="assets.manage",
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
                        action="mcp_explorer_mutation",
                        detail_json={
                            "credential_id": context.credential_id,
                            "tool": "cam_explorer_asset_action",
                            "explorer_action": action,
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
