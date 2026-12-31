"""Bound API work before synchronous SQLAlchemy checkouts can block the loop."""

import asyncio
from contextlib import AsyncExitStack

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send


def resolve_mcp_slots(capacity: int, request_slots: int, configured: int | None = None) -> int:
    if configured is not None and int(configured) > 0:
        return min(request_slots, max(1, int(configured)))
    auto = min(4, max(2, capacity // 3)) if capacity >= 4 else 1
    return min(request_slots, auto)


class RequestCapacity:
    """One instance per API process, sized against its local database pool."""

    def __init__(
        self,
        app: ASGIApp,
        capacity: int,
        wait_seconds: float = 4.0,
        *,
        mcp_concurrency: int | None = None,
        mcp_wait_seconds: float = 15.0,
        mcp_max_queue: int = 32,
    ):
        self.app = app
        self.wait_seconds = wait_seconds
        self.mcp_wait_seconds = max(0.01, float(mcp_wait_seconds))
        self.mcp_max_queue = max(0, int(mcp_max_queue))
        # Leave room for readiness, periodic work and nested session reads.
        # Media and MCP bursts must also leave room for Web UI, heartbeats and receipts.
        slots = max(1, capacity - max(1, capacity // 4))
        self.mcp_slots = resolve_mcp_slots(capacity, slots, mcp_concurrency)
        self.requests = asyncio.BoundedSemaphore(slots)
        self.media = asyncio.BoundedSemaphore(max(1, slots * 2 // 3))
        self.video = asyncio.BoundedSemaphore(max(1, slots // 3))
        self.mcp = asyncio.BoundedSemaphore(self.mcp_slots)
        self._mcp_waiting = 0
        # Discovery may overlap one owner. Other fleet polls wait outside
        # the DB pool and do not occupy UI/heartbeat slots or DB locks.
        self.fleet = asyncio.BoundedSemaphore(min(2, slots))
        self._fleet_waiting = 0

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith("/api/"):
            await self.app(scope, receive, send)
            return

        path = scope["path"]
        method = scope["method"]
        is_mcp_rpc = method == "POST" and path == "/api/v1/mcp"
        read = method in ("GET", "HEAD")
        video = read and path.startswith("/api/v1/etsy-spy/video-ugc/")
        media = read and path.startswith("/api/v1/etsy-spy/") and (
            video or path.endswith(("/thumbnail", "/preview", "/original"))
        )
        # Use pure ASGI so the lease covers dependency cleanup and streaming.
        # Waiting must not read the body or take a connection/thread. Release
        # partial acquisitions on cancellation or timeout, including media/MCP.
        async with AsyncExitStack() as slots:
            if (method == "POST" and path.startswith("/api/v1/etsy-spy/image-agents/")
                    and path.endswith("/picked-fleet")):
                if self._fleet_waiting >= 24:
                    await JSONResponse({"detail": "picked_fleet_busy"}, status_code=503,
                                       headers={"Retry-After": "3"})(scope, receive, send)
                    return
                self._fleet_waiting += 1
                try:
                    async with asyncio.timeout(12):
                        await slots.enter_async_context(self.fleet)
                except TimeoutError:
                    await JSONResponse({"detail": "picked_fleet_busy"}, status_code=503,
                                       headers={"Retry-After": "3"})(scope, receive, send)
                    return
                finally:
                    self._fleet_waiting -= 1
            if is_mcp_rpc:
                needs_queue = self.mcp.locked() or self.requests.locked()
                if needs_queue and self._mcp_waiting >= self.mcp_max_queue:
                    response = JSONResponse(
                        {
                            "detail": {
                                "code": "mcp_queue_full",
                                "message": "MCP request queue is full; retry shortly.",
                            }
                        },
                        status_code=503,
                        headers={"Retry-After": "2", "Cache-Control": "no-store"},
                    )
                    await response(scope, receive, send)
                    return
                if needs_queue:
                    self._mcp_waiting += 1
                try:
                    async with asyncio.timeout(self.mcp_wait_seconds):
                        await slots.enter_async_context(self.mcp)
                        await slots.enter_async_context(self.requests)
                except TimeoutError:
                    response = JSONResponse(
                        {
                            "detail": {
                                "code": "mcp_queue_timeout",
                                "message": "Timed out waiting for an available MCP execution slot.",
                            }
                        },
                        status_code=503,
                        headers={"Retry-After": "2", "Cache-Control": "no-store"},
                    )
                    await response(scope, receive, send)
                    return
                finally:
                    if needs_queue:
                        self._mcp_waiting -= 1
            else:
                try:
                    async with asyncio.timeout(self.wait_seconds):
                        # Video/poster bursts must not monopolize the shared API
                        # or image capacity; acquire in a fixed order.
                        if video:
                            await slots.enter_async_context(self.video)
                        if media:
                            await slots.enter_async_context(self.media)
                        await slots.enter_async_context(self.requests)
                except TimeoutError:
                    response = JSONResponse(
                        {"detail": {"code": "api_busy"}},
                        status_code=503,
                        headers={"Retry-After": "1", "Cache-Control": "no-store"},
                    )
                    await response(scope, receive, send)
                    return
            # Never cancel or replay an operation that has started.
            await self.app(scope, receive, send)
