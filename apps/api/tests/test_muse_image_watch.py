from datetime import datetime,timedelta,timezone
from types import SimpleNamespace
from unittest.mock import patch
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.modules.muse_bridge import image_watch as w, alerting as a, monitor
from app.modules.processing.model import ProcessingJobModel as Job
from app.modules.etsy_spy.model import EtsySpyPicked as Picked
from app.modules.image_orchestrator.model import ImageFlowControl
from app.modules.image_orchestrator import worker_driven as wd, candidate_discovery as cd

NOW=datetime(2026,12,1,3,20,tzinfo=timezone.utc)
TENANT="image-monitor-test"


def job(**kw):
    d=dict(id="fixture-job",entity_id="1234567890",job_type=w.WD_TYPE,
           claimed_by="muse-image-01",status="processing",cancellation_requested=False,
           claimed_at=NOW-timedelta(minutes=40),lease_expires_at=NOW+timedelta(minutes=30),
           payload_json={})
    d.update(kw)
    return SimpleNamespace(**d)


def test_extension_heartbeat_does_not_hide_stall():
    j=job(job_type=w.EXTRACTION_JOB_TYPE,updated_at=NOW,
          payload_json={"_cam_agent_external_heartbeat_v1":{"observedAt":NOW.isoformat()}})
    alarm=w.active_job_incident(j,NOW)
    assert alarm["id"].startswith("image-extract:")
    assert alarm["severity"]=="error" and "40 min" in alarm["message"]


def test_worker_progress_and_receipt_fallback():
    j=job(payload_json={"lastProgressAt":NOW.isoformat(),"receipts":{}})
    assert w.active_job_incident(j,NOW)["severity"]=="error"
    j.payload_json["receipts"]={"2":{"storageVerified":True,"savedAt":NOW.isoformat()}}
    assert w.active_job_incident(j,NOW) is None
    j=job(claimed_at=NOW-timedelta(minutes=16),payload_json={
        "lastProgressAt":(NOW-timedelta(minutes=15)).isoformat()})
    assert w.active_job_incident(j,NOW)["severity"]=="warning"
    j.cancellation_requested=True
    assert w.active_job_incident(j,NOW) is None


def test_image_alerts_use_existing_debounce_and_sparse_reminder():
    alarm=w.active_job_incident(job(),NOW)
    alerts=monitor.derive_alerts({"queueRecovery":{"enabled":True},
                                 "imageProgress":{"alerts":[alarm]}},NOW)
    state,opened,_=a.evaluate({},alerts,NOW)
    assert opened==[]
    state,opened,_=a.evaluate(state,alerts,NOW+timedelta(seconds=120))
    assert opened==[alarm["id"]]
    r=a.reserve_delivery(state,NOW,True)
    assert a.finish_delivery(state,r,NOW,True)
    assert a.reserve_delivery(state,NOW+timedelta(hours=3),True) is None
    assert a.reserve_delivery(state,NOW+timedelta(hours=4),True) is not None


def test_idle_empty_queue_is_not_an_image_incident_and_due_source_is_detected():
    eng=create_engine("sqlite+pysqlite:///:memory:")
    for model in (Job,Picked,ImageFlowControl):
        model.__table__.create(eng)
    try:
        with Session(eng) as db,patch.object(wd,"enabled",return_value=True),patch.object(wd,"candidate_keys",return_value=[]):
            db.add(ImageFlowControl(tenant_id=TENANT,running=True));db.commit()
            assert w.collect(db,TENANT,NOW)["alerts"]==[]
            db.add(Picked(tenant_id=TENANT,listing_key="1234567890",
                          picked_at=NOW-timedelta(hours=2)))
            db.add(Job(id="fixture-source",tenant_id=TENANT,job_type=w.EXTRACTION_JOB_TYPE,
                entity_type="etsy_listing",entity_id="1234567890",idempotency_key="source",
                payload_json={},status="pending",next_attempt_at=NOW-timedelta(hours=1)))
            db.commit()
            report=w.collect(db,TENANT,NOW)
            assert report["extractionReady"]==1
            assert [x["id"] for x in report["alerts"]]==["image-extract:queue"]
            # Future deferred retry is not a due source job.
            row=db.get(Job,"fixture-source")
            row.next_attempt_at=NOW+timedelta(hours=1);db.commit()
            assert w.collect(db,TENANT,NOW)["alerts"]==[]
    finally:
        eng.dispose()
