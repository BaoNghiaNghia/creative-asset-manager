"""V7 result flow integration with isolated database and explicit fixture adapters.

No test fixture may authorize a live claim or attest actual provider origin.
"""
import asyncio, copy, io
from types import SimpleNamespace
import pytest
from PIL import Image,ImageDraw
from sqlalchemy import create_engine,select
from sqlalchemy.orm import Session
from app.core.database import Base
from app.modules.image_orchestrator import policy as p,repository as repo,admission,approvals,print_box
from app.modules.image_orchestrator import v7_output as v,v7_result_flow as flow,v7_binary_stage as b,live_review
from app.modules.image_orchestrator.commands import CommandService,Runtime,Scope,ensure_commands,command_id
from app.modules.image_orchestrator.identity import ImageIdentity
from app.modules.image_orchestrator.model import ImageBatch,ImagePack,ImageRole,ImageFlowControl,ImageCommand,ImageCapabilityState,ImageUploadIntent,ImagePlanApproval,ImageQAApproval
from app.modules.image_orchestrator.storage import SavedOutput
from app.modules.render_resources.model import RenderResource

TENANT="v7-flow-fixture";WORKER="muse-image-01";NOW=100000
ART="a"*64;SOURCE="b"*64

def png(im):
    stream=io.BytesIO();im.save(stream,format="PNG");return stream.getvalue()

@pytest.fixture
def env(monkeypatch):
    eng=create_engine("sqlite:///:memory:")
    models=(ImageBatch,ImagePack,ImageRole,ImageFlowControl,ImageCommand,ImageCapabilityState,
            ImageUploadIntent,ImagePlanApproval,ImageQAApproval,RenderResource)
    Base.metadata.create_all(eng,tables=[m.__table__ for m in models])
    lock={**print_box.FIXED,"artwork_sha256":ART,"placement_side":"front_center",
          "print_width_mm":190.0,"width_source":"explicit_design_width","ink_aspect_ratio":1.25}
    lock["lock_sha256"]=print_box.lock_digest(lock)
    colors=list(admission.PALETTE)[:9]
    plan={"skillSha256":p.SKILL_SHA256,"garmentSku":"C1717","artworkSha256":ART,
        "sourceSha256":SOURCE,"storagePlacement":"front","placementLock":lock,"mockupSize":"M",
        "paletteSha256":admission.PALETTE_SHA,
        "roleColors":{**{f"{n:02d}":colors[0] for n in range(1,5)},
                      **{f"{n:02d}":colors[n-4] for n in range(5,13)}},
        "infographicSwatches":colors[1:9],"infographicSourceRoles":[1,5,6,7],
        "v7Output":{"protocol":v.PROTOCOL,"creativePlanSha256":"1"*64,
            "operatorPolicyReceiptSha256":"2"*64,"runnerBundleSha256":"3"*64,
            "roleMethods":{f"{n:02d}":v.INFOGRAPHIC if n==13 else
                v.HYBRID if n in v.HYBRID_ROLES else v.NATIVE for n in range(1,14)},
            "nativeMinimumPx":1600,"role03CropMinimumPx":1280,"role03CropMaximumPx":1440,
            "mappingPolicy":v.MAPPING,"sizingPolicy":v.SIZING}}
    evidence={"originalBytesSha256":ART,"sourceVisualReviewSha256":"4"*64,
              "placementEvidenceSha256":"5"*64,"legacyDrainEvidenceSha256":"6"*64,
              "paletteEvidenceSha256":admission.PALETTE_SHA,"operatorPolicyReceiptSha256":"2"*64}
    ids=[p.PackIdentity(TENANT,str(123456780+n),ART,"C1717",1,lock["lock_sha256"],SOURCE) for n in (1,2)]
    identity=ImageIdentity(TENANT,WORKER,"muse")
    monkeypatch.setattr(admission,"inspect_current",lambda *a:{"jobId":"fixture-job","assetId":"fixture-asset"})
    with Session(eng) as db,db.begin():
        db.add(ImageFlowControl(tenant_id=TENANT,running=True))
        db.add(RenderResource(tenant_id=TENANT,resource_id="fixture-image",integration_verified=True))
        db.add(ImageCapabilityState(tenant_id=TENANT,worker_id=WORKER,claim_allowed=True,
            skill_sha256=p.SKILL_SHA256,resource_id="fixture-image"))
        for index,i in enumerate(ids):
            repo.create_batch(db,p.Batch("batch"+str(index),TENANT,(i.pack_id,),NOW),
                              [(i,p.canonical_sha(plan))],test_sqlite=True)
            db.get(ImagePack,(TENANT,i.pack_id)).approved_plan=copy.deepcopy(plan);db.flush()
            ensure_commands(db,TENANT,i.pack_id,test_sqlite=True)
            approvals.record_plan(db,TENANT,i.pack_id,evidence,"fixture-plan-reviewer",NOW,test_sqlite=True)
    state=SimpleNamespace(eng=eng,ids=ids,identity=identity,plan=plan,
        runtime=Runtime(approvals.authorize_plan,approvals.authorize_qa,test_sqlite=True),
        reviews=0,writes=0,origin_reads=0,clock=NOW,hold=False,store_fail=False,expire_during_review=False)

    def claim(index=0,wave=1):
        i=ids[index];sc=Scope(command_id(i.pack_id,wave),i.pack_id,"C1717",i.listing)
        with Session(eng) as db,db.begin():
            svc=CommandService(db,identity,state.runtime)
            c=svc.claim(sc,NOW,p.SKILL_SHA256)
            g=svc.claim_image(sc,c["epoch"],c["lease"],NOW)
        return sc,c,g

    def start(sc,g,role):
        attempt=f"attempt-{role}"
        with Session(eng) as db,db.begin():
            assert CommandService(db,identity,state.runtime).start(sc,g["epoch"],g["imageLease"],role,attempt,NOW)["sendAllowed"]
            row=db.get(ImagePack,(TENANT,sc.pack_id));cmd=db.get(ImageCommand,(TENANT,sc.command_id))
            scope=flow.expected_scope(row,cmd,v.profile_from_plan(row.approved_plan),role,attempt,g["epoch"])
        color=(role*11,role*7,role*3)
        method=scope["method"];crop=None;blank_size=None
        if method==v.HYBRID:
            blank=Image.new("RGB",(1600,1600),color);full=blank.copy()
            ImageDraw.Draw(full).rectangle((650,500,950,950),fill="white")
            mask=Image.new("L",blank.size,0);ImageDraw.Draw(mask).rectangle((500,300,1100,1100),fill=255)
            if role==3:crop=[100,100,1500,1500]
            files={"output.png":png(full.crop(tuple(crop)) if crop else full),
                "blank.png":png(blank),"safe-mask.png":png(mask),
                "provider-receipt.json":b'{"fixture":true}',
                "geometry.json":b'{"fixture":true}',
                "composition-receipt.json":b'{"fixture":true}'}
            if crop:files["full-composite.png"]=png(full)
            blank_size=[1600,1600]
        else:
            files={"output.png":png(Image.new("RGB",(1600,1600),color))}
            if method==v.NATIVE:files.update({"provider-receipt.json":b'{"fixture":true}',"prompt.txt":b"fixture prompt"})
            else:files["layout.json"]=b'{"fixture":true}'
        m={"protocol":b.PROTOCOL,"scope":scope,"candidateReceiptSha256":"9"*64,
            "outputDimensions":[1400,1400] if crop else [1600,1600],
            "blankNativeDimensions":blank_size,"crop":crop,
            "artifacts":{n:{"sha256":b.digest(raw),"bytes":len(raw),"contentType":
                "image/png" if n.endswith(".png") else "application/json" if n.endswith(".json") else "text/plain"}
                for n,raw in files.items()}}
        return m,files

    async def origin(ctx,m,files,proof):
        state.origin_reads+=1
        a={n:x["sha256"] for n,x in m["artifacts"].items()}
        method=m["scope"]["method"]
        o={"verifiedOriginEvidenceSha256":"8"*64,"upscaled":False}
        if method==v.NATIVE:o.update(providerReceiptSha256=a["provider-receipt.json"],
            nativeImageSha256=a["output.png"],nativeDimensions=m["outputDimensions"])
        elif method==v.HYBRID:o.update(blankSha256=a["blank.png"],
            blankProviderReceiptSha256=a["provider-receipt.json"],safeMaskSha256=a["safe-mask.png"],
            geometryEvidenceSha256=a["geometry.json"],compositionReceiptSha256=a["composition-receipt.json"],
            compositorSha256="7"*64,fullCompositeSha256=a.get("full-composite.png",a["output.png"]),
            artworkSha256=ctx.artwork_sha,placementLockSha256=ctx.placement_sha,mappingPolicy=v.MAPPING,
            blankNativeDimensions=m["blankNativeDimensions"],crop=m["crop"])
        else:
            with Session(eng) as db:
                refs=[]
                for n in v.DEPENDENCIES:
                    rr=db.get(ImageRole,(TENANT,ctx.pack_id,n))
                    refs.append({"role":n,"imageSha256":rr.receipt_state["image_sha"],
                        "receiptSha256":p.canonical_sha(rr.receipt_state),"placementLockSha256":ctx.placement_sha})
            o.update(infographicRendererSha256="7"*64,sourcePhotoReceipts=refs)
        return flow.TrustedOrigin(o,proof["stageEvidenceSha256"])

    async def review(ctx,raw):
        state.reviews+=1
        assert b.digest(raw)==ctx.image_sha
        checks={k:True for k in v.checks_for(ctx.role)}
        if state.hold:checks["artworkFidelityAndReadability"]=False
        if state.expire_during_review:state.clock=NOW+p.LEASE_SECONDS+1
        return {"policy":live_review.V7_VISUAL_POLICY,"reviewedBy":live_review.REVIEWER,
            "packId":ctx.pack_id,"epoch":ctx.epoch,"attemptId":ctx.attempt,"role":ctx.role,
            "imageSha256":ctx.image_sha,"stageEvidenceSha256":ctx.qa_record_sha,
            "planSha256":ctx.plan_sha,"artworkSha256":ctx.artwork_sha,"placementLockSha256":ctx.placement_sha,
            "checks":checks,"reviewEvidenceSha256":"6"*64,"visualQaPass":all(checks.values()),
            "publicationAuthorized":False}

    async def store(ticket,raw):
        state.writes+=1
        with Session(eng) as db:
            journal=db.get(ImageUploadIntent,(TENANT,ticket.pack_id,ticket.role,ticket.attempt_id))
            assert journal.status=="pending" and journal.image_sha256==b.digest(raw)
        if state.store_fail:raise OSError("fixture uncertain storage result")
        return SavedOutput(p.StoredReceipt(ticket.image_sha,ticket.width,ticket.height,
            f"fixture_drive_{ticket.role:02d}",ticket.image_sha,"pass",True,
            ticket.placement_sha,*ticket.publication_scope),None)

    def process(sc,g,m,files,**kw):
        opts={"verify_origin":origin,"review":review,"store":store,"clock":lambda:state.clock,**kw}
        with Session(eng) as db:
            return asyncio.run(flow.process(CommandService(db,identity,state.runtime),sc,g["epoch"],
                    g["imageLease"],m,files,**opts))
    state.claim=claim;state.start=start;state.process=process;state.origin=origin
    yield state
    eng.dispose()

def test_full13_and_next_product_fixture(env):
    for wave,roles in ((1,range(1,5)),(2,range(5,14))):
        sc,c,g=env.claim(wave=wave)
        for role in roles:
            m,files=env.start(sc,g,role)
            q=env.process(sc,g,m,files,qa_only=True)
            assert q["status"]=="QA_APPROVED" and not q["storageVerified"]
            result=env.process(sc,g,m,files,commit_only=True)
            assert result["storageVerified"] and result["status"]=="verified"
            assert env.process(sc,g,m,files,commit_only=True)==result
        with Session(env.eng) as db,db.begin():
            result=CommandService(db,env.identity,env.runtime).finish(sc,g["epoch"],c["lease"],NOW,"success")
            assert result["packComplete"]==(wave==2)
    assert env.writes==13 and env.reviews==13
    with Session(env.eng) as db:
        rows=db.scalars(select(ImageRole).where(ImageRole.pack_id==env.ids[0].pack_id)).all()
        assert len(rows)==13 and all(r.status=="verified" and p.StoredReceipt(**r.receipt_state).publication_ready for r in rows)
    # The next-product transition uses the same durable resource, not a bypass.
    sc,c,g=env.claim(index=1)
    assert sc.pack_id==env.ids[1].pack_id and g["epoch"]==1

def test_commit_requires_qa_and_manifest_immutable(env):
    sc,c,g=env.claim();m,files=env.start(sc,g,3)
    with pytest.raises(p.Conflict,match="v7_qa_approval_required"):
        env.process(sc,g,m,files,commit_only=True)
    assert env.reviews==env.writes==0
    q=env.process(sc,g,m,files,qa_only=True)
    assert q["status"]=="QA_APPROVED"
    bad=copy.deepcopy(m);bad["candidateReceiptSha256"]="0"*64
    with pytest.raises(p.Conflict,match="v7_approved_stage_changed"):
        env.process(sc,g,bad,files,commit_only=True)
    assert env.writes==0
    assert env.process(sc,g,m,files,commit_only=True)["storageVerified"]

def test_uncertain_upload_never_reissued(env):
    sc,c,g=env.claim();m,files=env.start(sc,g,2)
    env.store_fail=True
    assert env.process(sc,g,m,files)["status"]=="RECONCILIATION_REQUIRED"
    assert env.process(sc,g,m,files,commit_only=True)["status"]=="RECONCILIATION_REQUIRED"
    assert env.writes==1 and env.reviews==1

def test_hold_replay_is_idempotent(env):
    sc,c,g=env.claim();m,files=env.start(sc,g,1)
    env.hold=True
    r=env.process(sc,g,m,files)
    assert r["status"]=="QA_HOLD"
    assert env.process(sc,g,m,files)==r
    assert env.reviews==1 and env.writes==0
    with Session(env.eng) as db:
        row=db.get(ImageRole,(TENANT,sc.pack_id,1))
        assert row.attempts==1 and row.status=="pending"

def test_no_worker_origin_or_changed_scope(env):
    sc,c,g=env.claim();m,files=env.start(sc,g,1)
    async def forged(*args):return {"verifiedOriginEvidenceSha256":"8"*64}
    with pytest.raises(p.Conflict,match="v7_trusted_origin_required"):
        env.process(sc,g,m,files,verify_origin=forged)
    changed=copy.deepcopy(m);changed["scope"]["v7ClaimId"]="other"
    with pytest.raises(p.Conflict,match="v7_stage_scope_mismatch"):
        env.process(sc,g,changed,files)
    assert env.reviews==0 and env.writes==0

def test_lease_fence_after_external_review(env):
    sc,c,g=env.claim();m,files=env.start(sc,g,2)
    env.expire_during_review=True
    with pytest.raises(p.Conflict,match="resource_lease_expired|lease_invalid"):
        env.process(sc,g,m,files)
    assert env.writes==0
    with Session(env.eng) as db:
        assert db.scalar(select(ImageQAApproval)) is None
