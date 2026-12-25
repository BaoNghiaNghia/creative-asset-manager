from __future__ import annotations

import json
import logging
from time import perf_counter
from typing import Any

from fastapi import Request

from app.modules.mcp.auth import McpAuthContext
from app.modules.mcp.inline_images import build_inline_image_content_blocks
from app.modules.mcp.prompts import (
    McpPromptError,
    get_prompt_payload,
    list_prompt_definitions,
)
from app.modules.mcp.resources import (
    McpResourceError,
    complete_mcp_reference,
    list_mcp_resource_templates,
    list_mcp_resources,
    read_mcp_resource,
)
from app.modules.mcp.tools import (
    McpToolExecutionError,
    execute_mcp_tool,
    is_tool_authorized_for_context,
    list_tool_definitions,
)

logger = logging.getLogger("app.mcp")

SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
DEFAULT_PROTOCOL_VERSION = "2025-03-26"
VALID_MCP_LOG_LEVELS = frozenset(
    {"debug", "info", "notice", "warning", "error", "critical", "alert", "emergency"}
)


def jsonrpc_result(req_id: str | int | None, result: dict[str, Any]) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "result": result,
    }


def jsonrpc_error(
    req_id: str | int | None,
    code: int,
    message: str,
    *,
    data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    error_obj: dict[str, Any] = {"code": code, "message": message}
    if data:
        error_obj["data"] = data
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": error_obj,
    }


async def dispatch_jsonrpc_message(
    raw_message: Any,
    *,
    context: McpAuthContext,
    request: Request,
    app_version: str,
) -> dict[str, Any] | None:
    if not isinstance(raw_message, dict):
        return jsonrpc_error(None, -32600, "Invalid Request: expected JSON object.")
    if raw_message.get("jsonrpc") != "2.0":
        req_id = raw_message.get("id") if isinstance(raw_message.get("id"), (str, int)) else None
        return jsonrpc_error(req_id, -32600, "Invalid Request: jsonrpc must be '2.0'.")

    method = raw_message.get("method")
    if not isinstance(method, str) or not method.strip():
        req_id = raw_message.get("id") if isinstance(raw_message.get("id"), (str, int)) else None
        return jsonrpc_error(req_id, -32600, "Invalid Request: method must be a non-empty string.")

    if "id" not in raw_message:
        # JSON-RPC 2.0 notification (e.g., notifications/initialized or notifications/cancelled).
        return None

    raw_id = raw_message.get("id")
    if raw_id is not None and (isinstance(raw_id, bool) or not isinstance(raw_id, (str, int))):
        return jsonrpc_error(None, -32600, "Invalid Request: id must be string, integer, or null.")

    params = raw_message.get("params")
    if params is not None and not isinstance(params, dict):
        return jsonrpc_error(raw_id, -32602, "Invalid params: params must be an object.")
    params_dict = params or {}

    started = perf_counter()
    tool_label = "-"
    is_error = False
    try:
        if method == "initialize":
            requested_version = str(params_dict.get("protocolVersion") or "").strip()
            negotiated = (
                requested_version
                if requested_version in SUPPORTED_PROTOCOL_VERSIONS
                else DEFAULT_PROTOCOL_VERSION
            )
            return jsonrpc_result(
                raw_id,
                {
                    "protocolVersion": negotiated,
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "prompts": {"listChanged": False},
                        "resources": {"subscribe": False, "listChanged": False},
                        "completions": {},
                        "logging": {},
                    },
                    "serverInfo": {
                        "name": "creative-asset-manager-mcp",
                        "version": app_version,
                    },
                    "instructions": (
                        "Tenant-scoped Stateless Streamable HTTP MCP interface for Creative Asset Manager. "
                        "Read cam://workspace/overview (via resources/read) anytime to inspect your active scopes and authorized tools. "
                        "Covers Asset Explorer (cam_list_sources, cam_search_assets, cam_get_asset, cam_browse_explorer, cam_explorer_asset_action), "
                        "GatorHats UI parity (cam_gatorhats_query, cam_gatorhats_get_item, cam_gatorhats_*_action), "
                        "Etsy Spy (cam_etsy_spy_query, cam_etsy_spy_get_listing, cam_etsy_spy_action), "
                        "Review Board & Shares (cam_review_board_query, cam_review_board_action), "
                        "and AI Operations & Job Queue (cam_ai_operations_query, cam_ai_operations_action). "
                        "Pass include_inline_image=true on detail tools to receive <=512px WebP vision blocks inline. "
                        "All returned CAM media URLs are pre-signed 24h HTTPS links revocable with the MCP key."
                    ),
                },
            )

        if method == "ping":
            return jsonrpc_result(raw_id, {})

        if method == "logging/setLevel":
            level = str(params_dict.get("level") or "").strip().lower()
            if level not in VALID_MCP_LOG_LEVELS:
                is_error = True
                return jsonrpc_error(
                    raw_id,
                    -32602,
                    "Invalid params: 'level' must be a valid MCP log level.",
                )
            return jsonrpc_result(raw_id, {})

        if method == "tools/list":
            all_tools = list_tool_definitions()
            if params_dict.get("only_authorized") is True:
                all_tools = [
                    t
                    for t in all_tools
                    if is_tool_authorized_for_context(str(t["name"]), context)[0]
                ]
            return jsonrpc_result(raw_id, {"tools": all_tools})

        if method == "resources/list":
            return jsonrpc_result(raw_id, {"resources": list_mcp_resources(context)})

        if method == "resources/templates/list":
            return jsonrpc_result(
                raw_id,
                {"resourceTemplates": list_mcp_resource_templates(context)},
            )

        if method == "resources/read":
            uri = params_dict.get("uri")
            if not isinstance(uri, str) or not uri.strip():
                is_error = True
                return jsonrpc_error(raw_id, -32602, "Invalid params: 'uri' is required.")
            tool_label = f"resource:{uri.strip()[:48]}"
            try:
                res_payload = await read_mcp_resource(
                    uri.strip(),
                    context=context,
                    request=request,
                )
                return jsonrpc_result(raw_id, res_payload)
            except McpResourceError as exc:
                is_error = True
                return jsonrpc_error(raw_id, exc.code, exc.message, data=exc.data)

        if method == "completion/complete":
            ref = params_dict.get("ref")
            argument = params_dict.get("argument")
            if not isinstance(ref, dict) or not isinstance(argument, dict):
                is_error = True
                return jsonrpc_error(
                    raw_id,
                    -32602,
                    "Invalid params: 'ref' and 'argument' objects are required.",
                )
            try:
                return jsonrpc_result(raw_id, complete_mcp_reference(ref, argument))
            except McpResourceError as exc:
                is_error = True
                return jsonrpc_error(raw_id, exc.code, exc.message, data=exc.data)

        if method == "prompts/list":
            return jsonrpc_result(raw_id, {"prompts": list_prompt_definitions()})

        if method == "prompts/get":
            prompt_name = params_dict.get("name")
            prompt_args = params_dict.get("arguments")
            if not isinstance(prompt_name, str) or not prompt_name.strip():
                is_error = True
                return jsonrpc_error(raw_id, -32602, "Invalid params: 'name' is required.")
            if prompt_args is not None and not isinstance(prompt_args, dict):
                is_error = True
                return jsonrpc_error(raw_id, -32602, "Invalid params: 'arguments' must be an object.")
            tool_label = f"prompt:{prompt_name.strip()[:48]}"
            try:
                return jsonrpc_result(raw_id, get_prompt_payload(prompt_name.strip(), prompt_args))
            except McpPromptError as exc:
                is_error = True
                return jsonrpc_error(raw_id, -32602, str(exc))

        if method == "tools/call":
            tool_name = params_dict.get("name")
            tool_args = params_dict.get("arguments")
            if not isinstance(tool_name, str) or not tool_name.strip():
                is_error = True
                return jsonrpc_error(raw_id, -32602, "Invalid params: 'name' is required.")
            if tool_args is not None and not isinstance(tool_args, dict):
                is_error = True
                return jsonrpc_error(raw_id, -32602, "Invalid params: 'arguments' must be an object.")

            clean_tool_name = tool_name.strip()
            clean_args = dict(tool_args or {})
            tool_label = clean_tool_name[:64]
            try:
                output = await execute_mcp_tool(
                    name=clean_tool_name,
                    arguments=clean_args,
                    context=context,
                    request=request,
                )
                content_blocks: list[dict[str, Any]] = [
                    {
                        "type": "text",
                        "text": json.dumps(output, ensure_ascii=False, default=str),
                    }
                ]
                inline_blocks = await build_inline_image_content_blocks(
                    tool_name=clean_tool_name,
                    arguments=clean_args,
                    signed_output=output,
                    context=context,
                    request=request,
                )
                content_blocks.extend(inline_blocks)
                return jsonrpc_result(
                    raw_id,
                    {
                        "content": content_blocks,
                        "isError": False,
                    },
                )
            except McpToolExecutionError as exc:
                is_error = True
                if exc.code == "unknown_tool":
                    return jsonrpc_error(raw_id, -32602, exc.message)
                err_body: dict[str, Any] = {"code": exc.code, "message": exc.message}
                if exc.required_permission:
                    err_body["required_permission"] = exc.required_permission
                return jsonrpc_result(
                    raw_id,
                    {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps({"error": err_body}, ensure_ascii=False),
                            }
                        ],
                        "isError": True,
                    },
                )

        is_error = True
        return jsonrpc_error(raw_id, -32601, f"Method '{method}' not found.")
    finally:
        # Strict secret-free operational log: never log tokens, query text, or payloads.
        logger.info(
            "mcp_rpc_completed tenant_id=%s credential_id=%s method=%s tool=%s is_error=%s duration_ms=%.2f",
            context.tenant_id,
            context.credential_id,
            method[:48],
            tool_label,
            is_error,
            (perf_counter() - started) * 1000,
        )
