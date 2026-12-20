"""Exercise actual command/job claim HTTP routes on an isolated SQLite DB.

No renderer, production credentials, Drive writes, or production job claims.
"""
import hashlib
from datetime import datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.database import get_db
from app.modules.processing.model import ProcessingJobModel as P
from app.modules.muse_bridge import router as m
from app.modules.muse_bridge.model import CamMuseCommand as C, CamMuseJob as J

TENANT = "test-tenant"
LID = "123456789"
SHA = "a"*64
CID = str(uuid4())
PREFIX = "/api/v1/muse-bridge"
NOW = datetime(2026,11,25,4,tzinfo=timezone.utc)


class AtomicClaimTests(TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite+pysqlite:///:memory:",
            connect_args={"check_same_thread":False},poolclass=StaticPool)
        self.addCleanup(self.engine.dispose)
        from app.modules.etsy_spy.model import EtsySpyListingIdeaLifecycle
        for model in (P,J,C,EtsySpyListingIdeaLifecycle):
            model.__table__.create(self.engine)
        with Session(self.engine) as db:
            db.add(J(tenant_id=TENANT,listing_key=LID,picked_at=NOW,
                title="Mountain Hiking T Shirt",artwork_sha256=SHA,
                artwork_asset_path="/api/v1/etsy-spy/image-agents/designs/12345678-1234-1234-1234-123456789abc/"+("b"*24)+"/original",
                source_state="ready_for_muse",status="pending",attempts=0,
                output_receipts={"visual_qa":{"verdict":"pass","artwork_sha256":SHA}}))
            db.add(C(tenant_id=TENANT,command_id=CID,listing_key=LID,
                action="create_video",phase="create_video",request_id="test-atomic-claim",
                artwork_sha256=SHA,status="pending",attempts=0,details={}))
            db.add(P(id="12345678-1234-1234-1234-123456789abc",
                tenant_id=TENANT,job_type="etsy_design_extract",entity_type="etsy_listing",entity_id=LID,
                idempotency_key="initial-source",status="completed",created_at=NOW,
                payload_json={"source":{"url":"https://i.etsystatic.com/test.jpg"},
                              "design_assets":[{"id":"b"*24,"position":"front","variant":1,
                                "method":"imagegen","artwork_kind":"native_master_v2","output_sha256":SHA}]}))
            db.commit()
        app=FastAPI()
        app.include_router(m.router)
        def test_auth(request:Request):
            worker=request.headers.get("X-Test-Worker")
            if worker not in ("muse-01","muse-02"):
                raise HTTPException(401)
            request.state.muse_worker_id=worker
            return TENANT
        def session():
            with Session(self.engine) as db:
                yield db
        app.dependency_overrides[m._muse]=test_auth
        app.dependency_overrides[get_db]=session
        self.client=TestClient(app,raise_server_exceptions=False)
        self.addCleanup(self.client.close)
        for context in (
            patch.dict("os.environ",{
                "CAM_MUSE_STORY_V33_ENABLED":"true",
                "CAM_MUSE_STORY_V33_BULK_ENABLED":"true",
                "CAM_MUSE_STORY_LITE_ENABLED":"true",
                "CAM_MUSE_CONTINUOUS_GEN_ENABLED":"true",
                "CAM_MUSE_ASPECT_PHASE":"vertical_first",
                "CAM_MUSE_LATEST_ARTWORK_ENABLED":"true",
            }),
            patch.object(m,"_muse_dual_enabled",return_value=True),
            patch.object(m,"_assert_muse_executor_ready",return_value=None),
            patch.object(m,"_utc",return_value=NOW),
        ):
            context.start()
            self.addCleanup(context.stop)

    def headers(self,worker="muse-01"):
        return {"X-Test-Worker":worker,"X-CAM-Muse-Policy-Version":m.POLICY_VERSION}

    def command_claim(self):
        return self.client.post(PREFIX+"/commands/"+CID+"/claim",headers=self.headers())

    def video_claim(self,body,worker="muse-01"):
        return self.client.post(PREFIX+"/jobs/"+LID+"/claim",json=body,
                                headers=self.headers(worker))

    def claimed_command_body(self):
        response=self.command_claim()
        self.assertEqual(response.status_code,200,response.text)
        result=response.json()
        self.assertEqual(result["nextAction"],"create_video")
        self.assertEqual(result["videoJobClaim"]["creativePolicy"],m.LITE_POLICY)
        self.assertEqual(result["artworkSource"]["expectedSha256"],SHA)
        self.assertEqual(result["videoJobClaim"]["body"]["worker"],"muse-01")
        with Session(self.engine) as db:
            cmd=db.get(C,(TENANT,CID))
            self.assertEqual(cmd.lease_hash,hashlib.sha256(result["lease"].encode()).hexdigest())
            self.assertEqual(cmd.status,"claimed")
        return result["videoJobClaim"]["body"]

    def assert_job_unclaimed(self):
        with Session(self.engine) as db:
            job=db.get(J,(TENANT,LID))
            self.assertEqual(job.status,"pending")
            self.assertEqual(job.attempts,0)
            self.assertIsNone(job.lease_hash)
            self.assertIsNone(job.lease_expires_at)
            self.assertEqual(job.output_receipts,{"visual_qa":{"verdict":"pass","artwork_sha256":SHA}})
            self.assertEqual(db.get(C,(TENANT,CID)).status,"claimed")

    def assert_video_response(self,response):
        self.assertEqual(response.status_code,200,response.text)
        result=response.json()
        self.assertEqual(result["job"]["artworkSource"]["assetVariant"],"original")
        self.assertEqual(result["job"]["artworkSource"]["expectedSha256"],SHA)
        self.assertEqual(result["job"]["videoSpec"]["creativePolicy"],m.LITE_POLICY)
        self.assertEqual(result["job"]["videoSpec"]["targetDurationSeconds"],6)
        self.assertEqual(result["job"]["videoSpec"]["requiredVideoAspectRatios"],["9:16"])
        with Session(self.engine) as db:
            job=db.get(J,(TENANT,LID))
            self.assertEqual(job.status,"claimed")
            self.assertEqual(job.attempts,1)
            self.assertEqual(job.lease_hash,hashlib.sha256(result["lease"].encode()).hexdigest())
            self.assertEqual(job.output_receipts["museWorkerOwner"],"muse-01")
            self.assertEqual(job.output_receipts["story_contract_v33"]["creativePolicy"],m.LITE_POLICY)

    def _auto_command_body(self):
        from app.modules.muse_bridge import queue_recovery as queue
        from sqlalchemy import select
        with Session(self.engine) as db:
            job = db.get(J, (TENANT, LID))
            job.status = job.source_state = "qa_hold"
            job.artwork_asset_path = None
            job.product_image_url = "https://i.etsystatic.com/test.jpg"
            job.output_receipts = {}
            cmd = db.get(C, (TENANT, CID))
            cmd.phase = cmd.action = "review_artwork"
            cmd.details = {"origin": queue.POLICY}
            db.commit()
            result = queue.reconcile_queue(db, TENANT, NOW)
            self.assertEqual(result["sourceAutoApproved"], 1)
            cmd_id = db.scalar(select(C.command_id).where(C.status == "pending"))
        response = self.client.post(PREFIX+"/commands/"+cmd_id+"/claim", headers=self.headers())
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["nextAction"], "create_video")
        return response.json()["videoJobClaim"]["body"]

    @patch("app.modules.muse_bridge.source_auto_approval.TENANT", TENANT)
    def test_auto_source_http_claim_once(self):
        body = self._auto_command_body()
        self.assert_video_response(self.video_claim(body))
        self.assertEqual(self.video_claim(body).status_code, 409)

    @patch("app.modules.muse_bridge.source_auto_approval.TENANT", TENANT)
    def test_auto_source_http_changed_url_rolls_back(self):
        body = self._auto_command_body()
        with Session(self.engine) as db:
            job = db.get(J, (TENANT, LID))
            job.product_image_url = "https://i.etsystatic.com/different.jpg"
            db.commit()
        self.assertEqual(self.video_claim(body).status_code, 409)
        with Session(self.engine) as db:
            job = db.get(J, (TENANT, LID))
            self.assertEqual((job.status, job.attempts, job.lease_hash), ("pending", 0, None))

    def add_new_original(self):
        with Session(self.engine) as db:
            db.add(P(id=str(uuid4()),tenant_id=TENANT,job_type="etsy_design_extract",
                entity_type="etsy_listing",entity_id=LID,idempotency_key="new-source",
                status="completed",created_at=NOW+timedelta(seconds=1),
                payload_json={"retry":{"source_job_id":"prior"},
                              "source":{"url":"https://i.etsystatic.com/test.jpg"},
                              "design_assets":[{"id":"c"*24,"position":"front","variant":1,
                                  "method":"imagegen","artwork_kind":"native_master_v2",
                                  "output_sha256":"d"*64}]}))
            db.commit()

    def _budget_yield(self, command, job=None, **fields):
        data={"lease":command["lease"],"reason":"video_daily_budget_exhausted",
              "retryAfterSeconds":3600,**fields}
        if job is not None:
            data["jobLease"]=job["lease"]
        cooldown={"cooldownActive":True,"reason":"video_daily_budget_exhausted",
                  "secondsRemaining":3600,"cooldownUntilUtc":(NOW+timedelta(hours=1)).isoformat()}
        with patch.object(m,"cooldown_status",return_value=cooldown), patch.object(m,"failover_status",return_value={"preferredWorker":None}):
            return self.client.post(PREFIX+"/commands/"+CID+"/yield",json=data,headers=self.headers())

    def test_budget_yield_unstarted_claim_once(self):
        command=self.command_claim()
        self.assertEqual(command.status_code,200,command.text)
        response=self._budget_yield(command.json())
        self.assertEqual(response.status_code,200,response.text)
        self.assertTrue(response.json()["commandClaimRefunded"])
        self.assertFalse(response.json()["jobClaimRefunded"])
        self.assertEqual(self._budget_yield(command.json()).status_code,409)
        with Session(self.engine) as db:
            self.assertEqual(db.get(C,(TENANT,CID)).attempts,0)
            self.assertEqual(db.get(C,(TENANT,CID)).status,"pending")
            self.assertEqual(db.get(J,(TENANT,LID)).attempts,0)

    def test_budget_yield_paired_claim_preserves_pin_and_refunds_only_current(self):
        with Session(self.engine) as db:
            db.get(C,(TENANT,CID)).attempts=4
            db.get(J,(TENANT,LID)).attempts=4
            db.commit()
        c=self.command_claim()
        self.assertEqual(c.status_code,200,c.text)
        command=c.json()
        v=self.video_claim(command["videoJobClaim"]["body"])
        self.assertEqual(v.status_code,200,v.text)
        with Session(self.engine) as db:
            j=db.get(J,(TENANT,LID))
            self.assertEqual(j.attempts,5)
            saved=j.output_receipts.copy()
        self.assertEqual(self._budget_yield(command,v.json()).status_code,409)
        response=self._budget_yield(command,v.json(),providerRejectedBeforeRender=True)
        self.assertEqual(response.status_code,200,response.text)
        self.assertTrue(response.json()["jobClaimRefunded"])
        with Session(self.engine) as db:
            j=db.get(J,(TENANT,LID)); c=db.get(C,(TENANT,CID))
            self.assertEqual((j.attempts,c.attempts),(4,4))
            self.assertEqual((j.status,c.status),("pending","pending"))
            self.assertIsNone(j.lease_hash)
            self.assertIsNone(c.lease_hash)
            self.assertEqual(j.output_receipts,saved)
            self.assertFalse(c.details["lastProviderBudgetDeferral"]["providerStatusIndependentlyVerified"])

    def test_budget_yield_wrong_lease_and_new_receipt_rejected(self):
        c=self.command_claim().json()
        v=self.video_claim(c["videoJobClaim"]["body"])
        self.assertEqual(v.status_code,200,v.text)
        self.assertEqual(self._budget_yield(c,{"lease":"z"*48},providerRejectedBeforeRender=True).status_code,409)
        with patch.object(m,"_verified_video_ratios",return_value={"9:16"}):
            self.assertEqual(self._budget_yield(c,v.json(),providerRejectedBeforeRender=True).status_code,409)
        with Session(self.engine) as db:
            self.assertEqual(db.get(J,(TENANT,LID)).status,"claimed")
            self.assertEqual(db.get(J,(TENANT,LID)).attempts,1)
            self.assertEqual(db.get(C,(TENANT,CID)).attempts,1)

    def test_budget_yield_no_persisted_cooldown_rejected(self):
        c=self.command_claim().json()
        with patch.object(m,"cooldown_status",return_value={"cooldownActive":False}), patch.object(m,"failover_status",return_value={}):
            response=self.client.post(PREFIX+"/commands/"+CID+"/yield",json={
                "lease":c["lease"],"reason":"video_daily_budget_exhausted","retryAfterSeconds":3600},headers=self.headers())
        self.assertEqual(response.status_code,409,response.text)
        with Session(self.engine) as db:
            self.assertEqual(db.get(C,(TENANT,CID)).attempts,1)

    def test_sms_discard_blocks_command_claim_without_consuming_attempt(self):
        from app.modules.etsy_spy.model import EtsySpyListingIdeaLifecycle
        with Session(self.engine) as db, db.begin():
            db.add(EtsySpyListingIdeaLifecycle(
                tenant_id=TENANT, listing_key=LID, idea_id=str(uuid4()),
                idea_code="I123", status="discarded", evidence="sms_discarded_list",
                observed_at=NOW))
        r = self.command_claim()
        self.assertEqual(r.status_code, 409, r.text)
        with Session(self.engine) as db:
            self.assertEqual(db.get(C,(TENANT,CID)).attempts,0)
            self.assertEqual(db.get(J,(TENANT,LID)).attempts,0)

    def test_new_original_blocks_stale_command_claim(self):
        self.add_new_original()
        response=self.command_claim()
        self.assertEqual(response.status_code,409,response.text)
        self.assertEqual(response.json()["detail"]["code"],"ARTWORK_VERSION_CHANGED")
        with Session(self.engine) as db:
            self.assertEqual(db.get(C,(TENANT,CID)).status,"pending")
            self.assertEqual(db.get(C,(TENANT,CID)).attempts,0)

    def test_new_original_between_claims_rolls_back_job_attempt(self):
        body=self.claimed_command_body()
        self.add_new_original()
        response=self.video_claim(body)
        self.assertEqual(response.status_code,409,response.text)
        self.assertEqual(response.json()["detail"]["code"],"ARTWORK_VERSION_CHANGED")
        self.assert_job_unclaimed()

    def test_explicit_both_regeneration_claim_pins_vertical_first(self):
        with Session(self.engine) as db:
            j=db.get(J,(TENANT,LID))
            j.output_receipts={**j.output_receipts,"videoRegeneration":{
                "requiredVideoAspectRatios":["9:16","16:9"]}}
            db.commit()
        body=self.claimed_command_body()
        with Session(self.engine) as db:
            c=db.get(C,(TENANT,CID))
            self.assertEqual(c.details["requiredVideoAspectRatios"],["9:16"])
        self.assert_video_response(self.video_claim(body))
        with Session(self.engine) as db:
            j=db.get(J,(TENANT,LID))
            self.assertEqual(j.output_receipts["videoRegeneration"]["requiredVideoAspectRatios"],["9:16","16:9"])

    def test_reference_first_two_step_claim_and_recovery(self):
        command=self.command_claim()
        self.assertEqual(command.status_code,200,command.text)
        claim=command.json()["videoJobClaim"]
        before=claim["storySpecV33"]["aspectPlans"]["9:16"]
        self.assertIn("referenceImagePrompt",before)
        self.assertEqual(before["heroRealismPolicy"]["version"],"CAM_VIDEO_HERO_REALISM_V1")
        self.assertEqual(before["headProportionQaPolicy"]["version"],"CAM_HEAD_PROPORTION_QA_ENFORCEMENT_V1")
        self.assertEqual(before["safeFramingPolicy"]["version"],"CAM_VIDEO_SAFE_FRAMING_V1")
        self.assertEqual(before["heroPrintScalePolicy"]["oversizedReferenceLinearScalePercent"],80)
        self.assertEqual(claim["body"]["storyOutputContract"],m.LITE_OUTPUT)
        response=self.video_claim(claim["body"])
        self.assert_video_response(response)
        video=response.json()["job"]["videoSpec"]
        after=video["storySpecV33"]["aspectPlans"]["9:16"]
        self.assertEqual(after,before)
        self.assertEqual(video["motionPromptByAspect"]["9:16"],after["prompt"])
        self.assertFalse(video["heroUploadRequired"])
        with Session(self.engine) as db:
            row=db.get(J,(TENANT,LID))
            scope=row.output_receipts["videoWorkScope"]
            self.assertTrue(scope["referenceFirst"])
            self.assertEqual(scope["heroRealismPolicyVersion"],"CAM_VIDEO_HERO_REALISM_V1")
            self.assertEqual(scope["heroRealismAspects"],["9:16"])
            self.assertEqual(scope["headProportionQaPolicyVersion"],"CAM_HEAD_PROPORTION_QA_ENFORCEMENT_V1")
            self.assertEqual(scope["headProportionQaAspects"],["9:16"])
            self.assertEqual(scope["safeFramingPolicyVersion"],"CAM_VIDEO_SAFE_FRAMING_V1")
            self.assertEqual(scope["safeFramingAspects"],["9:16"])
        recovered=self.client.get(PREFIX+"/jobs/"+LID+"/story-contract?aspect=vertical",
                                  headers=self.headers())
        self.assertEqual(recovered.status_code,200,recovered.text)
        self.assertEqual(recovered.json()["storySpecV33"]["aspectPlans"],{"9:16":after})

    def _failed_video_completion(self, fields):
        command=self.command_claim()
        self.assertEqual(command.status_code,200,command.text)
        self.assert_video_response(self.video_claim(command.json()["videoJobClaim"]["body"]))
        payload={"lease":command.json()["lease"],"outcome":"failed",**fields}
        return self.client.post(PREFIX+"/commands/"+CID+"/complete",json=payload,headers=self.headers())

    def test_explicit_visual_qa_not_provider_transient_even_with_legacy_status_words(self):
        response=self._failed_video_completion({"failureCategory":"listing_visual_qa",
            "notes":"Visual QA failed: camera crop; unrelated CAM renderer status HTTP 503 was historical."})
        self.assertEqual(response.status_code,200,response.text)
        with Session(self.engine) as db:
            cmd=db.get(C,(TENANT,CID)); job=db.get(J,(TENANT,LID))
            self.assertEqual(cmd.status,"failed")
            self.assertEqual(cmd.details["failureCategory"],"listing_visual_qa")
            self.assertNotIn("lastRendererTransientFailure",cmd.details)
            self.assertNotIn("automationRenderRetry",job.output_receipts)
            self.assertEqual(job.status,"pending")
            self.assertEqual(job.attempts,1)
            self.assertIsNone(job.lease_hash)

    def test_explicit_provider_transient_keeps_retry_and_circuit_evidence(self):
        response=self._failed_video_completion({"failureCategory":"provider_transient",
            "rendererHttpStatus":503,"rendererErrorStage":"generate_video",
            "notes":"Actual media.generate_video HTTP 503 unavailable."})
        self.assertEqual(response.status_code,200,response.text)
        with Session(self.engine) as db:
            cmd=db.get(C,(TENANT,CID)); job=db.get(J,(TENANT,LID))
            self.assertEqual(cmd.status,"pending")
            self.assertEqual(cmd.details["lastRendererTransientFailure"]["httpStatus"],503)
            self.assertEqual(job.output_receipts["automationRenderRetry"]["retryDelaySeconds"],180)
            self.assertEqual(job.attempts,1)

    def test_nonprovider_status_conflict_is_rejected_without_releasing_lease(self):
        response=self._failed_video_completion({"failureCategory":"cam_transport",
            "rendererHttpStatus":503,"rendererErrorStage":"generate_video",
            "notes":"Conflicting CAM transport and renderer status."})
        self.assertEqual(response.status_code,422,response.text)
        with Session(self.engine) as db:
            self.assertEqual(db.get(C,(TENANT,CID)).status,"claimed")
            self.assertEqual(db.get(J,(TENANT,LID)).status,"claimed")

    def test_explicit_provider_category_does_not_override_capability_hold(self):
        response=self._failed_video_completion({"failureCategory":"provider_transient",
            "rendererHttpStatus":503,"rendererErrorStage":"generate_video",
            "notes":"RENDERER_CAPABILITY_BLOCKED; manual review required."})
        self.assertEqual(response.status_code,200,response.text)
        with Session(self.engine) as db:
            cmd=db.get(C,(TENANT,CID)); job=db.get(J,(TENANT,LID))
            self.assertEqual(cmd.status,"failed")
            self.assertNotIn("lastRendererTransientFailure",cmd.details)
            self.assertEqual(job.output_receipts["videoCapabilityHold"]["code"],"RENDERER_CAPABILITY_BLOCKED")

    def activate_gateway_fixture(self):
        from app.modules.muse_bridge import worker_accounts as accounts
        from app.modules.render_resources import service as res
        from app.modules.render_resources.model import RenderResource
        RenderResource.__table__.create(self.engine)
        with Session(self.engine) as db, db.begin():
            db.add(RenderResource(tenant_id=TENANT, resource_id="shared",
                                  integration_verified=True, shared_with_video=True))
        record = {"workers": {"muse-01": {"status": "active"}},
                  "gatewayAccountBindings": {"tenantId": TENANT, "accounts": {
                      "muse-01": {"resourceId": "shared", "imageWorkerId": "muse-image-01",
                                  "videoWorkerId": "muse-01", "providerIdentitySha256": "1"*64,
                                  "verificationReceiptSha256": "2"*64}}}}
        from tempfile import TemporaryDirectory
        from pathlib import Path
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        state = root / "muse-worker-state"
        state.mkdir(mode=0o700)
        original_lock = res._lock
        for ctx in (patch.dict("os.environ", {"CAM_MUSE_TENANT_ID": TENANT,
                    "CAM_MUSE_WORKER_REGISTRATION_FILE": str(root / "registry.json"),
                    "CAM_MUSE_COOLDOWN_STATE_DIR": str(state)}),
                    patch.object(accounts, "read_registration", return_value=record),
                    patch.object(res, "_lock", side_effect=lambda db, tenant, rid, test_sqlite:
                                 original_lock(db, tenant, rid, True))):
            ctx.start()
            self.addCleanup(ctx.stop)
        binding = accounts.gateway_account_bindings(m.os.environ, TENANT)[0]
        record["gatewayClaimActivation"] = {"muse-01": {
            "bindingSha256": binding.binding_sha256, "drainReceiptSha256": "3"*64,
            "integrationReceiptSha256": "4"*64}}
        return res, RenderResource

    def test_gateway_video_offer_existing_discovery_and_exact_claim(self):
        from app.modules.muse_bridge.command_queue import video_offer_id
        path=PREFIX+"/commands"
        with Session(self.engine) as db,db.begin():
            db.get(C,(TENANT,CID)).created_at=NOW-timedelta(minutes=5)
        with Session(self.engine) as db:
            item={**m._command_status(db.get(C,(TENANT,CID))),
                  "videoJobClaim":m._video_job_claim_contract(db.get(J,(TENANT,LID)))}
        payload={"ok":True,"items":[item,{**item,"phase":"review_artwork"},
            {**item,"videoJobClaim":{"body":{"storyOutputContract":"CAM_STORY_12S_TWO_TAKE_V1"}}}],
            "count":3}
        # Gate/discovery fixtures isolate the normalized wire projection; the
        # actual command and child grant HTTP receivers below remain real.
        with patch.object(m,"_muse_poll_gate",return_value=None),patch.object(
                m,"_muse_command_list_payload",return_value=payload):
            self.assertEqual(self.client.get(path+"?gatewayOffers=true",
                headers=self.headers()).status_code,409)
            res,Resource=self.activate_gateway_fixture()
            self.assertNotIn("gatewayOffers",self.client.get(path,headers=self.headers()).json())
            result=self.client.get(path+"?gatewayOffers=true",headers=self.headers())
            self.assertEqual(result.status_code,200,result.text)
            offers=result.json()["gatewayOffers"]
        self.assertEqual(len(offers),1)
        offer=offers[0]
        self.assertEqual((offer["accountId"],offer["workerId"],offer["commandId"]),
                         ("muse-01","muse-01",CID))
        self.assertEqual(offer["workId"],video_offer_id(item))
        self.assertEqual(offer["readySince"],int((NOW-timedelta(minutes=5)).timestamp()))
        with patch.object(m,"_muse_poll_gate",return_value=None),patch.object(
                m,"_read_muse_commands_for_long_poll",return_value=payload):
            response=self.client.get(path+"/wait?waitSeconds=0&gatewayOffers=true",headers=self.headers())
            self.assertEqual(response.status_code,200,response.text)
            self.assertEqual(response.json()["gatewayOffers"],offers)
        with patch.object(m,"_muse_poll_gate",return_value={"ok":True,"items":[],"count":0,
                                                           "blockedReason":"resource_busy"}):
            blocked=self.client.get(path+"?gatewayOffers=true",headers=self.headers())
            self.assertEqual(blocked.json()["gatewayOffers"],[])
        claim_path=path+"/"+CID+"/claim"
        with Session(self.engine) as db:
            self.assertEqual(db.get(Resource,(TENANT,"shared")).epoch,0)
        wrong=self.client.post(claim_path,headers={**self.headers(),
            "X-CAM-Gateway-Offer-Id":"video-"+CID+"-"+"0"*64})
        self.assertEqual(wrong.status_code,409,wrong.text)
        with Session(self.engine) as db:
            self.assertEqual(db.get(C,(TENANT,CID)).attempts,0)
            self.assertEqual(db.get(Resource,(TENANT,"shared")).epoch,0)
        with patch.object(m,"_video_job_claim_contract",return_value={"body":{
                "storyOutputContract":"CAM_STORY_12S_TWO_TAKE_V1"}}):
            strict=self.client.post(claim_path,headers={**self.headers(),
                "X-CAM-Gateway-Offer-Id":offer["workId"]})
        self.assertEqual(strict.status_code,409,strict.text)
        self.assertEqual(strict.json()["detail"],"gateway_video_offer_lineage_required")
        with Session(self.engine) as db:
            self.assertEqual(db.get(C,(TENANT,CID)).attempts,0)
            self.assertEqual(db.get(Resource,(TENANT,"shared")).epoch,0)
        valid=self.client.post(claim_path,headers={**self.headers(),
            "X-CAM-Gateway-Offer-Id":offer["workId"]})
        self.assertEqual(valid.status_code,200,valid.text)
        self.assert_video_response(self.video_claim(valid.json()["videoJobClaim"]["body"]))
        with Session(self.engine) as db:
            self.assertEqual(db.get(C,(TENANT,CID)).attempts,1)
            self.assertEqual(db.get(Resource,(TENANT,"shared")).owner_operation,CID)
            self.assertEqual(db.get(C,(TENANT,CID)).details[res.ACCOUNT_LEASE_KEY],
                             db.get(J,(TENANT,LID)).output_receipts[res.ACCOUNT_LEASE_KEY])

    def test_gateway_parent_only_recovery_uses_existing_child_receiver(self):
        import asyncio
        import httpx
        from pydantic import SecretStr
        from sqlalchemy.orm import sessionmaker
        from app.modules.muse_bridge import gateway_submission as g
        from app.modules.muse_bridge.command_queue import video_offer_id
        from app.modules.muse_bridge.muse2api_adapter import Muse2APIAdapter
        res,Resource=self.activate_gateway_fixture()
        with Session(self.engine) as db:
            offer=video_offer_id(m._command_status(db.get(C,(TENANT,CID))))
        command=self.client.post(PREFIX+"/commands/"+CID+"/claim",headers={
            **self.headers(),"X-CAM-Gateway-Offer-Id":offer})
        self.assertEqual(command.status_code,200,command.text)
        body=command.json()["videoJobClaim"]["body"]
        self.assert_job_unclaimed()
        now=int(NOW.timestamp())
        def discover():
            with Session(self.engine) as db:
                return g.discover_owned_dispatch(db,TENANT,"muse-01",
                    environ=m.os.environ,now=now)
        pending=discover()
        self.assertEqual(pending.state,"await_video_job_claim")
        self.assertEqual(pending.owner.operation,CID)
        self.assertEqual(pending.owner.business_epoch,1)
        # Do not interpret a changed policy or retry as the original offer.
        strict={**body,"storyOutputContract":m.STORY_OUTPUT_CONTRACT,
            "storySourceContract":m.STORY_SOURCE_CONTRACT,
            "storyActionContract":m.STORY_ACTION_VERSION,
            "placementProofContract":m.PLACEMENT_PROOF_VERSION}
        self.assertEqual(self.video_claim(strict).json()["detail"],"gateway_video_child_scope_changed")
        with patch.dict("os.environ",{"CAM_MUSE_STORY_LITE_ENABLED":"false"}):
            self.assertEqual(discover().state,"reconciliation_required")
            self.assertEqual(self.video_claim(body).json()["detail"],"gateway_video_child_scope_changed")
        self.assert_job_unclaimed()
        # A changed attempt baseline must never be silently recovered.
        with Session(self.engine) as db,db.begin():
            db.get(J,(TENANT,LID)).attempts=1
        self.assertEqual(discover().state,"reconciliation_required")
        self.assertEqual(self.video_claim(body).json()["detail"],"gateway_video_child_scope_changed")
        with Session(self.engine) as db,db.begin():
            db.get(J,(TENANT,LID)).attempts=0
        self.assertEqual(discover().state,"await_video_job_claim")
        a=Muse2APIAdapter("muse-01","http://127.0.0.1:18761",SecretStr("x"*48),
            transport=httpx.MockTransport(lambda req:self.fail("parent-only claim contacted provider")))
        async def unexpected(*args):
            self.fail("parent-only recovery attempted unrelated callback")
        calls=[]
        async def child(owner):
            self.assertEqual(owner,pending.owner)
            calls.append(owner.operation)
            response=self.video_claim(body)
            self.assert_video_response(response)
            # Simulate missing ACK after child commit.
            await asyncio.Event().wait()
        sessions=sessionmaker(self.engine)
        args=(sessions,TENANT,{"muse-01":a},{})
        kw=dict(environ=m.os.environ,clock=lambda:now,claim_offer=unexpected,
            prepare_unit=unexpected,import_media=unexpected,test_sqlite=True,
            timeouts=g.RoundTimeouts(claim=.05))
        paused=asyncio.run(g.dispatch_round_once(*args,**kw))
        self.assertEqual(paused[0].state,"await_video_job_claim")
        timed=asyncio.run(g.dispatch_round_once(*args,**kw,claim_video_job=child))
        self.assertEqual(timed[0].state,"callback_timeout")
        self.assertEqual(discover().state,"await_render_contract")
        async def prepare(owner):
            self.assertEqual(owner,pending.owner)
            return None
        kw["prepare_unit"]=prepare
        result=asyncio.run(g.dispatch_round_once(*args,**kw,claim_video_job=child))
        self.assertEqual(result[0].state,"await_render_contract")
        self.assertEqual(calls,[CID])
        self.assertEqual(self.video_claim(body).status_code,409)
        with Session(self.engine) as db:
            cmd=db.get(C,(TENANT,CID))
            job=db.get(J,(TENANT,LID))
            self.assertEqual(cmd.details["gatewayVideoOfferId"],offer)
            self.assertEqual((cmd.attempts,job.attempts),(1,1))
            self.assertEqual(db.get(Resource,(TENANT,"shared")).owner_operation,CID)
            self.assertNotIn(g.JOURNAL,cmd.details)
            self.assertEqual(cmd.details[res.ACCOUNT_LEASE_KEY],
                             job.output_receipts[res.ACCOUNT_LEASE_KEY])

    def test_gateway_native_video_upload_verifies_and_commits_exact_journal(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from app.modules.muse_bridge import gateway_submission as g,video_storage
        from app.modules.muse_bridge.muse2api_adapter import TaskRef,TaskSnapshot
        res,Resource=self.activate_gateway_fixture()
        command=self.command_claim()
        self.assertEqual(command.status_code,200,command.text)
        grant=command.json()
        claimed=self.video_claim(grant["videoJobClaim"]["body"])
        self.assert_video_response(claimed)
        lease=claimed.json()["lease"]
        data=b"synthetic fixture MP4"*300
        digest=hashlib.sha256(data).hexdigest()
        work=g.Work(TENANT,"muse-01","video",CID,1,"9:16/final")
        now=int(NOW.timestamp())
        original=g._load
        with patch.object(g,"_load",side_effect=lambda db,work,now,environ,**kw:
                original(db,work,now,environ,**{**kw,"test_sqlite":True})):
            with Session(self.engine) as db,db.begin():
                g.begin(db,work,SimpleNamespace(account_id="muse-01"),
                        {"fixture":"exact video"},now,environ=m.os.environ,test_sqlite=True)
                snap=TaskSnapshot(TaskRef("muse-01","video","task_1234567890abcdef"),"succeeded")
                g.attach_task(db,work,snap,now,environ=m.os.environ,test_sqlite=True)
                g.observe(db,work,snap,now,environ=m.os.environ,
                          media_sha=digest,test_sqlite=True)
            saved={"sha256":digest,"aspectRatio":"9:16","contentType":"video/mp4",
                "storageVerified":True,"storage_provider":"google_drive_managed",
                "relativeFolder":f"listing_{LID}/design_{SHA[:16]}_front/video_ugc",
                "drive_file_id":"fixture-file","drive_folder_id":"fixture-folder",
                "nativeBytesPreserved":True,"mediaProcessing":"none","qaStatus":"pending_review"}
            storage=AsyncMock(return_value=saved)
            path=PREFIX+"/jobs/"+LID+"/videos/vertical"
            headers={**self.headers(),"Content-Type":"video/mp4","X-Muse-Lease":lease,
                "X-CAM-Motion-Version":m.STORY_VERSION,
                "X-CAM-Story-Output-Contract":m.LITE_OUTPUT,
                "X-CAM-Story-Source-Contract":m.LITE_SOURCE}
            with patch.object(video_storage,"store_muse_video",storage):
                wrong=self.client.post(path,headers=headers,content=b"x"*len(data))
                self.assertEqual(wrong.status_code,409,wrong.text)
                self.assertEqual(wrong.json()["detail"],"gateway_submission_import_lineage_unverified")
                storage.assert_not_called()
                response=self.client.post(path,headers=headers,content=data)
                self.assertEqual(response.status_code,200,response.text)
                self.assertTrue(response.json()["storageVerified"])
                self.assertEqual(response.json()["videoContentQa"],"pending_review")
                with Session(self.engine) as db:
                    cmd=db.get(C,(TENANT,CID))
                    job=db.get(J,(TENANT,LID))
                    entry=cmd.details[g.JOURNAL][g._key(work)]
                    self.assertEqual(entry["state"],"imported")
                    self.assertEqual(entry["mediaSha256"],job.output_receipts["drive_uploads"]["9:16"]["sha256"])
                    self.assertEqual(db.get(Resource,(TENANT,"shared")).owner_operation,CID)
                    stamp=entry["importVerifiedAt"]
                replay=self.client.post(path,headers=headers,content=data)
                self.assertEqual(replay.status_code,200,replay.text)
                self.assertTrue(replay.json()["reused"])
                self.assertEqual(storage.await_count,1)
                with Session(self.engine) as db:
                    self.assertEqual(db.get(C,(TENANT,CID)).details[g.JOURNAL][g._key(work)]["importVerifiedAt"],stamp)

        import asyncio
        import httpx
        from pydantic import SecretStr
        from sqlalchemy.orm import sessionmaker
        from app.modules.muse_bridge.muse2api_adapter import Muse2APIAdapter
        adapter=Muse2APIAdapter("muse-01","http://127.0.0.1:18761",SecretStr("x"*48),
            transport=httpx.MockTransport(lambda req:self.fail("completion contacted provider")))
        async def unexpected(*args):
            self.fail("completion attempted unrelated callback")
        calls=[]
        async def complete(owner):
            self.assertEqual(owner.operation,CID)
            calls.append(owner.operation)
            reply=self.client.post(PREFIX+"/commands/"+CID+"/complete",
                headers=self.headers(),json={"lease":grant["lease"],"outcome":"success",
                                             "notes":"exact fixture receipt verified"})
            self.assertEqual(reply.status_code,200,reply.text)
        args=(sessionmaker(self.engine),TENANT,{"muse-01":adapter},{})
        kw=dict(environ=m.os.environ,clock=lambda:now,claim_offer=unexpected,
                prepare_unit=unexpected,import_media=unexpected,test_sqlite=True)
        pending=asyncio.run(g.dispatch_round_once(*args,**kw))
        self.assertEqual(pending[0].state,"await_operation_completion")
        done=asyncio.run(g.dispatch_round_once(*args,**kw,complete_operation=complete))
        self.assertEqual(done[0].state,"release_completed_native_video")
        self.assertEqual(calls,[CID])
        with Session(self.engine) as db:
            self.assertEqual(db.get(C,(TENANT,CID)).status,"receipt_submitted")
            self.assertEqual(db.get(J,(TENANT,LID)).status,"pending")
            self.assertEqual(db.get(Resource,(TENANT,"shared")).owner_operation,CID)

    def test_gateway_video_parent_child_pin_and_cross_flow_exclusion(self):
        res, Resource = self.activate_gateway_fixture()
        body = self.claimed_command_body()
        self.assert_video_response(self.video_claim(body))
        with Session(self.engine) as db:
            command = db.get(C, (TENANT, CID))
            job = db.get(J, (TENANT, LID))
            pin = command.details[res.ACCOUNT_LEASE_KEY]
            self.assertEqual(job.output_receipts[res.ACCOUNT_LEASE_KEY], pin)
            row = db.get(Resource, (TENANT, "shared"))
            self.assertEqual((row.owner_flow, row.owner_worker, row.owner_operation, row.epoch),
                             ("video", "muse-01", CID, pin["resourceEpoch"]))
        with self.assertRaisesRegex(res.ResourceConflict, "resource_busy"):
            with Session(self.engine) as db, db.begin():
                res.reserve_claim_account(db, TENANT, "muse-image-01", "image",
                    "pack-test", int(NOW.timestamp()), environ=m.os.environ)

    def test_gateway_video_claim_busy_does_not_consume_attempt(self):
        res, Resource = self.activate_gateway_fixture()
        with Session(self.engine) as db, db.begin():
            res.reserve_claim_account(db, TENANT, "muse-image-01", "image",
                "pack-test", int(NOW.timestamp()), environ=m.os.environ)
        response = self.command_claim()
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(response.json()["detail"], "resource_busy")
        with Session(self.engine) as db:
            command = db.get(C, (TENANT, CID))
            self.assertEqual((command.status, command.attempts), ("pending", 0))
            self.assertEqual(db.get(Resource, (TENANT, "shared")).owner_flow, "image")

    def test_gateway_video_child_missing_pin_rejected_atomically(self):
        body = self.claimed_command_body()
        self.activate_gateway_fixture()
        response = self.video_claim(body)
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(response.json()["detail"], "gateway_account_lease_required")
        self.assert_job_unclaimed()

    def test_actual_two_step_story_lite_claim(self):
        body=self.claimed_command_body()
        self.assert_video_response(self.video_claim(body))
        self.assertEqual(self.video_claim(body).status_code,409)

    def test_view_failure_rolls_back_entire_video_claim(self):
        body=self.claimed_command_body()
        with patch.object(m,"_row_view",side_effect=RuntimeError("test response construction")):
            self.assertEqual(self.video_claim(body).status_code,500)
        self.assert_job_unclaimed()
        self.assert_video_response(self.video_claim(body))

    def test_encoding_failure_rolls_back_entire_video_claim(self):
        body=self.claimed_command_body()
        with patch.object(m,"_row_view",return_value={"notJson":float("nan")}):
            self.assertEqual(self.video_claim(body).status_code,500)
        self.assert_job_unclaimed()
        self.assert_video_response(self.video_claim(body))

    def test_command_contract_failure_rolls_back_claim(self):
        with patch.object(m,"_video_job_claim_contract",side_effect=RuntimeError("test contract construction")):
            self.assertEqual(self.command_claim().status_code,500)
        with Session(self.engine) as db:
            cmd=db.get(C,(TENANT,CID))
            self.assertEqual(cmd.status,"pending")
            self.assertEqual(cmd.attempts,0)
            self.assertIsNone(cmd.lease_hash)
            self.assertIsNone(cmd.lease_expires_at)
        body=self.claimed_command_body()
        self.assert_video_response(self.video_claim(body))

    def test_wrong_worker_cannot_take_job_lease(self):
        body=self.claimed_command_body()
        self.assertEqual(self.video_claim({**body,"worker":"muse-02"},"muse-02").status_code,403)
        self.assert_job_unclaimed()
        self.assert_video_response(self.video_claim(body))

    def test_source_contract_available_for_non_lite_view(self):
        with Session(self.engine) as db, patch.dict("os.environ",{"CAM_MUSE_STORY_LITE_ENABLED":"false"}):
            result=m._row_view(db.get(J,(TENANT,LID)))
            self.assertEqual(result["artworkSource"]["expectedSha256"],SHA)
            self.assertNotEqual(result["videoSpec"].get("creativePolicy"),m.LITE_POLICY)

def test_continuity_actual_claim_above_legacy_budget():
    from app.modules.muse_bridge import production_recovery as p
    t=AtomicClaimTests()
    t.setUp()
    try:
        with Session(t.engine) as db:
            j=db.get(J,(TENANT,LID));j.attempts=5
            j.output_receipts={**j.output_receipts,p.KEY:{
                "policy":p.POLICY,"artworkSha256":SHA,"baselineJobAttempts":5,
                "jobClaimLimit":8,"phaseRecoveryLimit":6,"atUtc":NOW.isoformat()}}
            db.commit()
        body=t.claimed_command_body()
        r=t.video_claim(body)
        assert r.status_code==200,r.text
        with Session(t.engine) as db:
            j=db.get(J,(TENANT,LID))
            assert j.attempts==6 and j.status=="claimed"
    finally:
        t.doCleanups()
