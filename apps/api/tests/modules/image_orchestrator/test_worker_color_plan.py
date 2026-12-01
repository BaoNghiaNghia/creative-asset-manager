from sqlalchemy import select
from sqlalchemy.orm import Session
from test_worker_driven import env,claim,upload,read,auth,T1,T2,L1,wd,Job
from app.modules.etsy_spy import sms_color_v3 as c

def test_new_opt_in_worker_plan_and_upload_gate(env):
    client,engine,remote,art,_=env
    res=claim(client,colorPlanProtocol=c.PLAN)
    assert res.status_code==200,res.text
    data=res.json();job,lease=data["job"],data["lease"]
    plan=job["smsColorPlan"]
    assert plan["mode"]=="needs_worker_selection"
    assert len(job["availableColors"])==36
    denied=upload(client,job,lease,1)
    assert denied.status_code==422
    assert "image_color_plan_selection_required" in denied.text
    assert remote.await_count==0
    names=[x["name"] for x in plan["allowedColors"]][:9]
    path=wd.PREFIX+"/"+job["jobId"]+"/color-plan"
    req={"epoch":job["epoch"],"lease":lease,"colors":names,"contrastReviewed":True}
    assert client.post(path,json=req,headers=auth(T2)).status_code==404
    locked=client.post(path,json=req,headers=auth())
    assert locked.status_code==200,locked.text
    assert locked.json()["smsColorPlan"]["roleColors"]["1"]==names[0]
    assert client.post(path,json=req,headers=auth()).status_code==200
    assert upload(client,job,lease,1,color=names[1]).status_code==422
    assert upload(client,job,lease,1,color=names[0]).status_code==200
    assert client.post(path,json={**req,"colors":list(reversed(names))},headers=auth()).status_code==409
    assert read(client,job).json()["smsColorPlan"]["roleColors"]["1"]==names[0]

def test_cam_preselects_when_exact_source_has_safe_pool(env):
    client,engine,remote,art,_=env
    names=[x["name"] for x in c.print_palette()][:9]
    ids=[k for n in names for k,v in c.BASE_IDS.items() if v==n]
    with Session(engine) as db,db.begin():
        ex=db.scalar(select(Job).where(Job.entity_id==L1,Job.job_type=="etsy_design_extract"))
        original=ex.payload_json["design_assets"][0]
        ex.payload_json={"design_assets":[{**original,"color_match":{"version":c.ALGORITHM,
            "output_sha256":art,"eligible_colors":ids,"unsafe_colors":[]}}]}
    res=claim(client,colorPlanProtocol=c.PLAN)
    assert res.status_code==200,res.text
    d=res.json();job=d["job"]
    assert job["smsColorPlan"]["mode"]=="cam_locked"
    assert job["garmentColor"]==names[0]
    assert upload(client,job,d["lease"],1,color=names[0]).status_code==200

def test_legacy_runner_unchanged(env):
    client,engine,remote,art,_=env
    d=claim(client).json();job=d["job"]
    assert "smsColorPlan" not in job
    assert len(job["availableColors"])==56
    assert upload(client,job,d["lease"],1,color="Black").status_code==200
