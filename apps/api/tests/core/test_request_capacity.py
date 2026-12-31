"""Exercise the production admission path with real synchronous pool checkouts."""
import asyncio
import unittest

from sqlalchemy import create_engine
from sqlalchemy.pool import QueuePool

from app.core.request_capacity import RequestCapacity


async def request(app, path="/api/v1/etsy-spy/listings", method="GET"):
    messages = []
    async def receive():
        raise AssertionError("admission must not consume the request body")

    async def send(message):
        messages.append(message)

    await app({"type": "http", "path": path, "method": method}, receive, send)
    return messages


async def ok(scope, receive, send):
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"ok"})


class RequestCapacityTest(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_body_reads_leave_database_capacity_for_health(self):
        # Model the observed sequence. An async endpoint authenticates using
        # SQLAlchemy, then awaits the body before returning its connection.
        engine = create_engine("sqlite://", poolclass=QueuePool, pool_size=8,
                               max_overflow=4, pool_timeout=0.05)
        self.addCleanup(engine.dispose)
        peak = 0
        async def endpoint(scope, receive, send):
            nonlocal peak
            with engine.connect() as conn:
                conn.exec_driver_sql("SELECT 1")
                peak = max(peak, engine.pool.checkedout())
                await asyncio.sleep(0.012)
                await ok(scope, receive, send)
        app = RequestCapacity(endpoint, capacity=12)
        results = await asyncio.gather(*(request(app, "/api/v1/etsy-spy/image-agents/test/check", "POST")
                                         for _ in range(48)), request(app, "/ready"))
        self.assertTrue(all(r[0]["status"] == 200 for r in results))
        self.assertGreater(peak, 1)
        self.assertLess(peak, 12)
        self.assertEqual(engine.pool.checkedout(), 0)

    async def test_timeout_rejects_before_dispatch_without_consuming_or_replaying(self):
        entered, release = asyncio.Event(), asyncio.Event()
        calls = []
        async def endpoint(scope, receive, send):
            calls.append(scope["path"])
            if scope["path"].startswith("/api/"):
                entered.set()
                await release.wait()
            await ok(scope, receive, send)
        app = RequestCapacity(endpoint, capacity=1, wait_seconds=0.025)
        first = asyncio.create_task(request(app))
        await entered.wait()
        for path in ("/live", "/ready", "/version", "/health"):
            self.assertEqual((await request(app, path))[0]["status"], 200)
        second = await request(app, "/api/v1/etsy-spy/agents/test/ingest", "POST")
        self.assertEqual(second[0]["status"], 503)
        self.assertIn((b"retry-after", b"1"), second[0]["headers"])
        self.assertNotIn("/api/v1/etsy-spy/agents/test/ingest", calls)
        release.set()
        self.assertEqual((await first)[0]["status"], 200)
        self.assertEqual((await request(app))[0]["status"], 200)

    async def test_thumbnails_leave_room_for_direct_sync_and_cancel_cleanly(self):
        held, release = asyncio.Event(), asyncio.Event()
        active = 0
        async def endpoint(scope, receive, send):
            nonlocal active
            if scope["method"] == "GET":
                active += 1
                if active >= 2:
                    held.set()
                await release.wait()
            await ok(scope, receive, send)
        app = RequestCapacity(endpoint, capacity=6, wait_seconds=0.4)
        path = "/api/v1/etsy-spy/listing-images/pack/1/thumbnail"
        tasks = [asyncio.create_task(request(app, path)) for _ in range(10)]
        await asyncio.wait_for(held.wait(), 1)
        resp = await request(app, "/api/v1/etsy-spy/agents/test/heartbeat", "POST")
        self.assertEqual(resp[0]["status"], 200)
        self.assertLess(active, 5)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        release.set()
        self.assertEqual((await request(app, path))[0]["status"], 200)

    async def test_application_timeout_propagates_and_releases_capacity(self):
        async def endpoint(scope, receive, send):
            if scope["method"] == "POST":
                raise TimeoutError("upstream")
            await ok(scope, receive, send)
        app = RequestCapacity(endpoint, capacity=1, wait_seconds=0.05)
        with self.assertRaisesRegex(TimeoutError, "upstream"):
            await request(app, method="POST")
        self.assertEqual((await request(app))[0]["status"], 200)


    async def test_video_burst_leaves_slots_for_sync_and_design(self):
        held, release = asyncio.Event(), asyncio.Event()
        active = 0
        async def endpoint(scope, receive, send):
            nonlocal active
            if "/video-ugc/" in scope["path"]:
                active += 1
                if active >= 3:
                    held.set()
                await release.wait()
            await ok(scope, receive, send)
        app = RequestCapacity(endpoint, capacity=12, wait_seconds=0.4)
        tasks = [asyncio.create_task(request(app,
                 "/api/v1/etsy-spy/video-ugc/12345/vertical/poster/320"))
                 for _ in range(20)]
        try:
            await asyncio.wait_for(held.wait(), 1)
            self.assertEqual(active, 3)
            self.assertEqual((await request(app, "/api/v1/etsy-spy/agents/test/sync", "POST"))[0]["status"], 200)
            self.assertEqual((await request(app, "/api/v1/etsy-spy/listing-images/p/1/thumbnail"))[0]["status"], 200)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            release.set()
        self.assertEqual((await request(app, "/api/v1/etsy-spy/video-ugc/12345/horizontal/poster/640"))[0]["status"], 200)

    async def test_mcp_burst_queues_in_app_while_preserving_db_pool_for_web(self):
        engine = create_engine(
            "sqlite://",
            poolclass=QueuePool,
            pool_size=8,
            max_overflow=4,
            pool_timeout=0.05,
        )
        self.addCleanup(engine.dispose)
        active_mcp = 0
        peak_mcp = 0
        four_mcp_active = asyncio.Event()

        async def endpoint(scope, receive, send):
            nonlocal active_mcp, peak_mcp
            is_mcp = scope["path"] == "/api/v1/mcp" and scope["method"] == "POST"
            if is_mcp:
                active_mcp += 1
                peak_mcp = max(peak_mcp, active_mcp)
                if active_mcp >= 4:
                    four_mcp_active.set()
            try:
                with engine.connect() as conn:
                    conn.exec_driver_sql("SELECT 1")
                    await asyncio.sleep(0.03 if is_mcp else 0.005)
                    await ok(scope, receive, send)
            finally:
                if is_mcp:
                    active_mcp -= 1

        app = RequestCapacity(endpoint, capacity=12, mcp_wait_seconds=2.0, mcp_max_queue=32)
        mcp_tasks = [
            asyncio.create_task(request(app, "/api/v1/mcp", "POST"))
            for _ in range(14)
        ]
        await asyncio.wait_for(four_mcp_active.wait(), 1.0)
        web_results = await asyncio.gather(
            request(app, "/api/v1/etsy-spy/listings", "GET"),
            request(app, "/api/v1/mcp/keys", "GET"),
            request(app, "/ready", "GET"),
        )
        self.assertTrue(all(r[0]["status"] == 200 for r in web_results))
        mcp_results = await asyncio.gather(*mcp_tasks)
        self.assertTrue(all(r[0]["status"] == 200 for r in mcp_results))
        self.assertEqual(peak_mcp, 4)
        self.assertEqual(engine.pool.checkedout(), 0)

    async def test_mcp_queue_overflow_and_timeout_fail_closed_without_body_read(self):
        import json

        entered, release = asyncio.Event(), asyncio.Event()
        dispatched = 0

        async def endpoint(scope, receive, send):
            nonlocal dispatched
            dispatched += 1
            entered.set()
            await release.wait()
            await ok(scope, receive, send)

        app = RequestCapacity(
            endpoint,
            capacity=6,
            mcp_concurrency=1,
            mcp_wait_seconds=0.04,
            mcp_max_queue=1,
        )
        active_task = asyncio.create_task(request(app, "/api/v1/mcp", "POST"))
        await asyncio.wait_for(entered.wait(), 1.0)

        queued_task = asyncio.create_task(request(app, "/api/v1/mcp", "POST"))
        await asyncio.sleep(0.005)

        overflow_messages = await request(app, "/api/v1/mcp", "POST")
        self.assertEqual(overflow_messages[0]["status"], 503)
        self.assertIn((b"retry-after", b"2"), overflow_messages[0]["headers"])
        overflow_payload = json.loads(overflow_messages[1]["body"].decode("utf-8"))
        self.assertEqual(overflow_payload["detail"]["code"], "mcp_queue_full")

        timed_out_messages = await queued_task
        self.assertEqual(timed_out_messages[0]["status"], 503)
        timeout_payload = json.loads(timed_out_messages[1]["body"].decode("utf-8"))
        self.assertEqual(timeout_payload["detail"]["code"], "mcp_queue_timeout")
        self.assertEqual(dispatched, 1)

        release.set()
        self.assertEqual((await active_task)[0]["status"], 200)
        self.assertEqual((await request(app, "/api/v1/mcp", "POST"))[0]["status"], 200)


class FleetIsolationTests(unittest.IsolatedAsyncioTestCase):
    async def test_discovery_leaves_room_for_other_routes_and_releases_on_cancel(self):
        path = "/api/v1/etsy-spy/image-agents/a/picked-fleet"
        release = asyncio.Event()
        active = []
        async def endpoint(scope, receive, send):
            if scope["path"] == path:
                active.append(1)
                await release.wait()
            await ok(scope, receive, send)
        api = RequestCapacity(endpoint, capacity=5, wait_seconds=0.05)
        work = [asyncio.create_task(request(api,path,"POST")) for _ in range(5)]
        await asyncio.sleep(0.02)
        self.assertEqual(len(active),2)
        self.assertEqual((await request(api))[0]["status"],200)
        work[-1].cancel()
        with self.assertRaises(asyncio.CancelledError):
            await work[-1]
        release.set()
        results = await asyncio.gather(*work[:-1])
        self.assertEqual(len(active),4)
        self.assertTrue(all(r[0]["status"] == 200 for r in results))
        self.assertEqual(api._fleet_waiting,0)
        self.assertEqual(api.fleet._value,2)
