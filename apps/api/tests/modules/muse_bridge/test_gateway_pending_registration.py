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

    def add_bindings(self):
        # Deliberately cross the suffixes: registration, not naming, is authority.
        rows = {}
        for i in range(1, 5):
            account = f"muse-{i:02d}"
            rows[account] = {
                "resourceId": f"provider-resource-{i}",
                "imageWorkerId": f"muse-image-{5-i:02d}",
                "videoWorkerId": account,
                "providerIdentitySha256": str(i) * 64,
                "verificationReceiptSha256": str(i+4) * 64,
            }
        self.record["gatewayAccountBindings"] = {
            "tenantId": self.env["CAM_MUSE_TENANT_ID"], "accounts": rows}
        self.write_record()
        return rows

    def test_four_explicit_bindings_and_flow_identity(self):
        self.assertEqual(accounts.gateway_account_bindings(self.env, "test-tenant"), ())
        self.add_bindings()
        bindings = accounts.gateway_account_bindings(self.env, "test-tenant")
        self.assertEqual(len(bindings), 4)
        self.assertEqual(accounts.gateway_binding_for(
            self.env, "test-tenant", "muse-image-04", "image"), bindings[0])
        self.assertEqual(accounts.gateway_binding_for(
            self.env, "test-tenant", "muse-01", "video"), bindings[0])
        self.assertEqual(len({b.binding_sha256 for b in bindings}), 4)
        # Verified mapping records alone never activate a pending worker.
        self.assertIsNone(accounts.authorize_worker(self.bearer("muse-04"),
            environ=self.env, legacy_token=self.legacy))

    def test_binding_rejects_unknown_or_cross_flow_identity(self):
        self.add_bindings()
        for worker, flow in (("muse-image-05", "image"), ("muse-01", "image"),
                             ("muse-image-01", "video"), ("legacy", "video"),
                             ("muse-01", "other")):
            with self.subTest(worker=worker, flow=flow):
                with self.assertRaises(accounts.WorkerAccountConfigError):
                    accounts.gateway_binding_for(self.env, "test-tenant", worker, flow)
        with self.assertRaises(accounts.WorkerAccountConfigError):
            accounts.gateway_account_bindings(self.env, "different-tenant")

    def test_binding_collisions_and_bad_evidence_rejected(self):
        for field in ("resourceId", "imageWorkerId", "videoWorkerId",
                      "providerIdentitySha256"):
            rows = self.add_bindings()
            rows["muse-02"][field] = rows["muse-01"][field]
            self.write_record()
            with self.subTest(field=field), self.assertRaises(accounts.WorkerAccountConfigError):
                accounts.gateway_account_bindings(self.env, "test-tenant")
        rows = self.add_bindings()
        rows["muse-01"]["verificationReceiptSha256"] = "unverified"
        self.write_record()
        with self.assertRaises(accounts.WorkerAccountConfigError):
            accounts.gateway_account_bindings(self.env, "test-tenant")

    def test_pending_preflight_reports_binding_without_granting_permission(self):
        self.add_bindings()
        with patch.dict(os.environ, self.env):
            result = router.muse_worker_shared_config(
                SimpleNamespace(state=SimpleNamespace()), Response(),
                authorization=self.bearer("muse-03"))
        self.assertTrue(result["accountBindingRegistered"])
        self.assertEqual(result["accountId"], "muse-03")
        self.assertEqual(result["executionStatus"], "PENDING_INTEGRATION_VERIFICATION")
        for field in ("claimAllowed", "videoClaimAllowed",
                      "reviewClaimAllowed", "imageClaimAllowed"):
            self.assertFalse(result[field])
        self.assertNotIn("providerIdentitySha256", result)
        self.assertNotIn("verificationReceiptSha256", result)
        self.assertNotIn("resourceId", result)

    def test_binding_digest_changes_on_provider_reassignment(self):
        rows = self.add_bindings()
        before = accounts.gateway_binding_for(self.env, "test-tenant", "muse-01", "video")
        rows["muse-01"]["providerIdentitySha256"] = "f" * 64
        self.write_record()
        after = accounts.gateway_binding_for(self.env, "test-tenant", "muse-01", "video")
        self.assertNotEqual(before.binding_sha256, after.binding_sha256)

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
