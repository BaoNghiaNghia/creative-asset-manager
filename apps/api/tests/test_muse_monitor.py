import unittest
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
from unittest.mock import patch
from fastapi import FastAPI, Response
from fastapi.testclient import TestClient
from app.core.database import get_db
from app.modules.etsy_spy import router as spy
from app.modules.muse_bridge import monitor, router as muse

NOW=datetime(2026,11,24,16,13,tzinfo=timezone.utc)
def make_report():
    return {"workers":[{"workerId":"muse-01","status":"API_ACTIVE_HEARTBEAT_UNCONFIRMED",
                         "executionReadiness":{"ready":True}},
                       {"workerId":"muse-02","status":"NO_RECENT_SIGNAL",
                         "executionReadiness":{"ready":False}}],
            "queueRecovery":{"enabled":True,"status":"RECENT"},
            "commands":{"expiredClaims":1,"missingLeaseExpiry":0},
            "jobs":{"expiredClaims":0,"missingLeaseExpiry":0},
            "rendererCircuit":{"state":"closed"}}
class MonitorTests(unittest.TestCase):
    def test_gateway_summary_not_linked_without_binding(self):
        with patch("app.modules.muse_bridge.worker_accounts.read_registration", return_value=None):
            rows = monitor.gateway_accounts(object(), "tenant-a")
        self.assertEqual(len(rows), 4)
        self.assertTrue(all(x["image"] == x["video"] == "NOT_LINKED" for x in rows))

    def test_gateway_summary_reservation_and_expiry_are_not_login_proof(self):
        from app.modules.muse_bridge import worker_accounts as accounts
        from app.modules.muse_bridge.gateway_submission import RELEASE_RECEIPT
        from app.modules.render_resources.model import RenderResource
        from app.modules.render_resources.service import BoundAccountLease, ACCOUNT_LEASE_KEY
        from app.modules.processing.model import ProcessingJobModel as Image
        from app.modules.etsy_spy.model import EtsySpyPicked
        from app.modules.muse_bridge.model import CamMuseCommand, CamMuseJob
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        from uuid import uuid4
        now=int(NOW.timestamp())
        operation=str(uuid4())
        record = {"workers": {"muse-01": {"status": "active"}},
                  "gatewayAccountBindings": {"tenantId": "tenant-a", "accounts": {
                      "muse-01": {"resourceId": "shared", "imageWorkerId": "muse-image-02",
                                  "videoWorkerId": "muse-01", "providerIdentitySha256": "1"*64,
                                  "verificationReceiptSha256": "2"*64}}}}
        engine = create_engine("sqlite:///:memory:")
        self.addCleanup(engine.dispose)
        for model in (RenderResource,Image,EtsySpyPicked,CamMuseJob,CamMuseCommand):
            model.__table__.create(engine)
        with (patch.dict("os.environ", {"CAM_MUSE_TENANT_ID": "tenant-a"}),
              patch.object(accounts, "read_registration", return_value=record)):
            binding=accounts.gateway_account_bindings({"CAM_MUSE_TENANT_ID":"tenant-a"},"tenant-a")[0]
            pin=BoundAccountLease(binding.account_id,binding.resource_id,1,binding.binding_sha256).to_record()
            record["gatewayClaimActivation"]={"muse-01":{
                "bindingSha256":binding.binding_sha256,
                "drainReceiptSha256":"a"*64,"integrationReceiptSha256":"b"*64}}
            with Session(engine) as db, db.begin():
                db.add(RenderResource(tenant_id="tenant-a", resource_id="shared",
                                      integration_verified=True, shared_with_video=True,
                                      owner_flow="image", owner_worker="muse-image-02",
                                      owner_operation=operation, epoch=1, expires_at=now+60))
                db.add(RenderResource(tenant_id="foreign", resource_id="shared",
                                      integration_verified=True, owner_flow="video",
                                      owner_worker="muse-01", owner_operation="other", epoch=1,
                                      expires_at=now+1000))
                db.add(Image(id=operation,tenant_id="tenant-a",
                    job_type="cam_muse_image_worker_driven",entity_type="cam_muse_image",
                    entity_id="listing",idempotency_key="active",claimed_by="muse-image-02",
                    status="processing",lease_expires_at=NOW+timedelta(seconds=30),
                    payload_json={ACCOUNT_LEASE_KEY:pin,
                        "receipts":{"1":{"storageVerified":True},"2":{"storageVerified":False}},
                        "lastHeartbeatAt":(NOW-timedelta(seconds=10)).isoformat()}))
                release={"lease":pin,"worker":"muse-image-02","releasedAt":now-20}
                for tenant, suffix, receipt in (("tenant-a","good",release),
                    ("foreign","foreign",release),("tenant-a","bad",{**release,
                    "lease":{**pin,"bindingSha256":"0"*64}})):
                    db.add(Image(tenant_id=tenant,job_type="cam_muse_image_worker_driven",
                        entity_type="cam_muse_image",entity_id="listing-"+suffix,
                        idempotency_key="completed-"+suffix,status="completed",
                        completed_at=NOW-timedelta(seconds=20),
                        payload_json={RELEASE_RECEIPT:receipt}))
            with Session(engine) as db:
                rows = monitor.gateway_accounts(db, "tenant-a", now=now,
                    workers=[{"workerId":"muse-01","heartbeatAgeSeconds":8}])
                row=rows[0]
                self.assertEqual((row["image"],row["video"]),("BUSY","WAITING"))
                self.assertEqual(row["providerConnection"],"UNVERIFIED")
                self.assertEqual(row["current"]["jobId"],operation)
                self.assertEqual(row["current"]["saved"],1)
                self.assertEqual(row["current"]["required"],13)
                self.assertEqual(row["runnerHeartbeatAgeSeconds"],8)
                self.assertEqual(row["completedImageJobs24h"],1)
                self.assertEqual(row["completedVideoJobs24h"],0)
                early_expired=monitor.gateway_accounts(db,"tenant-a",now=now+31)[0]
                self.assertEqual(early_expired["image"],"RECONCILE")
                self.assertTrue(early_expired["current"]["leaseExpired"])
                expired = monitor.gateway_accounts(db, "tenant-a", now=now+61)
                self.assertEqual(expired[0]["image"], "RECONCILE")
                self.assertEqual(expired[1]["image"], "NOT_LINKED")
                self.assertNotIn("providerIdentitySha256", str(rows))
                self.assertNotIn(binding.binding_sha256,str(rows))
                self.assertEqual(db.get(RenderResource,("tenant-a","shared")).epoch,1)
            with Session(engine) as db,db.begin():
                db.get(Image,operation).payload_json={ACCOUNT_LEASE_KEY:{**pin,"resourceEpoch":2}}
            with Session(engine) as db:
                row=monitor.gateway_accounts(db,"tenant-a",now=now)[0]
                self.assertEqual(row["image"],"RECONCILE")
                self.assertIsNone(row["current"])
            record["gatewayAccountBindings"]["tenantId"] = "foreign"
            with Session(engine) as db:
                self.assertTrue(all(x["image"] == "UNKNOWN" for x in
                                    monitor.gateway_accounts(db, "tenant-a")))

    def test_gateway_idle_account_shows_per_flow_cooldown_not_login(self):
        from app.modules.muse_bridge import worker_accounts as accounts
        from app.modules.render_resources.model import RenderResource
        from app.modules.processing.model import ProcessingJobModel as Image
        from app.modules.etsy_spy.model import EtsySpyPicked
        from app.modules.muse_bridge.model import CamMuseCommand, CamMuseJob
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        from tempfile import TemporaryDirectory
        from pathlib import Path
        now=int(NOW.timestamp())
        record={"workers":{"muse-01":{"status":"active"}},
            "gatewayAccountBindings":{"tenantId":"tenant-a","accounts":{
                "muse-01":{"resourceId":"shared","imageWorkerId":"muse-image-02",
                    "videoWorkerId":"muse-01","providerIdentitySha256":"1"*64,
                    "verificationReceiptSha256":"2"*64}}}}
        engine=create_engine("sqlite:///:memory:")
        self.addCleanup(engine.dispose)
        for model in (RenderResource,Image,EtsySpyPicked,CamMuseJob,CamMuseCommand):
            model.__table__.create(engine)
        with TemporaryDirectory() as td:
            root=Path(td)
            state=root/"muse-worker-state"
            state.mkdir(mode=0o700)
            env={"CAM_MUSE_TENANT_ID":"tenant-a","CAM_MUSE_WORKER_REGISTRATION_FILE":str(root/"reg.json"),
                 "CAM_MUSE_COOLDOWN_STATE_DIR":str(state)}
            with patch.dict("os.environ",env),patch.object(accounts,"read_registration",return_value=record):
                from app.modules.muse_bridge.worker_failover import report_provider_cooldown
                binding=accounts.gateway_account_bindings(env,"tenant-a")[0]
                record["gatewayClaimActivation"]={"muse-01":{"bindingSha256":binding.binding_sha256,
                    "drainReceiptSha256":"a"*64,"integrationReceiptSha256":"b"*64}}
                with Session(engine) as db,db.begin():
                    db.add(RenderResource(tenant_id="tenant-a",resource_id="shared",
                                          integration_verified=True,shared_with_video=True))
                report_provider_cooldown(env,"muse-01",provider_status=429,retry_after_seconds=600,
                                         reason="video_daily_budget_exhausted",now=NOW)
                with Session(engine) as db:
                    row=monitor.gateway_accounts(db,"tenant-a",now=now)[0]
                    self.assertEqual((row["image"],row["video"]),("FENCED","COOLDOWN"))
                    self.assertEqual(row["providerConnection"],"UNVERIFIED")
                report_provider_cooldown(env,"muse-01",provider_status=429,retry_after_seconds=120,
                                         now=NOW)
                with Session(engine) as db:
                    row=monitor.gateway_accounts(db,"tenant-a",now=now)[0]
                    self.assertEqual((row["image"],row["video"]),("COOLDOWN","COOLDOWN"))
                    self.assertEqual(db.get(RenderResource,("tenant-a","shared")).epoch,0)

    def test_gateway_video_progress_matches_exact_command_and_storage_scope(self):
        from app.modules.muse_bridge import worker_accounts as accounts
        from app.modules.render_resources.model import RenderResource
        from app.modules.render_resources.service import BoundAccountLease, ACCOUNT_LEASE_KEY
        from app.modules.processing.model import ProcessingJobModel as Image
        from app.modules.etsy_spy.model import EtsySpyPicked
        from app.modules.muse_bridge.model import CamMuseCommand as Command, CamMuseJob as Video
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        from uuid import uuid4
        now=int(NOW.timestamp())
        command_id=str(uuid4())
        listing="123456789"
        artwork="c"*64
        expiry=NOW+timedelta(seconds=60)
        record={"workers":{"muse-03":{"status":"active"}},
            "gatewayAccountBindings":{"tenantId":"tenant-a","accounts":{
                "muse-03":{"resourceId":"shared","imageWorkerId":None,
                    "videoWorkerId":"muse-03","providerIdentitySha256":"1"*64,
                    "verificationReceiptSha256":"2"*64}}}}
        engine=create_engine("sqlite:///:memory:")
        self.addCleanup(engine.dispose)
        for model in (RenderResource,Image,EtsySpyPicked,Video,Command):
            model.__table__.create(engine)
        with patch.dict("os.environ",{"CAM_MUSE_TENANT_ID":"tenant-a"}),patch.object(
                accounts,"read_registration",return_value=record):
            binding=accounts.gateway_account_bindings({"CAM_MUSE_TENANT_ID":"tenant-a"},"tenant-a")[0]
            pin=BoundAccountLease("muse-03","shared",1,binding.binding_sha256).to_record()
            record["gatewayClaimActivation"]={"muse-03":{"bindingSha256":binding.binding_sha256,
                "drainReceiptSha256":"a"*64,"integrationReceiptSha256":"b"*64}}
            data={"museWorkerOwner":"muse-03",ACCOUNT_LEASE_KEY:pin}
            receipts={**data,"videoWorkScope":{"commandId":command_id,"commandClaimAttempt":1,
                "requiredVideoAspectRatios":["9:16","16:9"]},
                "drive_uploads":{"9:16":{"storageVerified":True,"storage_provider":"google_drive_managed",
                    "relativeFolder":f"listing_{listing}/design_{artwork[:16]}_front/video_ugc",
                    "drive_file_id":"fixture-id","drive_folder_id":"fixture-folder","sha256":"d"*64},
                    "16:9":{"storageVerified":False}}}
            with Session(engine) as db,db.begin():
                db.add(EtsySpyPicked(tenant_id="tenant-a",listing_key=listing))
                db.add(RenderResource(tenant_id="tenant-a",resource_id="shared",
                    integration_verified=True,shared_with_video=True,owner_flow="video",
                    owner_worker="muse-03",owner_operation=command_id,epoch=1,expires_at=now+120))
                db.flush()
                db.add(Video(tenant_id="tenant-a",listing_key=listing,picked_at=NOW,
                    title="fixture",artwork_sha256=artwork,source_state="ready_for_muse",
                    status="claimed",attempts=1,lease_expires_at=expiry,output_receipts=receipts))
                db.flush()
                db.add(Command(tenant_id="tenant-a",command_id=command_id,listing_key=listing,
                    action="create_video",phase="create_video",request_id="fixture",
                    status="claimed",attempts=1,lease_expires_at=expiry,artwork_sha256=artwork,
                    details={**data,"lastHeartbeatAt":NOW.isoformat(),"progressNote":"not for display"}))
            with Session(engine) as db:
                row=monitor.gateway_accounts(db,"tenant-a",now=now)[2]
                self.assertEqual((row["image"],row["video"]),("DISABLED","BUSY"))
                self.assertIsNone(row["imageWorkerId"])
                self.assertEqual((row["current"]["saved"],row["current"]["required"]),(1,2))
                self.assertEqual(row["current"]["jobId"],command_id)
                self.assertNotIn("not for display",str(row))
                self.assertNotIn("fixture-id",str(row))
                self.assertEqual(monitor.gateway_accounts(db,"tenant-a",now=now+61)[2]["video"],
                                 "RECONCILE")
            with Session(engine) as db,db.begin():
                video=db.get(Video,("tenant-a",listing))
                video.output_receipts={**receipts,"videoWorkScope":{
                    **receipts["videoWorkScope"],"commandClaimAttempt":2}}
            with Session(engine) as db:
                row=monitor.gateway_accounts(db,"tenant-a",now=now)[2]
                self.assertEqual(row["video"],"RECONCILE")
                self.assertIsNone(row["current"])

    def test_registration_summary_distinguishes_pending_from_missing_binding(self):
        import hashlib
        from app.modules.muse_bridge import worker_accounts as wa
        from app.modules.image_orchestrator import worker_driven as wd
        hashes={f"muse-{n:02}":hashlib.sha256(f"video-fixture-{n}".encode()).hexdigest() for n in range(1,5)}
        record={"activation":{"enabled":True,"protocol":wa.PROTOCOL,"policyVersion":wa.POLICY_VERSION},
                "workers":{wid:{"status":"active" if wid in wa.WORKER_IDS else "pending_activation",
                                "token_sha256":fp} for wid,fp in hashes.items()}}
        image_hashes={f"muse-image-{n:02}":hashlib.sha256(f"image-fixture-{n}".encode()).hexdigest() for n in range(1,5)}
        image={"tenantId":"tenant-a","enabled":True,"workers":image_hashes}
        admitted={**image,"workers":{k:v for k,v in image_hashes.items() if k.endswith(("01","02"))}}
        with patch.dict("os.environ",{"CAM_MUSE_TENANT_ID":"tenant-a","CAM_MUSE_DUAL_WORKERS_ENABLED":"false"}),patch.object(wa,"read_registration",return_value=record),patch.object(wd,"read_roster",side_effect=lambda include_pending=False: image if include_pending else admitted):
            result=monitor.worker_registration_summary("tenant-a")
            for n in range(1,5):
                expected="REGISTERED" if n<=2 else "CONFIG_ONLY"
                self.assertEqual(result["video"][f"muse-{n:02}"],expected)
                self.assertEqual(result["image"][f"muse-image-{n:02}"],"DISABLED" if n==3 else expected)
            self.assertNotIn(hashes["muse-03"],str(result))
            self.assertNotIn(image_hashes["muse-image-03"],str(result))
            self.assertTrue(all(v=="UNKNOWN" for f in monitor.worker_registration_summary("foreign").values() for v in f.values()))
            record["workers"]["muse-03"]["token_sha256"]=hashes["muse-01"]
            invalid=monitor.worker_registration_summary("tenant-a")
            self.assertTrue(all(v=="UNKNOWN" for v in invalid["video"].values()))

    def test_registration_summary_unavailable_is_not_offline(self):
        from app.modules.muse_bridge import worker_accounts as wa
        from app.modules.image_orchestrator import worker_driven as wd
        from fastapi import HTTPException
        with patch.dict("os.environ",{"CAM_MUSE_TENANT_ID":"tenant-a"}),patch.object(wa,"load_roster",side_effect=wa.WorkerAccountConfigError("invalid")),patch.object(wd,"read_roster",side_effect=HTTPException(503,"invalid")):
            result=monitor.worker_registration_summary("tenant-a")
        self.assertTrue(all(v=="UNKNOWN" for family in result.values() for v in family.values()))

    def test_worker_state_is_not_faked(self):
        a=monitor.derive_alerts(make_report(),NOW)
        ids={x["id"] for x in a}
        self.assertIn("muse-01:heartbeat",ids)
        self.assertIn("muse-02:standby",ids)
        self.assertNotIn("muse-02:signal",ids)
        self.assertIn("commands:expired",ids)

    def test_recovery_and_cooldown_distinct(self):
        r=make_report()
        r["queueRecovery"]["status"]="STALE"
        r["rendererCircuit"]["state"]="open"
        r["workers"][0]["cooldown"]={"cooldownActive":True}
        a={x["id"]:x["severity"] for x in monitor.derive_alerts(r,NOW)}
        self.assertEqual(a["queue-recovery"],"error")
        self.assertEqual(a["renderer-circuit"],"warning")
        self.assertEqual(a["muse-01:cooldown"],"info")
    def test_old_errors_not_active(self):
        r=make_report()
        r["workers"][0]["lastError"]={"occurredAtUtc":(NOW-timedelta(minutes=20)).isoformat(),"payload":{"errorCode":"COMMAND_FAILED"}}
        self.assertNotIn("muse-01:recent-error",{a["id"] for a in monitor.derive_alerts(r,NOW)})
        r["workers"][0]["lastError"]["occurredAtUtc"]=NOW.isoformat()
        self.assertIn("muse-01:recent-error",{a["id"] for a in monitor.derive_alerts(r,NOW)})

    def test_tenant_and_http_permission_boundary(self):
        app=FastAPI()
        app.include_router(spy.router)
        app.dependency_overrides[get_db]=lambda:object()
        path="/api/v1/etsy-spy/muse-monitor"
        with patch.object(muse,"_configured",return_value=("test-not-a-credential","tenant-a")),patch.object(muse,"muse_automation_diagnostics",return_value=make_report()) as d,patch("app.modules.muse_bridge.alerting.summary",return_value={"telegram":{"status":"not_configured"}}):
            client=TestClient(app)
            # Permission dependency still rejects unauthenticated sessions.
            self.assertIn(client.get(path).status_code,(401,403))
            app.dependency_overrides[spy.READ]=lambda:SimpleNamespace(active_tenant_id="tenant-b")
            self.assertEqual(client.get(path).status_code,404)
            d.assert_not_called()
            app.dependency_overrides[spy.READ]=lambda:SimpleNamespace(active_tenant_id="tenant-a")
            response=client.get(path)
            self.assertEqual(response.status_code,200,response.text)
            self.assertTrue(response.json()["readOnly"])
            self.assertNotIn("test-not-a-credential",response.text)
            self.assertEqual(d.call_args.kwargs["tenant"],"tenant-a")
    def test_manual_worker_switch_is_tenant_scoped_cas_and_not_activation(self):
        from tempfile import TemporaryDirectory
        from app.modules.muse_bridge import worker_failover as control
        app=FastAPI()
        app.include_router(spy.router)
        app.dependency_overrides[get_db]=lambda:object()
        path="/api/v1/etsy-spy/muse-monitor/workers/"
        registrations={"image":{"muse-image-01":"REGISTERED","muse-image-03":"CONFIG_ONLY"},
                       "video":{"muse-01":"REGISTERED","muse-02":"REGISTERED"}}
        client=TestClient(app)
        with TemporaryDirectory() as root, patch.dict("os.environ",{"STATE_DIRECTORY":root}), \
             patch.object(muse,"_configured",return_value=("unused","tenant-a")), \
             patch.object(monitor,"worker_registration_summary",return_value=registrations), \
             patch("app.modules.image_orchestrator.lite_api.lock_tenant"), \
             patch.object(muse,"_serialize_video_command_claim"):
            self.assertIn(client.put(path+"muse-image-01",json={"enabled":False,"expectedRevision":0}).status_code,(401,403))
            app.dependency_overrides[spy.MANAGE]=lambda:SimpleNamespace(active_tenant_id="tenant-b")
            self.assertEqual(client.put(path+"muse-image-01",json={"enabled":False,"expectedRevision":0}).status_code,404)
            app.dependency_overrides[spy.MANAGE]=lambda:SimpleNamespace(active_tenant_id="tenant-a")
            self.assertEqual(client.put(path+"muse-image-03",json={"enabled":True,"expectedRevision":0}).status_code,409)
            self.assertEqual(client.put(path+"muse-image-01",json={"enabled":"false","expectedRevision":0}).status_code,422)
            r=client.put(path+"muse-image-01",json={"enabled":False,"expectedRevision":0})
            self.assertEqual(r.status_code,200,r.text)
            self.assertEqual(r.json()["revision"],1)
            self.assertFalse(r.json()["enabled"]["muse-image-01"])
            self.assertTrue(control.manual_worker_allowed("tenant-a","muse-image-02"))
            self.assertTrue(control.manual_worker_allowed("tenant-b","muse-image-01"))
            self.assertFalse(control.manual_worker_allowed("tenant-a","muse-image-01"))
            self.assertEqual(client.put(path+"muse-02",json={"enabled":False,"expectedRevision":0}).status_code,409)
            r=client.put(path+"muse-02",json={"enabled":False,"expectedRevision":1})
            self.assertEqual(r.status_code,200,r.text)
            req=SimpleNamespace(state=SimpleNamespace(muse_worker_id="muse-02"))
            self.assertEqual(muse._muse_poll_gate(req,"tenant-a")["blockedReason"],"worker_manually_paused")
            r=client.put(path+"muse-image-01",json={"enabled":True,"expectedRevision":2})
            self.assertEqual(r.status_code,200,r.text)
            self.assertTrue(control.manual_worker_allowed("tenant-a","muse-image-01"))
            self.assertFalse(control.manual_worker_allowed("tenant-a","muse-02"))

if __name__=="__main__":unittest.main()
