"""Isolated CAM HTTP claims, simulated Streamable HTTP and in-memory MP4 receipts."""
import hashlib
from io import BytesIO
import json
import os
import secrets
from unittest import TestCase
from unittest.mock import AsyncMock, Mock, patch

from fastapi import HTTPException
from PIL import Image
from sqlalchemy.orm import Session

from tests import test_muse_claim_atomic as existing
from tests.test_muse_claim_atomic import CID, J, LID, PREFIX, SHA, TENANT, m
from tests.modules.muse_bridge.test_native_video_direct import fixture
from app.modules.muse_bridge import jenca_mcp as p, jenca_runner as runner, jenca_video as v, video_storage


def vertical_video(ms=15000):
    return fixture(ms).replace((288 << 16).to_bytes(4, "big") + (512 << 16).to_bytes(4, "big"),
                               (720 << 16).to_bytes(4, "big") + (1280 << 16).to_bytes(4, "big"))


class Simulator:
    def __init__(self):
        self.calls = []
        self.cost = 480
        self.available = 500
        self.dynamic = False
        self.error_status = None
        self.create_error = None
        self.state = "queued"
        self.expired = False
        self.video = vertical_video()
        self.downloads = 0
        self.ref = False
        self.job_id = 123
        self.content_allowed = True
        self.content_source = "image"
        self.content_category = "identity_document"
        self.content_error = None
        self.content_checks = 0

    def __call__(self, method, path, headers, body, limit):
        if path == "/v1/check-content":
            assert method == "POST" and "Authorization" in headers
            assert b'name="prompt"' in body and b'name="image"' in body and b"PNG" in body
            assert not self.ref
            self.content_checks += 1
            if self.content_error:
                raise self.content_error
            if not self.content_allowed:
                return {}, json.dumps({
                    "allowed": False,
                    "source": self.content_source,
                    "category": self.content_category,
                }).encode()
            return {}, b'{"allowed":true}'
        if path == "/v1/media/upload":
            assert method == "POST" and b'name="file"' in body and b"PNG" in body
            assert "Authorization" in headers
            self.ref = True
            return {}, b'{"url":"/media/uploads/fixture.png"}'
        if path == "/v1/models":
            assert method == "GET" and not headers
            caps = dict(modes=["i2v"], aspectRatios=["9:16", "16:9"], maxRefs=1,
                        resolutions=["720p"], durations=["6s", "15s"], livePricing=self.dynamic)
            model = dict(id=v.MODEL, type="video", is_active=1, is_maintenance=0, caps=caps)
            price = dict(model=v.MODEL, input_mode="i2v", duration="15s", resolution="720p",
                         price_unit="per_video", service_type="video", sell_price=self.cost)
            return {}, json.dumps({"models": [model], "pricing": [dict(price, duration="6s", sell_price=210), price]}).encode()
        if method == "GET":
            assert path == "/media/relay/clip" and limit == p.MAX_VIDEO_BYTES and not headers
            self.downloads += 1
            return {}, self.video
        assert method == "POST" and path == "/mcp" and "Authorization" in headers
        msg = json.loads(body)
        method, params = msg["method"], msg["params"]
        if method == "initialize":
            result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}}
        else:
            assert headers["Mcp-Session-Id"] == "fixture-session"
            if method == "notifications/initialized":
                return {}, b""
            if method == "tools/list":
                fields = {"model": {}, "duration": {}, "resolution": {}, "mode": {}, "aspectRatio": {}}
                definitions = [fields, {**fields, "referenceImages": {}, "prompt": {}},
                               {"jobId": {"type": "integer"}}, {}]
                result = {"tools": [{"name": n, "inputSchema": {"properties": f, "required": list(f)}}
                                    for n, f in zip(p.TOOLS, definitions)]}
            else:
                assert method == "tools/call"
                name, args = params["name"], params["arguments"]
                self.calls.append(name)
                if name == "get_wallet":
                    result = {"structuredContent": {"status": 200,
                              "data": {"wallet": {"available": self.available}}}}
                elif name == "quote_standard_media":
                    assert args["mode"] == "i2v" and args["model"] == v.MODEL
                    assert args["duration"] == "15s" and args["resolution"] == "720p"
                    result = {"content": [{"type": "text", "text": json.dumps({"cost": self.cost})}]}
                elif name == "create_video_job":
                    assert self.ref and args["referenceImages"] == [p.BASE + "/media/uploads/fixture.png"]
                    assert args["aspectRatio"] == "9:16" and args["duration"] == "15s"
                    assert args["resolution"] == "720p"
                    assert "FULL SHIRT" in args["prompt"] and "DESIGN CLOSE-UP" in args["prompt"]
                    assert "take in the view" in args["prompt"] and "Mountain Hiking" not in args["prompt"]
                    assert args["prompt"].count("HARD CUT") == 2
                    assert "Fixed camera and framing" not in args["prompt"]
                    if self.create_error:
                        raise self.create_error
                    result = {"structuredContent": {"status": 201, "data": {"jobId": 123}}}
                    if self.error_status:
                        result = {"isError": True, "structuredContent": {
                            "status": self.error_status, "data": {"error": "fixture"},
                            "retryAfterSeconds": 120}}
                else:
                    assert name == "get_job" and args == {"jobId": 123}
                    result = {"structuredContent": {"status": 200, "data": {"job": {"id": self.job_id, "model": v.MODEL,
                              "status": self.state, "outputs_expired": self.expired,
                              "outputs": ["/media/relay/clip"]}}}}
        rpc = json.dumps({"jsonrpc": "2.0", "result": result, "id": msg["id"]}).encode()
        if method == "initialize":
            return {"mcp-session-id": "fixture-session"}, rpc
        return {"content-type": "text/event-stream"}, b"event: message\ndata: " + rpc + b"\n\n"


class RouteTests(TestCase):
    def setUp(self):
        self.setup_claim()

    def setup_claim(self, backup=False):
        case = existing.AtomicClaimTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        from tests.test_jenca_pack import seed
        seed(case.engine)
        self.case = case
        self.client = case.client
        self.client._transport.raise_server_exceptions = True
        self.sim = Simulator()
        self.muse = Mock(return_value=runner.Step("muse_callback"))
        client = p.Jenca
        self.secret = secrets.token_urlsafe(32)
        self.enterContext(patch.dict("os.environ", {"CAM_JENCA_MODE": "muse_first" if backup else "jenca_first",
            "CAM_JENCA_PAID_ENABLED": "true",
            "CAM_JENCA_MODEL": v.MODEL, "CAM_JENCA_MAX_CREDITS": "480", "JENCA_API_KEY": self.secret}))
        self.enterContext(patch.object(p, "Jenca", side_effect=lambda key: client(key, self.sim)))
        if backup:
            headers = case.headers
            case.headers = lambda *a: {**headers(*a), v.FALLBACK_HEADER: v.FALLBACK}
        grant = case.command_claim().json()
        self.claim = grant
        config = {"videoProvider": grant["videoJobClaim"]["videoProvider"], "videoClaimAllowed": True}
        reply = case.video_claim(grant["videoJobClaim"]["body"])
        case.assert_video_response(reply)
        with Session(case.engine) as db:
            r = db.get(J, (TENANT, LID)).output_receipts
            plan = r["story_contract_v33"]["heroGenerationPlans"]["9:16"]
        out = BytesIO()
        Image.new("RGB", (720, 1280), "navy").save(out, format="PNG")
        self.kw = dict(config=config, listing_id=LID, aspect="vertical", command_id=CID,
                       command_lease=grant["lease"], job_lease=reply.json()["lease"], artwork_sha=SHA,
                       hero_id=plan["heroRequestId"], reference=out.getvalue(), mime="image/png",
                       source_qa="approved", age_qa="adult_confirmed", phase="new",
                       reviewed_opening_sha=runner.opening_request(config)[1],
                       opening_collar_clear=True, opening_limbs_natural=True)
        self.worker = "muse-01"

    def post(self, path, headers, body):
        self.reply = self.client.post(path, headers={**self.case.headers(self.worker), **headers}, content=body)
        return self.reply

    def step(self, **changes):
        return runner.render_step(self.post, self.muse, **{**self.kw, **changes})

    def saved(self):
        with Session(self.case.engine) as db:
            return db.get(J, (TENANT, LID)).output_receipts

    def upload(self, content, qa=None):
        headers = {**self.case.headers(), **(qa or {}), "Content-Type": "video/mp4",
                   "X-Muse-Lease": self.kw["job_lease"], "X-CAM-Motion-Version": m.STORY_VERSION,
                   "X-CAM-Story-Output-Contract": m.LITE_OUTPUT, "X-CAM-Story-Source-Contract": m.LITE_SOURCE}
        return self.client.post(PREFIX + "/jobs/" + LID + "/videos/vertical", headers=headers, content=content)

    def test_no_jenca_post_if_gallery_shrinks_after_claim(self):
        from tests.test_jenca_pack import photo
        with Session(self.case.engine) as db:
            db.delete(photo(db, 3))
            db.commit()
        with self.assertRaises(runner.Reconcile):
            self.step()
        self.assertEqual(self.reply.status_code, 409)
        self.assertFalse(self.sim.calls)

    def test_vertical_profile_and_legacy_runner_cannot_spend(self):
        contract = self.kw["config"]["videoProvider"]
        self.assertEqual((contract["duration"], contract["aspectRatio"]), ("15s", "9:16"))
        self.assertEqual(contract["minimumShots"], 2)
        self.assertTrue(contract["mandatoryCut"])
        def legacy(path, headers, body):
            headers.pop("X-CAM-Jenca-Contract")
            return self.post(path, headers, body)
        with self.assertRaises(runner.Reconcile):
            runner.render_step(legacy, self.muse, **self.kw)
        self.assertEqual(self.reply.status_code, 409)
        self.assertFalse(self.sim.calls)
        self.assertFalse(self.sim.ref)

    def test_story_opening_is_pinned_and_reviewed(self):
        plan = self.saved()["videoWorkScope"]["jencaOpening"]
        self.assertEqual(plan, self.kw["config"]["videoProvider"]["jencaOpening"])
        self.assertIn("iPhone", plan["referenceImagePrompt"])
        with self.assertRaises(runner.Reconcile):
            self.step(reviewed_opening_sha="0"*64)
        def stripped(path, headers, body):
            headers.pop("X-CAM-Jenca-Opening")
            return self.post(path, headers, body)
        with self.assertRaises(runner.Reconcile):
            runner.render_step(stripped, self.muse, **self.kw)
        self.assertFalse(self.sim.calls)

    def test_legacy_accepted_result_is_only_polled(self):
        self.step()
        with Session(self.case.engine) as db:
            job = db.get(J, (TENANT, LID))
            saved = job.output_receipts
            entry = dict(saved[v.JOURNAL]["9:16"])
            entry.pop("profile")
            entry.pop("targetDurationSeconds")
            job.output_receipts = {**saved, v.JOURNAL: {"9:16": entry}}
            db.commit()
        self.sim.state = "completed"
        self.sim.video = fixture()
        self.assertEqual(self.step(phase="poll").mp4, self.sim.video)
        self.assertEqual(self.sim.calls.count("create_video_job"), 1)

    def test_old_cap_cannot_buy_new_video(self):
        with patch.dict(os.environ, {"CAM_JENCA_MAX_CREDITS": "210"}):
            self.assertEqual(self.step().state, "muse_callback")
        self.assertFalse(self.sim.ref)
        self.assertNotIn("create_video_job", self.sim.calls)

    def test_default_order_never_enables_billing(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(v.contract()["order"], ["jenca", "muse"])
            self.assertFalse(v.configured())
        with patch.dict(os.environ, {}):
            del os.environ["CAM_JENCA_MODE"]
            self.assertTrue(v.configured())
            self.assertEqual(self.step().state, "poll")
            self.muse.assert_not_called()

    def test_jenca_first_insufficient_credit_falls_back_only_once(self):
        self.sim.available = 0
        self.assertEqual(runner.dispatch(self.post, self.muse, Mock(), **self.kw).state, "muse_callback")
        self.assertFalse(self.sim.ref)
        self.assertNotIn("create_video_job", self.sim.calls)
        with self.assertRaises(runner.Reconcile):
            self.step()
        self.muse.assert_called_once()

    def test_submit_poll_download_and_cam_receipt(self):
        self.assertEqual(self.step().state, "poll")
        self.assertEqual(self.step(phase="poll").state, "poll")
        self.sim.state = "completed"
        step = self.step(phase="poll")
        self.assertEqual(step.state, "native_qa")
        self.assertEqual(step.mp4, self.sim.video)
        self.assertEqual(self.sim.calls.count("create_video_job"), 1)
        self.muse.assert_not_called()
        self.assertNotIn(self.secret, str(self.saved()))
        self.assertNotIn("/media/", str(self.saved()))
        digest = hashlib.sha256(step.mp4).hexdigest()
        saved = {"sha256": digest, "aspectRatio": "9:16", "storageVerified": True,
                 "storage_provider": "google_drive_managed", "drive_file_id": "fixture-file",
                 "relativeFolder": f"listing_{LID}/design_{SHA[:16]}_front/video_ugc",
                 "drive_folder_id": "fixture-dir"}
        with patch.object(video_storage, "store_muse_video", AsyncMock(return_value=saved)) as storage:
            self.assertEqual(self.upload(fixture(5900)).status_code, 409)
            storage.assert_not_called()
            self.assertEqual(self.upload(step.mp4).status_code, 409)
            evidence = dict(full_shirt_ms=1100, hard_cut_ms=4990, close_up_ms=6700,
                            print_matches=True, continuity=True)
            wrong = runner.shot_qa_headers(fixture(), **evidence)
            self.assertEqual(self.upload(step.mp4, wrong).status_code, 409)
            self.assertEqual(self.upload(step.mp4, {v.story.QA_HEADER: digest + ":400:700:600"}).status_code, 409)
            storage.assert_not_called()
            qa = runner.shot_qa_headers(step.mp4, **evidence)
            self.assertEqual(self.upload(step.mp4, qa).status_code, 409)
            qa = runner.story_qa_headers(step.mp4, action=True, handheld=True, audio=True,
                                         payoff=True, clear_collar=True, natural_limbs=True, **evidence)
            response = self.upload(step.mp4, qa)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["videoContentQa"], "pending_review")
            self.assertTrue(self.upload(step.mp4, qa).json()["reused"])
            self.assertEqual(storage.await_args.kwargs["required_duration_seconds"], v.story.BOUNDS)
            self.assertEqual(self.saved()["drive_uploads"]["9:16"]["jencaShotQa"]["hardCutMs"], 4990)
            storage.assert_awaited_once()
            self.assertEqual(storage.await_args.kwargs["mp4"], self.sim.video)
            with self.assertRaises(runner.Reconcile):
                self.step()
            self.assertEqual(self.sim.calls.count("create_video_job"), 1)

    def test_quote_over_cap_routes_once_without_upload(self):
        self.sim.dynamic = True
        self.sim.cost = 481
        self.assertEqual(self.step().state, "muse_callback")
        self.assertFalse(self.sim.ref)
        self.assertEqual(self.sim.calls, ["quote_standard_media"])
        with self.assertRaises(runner.Reconcile):
            self.step()
        self.muse.assert_called_once()

    def test_rejected_create_switches_once(self):
        self.sim.create_error = p.Rejected()
        self.assertEqual(self.step().state, "muse_callback")
        self.assertEqual(self.sim.calls.count("create_video_job"), 1)
        self.muse.assert_called_once()

    def test_lost_submit_response_fences_both_providers(self):
        self.sim.create_error = p.Unavailable()
        for _ in range(2):
            with self.assertRaises(runner.Reconcile):
                self.step()
        self.assertEqual(self.saved()[v.JOURNAL]["9:16"]["state"], "submitting")
        self.assertEqual(self.sim.calls.count("create_video_job"), 1)
        self.assertEqual(self.upload(fixture()).status_code, 409)
        self.muse.assert_not_called()

    def test_refusal_is_no_permission_to_fallback(self):
        self.sim.create_error = p.Refusal()
        with self.assertRaises(runner.Reconcile):
            self.step()
        self.muse.assert_not_called()

    def test_content_policy_rejection_blocks_upload_billing_and_muse_fallback(self):
        self.sim.content_allowed = False
        self.sim.content_source = "image"
        self.sim.content_category = "identity_document"
        with self.assertRaises(runner.Reconcile):
            self.step()
        self.assertEqual(self.reply.status_code, 409)
        self.assertEqual(self.sim.content_checks, 1)
        self.assertFalse(self.sim.ref)
        self.assertNotIn("create_video_job", self.sim.calls)
        self.assertFalse(v.pending(self.saved()))
        self.muse.assert_not_called()

    def test_content_check_unavailable_holds_without_uploading_reference(self):
        self.sim.content_error = p.Unavailable()
        self.assertEqual(self.step().state, "muse_callback")
        self.assertEqual(self.sim.content_checks, 1)
        self.assertFalse(self.sim.ref)
        self.assertNotIn("create_video_job", self.sim.calls)

    def test_wrong_job_expired_and_failed_are_held(self):
        self.step()
        for self.sim.job_id, self.sim.state, self.sim.expired in (
                (456, "completed", False), (123, "completed", True), (123, "failed", False)):
            with self.assertRaises(runner.Reconcile):
                self.step(phase="poll")
        self.assertEqual(self.sim.downloads, 0)
        self.muse.assert_not_called()

    def test_malformed_and_too_long_result_never_saved(self):
        self.step()
        self.sim.state = "completed"
        for self.sim.video in (b"bad", fixture(15000), vertical_video(6000), vertical_video(12000),
                               vertical_video(14740), vertical_video(15260), vertical_video(0)):
            with self.assertRaises(runner.Reconcile):
                self.step(phase="poll")
        self.assertEqual(self.saved()[v.JOURNAL]["9:16"]["state"], "accepted")
        self.muse.assert_not_called()

    def test_wrong_lease_worker_source_aspect_or_qa(self):
        for kw in (dict(job_lease="x"*44), dict(command_lease="x"*44), dict(artwork_sha="c"*64),
                   dict(aspect="horizontal"), dict(hero_id="changed"), dict(reference=b"bad"),
                   dict(age_qa="uncertain"), dict(source_qa="pending"), dict(phase="poll")):
            with self.assertRaises(runner.Reconcile):
                self.step(**kw)
        self.worker = "muse-02"
        with self.assertRaises(runner.Reconcile):
            self.step()
        self.assertEqual(self.sim.calls, [])
        self.muse.assert_not_called()

    def test_mode_default_disabled_and_missing_settings(self):
        for key in ("CAM_JENCA_PAID_ENABLED", "CAM_JENCA_MODE", "CAM_JENCA_MODEL", "JENCA_API_KEY", "CAM_JENCA_MAX_CREDITS"):
            with patch.dict("os.environ", {key: ""}):
                with self.assertRaises(runner.Reconcile):
                    self.step()
                self.assertEqual(self.reply.status_code, 404)
        self.assertEqual(self.sim.calls, [])
        self.muse.assert_not_called()

    def test_ambiguous_cam_response_never_means_fallback(self):
        with self.assertRaises(runner.Reconcile):
            runner.render_step(Mock(side_effect=TimeoutError()), self.muse, **self.kw)
        self.muse.assert_not_called()


class ContractTests(TestCase):
    def test_default_continuous_queue_is_vertical_only(self):
        with patch.dict(os.environ, {"CAM_MUSE_CONTINUOUS_GEN_ENABLED": "true"}):
            os.environ.pop("CAM_MUSE_ASPECT_PHASE", None)
            self.assertEqual(m._video_aspect_phase(), "vertical_only")
            self.assertEqual(m._phase_required_aspects(), ["9:16"])
            self.assertEqual(v.contract()["version"], runner.VERSION)

    def test_contextual_story_and_shot_review(self):
        self.assertNotEqual(v.story.prompt("birthday"), v.story.prompt("pets"))
        self.assertEqual(v.story.prompt("untrusted title"), v.story.prompt("everyday"))
        for overrides in ({"print_matches": False}, {"continuity": None},
                          {"hard_cut_ms": 9999}, {"close_up_ms": 15000}, {"full_shirt_ms": -1}):
            evidence = dict(full_shirt_ms=1200, hard_cut_ms=4800, close_up_ms=7000,
                            print_matches=True, continuity=True)
            with self.assertRaises(runner.Reconcile):
                runner.shot_qa_headers(vertical_video(), **{**evidence, **overrides})

    def test_no_landscape_or_six_second_price_substitution(self):
        http = Mock()
        with self.assertRaises(p.Refusal):
            p.catalog_price(http, v.MODEL, "16:9")
        http.assert_not_called()
        _, raw = Simulator()("GET", "/v1/models", {}, None, 1)
        data = json.loads(raw)
        data["pricing"].pop()
        http.return_value = {}, json.dumps(data).encode()
        with self.assertRaises(p.Refusal):
            p.catalog_price(http, v.MODEL, "9:16")
        data["models"][0]["caps"]["durations"] = ["6s"]
        http.return_value = {}, json.dumps(data).encode()
        with self.assertRaises(p.Unavailable):
            p.catalog_price(http, v.MODEL, "9:16")

    def test_bad_media_paths(self):
        for value in ("http://" + p.HOST + "/media/a", "//localhost/media/a", "/mcp",
                      "https://user@" + p.HOST + "/media/file", "/media/a#b", "/media/%2e%2e/a"):
            with self.assertRaises(p.Refusal):
                p.media_path(value)

    def test_dns_rejects_mixed_addresses_before_connection(self):
        rows = [(2, 1, 6, "", (ip, 443)) for ip in ("1.1.1.1", "127.0.0.1")]
        with patch.object(p.socket, "getaddrinfo", return_value=rows), patch.object(p.socket, "socket") as sock:
            with self.assertRaises(p.Refusal):
                p._PinnedHTTPS(p.HOST).connect()
            sock.assert_not_called()

    def test_invalid_prices(self):
        for value in (None, True, -1, 0, 1.5, "210"):
            with self.assertRaises(p.Refusal):
                p._amount({"cost": value})

    def test_bad_rpc_or_missing_id(self):
        with self.assertRaises(p.Unavailable):
            p._reply({}, b'{"jsonrpc":"2.0","id":9,"result":{}}', 1)
        with self.assertRaises(p.Refusal):
            p._reply({}, b'{"jsonrpc":"2.0","id":1,"error":{"code":-32602}}', 1)


# AtomicClaimTests stubs the normal readiness gate. Restore the actual gate
# for cooldown cases and stub only its read-only registry dependencies.
_gate = m._assert_muse_executor_ready


class CooldownTests(TestCase):
    step = RouteTests.step
    post = RouteTests.post
    saved = RouteTests.saved
    upload = RouteTests.upload

    def setUp(self):
        RouteTests.setup_claim(self, backup=True)
        self.enterContext(patch.object(m, "_assert_muse_executor_ready", _gate))
        self.cool = {"cooldownActive": True, "secondsRemaining": 60,
                     "reason": "video_daily_budget_exhausted"}
        self.route = {"dispatchMode": "worker_driven", "eligibleWorkers": [],
                      "registeredWorkers": ["muse-01", "muse-02"]}
        self.ready = {"ready": True}
        self.enterContext(patch.object(m, "worker_execution_readiness", return_value=self.ready))
        self.enterContext(patch.object(m, "cooldown_status", return_value=self.cool))
        self.enterContext(patch.object(m, "failover_status", return_value=self.route))
        self.config = self.kw["config"]
        self.config.update(videoClaimAllowed=False, cooldown=self.cool)
        self.config["videoProvider"]["fallbackClaimAllowed"] = True

    def test_jenca_first_works_even_while_muse_cools(self):
        with patch.dict(os.environ, {"CAM_JENCA_MODE": "jenca_first"}):
            self.config["videoProvider"].update(v.contract())
            self.assertEqual(runner.claim_headers(self.config), {v.FALLBACK_HEADER: v.FALLBACK})
            self.assertEqual(self.step(backup_claim=True).state, "poll")
            self.cool.update(cooldownActive=False, secondsRemaining=0)
            self.config.update(videoClaimAllowed=True)
            self.sim.state = "completed"
            self.assertEqual(self.step(backup_claim=True, phase="poll").mp4, self.sim.video)
            self.assertEqual(self.sim.calls.count("create_video_job"), 1)
            self.muse.assert_not_called()

    def test_jenca_rejected_while_muse_cools_never_routes_back(self):
        with patch.dict(os.environ, {"CAM_JENCA_MODE": "jenca_first"}):
            self.config["videoProvider"].update(v.contract())
            self.sim.error_status = 429
            with self.assertRaises(runner.Reconcile):
                self.step(backup_claim=True)
            self.assertEqual(self.reply.status_code, 503)
            self.muse.assert_not_called()

    def test_muse_ready_stays_on_muse(self):
        self.config.update(videoClaimAllowed=True, cooldown={"cooldownActive": False})
        self.assertEqual(runner.claim_headers(self.config), {})
        self.assertEqual(self.step().state, "muse_callback")
        self.assertEqual(self.sim.calls, [])
        with self.assertRaises(runner.Reconcile):
            self.step(backup_claim=True)
        self.muse.assert_called_once()

    def test_confirmed_cooldown_only_then_poll_after_reset(self):
        self.assertEqual(runner.claim_headers(self.config), {v.FALLBACK_HEADER: v.FALLBACK})
        self.assertEqual(self.step(phase="rejected_before_render").state, "poll")
        self.cool.update(cooldownActive=False, secondsRemaining=0)
        self.config.update(videoClaimAllowed=True)
        self.route["eligibleWorkers"] = ["muse-01"]
        self.sim.state = "completed"
        self.assertEqual(self.step(phase="poll").mp4, self.sim.video)
        self.assertEqual(self.sim.calls.count("create_video_job"), 1)
        self.muse.assert_not_called()

    def test_other_muse_or_stale_config_never_spends(self):
        for worker in ("muse-01", "muse-02", "muse-03"):
            self.route.update(eligibleWorkers=[worker])
            with self.assertRaises(runner.Reconcile):
                self.step()
        self.route["eligibleWorkers"] = []
        self.cool["secondsRemaining"] = 0
        with self.assertRaises(runner.Reconcile):
            self.step()
        self.assertEqual(self.sim.calls, [])
        self.muse.assert_not_called()

    def test_ambiguous_handoff_and_manual_pause(self):
        with self.assertRaises(runner.Reconcile):
            self.step(phase="unknown")
        with patch.object(m, "manual_worker_allowed", return_value=False):
            with self.assertRaises(runner.Reconcile):
                self.step()
        with patch.dict("os.environ", {"CAM_JENCA_PAID_ENABLED": "false"}):
            with self.assertRaises(runner.Reconcile):
                self.step()
        self.assertFalse(self.sim.ref)
        self.assertEqual(self.sim.calls, [])

    def test_no_credit_or_over_cap_no_media_or_cooling_muse(self):
        self.sim.available = 0
        with self.assertRaises(runner.Reconcile):
            self.step()
        self.sim.available = 500
        self.sim.cost = 481
        with self.assertRaises(runner.Reconcile):
            self.step()
        self.assertFalse(self.sim.ref)
        self.assertNotIn("create_video_job", self.sim.calls)
        self.muse.assert_not_called()

    def test_reservation_protects_unknown_task(self):
        self.sim.error_status = 503
        for _ in range(2):
            with self.assertRaises(runner.Reconcile):
                self.step()
        self.assertTrue(v.pending(self.saved()))
        self.assertEqual(self.sim.calls.count("create_video_job"), 1)
        self.assertEqual(self.upload(fixture()).status_code, 409)
        self.muse.assert_not_called()

    def test_structured_rejection_is_not_a_muse_permit(self):
        self.sim.error_status = 402
        with self.assertRaises(runner.Reconcile):
            self.step()
        self.assertFalse(v.pending(self.saved()))
        self.muse.assert_not_called()

    def test_backup_claim_blocks_non_jenca_upload(self):
        self.assertTrue(self.saved()["videoWorkScope"]["jencaOnly"])
        self.assertEqual(self.upload(fixture()).status_code, 409)
        self.assertEqual(self.sim.calls, [])

    def test_cooldown_ends_during_preflight(self):
        orig = self.sim.__class__.__call__
        def transport(sim, *args):
            result = orig(sim, *args)
            if args[1] == "/v1/media/upload":
                self.route.update(eligibleWorkers=["muse-02"])
            return result
        with patch.object(Simulator, "__call__", transport):
            with self.assertRaises(runner.Reconcile):
                self.step()
        self.assertNotIn("create_video_job", self.sim.calls)
        self.muse.assert_not_called()


    def test_lease_expiry_during_post_keeps_id_but_blocks_delivery(self):
        original = Simulator.__call__

        def transport(sim, *args):
            reply = original(sim, *args)
            if sim.calls and sim.calls[-1] == "create_video_job":
                with Session(self.case.engine) as db:
                    db.get(J, (TENANT, LID)).lease_expires_at = existing.NOW
                    db.commit()
            return reply
        with patch.object(Simulator, "__call__", transport):
            self.assertEqual(self.step().state, "poll")
        self.assertEqual(self.saved()[v.JOURNAL]["9:16"]["id"], "123")
        with self.assertRaises(runner.Reconcile):
            self.step(phase="poll")
        self.assertEqual(self.sim.downloads, 0)

    def test_automatic_switch_only_after_confirmed_429(self):
        cold = self.config
        warm = {**cold, "videoClaimAllowed": True, "cooldown": {"cooldownActive": False}}
        self.muse.return_value = runner.MuseRejectedBeforeRender(120, "provider_rate_limit")
        def post(path, headers, body):
            if path.endswith("/workers/cooldown"):
                self.assertEqual(json.loads(body)["providerStatus"], 429)
                resp = Mock(status_code=200)
                resp.json.return_value = {"ok": True}
                return resp
            self.assertEqual(headers["X-CAM-Render-State"], "rejected_before_render")
            return self.post(path, headers, body)
        result = runner.dispatch(post, self.muse, lambda: cold, **{**self.kw, "config": warm})
        self.assertEqual(result.state, "poll")
        self.muse.assert_called_once()
        self.assertEqual(self.sim.calls.count("create_video_job"), 1)

    def test_muse_timeout_never_starts_jenca(self):
        warm = {**self.config, "videoClaimAllowed": True}
        self.muse.side_effect = TimeoutError()
        post = Mock()
        with self.assertRaises(TimeoutError):
            runner.dispatch(post, self.muse, Mock(), **{**self.kw, "config": warm})
        post.assert_not_called()
        self.assertEqual(self.sim.calls, [])

    def test_unacknowledged_cooldown_never_starts_jenca(self):
        warm = {**self.config, "videoClaimAllowed": True}
        self.muse.return_value = runner.MuseRejectedBeforeRender(120, "provider_rate_limit")
        refresh = Mock()
        with self.assertRaises(runner.Reconcile):
            runner.dispatch(Mock(return_value=Mock(status_code=503)), self.muse, refresh,
                            **{**self.kw, "config": warm})
        refresh.assert_not_called()
        self.assertEqual(self.sim.calls, [])

    def test_disabled_preserves_legacy_muse(self):
        plain = {"videoClaimAllowed": True}
        self.assertEqual(runner.dispatch(Mock(), self.muse, Mock(),
                                        **{**self.kw, "config": plain}).state, "muse_callback")
        self.muse.assert_called_once()
        self.assertEqual(self.sim.calls, [])

    def test_rate_limit_does_not_restart_muse(self):
        self.sim.error_status = 429
        with self.assertRaises(runner.Reconcile):
            self.step()
        self.assertEqual(self.reply.headers["Retry-After"], "120")
        self.assertFalse(v.pending(self.saved()))
        self.muse.assert_not_called()

    def test_disabled_with_realistic_settings_has_no_external_effects(self):
        with patch.dict("os.environ", {"CAM_JENCA_PAID_ENABLED": ""}):
            self.assertFalse(v.configured())
            self.assertFalse(v.available("muse-01", self.cool, self.route))
            with self.assertRaises(runner.Reconcile):
                self.step()
        self.assertEqual(self.reply.status_code, 404)
        self.assertFalse(self.sim.ref)
        self.assertEqual(self.sim.calls, [])

    def test_reconciliation_survives_flag_change_and_expiry(self):
        self.sim.create_error = TimeoutError()
        with self.assertRaises(runner.Reconcile):
            self.step()
        with Session(self.case.engine) as db, patch.dict("os.environ", {"CAM_JENCA_PAID_ENABLED": ""}):
            job = db.get(J, (TENANT, LID))
            cmd = db.get(existing.C, (TENANT, CID))
            job.lease_expires_at = cmd.lease_expires_at = existing.NOW
            self.assertIsNone(m._eligible_phase(db, TENANT, job, cmd))
        self.muse.assert_not_called()


class FallbackAdmission(TestCase):
    def test_jenca_primary_poll_and_both_claims(self):
        self.check_claims("jenca_first")

    def test_end_to_end_poll_and_both_claims(self):
        self.check_claims("muse_first")

    def check_claims(self, mode):
        case = existing.AtomicClaimTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        from tests.test_jenca_pack import seed
        seed(case.engine)
        case.client._transport.raise_server_exceptions = True
        self.enterContext(patch.dict("os.environ", {
            "CAM_JENCA_MODE": mode, "CAM_JENCA_PAID_ENABLED": "true",
            "CAM_JENCA_MODEL": v.MODEL, "CAM_JENCA_MAX_CREDITS": "480",
            "JENCA_API_KEY": secrets.token_urlsafe(32)}))
        self.enterContext(patch.object(m, "_assert_muse_executor_ready", _gate))
        own = dict(cooldownActive=True, secondsRemaining=60, reason="provider_rate_limit",
                   cooldownUntilUtc=existing.NOW.isoformat())
        route = dict(dispatchMode="worker_driven", eligibleWorkers=["muse-02"],
                     registeredWorkers=["muse-01", "muse-02"])
        self.enterContext(patch.object(m, "cooldown_status", return_value=own))
        self.enterContext(patch.object(m, "failover_status", return_value=route))
        self.enterContext(patch.object(m, "worker_execution_readiness", return_value={"ready": True}))
        h = {**case.headers(), v.FALLBACK_HEADER: v.FALLBACK}
        discover = PREFIX + "/commands"
        claim = discover + "/" + CID + "/claim"
        self.assertEqual(case.client.get(discover, headers=h).json()["count"], 0)
        self.assertEqual(case.client.post(claim, headers=h).status_code, 409)
        route.update(eligibleWorkers=[])
        self.assertEqual(case.client.get(discover, headers=case.headers()).json()["count"], 0)
        self.assertEqual(case.command_claim().status_code, 429)
        from tests.test_jenca_pack import photo, f
        with Session(case.engine) as db:
            photo(db, 3).pack_id = "prior"
            db.commit()
        self.assertEqual(case.client.get(discover, headers=h).json()["count"], 0)
        self.assertEqual(case.client.post(claim, headers=h).status_code, 409)
        with Session(case.engine) as db:
            db.get(f.Image, (TENANT, LID, "prior", 3)).pack_id = "active"
            db.commit()
        response = case.client.get(discover, headers=h)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["items"][0]["commandId"], CID)
        grant = case.client.post(claim, headers=h)
        self.assertEqual(grant.status_code, 200, grant.text)
        body = grant.json()["videoJobClaim"]["body"]
        self.assertEqual(case.video_claim(body).status_code, 429)
        reply = case.client.post(PREFIX + "/jobs/" + LID + "/claim", headers=h, json=body)
        case.assert_video_response(reply)
        with Session(case.engine) as db:
            self.assertTrue(db.get(J, (TENANT, LID)).output_receipts["videoWorkScope"]["jencaOnly"])
