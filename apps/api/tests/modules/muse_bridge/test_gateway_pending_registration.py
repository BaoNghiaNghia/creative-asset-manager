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
                "imageWorkerId": {1:"muse-image-04", 2:"muse-image-01",
                                  3:None, 4:"muse-image-02"}[i],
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

    def test_video_only_scope_is_exact_and_fail_closed(self):
        rows = self.add_bindings()
        self.assertIsNone(accounts.gateway_binding_for(
            self.env, "test-tenant", "muse-03", "video").image_worker_id)
        for worker in (None, "muse-03", "muse-image-03"):
            with self.assertRaises(accounts.WorkerAccountConfigError):
                accounts.gateway_binding_for(self.env, "test-tenant", worker, "image")
            with self.assertRaises(accounts.WorkerAccountConfigError):
                accounts.gateway_claim_binding(self.env, "test-tenant", worker, "image")
        for video, image in (("muse-03", "muse-image-03"), ("muse-04", None),
                             ("muse-04", "muse-image-03"), ("muse-03", 0)):
            rows = self.add_bindings()
            rows[video]["imageWorkerId"] = image
            self.write_record()
            with self.assertRaises(accounts.WorkerAccountConfigError):
                accounts.gateway_account_bindings(self.env, "test-tenant")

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

    def activate_additional(self, worker):
        if "gatewayAccountBindings" not in self.record:
            self.add_bindings()
        binding = accounts.gateway_binding_for(self.env, "test-tenant", worker, "video")
        self.record["workers"][worker].update({
            "status": "active",
            "persistentRunnerVerified": True, "rendererVerified": True,
            "scheduledRendererSelfTestVerified": True,
            "canaryOutputContractVerified": True, "canaryUploadReceiptVerified": True,
        })
        self.record.setdefault("gatewayClaimActivation", {})[binding.account_id] = {
            "bindingSha256": binding.binding_sha256,
            "drainReceiptSha256": "a"*64, "integrationReceiptSha256": "b"*64,
        }
        self.write_record()

    def test_explicit_additional_admission_and_independent_authentication(self):
        self.activate_additional("muse-03")
        self.assertEqual(set(accounts.load_roster(self.env)), {"muse-01","muse-02","muse-03"})
        self.assertTrue(accounts.worker_execution_readiness(self.env,"muse-03")["ready"])
        self.assertFalse(accounts.worker_execution_readiness(self.env,"muse-04")["ready"])
        self.assertIsNone(accounts.authorize_pending_gateway_worker(
            self.bearer("muse-03"), environ=self.env, legacy_token=self.legacy))
        self.activate_additional("muse-04")
        roster = accounts.load_roster(self.env)
        self.assertEqual(set(roster), set(self.tokens))
        for worker in self.tokens:
            identity = accounts.authorize_worker(self.bearer(worker),
                environ=self.env, legacy_token=self.legacy)
            self.assertEqual(identity.id, worker)
            self.assertTrue(accounts.verify_lease_owner(
                {"museWorkerOwner":worker}, worker, enabled=True, active_workers=roster))
            for other in set(roster)-{worker}:
                self.assertFalse(accounts.verify_lease_owner(
                    {"museWorkerOwner":other}, worker, enabled=True, active_workers=roster))
        config = accounts.worker_config(identity, v33_enabled=True, v33_pilots=0,
                                        active_workers=roster)
        self.assertEqual(config["workerCount"],4)
        self.assertEqual(set(config["failoverPreference"]),set(roster))

    def test_shared_config_counts_admitted_workers_not_planned_capacity(self):
        state_dir = self.path.parent / "muse-worker-state"
        state_dir.mkdir(mode=0o700)
        with patch.dict(os.environ, {**self.env, "CAM_MUSE_COOLDOWN_STATE_DIR": str(state_dir)}):
            for expected, admit in ((2, None), (3, "muse-03"), (4, "muse-04")):
                if admit:
                    self.activate_additional(admit)
                roster = accounts.load_roster(self.env)
                for worker in roster:
                    with self.subTest(count=expected, worker=worker):
                        config = router.muse_worker_shared_config(
                            SimpleNamespace(state=SimpleNamespace()), Response(),
                            authorization=self.bearer(worker))
                        self.assertEqual(config["workerCount"], expected)
                        self.assertEqual(config["plannedWorkerCount"],
                                         len(accounts.SUPPORTED_POLICY_WORKER_IDS))
                        self.assertEqual(set(config["failoverPreference"]), set(roster))

    def test_additional_admission_requires_all_runtime_and_binding_evidence(self):
        self.activate_additional("muse-03")
        worker = self.record["workers"]["muse-03"]
        for field in ("persistentRunnerVerified","rendererVerified",
                      "scheduledRendererSelfTestVerified","canaryOutputContractVerified",
                      "canaryUploadReceiptVerified"):
            worker[field] = False
            self.write_record()
            with self.assertRaises(accounts.WorkerAccountConfigError):
                accounts.load_roster(self.env)
            worker[field] = True
        self.record["gatewayClaimActivation"]["muse-03"]["bindingSha256"] = "0"*64
        self.write_record()
        with self.assertRaises(accounts.WorkerAccountConfigError):
            accounts.load_roster(self.env)

    def test_environment_roster_never_implicitly_expands(self):
        self.activate_additional("muse-03")
        env = {**self.env,"CAM_MUSE_DUAL_WORKERS_ENABLED":"true",
               "CAM_MUSE_WORKER_TOKEN_HASHES_JSON":json.dumps({
                   w:fingerprint(self.tokens[w]) for w in accounts.WORKER_IDS})}
        self.assertEqual(set(accounts.load_roster(env)),set(accounts.WORKER_IDS))
        self.assertIsNone(accounts.authorize_worker(self.bearer("muse-03"),
            environ=env, legacy_token=self.legacy))

    def test_additional_claim_never_falls_back_without_activation(self):
        from app.modules.render_resources import service
        self.add_bindings()
        with self.assertRaisesRegex(service.ResourceConflict, "gateway_account_activation_required"):
            service.reserve_claim_account(None,"test-tenant","muse-03","video",
                "command",0,environ=self.env)
        with self.assertRaisesRegex(service.ResourceConflict, "gateway_account_activation_required"):
            service.check_claim_account(None,"test-tenant","muse-04","video",
                "command",None,0,environ=self.env)

    def test_unbound_extra_image_id_is_preflight_only(self):
        from app.modules.render_resources import service
        for record in (None, self.record):
            with patch.object(accounts,"read_registration",return_value=record):
                for worker in ("muse-image-03","muse-image-04"):
                    for fn,args in (
                        (service.claim_block_reason,(None,"test-tenant",worker,"image",0)),
                        (service.reserve_claim_account,(None,"test-tenant",worker,"image","pack",0)),
                        (service.reject_unfenced_claim,("test-tenant",worker,"image")),
                    ):
                        with self.assertRaisesRegex(service.ResourceConflict,"gateway_claim_activation_invalid"):
                            fn(*args,environ=self.env)
                for worker in ("muse-image-01","muse-image-02"):
                    self.assertIsNone(service.claim_block_reason(None,"test-tenant",
                        worker,"image",0,environ=self.env))

    def test_additional_mapped_image_cannot_claim_unpinned_before_activation(self):
        from app.modules.render_resources import service
        self.add_bindings()
        # In this fixture Muse-04 is explicitly paired with muse-image-02.
        # Pending state must not offer a legacy grant through either receiver.
        for worker in ("muse-image-02","muse-04"):
            with self.assertRaisesRegex(service.ResourceConflict,"gateway_claim_activation_invalid"):
                service.reject_unfenced_claim("test-tenant",worker,"image",environ=self.env)
            with self.assertRaisesRegex(service.ResourceConflict,"gateway_claim_activation_invalid"):
                service.reserve_claim_account(None,"test-tenant",worker,"image","pack",0,
                                              environ=self.env)
        # Existing mapped base account (muse-image-04 maps to Muse-01)
        # retains legacy drain behavior until its own explicit activation.
        self.assertIsNone(service.reserve_claim_account(None,"test-tenant",
            "muse-image-04","image","pack",0,environ=self.env))
        self.activate_additional("muse-03")
        with self.assertRaisesRegex(service.ResourceConflict,"gateway_claim_activation_invalid"):
            service.claim_block_reason(None,"test-tenant","muse-image-02","image",0,
                                       environ=self.env)
        self.activate_additional("muse-04")
        bound=accounts.gateway_claim_binding(self.env,"test-tenant","muse-image-02","image")
        self.assertEqual(bound.account_id,"muse-04")
        with self.assertRaisesRegex(service.ResourceConflict,"gateway_legacy_claim_disabled"):
            service.reject_unfenced_claim("test-tenant","muse-image-02","image",environ=self.env)

    def test_four_account_video_routing_and_separate_cooldown(self):
        from app.modules.muse_bridge import worker_failover as routing
        from datetime import datetime, timezone
        self.activate_additional("muse-03")
        self.activate_additional("muse-04")
        self.record["workers"]["muse-02"].update({
            "persistentRunnerVerified":True,"rendererVerified":True})
        self.write_record()
        state = Path(self.tmp.name)/"state"
        state.mkdir()
        env = {**self.env,"STATE_DIRECTORY":str(state)}
        now = datetime(2026,12,8,tzinfo=timezone.utc)
        before = routing.failover_status(env, now=now)
        self.assertEqual(set(before["eligibleWorkers"]),set(self.tokens))
        routing.report_provider_cooldown(env,"muse-03",provider_status=429,
            retry_after_seconds=600, now=now)
        after = routing.failover_status(env, now=now)
        self.assertEqual(set(after["eligibleWorkers"]),{"muse-01","muse-02","muse-04"})
        self.assertTrue(routing.cooldown_status(env,"muse-03",now=now)["cooldownActive"])
        self.assertFalse(routing.cooldown_status(env,"muse-04",now=now)["cooldownActive"])
        self.assertFalse(routing.routing_allows_worker(after,"muse-05"))
        for w in ("muse-01","muse-02"):
            routing.report_provider_cooldown(env,w,provider_status=429,
                retry_after_seconds=600,now=now)
        standby = routing.failover_status({**env,"CAM_MUSE_VIDEO_WORKER_DRIVEN_ENABLED":"false"},now=now)
        self.assertEqual(standby["eligibleWorkers"],["muse-04"])
        self.assertTrue(routing.routing_allows_worker(standby,"muse-04"))
        self.assertFalse(routing.routing_allows_worker(standby,"muse-03"))

    def test_existing_two_worker_registry_still_supported(self):
        del self.record["workers"]["muse-03"]
        del self.record["workers"]["muse-04"]
        self.write_record()
        self.assertEqual(set(accounts.load_roster(self.env)), set(accounts.WORKER_IDS))
        self.assertIsNone(accounts.authorize_pending_gateway_worker(
            self.bearer("muse-03"), environ=self.env, legacy_token=self.legacy))


if __name__ == "__main__":
    unittest.main()
