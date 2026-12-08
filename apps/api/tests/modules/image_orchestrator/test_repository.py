"""Isolated persistence tests; SQLite is deliberately NOT a concurrency proof."""
import importlib.util
import unittest
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from sqlalchemy import create_engine, event, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from app.core.database import Base
from app.modules.image_orchestrator import policy as p
from app.modules.image_orchestrator import repository as repo
from app.modules.image_orchestrator.model import ImageBatch, ImageFlowControl, ImagePack, ImageRole
from app.modules.processing.model import ProcessingJobModel as Job
from app.modules.render_resources.model import RenderResource
from app.modules.render_resources import service as res

NOW = 100000
TENANT = "p1-test-tenant"
BATCH = "pilot"
PLAN = "d" * 64
FLAGS = {"test_sqlite": True}
TABLES = [ImageBatch.__table__, ImageFlowControl.__table__, ImagePack.__table__,
          ImageRole.__table__, RenderResource.__table__]


def engine():
    db = create_engine("sqlite:///:memory:")
    @event.listens_for(db, "connect")
    def _fk(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")
    return db


def identity(listing, tenant=TENANT, revision=1):
    return p.PackIdentity(tenant, listing, "a"*64, "C1717", revision, "c"*64, "b"*64)


def grant(pack, allowed, now=NOW, wave=1):
    return p.claim(pack, "muse-01", wave, now, wave2_allowed=allowed,
                   flow_running=True, capability_verified=True, resource_granted=True)


class RepoTests(unittest.TestCase):
    def setUp(self):
        self.db = engine()
        Base.metadata.create_all(self.db, tables=TABLES)
        self.a = identity("123456789")
        self.b = identity("123456790")
        with Session(self.db) as s, s.begin():
            s.add(ImageFlowControl(tenant_id=TENANT))
            s.add(RenderResource(tenant_id=TENANT, resource_id="shared"))
            repo.create_batch(s, p.Batch(BATCH,TENANT,(self.a.pack_id,self.b.pack_id),NOW),
                              [(self.a, PLAN), (self.b, PLAN)], **FLAGS)

    def tearDown(self):
        self.db.dispose()

    def apply(self, i, op, sku="C1717", tenant=TENANT):
        with Session(self.db) as s, s.begin():
            return repo.transition(s, tenant, BATCH, i.pack_id, sku, op, **FLAGS)

    def claim(self, i, now=NOW, wave=1):
        return self.apply(i, lambda pack, allow: grant(pack,allow,now,wave))

    def start(self, i, g, role, now=NOW):
        return self.apply(i, lambda pack, _: p.role_start(
            pack,"muse-01",g.epoch,g.image_token,now,role,f"attempt-{role}",
            flow_running=True,resource_granted=True))

    def finish(self, i, g, role, now=NOW):
        sha = p.digest("image-"+str(role))
        receipt = p.StoredReceipt(sha,1600,1600,"test_drive_id",sha,"pass",True,i.placement_sha)
        return self.apply(i, lambda pack,_: p.verify_role(
            pack,"muse-01",g.epoch,g.image_token,now,role,f"attempt-{role}",receipt))

    def done(self,i,g,now=NOW):
        return self.apply(i, lambda pack,_: p.complete(
            pack,"muse-01",g.epoch,g.command_token,now,"success"))

    def test_fail_closed_flow_and_no_production_sqlite(self):
        with Session(self.db) as s,s.begin():
            self.assertFalse(repo.lock_flow(s,TENANT,**FLAGS).running)
            with self.assertRaisesRegex(p.Conflict,"postgresql_locking_required"):
                repo.lock_flow(s,TENANT)

    def test_pack_identity_and_unique_slot(self):
        with Session(self.db) as s:
            self.assertEqual(len(list(s.scalars(select(ImageRole)))),26)
            row=s.get(ImagePack,(TENANT,self.a.pack_id))
            self.assertEqual(row.plan_sha256,PLAN)
        with self.assertRaises(IntegrityError):
            with Session(self.db) as s,s.begin():
                repo.create_batch(s,p.Batch("duplicate",TENANT,(self.a.pack_id,),NOW),
                                  [(self.a,PLAN)],**FLAGS)
        with Session(self.db) as s:
            self.assertIsNone(s.get(ImageBatch,(TENANT,"duplicate")))

    def test_scope_isolated(self):
        with self.assertRaisesRegex(p.Conflict,"image_batch_not_found"):
            self.apply(self.a,lambda *_: None,tenant="other-tenant")
        with self.assertRaisesRegex(p.Conflict,"pack_scope_mismatch"):
            self.apply(self.a,lambda *_:None,sku="G500")

    def test_durable_lease_and_receipt_immutable(self):
        g=self.claim(self.a)
        self.start(self.a,g,1)
        self.assertEqual(self.finish(self.a,g,1),"verified")
        with Session(self.db) as s:
            row=s.get(ImagePack,(TENANT,self.a.pack_id))
            self.assertEqual(row.lease_state["command_hash"],p.digest(g.command_token))
            self.assertEqual(row.lease_state["image_hash"],p.digest(g.image_token))
            self.assertNotIn(g.command_token,str(row.lease_state))
            self.assertNotIn(g.image_token,str(row.lease_state))
            role=s.get(ImageRole,(TENANT,self.a.pack_id,1))
            self.assertEqual(role.status,"verified")
        def erase(pack,_):
            pack.roles[1]=p.Role()
        with self.assertRaisesRegex(p.Conflict,"immutable_role_receipt"):
            self.apply(self.a,erase)
        self.assertEqual(self.finish(self.a,g,1),"already_verified")

    def test_barrier_release_snapshot_and_late_recovery(self):
        g=self.claim(self.a)
        for n in (1,2,3,4):
            self.start(self.a,g,n)
            self.finish(self.a,g,n)
        self.done(self.a,g)
        with Session(self.db) as s,s.begin():
            self.assertFalse(repo.release_barrier(s,TENANT,BATCH,NOW,**FLAGS)["open"])
        with self.assertRaisesRegex(p.Conflict,"wave_barrier_closed"):
            self.claim(self.a,wave=2)
        late=NOW+p.BARRIER_SECONDS-10
        gb=self.claim(self.b,now=late)
        self.start(self.b,gb,1,late)
        with Session(self.db) as s,s.begin():
            d=repo.release_barrier(s,TENANT,BATCH,late+10,**FLAGS)
            self.assertEqual(d["isolated"],[self.b.pack_id])
            self.assertEqual(d["wave2_eligible"],[self.a.pack_id])
        self.finish(self.b,gb,1,late+11)
        for n in (2,3,4):
            self.start(self.b,gb,n,late+11)
            self.finish(self.b,gb,n,late+11)
        self.done(self.b,gb,late+12)
        with Session(self.db) as s,s.begin():
            self.assertEqual(repo.release_barrier(s,TENANT,BATCH,late+12,**FLAGS),d)
        self.claim(self.a,wave=2,now=late+13)
        with self.assertRaisesRegex(p.Conflict,"wave_barrier_closed"):
            self.claim(self.b,wave=2,now=late+13)

    def test_atomic_rollback(self):
        def abort(pack,allowed):
            grant(pack,allowed)
            raise RuntimeError("test abort")
        with self.assertRaisesRegex(RuntimeError,"test abort"):
            self.apply(self.a,abort)
        with Session(self.db) as s:
            row=s.get(ImagePack,(TENANT,self.a.pack_id))
            self.assertIsNone(row.owner)
            self.assertEqual(row.epoch,0)
        self.assertEqual(self.claim(self.a).epoch,1)

    def test_ack_replay_after_new_claim(self):
        g=self.claim(self.a)
        self.start(self.a,g,1)
        self.finish(self.a,g,1)
        partial=lambda pack,_:p.complete(pack,"muse-01",g.epoch,g.command_token,NOW+1,"partial")
        self.assertFalse(self.apply(self.a,partial)["ackReplayed"])
        g2=self.claim(self.a,now=NOW+2)
        self.assertTrue(self.apply(self.a,partial)["ackReplayed"])
        with Session(self.db) as s:
            self.assertEqual(s.get(ImagePack,(TENANT,self.a.pack_id)).epoch,g2.epoch)
            self.assertEqual(s.get(ImagePack,(TENANT,self.a.pack_id)).lease_state["epoch"],g2.epoch)

    def test_shared_resource_fail_closed_and_no_steal(self):
        def reserve(flow,worker,op,now=NOW):
            with Session(self.db) as s,s.begin():
                return res.reserve(s,TENANT,"shared",flow,worker,op,now,**FLAGS)
        with self.assertRaisesRegex(res.ResourceConflict,"resource_integration_unverified"):
            reserve("image","muse-01","image-1")
        # Simulated integration proof for a test resource only.
        with Session(self.db) as s,s.begin():
            s.get(RenderResource,(TENANT,"shared")).integration_verified=True
        epoch=reserve("video","muse-01","video-1")
        with self.assertRaisesRegex(res.ResourceConflict,"resource_busy"):
            reserve("image","muse-01","image-1")
        with self.assertRaisesRegex(res.ResourceConflict,"resource_reconciliation_required"):
            reserve("image","muse-01","image-1",NOW+3601)
        with self.assertRaisesRegex(res.ResourceConflict,"resource_owner_mismatch"):
            with Session(self.db) as s,s.begin():
                res.release(s,TENANT,"shared","image","muse-01","video-1",epoch,
                            verified_idle=True,**FLAGS)
        with self.assertRaisesRegex(res.ResourceConflict,"resource_reconciliation_required"):
            with Session(self.db) as s,s.begin():
                res.release(s,TENANT,"shared","video","muse-01","video-1",epoch,**FLAGS)
        with Session(self.db) as s,s.begin():
            res.release(s,TENANT,"shared","video","muse-01","video-1",epoch,
                        verified_idle=True,**FLAGS)
        self.assertEqual(reserve("image","muse-01","image-1",NOW+3602),epoch+1)

    def test_resource_renewal_and_tenant_scope(self):
        with Session(self.db) as s,s.begin():
            s.get(RenderResource,(TENANT,"shared")).integration_verified=True
            epoch=res.reserve(s,TENANT,"shared","image","muse-01","image-1",NOW,**FLAGS)
        with Session(self.db) as s,s.begin():
            self.assertEqual(res.renew(s,TENANT,"shared","image","muse-01",
                                       "image-1",epoch,NOW+60,**FLAGS),NOW+3660)
        with self.assertRaisesRegex(res.ResourceConflict,"resource_unknown"):
            with Session(self.db) as s,s.begin():
                res.reserve(s,"foreign","shared","image","muse-01","image-1",NOW,**FLAGS)


class BoundAccountLeaseTests(unittest.TestCase):
    """Reuse the existing ephemeral unit fixture, not a deployment DB."""

    def setUp(self):
        RepoTests.setUp(self)
        from app.modules.muse_bridge import worker_accounts as accounts
        from unittest.mock import patch
        self.record = {
            "workers": {"muse-01": {"status": "active"},
                        "muse-02": {"status": "active"}},
            "gatewayAccountBindings": {"tenantId": TENANT, "accounts": {
                "muse-01": {
                    "resourceId": "shared", "imageWorkerId": "muse-image-02",
                    "videoWorkerId": "muse-01",
                    "providerIdentitySha256": "1"*64,
                    "verificationReceiptSha256": "a"*64},
                "muse-02": {
                    "resourceId": "other", "imageWorkerId": "muse-image-01",
                    "videoWorkerId": "muse-02",
                    "providerIdentitySha256": "2"*64,
                    "verificationReceiptSha256": "b"*64}}}}
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        state = root / "muse-worker-state"
        state.mkdir(mode=0o700)
        self.env = {"CAM_MUSE_TENANT_ID": TENANT,
                    "CAM_MUSE_WORKER_REGISTRATION_FILE": str(root / "registry.json"),
                    "CAM_MUSE_COOLDOWN_STATE_DIR": str(state)}
        Job.__table__.create(self.db)
        self.registry = patch.object(accounts, "read_registration", return_value=self.record)
        self.registry.start()
        self.addCleanup(self.registry.stop)
        with Session(self.db) as db, db.begin():
            db.get(RenderResource, (TENANT, "shared")).integration_verified = True
            db.add(RenderResource(tenant_id=TENANT, resource_id="other",
                                  integration_verified=True, shared_with_video=True))

    def tearDown(self):
        RepoTests.tearDown(self)

    def acquire(self, flow, worker, operation, now=NOW):
        with Session(self.db) as db, db.begin():
            return res.reserve_bound_account(db, TENANT, worker, flow,
                                             operation, now, environ=self.env, **FLAGS)

    def activate(self, worker="muse-01"):
        from app.modules.muse_bridge import worker_accounts as accounts
        binding = next(b for b in accounts.gateway_account_bindings(self.env, TENANT)
                       if b.account_id == worker)
        self.record["gatewayClaimActivation"] = {worker: {
            "bindingSha256": binding.binding_sha256,
            "drainReceiptSha256": "c"*64,
            "integrationReceiptSha256": "d"*64}}

    def test_discovery_capacity_hint_never_changes_owner_or_epoch(self):
        def hint(worker, flow, now=NOW):
            with Session(self.db) as db:
                return res.claim_block_reason(db, TENANT, worker, flow,
                                              now, environ=self.env)
        self.assertIsNone(hint("muse-01", "video"))
        self.activate()
        with Session(self.db) as db, db.begin():
            db.get(RenderResource, (TENANT, "shared")).shared_with_video = False
        self.assertEqual(hint("muse-01", "video"), "resource_integration_unverified")
        with Session(self.db) as db, db.begin():
            db.get(RenderResource, (TENANT, "shared")).shared_with_video = True
        self.assertIsNone(hint("muse-image-02", "image"))
        with Session(self.db) as db, db.begin():
            pin = res.reserve_claim_account(db, TENANT, "muse-01", "video",
                                            "parent", NOW, environ=self.env, **FLAGS)
        self.assertEqual(hint("muse-image-02", "image"), "resource_busy")
        self.assertEqual(hint("muse-01", "video"), "resource_busy")
        self.assertIsNone(hint("muse-02", "video"))
        self.assertEqual(hint("muse-image-02", "image", NOW+3600),
                         "resource_reconciliation_required")
        with Session(self.db) as db:
            row = db.get(RenderResource, (TENANT, "shared"))
            self.assertEqual((row.owner_operation, row.epoch), ("parent", pin["resourceEpoch"]))
        with Session(self.db) as db, db.begin():
            res.release(db, TENANT, "shared", "video", "muse-01", "parent",
                        pin["resourceEpoch"], verified_idle=True, **FLAGS)
        self.assertIsNone(hint("muse-image-02", "image"))

    def test_cross_flow_cooldown_uses_registered_pair_and_preserves_epoch(self):
        from app.modules.muse_bridge.worker_failover import report_provider_cooldown
        self.activate()
        def hint(worker, flow, now=NOW):
            with Session(self.db) as db:
                return res.claim_block_reason(db,TENANT,worker,flow,now,environ=self.env)
        def claim(worker, flow, now=NOW):
            with Session(self.db) as db, db.begin():
                return res.reserve_claim_account(db,TENANT,worker,flow,"op",now,
                                                 environ=self.env,**FLAGS)
        now = datetime.fromtimestamp(NOW,timezone.utc)
        report_provider_cooldown(self.env,"muse-01",provider_status=429,
            retry_after_seconds=120,reason="provider_rate_limit",now=now)
        self.assertEqual(hint("muse-image-02","image"),"gateway_account_cooldown")
        with self.assertRaisesRegex(res.ResourceConflict,"gateway_account_cooldown"):
            claim("muse-image-02","image")
        self.assertEqual(hint("muse-01","video"),"gateway_account_cooldown")
        with self.assertRaisesRegex(res.ResourceConflict,"gateway_account_cooldown"):
            claim("muse-01","video")
        self.assertIsNone(hint("muse-image-01","image")) # unrelated unactivated worker
        self.assertIsNone(hint("muse-image-02","image",NOW+121))
        with Session(self.db) as db:
            self.assertEqual(db.get(RenderResource,(TENANT,"shared")).epoch,0)
        report_provider_cooldown(self.env,"muse-01",provider_status=429,
            retry_after_seconds=300,reason="video_daily_budget_exhausted",now=now)
        self.assertEqual(hint("muse-image-02","image",NOW+60),"gateway_account_cooldown")
        self.assertIsNone(hint("muse-image-02","image",NOW+121))
        with Session(self.db) as db, db.begin():
            for tenant, worker, kind in ((TENANT,"muse-image-02","cam_muse_image_worker_driven"),
                                        (TENANT,"muse-image-01","cam_muse_image_worker_driven"),
                                        ("foreign","muse-image-02","cam_muse_image_worker_driven"),
                                        (TENANT,"muse-image-02","other_job")):
                stamp = datetime.fromtimestamp(NOW+(180 if tenant==TENANT and worker=="muse-image-02" and kind=="cam_muse_image_worker_driven" else 999),timezone.utc).isoformat()
                db.add(Job(tenant_id=tenant,job_type=kind,entity_type="cam_muse_image",
                    entity_id=worker,idempotency_key=worker+kind+tenant,status="failed",
                    payload_json={"poolCooldownUntil":{worker:stamp}}))
        self.assertEqual(hint("muse-01","video"),"gateway_account_cooldown")
        with self.assertRaisesRegex(res.ResourceConflict,"gateway_account_cooldown"):
            claim("muse-01","video")
        self.assertIsNone(hint("muse-01","video",NOW+181))
        self.assertIsNone(hint("muse-02","video"))
        pin=claim("muse-01","video",NOW+181)
        self.assertEqual(pin["resourceEpoch"],1)
        with Session(self.db) as db,db.begin():
            self.assertEqual(res.renew_claim_account(db,TENANT,"muse-01","video","op",
                pin,NOW+182,environ=self.env,**FLAGS),NOW+182+res.TTL)

    def test_missing_protected_cooldown_state_denies_fresh_paired_claims(self):
        self.activate()
        Path(self.env["CAM_MUSE_COOLDOWN_STATE_DIR"]).rmdir()
        with Session(self.db) as db:
            self.assertEqual(res.claim_block_reason(db,TENANT,"muse-image-02","image",
                NOW,environ=self.env),"gateway_account_cooldown_unavailable")
            self.assertEqual(res.claim_block_reason(db,TENANT,"muse-01","video",
                NOW,environ=self.env),"gateway_account_cooldown_unavailable")
        with self.assertRaisesRegex(res.ResourceConflict,"cooldown_unavailable"):
            with Session(self.db) as db,db.begin():
                res.reserve_claim_account(db,TENANT,"muse-image-02","image","op",
                    NOW,environ=self.env,**FLAGS)
        with Session(self.db) as db:
            self.assertEqual(db.get(RenderResource,(TENANT,"shared")).epoch,0)

    def test_receiver_activation_is_explicit_and_scoped(self):
        with Session(self.db) as db, db.begin():
            self.assertIsNone(res.reserve_claim_account(db, TENANT, "muse-01", "video",
                "legacy-command", NOW, environ=self.env, **FLAGS))
        self.activate()
        with Session(self.db) as db, db.begin():
            self.assertIsNone(res.reserve_claim_account(db, TENANT, "muse-02", "video",
                "other-legacy-command", NOW, environ=self.env, **FLAGS))
        with self.assertRaisesRegex(res.ResourceConflict, "gateway_legacy_claim_disabled"):
            res.reject_unfenced_claim(TENANT, "muse-image-02", "image", environ=self.env)
        res.reject_unfenced_claim(TENANT, "muse-image-01", "image", environ=self.env)
        for flow, worker in (("video", "legacy"), ("image", "muse-01")):
            with self.assertRaisesRegex(res.ResourceConflict, "gateway_claim_activation_invalid"):
                res.reject_unfenced_claim(TENANT, worker, flow, environ=self.env)

    def test_receiver_pin_parent_child_renew_and_unresolved_expiry(self):
        self.activate()
        with Session(self.db) as db, db.begin():
            pin = res.reserve_claim_account(db, TENANT, "muse-01", "video",
                "parent-command", NOW, environ=self.env, **FLAGS)
        with Session(self.db) as db, db.begin():
            child = res.check_claim_account(db, TENANT, "muse-01", "video",
                "parent-command", pin, NOW+1, environ=self.env, **FLAGS)
            self.assertEqual(child.to_record(), pin)
            self.assertEqual(res.renew_claim_account(db, TENANT, "muse-01", "video",
                "parent-command", pin, NOW+60, environ=self.env, **FLAGS), NOW+3660)
        for missing, code in ((None, "gateway_account_lease_required"),
                              (pin, "resource_owner_mismatch")):
            with self.assertRaisesRegex(res.ResourceConflict, code):
                with Session(self.db) as db, db.begin():
                    res.check_claim_account(db, TENANT, "muse-01", "video",
                        "different-command", missing, NOW+1, environ=self.env, **FLAGS)
        with self.assertRaisesRegex(res.ResourceConflict, "resource_reconciliation_required"):
            with Session(self.db) as db, db.begin():
                res.reserve_claim_account(db, TENANT, "muse-image-02", "image",
                    "new-pack", NOW+3661, environ=self.env, **FLAGS)
        with self.assertRaisesRegex(res.ResourceConflict, "gateway_account_reconciliation_required"):
            with Session(self.db) as db, db.begin():
                res.reserve_claim_account(db, TENANT, "muse-02", "video",
                    "another-command", NOW+3661, environ=self.env, related=pin, **FLAGS)
        self.record.pop("gatewayClaimActivation")
        with self.assertRaisesRegex(res.ResourceConflict, "gateway_account_binding_changed"):
            with Session(self.db) as db, db.begin():
                res.check_claim_account(db, TENANT, "muse-01", "video",
                    "parent-command", pin, NOW+1, environ=self.env, **FLAGS)
        # Disabling the config alone cannot turn the prior pinned operation
        # into another grant.
        with self.assertRaisesRegex(res.ResourceConflict, "gateway_account_reconciliation_required"):
            with Session(self.db) as db, db.begin():
                res.reserve_claim_account(db, TENANT, "muse-01", "video",
                    "parent-command", NOW+3661, environ=self.env, previous=pin, **FLAGS)

    def test_receiver_bad_activation_and_no_new_grant_on_rollback(self):
        self.activate()
        self.record["gatewayClaimActivation"]["muse-01"]["bindingSha256"] = "0"*64
        with self.assertRaisesRegex(res.ResourceConflict, "gateway_claim_activation_invalid"):
            with Session(self.db) as db, db.begin():
                res.reserve_claim_account(db, TENANT, "muse-01", "video",
                    "parent-command", NOW, environ=self.env, **FLAGS)
        self.activate()
        with self.assertRaisesRegex(RuntimeError, "business response failed"):
            with Session(self.db) as db, db.begin():
                res.reserve_claim_account(db, TENANT, "muse-01", "video",
                    "parent-command", NOW, environ=self.env, **FLAGS)
                raise RuntimeError("business response failed")
        with Session(self.db) as db:
            row = db.get(RenderResource, (TENANT, "shared"))
            self.assertEqual(row.epoch, 0)
            self.assertIsNone(row.owner_flow)

    def test_cross_family_exclusion_and_independent_account(self):
        video = self.acquire("video", "muse-01", "video-command")
        self.assertEqual(video.resource_id, "shared")
        with self.assertRaisesRegex(res.ResourceConflict, "resource_busy"):
            self.acquire("image", "muse-image-02", "image-pack")
        image = self.acquire("image", "muse-image-01", "other-pack")
        self.assertEqual(image.resource_id, "other")
        with self.assertRaisesRegex(res.ResourceConflict, "resource_reconciliation_required"):
            self.acquire("image", "muse-image-02", "image-pack", NOW+3601)
        with Session(self.db) as db, db.begin():
            res.release(db, TENANT, video.resource_id, "video", "muse-01",
                        "video-command", video.epoch, verified_idle=True, **FLAGS)
        next_lease = self.acquire("image", "muse-image-02", "image-pack", NOW+3602)
        self.assertEqual(next_lease.epoch, video.epoch+1)
        # A late completion from the previous epoch cannot clear new work.
        with self.assertRaisesRegex(res.ResourceConflict, "resource_owner_mismatch"):
            with Session(self.db) as db, db.begin():
                res.release(db, TENANT, video.resource_id, "video", "muse-01",
                            "video-command", video.epoch, verified_idle=True, **FLAGS)

    def test_child_claim_keeps_epoch_and_rejects_changed_provider(self):
        video = self.acquire("video", "muse-01", "video-command")
        self.assertEqual(res.BoundAccountLease.from_record(video.to_record()), video)
        for invalid in ({**video.to_record(), "resourceEpoch": True},
                        {**video.to_record(), "bindingSha256": "wrong"},
                        {**video.to_record(), "extra": "unexpected"}):
            with self.assertRaisesRegex(res.ResourceConflict, "gateway_account_lease_invalid"):
                res.BoundAccountLease.from_record(invalid)
        # Recovery reopens the exact serialized pin, never a fresh reservation.
        video = res.BoundAccountLease.from_record(video.to_record())
        with Session(self.db) as db, db.begin():
            row = res.require_bound_account(db, TENANT, "muse-01", "video",
                "video-command", video, NOW+1, environ=self.env, **FLAGS)
            self.assertEqual(row.epoch, video.epoch)
            self.assertEqual(row.owner_operation, "video-command")
        with self.assertRaisesRegex(res.ResourceConflict, "resource_owner_mismatch"):
            with Session(self.db) as db, db.begin():
                res.require_bound_account(db, TENANT, "muse-01", "video",
                    "different-command", video, NOW+1, environ=self.env, **FLAGS)
        self.record["gatewayAccountBindings"]["accounts"]["muse-01"]["providerIdentitySha256"] = "3"*64
        with self.assertRaisesRegex(res.ResourceConflict, "gateway_account_binding_changed"):
            with Session(self.db) as db, db.begin():
                res.require_bound_account(db, TENANT, "muse-01", "video",
                    "video-command", video, NOW+1, environ=self.env, **FLAGS)
        # The original pin still permits trusted reconciliation; no re-binding.
        with Session(self.db) as db, db.begin():
            res.release(db, TENANT, video.resource_id, "video", "muse-01",
                        "video-command", video.epoch, verified_idle=True, **FLAGS)

    def test_same_transaction_rollback_and_unshared_resource_denial(self):
        with self.assertRaisesRegex(RuntimeError, "business claim rejected"):
            with Session(self.db) as db, db.begin():
                res.reserve_bound_account(db, TENANT, "muse-01", "video",
                    "rolled-back", NOW, environ=self.env, **FLAGS)
                raise RuntimeError("business claim rejected")
        with Session(self.db) as db, db.begin():
            row = db.get(RenderResource, (TENANT, "shared"))
            self.assertIsNone(row.owner_flow)
            self.assertEqual(row.epoch, 0)
            row.shared_with_video = False
        with self.assertRaisesRegex(res.ResourceConflict, "resource_not_shared"):
            self.acquire("video", "muse-01", "video-command")

    def test_unverified_resource_and_invalid_binding_fail_closed(self):
        with Session(self.db) as db, db.begin():
            db.get(RenderResource, (TENANT, "shared")).integration_verified = False
        with self.assertRaisesRegex(res.ResourceConflict, "resource_integration_unverified"):
            self.acquire("image", "muse-image-02", "image-pack")
        with self.assertRaisesRegex(res.ResourceConflict, "gateway_account_binding_invalid"):
            self.acquire("image", "muse-01", "wrong-flow")
        with self.assertRaisesRegex(res.ResourceConflict, "gateway_account_binding_invalid"):
            with Session(self.db) as db, db.begin():
                res.reserve_bound_account(db, "foreign", "muse-01", "video",
                    "foreign-command", NOW, environ=self.env, **FLAGS)


class MigrationTests(unittest.TestCase):
    def test_additive_schema_matches_models_and_empty_downgrade(self):
        from alembic.migration import MigrationContext
        from alembic.operations import Operations
        root=Path(__file__).resolve()
        migration=next((x/"database/migrations/versions/0218_cam_image_orchestrator.py"
                        for x in root.parents
                        if (x/"database/migrations/versions/0218_cam_image_orchestrator.py").is_file()),None)
        self.assertIsNotNone(migration)
        spec=importlib.util.spec_from_file_location("p1_migration",migration)
        mod=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        db=engine()
        with db.begin() as connection, Operations.context(MigrationContext.configure(connection)):
            mod.upgrade()
            from app.modules.image_orchestrator.model import ImageCommand, ImageCapabilityState, ImageUploadIntent
            m2spec=importlib.util.spec_from_file_location('p2_migration', migration.with_name('0219_cam_image_commands.py'))
            mod2=importlib.util.module_from_spec(m2spec)
            m2spec.loader.exec_module(mod2)
            mod2.upgrade()
            from app.modules.image_orchestrator.model import ImagePlanApproval,ImageQAApproval
            m3spec=importlib.util.spec_from_file_location('p3_migration',migration.with_name('0220_cam_image_approvals.py'))
            mod3=importlib.util.module_from_spec(m3spec)
            m3spec.loader.exec_module(mod3)
            mod3.upgrade()
            from app.modules.image_orchestrator.qa_submission import ImageQARecordSubmission
            m4spec=importlib.util.spec_from_file_location('p4_migration',migration.with_name('0221_cam_image_qa_record_submissions.py'))
            mod4=importlib.util.module_from_spec(m4spec)
            m4spec.loader.exec_module(mod4)
            mod4.upgrade()
            tables=TABLES+[ImageQARecordSubmission.__table__,ImageCommand.__table__,ImageCapabilityState.__table__,ImageUploadIntent.__table__,ImagePlanApproval.__table__,ImageQAApproval.__table__]
            inspector=inspect(connection)
            self.assertEqual(set(inspector.get_table_names()),{t.name for t in tables})
            for table in tables:
                self.assertEqual({c["name"] for c in inspector.get_columns(table.name)},
                                 {c.name for c in table.columns})
                self.assertEqual(set(inspector.get_pk_constraint(table.name)["constrained_columns"]),
                                 {c.name for c in table.primary_key.columns})
            mod4.downgrade()
            mod3.downgrade()
            connection.execute(ImageCapabilityState.__table__.insert().values(tenant_id=TENANT,worker_id='test',skill_sha256=p.SKILL_SHA256,resource_id='test'))
            with self.assertRaisesRegex(RuntimeError,'Refusing'):
                mod2.downgrade()
            connection.execute(ImageCapabilityState.__table__.delete())
            mod2.downgrade()
            # Non-empty state blocks destructive downgrade.
            connection.execute(ImageFlowControl.__table__.insert().values(tenant_id=TENANT))
            with self.assertRaisesRegex(RuntimeError,"Refusing"):
                mod.downgrade()
            connection.execute(ImageFlowControl.__table__.delete())
            mod.downgrade()
            self.assertEqual(inspect(connection).get_table_names(),[])
        db.dispose()
