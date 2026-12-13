from datetime import datetime, timezone, timedelta
from types import SimpleNamespace as NS
from uuid import uuid4
import pytest
from app.modules.etsy_spy import extension_observations as o


def sample():
    now = datetime.now(timezone.utc)
    ms = int(now.timestamp()*1000)
    a = NS(id=str(uuid4()), tenant_id='t', active=True, last_inventory_at=None, last_synced_at=None, last_error=None)
    j = NS(id=str(uuid4()), tenant_id='t', status='completed', entity_id='123456',
           job_type=o.JOB_TYPE, entity_type='etsy_listing', cancellation_requested=False,
           claimed_by='etsy-image:'+a.id, payload_json={'result':{'reason':'imagegen_extension_queued',
           'status':'needs_ai','engine':'ai_review','source_sha256':'a'*64}})
    body = dict(protocol='cam-extension-inventory-v1',version='0.11.262',health='busy',pending=1,
                observed_ms=ms,rows=[dict(job_id=j.id,listing_key=j.entity_id,source_sha256='a'*64,
                state='timeout_review',expected=1,captured=0,event_ms=ms-10000)])
    return now,ms,a,j,body


@pytest.mark.parametrize('field,value',[
    ('tenant_id','other'),('claimed_by','other'),('job_type','other'),('entity_type','other'),
    ('entity_id','999999'),('cancellation_requested',True),('status','processing'),('id','other')])
def test_fail_closed(field,value):
    now,ms,a,j,b=sample()
    setattr(j,field,value)
    assert o.bind(j,a,o.decode(b,now).rows[0],ms,now)=='ignored'
    assert o.FIELD not in j.payload_json


def test_non_authoritative_inventory():
    now,ms,a,j,b=sample()
    r=o.decode(b,now).rows[0]
    original=j.payload_json['result'].copy()
    assert o.bind(j,a,r,ms,now)=='stored'
    assert o.bind(j,a,r,ms+5000,now)=='unchanged'
    assert o.bind(j,a,r.model_copy(update={'state':'waiting_result'}),ms-1,now)=='unchanged'
    assert j.payload_json['result']==original
    assert o.projection(j,now)['extension_progress']['state']=='timeout_review'
    j.payload_json['design_assets']=[dict(position='front',variant=1,source_sha256='a'*64,output_sha256='b'*64)]
    assert o.projection(j,now)['extension_progress']['state']=='received'
    j.payload_json['source_review']={'reason':'watermark_protected_source','source_sha256':'a'*64}
    assert o.projection(j,now)['extension_progress']['state']=='watermark_hold'
    j.cancellation_requested=True
    assert o.projection(j,now)=={}


def test_device_and_job_expiry():
    now,ms,a,j,b=sample()
    a.last_synced_at=a.last_inventory_at=now
    a.last_inventory_count=1
    a.extension_version='0.11.262'
    a.last_error=o.FAULT+'stalled'
    assert o.device_view(a,now)['state']=='stalled'
    assert o.device_view(a,now+timedelta(minutes=6))['state']=='monitor_offline'
    r=o.decode(b,now).rows[0]
    assert o.bind(j,a,r.model_copy(update={'state':'waiting_result'}),ms,now)=='stored'
    assert o.projection(j,now+timedelta(minutes=11))['extension_progress']['state']=='observation_stale'


@pytest.mark.parametrize('bad',['sha','token','duplicate','timestamp','fake_done','count','future','oversize'])
def test_invalid(bad):
    now,ms,a,j,b=sample()
    row=b['rows'][0]
    if bad=='sha':row['source_sha256']='x'
    if bad=='token':row['token']='forbidden'
    if bad=='duplicate':b['rows']*=2
    if bad=='timestamp':b['observed_ms']-=360000
    if bad=='fake_done':row['state']='approved'
    if bad=='count':row['captured']=2
    if bad=='future':row['event_ms']=ms+30000
    if bad=='oversize':b['rows']*=41
    with pytest.raises(ValueError):o.decode(b,now)


def test_wrong_source_and_provider():
    now,ms,a,j,b=sample()
    row=o.decode(b,now).rows[0]
    assert o.bind(j,a,row.model_copy(update={'source_sha256':'f'*64}),ms,now)=='ignored'
    j.payload_json['execution_provider']='gemini_web'
    assert o.bind(j,a,row,ms,now)=='ignored'


def test_partial_gemini_remains_partial():
    now,ms,a,j,b=sample()
    j.payload_json["result"]["reason"]="gemini_target_result_timeout"
    j.payload_json["design_assets"]=[dict(position="front",variant=1,source_sha256="a"*64,output_sha256="b"*64)]
    view=o.projection(j,now)["extension_progress"]
    assert view["state"]=="partial_timeout" and view["accepted"]==1
    assert "print_ready" not in view


@pytest.mark.parametrize("device,expected",[
    ("stalled","stalled"), ("offline","offline"), ("paused","paused"),
    ("stale","processing"), ("wrong","processing"), ("old","processing"),
    ("multiple","processing"), ("expired","lease_expired"), ("other","processing")])
def test_live_hold_is_scoped(device, expected):
    now,ms,a,j,b=sample()
    j.status="processing"
    j.payload_json={"execution_provider":"gemini_web"}
    j.claimed_at=now-timedelta(minutes=10)
    j.lease_expires_at=now+timedelta(minutes=1)
    a.last_inventory_at=a.last_synced_at=now
    a.extension_version="0.2.20"
    a.last_error=o.FAULT+(device if device in o.HEALTH else "stalled")
    a.last_inventory_count=1
    if device=="wrong":a.tenant_id="other"
    if device=="old":a.last_synced_at=j.claimed_at-timedelta(seconds=1)
    if device=="stale":a.last_synced_at=now-timedelta(minutes=5)
    if device=="multiple":a.last_inventory_count=2
    if device=="expired":j.lease_expires_at=now
    if device=="other":a.id=str(uuid4())
    v=o.projection(j,now,{j.claimed_by:a})["extension_progress"]
    assert v["state"]==expected
    if device=="stale":assert v["worker_state"]=="monitor_offline"
    if device in {"wrong","old","other"}:assert "worker_state" not in v
    assert j.status=="processing" and o.FIELD not in j.payload_json


def test_no_monitor_query_for_completed_jobs():
    now,ms,a,j,b=sample()
    assert o.processing_monitors(None,j.tenant_id,[j])=={}


def test_one_recovered_position_cannot_close_a_second_timeout():
    now,ms,a,j,b=sample()
    r=o.decode(b,now).rows[0].model_copy(update={"expected":2,"captured":1,"state":"recovered_review"})
    assert o.bind(j,a,r,ms,now)=="stored"
    j.payload_json["design_assets"]=[dict(position="front",variant=1,source_sha256="a"*64,output_sha256="b"*64)]
    view=o.projection(j,now)["extension_progress"]
    assert view["state"]=="partial_timeout" and view["expected"]==2 and view["accepted"]==1
