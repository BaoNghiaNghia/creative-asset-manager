"""V7 publication contract: method provenance and real PNG crop equality."""
import copy
import hashlib
import io
import pytest
from PIL import Image, ImageDraw
from app.modules.image_orchestrator import policy as p, v7_output as v
from app.modules.image_orchestrator.central_read_api import _receipt
from app.modules.image_orchestrator.model import ImagePack,ImageRole
from dataclasses import asdict,replace

ART="a"*64
LOCK="b"*64
IDENTITY=p.PackIdentity("test","1276850250",ART,"C1717",2,LOCK,"c"*64)
METHODS=tuple(v.HYBRID if n in v.HYBRID_ROLES else v.INFOGRAPHIC if n==13 else v.NATIVE for n in range(1,14))
PROFILE=v.Profile("d"*64,"e"*64,"f"*64,METHODS)
IMG="1"*64
def plan():
    return {"v7Output":{"protocol":v.PROTOCOL,"creativePlanSha256":PROFILE.creative_plan_sha,
        "operatorPolicyReceiptSha256":PROFILE.operator_policy_sha,"runnerBundleSha256":PROFILE.runner_bundle_sha,
        "roleMethods":{f"{n:02d}":PROFILE.method(n) for n in range(1,14)},
        "nativeMinimumPx":1600,"role03CropMinimumPx":1280,"role03CropMaximumPx":1440,
        "mappingPolicy":v.MAPPING,"sizingPolicy":v.SIZING}}
def hybrid_origin(role=3,*,crop=None,full_sha="2"*64,blank_sha="3"*64):
    if role==3 and crop is None:crop=[122,100,1522,1500]
    return {"verifiedOriginEvidenceSha256":"4"*64,"upscaled":False,
        "blankSha256":blank_sha,"blankProviderReceiptSha256":"5"*64,
        "safeMaskSha256":"6"*64,"geometryEvidenceSha256":"7"*64,
        "compositionReceiptSha256":"8"*64,"compositorSha256":"9"*64,
        "fullCompositeSha256":full_sha,"artworkSha256":ART,"placementLockSha256":LOCK,
        "mappingPolicy":v.MAPPING,"blankNativeDimensions":[1600,1600],"crop":crop}
def native_origin():
    return {"verifiedOriginEvidenceSha256":"4"*64,"upscaled":False,
        "providerReceiptSha256":"5"*64,"nativeImageSha256":IMG,"nativeDimensions":[1600,1600]}
def infographic_origin():
    return {"verifiedOriginEvidenceSha256":"4"*64,"upscaled":False,"infographicRendererSha256":"5"*64,
        "sourcePhotoReceipts":[{"role":n,"imageSha256":str(i)*64,"receiptSha256":"6"*64,"placementLockSha256":LOCK}
            for i,n in enumerate(v.DEPENDENCIES,1)]}
def assess(role=3,**overrides):
    method=PROFILE.method(role)
    origin=hybrid_origin(role,full_sha=IMG if role!=3 else "2"*64) if method==v.HYBRID else native_origin() if method==v.NATIVE else infographic_origin()
    size=1400 if role==3 else 1600
    args=dict(role=role,epoch=1,attempt_id="attempt-1",plan_sha=p.canonical_sha(plan()),
        method=method,image_sha=IMG,reviewed_sha=IMG,width=size,height=size,origin=origin,
        checks={k:True for k in v.checks_for(role)},reviewer="cam-reviewer",worker="muse-image-01",evidence_sha="0"*64)
    return v.assess(PROFILE,IDENTITY,**{**args,**overrides})
def png(im):
    stream=io.BytesIO();im.save(stream,format="PNG");return stream.getvalue()
def sha(raw):return hashlib.sha256(raw).hexdigest()

def test_profile_is_role_scoped():
    assert v.profile_from_plan(plan())==PROFILE
    assert v.profile_from_plan({}) is None
    for field,val in [("nativeMinimumPx",2000),("role03CropMinimumPx",1000),("mappingPolicy","planar")]:
        bad=plan();bad["v7Output"][field]=val
        with pytest.raises(p.Conflict):v.profile_from_plan(bad)
    bad=plan();bad["v7Output"]["roleMethods"]["02"]=v.HYBRID
    with pytest.raises(p.Conflict):v.profile_from_plan(bad)
    with pytest.raises(p.Conflict):v.profile_from_plan({**plan(),"nativeFirst":{}})

@pytest.mark.parametrize("role,method,size",[(1,v.HYBRID,1600),(2,v.NATIVE,1600),(3,v.HYBRID,1400),(4,v.NATIVE,1600),(5,v.HYBRID,1600),(12,v.HYBRID,1600),(13,v.INFOGRAPHIC,1600)])
def test_receipt_identity_and_method(role,method,size):
    rec=assess(role)
    assert rec["generationMethod"]==method and rec["width"]==size
    assert rec["nativeOriginVerified"]==(method==v.NATIVE)
    assert rec["eligibleForStorageAdmission"] and not rec["publicationAuthorized"]
    assert rec["minimumPublicationPx"]==(1280 if role==3 else 1600)
    digest=rec.pop("qaRecordSha256")
    assert digest==p.canonical_sha(rec)

@pytest.mark.parametrize("size",[1279,1441,1599])
def test_bad_crop_dimensions(size):
    assert not v.valid_output_dimensions(v.HYBRID,3,size,size)
    assert not v.valid_output_dimensions(v.HYBRID,1,size,size)
    assert not v.valid_output_dimensions(v.NATIVE,3,size,size)

def test_crop_boundaries():
    for size in (1280,1400,1440):
        assert v.valid_output_dimensions(v.HYBRID,3,size,size)
        assert not v.valid_output_dimensions(v.NATIVE,3,size,size)
    assert v.valid_output_dimensions(v.HYBRID,3,1600,1600)
    assert not v.valid_output_dimensions(v.HYBRID,3,1400,1399)

@pytest.mark.parametrize("field,bad",[("upscaled",True),("artworkSha256","0"*64),("placementLockSha256","0"*64),("mappingPolicy","planar"),("crop",[0,0,1401,1401]),("blankNativeDimensions",[1400,1400]),("verifiedOriginEvidenceSha256",None)])
def test_reject_bad_hybrid_evidence(field,bad):
    origin=hybrid_origin();origin[field]=bad
    with pytest.raises(p.Conflict):assess(origin=origin)

def test_reject_fake_native_and_unreviewed():
    with pytest.raises(p.Conflict):assess(method=v.NATIVE)
    with pytest.raises(p.Conflict):assess(role=2,origin=hybrid_origin())
    with pytest.raises(p.Conflict):assess(reviewer="muse-image-01")
    with pytest.raises(p.Conflict):assess(reviewed_sha="0"*64)
    with pytest.raises(p.Conflict):assess(physical_calibration=True)
    rec=assess(checks={k:k!="noMajorDefects" for k in v.checks_for(3)})
    assert not rec["qaPass"] and not rec["eligibleForStorageAdmission"]

def test_infographic_sources_required():
    origin=infographic_origin();origin["sourcePhotoReceipts"].pop()
    with pytest.raises(p.Conflict):assess(role=13,origin=origin)
    origin=infographic_origin();origin["sourcePhotoReceipts"][1]["placementLockSha256"]="0"*64
    with pytest.raises(p.Conflict):assess(role=13,origin=origin)

def test_exact_crop_pixels_and_bytes():
    im=Image.new("RGB",(1600,1600),(40,40,40));blank=png(im)
    ImageDraw.Draw(im).rectangle([600,450,900,900],fill="white")
    full=png(im);crop=[122,100,1522,1500];out=png(im.crop(tuple(crop)))
    origin=hybrid_origin(full_sha=sha(full),blank_sha=sha(blank))
    assert v.verify_hybrid_exact_output(out,full,blank,origin,1400,1400,sha(out))
    bad=png(Image.new("RGB",(1400,1400),"black"))
    with pytest.raises(p.Conflict,match="crop_pixels_mismatch"):
        v.verify_hybrid_exact_output(bad,full,blank,origin,1400,1400,sha(bad))
    with pytest.raises(p.Conflict,match="png_sha_mismatch"):
        v.verify_hybrid_exact_output(out,full,blank,origin,1400,1400,sha(bad))

def test_read_receipt_only_for_approved_v7_plan():
    rec=assess()
    item=p.StoredReceipt(IMG,1400,1400,"fixture_drive",IMG,"pass",True,LOCK,
        1280,v.HYBRID,rec["qaRecordSha256"],PROFILE.operator_policy_sha)
    assert item.publication_ready
    pack=ImagePack(tenant_id=IDENTITY.tenant,pack_id=IDENTITY.pack_id,
        placement_sha256=LOCK,approved_plan=plan(),plan_sha256=p.canonical_sha(plan()))
    row=ImageRole(role=3,status="verified",receipt_state=asdict(item))
    assert _receipt(row,pack)["generationMethod"]==v.HYBRID
    row.role=1
    assert _receipt(row,pack) is None
    row.role=3
    pack.approved_plan={}
    assert _receipt(row,pack) is None
    pack.approved_plan=plan()
    row.receipt_state=asdict(replace(item,preview_only_canary=True))
    assert _receipt(row,pack) is None

def test_contract_does_not_activate():
    c=v.contract()
    assert c["nativeMinimumPx"]==1600 and c["role03HybridCropMinimumPx"]==1280
    assert c["legacyPublicationMinimumPx"]==2000
    assert not c["v7WireAdapterVerified"] and not c["claimEnabled"] and not c["rendererAllowed"]
