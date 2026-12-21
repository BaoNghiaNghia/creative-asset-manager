"""Durable journal and transport tests on existing-style ephemeral fixtures.

SQLite is not evidence of production PostgreSQL concurrency or provider access.
"""
import hashlib
import json
import unittest
import tempfile
from pathlib import Path
from datetime import datetime, timezone
from unittest.mock import patch

import httpx
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.modules.muse_bridge import gateway_submission as g, worker_accounts as accounts
from app.modules.muse_bridge.model import CamMuseCommand as C, CamMuseJob as V
from app.modules.muse_bridge.muse2api_adapter import INSTANCE_ORIGINS, Muse2APIAdapter, Reference, TransportError
from app.modules.processing.model import ProcessingJobModel as P
from app.modules.etsy_spy.model import EtsySpyPicked as Picked, EtsySpyListingImage as Gallery
from app.modules.render_resources.model import RenderResource as R
from app.modules.render_resources import service as res

TENANT = "test-gateway"
NOW = 1796700000
IMAGE_ID = "00000000-0000-4000-8000-000000000001"
VIDEO_ID = "00000000-0000-4000-8000-000000000002"
TASK = "task_1234567890abcdef"
KEY = SecretStr("fixture_" + "a"*48)
ORIGIN = "http://127.0.0.1:18761"
REFERENCE = Reference(b"fixture-source", "image/png")
MEDIA = b"fixture-media"
FLAGS = {"test_sqlite": True}


class JournalTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        self.addCleanup(self.engine.dispose)
        for model in (Picked, P, V, C, R):
            model.__table__.create(self.engine)
        self.sessions = sessionmaker(self.engine)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        state = root / "muse-worker-state"
        state.mkdir(mode=0o700)
        self.env = {"CAM_MUSE_TENANT_ID": TENANT,
                    "CAM_MUSE_WORKER_REGISTRATION_FILE": str(root / "registry.json"),
                    "CAM_MUSE_COOLDOWN_STATE_DIR": str(state)}
        self.record = {
            "workers": {"muse-01": {"status": "active"}, "muse-02": {"status": "active"}},
            "gatewayAccountBindings": {"tenantId": TENANT, "accounts": {
                f"muse-0{i}": {"resourceId": f"shared-{i}", "imageWorkerId": f"muse-image-0{i}",
                               "videoWorkerId": f"muse-0{i}", "providerIdentitySha256": str(i)*64,
                               "verificationReceiptSha256": str(i+2)*64}
                for i in (1, 2)}}}
        ctx = patch.object(accounts, "read_registration", return_value=self.record)
        ctx.start()
        self.addCleanup(ctx.stop)
        self.record["gatewayClaimActivation"] = {
            b.account_id: {"bindingSha256": b.binding_sha256, "drainReceiptSha256": "a"*64,
                           "integrationReceiptSha256": "b"*64}
            for b in accounts.gateway_account_bindings(self.env, TENANT)}
        with self.sessions() as db, db.begin():
            for i in (1, 2):
                db.add(R(tenant_id=TENANT, resource_id=f"shared-{i}",
                         integration_verified=True, shared_with_video=True))
            db.flush()
            ip = res.reserve_claim_account(db, TENANT, "muse-image-01", "image", IMAGE_ID,
                                           NOW, environ=self.env, **FLAGS)
            vp = res.reserve_claim_account(db, TENANT, "muse-02", "video", VIDEO_ID,
                                           NOW, environ=self.env, **FLAGS)
            expiry = datetime.fromtimestamp(NOW+1800, timezone.utc)
            db.add(P(id=IMAGE_ID, tenant_id=TENANT, job_type="cam_muse_image_worker_driven",
                     entity_type="cam_muse_image", entity_id="123456789",
                     idempotency_key="image", status="processing", claimed_by="muse-image-01",
                     attempt_count=1, lease_expires_at=expiry, payload_json={
                         "protocol":"CAM_MUSE_IMAGE_WORKER_DRIVEN_V1", "epoch":1, "receipts":{},
                         res.ACCOUNT_LEASE_KEY:ip}))
            db.add(V(tenant_id=TENANT, listing_key="123456790", picked_at=expiry, title="fixture",
                     artwork_sha256="a"*64, source_state="ready_for_muse", status="claimed",
                     attempts=1, lease_expires_at=expiry, output_receipts={
                         "museWorkerOwner":"muse-02", res.ACCOUNT_LEASE_KEY:vp,
                         "videoWorkScope":{"commandId":VIDEO_ID,"commandClaimAttempt":1,
                                           "requiredVideoAspectRatios":["9:16"]}}))
            db.add(C(tenant_id=TENANT, command_id=VIDEO_ID, listing_key="123456790",
                     action="create_video", phase="create_video", request_id="video",
                     status="claimed", attempts=1, lease_expires_at=expiry, details={
                         "museWorkerOwner":"muse-02", res.ACCOUNT_LEASE_KEY:vp}))
        self.image = g.Work(TENANT, "muse-image-01", "image", IMAGE_ID, 1, "role-01")
        self.video = g.Work(TENANT, "muse-02", "video", VIDEO_ID, 1, "9:16/take-1")
        self.clock = lambda: NOW
        self.calls = []

    def adapter(self, handler, account="muse-01"):
        return Muse2APIAdapter(account, INSTANCE_ORIGINS[account], KEY,
                               transport=httpx.MockTransport(handler))

    def item(self, work):
        with self.sessions() as db:
            data = (db.get(P, work.operation).payload_json if work.flow == "image"
                    else db.get(C, (TENANT, work.operation)).details)
            return data.get(g.JOURNAL, {}).get(g._key(work))

    def state(self, flow, status, **extra):
        return {"object":"image.task" if flow=="image" else "video", "id":TASK,
                "status":status, **extra}

    async def submit(self, adapter, work=None):
        work = work or self.image
        render = ({"size":"1600x1600","references":(REFERENCE,)} if work.flow=="image"
                  else {"size":"720x1280","duration":6,"first_frame":REFERENCE})
        return await g.submit_once(self.sessions, work, adapter, environ=self.env,
                                   clock=self.clock, prompt="exact pinned prompt", **render, **FLAGS)

    async def poll(self, adapter, work=None, fetch=False):
        return await g.poll_once(self.sessions, work or self.image, adapter,
                                 environ=self.env, clock=self.clock, fetch=fetch, **FLAGS)

    async def test_intent_committed_before_post_and_restart_reads_exact_task(self):
        def handler(req):
            self.calls.append((req.method, req.url.path))
            if req.method=="POST":
                item = self.item(self.image)
                self.assertEqual(item["state"],"submitting")
                expected=hashlib.sha256(json.dumps(json.loads(req.content),
                    sort_keys=True,separators=(",",":"),ensure_ascii=False).encode()).hexdigest()
                self.assertEqual(item["requestSha256"],expected)
                return httpx.Response(200,json=self.state("image","queued"))
            if req.url.path.endswith(TASK):
                return httpx.Response(200,json=self.state("image","succeeded",
                    result={"data":[{"url":ORIGIN+"/v1/media/image.png"}]}))
            return httpx.Response(200,content=MEDIA,headers={"Content-Type":"image/png"})
        await self.submit(self.adapter(handler))
        self.assertEqual(self.item(self.image)["taskId"],TASK)
        # New adapter instance simulates restart. Never POST a journaled unit.
        restarted=self.adapter(handler)
        with self.assertRaisesRegex(res.ResourceConflict,"already_journaled"):
            await self.submit(restarted)
        snap, media = await self.poll(restarted,fetch=True)
        self.assertEqual(snap.status,"succeeded")
        self.assertEqual(media.sha256,hashlib.sha256(MEDIA).hexdigest())
        self.assertEqual(self.item(self.image)["state"],"succeeded")
        self.assertEqual(self.item(self.image)["mediaSha256"],media.sha256)
        self.assertNotIn("exact pinned prompt",str(self.item(self.image)))
        self.assertEqual(self.calls,[("POST","/v1/images/generations"),
            ("GET","/v1/images/generations/"+TASK),("GET","/v1/media/image.png")])

    async def test_dispatch_step_restarts_use_exact_task_and_verified_import(self):
        a=self.completed_adapter()
        params={"prompt":"exact pinned prompt","size":"1600x1600","references":(REFERENCE,)}
        async def advance(adapter, render=None):
            return await g.advance_once(self.sessions,self.image,adapter,environ=self.env,
                                        clock=self.clock,render=render,**FLAGS)
        with self.assertRaisesRegex(res.ResourceConflict,"render_required"):
            await advance(a)
        step=await advance(a,params)
        self.assertEqual(step.state,"submitted")
        self.assertEqual(step.task.task_id,TASK)
        # A new instance simulates the dispatcher restart. Stale parameters
        # do not become another POST, and no QA or import state is invented.
        restarted=self.completed_adapter()
        step=await advance(restarted,{"prompt":"ignored on restart"})
        self.assertEqual(step.state,"media_pending_import")
        self.assertEqual(step.media.sha256,hashlib.sha256(MEDIA).hexdigest())
        self.assertEqual(self.item(self.image)["state"],"succeeded")
        saved={"1":{"role":1,"storageVerified":True,"workerId":"muse-image-01",
                    "imageSha256":step.media.sha256}}
        with patch("app.modules.image_orchestrator.worker_driven.receipt_state",
                   return_value=(saved,{},{})):
            with self.sessions() as db,db.begin():
                g.confirm_image_import(db,self.image,NOW,environ=self.env,**FLAGS)
        done=await advance(restarted)
        self.assertEqual(done.state,"imported")
        self.assertEqual(done.task,step.task)
        self.assertIsNone(done.media)
        self.assertEqual(self.calls,[("POST","/v1/images/generations"),
            ("GET","/v1/images/generations/"+TASK),("GET","/v1/media/image.png")])
        with self.sessions() as db:
            self.assertEqual(db.get(R,(TENANT,"shared-1")).owner_operation,IMAGE_ID)

    async def test_restart_discovers_current_owner_without_new_render_arguments(self):
        never=lambda req: self.fail("unknown unit must not contact provider")
        idle=await g.resume_account_once(self.sessions,TENANT,self.adapter(never),
                                         environ=self.env,clock=self.clock,**FLAGS)
        self.assertEqual(idle.state,"await_render_contract")
        self.assertIsNone(idle.work)
        other=await g.resume_account_once(self.sessions,TENANT,self.adapter(never,"muse-03"),
                                          environ=self.env,clock=self.clock,**FLAGS)
        self.assertEqual(other.state,"not_admitted")
        await self.submit(self.completed_adapter())
        # Expired business lease is not a fresh grant, but exact known-task
        # readback is still permitted while the resource remains fenced.
        with self.sessions() as db, db.begin():
            db.get(P,IMAGE_ID).lease_expires_at=datetime.fromtimestamp(NOW-1,timezone.utc)
        resumed=await g.resume_account_once(self.sessions,TENANT,self.completed_adapter(),
                                            environ=self.env,clock=self.clock,**FLAGS)
        self.assertEqual(resumed.state,"media_pending_import")
        self.assertEqual(resumed.work,self.image)
        self.assertEqual(resumed.step.media.sha256,hashlib.sha256(MEDIA).hexdigest())
        self.assertEqual(self.calls,[("POST","/v1/images/generations"),
            ("GET","/v1/images/generations/"+TASK),("GET","/v1/media/image.png")])
        with self.sessions() as db,db.begin():
            image=db.get(P,IMAGE_ID)
            image.payload_json={**image.payload_json,res.ACCOUNT_LEASE_KEY:{
                **image.payload_json[res.ACCOUNT_LEASE_KEY],"resourceEpoch":2}}
        held=await g.resume_account_once(self.sessions,TENANT,self.adapter(never),
                                         environ=self.env,clock=self.clock,**FLAGS)
        self.assertEqual(held.state,"reconciliation_required")
        self.assertIsNone(held.work)

    async def test_restart_confirms_existing_receipt_without_second_fetch(self):
        a=self.completed_adapter()
        await self.submit(a)
        _,media=await self.poll(a,fetch=True)
        receipt={"role":1,"storageVerified":True,"workerId":"muse-image-01",
                 "imageSha256":"a"*64}
        with self.sessions() as db,db.begin():
            image=db.get(P,IMAGE_ID)
            image.payload_json={**image.payload_json,"receipts":{"1":receipt}}
        never=lambda req: self.fail("receipt readback must not contact provider")
        with patch("app.modules.image_orchestrator.worker_driven.receipt_state",
                   return_value=({"1":receipt},{},{})):
            with self.assertRaisesRegex(res.ResourceConflict,"import_unverified"):
                await g.resume_account_once(self.sessions,TENANT,self.adapter(never),
                                             environ=self.env,clock=self.clock,**FLAGS)
            receipt["imageSha256"]=media.sha256
            with self.sessions() as db,db.begin():
                image=db.get(P,IMAGE_ID)
                image.payload_json={**image.payload_json,"receipts":{"1":receipt}}
            imported=await g.resume_account_once(self.sessions,TENANT,self.adapter(never),
                                                  environ=self.env,clock=self.clock,**FLAGS)
        self.assertEqual(imported.state,"imported")
        self.assertEqual(self.item(self.image)["state"],"imported")
        waiting=await g.resume_account_once(self.sessions,TENANT,self.adapter(never),
                                             environ=self.env,clock=self.clock,**FLAGS)
        self.assertEqual(waiting.state,"await_next_unit_or_release")

    async def test_restart_releases_only_completed_exact_image_with_provider_idle(self):
        a=self.completed_adapter()
        saved=await self.completed_image_fixture(a)
        with (patch("app.modules.image_orchestrator.worker_driven.receipt_state",
                    return_value=(saved,{},{})),
              patch.object(a,"ready",return_value=False)):
            with self.assertRaisesRegex(res.ResourceConflict,"provider_not_idle"):
                await g.resume_account_once(self.sessions,TENANT,a,environ=self.env,
                                             clock=self.clock,**FLAGS)
        with (patch("app.modules.image_orchestrator.worker_driven.receipt_state",
                    return_value=(saved,{},{})),patch.object(a,"ready",return_value=True)):
            result=await g.resume_account_once(self.sessions,TENANT,a,environ=self.env,
                                                clock=self.clock,**FLAGS)
        self.assertEqual(result.state,"released")
        self.assertEqual(result.release["providerTaskIds"],[TASK])
        with self.sessions() as db:
            self.assertIsNone(db.get(R,(TENANT,"shared-1")).owner_operation)
        idle=await g.resume_account_once(self.sessions,TENANT,
            self.adapter(lambda req:self.fail("idle must not contact provider")),
            environ=self.env,clock=self.clock,**FLAGS)
        self.assertEqual(idle.state,"idle")

    async def test_restart_preserves_unknown_video_submission_and_exact_aspect(self):
        def timeout(req):
            self.calls.append(req.method)
            raise httpx.ReadTimeout("fixture",request=req)
        with self.assertRaises(TransportError):
            await self.submit(self.adapter(timeout,"muse-02"),self.video)
        never=lambda req: self.fail("ambiguous submission cannot be resent")
        result=await g.resume_account_once(self.sessions,TENANT,self.adapter(never,"muse-02"),
                                          environ=self.env,clock=self.clock,**FLAGS)
        self.assertEqual(result.state,"reconciliation_required")
        self.assertEqual(result.work,self.video)
        self.assertEqual(self.calls,["POST"])
        with self.sessions() as db,db.begin():
            job=db.get(V,(TENANT,"123456790"))
            job.output_receipts={**job.output_receipts,"videoWorkScope":{
                **job.output_receipts["videoWorkScope"],"requiredVideoAspectRatios":["16:9"]}}
        held=await g.resume_account_once(self.sessions,TENANT,self.adapter(never,"muse-02"),
                                         environ=self.env,clock=self.clock,**FLAGS)
        self.assertEqual(held.state,"reconciliation_required")
        self.assertIsNone(held.work)
        with self.sessions() as db:
            self.assertEqual(db.get(R,(TENANT,"shared-2")).owner_operation,VIDEO_ID)

    async def test_dispatch_step_ambiguous_and_failed_units_keep_original_account(self):
        def timeout(req):
            self.calls.append(req.method)
            raise httpx.ReadTimeout("fixture",request=req)
        params={"prompt":"exact","size":"1600x1600","references":(REFERENCE,)}
        with self.assertRaises(TransportError):
            await g.advance_once(self.sessions,self.image,self.adapter(timeout),
                                 environ=self.env,clock=self.clock,render=params,**FLAGS)
        no_network=lambda req: self.fail("unexpected retry")
        held=await g.advance_once(self.sessions,self.image,self.adapter(no_network),
                                 environ=self.env,clock=self.clock,render=params,**FLAGS)
        self.assertEqual(held.state,"reconciliation_required")
        self.assertIsNone(held.task)
        with self.assertRaisesRegex(res.ResourceConflict,"account_mismatch"):
            await g.advance_once(self.sessions,self.image,self.adapter(no_network,"muse-02"),
                                 environ=self.env,clock=self.clock,**FLAGS)
        def video(req):
            self.calls.append(req.method)
            return httpx.Response(200,json=self.state("video",
                "queued" if req.method=="POST" else "failed"))
        v=self.adapter(video,"muse-02")
        params={"prompt":"exact","size":"720x1280","duration":6,"first_frame":REFERENCE}
        first=await g.advance_once(self.sessions,self.video,v,environ=self.env,
                                   clock=self.clock,render=params,**FLAGS)
        self.assertEqual(first.state,"submitted")
        failed=await g.advance_once(self.sessions,self.video,v,environ=self.env,
                                    clock=self.clock,**FLAGS)
        self.assertEqual(failed.state,"reconciliation_required")
        again=await g.advance_once(self.sessions,self.video,self.adapter(no_network,"muse-02"),
                                   environ=self.env,clock=self.clock,**FLAGS)
        self.assertEqual(again.state,"reconciliation_required")
        self.assertEqual(again.task,failed.task)
        self.assertEqual(self.calls,["POST","POST","GET"])
        with self.sessions() as db:
            self.assertEqual(db.get(R,(TENANT,"shared-1")).owner_operation,IMAGE_ID)
            self.assertEqual(db.get(R,(TENANT,"shared-2")).owner_operation,VIDEO_ID)

    async def test_ambiguous_post_and_crash_before_post_are_not_retried(self):
        def handler(req):
            self.calls.append(req.method)
            raise httpx.ReadTimeout("sensitive upstream message",request=req)
        a=self.adapter(handler)
        with self.assertRaises(TransportError):
            await self.submit(a)
        self.assertEqual(self.item(self.image)["state"],"submitting")
        with self.assertRaisesRegex(res.ResourceConflict,"already_journaled"):
            await self.submit(a)
        with self.assertRaisesRegex(res.ResourceConflict,"reconciliation_required"):
            await self.poll(a)
        v=self.adapter(handler,"muse-02")
        # Simulate termination immediately after the journal commit.
        payload=v.video_payload(prompt="exact",size="720x1280",duration=6,first_frame=REFERENCE)
        with self.sessions() as db, db.begin():
            g.begin(db,self.video,v,payload,NOW,environ=self.env,**FLAGS)
        with self.assertRaisesRegex(res.ResourceConflict,"already_journaled"):
            await self.submit(v,self.video)
        self.assertEqual(self.calls,["POST"])

    async def test_wrong_account_epoch_unit_and_pending_prior_fail_before_post(self):
        a=self.adapter(lambda req: httpx.Response(200,json=self.state("image","queued")))
        with self.assertRaisesRegex(res.ResourceConflict,"account_mismatch"):
            await self.submit(self.adapter(lambda req: self.fail("unexpected network"),"muse-02"))
        stale=g.Work(TENANT,"muse-image-01","image",IMAGE_ID,2,"role-01")
        with self.assertRaisesRegex(res.ResourceConflict,"owner_changed"):
            await self.submit(a,stale)
        wrong_ratio=g.Work(TENANT,"muse-02","video",VIDEO_ID,1,"16:9/take-1")
        with self.assertRaisesRegex(res.ResourceConflict,"owner_changed"):
            await self.submit(self.adapter(lambda req: self.fail("unexpected network"),"muse-02"),wrong_ratio)
        await self.submit(a)
        later=g.Work(TENANT,"muse-image-01","image",IMAGE_ID,1,"role-02")
        with self.assertRaisesRegex(res.ResourceConflict,"reconciliation_required"):
            await self.submit(a,later)

    async def test_video_restart_failure_preserves_fence(self):
        def handler(req):
            self.calls.append(req.method)
            return httpx.Response(200,json=self.state("video","queued" if req.method=="POST" else "failed",
                error={"code":"interrupted"}))
        a=self.adapter(handler,"muse-02")
        await self.submit(a,self.video)
        snapshot,_=await self.poll(a,self.video)
        self.assertEqual(snapshot.status,"failed")
        later=g.Work(TENANT,"muse-02","video",VIDEO_ID,1,"9:16/take-2")
        with self.assertRaisesRegex(res.ResourceConflict,"reconciliation_required"):
            await self.submit(a,later)
        with self.sessions() as db:
            self.assertEqual(db.get(R,(TENANT,"shared-2")).owner_operation,VIDEO_ID)
        self.assertEqual(self.calls,["POST","GET"])

    async def test_storage_verifier_must_match_exact_media_before_next_role(self):
        def handler(req):
            if req.method=="POST":
                return httpx.Response(200,json=self.state("image","queued"))
            if req.url.path.endswith(TASK):
                return httpx.Response(200,json=self.state("image","succeeded",
                    result={"data":[{"url":ORIGIN+"/v1/media/image.png"}]}))
            return httpx.Response(200,content=MEDIA,headers={"Content-Type":"image/png"})
        a=self.adapter(handler)
        await self.submit(a)
        _,media=await self.poll(a,fetch=True)
        receipt={"role":1,"storageVerified":True,"workerId":"muse-image-01",
                 "imageSha256":"a"*64}
        # Existing receipt-state verifier is mocked here; real storage and
        # compositor lineage still require production QA.
        with patch("app.modules.image_orchestrator.worker_driven.receipt_state",
                   return_value=({"1":receipt},{},{})):
            with self.assertRaisesRegex(res.ResourceConflict,"import_unverified"):
                with self.sessions() as db, db.begin():
                    g.confirm_image_import(db,self.image,NOW,environ=self.env,**FLAGS)
            receipt["imageSha256"]=media.sha256
            with self.sessions() as db, db.begin():
                g.confirm_image_import(db,self.image,NOW,environ=self.env,**FLAGS)
        self.assertEqual(self.item(self.image)["state"],"imported")
        with self.sessions() as db:
            self.assertEqual(db.get(R,(TENANT,"shared-1")).owner_operation,IMAGE_ID)
        # A new role may submit after a verified receipt, but the provider
        # must issue a new task ID. A reused response remains an ambiguous hold.
        next_role=g.Work(TENANT,"muse-image-01","image",IMAGE_ID,1,"role-02")
        fresh=self.adapter(lambda req: httpx.Response(200,json={
            **self.state("image","queued"),"id":"task_abcdef1234567890"}))
        await self.submit(fresh,next_role)
        self.assertEqual(self.item(next_role)["taskId"],"task_abcdef1234567890")

    async def test_duplicate_provider_task_id_cannot_be_attached_to_new_unit(self):
        def handler(req):
            return httpx.Response(200,json=self.state("image","queued"))
        a=self.adapter(handler)
        await self.submit(a)
        # Simulate the already verified prior unit to isolate the task-ID fence.
        with self.sessions() as db, db.begin():
            row=db.get(P,IMAGE_ID)
            entries=dict(row.payload_json[g.JOURNAL])
            entries[g._key(self.image)]={**entries[g._key(self.image)],"state":"imported"}
            row.payload_json={**row.payload_json,g.JOURNAL:entries}
        later=g.Work(TENANT,"muse-image-01","image",IMAGE_ID,1,"role-02")
        with self.assertRaisesRegex(res.ResourceConflict,"task_reused"):
            await self.submit(a,later)
        self.assertEqual(self.item(later)["state"],"submitting")
        self.assertNotIn("taskId",self.item(later))

    async def completed_image_fixture(self, adapter):
        await self.submit(adapter)
        _, media = await self.poll(adapter, fetch=True)
        saved = {str(n): {"role": n, "storageVerified": True,
                         "workerId": "muse-image-01",
                         "imageSha256": media.sha256 if n == 1 else hashlib.sha256(
                             str(n).encode()).hexdigest()} for n in range(1,14)}
        with patch("app.modules.image_orchestrator.worker_driven.receipt_state",
                   return_value=(saved,{},{})):
            with self.sessions() as db, db.begin():
                g.confirm_image_import(db,self.image,NOW,environ=self.env,**FLAGS)
        with self.sessions() as db, db.begin():
            row=db.get(P,IMAGE_ID)
            row.status="completed"
            row.completed_at=datetime.fromtimestamp(NOW,timezone.utc)
            row.lease_expires_at=None
            row.payload_json={**row.payload_json,"receipts":saved,
                "intents":{k:{"busyUntil":0,"imageSha256":v["imageSha256"]}
                           for k,v in saved.items()}}
        return saved

    def completed_adapter(self):
        def handler(req):
            self.calls.append((req.method,req.url.path))
            if req.method=="POST":
                return httpx.Response(200,json=self.state("image","queued"))
            if req.url.path.endswith(TASK):
                return httpx.Response(200,json=self.state("image","succeeded",
                    result={"data":[{"url":ORIGIN+"/v1/media/image.png"}]}))
            return httpx.Response(200,content=MEDIA,headers={"Content-Type":"image/png"})
        return self.adapter(handler)

    async def test_exact_completed_image_release_preserves_history_and_allows_next_flow(self):
        a=self.completed_adapter()
        saved=await self.completed_image_fixture(a)
        with (patch("app.modules.image_orchestrator.worker_driven.receipt_state",
                    return_value=(saved,{},{})),
              patch.object(a,"ready",return_value=True)):
            receipt=await g.reconcile_completed_image(self.sessions,self.image,a,
                environ=self.env,clock=self.clock,**FLAGS)
        self.assertEqual(receipt["providerTaskIds"],[TASK])
        self.assertEqual(self.calls.count(("POST","/v1/images/generations")),1)
        with self.sessions() as db, db.begin():
            row=db.get(P,IMAGE_ID)
            self.assertNotIn(res.ACCOUNT_LEASE_KEY,row.payload_json)
            self.assertEqual(row.payload_json[g.RELEASE_RECEIPT],receipt)
            self.assertEqual(row.payload_json["receipts"],saved)
            self.assertEqual(row.payload_json[g.JOURNAL]["1:role-01"]["state"],"imported")
            resource=db.get(R,(TENANT,"shared-1"))
            self.assertIsNone(resource.owner_operation)
            next_pin=res.reserve_claim_account(db,TENANT,"muse-01","video",
                "next-command",NOW,environ=self.env,**FLAGS)
            self.assertEqual(next_pin["resourceEpoch"],receipt["lease"]["resourceEpoch"]+1)
        with self.assertRaises(res.ResourceConflict):
            await g.reconcile_completed_image(self.sessions,self.image,a,
                environ=self.env,clock=self.clock,**FLAGS)
        with self.sessions() as db:
            self.assertEqual(db.get(R,(TENANT,"shared-1")).owner_operation,"next-command")

    async def test_completed_image_release_retains_owner_when_provider_busy(self):
        a=self.completed_adapter()
        saved=await self.completed_image_fixture(a)
        with (patch("app.modules.image_orchestrator.worker_driven.receipt_state",
                    return_value=(saved,{},{})),
              patch.object(a,"ready",return_value=False)):
            with self.assertRaisesRegex(res.ResourceConflict,"provider_not_idle"):
                await g.reconcile_completed_image(self.sessions,self.image,a,
                    environ=self.env,clock=self.clock,**FLAGS)
        with self.sessions() as db:
            self.assertEqual(db.get(R,(TENANT,"shared-1")).owner_operation,IMAGE_ID)
            self.assertNotIn(g.RELEASE_RECEIPT,db.get(P,IMAGE_ID).payload_json)

    async def test_completed_image_release_requires_resolved_outbox_and_cas(self):
        a=self.completed_adapter()
        saved=await self.completed_image_fixture(a)
        def change_evidence():
            with self.sessions() as db, db.begin():
                row=db.get(P,IMAGE_ID)
                entries=dict(row.payload_json[g.JOURNAL])
                entries["1:role-01"]={**entries["1:role-01"],"observedAt":NOW+1}
                row.payload_json={**row.payload_json,g.JOURNAL:entries}
            return True
        with (patch("app.modules.image_orchestrator.worker_driven.receipt_state",
                    return_value=(saved,{},{})),
              patch.object(a,"ready",side_effect=change_evidence)):
            with self.assertRaisesRegex(res.ResourceConflict,"evidence_changed"):
                await g.reconcile_completed_image(self.sessions,self.image,a,
                    environ=self.env,clock=self.clock,**FLAGS)
        with self.sessions() as db, db.begin():
            row=db.get(P,IMAGE_ID)
            intents=dict(row.payload_json["intents"])
            intents["1"]={**intents["1"],"busyUntil":NOW+100}
            row.payload_json={**row.payload_json,"intents":intents}
        with patch("app.modules.image_orchestrator.worker_driven.receipt_state",
                   return_value=(saved,{},{})):
            with self.assertRaisesRegex(res.ResourceConflict,"outbox_unresolved"):
                await g.reconcile_completed_image(self.sessions,self.image,a,
                    environ=self.env,clock=self.clock,**FLAGS)
        with self.sessions() as db:
            self.assertEqual(db.get(R,(TENANT,"shared-1")).owner_operation,IMAGE_ID)

    async def test_exact_slot_release_checks_published_gallery_and_preserves_other_roles(self):
        Gallery.__table__.create(self.engine)
        pack = "sp-"+"a"*40
        with self.sessions() as db, db.begin():
            row=db.get(P,IMAGE_ID)
            row.job_type="cam_muse_image_slot_rerun"
            row.entity_type="cam_muse_image_rerun"
            row.payload_json={**row.payload_json,"protocol":"CAM_MUSE_IMAGE_SLOT_RERUN_V1",
                              "slot":1,"packId":pack}
        a=self.completed_adapter()
        await self.submit(a)
        _,media=await self.poll(a,fetch=True)
        rec={"role":1,"imageSha256":media.sha256,"width":1600,"height":1600,
             "storageVerified":True,"workerId":"muse-image-01","published":False}
        with self.sessions() as db, db.begin():
            row=db.get(P,IMAGE_ID)
            row.payload_json={**row.payload_json,"stagedReceipt":rec,
                "stagedStorage":{"drive_file_id":"slot-new"},
                "intent":{"imageSha256":media.sha256,"busyUntil":0}}
            g.confirm_image_import(db,self.image,NOW,environ=self.env,**FLAGS)
            row.status="completed"
            row.completed_at=datetime.fromtimestamp(NOW,timezone.utc)
            row.lease_expires_at=None
            db.add(Picked(tenant_id=TENANT,listing_key=row.entity_id))
            for slot in (1,2):
                db.add(Gallery(tenant_id=TENANT,listing_key=row.entity_id,pack_id=pack,
                    slot=slot,garment_code="C1717",placement="front",design_sha256="b"*64,
                    source_sha256="c"*64,output_sha256=media.sha256 if slot==1 else "d"*64,
                    thumbnail_sha256="e"*64,drive_file_id="slot-new" if slot==1 else "slot-old",
                    drive_thumbnail_id="thumb-"+str(slot),drive_folder_id="folder",
                    drive_thumbnail_folder_id="thumb-folder",native_width=1600,native_height=1600,
                    source_job_id="cam-image-rerun-"+IMAGE_ID if slot==1 else "original"))
        with patch.object(a,"ready",return_value=True):
            with self.assertRaisesRegex(res.ResourceConflict,"outbox_unresolved"):
                await g.reconcile_completed_image(self.sessions,self.image,a,
                    environ=self.env,clock=self.clock,**FLAGS)
            with self.sessions() as db, db.begin():
                row=db.get(P,IMAGE_ID)
                row.payload_json={**row.payload_json,"stagedReceipt":{**rec,"published":True}}
                db.get(Gallery,(TENANT,row.entity_id,pack,1)).drive_file_id="wrong"
            with self.assertRaisesRegex(res.ResourceConflict,"receipt_changed"):
                await g.reconcile_completed_image(self.sessions,self.image,a,
                    environ=self.env,clock=self.clock,**FLAGS)
            with self.sessions() as db, db.begin():
                db.get(Gallery,(TENANT,"123456789",pack,1)).drive_file_id="slot-new"
            released=await g.reconcile_completed_image(self.sessions,self.image,a,
                    environ=self.env,clock=self.clock,**FLAGS)
        self.assertEqual(released["providerTaskIds"],[TASK])
        with self.sessions() as db:
            self.assertIsNone(db.get(R,(TENANT,"shared-1")).owner_flow)
            self.assertEqual(db.get(Gallery,(TENANT,"123456789",pack,2)).output_sha256,"d"*64)
            self.assertEqual(db.get(P,IMAGE_ID).payload_json["stagedReceipt"]["imageSha256"],media.sha256)

    def pin_native_video(self, ratios):
        from app.modules.muse_bridge.story_lite import LITE_OUTPUT,LITE_SOURCE,LITE_POLICY,LITE_TARGET_SECONDS
        from app.modules.muse_bridge.story_prompts import STORY_VERSION
        with self.sessions() as db, db.begin():
            cmd=db.get(C,(TENANT,VIDEO_ID))
            job=db.get(V,(TENANT,"123456790"))
            cmd.artwork_sha256=job.artwork_sha256
            cmd.details={**cmd.details,"requiredVideoAspectRatios":ratios}
            job.output_receipts={**job.output_receipts,
                "videoWorkScope":{**job.output_receipts["videoWorkScope"],
                                  "requiredVideoAspectRatios":ratios},
                "story_contract_v33":{"storyVersion":STORY_VERSION,"artworkSha256":job.artwork_sha256,
                    "garmentSku":"C1717","storyOutputContract":LITE_OUTPUT,
                    "storySourceContract":LITE_SOURCE,"creativePolicy":LITE_POLICY,
                    "targetDurationSeconds":LITE_TARGET_SECONDS}}

    def video_adapter(self):
        count=0
        def handler(req):
            nonlocal count
            self.calls.append((req.method,req.url.path))
            if req.method=="POST":
                count+=1
                return httpx.Response(200,json={**self.state("video","queued"),
                    "id":f"task_{count:016x}"})
            if req.url.path.startswith("/v1/videos/"):
                return httpx.Response(200,json={**self.state("video","succeeded"),
                    "id":req.url.path.rsplit("/",1)[1],
                    "result":{"url":INSTANCE_ORIGINS["muse-02"]+"/v1/media/video.mp4"}})
            return httpx.Response(200,content=MEDIA,headers={"Content-Type":"video/mp4"})
        return self.adapter(handler,"muse-02")

    def record_video_upload(self, ratio, sha, **overrides):
        from app.modules.muse_bridge.story_lite import LITE_OUTPUT,LITE_SOURCE,LITE_POLICY
        with self.sessions() as db, db.begin():
            job=db.get(V,(TENANT,"123456790"))
            receipt={"aspectRatio":ratio,"sha256":sha,"storageVerified":True,
                "storage_provider":"google_drive_managed","drive_file_id":"file-"+ratio,
                "drive_folder_id":"folder","relativeFolder":
                    f"listing_{job.listing_key}/design_{job.artwork_sha256[:16]}_front/video_ugc",
                "contentType":"video/mp4","nativeBytesPreserved":True,"mediaProcessing":"none",
                "storyOutputContract":LITE_OUTPUT,"storySourceContract":LITE_SOURCE,
                "creativePolicy":LITE_POLICY,"qaStatus":"pending_review",**overrides}
            job.output_receipts={**job.output_receipts,"drive_uploads":{
                **job.output_receipts.get("drive_uploads",{}),ratio:receipt}}

    async def test_native_video_both_aspects_release_and_preserve_pending_qa(self):
        self.pin_native_video(["9:16","16:9"])
        a=self.video_adapter()
        for ratio in ("9:16","16:9"):
            work=g.Work(TENANT,"muse-02","video",VIDEO_ID,1,ratio+"/final")
            await self.submit(a,work)
            _,media=await self.poll(a,work,fetch=True)
            self.record_video_upload(ratio,"f"*64)
            with self.assertRaisesRegex(res.ResourceConflict,"import_unverified"):
                with self.sessions() as db, db.begin():
                    g.confirm_native_video_import(db,work,NOW,environ=self.env,**FLAGS)
            self.record_video_upload(ratio,media.sha256)
            with self.sessions() as db, db.begin():
                g.confirm_native_video_import(db,work,NOW,environ=self.env,**FLAGS)
        with self.sessions() as db, db.begin():
            cmd=db.get(C,(TENANT,VIDEO_ID))
            job=db.get(V,(TENANT,"123456790"))
            cmd.status="receipt_submitted"
            cmd.finished_at=datetime.fromtimestamp(NOW,timezone.utc)
            cmd.lease_expires_at=None
            cmd.details={**cmd.details,"outcome":"success","completedPhase":"create_video"}
            job.status="submitted"
            job.lease_expires_at=None
        with patch.object(a,"ready",return_value=False):
            with self.assertRaisesRegex(res.ResourceConflict,"provider_not_idle"):
                await g.reconcile_completed_native_video(self.sessions,work,a,
                    environ=self.env,clock=self.clock,**FLAGS)
        with patch.object(a,"ready",return_value=True):
            resumed=await g.resume_account_once(self.sessions,TENANT,a,
                    environ=self.env,clock=self.clock,**FLAGS)
        self.assertEqual(resumed.state,"released")
        release=resumed.release
        self.assertEqual(set(release["providerTaskIds"]),{"task_0000000000000001","task_0000000000000002"})
        with self.sessions() as db, db.begin():
            cmd=db.get(C,(TENANT,VIDEO_ID))
            job=db.get(V,(TENANT,"123456790"))
            self.assertNotIn(res.ACCOUNT_LEASE_KEY,cmd.details)
            self.assertNotIn(res.ACCOUNT_LEASE_KEY,job.output_receipts)
            self.assertEqual(job.output_receipts["gatewayAccountReleases"][VIDEO_ID],release)
            self.assertTrue(all(v["qaStatus"]=="pending_review"
                                for v in job.output_receipts["drive_uploads"].values()))
            self.assertIsNone(db.get(R,(TENANT,"shared-2")).owner_flow)
            next_pin=res.reserve_claim_account(db,TENANT,"muse-image-02","image",
                "next-image",NOW,environ=self.env,**FLAGS)
            self.assertEqual(next_pin["resourceEpoch"],release["lease"]["resourceEpoch"]+1)

    async def test_two_aspect_upload_closed_child_can_complete_parent_after_restart(self):
        self.pin_native_video(["9:16","16:9"])
        a=self.video_adapter()
        for ratio in ("9:16","16:9"):
            work=g.Work(TENANT,"muse-02","video",VIDEO_ID,1,ratio+"/final")
            await self.submit(a,work)
            _,media=await self.poll(a,work,fetch=True)
            self.record_video_upload(ratio,media.sha256)
            with self.sessions() as db,db.begin():
                g.confirm_native_video_import(db,work,NOW,environ=self.env,**FLAGS)
        with self.sessions() as db,db.begin():
            cmd=db.get(C,(TENANT,VIDEO_ID))
            cmd.lease_hash="a"*64
            job=db.get(V,(TENANT,"123456790"))
            job.status="submitted"
            job.lease_hash=None
            job.lease_expires_at=None
            job.output_receipts={**job.output_receipts,
                "videos":[job.output_receipts["drive_uploads"][r] for r in ("9:16","16:9")]}
        async def unexpected(*args):
            self.fail("completion must not request another render")
        calls=[]
        async def fake_success(owner):
            calls.append(owner.operation)
            return True
        args=(self.sessions,TENANT,{"muse-02":a},{})
        kw=dict(environ=self.env,clock=self.clock,claim_offer=unexpected,
                prepare_unit=unexpected,import_media=unexpected,**FLAGS)
        original=list(self.calls)
        pending=await g.dispatch_round_once(*args,**kw,complete_operation=fake_success)
        self.assertEqual(pending[0].state,"await_operation_completion")
        self.assertEqual(calls,[VIDEO_ID])
        with self.sessions() as db,db.begin():
            job=db.get(V,(TENANT,"123456790"))
            saved=dict(job.output_receipts)
            job.output_receipts={**saved,"videos":[saved["videos"][0],{**saved["videos"][1],"sha256":"f"*64}]}
        blocked=await g.dispatch_round_once(*args,**kw,complete_operation=fake_success)
        self.assertEqual(blocked[0].state,"reconciliation_required")
        self.assertEqual(calls,[VIDEO_ID])
        self.assertEqual(original,self.calls)
        with self.sessions() as db:
            self.assertEqual(db.get(R,(TENANT,"shared-2")).owner_operation,VIDEO_ID)

    async def test_image_completion_discovery_checks_all_receipts_before_callback(self):
        a=self.completed_adapter()
        saved=await self.completed_image_fixture(a)
        with self.sessions() as db,db.begin():
            row=db.get(P,IMAGE_ID)
            row.status="processing"
            row.completed_at=None
            row.lease_expires_at=datetime.fromtimestamp(NOW+1800,timezone.utc)
        async def unexpected(*args):
            self.fail("completion must not request another render")
        async def complete(owner):
            with self.sessions() as db,db.begin():
                row=db.get(P,owner.operation)
                row.status="completed"
                row.completed_at=datetime.fromtimestamp(NOW,timezone.utc)
                row.lease_expires_at=None
        args=(self.sessions,TENANT,{"muse-01":a},{})
        kw=dict(environ=self.env,clock=self.clock,claim_offer=unexpected,
                prepare_unit=unexpected,import_media=unexpected,**FLAGS)
        original=list(self.calls)
        with patch("app.modules.image_orchestrator.worker_driven.receipt_state",
                   return_value=(saved,{},{})):
            with self.sessions() as db,db.begin():
                row=db.get(P,IMAGE_ID)
                intents=dict(row.payload_json["intents"])
                intents["1"]={**intents["1"],"busyUntil":NOW+1}
                row.payload_json={**row.payload_json,"intents":intents}
            held=await g.dispatch_round_once(*args,**kw,complete_operation=unexpected)
            self.assertEqual(held[0].state,"reconciliation_required")
            with self.sessions() as db,db.begin():
                row=db.get(P,IMAGE_ID)
                intents=dict(row.payload_json["intents"])
                intents["1"]={**intents["1"],"busyUntil":0}
                row.payload_json={**row.payload_json,"intents":intents}
            ready=await g.dispatch_round_once(*args,**kw)
            self.assertEqual(ready[0].state,"await_operation_completion")
            done=await g.dispatch_round_once(*args,**kw,complete_operation=complete)
            self.assertEqual(done[0].state,"release_completed_image")
        self.assertEqual(original,self.calls)
        with self.sessions() as db:
            self.assertEqual(db.get(R,(TENANT,"shared-1")).owner_operation,IMAGE_ID)

    async def test_native_video_requires_pinned_contract_and_blocks_take_shortcut(self):
        a=self.video_adapter()
        direct=g.Work(TENANT,"muse-02","video",VIDEO_ID,1,"9:16/final")
        with self.assertRaisesRegex(res.ResourceConflict,"direct_final_required"):
            await self.submit(a,direct)
        self.assertEqual(self.calls,[])
        with self.assertRaisesRegex(res.ResourceConflict,"direct_final_required"):
            with self.sessions() as db, db.begin():
                g.confirm_native_video_import(db,self.video,NOW,environ=self.env,**FLAGS)
        self.pin_native_video(["9:16"])
        await self.submit(a,direct)
        _,media=await self.poll(a,direct,fetch=True)
        self.record_video_upload("9:16",media.sha256,nativeBytesPreserved=False)
        with self.assertRaisesRegex(res.ResourceConflict,"import_unverified"):
            with self.sessions() as db, db.begin():
                g.confirm_native_video_import(db,direct,NOW,environ=self.env,**FLAGS)
        self.record_video_upload("9:16",media.sha256)
        with self.sessions() as db, db.begin():
            g.confirm_native_video_import(db,direct,NOW,environ=self.env,**FLAGS)
        with self.assertRaisesRegex(res.ResourceConflict,"business_not_reconciled"):
            await g.reconcile_completed_native_video(self.sessions,direct,a,
                environ=self.env,clock=self.clock,**FLAGS)
        with self.sessions() as db:
            self.assertEqual(db.get(R,(TENANT,"shared-2")).owner_operation,VIDEO_ID)

    async def test_observed_adapter_429_persists_only_exact_account_and_retains_journal(self):
        from app.modules.muse_bridge.worker_failover import cooldown_status
        def throttled(req):
            self.calls.append(req.method)
            return httpx.Response(429,headers={"Retry-After":"345"},json={"private":"hidden"})
        with self.assertRaises(TransportError) as err:
            await self.submit(self.adapter(throttled))
        self.assertTrue(err.exception.submission_uncertain)
        self.assertEqual(err.exception.retry_after_seconds,345)
        self.assertNotIn("hidden",str(err.exception))
        now=datetime.fromtimestamp(NOW,timezone.utc)
        status=cooldown_status(self.env,"muse-01",now=now,read_only=True)
        self.assertEqual((status["reason"],status["secondsRemaining"]),("provider_rate_limit",345))
        self.assertFalse(cooldown_status(self.env,"muse-02",now=now,read_only=True)["cooldownActive"])
        self.assertEqual(self.item(self.image)["state"],"submitting")
        held=await g.resume_account_once(self.sessions,TENANT,
            self.adapter(lambda req:self.fail("ambiguous submit retried")),
            environ=self.env,clock=self.clock,**FLAGS)
        self.assertEqual(held.state,"reconciliation_required")
        self.assertEqual(self.calls,["POST"])
        with self.sessions() as db:
            self.assertEqual(db.get(R,(TENANT,"shared-1")).owner_operation,IMAGE_ID)

    def add_idle_gateway_accounts(self):
        for i in (3,4):
            account=f"muse-0{i}"
            self.record["workers"][account]={"status":"active"}
            self.record["gatewayAccountBindings"]["accounts"][account]={
                "resourceId":f"shared-{i}","imageWorkerId":None if i==3 else f"muse-image-0{i}",
                "videoWorkerId":account,"providerIdentitySha256":str(i)*64,
                "verificationReceiptSha256":str(i+2)*64}
        bindings=accounts.gateway_account_bindings(self.env,TENANT)
        for binding in bindings:
            self.record["gatewayClaimActivation"][binding.account_id]={
                "bindingSha256":binding.binding_sha256,"drainReceiptSha256":"a"*64,
                "integrationReceiptSha256":"b"*64}
        with self.sessions() as db,db.begin():
            for i in (3,4):
                db.add(R(tenant_id=TENANT,resource_id=f"shared-{i}",
                         integration_verified=True,shared_with_video=True))

    def round_image_offer(self,account,listing="123456793"):
        from app.modules.image_orchestrator.worker_driven import new_offer_id
        descriptor={"artworkSha256":"a"*64,"sourceSha256":"b"*64,
                    "sourceJobId":"source-fixture","sourceAssetId":"asset-fixture"}
        return {"accountId":account,"workerId":"muse-image-"+account[-2:],
                "flow":"image","workId":new_offer_id(listing,descriptor),
                "readySince":NOW-30,"priority":0,"rerun":False},descriptor

    async def claim_round_image(self,offer,descriptor,listing,operation):
        # Existing capacity fence and business pin, fixture-only claim
        # callback; actual receiver HTTP paths have separate tests.
        with self.sessions() as db,db.begin():
            pin=res.reserve_claim_account(db,TENANT,offer.worker_id,"image",
                operation,NOW,environ=self.env,**FLAGS)
            db.add(P(id=operation,tenant_id=TENANT,job_type="cam_muse_image_worker_driven",
                entity_type="cam_muse_image",entity_id=listing,
                idempotency_key="round-"+operation,status="processing",claimed_by=offer.worker_id,
                attempt_count=1,lease_expires_at=datetime.fromtimestamp(NOW+1800,timezone.utc),
                payload_json={"protocol":"CAM_MUSE_IMAGE_WORKER_DRIVEN_V1","epoch":1,
                              "receipts":{},**descriptor,res.ACCOUNT_LEASE_KEY:pin}))

    @staticmethod
    def round_poll(*offers):
        return {"gatewayOfferProtocol":"CAM_MUSE_GATEWAY_OFFER_V1","gatewayOffers":list(offers)}

    async def test_bounded_round_recovers_before_fresh_claim_and_isolates_other_failure(self):
        self.add_idle_gateway_accounts()
        a=self.completed_adapter()
        await self.submit(a)
        offered,descriptor=self.round_image_offer("muse-04")
        image3="00000000-0000-4000-8000-000000000003"
        provider_calls=[]
        def handle(req):
            provider_calls.append(req.method)
            return httpx.Response(200,json=self.state("image","queued"))
        adapters={"muse-01":a,"muse-02":self.adapter(
            lambda req:self.fail("failed contract must not contact provider"),"muse-02"),
            "muse-04":self.adapter(handle,"muse-04"),
            "muse-03":self.adapter(lambda req:self.fail("invalid poll contacted provider"),"muse-03")}
        claims=[]
        async def claim(offer):
            claims.append(offer.account_id)
            await self.claim_round_image(offer,descriptor,"123456793",image3)
        async def prepare(owner):
            if owner.worker=="muse-02":
                raise RuntimeError("private fixture error")
            self.assertEqual(owner.operation,image3)
            return g.PreparedUnit(g.Work(TENANT,owner.worker,"image",image3,1,"role-01"),
                {"prompt":"exact pinned prompt","size":"1600x1600","references":(REFERENCE,)})
        imports=[]
        async def upload(work,media):
            imports.append(work.operation)
            receipt={"role":1,"storageVerified":True,"workerId":work.worker,"imageSha256":media.sha256}
            with self.sessions() as db,db.begin():
                row=db.get(P,work.operation)
                row.payload_json={**row.payload_json,"receipts":{"1":receipt}}
        def receipt_state(db,row):
            return row.payload_json["receipts"],{},{}
        with patch("app.modules.image_orchestrator.worker_driven.receipt_state",side_effect=receipt_state):
            result=await g.dispatch_round_once(self.sessions,TENANT,adapters,
                {"muse-04":[self.round_poll(offered)],"muse-03":[{"bad":"fixture"}]},
                environ=self.env,clock=self.clock,claim_offer=claim,prepare_unit=prepare,
                import_media=upload,**FLAGS)
        self.assertEqual({r.account_id:r.state for r in result},
            {"muse-01":"imported","muse-02":"runner_error","muse-04":"submitted","muse-03":"poll_invalid"})
        self.assertEqual(claims,["muse-04"])
        self.assertEqual(imports,[IMAGE_ID])
        self.assertEqual(provider_calls,["POST"])
        self.assertEqual(self.item(self.image)["state"],"imported")
        self.assertNotIn("private fixture error",str(result))
        with self.sessions() as db:
            self.assertIsNone(db.get(R,(TENANT,"shared-3")).owner_operation)
            self.assertEqual(db.get(R,(TENANT,"shared-4")).owner_operation,image3)

    async def test_round_allocates_four_concurrent_units_without_fixed_flow_partition(self):
        import asyncio
        from app.modules.muse_bridge.command_queue import video_offer_id
        from app.modules.muse_bridge.story_lite import LITE_OUTPUT,LITE_SOURCE,LITE_POLICY,LITE_TARGET_SECONDS
        from app.modules.muse_bridge.story_prompts import STORY_VERSION
        from uuid import uuid4
        self.add_idle_gateway_accounts()
        # All four fixture slots start idle; the two setup grants have
        # never made a provider request. This is not a production release.
        with self.sessions() as db,db.begin():
            for i,flow,worker,op in ((1,"image","muse-image-01",IMAGE_ID),
                                      (2,"video","muse-02",VIDEO_ID)):
                row=db.get(R,(TENANT,f"shared-{i}"))
                res.release(db,TENANT,row.resource_id,flow,worker,op,row.epoch,
                            verified_idle=True,**FLAGS)
        ids=tuple(f"muse-{i:02d}" for i in range(1,5))
        expiry=datetime.fromtimestamp(NOW+1800,timezone.utc)
        command_id=str(uuid4())
        listing_video="123456799"
        video_item={"phase":"create_video","status":"pending","commandId":command_id,
                    "listingId":listing_video,"artworkSha256":"a"*64,"attempts":0}
        video_key=video_offer_id(video_item)
        descriptors={}
        polls={}
        for account in ids:
            images=[]
            for listing in ("123456791","123456792","123456793"):
                offer,desc=self.round_image_offer(account,listing)
                descriptors[offer["workId"]]=(listing,desc)
                images.append(offer)
            video={"accountId":account,"workerId":account,"flow":"video",
                   "workId":video_key,"commandId":command_id,"readySince":NOW-30,
                   "priority":0,"rerun":False}
            polls[account]=[self.round_poll(*images),self.round_poll(video)]
        claims=[]
        async def claim(offer):
            claims.append((offer.account_id,offer.flow,offer.work_id))
            if offer.flow=="image":
                listing,desc=descriptors[offer.work_id]
                await self.claim_round_image(offer,desc,listing,str(uuid4()))
                return
            with self.sessions() as db,db.begin():
                pin=res.reserve_claim_account(db,TENANT,offer.worker_id,"video",
                    command_id,NOW,environ=self.env,**FLAGS)
                db.add(V(tenant_id=TENANT,listing_key=listing_video,picked_at=expiry,
                    title="fixture",artwork_sha256="a"*64,source_state="ready_for_muse",
                    status="claimed",attempts=1,lease_expires_at=expiry,
                    output_receipts={"museWorkerOwner":offer.worker_id,res.ACCOUNT_LEASE_KEY:pin,
                        "videoWorkScope":{"commandId":command_id,"commandClaimAttempt":1,
                                          "requiredVideoAspectRatios":["9:16"]},
                        "story_contract_v33":{"storyVersion":STORY_VERSION,"artworkSha256":"a"*64,
                            "garmentSku":"C1717","storyOutputContract":LITE_OUTPUT,
                            "storySourceContract":LITE_SOURCE,"creativePolicy":LITE_POLICY,
                            "targetDurationSeconds":LITE_TARGET_SECONDS}}))
                db.flush()
                db.add(C(tenant_id=TENANT,command_id=command_id,listing_key=listing_video,
                    artwork_sha256="a"*64,action="create_video",phase="create_video",
                    request_id="round-video",status="claimed",attempts=1,lease_expires_at=expiry,
                    details={"museWorkerOwner":offer.worker_id,res.ACCOUNT_LEASE_KEY:pin,
                             "requiredVideoAspectRatios":["9:16"]}))
        async def prepare(owner):
            unit="role-01" if owner.flow=="image" else "9:16/final"
            render=({"size":"1600x1600","references":(REFERENCE,)} if owner.flow=="image"
                    else {"size":"720x1280","duration":6,"first_frame":REFERENCE})
            return g.PreparedUnit(g.Work(TENANT,owner.worker,owner.flow,owner.operation,
                                         owner.business_epoch,unit),
                                  {"prompt":"exact pinned fixture",**render})
        entered=[]
        barrier=asyncio.Event()
        async def handler(req):
            self.assertEqual(req.method,"POST")
            entered.append(req.url.port)
            if len(entered)==4:
                barrier.set()
            await asyncio.wait_for(barrier.wait(),timeout=5)
            flow="image" if req.url.path.endswith("/generations") else "video"
            return httpx.Response(200,json=self.state(flow,"queued"))
        adapters={a:self.adapter(handler,a) for a in ids}
        async def unexpected(*args):
            self.fail("fresh submit must not claim media receipt")
        result=await g.dispatch_round_once(self.sessions,TENANT,adapters,polls,
            environ=self.env,clock=self.clock,claim_offer=claim,prepare_unit=prepare,
            import_media=unexpected,**FLAGS)
        self.assertEqual([r.state for r in result],["submitted"]*4)
        self.assertEqual(len({r.operation for r in result}),4)
        self.assertEqual(set(entered),{18761,18762,18763,18764})
        self.assertEqual([flow for _,flow,_ in claims].count("image"),3)
        self.assertEqual([flow for _,flow,_ in claims].count("video"),1)
        self.assertIn(("muse-03","video",video_key),claims)
        self.assertEqual(len({work for _,_,work in claims}),4)

    async def test_round_claim_timeout_keeps_committed_grant_for_next_recovery(self):
        import asyncio
        self.add_idle_gateway_accounts()
        offered,descriptor=self.round_image_offer("muse-04")
        image3="00000000-0000-4000-8000-000000000003"
        never=self.adapter(lambda req:self.fail("timeout caused provider submission"),"muse-04")
        claims=[]
        async def claim(offer):
            claims.append(offer.work_id)
            await self.claim_round_image(offer,descriptor,"123456793",image3)
            await asyncio.Event().wait()
        async def unexpected(*args):
            self.fail("unexpected callback")
        args=(self.sessions,TENANT,{"muse-04":never},{"muse-04":[self.round_poll(offered)]})
        kw=dict(environ=self.env,clock=self.clock,claim_offer=claim,
                prepare_unit=unexpected,import_media=unexpected,
                timeouts=g.RoundTimeouts(claim=.05),**FLAGS)
        result=await g.dispatch_round_once(*args,**kw)
        self.assertEqual(result[0].state,"callback_timeout")
        with self.sessions() as db:
            self.assertEqual(db.get(R,(TENANT,"shared-4")).owner_operation,image3)
            self.assertNotIn(g.JOURNAL,db.get(P,image3).payload_json)
        async def prepare(owner):
            self.assertEqual(owner.operation,image3)
            return None
        kw["prepare_unit"]=prepare
        recovered=await g.dispatch_round_once(*args,**kw)
        self.assertEqual(recovered[0].state,"await_render_contract")
        self.assertEqual(claims,[offered["workId"]])

    async def test_round_upload_timeout_recovers_existing_receipt_without_duplicate_upload(self):
        import asyncio
        a=self.completed_adapter()
        await self.submit(a)
        imports=[]
        async def upload(work,media):
            imports.append(work.operation)
            receipt={"role":1,"storageVerified":True,"workerId":work.worker,
                     "imageSha256":media.sha256}
            with self.sessions() as db,db.begin():
                row=db.get(P,work.operation)
                row.payload_json={**row.payload_json,"receipts":{"1":receipt}}
            await asyncio.Event().wait()
        async def unexpected(*args):
            self.fail("unexpected callback")
        args=(self.sessions,TENANT,{"muse-01":a},{})
        kw=dict(environ=self.env,clock=self.clock,claim_offer=unexpected,
                prepare_unit=unexpected,import_media=upload,
                timeouts=g.RoundTimeouts(upload=.05),**FLAGS)
        def receipt_state(db,row):
            return row.payload_json["receipts"],{},{}
        with patch("app.modules.image_orchestrator.worker_driven.receipt_state",side_effect=receipt_state):
            first=await g.dispatch_round_once(*args,**kw)
            self.assertEqual(first[0].state,"callback_timeout")
            self.assertEqual(self.item(self.image)["state"],"succeeded")
            calls=list(self.calls)
            second=await g.dispatch_round_once(*args,**kw)
        self.assertEqual(second[0].state,"imported")
        self.assertEqual(self.item(self.image)["state"],"imported")
        self.assertEqual(imports,[IMAGE_ID])
        self.assertEqual(self.calls,calls)

    async def test_prepare_timeout_isolated_from_other_account_and_preserves_pin(self):
        import asyncio
        offered,descriptor=self.round_image_offer("muse-04")
        self.add_idle_gateway_accounts()
        image3="00000000-0000-4000-8000-000000000003"
        async def prepare(owner):
            if owner.operation==IMAGE_ID:
                # Even if a callback suppresses cancellation and returns a
                # render contract, the elapsed deadline cannot grant submit.
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    pass
                return g.PreparedUnit(self.image,{"prompt":"must not submit",
                    "size":"1600x1600","references":(REFERENCE,)})
            return g.PreparedUnit(g.Work(TENANT,owner.worker,"image",image3,1,"role-01"),
                {"prompt":"exact fixture","size":"1600x1600","references":(REFERENCE,)})
        async def claim(offer):
            await self.claim_round_image(offer,descriptor,"123456793",image3)
        async def unexpected(*args):
            self.fail("unexpected callback")
        a=self.adapter(lambda req:self.fail("expired prepare caused submit"))
        b=self.adapter(lambda req:httpx.Response(200,json=self.state("image","queued")),"muse-04")
        result=await g.dispatch_round_once(self.sessions,TENANT,{"muse-01":a,"muse-04":b},
            {"muse-04":[self.round_poll(offered)]},environ=self.env,clock=self.clock,
            claim_offer=claim,prepare_unit=prepare,import_media=unexpected,
            timeouts=g.RoundTimeouts(prepare=.05),**FLAGS)
        self.assertEqual([r.state for r in result],["callback_timeout","submitted"])
        self.assertIsNone(self.item(self.image))
        with self.sessions() as db:
            self.assertEqual(db.get(R,(TENANT,"shared-1")).owner_operation,IMAGE_ID)
            self.assertEqual(db.get(R,(TENANT,"shared-4")).owner_operation,image3)

    async def test_round_does_not_submit_when_exact_claim_or_import_receipt_missing(self):
        self.add_idle_gateway_accounts()
        offered,descriptor=self.round_image_offer("muse-04")
        image3="00000000-0000-4000-8000-000000000003"
        never=self.adapter(lambda req:self.fail("mismatched claim contacted provider"),"muse-04")
        async def wrong_claim(offer):
            await self.claim_round_image(offer,descriptor,"123456794",image3)
        async def unexpected(*args):
            self.fail("unexpected callback")
        result=await g.dispatch_round_once(self.sessions,TENANT,{"muse-04":never},
            {"muse-04":[self.round_poll(offered)]},environ=self.env,clock=self.clock,
            claim_offer=wrong_claim,prepare_unit=unexpected,import_media=unexpected,**FLAGS)
        self.assertEqual(result[0].state,"hold")
        with self.sessions() as db:
            self.assertEqual(db.get(R,(TENANT,"shared-4")).owner_operation,image3)
            self.assertNotIn(g.JOURNAL,db.get(P,image3).payload_json)
        a=self.completed_adapter()
        await self.submit(a)
        async def false_success(work,media):
            return True  # Not a CAM receipt, must never be treated as import.
        result=await g.dispatch_round_once(self.sessions,TENANT,{"muse-01":a},{},
            environ=self.env,clock=self.clock,claim_offer=unexpected,
            prepare_unit=unexpected,import_media=false_success,**FLAGS)
        self.assertEqual(result[0].state,"media_pending_import")
        self.assertEqual(self.item(self.image)["state"],"succeeded")

    async def test_active_account_cooldown_blocks_new_intent_and_known_task_network_only(self):
        from app.modules.muse_bridge.worker_failover import report_provider_cooldown
        now=datetime.fromtimestamp(NOW,timezone.utc)
        report_provider_cooldown(self.env,"muse-01",provider_status=429,
            retry_after_seconds=120,now=now)
        a=self.completed_adapter()
        with self.assertRaisesRegex(res.ResourceConflict,"gateway_account_cooldown"):
            await self.submit(a)
        self.assertIsNone(self.item(self.image))
        self.assertEqual(self.calls,[])
        # The other account can continue and no task is transferred.
        video=self.video_adapter()
        await self.submit(video,self.video)
        self.assertEqual(self.item(self.video)["state"],"queued")
        # At expiry the original account can submit its own unit.
        self.clock=lambda:NOW+121
        await self.submit(a)
        report_provider_cooldown(self.env,"muse-01",provider_status=429,
            retry_after_seconds=120,now=datetime.fromtimestamp(NOW+121,timezone.utc))
        calls=list(self.calls)
        with self.assertRaisesRegex(res.ResourceConflict,"gateway_account_cooldown"):
            await self.poll(a,fetch=True)
        with self.assertRaisesRegex(res.ResourceConflict,"gateway_account_cooldown"):
            await g.resume_account_once(self.sessions,TENANT,a,environ=self.env,clock=self.clock,**FLAGS)
        self.assertEqual(self.calls,calls)
        self.assertEqual(self.item(self.image)["taskId"],TASK)
        self.clock=lambda:NOW+242
        _,media=await self.poll(a,fetch=True)
        self.assertEqual(media.sha256,hashlib.sha256(MEDIA).hexdigest())

    async def test_daily_video_budget_blocks_new_video_but_not_image_or_readback(self):
        from app.modules.muse_bridge.worker_failover import report_provider_cooldown
        now=datetime.fromtimestamp(NOW,timezone.utc)
        report_provider_cooldown(self.env,"muse-02",provider_status=429,
            retry_after_seconds=60,reason="video_daily_budget_exhausted",now=now)
        a=self.video_adapter()
        with self.assertRaisesRegex(res.ResourceConflict,"gateway_account_cooldown"):
            await self.submit(a,self.video)
        self.assertIsNone(self.item(self.video))
        report_provider_cooldown(self.env,"muse-01",provider_status=429,
            retry_after_seconds=120,reason="video_daily_budget_exhausted",now=now)
        await self.submit(self.completed_adapter())
        self.clock=lambda:NOW+61
        await self.submit(a,self.video)
        report_provider_cooldown(self.env,"muse-02",provider_status=429,
            retry_after_seconds=120,reason="video_daily_budget_exhausted",
            now=datetime.fromtimestamp(NOW+61,timezone.utc))
        _,media=await self.poll(a,self.video,fetch=True)
        self.assertEqual(media.sha256,hashlib.sha256(MEDIA).hexdigest())

    async def test_known_video_task_throttle_is_not_a_new_submission(self):
        from app.modules.muse_bridge.worker_failover import cooldown_status
        def handler(req):
            self.calls.append(req.method)
            if req.method=="POST":return httpx.Response(200,json=self.state("video","queued"))
            return httpx.Response(429,json={"error":"not a daily budget proof"})
        a=self.adapter(handler,"muse-02")
        await self.submit(a,self.video)
        with self.assertRaises(TransportError):
            await self.poll(a,self.video)
        self.assertEqual(self.item(self.video)["state"],"queued")
        self.assertEqual(self.item(self.video)["taskId"],TASK)
        now=datetime.fromtimestamp(NOW,timezone.utc)
        self.assertEqual(cooldown_status(self.env,"muse-02",now=now,read_only=True)["secondsRemaining"],120)
        self.assertFalse(cooldown_status(self.env,"muse-01",now=now,read_only=True)["cooldownActive"])
        self.assertEqual(self.calls,["POST","GET"])

    async def test_readback_refuses_changed_physical_binding_before_provider_contact(self):
        a=self.completed_adapter()
        await self.submit(a)
        original=self.item(self.image)
        self.record["gatewayAccountBindings"]["accounts"]["muse-01"]["providerIdentitySha256"]="9"*64
        binding=accounts.gateway_account_bindings(self.env,TENANT)[0]
        self.record["gatewayClaimActivation"]["muse-01"]["bindingSha256"]=binding.binding_sha256
        with self.assertRaisesRegex(res.ResourceConflict,"gateway_account_binding_changed"):
            await self.poll(self.adapter(lambda req:self.fail("changed binding contacted provider")))
        with self.assertRaisesRegex(res.ResourceConflict,"gateway_account_binding_changed"):
            await g.advance_once(self.sessions,self.image,a,environ=self.env,clock=self.clock,**FLAGS)
        self.assertEqual(self.item(self.image),original)
        self.assertEqual(self.calls,[("POST","/v1/images/generations")])
        with self.sessions() as db:
            self.assertEqual(db.get(R,(TENANT,"shared-1")).owner_operation,IMAGE_ID)

    async def test_exact_task_poll_can_reconcile_expired_lease_but_not_resubmit(self):
        a=self.adapter(lambda req: httpx.Response(200,json=self.state("image","queued")))
        await self.submit(a)
        self.clock=lambda: NOW+7200
        snap,_=await self.poll(a)
        self.assertEqual(snap.status,"queued")
        with self.assertRaisesRegex(res.ResourceConflict,"owner_changed"):
            await self.submit(a,g.Work(TENANT,"muse-image-01","image",IMAGE_ID,1,"role-02"))
        with self.sessions() as db:
            self.assertEqual(db.get(R,(TENANT,"shared-1")).owner_operation,IMAGE_ID)

if __name__=="__main__":
    unittest.main()