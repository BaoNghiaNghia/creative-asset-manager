"""Worker-driven dispatch regressions: fake runtime, isolated DB, no production I/O."""
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from fastapi import HTTPException, Request
from sqlalchemy.orm import Session

from app.modules.muse_bridge import (
    router as m, worker_failover as f, execution_policy, progress_watch, telegram_text
)
from app.modules.muse_bridge.model import CamMuseCommand as C, CamMuseJob as J
from tests.test_muse_claim_atomic import AtomicClaimTests, TENANT, LID, CID, NOW, SHA, PREFIX


def cooldown(active=False, reason=None):
    return {"cooldownActive": active, "reason": reason, "secondsRemaining": 600 if active else 0,
            "cooldownUntilUtc": NOW.isoformat() if active else None}


class PoolTests(TestCase):
    def routing(self, env, second_ready=True, a=False, b=False):
        with patch.object(f,"worker_execution_readiness",
                          side_effect=lambda e,w: {"ready": w=="muse-01" or second_ready}), \
             patch.object(f,"cooldown_status",side_effect=lambda e,w,**kw: cooldown(a if w=="muse-01" else b)):
            return f.failover_status(env,now=NOW)

    def test_both_independently_ready(self):
        r=self.routing({})
        self.assertTrue(r["parallelReady"])
        self.assertEqual(r["dispatchMode"],"worker_driven")
        self.assertEqual(r["eligibleWorkers"],["muse-01","muse-02"])
        self.assertTrue(f.routing_allows_worker(r,"muse-02"))

    def test_rollback_standby(self):
        r=self.routing({"CAM_MUSE_VIDEO_WORKER_DRIVEN_ENABLED":"false"})
        self.assertEqual(r["eligibleWorkers"],["muse-01"])
        self.assertFalse(f.routing_allows_worker(r,"muse-02"))

    def test_second_not_verified_or_cooling(self):
        self.assertEqual(self.routing({},second_ready=False)["eligibleWorkers"],["muse-01"])
        self.assertEqual(self.routing({},b=True)["eligibleWorkers"],["muse-01"])
        self.assertEqual(self.routing({},a=True)["eligibleWorkers"],["muse-02"])
        self.assertEqual(self.routing({},a=True,b=True)["eligibleWorkers"],[])

    def test_poll_and_claim_share_gate(self):
        request=Request({"type":"http","headers":[]})
        request.state.muse_worker_id="muse-02"
        for mode, ready, own, allowed, review in (
            ("worker_driven",True,cooldown(),True,False),
            ("primary_standby",True,cooldown(),False,False),
            ("worker_driven",False,cooldown(),False,False),
            ("worker_driven",True,cooldown(True,"provider_rate_limit"),False,False),
            ("worker_driven",True,cooldown(True,"video_daily_budget_exhausted"),True,True)):
            with self.subTest(mode=mode,ready=ready,own=own), \
                 patch.object(m,"_muse_dual_enabled",return_value=True), \
                 patch.object(m,"worker_execution_readiness",return_value={"ready":ready}), \
                 patch.object(m,"cooldown_status",return_value=own), \
                 patch.object(m,"failover_status",return_value={"dispatchMode":mode,"preferredWorker":"muse-01"}):
                result=m._muse_poll_gate(request)
                self.assertEqual(result is None,allowed)
                if allowed:
                    self.assertEqual(request.state.muse_review_only,review)
                    m._assert_muse_executor_ready(request,review_only=review)
                else:
                    with self.assertRaises(HTTPException):
                        m._assert_muse_executor_ready(request,review_only=review)

    def test_contract_uses_pinned_story_and_never_grants_permission(self):
        x=execution_policy.worker_driven_contract(True)
        self.assertEqual(x["version"],"CAM_MUSE_VIDEO_WORKER_DRIVEN_V1")
        self.assertTrue(x["preservePinnedStoryAndNativeUpload"])
        self.assertFalse(x["additionalServerQaGate"])
        self.assertFalse(x["workerAdoptionVerified"])
        self.assertNotIn("claimAllowed",x)

    def test_telegram_does_not_claim_missing_worker_heartbeat_confirmed(self):
        a=telegram_text.short("muse-01:heartbeat",{"message":"muse-01 calls CAM but independent V2 heartbeat is unconfirmed."})
        b=telegram_text.short("muse-02:heartbeat",{"message":"muse-02 only reads configuration; no recent operational API signal or V2 heartbeat."})
        self.assertIn("có kết nối CAM",a)
        self.assertIn("thiếu heartbeat riêng",a)
        self.assertIn("chỉ đọc config",b)


class ClaimPoolTests(TestCase):
    # Reuse the proven isolated HTTP fixture without collecting its entire test class here.
    setUp=AtomicClaimTests.setUp
    headers=AtomicClaimTests.headers
    command_claim=AtomicClaimTests.command_claim
    video_claim=AtomicClaimTests.video_claim

    def add_second_listing(self):
        from app.modules.processing.model import ProcessingJobModel as P
        listing="987654321"
        cmd=str(uuid4())
        source_id=str(uuid4())
        with Session(self.engine) as db:
            db.add(J(tenant_id=TENANT,listing_key=listing,picked_at=NOW,
                title="Mountain hiking T shirt",artwork_sha256=SHA,
                artwork_asset_path="/api/v1/etsy-spy/image-agents/designs/"+source_id+"/"+("c"*24)+"/original",
                source_state="ready_for_muse",status="pending",attempts=0,
                output_receipts={"visual_qa":{"verdict":"pass","artwork_sha256":SHA}}))
            db.add(C(tenant_id=TENANT,command_id=cmd,listing_key=listing,
                action="create_video",phase="create_video",request_id="test-atomic-pool-2",
                artwork_sha256=SHA,status="pending",attempts=0,details={}))
            db.add(P(id=source_id,tenant_id=TENANT,job_type="etsy_design_extract",
                entity_type="etsy_listing",entity_id=listing,idempotency_key="source-2",
                status="completed",created_at=NOW,payload_json={
                "source":{"url":"https://i.etsystatic.com/test.jpg"},
                "design_assets":[{"id":"c"*24,"position":"front","variant":1,
                                  "method":"imagegen","artwork_kind":"native_master_v2","output_sha256":SHA}]}))
            db.commit()
        return cmd

    def claim(self,cmd,worker):
        return self.client.post(PREFIX+"/commands/"+cmd+"/claim",headers=self.headers(worker))

    def test_distinct_workers_distinct_listing_same_worker_cannot_double_claim(self):
        cmd=self.add_second_listing()
        with patch.dict("os.environ",{"CAM_MUSE_VIDEO_WORKER_DRIVEN_ENABLED":"true"}):
            first=self.claim(CID,"muse-01")
            self.assertEqual(first.status_code,200,first.text)
            same=self.claim(cmd,"muse-01")
            self.assertEqual(same.status_code,409,same.text)
            self.assertIn("WORKER_ACTIVE_LEASE",same.text)
            competing=self.claim(CID,"muse-02")
            self.assertEqual(competing.status_code,409,competing.text)
            second=self.claim(cmd,"muse-02")
            self.assertEqual(second.status_code,200,second.text)
            with Session(self.engine) as db:
                self.assertEqual(db.get(C,(TENANT,CID)).details["museWorkerOwner"],"muse-01")
                self.assertEqual(db.get(C,(TENANT,cmd)).details["museWorkerOwner"],"muse-02")

    def test_half_open_only_one_live_probe_across_workers(self):
        cmd=self.add_second_listing()
        with patch.dict("os.environ",{"CAM_MUSE_VIDEO_WORKER_DRIVEN_ENABLED":"true"}), \
             patch.object(m,"renderer_circuit",return_value={"open":False,"probeRequired":True}):
            first=self.claim(CID,"muse-01")
            self.assertEqual(first.status_code,200,first.text)
            second=self.claim(cmd,"muse-02")
            self.assertEqual(second.status_code,409,second.text)
            self.assertIn("RENDERER_PROBE_ACTIVE",second.text)
            with Session(self.engine) as db:
                row=db.get(C,(TENANT,cmd))
                self.assertEqual(row.status,"pending")
                self.assertEqual(row.attempts,0)

    def test_existing_job_lease_prevents_second_command(self):
        cmd=self.add_second_listing()
        with patch.dict("os.environ",{"CAM_MUSE_VIDEO_WORKER_DRIVEN_ENABLED":"true"}):
            first=self.claim(CID,"muse-01")
            self.assertEqual(first.status_code,200,first.text)
            body=first.json()["videoJobClaim"]["body"]
            v=self.video_claim(body)
            self.assertEqual(v.status_code,200,v.text)
            # Even if the command lease is no longer live, preserve owned job lease.
            with Session(self.engine) as db:
                row=db.get(C,(TENANT,CID))
                row.lease_expires_at=NOW-timedelta(seconds=1)
                db.commit()
            second=self.claim(cmd,"muse-01")
            self.assertEqual(second.status_code,409,second.text)
            self.assertIn("WORKER_ACTIVE_LEASE",second.text)


class ParallelProgressTests(TestCase):
    def test_second_worker_real_progress_is_not_ignored(self):
        now=NOW
        report={"queueRecovery":{"enabled":True,"status":"RECENT"},
                "rendererCircuit":{"state":"closed"},
                "workers":[{"workerId":w,"status":"API_ACTIVE_HEARTBEAT_UNCONFIRMED",
                    "executionReadiness":{"ready":True}} for w in ("muse-01","muse-02")]}
        samples=[SimpleNamespace(received_at=now-timedelta(seconds=i),
            payload_json={"skipped":False,"failed":False,"readyVideoListings":2,
                          "activeVideoListings":0}) for i in (0,120,240,360)]
        event=SimpleNamespace(received_at=now-timedelta(seconds=20),payload_json={
            "origin":"cam_observed","workerId":"muse-02","httpStatus":200,
            "route":"jobs_videos_vertical","newVideoStorageVerified":True})
        out=progress_watch.evaluate(report,samples,[event],("muse-01","muse-02"),now)
        self.assertEqual(out["lastNewVideoStoredAgeSeconds"],20)
        self.assertEqual(out["state"],"RECENT_OR_UNCONFIRMED_PROGRESS")
        self.assertEqual(out["eligibleWorkers"],["muse-01","muse-02"])
