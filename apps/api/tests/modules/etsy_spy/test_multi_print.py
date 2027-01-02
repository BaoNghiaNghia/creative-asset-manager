import io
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
    for i in range(1,11):
        task=mp.claim(db,w)
        assert task["slot"]==i and not mp.claim(db,w)
        token=task["ticket"]
        with pytest.raises(HTTPException):
            mp.owned(db,Row(id="other",tenant_id=t),k,token)
        buf=io.BytesIO()
        Image.new("RGB",(2000,2000),(i,10,40)).save(buf,"PNG")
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

