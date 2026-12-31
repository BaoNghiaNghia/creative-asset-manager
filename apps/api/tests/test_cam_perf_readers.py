import asyncio
import threading
import time
import unittest
from unittest.mock import patch, AsyncMock
from concurrent.futures import ThreadPoolExecutor
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
import httpx
from app.main import create_app
from app.modules.etsy_spy.listing_images import _inflight_coverage
from app.modules.realistic_review_ugc.quote_scout_analysis import fetch_pinterest_image, QuoteScoutError


class ReadChecks(unittest.TestCase):
    def test_http_only_never_runs_jobs(self):
        app = create_app()
        app.state.http_only = True
        with patch("app.main.init_database"), patch("app.main.dispose_database"), patch("app.main.SHADOW_SEARCH.start"), patch("app.main.SHADOW_SEARCH.shutdown", new_callable=AsyncMock), patch("app.main._periodic_etsy_system_logs") as background:
            with TestClient(app) as c:
                self.assertEqual(c.get("/live").status_code, 200)
            background.assert_not_called()

    def test_one_build_per_concurrent_scope_and_no_retention(self):
        results = []
        gate = threading.Barrier(3)
        def read(t):
            gate.wait()
            def build():
                results.append(t)
                time.sleep(0.08)
                return JSONResponse({"t":t})
            return _inflight_coverage((t, frozenset()), build).body
        with ThreadPoolExecutor(3) as pool:
            a,b,c = list(pool.map(read, ["a","a","b"]))
        self.assertEqual(a,b)
        self.assertNotEqual(a,c)
        self.assertEqual(len(results),2)
        with self.assertRaises(ValueError):
            _inflight_coverage(("a",frozenset()),lambda: int("invalid"))
        self.assertEqual(_inflight_coverage(("a",frozenset()),lambda: JSONResponse({})).status_code,200)

    def test_retry_only_transient_get(self):
        async def run(code):
            requests = []
            def fake(req):
                requests.append(req.method)
                return httpx.Response(code if len(requests)==1 else 200,content=b"image", headers={"Content-Type":"image/jpeg"})
            async with httpx.AsyncClient(transport=httpx.MockTransport(fake)) as c:
                try:
                    await fetch_pinterest_image("https://i.pinimg.com/originals/aa/bb/cc/example.jpg",client=c)
                except QuoteScoutError:
                    if code != 404:
                        raise
            return requests
        self.assertEqual(asyncio.run(run(502)),["GET","GET"])
        self.assertEqual(asyncio.run(run(404)),["GET"])

    def test_observation_offload_commits_exactly_once(self):
        from unittest.mock import Mock
        from app.modules.etsy_spy.image_agent import _finish_report_listing_observations
        from app.modules.etsy_spy import extension_observations as obs
        db, device = Mock(), Mock()
        with patch.object(obs, "decode", return_value=Mock(rows=[])), patch.object(obs, "sync", return_value={"ok":True}):
            self.assertEqual(_finish_report_listing_observations(db, device, {}), {"ok":True})
        db.commit.assert_called_once()
        with patch.object(obs, "decode", side_effect=ValueError()):
            from fastapi import HTTPException
            with self.assertRaises(HTTPException) as error:
                _finish_report_listing_observations(db, device, {})
            self.assertEqual(error.exception.status_code,422)
        db.rollback.assert_called_once()
        db.commit.assert_called_once()
