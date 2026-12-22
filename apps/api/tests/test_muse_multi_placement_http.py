"""V2 planning API isolation; no production credentials or render calls."""
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch, AsyncMock
from uuid import uuid4

from fastapi import FastAPI, Request, HTTPException, Response
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.database import get_db
from app.modules.processing.model import ProcessingJobModel as P
from app.modules.muse_bridge import router as m, multi_placement as mp
from app.modules.muse_bridge.model import CamMuseCommand as C, CamMuseJob as J

NOW = datetime(2026,12,4,1,30,tzinfo=timezone.utc)
TENANT = "test-v2-tenant"
OTHER = "test-v2-other"
URL = "https://i.etsystatic.com/test.jpg"
ART = "a"*64
SRC = "b"*64
AID = "c"*24
LID = "4345257487"
PREFIX = mp.PLAN_PATH

class PlanHttpTests(TestCase):
    def setUp(self):
        self.engine=create_engine("sqlite+pysqlite:///:memory:",
            connect_args={"check_same_thread":False}, poolclass=StaticPool)
        self.addCleanup(self.engine.dispose)
        from app.modules.etsy_spy.model import EtsySpyListingIdeaLifecycle
        for model in (P,J,C,EtsySpyListingIdeaLifecycle):
            model.__table__.create(self.engine)
        self.extract_id=str(uuid4())
        self.add_listing(TENANT,LID,self.extract_id,"back")
        self.add_listing(OTHER,LID,str(uuid4()),"left_chest")
        self.add_listing(OTHER,"1111111111",str(uuid4()),"other")
        app=FastAPI()
        app.include_router(m.router)
        def auth(request:Request):
            if request.headers.get("X-Test-Worker") not in ("muse-01","muse-02"):
                raise HTTPException(401)
            request.state.muse_worker_id=request.headers["X-Test-Worker"]
            return TENANT
        def db():
            with Session(self.engine) as session:
                yield session
        app.dependency_overrides[m._muse]=auth
        app.dependency_overrides[get_db]=db
        self.client=TestClient(app,raise_server_exceptions=False)
        self.addCleanup(self.client.close)
        self.headers={"X-Test-Worker":"muse-02"}

    def add_listing(self,tenant,lid,extract_id,pos):
        with Session(self.engine) as db:
            db.add(J(tenant_id=tenant,listing_key=lid,picked_at=NOW,title="Source art",
                artwork_sha256=ART,product_image_url=URL,status="qa_hold",source_state="qa_hold",
                attempts=0,output_receipts={}))
            db.add(P(id=extract_id,tenant_id=tenant,entity_type="etsy_listing",entity_id=lid,
                job_type="etsy_design_extract",idempotency_key=extract_id,status="completed",
                created_at=NOW,payload_json={"source":{"url":URL},"result":{"source_sha256":SRC},
                "design_assets":[{"id":AID,"position":pos,"variant":1,"method":"imagegen",
                "artwork_kind":"native_master_v2","output_sha256":ART,"source_sha256":SRC}]}))
            db.commit()

    def get_plan(self):
        resp=self.client.get(PREFIX,headers=self.headers)
        self.assertEqual(resp.status_code,200,resp.text)
        self.assertEqual(resp.headers["cache-control"],"private, no-store")
        data=resp.json()
        self.assertEqual(data["count"],1)
        self.assertFalse(data["renderAuthorized"])
        return data["items"][0]

    def test_auth_and_tenant_scope_and_read_only(self):
        self.assertEqual(self.client.get(PREFIX).status_code,401)
        p=self.get_plan()
        self.assertEqual(p["binding"]["placement"],"back")
        self.assertEqual(p["binding"]["nativeJobId"],self.extract_id)
        self.assertTrue(p["pilotCandidate"])
        self.assertFalse(p["renderAuthorized"])
        resp=self.client.get(PREFIX+"?listing_id=1111111111",headers=self.headers)
        self.assertEqual(resp.json()["count"],0)
        with Session(self.engine) as db:
            job=db.get(J,(TENANT,LID))
            self.assertEqual(job.status,"qa_hold")
            self.assertEqual(job.output_receipts,{})
            self.assertEqual(job.attempts,0)
            self.assertIsNone(job.lease_hash)
            self.assertEqual(db.scalars(select(C)).all(),[])

    def test_exact_artwork_reader_uses_current_binding(self):
        p=self.get_plan()
        with patch.object(m,"_read_original_artwork",new_callable=AsyncMock) as read:
            read.return_value=Response(b"test",media_type="image/png")
            resp=self.client.get(p["artworkUrl"],headers=self.headers)
            self.assertEqual(resp.status_code,200,resp.text)
            args=read.await_args.args
            self.assertEqual(args[1:5],(TENANT,self.extract_id,AID,ART))
            changed=self.client.get(p["artworkUrl"].replace(p["contractSha256"],"f"*64),
                                    headers=self.headers)
            self.assertEqual(changed.status_code,409)
            self.assertEqual(read.await_count,1)

    def test_new_source_revokes_old_read_plan(self):
        p=self.get_plan()
        with Session(self.engine) as db:
            db.add(P(id=str(uuid4()),tenant_id=TENANT,entity_type="etsy_listing",entity_id=LID,
                job_type="etsy_design_extract",idempotency_key="new-generation",status="pending",
                created_at=NOW+timedelta(seconds=5),payload_json={"retry":{"kind":"thumbnail_override"}}))
            db.commit()
        with patch.object(m,"_read_original_artwork",new_callable=AsyncMock) as read:
            resp=self.client.get(p["artworkUrl"],headers=self.headers)
            self.assertEqual(resp.status_code,409)
            read.assert_not_awaited()

    def test_refusal_and_existing_command_excluded(self):
        for status,attempts,category,expected in [
            ("failed",1,"media_integrity_refused","explicit_hold"),
            ("pending",0,None,"active_or_prior_media")]:
            cid=str(uuid4())
            with Session(self.engine) as db:
                db.add(C(tenant_id=TENANT,command_id=cid,listing_key=LID,
                    action="create_video",phase="create_video",request_id=cid,
                    artwork_sha256=ART,status=status,attempts=attempts,
                    details={"failureCategory":category}))
                db.commit()
            self.assertEqual(self.get_plan()["state"],expected)
            with Session(self.engine) as db:
                db.delete(db.get(C,(TENANT,cid)))
                db.commit()

    def test_adapted_custom_front_uses_existing_claim_eligibility(self):
        from app.modules.muse_bridge import native_placement_review as nr, workflow_contract as wc, queue_recovery as qr
        with Session(self.engine) as db:
            j=db.get(J,(TENANT,LID)); e=db.get(P,self.extract_id)
            from copy import deepcopy
            payload=deepcopy(e.payload_json)
            payload["design_assets"][0]["position"]="unknown"
            e.payload_json=payload
            review={"artwork_sha256":ART,"reviewer":"muse","verdict":"fail",
                "confidence":.98,"checks":{k:True for k in mp.IDENTITY_CHECKS+("placementChecked",)},
                "placement_review":{"policy":nr.POLICY,"jobId":e.id,"assetId":AID,
                    "observedPlacement":"other","placementReviewId":nr.review_id(
                        nr.NativeMatch(e.id,AID,"unknown"),ART,URL)},
                "notes":"The original design is visibly on the lower-right front body, not a sleeve. All source checks match."}
            j.output_receipts={"visual_qa":review}
            db.commit()
        with patch.object(mp,"PILOT_TENANT",TENANT):
            with Session(self.engine) as db:
                j=db.get(J,(TENANT,LID));v=mp.prepare(db,TENANT,j)
                self.assertEqual(v["state"],"fresh_comparative_review_required")
                with patch.object(mp,"CUSTOM_FRONT_PILOTS",{LID:v["contractSha256"]}), \
                        patch.dict("os.environ",{"CAM_MUSE_CONTINUOUS_GEN_ENABLED":"true",
                            "CAM_MUSE_LATEST_ARTWORK_ENABLED":"true"}):
                    self.assertEqual(mp.sweep_custom_front(db,TENANT,[j],NOW,qr),[LID])
                    db.flush()
                    self.assertEqual(wc.artwork_qa(j)["sourceVerdict"],"fail")
                    self.assertEqual(wc.artwork_qa(j)["status"],"advisory")
                    self.assertTrue(wc.artwork_qa(j)["dispatchAuthorized"])
                    self.assertEqual(wc.artwork_qa(j)["placementAdaptation"]["outputPlacement"],"front_center")
                    self.assertEqual(m._stored_native_asset(db,TENANT,LID,ART),(self.extract_id,AID))
                    self.assertEqual(m._eligible_phase(db,TENANT,j,SimpleNamespace(
                        action="create_video",artwork_sha256=ART)),"create_video")
                    self.assertEqual(m._row_view(j)["renderContext"]["printPosition"],"front_center")
                    self.assertEqual(j.output_receipts["visual_qa"],review)
                    self.assertEqual(j.attempts,0)
                    self.assertIsNone(j.lease_hash)
                    # A same-SHA asset moved into a different generation is
                    # not the approved immutable source locator.
                    db.add(P(id=str(uuid4()),tenant_id=TENANT,entity_type="etsy_listing",entity_id=LID,
                        job_type="etsy_design_extract",idempotency_key="new-same-sha",
                        status="completed",created_at=NOW+timedelta(seconds=30),
                        payload_json={"source":{"url":URL},
                            "result":{"source_sha256":SRC},"design_assets":[{"id":AID,
                            "position":"unknown","variant":1,"method":"imagegen",
                            "artwork_kind":"native_master_v2","output_sha256":ART,"source_sha256":SRC}]}))
                    db.flush()
                    self.assertIsNone(m._stored_native_asset(db,TENANT,LID,ART))
                    self.assertIsNone(m._eligible_phase(db,TENANT,j,SimpleNamespace(
                        action="create_video",artwork_sha256=ART)))
