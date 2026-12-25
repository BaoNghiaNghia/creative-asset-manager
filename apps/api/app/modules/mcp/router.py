from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import select
from starlette.background import BackgroundTask

from app.core.config import get_settings
from app.domain.providers.contracts import OpenStoredAssetInput, StorageProviderError
from app.modules.assets.model import AssetModel
from app.modules.authorization.principal import (
    CurrentPrincipal,
    require_all_permissions,
    require_permission,
)
from app.modules.mcp import auth as mcp_auth
from app.modules.mcp.auth import authenticate_mcp_request
from app.modules.mcp.management import management_router
from app.modules.mcp.protocol import (
    DEFAULT_PROTOCOL_VERSION,
    SUPPORTED_PROTOCOL_VERSIONS,
    dispatch_jsonrpc_message,
    jsonrpc_error,
)
from app.modules.realistic_review_ugc import typography_router
from app.modules.realistic_review_ugc.colorways import PRODUCTS_STAGE1_SELECTED_ROOT
from app.modules.realistic_review_ugc.model import (
    RrugcColorwayJobModel,
    RrugcImageOutputVersionModel,
    RrugcKeywordVolumeModel,
    RrugcSourcePlanModel,
)
from app.modules.realistic_review_ugc.typography_output_history import HISTORY_STAGE
from app.modules.storage.model import AssetStorageObjectModel
from app.modules.storage.provider_factory import build_managed_storage_provider
from app.modules.video_generation.model import (
    VideoGenerationReferenceModel,
    VideoGenerationRunModel,
)
from app.providers.storage.unconfigured import UnconfiguredAssetStorageProvider

router = APIRouter(prefix="/api/v1", tags=["mcp"])
router.include_router(management_router)

MAX_MCP_PAYLOAD_BYTES = 262_144  # 256 KiB (read-only keys)
MAX_MCP_MUTATION_PAYLOAD_BYTES = 22 * 1024 * 1024  # 22 MiB (mutation keys)

_TYPO_HISTORY_READ = require_all_permissions(
    "realistic_review_ugc.read",
    "typography_reference.read",
)
_GATOR_READ = require_permission("realistic_review_ugc.read")


def _ensure_enabled():
    settings = get_settings()
    if not settings.CAM_MCP_ENABLED:
        raise HTTPException(status_code=404, detail="Not Found")
    return settings


def _method_not_allowed() -> JSONResponse:
    _ensure_enabled()
    return JSONResponse(
        status_code=405,
        content={
            "detail": {
                "code": "method_not_allowed",
                "message": "CAM MCP uses Stateless Streamable HTTP; send JSON-RPC 2.0 requests via POST /api/v1/mcp.",
            }
        },
        headers={"Allow": "POST", "Cache-Control": "no-store"},
    )


@router.get("/mcp", include_in_schema=False)
async def mcp_get_not_allowed() -> JSONResponse:
    return _method_not_allowed()


@router.delete("/mcp", include_in_schema=False)
async def mcp_delete_not_allowed() -> JSONResponse:
    return _method_not_allowed()


@router.get(
    "/realistic-review-ugc/typography/history/{keyword_id}/outputs/{version}",
    include_in_schema=False,
)
async def get_typography_v2_history_output(
    keyword_id: str,
    version: int,
    principal: CurrentPrincipal = Depends(_TYPO_HISTORY_READ),
) -> StreamingResponse:
    tenant = principal.active_tenant_id
    if not typography_router._tenant_can_use_v2(tenant):
        raise HTTPException(
            status_code=404,
            detail={"code": "typography_v2_disabled", "message": "Typography V2 is not enabled."},
        )
    with mcp_auth.SessionLocal() as session:
        kw_exists = session.scalar(
            select(RrugcKeywordVolumeModel.id).where(
                RrugcKeywordVolumeModel.tenant_id == tenant,
                RrugcKeywordVolumeModel.id == keyword_id,
            )
        )
        if kw_exists is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "typography_history_unavailable", "message": "Keyword unavailable."},
            )
        row = session.scalar(
            select(RrugcImageOutputVersionModel).where(
                RrugcImageOutputVersionModel.tenant_id == tenant,
                RrugcImageOutputVersionModel.stage == HISTORY_STAGE,
                RrugcImageOutputVersionModel.job_id == keyword_id,
                RrugcImageOutputVersionModel.version == version,
            )
        )
        if row is None or not row.remote_file_id:
            raise HTTPException(
                status_code=404,
                detail={"code": "output_version_not_found", "message": "Typography V2 output not found."},
            )
        remote_id = row.remote_file_id
        content_type = row.content_type or "image/png"
        size_bytes = row.size_bytes

    storage = build_managed_storage_provider(mcp_auth.get_settings())
    if isinstance(storage, UnconfiguredAssetStorageProvider):
        raise HTTPException(
            status_code=503,
            detail={"code": "managed_storage_unavailable", "message": "Managed Storage is unavailable."},
        )
    try:
        stream = await storage.open_asset(
            OpenStoredAssetInput(
                tenant_id=tenant,
                asset_id=f"rrugc-typography-v2:{keyword_id}:{version}",
                remote_file_id=remote_id,
                content_type=content_type,
                size_bytes=size_bytes,
            )
        )
    except StorageProviderError as exc:
        raise HTTPException(
            status_code=503 if exc.retryable else 404,
            detail={"code": "output_version_unavailable", "message": "Typography V2 output unavailable."},
        ) from exc
    return StreamingResponse(
        stream.body,
        media_type=stream.content_type or content_type,
        background=BackgroundTask(stream.close),
        headers={
            "Cache-Control": "private, max-age=300",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get(
    "/realistic-review-ugc/products-stage3/videos/{generation_id}/file",
    include_in_schema=False,
)
async def get_products_stage3_video_file(
    generation_id: str,
    principal: CurrentPrincipal = Depends(_GATOR_READ),
) -> StreamingResponse:
    tenant = principal.active_tenant_id
    with mcp_auth.SessionLocal() as session:
        run = session.scalar(
            select(VideoGenerationRunModel)
            .join(
                VideoGenerationReferenceModel,
                (VideoGenerationReferenceModel.run_id == VideoGenerationRunModel.id)
                & (VideoGenerationReferenceModel.tenant_id == tenant),
            )
            .join(
                AssetStorageObjectModel,
                (AssetStorageObjectModel.asset_id == VideoGenerationReferenceModel.asset_id)
                & (AssetStorageObjectModel.tenant_id == tenant),
            )
            .join(
                RrugcColorwayJobModel,
                (RrugcColorwayJobModel.output_remote_file_id == AssetStorageObjectModel.remote_file_id)
                & (RrugcColorwayJobModel.tenant_id == tenant),
            )
            .join(
                RrugcSourcePlanModel,
                (RrugcSourcePlanModel.id == RrugcColorwayJobModel.source_plan_id)
                & (RrugcSourcePlanModel.tenant_id == tenant),
            )
            .where(
                VideoGenerationRunModel.tenant_id == tenant,
                VideoGenerationRunModel.id == generation_id,
                RrugcSourcePlanModel.root_folder_id == PRODUCTS_STAGE1_SELECTED_ROOT,
            )
            .limit(1)
        )
        if run is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "products_video_not_found", "message": "GatorHats product video not found."},
            )
        if run.status != "completed" or not run.output_asset_id:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "video_generation_not_completed",
                    "message": "Generated video is not available yet.",
                },
            )
        stored = session.scalar(
            select(AssetStorageObjectModel).where(
                AssetStorageObjectModel.tenant_id == tenant,
                AssetStorageObjectModel.asset_id == run.output_asset_id,
                AssetStorageObjectModel.status == "stored",
                AssetStorageObjectModel.remote_file_id.is_not(None),
            )
        )
        if stored is None or not stored.remote_file_id:
            raise HTTPException(
                status_code=404,
                detail={"code": "video_generation_result_unavailable", "message": "Generated video is unavailable."},
            )
        asset = session.get(AssetModel, run.output_asset_id)
        output_asset_id = run.output_asset_id
        remote_id = stored.remote_file_id
        mime = asset.mime_type if asset and asset.mime_type else "video/mp4"
        size_bytes = asset.size_bytes if asset else None

    storage = build_managed_storage_provider(mcp_auth.get_settings())
    if isinstance(storage, UnconfiguredAssetStorageProvider):
        raise HTTPException(
            status_code=503,
            detail={"code": "managed_storage_unavailable", "message": "Managed Storage is unavailable."},
        )
    try:
        stream = await storage.open_asset(
            OpenStoredAssetInput(
                tenant_id=tenant,
                asset_id=output_asset_id,
                remote_file_id=remote_id,
                content_type=mime,
                size_bytes=size_bytes,
            )
        )
    except StorageProviderError as exc:
        raise HTTPException(
            status_code=503 if exc.retryable else 404,
            detail={"code": "video_generation_result_unavailable", "message": "Generated video is unavailable."},
        ) from exc
    return StreamingResponse(
        stream.body,
        media_type=stream.content_type or mime,
        background=BackgroundTask(stream.close),
        headers={
            "Cache-Control": "private, no-store",
            "Content-Disposition": f'inline; filename="gatorhats-video-{generation_id}.mp4"',
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("/mcp")
async def mcp_post_endpoint(request: Request, response: Response) -> Response:
    settings = _ensure_enabled()
    context = authenticate_mcp_request(request, response)
    req_proto = (request.headers.get("mcp-protocol-version") or "").strip()
    negotiated_proto = (
        req_proto if req_proto in SUPPORTED_PROTOCOL_VERSIONS else DEFAULT_PROTOCOL_VERSION
    )
    base_headers = {
        "Cache-Control": "no-store",
        "MCP-Protocol-Version": negotiated_proto,
        "X-RateLimit-Limit": str(context.rate_limit_per_minute),
        "X-RateLimit-Remaining": str(context.rate_limit_remaining),
    }

    media_type = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    if media_type != "application/json":
        return JSONResponse(
            status_code=415,
            content={
                "detail": {
                    "code": "unsupported_media_type",
                    "message": "Content-Type must be application/json.",
                }
            },
            headers=base_headers,
        )

    max_payload_bytes = (
        MAX_MCP_MUTATION_PAYLOAD_BYTES if context.allow_mutations else MAX_MCP_PAYLOAD_BYTES
    )
    max_payload_label = "22 MiB" if context.allow_mutations else "256 KiB"

    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > max_payload_bytes:
                return JSONResponse(
                    status_code=413,
                    content={
                        "detail": {
                            "code": "payload_too_large",
                            "message": f"MCP JSON-RPC payload exceeds {max_payload_label}.",
                        }
                    },
                    headers=base_headers,
                )
        except ValueError:
            pass

    chunks: list[bytes] = []
    total_bytes = 0
    async for chunk in request.stream():
        total_bytes += len(chunk)
        if total_bytes > max_payload_bytes:
            return JSONResponse(
                status_code=413,
                content={
                    "detail": {
                        "code": "payload_too_large",
                        "message": f"MCP JSON-RPC payload exceeds {max_payload_label}.",
                    }
                },
                headers=base_headers,
            )
        chunks.append(chunk)

    raw_body = b"".join(chunks)
    try:
        decoded = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return JSONResponse(
            status_code=200,
            content=jsonrpc_error(None, -32700, "Parse error: invalid JSON body."),
            headers=base_headers,
        )

    if isinstance(decoded, list):
        if not decoded or len(decoded) > 10:
            return JSONResponse(
                status_code=200,
                content=jsonrpc_error(
                    None,
                    -32600,
                    "Invalid Request: JSON-RPC batch must contain between 1 and 10 messages.",
                ),
                headers=base_headers,
            )
        replies = []
        for item in decoded:
            reply = await dispatch_jsonrpc_message(
                item,
                context=context,
                request=request,
                app_version=settings.APP_VERSION,
            )
            if reply is not None:
                replies.append(reply)
        if not replies:
            return Response(status_code=202, headers=base_headers)
        return JSONResponse(status_code=200, content=replies, headers=base_headers)

    reply = await dispatch_jsonrpc_message(
        decoded,
        context=context,
        request=request,
        app_version=settings.APP_VERSION,
    )
    if reply is None:
        return Response(status_code=202, headers=base_headers)
    if isinstance(reply, dict) and isinstance(reply.get("result"), dict):
        init_proto = reply["result"].get("protocolVersion")
        if isinstance(init_proto, str) and init_proto in SUPPORTED_PROTOCOL_VERSIONS:
            base_headers = {**base_headers, "MCP-Protocol-Version": init_proto}
    return JSONResponse(status_code=200, content=reply, headers=base_headers)
