"""Pinned upstream wire contract, with mock transport only."""
import hashlib
import json
import unittest

import httpx
from pydantic import SecretStr

from app.modules.muse_bridge.muse2api_adapter import (
    INSTANCE_ORIGINS, Muse2APIAdapter, Reference, TaskRef, TransportError,
)

ORIGIN = "http://127.0.0.1:18761"
KEY = SecretStr("fixture_" + "k"*48)
IMAGE = Reference(b"fixture-image-bytes", "image/png")
TASK = "task_1234567890abcdef"


def response(flow="image", status="queued", **extra):
    return {"id": TASK, "object": "image.task" if flow=="image" else "video",
            "status": status, **extra}


class AdapterTests(unittest.IsolatedAsyncioTestCase):
    def adapter(self, handler, account="muse-01"):
        return Muse2APIAdapter(account, INSTANCE_ORIGINS[account], KEY,
                               transport=httpx.MockTransport(handler))

    async def test_exact_image_submit_poll_fetch(self):
        requests = []
        media = b"fixture-media"
        def handle(req):
            requests.append((req.method, req.url.path))
            self.assertEqual(req.headers["Authorization"], "Bearer "+KEY.get_secret_value())
            if req.method == "POST":
                body = json.loads(req.content)
                self.assertEqual(body["prompt"], "Keep exact CAM prompt")
                self.assertEqual((body["model"], body["size"], body["n"], body["async"]),
                                 ("muse-image", "1600x1600", 1, True))
                self.assertNotIn("background", body)
                self.assertEqual(body["image"], [IMAGE.data_url()])
                return httpx.Response(200, json=response())
            if req.url.path.endswith(TASK):
                return httpx.Response(200, json=response(status="succeeded",
                    result={"data":[{"url": ORIGIN+"/v1/media/img_1234.png"}]}))
            return httpx.Response(200, content=media, headers={"Content-Type": "image/png"})
        a = self.adapter(handle)
        submitted = await a.submit_image(prompt="Keep exact CAM prompt", size="1600x1600",
                                          references=(IMAGE,))
        self.assertEqual(submitted.ref, TaskRef("muse-01", "image", TASK))
        done = await a.poll(submitted.ref)
        downloaded = await a.fetch_media(done)
        self.assertEqual(downloaded.sha256, hashlib.sha256(media).hexdigest())
        self.assertEqual(requests, [("POST", "/v1/images/generations"),
            ("GET", "/v1/images/generations/"+TASK), ("GET", "/v1/media/img_1234.png")])

    async def test_video_exact_duration_and_aspect(self):
        def handle(req):
            body=json.loads(req.content)
            self.assertEqual((body["model"], body["duration"], body["size"], body["image"]),
                             ("muse-video", 6, "720x1280", IMAGE.data_url()))
            return httpx.Response(200, json=response("video"))
        a=self.adapter(handle, "muse-02")
        task=await a.submit_video(prompt="Pinned motion", size="720x1280", duration=6,
                                  first_frame=IMAGE)
        self.assertEqual(task.ref, TaskRef("muse-02", "video", TASK))

    async def test_total_request_deadline_keeps_post_uncertain_and_read_non_mutating(self):
        import asyncio
        from unittest.mock import patch
        from app.modules.muse_bridge import muse2api_adapter as module
        calls=[]
        async def never(req):
            calls.append(req.method)
            await asyncio.Event().wait()
        a=self.adapter(never)
        with patch.object(module,"REQUEST_DEADLINE_SECONDS",.05):
            with self.assertRaises(TransportError) as post:
                await a.submit_image(prompt="exact",size="1600x1600",references=(IMAGE,))
            self.assertTrue(post.exception.submission_uncertain)
            with self.assertRaises(TransportError) as read:
                await a.poll(TaskRef("muse-01","image",TASK))
            self.assertFalse(read.exception.submission_uncertain)
        self.assertEqual(calls,["POST","GET"])

    async def test_uncertain_submit_never_retries(self):
        for failure in ("timeout", "503", "invalid_json", "invalid_identity", "redirect"):
            calls=[]
            def handle(req):
                calls.append(req.method)
                if failure=="timeout":
                    raise httpx.ReadTimeout("sensitive upstream message", request=req)
                if failure=="503":
                    return httpx.Response(503, json={"error":"sensitive upstream message"})
                if failure=="redirect":
                    return httpx.Response(307, headers={"Location":"https://example.invalid/"})
                if failure=="invalid_json":
                    return httpx.Response(200, text="sensitive upstream message")
                return httpx.Response(200, json=response(id="wrong"))
            with self.subTest(failure=failure), self.assertRaises(TransportError) as err:
                await self.adapter(handle).submit_image(prompt="prompt",size="1600x1600",
                                                       references=(IMAGE,))
            self.assertTrue(err.exception.submission_uncertain)
            self.assertNotIn("sensitive", str(err.exception))
            self.assertEqual(calls, ["POST"])

    def test_retry_after_parsing_is_bounded_and_sanitized(self):
        from app.modules.muse_bridge.muse2api_adapter import _retry_after
        from datetime import datetime,timezone
        now=datetime(2026,12,8,12,0,tzinfo=timezone.utc)
        self.assertEqual(_retry_after("15"),60)
        self.assertEqual(_retry_after("345"),345)
        self.assertEqual(_retry_after("999999999999"),86400)
        self.assertEqual(_retry_after("Tue, 08 Dec 2026 12:10:00 GMT",now),600)
        for value in (None,"-1","secret","1.5","x"*129):
            self.assertIsNone(_retry_after(value))

    async def test_restart_and_missing_task_are_not_retry_authority(self):
        calls=[]
        def handle(req):
            calls.append(req.method)
            if len(calls)==1:
                return httpx.Response(200, json=response(status="failed",
                    error={"code":"interrupted","message":"interrupted by server restart"}))
            return httpx.Response(404, json={"error":"not found"})
        a=self.adapter(handle)
        ref=TaskRef("muse-01","image",TASK)
        state=await a.poll(ref)
        self.assertTrue(state.needs_reconciliation)
        self.assertEqual(state.status,"failed")
        with self.assertRaises(TransportError) as err:
            await a.poll(ref)
        self.assertEqual(err.exception.status_code,404)
        self.assertEqual(calls,["GET","GET"])

    async def test_reject_cross_account_and_untrusted_media_urls(self):
        for url in ("https://example.invalid/file.png", ORIGIN+"/v1/media/../../secret",
                    ORIGIN+"/v1/media/file.png?x=1", ORIGIN+"/admin/file.png"):
            calls=[]
            def handle(req):
                calls.append(req.url.path)
                return httpx.Response(200,json=response(status="succeeded",
                    result={"data":[{"url":url}]}))
            a=self.adapter(handle)
            with self.assertRaises(TransportError):
                await a.poll(TaskRef("muse-02","image",TASK))
            self.assertEqual(calls,[])
            with self.assertRaisesRegex(TransportError,"muse_media_identity_invalid"):
                await a.poll(TaskRef("muse-01","image",TASK))
            self.assertEqual(len(calls),1)

    async def test_ready_requires_single_idle_browser_and_both_models(self):
        for driver, total, inflight, expected in (
                ("browser",1,0,True),("mock",1,0,False),
                ("browser",2,0,False),("browser",1,1,False)):
            paths=[]
            def handle(req):
                paths.append(req.url.path)
                if req.url.path=="/healthz":
                    return httpx.Response(200,json={"ok":True,"version":"0.5.0"})
                if req.url.path=="/readyz":
                    return httpx.Response(200,json={"ready":True,
                        "driver":{"driver":driver,"ok":True,"busy_tabs":0},
                        "accounts":{"total":total,"available":1,"inflight":inflight,"invalid":0}})
                return httpx.Response(200,json={"data":[{"id":"muse-image"},{"id":"muse-video"}]})
            self.assertEqual(await self.adapter(handle).ready(),expected)
            self.assertEqual("/v1/models" in paths,expected)

    def test_instance_slot_never_accepts_another_local_service(self):
        for account, origin in INSTANCE_ORIGINS.items():
            for other, endpoint in INSTANCE_ORIGINS.items():
                with self.subTest(account=account, endpoint=endpoint):
                    if other == account:
                        self.assertEqual(Muse2APIAdapter(account, origin, KEY).account_id, account)
                    else:
                        with self.assertRaisesRegex(TransportError, "muse_endpoint_invalid"):
                            Muse2APIAdapter(account, endpoint, KEY)
            with self.assertRaisesRegex(TransportError, "muse_endpoint_invalid"):
                Muse2APIAdapter(account, "http://127.0.0.1:18888", KEY)

    def test_only_local_server_and_dedicated_key(self):
        for endpoint in ("https://example.invalid","http://localhost:18761",
                         "http://127.0.0.1:18761/admin", "http://127.0.0.1:18761?x=1",
                         "http://user@127.0.0.1:18761"):
            with self.subTest(endpoint=endpoint), self.assertRaises(TransportError):
                Muse2APIAdapter("muse-01",endpoint,KEY)
        for key in ("short","LLM_"+"a"*48):
            with self.assertRaises(TransportError):
                Muse2APIAdapter("muse-01",ORIGIN,SecretStr(key))
