from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from app.core.config import get_settings
from app.modules.mcp.auth import authenticate_mcp_request
from app.modules.mcp.management import management_router
from app.modules.mcp.protocol import dispatch_jsonrpc_message, jsonrpc_error

router = APIRouter(prefix="/api/v1", tags=["mcp"])
router.include_router(management_router)

MAX_MCP_PAYLOAD_BYTES = 262_144  # 256 KiB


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


@router.post("/mcp")
async def mcp_post_endpoint(request: Request, response: Response) -> Response:
    settings = _ensure_enabled()
    context = authenticate_mcp_request(request, response)
    base_headers = {
        "Cache-Control": "no-store",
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

    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > MAX_MCP_PAYLOAD_BYTES:
                return JSONResponse(
                    status_code=413,
                    content={
                        "detail": {
                            "code": "payload_too_large",
                            "message": "MCP JSON-RPC payload exceeds 256 KiB.",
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
        if total_bytes > MAX_MCP_PAYLOAD_BYTES:
            return JSONResponse(
                status_code=413,
                content={
                    "detail": {
                        "code": "payload_too_large",
                        "message": "MCP JSON-RPC payload exceeds 256 KiB.",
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
    return JSONResponse(status_code=200, content=reply, headers=base_headers)
