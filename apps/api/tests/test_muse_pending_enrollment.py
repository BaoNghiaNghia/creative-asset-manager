"""Exact live-release backport: real HTTP authentication, no production I/O."""
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.core.database import get_db
from app.modules.muse_bridge import router as m, worker_accounts as a


def fp(token):
    return hashlib.sha256(token.encode()).hexdigest()


class PendingEnrollmentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name)/"registration.json"
        self.tokens = {f"muse-0{i}": str(i)*48 for i in range(1,5)}
        self.legacy = "1"*48
        self.row = {"schema":"CAM_MUSE_WORKER_REGISTRATION_V1",
            "activation":{"enabled":True,"protocol":a.PROTOCOL,"policyVersion":a.POLICY_VERSION},
            "workers":{w:{"status":"active" if w in a.WORKER_IDS else "pending_activation",
                          "token_sha256":fp(t)} for w,t in self.tokens.items()}}
        self.write()
        self.env={"CAM_MUSE_WORKER_REGISTRATION_FILE":str(self.file),
                  "CAM_MUSE_DUAL_WORKERS_ENABLED":"false",
                  "CAM_MUSE_BRIDGE_TOKEN":self.legacy,
                  "CAM_MUSE_TENANT_ID":"fixture-tenant"}
        ctx=patch.dict(os.environ,self.env)
        ctx.start(); self.addCleanup(ctx.stop)
        app=FastAPI()
        app.include_router(m.router)
        app.dependency_overrides[get_db]=lambda:None
        self.client=TestClient(app)
        self.addCleanup(self.client.close)

    def write(self):
        self.file.write_text(json.dumps(self.row)); self.file.chmod(0o600)

    def headers(self,worker):
        return {"Authorization":"Bearer "+self.tokens[worker]}

    def test_pending_config_only_and_base_roster(self):
        self.assertEqual(set(a.load_roster(self.env)),set(a.WORKER_IDS))
        for worker in a.WORKER_IDS:
            self.assertEqual(a.authorize_worker(self.headers(worker)["Authorization"],
                environ=self.env,legacy_token=self.legacy).id,worker)
        for worker in a.PENDING_WORKER_IDS:
            h=self.headers(worker)
            self.assertIsNone(a.authorize_worker(h["Authorization"],environ=self.env,legacy_token=self.legacy))
            response=self.client.get("/api/v1/muse-bridge/workers/config",headers=h)
            self.assertEqual(response.status_code,200,response.text)
            d=response.json()
            self.assertEqual(d["workerId"],worker)
            self.assertTrue(d["readOnlyPreflight"])
            self.assertEqual(d["registrationStatus"],"REGISTERED_PENDING_ACTIVATION")
            self.assertEqual(d["executionStatus"],"PENDING_INTEGRATION_VERIFICATION")
            self.assertEqual(d["bridgeVersion"],m.BRIDGE_VERSION)
            self.assertIs(d["accountBindingRegistered"],False)
            for flag in ("claimAllowed","videoClaimAllowed","imageClaimAllowed","reviewClaimAllowed","resumeAllowed"):
                self.assertIs(d[flag],False)
            self.assertEqual(response.headers["Cache-Control"],"private, no-store")
            self.assertEqual(self.client.get("/api/v1/muse-bridge/commands",headers=h).status_code,401)
        self.assertEqual(self.client.get("/api/v1/muse-bridge/workers/config",headers={
            "Authorization":"Bearer "+"x"*48}).status_code,401)

    def test_revocation_does_not_admit_or_change_base(self):
        del self.row["workers"]["muse-03"]; self.write()
        self.assertEqual(self.client.get("/api/v1/muse-bridge/workers/config",
            headers=self.headers("muse-03")).status_code,401)
        self.assertEqual(set(a.load_roster(self.env)),set(a.WORKER_IDS))

    def test_duplicate_and_active_additional_fail_closed(self):
        initial=json.loads(json.dumps(self.row))
        for updates in ({"token_sha256":fp(self.tokens["muse-01"])},{"status":"active"},
                        {"token_sha256":"not-a-hash"},{"rendererVerified":True}):
            self.row=json.loads(json.dumps(initial))
            self.row["workers"]["muse-03"].update(updates); self.write()
            with self.assertRaises(a.WorkerAccountConfigError): a.load_roster(self.env)
        self.row=initial; self.row["workers"]["muse-05"]=self.row["workers"].pop("muse-03")
        self.write()
        with self.assertRaises(a.WorkerAccountConfigError): a.load_roster(self.env)

    def test_env_roster_remains_exact_two(self):
        env={**self.env,"CAM_MUSE_DUAL_WORKERS_ENABLED":"true",
             "CAM_MUSE_WORKER_TOKEN_HASHES_JSON":json.dumps({w:fp(self.tokens[w]) for w in a.WORKER_IDS})}
        self.assertIsNone(a.authorize_pending_gateway_worker(self.headers("muse-03")["Authorization"],
            environ=env,legacy_token=self.legacy))
        self.assertEqual(set(a.load_roster(env)),set(a.WORKER_IDS))
