"""Bound API work before synchronous SQLAlchemy checkouts can block the loop."""

import asyncio
from contextlib import AsyncExitStack

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send


class RequestCapacity:
    """One instance per API process, sized against its local database pool."""

    def __init__(self, app: ASGIApp, capacity: int, wait_seconds: float = 4.0):
        self.app = app
        self.wait_seconds = wait_seconds
        # Leave room for readiness, periodic work and nested session reads.
        # Media bursts must also leave room for heartbeats and receipts.
        slots = max(1, capacity - max(1, capacity // 4))
        self.requests = asyncio.BoundedSemaphore(slots)
        self.media = asyncio.BoundedSemaphore(max(1, slots * 2 // 3))
        self.video = asyncio.BoundedSemaphore(max(1, slots // 3))

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith("/api/"):
            await self.app(scope, receive, send)
            return

        path = scope["path"]
        read = scope["method"] in ("GET", "HEAD")
        video = read and path.startswith("/api/v1/etsy-spy/video-ugc/")
        media = read and path.startswith("/api/v1/etsy-spy/") and (
            video or path.endswith(("/thumbnail", "/preview", "/original"))
        )
        # Use pure ASGI so the lease covers dependency cleanup and streaming.
        # Waiting must not read the body or take a connection/thread. Release
        # partial acquisitions on cancellation or timeout, including media.
        async with AsyncExitStack() as slots:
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
