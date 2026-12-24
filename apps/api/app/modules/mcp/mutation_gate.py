from __future__ import annotations

from collections.abc import Awaitable, Callable
import hashlib
import inspect
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.mcp.auth import McpAuthContext
from app.modules.mcp.model import McpIdempotencyRecordModel


class McpMutationGateError(Exception):
    def __init__(self, code: str, message: str, *, status_code: int = 403):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def _canonical_payload_hash(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def execute_mutation_gate(
    session: Session,
    *,
    context: McpAuthContext,
    tool_name: str,
    required_permission: str,
    idempotency_key: str | None,
    confirmed: bool,
    payload: dict[str, Any],
    preview_fn: Callable[[], dict[str, Any]],
    commit_fn: Callable[[], dict[str, Any]],
) -> dict[str, Any]:
    """Three-layer mutation safety gate reserved for Phase 2 write tools."""
    if not context.allow_mutations:
        raise McpMutationGateError(
            "mutations_disabled",
            "This MCP credential is read-only (allow_mutations=false).",
            status_code=403,
        )
    if required_permission not in context.principal.effective_permissions:
        raise McpMutationGateError(
            "permission_required",
            f"Required permission '{required_permission}' is not granted on this MCP credential.",
            status_code=403,
        )

    normalized_idem = (idempotency_key or "").strip()
    if not normalized_idem or len(normalized_idem) > 255:
        raise McpMutationGateError(
            "idempotency_key_required",
            "A non-empty idempotency_key (<= 255 chars) is required for MCP mutations.",
            status_code=422,
        )

    request_hash = _canonical_payload_hash(payload)
    existing = session.scalar(
        select(McpIdempotencyRecordModel).where(
            McpIdempotencyRecordModel.tenant_id == context.tenant_id,
            McpIdempotencyRecordModel.credential_id == context.credential_id,
            McpIdempotencyRecordModel.tool_name == tool_name,
            McpIdempotencyRecordModel.idempotency_key == normalized_idem,
        )
    )
    if existing is not None:
        if existing.request_hash != request_hash:
            raise McpMutationGateError(
                "idempotency_conflict",
                "idempotency_key was already used with a different mutation payload.",
                status_code=409,
            )
        return {
            "status": "committed",
            "idempotent_replay": True,
            "result": existing.response_json,
        }

    if not confirmed:
        return {
            "status": "preview_confirmation_required",
            "idempotent_replay": False,
            "preview": preview_fn(),
        }

    committed_result = commit_fn()
    record = McpIdempotencyRecordModel(
        tenant_id=context.tenant_id,
        credential_id=context.credential_id,
        tool_name=tool_name,
        idempotency_key=normalized_idem,
        request_hash=request_hash,
        response_json=committed_result,
    )
    session.add(record)
    session.flush()
    return {
        "status": "committed",
        "idempotent_replay": False,
        "result": committed_result,
    }


async def execute_mutation_gate_async(
    session: Session,
    *,
    context: McpAuthContext,
    tool_name: str,
    required_permission: str,
    extra_permissions: tuple[str, ...] = (),
    idempotency_key: str | None,
    confirmed: bool,
    payload: dict[str, Any],
    preview_fn: Callable[[], dict[str, Any] | Awaitable[dict[str, Any]]],
    commit_fn: Callable[[], dict[str, Any] | Awaitable[dict[str, Any]]],
) -> dict[str, Any]:
    """Async variant of the three-layer MCP mutation safety gate."""
    if not context.allow_mutations:
        raise McpMutationGateError(
            "mutations_disabled",
            "This MCP credential is read-only (allow_mutations=false). Mint a key with GatorHats action scopes enabled in /settings/mcp.",
            status_code=403,
        )
    for perm in (required_permission, *extra_permissions):
        if perm not in context.principal.effective_permissions:
            raise McpMutationGateError(
                "permission_required",
                f"Required permission '{perm}' is not granted on this MCP credential.",
                status_code=403,
            )

    normalized_idem = (idempotency_key or "").strip()
    if not normalized_idem or len(normalized_idem) > 255:
        raise McpMutationGateError(
            "idempotency_key_required",
            "A non-empty idempotency_key (<= 255 chars) is required for MCP mutations.",
            status_code=422,
        )

    request_hash = _canonical_payload_hash(payload)
    existing = session.scalar(
        select(McpIdempotencyRecordModel).where(
            McpIdempotencyRecordModel.tenant_id == context.tenant_id,
            McpIdempotencyRecordModel.credential_id == context.credential_id,
            McpIdempotencyRecordModel.tool_name == tool_name,
            McpIdempotencyRecordModel.idempotency_key == normalized_idem,
        )
    )
    if existing is not None:
        if existing.request_hash != request_hash:
            raise McpMutationGateError(
                "idempotency_conflict",
                "idempotency_key was already used with a different mutation payload.",
                status_code=409,
            )
        return {
            "status": "committed",
            "idempotent_replay": True,
            "result": existing.response_json,
        }

    if not confirmed:
        maybe_preview = preview_fn()
        preview_val = await maybe_preview if inspect.isawaitable(maybe_preview) else maybe_preview
        return {
            "status": "preview_confirmation_required",
            "idempotent_replay": False,
            "preview": preview_val,
        }

    maybe_committed = commit_fn()
    committed_result = (
        await maybe_committed if inspect.isawaitable(maybe_committed) else maybe_committed
    )
    record = McpIdempotencyRecordModel(
        tenant_id=context.tenant_id,
        credential_id=context.credential_id,
        tool_name=tool_name,
        idempotency_key=normalized_idem,
        request_hash=request_hash,
        response_json=committed_result,
    )
    session.add(record)
    session.flush()
    return {
        "status": "committed",
        "idempotent_replay": False,
        "result": committed_result,
    }
