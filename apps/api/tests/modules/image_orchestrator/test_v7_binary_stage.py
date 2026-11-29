import copy
import io
import pytest
from PIL import Image, ImageDraw
from app.modules.image_orchestrator import policy as p, v7_binary_stage as stage, v7_output as v7

def png(im):
    stream = io.BytesIO()
    im.save(stream, format="PNG")
    return stream.getvalue()

def scope(role=3, method=v7.HYBRID):
    return {"listingId": "1276850250", "packId": "a"*64, "commandId": "command-1",
            "v7ClaimId": "claim-v7", "epoch": 2, "role": role, "attemptId": "attempt-v7",
            "artworkSha256": "b"*64, "placementLockSha256": "c"*64,
            "creativePlanSha256": "d"*64, "bundleSha256": "e"*64, "method": method}

def descriptor(name, raw):
    return {"sha256": stage.digest(raw), "bytes": len(raw), "contentType":
            "image/png" if name.endswith(".png") else
            "application/json" if name.endswith(".json") else "text/plain"}

def build(sc, files, *, dimensions=(1600, 1600), blank=None, crop=None):
    return {"protocol": stage.PROTOCOL, "scope": dict(sc),
            "candidateReceiptSha256": "f"*64, "outputDimensions": list(dimensions),
            "blankNativeDimensions": list(blank) if blank else None, "crop": crop,
            "artifacts": {name: descriptor(name, raw) for name, raw in files.items()}}

@pytest.fixture
def hybrid():
    sc = scope()
    blank = Image.new("RGB", (1600, 1600), (40, 40, 40))
    full = blank.copy()
    ImageDraw.Draw(full).rectangle((600, 450, 900, 900), fill="white")
    mask = Image.new("L", blank.size, 0)
    ImageDraw.Draw(mask).rectangle((500, 300, 1000, 1000), fill=255)
    crop = [100, 100, 1500, 1500]
    files = {"output.png": png(full.crop(tuple(crop))), "blank.png": png(blank),
             "full-composite.png": png(full), "safe-mask.png": png(mask),
             "provider-receipt.json": b'{"providerRunId":"fixture"}',
             "geometry.json": b'{"geometry":"fixture"}',
             "composition-receipt.json": b'{"composition":"fixture"}'}
    return sc, build(sc, files, dimensions=(1400, 1400), blank=blank.size, crop=crop), files

def test_full_stage_exact_bytes_but_not_qa(hybrid):
    sc, m, files = hybrid
    result = stage.verify_complete_stage(m, sc, files)
    assert result["allDeclaredBytesVerified"] and result["cropPixelEqualityVerified"]
    assert result["stageSha256"] == p.canonical_sha(m)
    for k in ("qaApproved", "storageVerified", "providerOriginVerified",
              "compositionOriginVerified", "publicationAuthorized", "claimAuthorized"):
        assert result[k] is False
    sha = result.pop("stageEvidenceSha256")
    assert sha == p.canonical_sha(result)

@pytest.mark.parametrize("field,value", [
    ("epoch", 3), ("attemptId", "other-attempt"), ("v7ClaimId", "other-claim"),
    ("artworkSha256", "0"*64), ("placementLockSha256", "0"*64),
    ("bundleSha256", "0"*64), ("creativePlanSha256", "0"*64)])
def test_scope_must_match_authority(hybrid, field, value):
    sc, m, _ = hybrid
    bad = copy.deepcopy(m)
    bad["scope"][field] = value
    with pytest.raises(p.Conflict, match="v7_stage_scope_mismatch"):
        stage.validate_manifest(bad, sc)

def test_no_raw_lease_in_manifest(hybrid):
    sc, m, _ = hybrid
    m["scope"]["v7LeaseId"] = "not-persisted"
    with pytest.raises(p.Conflict):
        stage.validate_manifest(m, sc)

def test_non_v7_and_missing_evidence_refused(hybrid):
    sc, m, _ = hybrid
    bad = copy.deepcopy(m)
    bad["protocol"] = "V6.1"
    with pytest.raises(p.Conflict):
        stage.validate_manifest(bad, sc)
    del m["artifacts"]["geometry.json"]
    with pytest.raises(p.Conflict, match="v7_stage_artifacts_incomplete"):
        stage.validate_manifest(m, sc)

def test_undeclared_name_and_bad_content_type(hybrid):
    sc, m, files = hybrid
    name = "output.png"
    with pytest.raises(p.Conflict, match="v7_stage_artifact_not_declared"):
        stage.verify_artifact(m, sc, "../output.png", files[name],
            content_type="image/png", claimed_sha=stage.digest(files[name]))
    with pytest.raises(p.Conflict, match="v7_stage_artifact_bytes_mismatch"):
        stage.verify_artifact(m, sc, name, files[name],
            content_type="application/json", claimed_sha=stage.digest(files[name]))

def test_changed_bytes_and_forged_sha_refused(hybrid):
    sc, m, files = hybrid
    name = "output.png"
    changed = files[name][:-1] + bytes([files[name][-1] ^ 1])
    with pytest.raises(p.Conflict, match="v7_stage_artifact_bytes_mismatch"):
        stage.verify_artifact(m, sc, name, changed, content_type="image/png",
                              claimed_sha=m["artifacts"][name]["sha256"])
    with pytest.raises(p.Conflict, match="v7_stage_artifact_bytes_mismatch"):
        stage.verify_artifact(m, sc, name, files[name], content_type="image/png",
                              claimed_sha="0"*64)

@pytest.mark.parametrize("size", [1279, 1441, 1599])
def test_bad_role03_dimensions(hybrid, size):
    sc, m, _ = hybrid
    m["outputDimensions"] = [size, size]
    with pytest.raises(p.Conflict, match="v7_stage_output_dimensions_invalid"):
        stage.validate_manifest(m, sc)

def test_crop_pixels_not_just_sha(hybrid):
    sc, m, files = hybrid
    files["output.png"] = png(Image.new("RGB", (1400, 1400), "blue"))
    m["artifacts"]["output.png"] = descriptor("output.png", files["output.png"])
    with pytest.raises(p.Conflict, match="v7_stage_crop_pixels_mismatch"):
        stage.verify_complete_stage(m, sc, files)

def test_invalid_mask_pixels(hybrid):
    sc, m, files = hybrid
    name = "safe-mask.png"
    raw = png(Image.new("L", (1600, 1600), 127))
    m["artifacts"][name] = descriptor(name, raw)
    with pytest.raises(p.Conflict, match="v7_stage_mask_not_binary"):
        stage.verify_artifact(m, sc, name, raw, content_type="image/png", claimed_sha=stage.digest(raw))

def test_invalid_mask_dimensions(hybrid):
    sc, m, _ = hybrid
    name = "safe-mask.png"
    raw = png(Image.new("L", (1400, 1400), 127))
    m["artifacts"][name] = descriptor(name, raw)
    with pytest.raises(p.Conflict, match="v7_stage_mask_invalid"):
        stage.verify_artifact(m, sc, name, raw, content_type="image/png", claimed_sha=stage.digest(raw))

def test_evidence_json_duplicate_keys(hybrid):
    sc, m, _ = hybrid
    name = "geometry.json"
    raw = b'{"x":1,"x":2}'
    m["artifacts"][name] = descriptor(name, raw)
    with pytest.raises(p.Conflict):
        stage.verify_artifact(m, sc, name, raw, content_type="application/json",
                              claimed_sha=stage.digest(raw))

@pytest.mark.parametrize("role,method,names", [
    (2, v7.NATIVE, {"provider-receipt.json": b'{"run":"fixture"}', "prompt.txt": b"macro photo"}),
    (13, v7.INFOGRAPHIC, {"layout.json": b'{"sources":[1,5,6,7]}'}),
])
def test_other_methods(role, method, names):
    sc = scope(role, method)
    files = {"output.png": png(Image.new("RGB", (1600, 1600), "black")), **names}
    m = build(sc, files)
    r = stage.verify_complete_stage(m, sc, files)
    assert r["allDeclaredBytesVerified"] and not r["cropPixelEqualityVerified"]
    assert not r["qaApproved"]

def test_size_caps_and_manifest_exact(hybrid):
    sc, m, _ = hybrid
    m["artifacts"]["output.png"]["bytes"] = stage.PNG_CAP + 1
    with pytest.raises(p.Conflict):
        stage.validate_manifest(m, sc)
    m["artifacts"]["output.png"]["bytes"] = 1
    m["artifacts"]["unexpected.png"] = descriptor("unexpected.png", b"a")
    with pytest.raises(p.Conflict):
        stage.validate_manifest(m, sc)

def test_no_implicit_activation():
    c = stage.contract()
    assert c["status"] == "PREPARED_VALIDATOR_ONLY"
    assert not c["routeAdapterImplemented"] and not c["rendererAllowed"]
    sha = c.pop("binaryStageContractSha256")
    assert sha == p.canonical_sha(c)
