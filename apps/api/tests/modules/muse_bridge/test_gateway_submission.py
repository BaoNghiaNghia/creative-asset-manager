"""Durable journal and transport tests on existing-style ephemeral fixtures.

SQLite is not evidence of production PostgreSQL concurrency or provider access.
"""
import hashlib
import json
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

import httpx
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.modules.muse_bridge import gateway_submission as g, worker_accounts as accounts
from app.modules.muse_bridge.model import CamMuseCommand as C, CamMuseJob as V
from app.modules.muse_bridge.muse2api_adapter import Muse2APIAdapter, Reference, TransportError
from app.modules.processing.model import ProcessingJobModel as P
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
        for model in (P, V, C, R):
            model.__table__.create(self.engine)
        self.sessions = sessionmaker(self.engine)
        self.env = {"CAM_MUSE_TENANT_ID": TENANT}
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
        return Muse2APIAdapter(account, ORIGIN, KEY, transport=httpx.MockTransport(handler))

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
