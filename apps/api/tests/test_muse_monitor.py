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
        from app.modules.render_resources.model import RenderResource
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        record = {"workers": {"muse-01": {"status": "active"}},
                  "gatewayAccountBindings": {"tenantId": "tenant-a", "accounts": {
                      "muse-01": {"resourceId": "shared", "imageWorkerId": "muse-image-02",
                                  "videoWorkerId": "muse-01", "providerIdentitySha256": "1"*64,
                                  "verificationReceiptSha256": "2"*64}}}}
        engine = create_engine("sqlite:///:memory:")
        self.addCleanup(engine.dispose)
        RenderResource.__table__.create(engine)
        with Session(engine) as db, db.begin():
            db.add(RenderResource(tenant_id="tenant-a", resource_id="shared",
                                  integration_verified=True, shared_with_video=True,
                                  owner_flow="image", owner_worker="muse-image-02",
                                  owner_operation="pack", epoch=1, expires_at=100))
            db.add(RenderResource(tenant_id="foreign", resource_id="shared",
                                  integration_verified=True, owner_flow="video",
                                  owner_worker="muse-01", owner_operation="other", epoch=1,
                                  expires_at=1000))
        with (patch.dict("os.environ", {"CAM_MUSE_TENANT_ID": "tenant-a"}),
              patch.object(accounts, "read_registration", return_value=record)):
            with Session(engine) as db:
                rows = monitor.gateway_accounts(db, "tenant-a", now=99)
                self.assertEqual(rows[0], {"accountId": "muse-01",
                                           "image": "BUSY", "video": "WAITING"})
                expired = monitor.gateway_accounts(db, "tenant-a", now=101)
                self.assertEqual(expired[0]["image"], "RECONCILE")
                self.assertEqual(expired[1]["image"], "NOT_LINKED")
                self.assertNotIn("providerIdentitySha256", str(rows))
            record["gatewayAccountBindings"]["tenantId"] = "foreign"
            with Session(engine) as db:
                self.assertTrue(all(x["image"] == "UNKNOWN" for x in
                                    monitor.gateway_accounts(db, "tenant-a")))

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
if __name__=="__main__":unittest.main()
