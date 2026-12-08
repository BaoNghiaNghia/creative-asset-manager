"""Gateway enrollment does not change the live two-worker claim roster."""
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI, HTTPException, Response
from fastapi.testclient import TestClient
from app.modules.muse_bridge import router
from app.modules.muse_bridge import worker_accounts as accounts


def fingerprint(token):
    return hashlib.sha256(token.encode()).hexdigest()


class GatewayPendingRegistrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "muse-worker-registration-v1.json"
        self.tokens = {f"muse-{i:02}": str(i) * 48 for i in range(1, 5)}
        self.legacy = "0" * 48
        self.record = {
            "schema": "CAM_MUSE_WORKER_REGISTRATION_V1",
            "activation": {"enabled": True, "protocol": accounts.PROTOCOL,
                           "policyVersion": accounts.POLICY_VERSION},
            "workers": {
                worker: {"token_sha256": fingerprint(token),
                         "status": "active" if worker in accounts.WORKER_IDS
                         else "pending_activation"}
                for worker, token in self.tokens.items()
            },
        }
        self.write_record()
        self.env = {
            "CAM_MUSE_DUAL_WORKERS_ENABLED": "false",
            "CAM_MUSE_WORKER_REGISTRATION_FILE": str(self.path),
            "CAM_MUSE_BRIDGE_TOKEN": self.legacy,
            "CAM_MUSE_TENANT_ID": "test-tenant",
        }

    def write_record(self):
        self.path.write_text(json.dumps(self.record), encoding="utf-8")
        self.path.chmod(0o600)

    def bearer(self, worker):
        return "Bearer " + self.tokens[worker]

    def test_pending_workers_do_not_expand_active_authentication(self):
        self.assertEqual(set(accounts.load_roster(self.env)), set(accounts.WORKER_IDS))
        for worker in ("muse-01", "muse-02"):
            identity = accounts.authorize_worker(self.bearer(worker),
                environ=self.env, legacy_token=self.legacy)
            self.assertEqual(identity.id, worker)
        for worker in ("muse-03", "muse-04"):
            self.assertIsNone(accounts.authorize_worker(self.bearer(worker),
                environ=self.env, legacy_token=self.legacy))
            identity = accounts.authorize_pending_gateway_worker(self.bearer(worker),
                environ=self.env, legacy_token=self.legacy)
            self.assertEqual(identity.id, worker)
            self.assertFalse(accounts.verify_lease_owner(
                {"museWorkerOwner": worker}, worker, enabled=True))

    def test_config_only_and_job_authentication_denied(self):
        with patch.dict(os.environ, self.env):
            for worker in ("muse-03", "muse-04"):
                response = Response()
                config = router.muse_worker_shared_config(
                    SimpleNamespace(state=SimpleNamespace()), response,
                    authorization=self.bearer(worker))
                self.assertEqual(config["workerId"], worker)
                self.assertTrue(config["readOnlyPreflight"])
                self.assertEqual(response.headers["Cache-Control"], "private, no-store")
                for field in ("claimAllowed", "videoClaimAllowed",
                              "reviewClaimAllowed", "imageClaimAllowed"):
                    self.assertFalse(config[field])
                self.assertNotIn("sharedVideoPolicy", config)
                with self.assertRaises(HTTPException) as err:
                    router._muse(SimpleNamespace(state=SimpleNamespace()),
                                 authorization=self.bearer(worker))
                self.assertEqual(err.exception.status_code, 401)

    def test_http_boundary_pending_has_no_operational_access(self):
        app = FastAPI()
        app.include_router(router.router)
        with patch.dict(os.environ, self.env), TestClient(app) as client:
            for worker in ("muse-03", "muse-04"):
                headers = {"Authorization": self.bearer(worker)}
                config = client.get("/api/v1/muse-bridge/workers/config", headers=headers)
                self.assertEqual(config.status_code, 200)
                self.assertTrue(config.json()["readOnlyPreflight"])
                self.assertFalse(config.json()["claimAllowed"])
                denied = client.get("/api/v1/muse-bridge/policy-decisions/print-placement",
                                    headers=headers)
                self.assertEqual(denied.status_code, 401)
            unknown = client.get("/api/v1/muse-bridge/workers/config",
                                 headers={"Authorization": "Bearer " + "9"*48})
            self.assertEqual(unknown.status_code, 401)

    def test_unrecognized_token_is_not_pending(self):
        self.assertIsNone(accounts.authorize_pending_gateway_worker(
            "Bearer " + "9"*48, environ=self.env, legacy_token=self.legacy))

    def test_accidental_activation_fails_closed(self):
        self.record["workers"]["muse-03"]["status"] = "active"
        self.write_record()
        with self.assertRaises(accounts.WorkerAccountConfigError):
            accounts.load_roster(self.env)

    def test_duplicate_pending_fingerprint_fails_closed(self):
        for existing in ("muse-01", "muse-04"):
            self.record["workers"]["muse-03"]["token_sha256"] = fingerprint(self.tokens[existing])
            self.write_record()
            with self.assertRaises(accounts.WorkerAccountConfigError):
                accounts.load_roster(self.env)

    def test_legacy_credential_is_not_pending(self):
        self.record["workers"]["muse-03"]["token_sha256"] = fingerprint(self.legacy)
        self.write_record()
        with self.assertRaises(accounts.WorkerAccountConfigError):
            accounts.authorize_pending_gateway_worker(
                "Bearer " + self.legacy, environ=self.env, legacy_token=self.legacy)

    def test_existing_two_worker_registry_still_supported(self):
        del self.record["workers"]["muse-03"]
        del self.record["workers"]["muse-04"]
        self.write_record()
        self.assertEqual(set(accounts.load_roster(self.env)), set(accounts.WORKER_IDS))
        self.assertIsNone(accounts.authorize_pending_gateway_worker(
            self.bearer("muse-03"), environ=self.env, legacy_token=self.legacy))


if __name__ == "__main__":
    unittest.main()
