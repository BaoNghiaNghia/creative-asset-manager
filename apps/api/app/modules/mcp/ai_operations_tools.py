from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any
import uuid

from fastapi import HTTPException

from app.core.config import get_settings
from app.modules.ai_operations import control_router as ai_control_router
from app.modules.ai_operations import router as ai_ops_router
from app.modules.ai_operations.controls import AiOperationsControlError, AiOperationsControlService
from app.modules.ai_operations.coverage import SearchCoverageSummaryService
from app.modules.ai_operations.pipeline import PipelineOperationsRepository
from app.modules.ai_operations.queries import AiOperationsRepository
from app.modules.ai_operations.schema import AiOperationsFilters
from app.modules.asset_details.router import bounded
from app.modules.auth_persistence.model import AuthAuditEventModel
from app.modules.authorization.principal import CurrentPrincipal
from app.modules.mcp.auth import McpAuthContext
from app.modules.mcp.etsy_spy_tools import sanitize_mcp_payload
from app.modules.mcp.mutation_gate import McpMutationGateError, execute_mutation_gate_async
from app.providers.ai.factory import build_ai_provider_registry

AI_OPERATIONS_DATASETS = (
    "summary",
    "jobs",
    "failures",
    "daily",
    "providers",
    "usage",
    "pipeline",
    "coverage",
    "configuration",
)

AI_OPERATIONS_ACTIONS = (
    "retry_job",
    "retry_jobs_by_error",
    "cancel_job",
)


def _require_ai_ops_permission(
    principal: CurrentPrincipal,
    permission_key: str,
    *,
    allowed_modules: frozenset[str] = frozenset({"operations", "queue", "branding-dna"}),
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
        and not allowed_modules.intersection(principal.navigation_modules)
    ):
        raise McpToolExecutionError(
            "navigation_access_required",
            f"MCP credential owner is not assigned a workspace module required for '{permission_key}'.",
            required_permission=permission_key,
        )


def ai_operations_tool_definitions(
    read_only_annotations: dict[str, Any],
) -> list[dict[str, Any]]:
    return [
        {
            "name": "cam_ai_operations_query",
            "description": (
                "Query Creative Asset Manager AI Operations & Processing Job Queue: "
                "summary, jobs (paginated processing/AI jobs with status & job_type filters), "
                "failures (grouped error hotspots), daily trends, providers, usage ledger, "
                "pipeline snapshot, Search V3 indexing coverage, and configuration/budget status."
            ),
            "annotations": read_only_annotations,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "dataset": {
                        "type": "string",
                        "enum": list(AI_OPERATIONS_DATASETS),
                        "default": "summary",
                        "description": "AI Operations / Job Queue dataset to inspect.",
                    },
                    "days": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 365,
                        "default": 30,
                        "description": "Lookback window in days (1..365) when range!='all'.",
                    },
                    "range": {
                        "type": "string",
                        "enum": ["window", "all"],
                        "default": "window",
                    },
                    "job_type": {
                        "type": "string",
                        "maxLength": 64,
                        "description": "Optional job_type filter for summary or jobs.",
                    },
                    "status": {
                        "type": "string",
                        "maxLength": 32,
                        "description": "Optional job status filter (e.g. 'failed', 'running', 'queued', 'pending', 'retrying', 'completed', 'cancelled', 'budget_blocked').",
                    },
                    "provider": {
                        "type": "string",
                        "maxLength": 100,
                    },
                    "model": {
                        "type": "string",
                        "maxLength": 255,
                    },
                    "processing_mode": {
                        "type": "string",
                        "enum": ["single", "batch"],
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
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "cam_ai_operations_action",
            "description": (
                "Execute authorized Processing Job Queue recovery actions: "
                "retry_job (single job_id, requires ai_jobs.retry), "
                "retry_jobs_by_error (bulk retry up to 200 failed jobs matching error_code, requires ai_jobs.retry), "
                "and cancel_job (single job_id, requires ai_jobs.cancel). "
                "Supports dry_run=true preview and idempotency_key."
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
                        "enum": list(AI_OPERATIONS_ACTIONS),
                    },
                    "job_id": {
                        "type": "string",
                        "maxLength": 64,
                        "description": "Target processing job ID for retry_job or cancel_job.",
                    },
                    "error_code": {
                        "type": "string",
                        "maxLength": 120,
                        "description": "Target error_code for retry_jobs_by_error.",
                    },
                    "job_type": {
                        "type": "string",
                        "maxLength": 64,
                        "description": "Optional job_type filter for retry_jobs_by_error.",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 200,
                        "default": 25,
                        "description": "Maximum failed jobs to retry for retry_jobs_by_error (1..200).",
                    },
                    "force": {
                        "type": "boolean",
                        "default": False,
                        "description": "Force retry on retry_job when eligible.",
                    },
                    "reason": {
                        "type": "string",
                        "maxLength": 240,
                        "default": "Triggered via CAM MCP",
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


def _build_filters(
    arguments: dict[str, Any],
    principal: CurrentPrincipal,
) -> AiOperationsFilters:
    from app.modules.mcp.tools import McpToolExecutionError, _clamp_int

    days = _clamp_int(arguments.get("days"), default=30, minimum=1, maximum=365, field_name="days")
    range_mode = str(arguments.get("range") or "window").strip()
    now = datetime.now(timezone.utc)
    start = (
        datetime(1970, 1, 1, tzinfo=timezone.utc)
        if range_mode == "all"
        else (now - timedelta(days=days))
    )
    status = str(arguments["status"]).strip() if arguments.get("status") else None
    if status and status not in ai_ops_router._VALID_STATUSES:
        raise McpToolExecutionError("invalid_arguments", f"Unsupported job status filter '{status}'.")
    mode = str(arguments["processing_mode"]).strip() if arguments.get("processing_mode") else None
    if mode and mode not in ai_ops_router._VALID_MODES:
        raise McpToolExecutionError("invalid_arguments", "processing_mode must be 'single' or 'batch'.")
    job_type = str(arguments["job_type"]).strip() if arguments.get("job_type") else None
    if job_type and job_type not in ai_ops_router._VALID_JOB_TYPES:
        raise McpToolExecutionError("invalid_arguments", f"Unsupported job_type filter '{job_type}'.")

    base = AiOperationsFilters(
        tenant_id=principal.active_tenant_id,
        from_at=start,
        to_at=now,
        provider=str(arguments["provider"]).strip() if arguments.get("provider") else None,
        model=str(arguments["model"]).strip() if arguments.get("model") else None,
        processing_mode=mode,
        metadata_profile=None,
        status=status,
        source_provider=None,
    )
    return replace(base, job_type=job_type) if job_type else base


async def execute_ai_operations_query(
    arguments: dict[str, Any],
    principal: CurrentPrincipal,
) -> dict[str, Any]:
    from app.modules.mcp import tools as mcp_tools
    from app.modules.mcp.tools import McpToolExecutionError, _clamp_int, _to_plain

    dataset = str(arguments.get("dataset") or "summary").strip()
    if dataset not in AI_OPERATIONS_DATASETS:
        raise McpToolExecutionError(
            "invalid_arguments",
            f"Unsupported AI Operations dataset '{dataset}'.",
        )

    allowed_mods = (
        frozenset({"operations", "queue"})
        if dataset == "jobs"
        else frozenset({"operations", "queue", "branding-dna"})
    )
    _require_ai_ops_permission(principal, "ai_operations.read", allowed_modules=allowed_mods)

    tenant = principal.active_tenant_id
    page = _clamp_int(arguments.get("page"), default=1, minimum=1, maximum=1000, field_name="page")
    page_size = _clamp_int(
        arguments.get("page_size"), default=25, minimum=1, maximum=100, field_name="page_size"
    )

    if dataset == "configuration":
        settings = get_settings()
        registry = build_ai_provider_registry(settings, session_factory=mcp_tools.SessionLocal)
        try:
            with mcp_tools.SessionLocal() as session:
                svc = AiOperationsControlService(
                    session,
                    settings,
                    registry,
                    ai_control_router._cache(),
                )
                doc = dict(svc.configuration(tenant, platform_admin=False))
                session.commit()
        finally:
            await registry.aclose()
        if "ai_budget.read" not in principal.effective_permissions:
            doc["budget"] = None
        return bounded({"dataset": "configuration", "configuration": sanitize_mcp_payload(_to_plain(doc))})

    filters = _build_filters(arguments, principal)
    with mcp_tools.SessionLocal() as session:
        repo = AiOperationsRepository(session)
        if dataset == "summary":
            return bounded({"dataset": "summary", **_to_plain(repo.summary(filters))})
        if dataset == "jobs":
            return bounded(
                {"dataset": "jobs", **_to_plain(repo.jobs(filters, page=page, page_size=page_size))}
            )
        if dataset == "failures":
            return bounded(
                {
                    "dataset": "failures",
                    "period": {"from": filters.from_at.isoformat(), "to": filters.to_at.isoformat()},
                    "items": _to_plain(repo.failures(filters)),
                }
            )
        if dataset == "daily":
            return bounded(
                {
                    "dataset": "daily",
                    "period": {"from": filters.from_at.isoformat(), "to": filters.to_at.isoformat()},
                    "items": _to_plain(repo.daily(filters)),
                }
            )
        if dataset == "providers":
            return bounded(
                {
                    "dataset": "providers",
                    "period": {"from": filters.from_at.isoformat(), "to": filters.to_at.isoformat()},
                    "items": _to_plain(repo.providers(filters)),
                }
            )
        if dataset == "usage":
            return bounded(
                {"dataset": "usage", **_to_plain(repo.usage(filters, page=page, page_size=page_size))}
            )
        if dataset == "pipeline":
            snap = PipelineOperationsRepository(session).snapshot(
                tenant,
                recent_page=page,
                recent_page_size=page_size,
                include_recent=True,
                include_attempts=False,
            )
            return bounded({"dataset": "pipeline", **_to_plain(snap)})

        # coverage
        cov = SearchCoverageSummaryService(
            session,
            projection_version=ai_ops_router._projection_version(),
        ).summary(tenant_id=tenant)
        return bounded({"dataset": "coverage", **_to_plain(cov)})


async def execute_ai_operations_action(
    *,
    arguments: dict[str, Any],
    context: McpAuthContext,
) -> dict[str, Any]:
    from app.modules.mcp import tools as mcp_tools
    from app.modules.mcp.tools import McpToolExecutionError, _clamp_int, _to_plain

    action = str(arguments.get("action") or "").strip()
    if action not in AI_OPERATIONS_ACTIONS:
        raise McpToolExecutionError(
            "invalid_arguments",
            f"Unsupported action '{action}' for tool 'cam_ai_operations_action'.",
        )

    required_perm = "ai_jobs.cancel" if action == "cancel_job" else "ai_jobs.retry"
    _require_ai_ops_permission(
        context.principal,
        required_perm,
        allowed_modules=frozenset({"operations", "queue"}),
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
    reason = str(arguments.get("reason") or "Triggered via CAM MCP").strip()[:240] or "Triggered via CAM MCP"

    try:
        with mcp_tools.SessionLocal() as session:

            def _preview() -> dict[str, Any]:
                return {
                    "tool": "cam_ai_operations_action",
                    "action": action,
                    "workspace": "operations",
                    "tenant_id": tenant,
                    "required_permission": required_perm,
                    "arguments_summary": sanitize_mcp_payload(canonical_payload),
                }

            async def _commit() -> dict[str, Any]:
                settings = get_settings()
                registry = build_ai_provider_registry(settings, session_factory=mcp_tools.SessionLocal)
                try:
                    svc = AiOperationsControlService(
                        session,
                        settings,
                        registry,
                        ai_control_router._cache(),
                    )
                    if action == "retry_job":
                        job_id = str(arguments.get("job_id") or "").strip()
                        if not job_id:
                            raise McpToolExecutionError("invalid_arguments", "'job_id' is required for retry_job.")
                        job, outcome = svc.retry_job(
                            tenant,
                            job_id,
                            actor_id=principal.user_id,
                            reason=reason,
                            force=bool(arguments.get("force", False)),
                        )
                        return {"action": action, "outcome": outcome, "job": _to_plain(job)}

                    if action == "cancel_job":
                        job_id = str(arguments.get("job_id") or "").strip()
                        if not job_id:
                            raise McpToolExecutionError("invalid_arguments", "'job_id' is required for cancel_job.")
                        job, outcome = svc.cancel_job(
                            tenant,
                            job_id,
                            actor_id=principal.user_id,
                            reason=reason,
                        )
                        return {"action": action, "outcome": outcome, "job": _to_plain(job)}

                    # retry_jobs_by_error
                    err_code = str(arguments.get("error_code") or "").strip()
                    if not err_code:
                        raise McpToolExecutionError(
                            "invalid_arguments",
                            "'error_code' is required for retry_jobs_by_error.",
                        )
                    limit = _clamp_int(
                        arguments.get("limit"), default=25, minimum=1, maximum=200, field_name="limit"
                    )
                    jtype = str(arguments["job_type"]).strip() if arguments.get("job_type") else None
                    res = svc.retry_jobs_by_error_code(
                        tenant,
                        err_code,
                        actor_id=principal.user_id,
                        reason=reason,
                        limit=limit,
                        job_type=jtype,
                    )
                    return {"action": action, **_to_plain(res)}
                except AiOperationsControlError as exc:
                    raise McpToolExecutionError(exc.code, str(exc)) from exc
                finally:
                    await registry.aclose()

            gated = await execute_mutation_gate_async(
                session,
                context=context,
                tool_name="cam_ai_operations_action",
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
                        action="mcp_ai_operations_mutation",
                        detail_json={
                            "credential_id": context.credential_id,
                            "tool": "cam_ai_operations_action",
                            "ai_operations_action": action,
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
            str(detail.get("message") or exc.detail or "AI Operations action failed."),
        ) from exc
