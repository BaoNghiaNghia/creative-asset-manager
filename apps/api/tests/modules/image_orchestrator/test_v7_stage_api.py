"""Private stage API integration, no provider calls or production credentials."""
import copy
import io
import json
import time
from pathlib import Path
import pytest
from PIL import Image,ImageDraw
from fastapi import FastAPI,HTTPException
from fastapi.testclient import TestClient
from app.modules.image_orchestrator import v7_stage_api as api,v7_stage_store as store,v7_binary_stage as b,policy as p
from app.modules.image_orchestrator.identity import ImageIdentity
from app.core.database import get_db

def png(im):
    stream=io.BytesIO()
    im.save(stream,format="PNG")
    return stream.getvalue()

@pytest.fixture
def prepared(tmp_path,monkeypatch):
    photo=Image.new("RGB",(1600,1600),"black")
    full=photo.copy()
    ImageDraw.Draw(full).rectangle((600,450,900,900),fill="white")
    mask=Image.new("L",photo.size,0)
    ImageDraw.Draw(mask).rectangle((500,300,1000,1000),fill=255)
    crop=[122,100,1522,1500]
    files={"output.png":png(full.crop(tuple(crop))),"blank.png":png(photo),
           "full-composite.png":png(full),"safe-mask.png":png(mask),
           "provider-receipt.json":b'{"run":"fixture"}',
           "geometry.json":b'{"geometry":"fixture"}',
           "composition-receipt.json":b'{"composition":"fixture"}'}
    artifacts={name:{"sha256":b.digest(raw),"bytes":len(raw),
        "contentType":"image/png" if name.endswith(".png") else "application/json"}
        for name,raw in files.items()}
    monkeypatch.setitem(store.OUTPUTS,3,artifacts["output.png"]["sha256"])
    monkeypatch.setitem(store.ARTIFACT_PINS,3,{n:d["sha256"] for n,d in artifacts.items()})
    m={"protocol":b.PROTOCOL,"scope":{"listingId":store.LISTING,"packId":store.PACK,
        "commandId":"private-replay-fixture","v7ClaimId":"claim-fixture","epoch":2,
        "role":3,"attemptId":"replay-fixture","artworkSha256":store.ARTWORK,
        "placementLockSha256":store.LOCK,"creativePlanSha256":store.CREATIVE,
        "bundleSha256":store.BUNDLE,"method":"HYBRID_COMPOSITOR"},
        "candidateReceiptSha256":store.CANDIDATE_PINS[3],
        "outputDimensions":[1400,1400],"blankNativeDimensions":[1600,1600],
        "crop":crop,"artifacts":artifacts}
    root=tmp_path/"private"
    rs=store.ReplayStore(root)
    class Db:
        def expire_all(self): pass
    db=Db()
    authority={"worker":ImageIdentity(store.TENANT,store.WORKER,"muse"),"operator":True,"live":True}
    def worker():return authority["worker"]
    def operator():
        if not authority["operator"]:raise HTTPException(401,"Unauthorized operator")
        return store.TENANT
    def live(*args):
        p.require(authority["live"],"v7_replay_live_pack_changed")
    monkeypatch.setattr(api,"_live",live)
    monkeypatch.setattr(store,"MIN_FREE_BYTES",0)
    app=FastAPI()
    app.include_router(api.router)
    app.dependency_overrides[api.lite_identity]=worker
    app.dependency_overrides[api._operator]=operator
    app.dependency_overrides[get_db]=lambda:db
    app.dependency_overrides[api.get_store]=lambda:rs
    with TestClient(app) as client:
        yield client,rs,m,files,authority

PREFIX="/api/v1/muse-bridge"
GRANT=PREFIX+"/image-runtime/operator/v7-replay-grant"
BEGIN=PREFIX+f"/jobs/{store.LISTING}/v7-stage"
def issue(client,m,rotate=False):
    return client.post(GRANT,json={"manifest":m,"rotate":rotate})

def headers(m,g):
    s=m["scope"]
    keys={"claim":s["v7ClaimId"],"lease":g["v7LeaseId"],"epoch":str(s["epoch"]),
        "role":str(s["role"]),"attempt":s["attemptId"],"artwork":s["artworkSha256"],
        "placement":s["placementLockSha256"],"stage":g["stageId"]}
    return {b.HEADERS[k]:v for k,v in keys.items()}

def send(client,m,g,name,raw):
    d=m["artifacts"][name]
    return client.put(BEGIN+"/"+g["stageId"]+"/"+name,content=raw,
        headers={**headers(m,g),"Content-Type":d["contentType"],b.HEADERS["artifact"]:d["sha256"]})

def test_exact_stage_recovery_and_no_publication(prepared):
    client,rs,m,files,_=prepared
    r=issue(client,m);assert r.status_code==200,r.text
    g=r.json();h=headers(m,g)
    assert not g["rendererAllowed"] and not g["newAttemptsAuthorized"]
    assert client.post(BEGIN,json=m,headers=h).status_code==200
    assert client.post(BEGIN,json=m,headers=h).status_code==200
    for name,raw in files.items():
        r=send(client,m,g,name,raw);assert r.status_code==200,r.text
    status=r.json()
    assert status["allDeclaredBytesVerified"] and not status["qaApproved"]
    assert not status["storageVerified"] and not status["publicationAuthorized"]
    assert not status["missingArtifacts"]
    assert send(client,m,g,"output.png",files["output.png"]).json()==status
    # Crash after final artifact but before proof commit: GET reconciles.
    folder=rs.root/"role-03"
    (folder/"stage-evidence.json").unlink()
    assert client.get(BEGIN+"/"+g["stageId"],headers=h).json()==status
    assert json.loads((folder/"stage-evidence.json").read_text())["cropPixelEqualityVerified"]
    for path in folder.iterdir():
        assert path.stat().st_mode & 0o077==0
        assert g["v7LeaseId"].encode() not in path.read_bytes()
    assert issue(client,m).status_code==409
    new=issue(client,m,rotate=True).json()
    assert new["leaseGeneration"]==2
    assert client.get(BEGIN+"/"+g["stageId"],headers=h).status_code==409
    assert client.get(BEGIN+"/"+new["stageId"],headers=headers(m,new)).json()==status

def test_operator_worker_and_live_fence(prepared):
    client,rs,m,files,a=prepared
    a["operator"]=False
    assert issue(client,m).status_code==401
    a["operator"]=True
    a["live"]=False
    assert issue(client,m).status_code==409
    a["live"]=True
    g=issue(client,m).json()
    h=headers(m,g)
    a["worker"]=ImageIdentity(store.TENANT,"muse-01","muse")
    assert client.post(BEGIN,json=m,headers=h).status_code==403
    a["worker"]=ImageIdentity("foreign",store.WORKER,"muse")
    assert client.post(BEGIN,json=m,headers=h).status_code==403
    a["worker"]=ImageIdentity(store.TENANT,store.WORKER,"muse")
    a["live"]=False
    assert client.post(BEGIN,json=m,headers=h).status_code==409
    assert not (rs.root/"role-03"/"manifest.json").exists()

def test_pins_bad_attempt_and_changed_bytes(prepared):
    client,rs,m,files,_=prepared
    for name in ("output.png","geometry.json"):
        bad=copy.deepcopy(m);bad["artifacts"][name]["sha256"]="0"*64
        assert issue(client,bad).status_code==409
    bad=copy.deepcopy(m);bad["scope"]["bundleSha256"]="0"*64
    assert issue(client,bad).status_code==409
    g=issue(client,m).json();h=headers(m,g)
    assert client.post(BEGIN,json=m,headers={**h,b.HEADERS["attempt"]:"wrong"}).status_code==409
    assert client.post(BEGIN,json=m,headers=h).status_code==200
    assert send(client,m,g,"output.png",files["output.png"]+b"x").status_code==409
    assert not (rs.root/"role-03"/"output.png").exists()
    assert client.put(BEGIN+"/"+g["stageId"]+"/unknown.png",content=b"x",headers=h).status_code==409
    # Different manifest is immutable even if it carries the same image hashes.
    changed=copy.deepcopy(m);changed["scope"]["attemptId"]="new-attempt"
    assert issue(client,changed,rotate=True).status_code==409

def test_expiry_and_no_live_grant_default(prepared,monkeypatch):
    client,rs,m,files,_=prepared
    assert client.post(BEGIN,json=m,headers=headers(m,{"v7LeaseId":"a"*64,"stageId":p.canonical_sha(m)})).status_code==404
    g=issue(client,m).json()
    monkeypatch.setattr(api.time,"time",lambda:g["expiresAtEpoch"])
    assert client.post(BEGIN,json=m,headers=headers(m,g)).status_code==409
    renewed=issue(client,m).json()
    assert renewed["leaseGeneration"]==2
    assert client.post(BEGIN,json=m,headers=headers(m,renewed)).status_code==200

def test_route_contract_only_dedicated(prepared):
    client,rs,m,files,a=prepared
    r=client.get(PREFIX+"/v7/private-replay-contract")
    assert r.status_code==200
    assert r.headers["cache-control"]=="private, no-store"
    d=r.json();sha=d.pop("replayContractSha256")
    assert sha==p.canonical_sha(d)
    assert not d["rendererAllowed"] and not d["fullAutoAllowed"]
    a["worker"]=ImageIdentity(store.TENANT,"muse-01","muse")
    assert client.get(PREFIX+"/v7/private-replay-contract").status_code==403
