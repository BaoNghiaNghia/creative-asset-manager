import copy,hashlib,io
import pytest
from PIL import Image,ImageDraw
from app.modules.image_orchestrator import v7_fresh_plan as f,print_box as pb,policy as p,creative_v7 as c,admission,v7_output as v7

def fixture():
    im=Image.new("RGBA",(1300,1220));ImageDraw.Draw(im).rectangle((0,0,1295,1213),fill="white")
    buf=io.BytesIO();im.save(buf,format="PNG");raw=buf.getvalue()
    proof={"reason":"NEW_PACK_AWAITING_SOURCE_PLAN_AND_FENCE","listingId":"4370536281",
           "garmentSku":"C1717","artworkSha256":hashlib.sha256(raw).hexdigest(),
           "sourceSha256":"a"*64,"originalBytesVerified":True,"sourceVisualQaVerified":True,
           "sourceAnalysisVerified":True,"driveDestinationVerified":True,
           "sourceVisualReviewSha256":"b"*64,"paletteEvidenceSha256":"c"*64,
           "inkBounds":[0,0,1296,1214],"eligibleColorIds":list(admission.PALETTE)[:10],
           "title":"90th Birthday Shirt"}
    profile=c.ArtworkProfile(occasion="birthday",niche="generic",aesthetic="heritage",
        confidence="clear",denseTypography=True,smallIcons=False,photographicOrDistressed=False)
    return proof,raw,profile

def test_measured_aspect_and_uniform_size():
    s=f.sizing([0,0,1296,1214],"M")
    assert s["aspectNumerator"]==1296 and s["aspectDenominator"]==1214
    assert s["measuredAspectRatio"]==round(1296/1214,8)
    assert s["referenceWidthMm"]==217.932
    assert s["requestedWidthMm"]==326.898
    assert s["selectedWidthMm"]==279.4
    assert s["selectedHeightMm"]==round(279.4*1214/1296,6)
    assert s["smsMaxHeightMm"] is None and not s["fullProductionFitVerified"]

def test_pack_plan_is_immutable_and_complete():
    proof,raw,profile=fixture()
    q=f.prepare("fixture",proof,raw,profile=profile,profile_evidence="e"*64)
    assert q==f.prepare("fixture",proof,raw,profile=profile,profile_evidence="e"*64)
    plan=q["baseProductPlan"];lock=plan["placementLock"]
    assert lock["ink_aspect_ratio"]==round(1296/1214,8)
    assert len(set(plan["roleColors"].values()))==9
    assert q["creativePlan"]["theme"]=="birthday"
    assert len(q["creativePlan"]["rolePlans"])==13
    assert all(q["roleMethods"][f"{n:02d}"]==v7.HYBRID for n in v7.HYBRID_ROLES)
    assert q["creativePlan"]["rolePlans"]["13"]["sourceRoles"]==[1,5,6,7]
    assert not q["claimAllowed"] and not q["productionPlanAdmitted"]
    assert pb.lock_digest(lock)==lock["lock_sha256"]
    assert q["handoffSha256"]==p.canonical_sha({k:v for k,v in q.items() if k!="handoffSha256"})

@pytest.mark.parametrize("key,value",[("sourceVisualQaVerified",False),("inkBounds",[0,0,1295,1214]),
                                    ("eligibleColorIds",list(admission.PALETTE)[:8]),
                                    ("artworkSha256","d"*64),("reason","CENTRAL_PACK_EXISTS")])
def test_preflight_guards(key,value):
    proof,raw,profile=fixture();proof[key]=value
    with pytest.raises(p.Conflict):
        f.prepare("fixture",proof,raw,profile=profile,profile_evidence="e"*64)

def test_legacy_width_source_does_not_accept_new_precision():
    proof,raw,profile=fixture()
    q=f.prepare("fixture",proof,raw,profile=profile,profile_evidence="e"*64)
    lock=copy.deepcopy(q["baseProductPlan"]["placementLock"])
    lock["width_source"]="explicit_design_width";lock["lock_sha256"]=pb.lock_digest(lock)
    with pytest.raises(p.Conflict):
        pb.validate(lock,artwork_sha=proof["artworkSha256"],placement_sha=lock["lock_sha256"],mockup_size="M")
