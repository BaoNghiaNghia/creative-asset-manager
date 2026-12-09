"""Dependency-free functional smoke for the actual Muse long-poll function.

Executes the parsed repository function body in a fake environment. This
validates control flow without pretending to test FastAPI, PostgreSQL or Muse.
"""
from __future__ import annotations

import ast
import asyncio
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import unittest


ROOT = Path(__file__).resolve().parents[1]
ROUTER = ROOT / "app/modules/muse_bridge/router.py"


def isolated_callable(name: str, namespace: dict):
    tree = ast.parse(ROUTER.read_text(encoding="utf-8"))
    node = next(node for node in tree.body
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and node.name == name)
    node = deepcopy(node)
    node.decorator_list = []
    node.returns = None
    for arg in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]:
        arg.annotation = None
    node.args.defaults = []
    node.args.kw_defaults = [None] * len(node.args.kwonlyargs)
    code = compile(ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[])),
                   str(ROUTER), "exec")
    exec(code, namespace)
    return namespace[name]


class LongPollStdlibTests(unittest.TestCase):
    def run_case(self, data, *, wait_seconds=0, limit=1):
        calls = []

        def read(tenant, limit):
            calls.append((tenant, limit))
            return data

        async def in_thread(fn, *args):
            return fn(*args)

        namespace = {
            "asyncio": asyncio,
            "run_in_threadpool": in_thread,
            "_gateway_video_offer_view": lambda payload, binding: payload,
            "_read_muse_commands_for_long_poll": read,
            "_muse_poll_gate": lambda request, *args: None,
            "_record_discovery_progress": lambda request, items: None,
            "_bind_muse_claim_worker": lambda payload, request: payload,
        }
        fn = isolated_callable("wait_muse_commands", namespace)
        response = SimpleNamespace(headers={})
        request = SimpleNamespace(state=SimpleNamespace())
        result = asyncio.run(fn(request, response, limit, wait_seconds, "tenant-a", False))
        return result, response.headers, calls

    def test_ready_job_returned_at_once(self):
        data = {"items": [{"commandId": "job-1"}], "count": 1}
        result, headers, calls = self.run_case(data, wait_seconds=20)
        self.assertEqual(result["items"], data["items"])
        self.assertTrue(result["longPoll"])
        self.assertEqual(headers.get("Cache-Control"), "private, no-store")
        self.assertEqual(calls, [("tenant-a", 1)])

    def test_empty_queue_zero_wait_never_claims(self):
        result, headers, calls = self.run_case({"items": [], "count": 0}, limit=3)
        self.assertEqual(result["items"], [])
        self.assertNotIn("lease", result)
        self.assertEqual(calls, [("tenant-a", 3)])
        self.assertEqual(headers.get("Cache-Control"), "private, no-store")

    def test_short_poll_wrapper_no_cache(self):
        calls = []
        def read(n, t, d):
            calls.append((n, t, d))
            return {"items": [], "count": 0}
        namespace = {
            "_muse_command_list_payload": read,
            "_gateway_video_offer_view": lambda payload, binding: payload,
            "_muse_poll_gate": lambda request, *args: None,
            "_record_discovery_progress": lambda request, items: None,
            "_bind_muse_claim_worker": lambda payload, request: payload,
        }
        fn = isolated_callable("list_muse_commands", namespace)
        response = SimpleNamespace(headers={})
        request = SimpleNamespace(state=SimpleNamespace())
        self.assertEqual(fn(request, response, 2, "tenant-a", "db", False),
                         {"items": [], "count": 0})
        self.assertEqual(calls, [(2, "tenant-a", "db")])
        self.assertEqual(response.headers.get("Cache-Control"), "private, no-store")

    def test_denied_long_poll_never_reads_queue(self):
        denied = {"ok": False, "reason": "worker_not_ready"}
        def unexpected_read(*args):
            self.fail("A denied worker must not read the queue")
        async def in_thread(fn, *args):
            return fn(*args)
        fn = isolated_callable("wait_muse_commands", {
            "_muse_poll_gate": lambda request, *args: denied,
            "run_in_threadpool": in_thread,
            "_gateway_video_offer_view": lambda payload, binding: payload,
            "_read_muse_commands_for_long_poll": unexpected_read,
        })
        response = SimpleNamespace(headers={})
        request = SimpleNamespace(state=SimpleNamespace())
        result = asyncio.run(fn(request, response, 1, 20, "tenant-a", False))
        self.assertEqual(result, {**denied, "longPoll": True, "waitedSeconds": 0})
        self.assertEqual(response.headers.get("Cache-Control"), "private, no-store")

    def test_route_uses_existing_scoped_muse_dependency(self):
        tree = ast.parse(ROUTER.read_text(encoding="utf-8"))
        fn = next(node for node in tree.body
                  if isinstance(node, ast.AsyncFunctionDef)
                  and node.name == "wait_muse_commands")
        self.assertIn("/commands/wait", ast.unparse(fn.decorator_list))
        self.assertIn("Depends(_muse)", ast.unparse(fn.args.defaults))


    def test_gateway_long_poll_uses_direct_view_and_preserves_review_only(self):
        calls = []
        binding = SimpleNamespace(account_id="muse-01")
        async def in_thread(fn, *args):
            return fn(*args)
        def read(*args):
            calls.append(args)
            return {"items": [], "count": 0}
        fn = isolated_callable("wait_muse_commands", {
            "asyncio": asyncio, "run_in_threadpool": in_thread,
            "_gateway_video_offer_binding": lambda request, tenant: binding,
            "_gateway_video_offer_view": lambda payload, selected: {
                **payload, "gatewayOffers": [], "binding": selected},
            "_read_muse_commands_for_long_poll": read,
            "_muse_poll_gate": lambda request, *args: None,
            "_record_discovery_progress": lambda request, items: None,
            "_bind_muse_claim_worker": lambda payload, request: payload,
        })
        request = SimpleNamespace(state=SimpleNamespace())
        response = SimpleNamespace(headers={})
        result = asyncio.run(fn(request,response,2,0,"tenant-a",True))
        self.assertIs(result["binding"], binding)
        self.assertEqual(calls, [("tenant-a",2,False,True)])
        request.state.muse_review_only = True
        asyncio.run(fn(request,response,2,0,"tenant-a",True))
        self.assertEqual(calls[-1], ("tenant-a",2,True))
