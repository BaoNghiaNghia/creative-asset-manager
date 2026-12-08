"""Cross-family account fencing on the existing disposable CI PostgreSQL matrix.

Explicit integration DSN only. No fallback to DATABASE_URL, production DB,
provider request, credential, renderer, or Google Drive. The independent
CI run, not an import/SQLite run of this file, supplies concurrency evidence.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app.modules.etsy_spy.model import EtsySpyPicked as Picked
from app.modules.processing.model import ProcessingJobModel as Image
from app.modules.muse_bridge import gateway_submission as journal, worker_accounts as accounts
from app.modules.muse_bridge.model import CamMuseCommand as Command, CamMuseJob as Video
from app.modules.render_resources.model import RenderResource as Resource
from app.modules.render_resources import service as res

URL = os.getenv("INTEGRATION_DATABASE_URL")
NOW = 1796700000
EXPIRY = datetime.fromtimestamp(NOW+1800, timezone.utc)
IDS = tuple(f"muse-{n:02d}" for n in range(1,5))


@skipUnless(URL, "explicit disposable PostgreSQL CI DSN required")
class MuseGatewayPostgresTests(TestCase):
    @classmethod
    def setUpClass(cls):
        url=make_url(URL)
        if (url.get_backend_name()!="postgresql" or url.host!="127.0.0.1"
                or url.database!="cam_integration" or url.username!="cam_test"
                or url.query or not isinstance(url.port,int) or not 1024<=url.port<=65535):
            raise RuntimeError("Refusing non-disposable Muse Gateway test database")
        cls.engine=create_engine(url, pool_size=4, max_overflow=0,
            connect_args={"connect_timeout":3,
                          "options":"-c statement_timeout=12000 -c lock_timeout=8000"})
        cls.addClassCleanup(cls.engine.dispose)
        with cls.engine.connect() as db:
            identity=tuple(db.execute(text("SELECT current_database(), current_user")).one())
            if identity!=("cam_integration","cam_test"):
                raise RuntimeError("Unexpected disposable database identity")
        cls.sessions=sessionmaker(cls.engine,expire_on_commit=False)

    def setUp(self):
        self.tenant="pg-muse-"+uuid4().hex
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root=Path(temp.name)
        state=root/"muse-worker-state"
        state.mkdir(mode=0o700)
        self.env={"CAM_MUSE_TENANT_ID":self.tenant,
                  "CAM_MUSE_WORKER_REGISTRATION_FILE":str(root/"registry.json"),
                  "CAM_MUSE_COOLDOWN_STATE_DIR":str(state)}
        self.record={"workers":{a:{"status":"active"} for a in IDS},
            "gatewayAccountBindings":{"tenantId":self.tenant,"accounts":{
                a:{"resourceId":f"shared-{i}","imageWorkerId":f"muse-image-{5-i:02d}",
                   "videoWorkerId":a,"providerIdentitySha256":str(i)*64,
                   "verificationReceiptSha256":str(i+4)*64}
                for i,a in enumerate(IDS,1)}}}
        fixture=patch.object(accounts,"read_registration",return_value=self.record)
        fixture.start()
        self.addCleanup(fixture.stop)
        self.bindings={b.account_id:b for b in accounts.gateway_account_bindings(self.env,self.tenant)}
        self.record["gatewayClaimActivation"]={
            a:{"bindingSha256":b.binding_sha256,"drainReceiptSha256":"a"*64,
               "integrationReceiptSha256":"b"*64} for a,b in self.bindings.items()}
        self.ids={}
        with self.sessions.begin() as db:
            for i,a in enumerate(IDS,1):
                listing=str(123456780+i)
                image_id,command_id=str(uuid4()),str(uuid4())
                self.ids[a]=(image_id,command_id,listing)
                db.add(Resource(tenant_id=self.tenant,resource_id=self.bindings[a].resource_id,
                                integration_verified=True,shared_with_video=True))
                db.add(Picked(tenant_id=self.tenant,listing_key=listing))
                db.add(Image(id=image_id,tenant_id=self.tenant,job_type="cam_muse_image_worker_driven",
                    entity_type="cam_muse_image",entity_id=listing,idempotency_key="image-"+a,
                    status="pending",attempt_count=0,payload_json={
                        "protocol":"CAM_MUSE_IMAGE_WORKER_DRIVEN_V1","epoch":0,"receipts":{}}))
            db.flush()
            for a,(_,_,listing) in self.ids.items():
                db.add(Video(tenant_id=self.tenant,listing_key=listing,picked_at=EXPIRY,
                    title="Synthetic CI fixture",artwork_sha256="a"*64,
                    source_state="ready_for_muse",status="pending",attempts=0,output_receipts={}))
            db.flush()
            for a,(_,command_id,listing) in self.ids.items():
                db.add(Command(tenant_id=self.tenant,command_id=command_id,listing_key=listing,
                    action="create_video",phase="create_video",request_id="command-"+a,
                    artwork_sha256="a"*64,status="pending",attempts=0,details={}))

    def grant(self,a,flow,now=NOW,rollback=False):
        image_id,command_id,listing=self.ids[a]
        binding=self.bindings[a]
        worker=binding.image_worker_id if flow=="image" else binding.video_worker_id
        operation=image_id if flow=="image" else command_id
        with self.sessions.begin() as db:
            # Same business parent -> child -> resource lock order as the
            # existing receivers, but without authenticating real credentials.
            if flow=="image":
                row=db.scalar(select(Image).where(Image.id==image_id,
                    Image.tenant_id==self.tenant).with_for_update())
                previous=row.payload_json.get(res.ACCOUNT_LEASE_KEY)
                related=None
            else:
                row=db.scalar(select(Command).where(Command.tenant_id==self.tenant,
                    Command.command_id==command_id).with_for_update())
                child=db.scalar(select(Video).where(Video.tenant_id==self.tenant,
                    Video.listing_key==listing).with_for_update())
                previous=row.details.get(res.ACCOUNT_LEASE_KEY)
                related=child.output_receipts.get(res.ACCOUNT_LEASE_KEY)
            pin=res.reserve_claim_account(db,self.tenant,worker,flow,operation,now,
                                           environ=self.env,previous=previous,related=related)
            if flow=="image":
                row.status="processing"
                row.claimed_by=worker
                row.attempt_count+=1
                row.lease_expires_at=EXPIRY
                row.payload_json={**row.payload_json,"epoch":row.attempt_count,
                                  res.ACCOUNT_LEASE_KEY:pin}
            else:
                row.status=child.status="claimed"
                row.attempts+=1
                child.attempts+=1
                row.lease_expires_at=child.lease_expires_at=EXPIRY
                row.details={**row.details,"museWorkerOwner":worker,res.ACCOUNT_LEASE_KEY:pin}
                child.output_receipts={**child.output_receipts,"museWorkerOwner":worker,
                    res.ACCOUNT_LEASE_KEY:pin,"videoWorkScope":{
                        "commandId":command_id,"commandClaimAttempt":row.attempts,
                        "requiredVideoAspectRatios":["9:16"]}}
            db.flush()
            if rollback:
                raise RuntimeError("synthetic rollback")
            return pin

    def race(self,*operations):
        barrier=Barrier(len(operations))
        def run(op):
            barrier.wait(timeout=5)
            try:
                return ("ok",op())
            except res.ResourceConflict as exc:
                return ("rejected",str(exc))
        with ThreadPoolExecutor(max_workers=len(operations)) as executor:
            futures=[executor.submit(run,op) for op in operations]
            return [f.result(timeout=20) for f in futures]

    def test_one_physical_account_cross_family_race(self):
        a=IDS[0]
        image_id,command_id,listing=self.ids[a]
        outcome=self.race(lambda:self.grant(a,"image"),lambda:self.grant(a,"video"))
        self.assertEqual(sorted(x[0] for x in outcome),["ok","rejected"])
        self.assertIn(("rejected","resource_busy"),outcome)
        with self.sessions() as db:
            resource=db.get(Resource,(self.tenant,self.bindings[a].resource_id))
            image=db.get(Image,image_id)
            command=db.get(Command,(self.tenant,command_id))
            video=db.get(Video,(self.tenant,listing))
            self.assertEqual(resource.epoch,1)
            self.assertEqual(image.attempt_count+command.attempts,1)
            if resource.owner_flow=="image":
                self.assertEqual(resource.owner_operation,image_id)
                self.assertEqual(image.payload_json[res.ACCOUNT_LEASE_KEY]["resourceEpoch"],1)
                self.assertEqual((command.status,video.status),("pending","pending"))
                other="video"
            else:
                self.assertEqual(resource.owner_operation,command_id)
                self.assertEqual(command.details[res.ACCOUNT_LEASE_KEY],
                                 video.output_receipts[res.ACCOUNT_LEASE_KEY])
                self.assertEqual(image.status,"pending")
                other="image"
        with self.assertRaisesRegex(res.ResourceConflict,"resource_reconciliation_required"):
            self.grant(a,other,NOW+res.TTL+1)

    def test_four_independent_mixed_accounts(self):
        flows=("image","video","video","image")
        outcomes=self.race(*(lambda a=a,f=f:self.grant(a,f) for a,f in zip(IDS,flows)))
        self.assertEqual([x[0] for x in outcomes],["ok"]*4)
        with self.sessions() as db:
            rows=[db.get(Resource,(self.tenant,self.bindings[a].resource_id)) for a in IDS]
            self.assertEqual([r.owner_flow for r in rows],list(flows))
            self.assertEqual([r.epoch for r in rows],[1]*4)

    def test_rollback_does_not_consume_resource_epoch_or_business_attempt(self):
        a=IDS[0]
        with self.assertRaisesRegex(RuntimeError,"synthetic rollback"):
            self.grant(a,"image",rollback=True)
        with self.sessions() as db:
            row=db.get(Resource,(self.tenant,self.bindings[a].resource_id))
            self.assertEqual((row.owner_flow,row.epoch),(None,0))
            image=db.get(Image,self.ids[a][0])
            self.assertEqual((image.status,image.attempt_count),("pending",0))
        self.assertEqual(self.grant(a,"video")["resourceEpoch"],1)

    def test_same_exact_unit_can_commit_only_one_durable_submit_intent(self):
        a=IDS[0]
        self.grant(a,"image")
        work=journal.Work(self.tenant,self.bindings[a].image_worker_id,"image",
                          self.ids[a][0],1,"role-01")
        adapter=SimpleNamespace(account_id=a)
        def begin():
            with self.sessions.begin() as db:
                return journal.begin(db,work,adapter,{"fixture":"immutable request"},
                                     NOW,environ=self.env)
        outcome=self.race(begin,begin)
        self.assertEqual(sorted(x[0] for x in outcome),["ok","rejected"])
        self.assertIn(("rejected","gateway_submission_already_journaled"),outcome)
        with self.sessions() as db:
            item=db.get(Image,work.operation).payload_json[journal.JOURNAL]["1:role-01"]
            self.assertEqual(item["state"],"submitting")
            self.assertNotIn("taskId",item)
            self.assertEqual(db.get(Resource,(self.tenant,self.bindings[a].resource_id)).epoch,1)
