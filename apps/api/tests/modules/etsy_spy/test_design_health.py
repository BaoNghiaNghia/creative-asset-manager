from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from sqlalchemy import select
from test_etsy_spy import scenario
from test_image_fleet_priority import prepare
from app.modules.etsy_spy import design_health as h, simple_v3 as v
from app.modules.processing.model import ProcessingJobModel as Job

def test_streak_pause_and_late_receipt():
    now = datetime.now(timezone.utc)
    rows = [(now-timedelta(minutes=i),h.TIMEOUT,None) for i in range(4)]
    assert not h.summarize(rows[:1],now)["warning"]
    assert h.summarize(rows[:2],now)["warning"]
    assert not h.summarize(rows[:3],now)["resume"]
    assert h.summarize(rows,now)["resume"] == (now+h.GAP).timestamp()
    assert not h.summarize(rows,now+h.GAP)["resume"]
    for reason,asset in [(h.TIMEOUT,"png"),("gemini_provider_refusal",None),
                         ("gemini_inventory_result_timeout",None)]:
        assert h.summarize([(now,reason,asset)]+rows,now)["streak"] == 0

def test_admission_never_changes_owner_or_attempt(scenario,monkeypatch,tmp_path):
    db, listings, enqueue, take = prepare(scenario,monkeypatch,tmp_path,gemini=True)
    monkeypatch.setenv("CAM_ETSY_DESIGN_RETRY_TENANT","boostgame")
    agent=db.scalar(select(h.EtsySpyAgent).where(h.EtsySpyAgent.name.like("%Gemini-Web")))
    own="etsy-image:"+agent.id
    t=datetime.now(timezone.utc)
    row=enqueue(3)
    monkeypatch.setattr(h,"signals",lambda *a:{own:h.summarize([(t,h.TIMEOUT,None)]*4,t)})
    assert take()["pause_reason"]=="design_target_timeout_cooldown"
    db.refresh(row)
    assert row.attempt_count==0 and not row.claimed_by
    monkeypatch.setenv("CAM_DESIGN_HEALTH_ROUTING","0")
    assert take()["task"]["id"]==row.id
    monkeypatch.setenv("CAM_DESIGN_HEALTH_ROUTING","1")
    assert take()["task"]["id"]==row.id
    db.refresh(row)
    assert row.attempt_count==1 and row.claimed_by==own

def test_prefer_peer_only_when_idle_fresh_and_not_retry(monkeypatch):
    import app.modules.etsy_spy.image_agent as ia
    monkeypatch.setenv("CAM_ETSY_DESIGN_RETRY_TENANT","test")
    a=SimpleNamespace(id="one",tenant_id="test")
    b=SimpleNamespace(id="two",tenant_id="test",name=ia.IMAGE_AGENT_NAME_PREFIX+"new-Gemini-Web")
    now=datetime.now(timezone.utc)
    db=SimpleNamespace(scalars=lambda q:[b])
    counts=[h.Counter(),h.Counter()]
    monkeypatch.setattr(h,"workload",lambda *a: counts)
    scores={"etsy-image:one":h.summarize([(now,"x",None)]*10,now),
            "etsy-image:two":h.summarize([(now,"y","a")]*10,now)}
    row=SimpleNamespace(created_at=now,attempt_count=0,payload_json={})
    def choose():return h.decision(db,a,now,row,scores)
    assert choose()=="design_prefer_ready_peer"
    for c in counts:
        c["etsy-image:two"]=1
        assert not choose()
        c.clear()
    row.payload_json={"retry":{"kind":"retry"}}
    assert not choose()
    row.payload_json={}
    row.created_at=now-timedelta(seconds=26)
    assert not choose()
    a.tenant_id="other"
    assert not choose()

def test_dashboard_and_expiry_are_read_only(scenario,monkeypatch,tmp_path):
    db, listings, enqueue, take = prepare(scenario,monkeypatch,tmp_path,gemini=True)
    row=enqueue(3)
    assert take()["task"]["id"]==row.id
    db.refresh(row)
    owner=row.claimed_by
    now=datetime.now(timezone.utc)
    row.lease_expires_at=now-timedelta(hours=1)
    db.flush()
    live,expired=h.workload(db,row.tenant_id,now)
    assert not live[owner] and expired[owner]==1
    data=v.dashboard(db,row.tenant_id)
    assert data["overview"]["expired_extractions"]>=1
    assert "Hết hạn xử lý" in v.html(data)
    db.refresh(row)
    assert row.claimed_by==owner and row.status=="processing" and row.attempt_count==1
