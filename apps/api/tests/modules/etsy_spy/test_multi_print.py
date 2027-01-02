import io
import hashlib
from types import SimpleNamespace as Row
from PIL import Image
import pytest
from fastapi import HTTPException
from test_etsy_spy import scenario
from test_picked_fleet import setup
from test_print_review import sample
from test_sms_picked_ten import SHADES
from app.modules.etsy_spy import multi_print as mp, print_review as pr


def test_compatible():
    p,j=sample("left_chest","back","left_sleeve")
    a=pr.inspect("t","l",p,j)
    assert [x["position"] for x in mp.shape(a,["a1","a0","a2"])]==["left_chest","back","left_sleeve"]
    for ids in (["a1","a2"],["a0","a0"],["a0","unknown"]):
        with pytest.raises(HTTPException):
            mp.shape(a,ids)
    a["views"][1]["group"]="wrong"
    with pytest.raises(HTTPException):
        mp.shape(a,["a0","a1"])


def test_lease_review_ten(scenario,monkeypatch,tmp_path):
    post,db,_,job=setup(scenario,monkeypatch,tmp_path)
    assert post("claim")["task"]
    t,k=job.tenant_id,job.entity_id
    plan=db.scalar(mp.pf.rows(t).where(mp.pf.Job.entity_id==k))
    plan.payload_json={**plan.payload_json,"picked_ten_plan":{"shades":list(SHADES)}}
    db.commit()
    p,j=sample("front","back")
    a=pr.inspect("t","l",p,j)
    monkeypatch.setattr(mp,"eligible",lambda *args:a)
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_STORAGE_ROOT",str(tmp_path))
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_MIN_FREE_BYTES","100")
    def op(action,main=""):
        return mp.change(db,t,k,"C1717",mp.RequestDraft(action=action,positions=["a0","a1"],
                         version=a["version"],main=main,batch=mp.row_for(db,t,k,"C1717").payload_json["batch"] if mp.row_for(db,t,k,"C1717") else ""),"manager")
    w=Row(id="worker",tenant_id=t)
    assert op("create")["state"]=="queued"
    with pytest.raises(HTTPException):
        op("create")
    # An abandoned preparation may transfer. Its old ticket is fenced.
    clock=[1_800_000_000]
    monkeypatch.setattr(mp, "time", Row(time=lambda:clock[0]))
    stale=mp.claim(db,w)
    clock[0]+=mp.LEASE+1
    task=mp.claim(db,w)
    assert task["ticket"] != stale["ticket"]
    with pytest.raises(HTTPException):
        mp.progress(db,w,k,stale["ticket"],"start")
    token=task["ticket"]
    mp.progress(db,w,k,token,"start")
    with pytest.raises(HTTPException):
        mp.progress(db,w,k,token,"start")
    clock[0]+=mp.LEASE-1
    mp.progress(db,w,k,token,"heartbeat")
    clock[0]+=10
    assert not mp.claim(db,w)
    clock[0]+=mp.LEASE+1
    assert mp.summary(mp.row_for(db,t,k,"C1717"),a)["state"]=="failed"
    assert not mp.claim(db,w)
    with pytest.raises(HTTPException):
        mp.finish(db,w,k,token,b"late")
    op("retry")
    token=mp.claim(db,w)["ticket"]
    mp.progress(db,w,k,token,"start")
    for verdict in ("hold","fail",""):
        with pytest.raises(HTTPException):
            mp.progress(db,w,k,token,"stage",verdict,"a"*64)
    mp.finish(db,w,k,token,b"",reason="qa_hold")
    assert not mp.claim(db,w) and mp.row_for(db,t,k,"C1717").payload_json["failure"]=="qa_hold"
    op("retry")
    for i in range(1,11):
        task=mp.claim(db,w)
        assert task["slot"]==i and not mp.claim(db,w)
        token=task["ticket"]
        with pytest.raises(HTTPException):
            mp.owned(db,Row(id="other",tenant_id=t),k,token)
        buf=io.BytesIO()
        Image.new("RGB",(2000,2000),(i,10,40)).save(buf,"PNG")
        sha=hashlib.sha256(buf.getvalue()).hexdigest()
        with pytest.raises(HTTPException):
            mp.progress(db,w,k,token,"stage","pass",sha)
        mp.progress(db,w,k,token,"start")
        with pytest.raises(HTTPException):
            mp.finish(db,w,k,token,buf.getvalue())
        mp.progress(db,w,k,token,"stage","pass",sha)
        with pytest.raises(HTTPException):
            mp.finish(db,w,k,token,b"other")
        if i==2:
            # Simulate a power loss after disk persistence but before SQL commit.
            d=mp.row_for(db,t,k,"C1717").payload_json
            path=mp.target(t,d,i)
            path.write_bytes(b"bad")
            clock[0]+=mp.LEASE+1
            with pytest.raises(HTTPException):
                op("retry")
            db.rollback()
            path.write_bytes(buf.getvalue())
            assert op("retry")["slot"]==3
        else:
            mp.finish(db,w,k,token,buf.getvalue())
        with pytest.raises(HTTPException):
            mp.finish(db,w,k,token,buf.getvalue())
        d=mp.row_for(db,t,k,"C1717").payload_json
        assert mp.photo(t,d,i).body==buf.getvalue()
        if i==1:
            assert not mp.claim(db,w)
            with pytest.raises(HTTPException):
                op("continue","bad")
            op("continue",d["outputs"][0])
    assert d["state"]=="complete" and len(d["outputs"])==10 and not mp.claim(db,w)
    assert plan.payload_json["state"]=="reserved"


def test_operator_only_previews_one_verified_pair(monkeypatch):
    from app.operations.picked_multi_print import preview
    p,j=sample("front","back")
    monkeypatch.setattr(pr,"stock_pass",lambda *_:True)
    a=pr.inspect("t","l",p,j)
    a["shade"]="Ivory"
    for v in a["views"]:
        v["group"]="G01"
    monkeypatch.setattr(mp,"eligible",lambda *args:a)
    monkeypatch.setattr(mp,"row_for",lambda *args:None)
    assert len(preview(None,"111111","C1717")[2])==64
    for prop,bad in (("group",None),("verified",False),("variant",3)):
        prev=a["views"][1][prop]
        a["views"][1][prop]=bad
        with pytest.raises(HTTPException):
            preview(None,"111111","C1717")
        a["views"][1][prop]=prev
    monkeypatch.setattr(mp,"row_for",lambda *args:True)
    with pytest.raises(HTTPException):
        preview(None,"111111","C1717")


def test_old_worker_cannot_take_draft(scenario,monkeypatch,tmp_path):
    from test_image_recovery_review import review_setup
    from app.modules.etsy_spy import image_agent as ia
    _,key,head=review_setup(scenario,monkeypatch,tmp_path)
    client,db,_=scenario
    monkeypatch.setattr(ia,"orchestrator_enabled",lambda:True)
    monkeypatch.setattr(mp.pf,"codex_slot",lambda _: "07")
    monkeypatch.setattr(mp,"claim",lambda *_:{"protocol":"2"})
    url=str(client.app.url_path_for("multi_print_worker",agent_id=key,action="claim"))
    assert client.post(url,headers=head).status_code==409
    assert client.post(url,headers={**head,"X-CAM-Draft-Protocol":"2"}).json()=={"task":{"protocol":"2"}}
    assert client.post(url,headers={"X-CAM-Draft-Protocol":"2"}).status_code in (401,403)
