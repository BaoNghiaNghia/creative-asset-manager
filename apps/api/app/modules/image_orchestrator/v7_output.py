"""V7 method-specific publication contract.

This is a CAM-owned admission contract, not worker QA, an activation flag,
or a grant to dispatch. Legacy V6.1 and existing placement locks stay intact.
Only a trusted reviewer/compositor may construct a record with verified
origin evidence. The wire adapter must be verified before enabling V7 claims.
"""
from __future__ import annotations

import hashlib
import io
from dataclasses import dataclass
from PIL import Image, ImageChops
from . import policy as p

PROTOCOL = "CAM_MUSE_IMAGE_V7_OUTPUT_V1"
PROFILE_FIELD = "v7Output"
NATIVE = "NATIVE_IMAGEGEN"
HYBRID = "HYBRID_COMPOSITOR"
INFOGRAPHIC = "DETERMINISTIC_INFOGRAPHIC"
NATIVE_MIN = 1600
MAX_OUTPUT = 4000
CROP_MIN = 1280
CROP_MAX = 1440
HYBRID_ROLES = frozenset((1, 3, *range(5, 13)))
DEPENDENCIES = (1, 5, 6, 7)
CHECKS = frozenset(("artworkFidelityAndReadability", "garmentAndInkContrast",
    "roleFraming", "placementVisual", "printScaleConsistency", "noMajorDefects"))
MAPPING = "CAM_ISOTROPIC_INK_MAPPING_V1"
SIZING = "CAM_SMS_PRINT_SCALE_150_V1"


def allowed_methods(role):
    p.require(type(role) is int and 1 <= role <= 13, "v7_invalid_role")
    if role == 13:
        return (INFOGRAPHIC,)
    return (NATIVE, HYBRID) if role in HYBRID_ROLES else (NATIVE,)


@dataclass(frozen=True)
class Profile:
    creative_plan_sha: str
    operator_policy_sha: str
    runner_bundle_sha: str
    role_methods: tuple[str, ...]

    def __post_init__(self):
        p.require(all(p.valid_sha(x) for x in (self.creative_plan_sha,
            self.operator_policy_sha, self.runner_bundle_sha)), "v7_policy_evidence_missing")
        p.require(isinstance(self.role_methods,tuple) and len(self.role_methods)==13
            and all(method in allowed_methods(n) for n,method in enumerate(self.role_methods,1)),
            "v7_role_method_invalid")

    def method(self, role):
        allowed_methods(role)
        return self.role_methods[role-1]


def profile_from_plan(plan):
    if not isinstance(plan,dict) or PROFILE_FIELD not in plan:
        return None
    v=plan[PROFILE_FIELD]
    p.require("nativeFirst" not in plan and isinstance(v,dict) and set(v)=={
        "protocol","creativePlanSha256","operatorPolicyReceiptSha256","runnerBundleSha256",
        "roleMethods","nativeMinimumPx","role03CropMinimumPx","role03CropMaximumPx",
        "mappingPolicy","sizingPolicy"},"v7_profile_invalid")
    p.require(v["protocol"]==PROTOCOL and type(v["nativeMinimumPx"]) is int
        and v["nativeMinimumPx"]==NATIVE_MIN and type(v["role03CropMinimumPx"]) is int
        and v["role03CropMinimumPx"]==CROP_MIN and type(v["role03CropMaximumPx"]) is int
        and v["role03CropMaximumPx"]==CROP_MAX and v["mappingPolicy"]==MAPPING
        and v["sizingPolicy"]==SIZING,"v7_policy_changed")
    methods=v["roleMethods"]
    p.require(isinstance(methods,dict) and set(methods)=={f"{n:02d}" for n in range(1,14)},
              "v7_role_methods_incomplete")
    return Profile(v["creativePlanSha256"],v["operatorPolicyReceiptSha256"],
        v["runnerBundleSha256"],tuple(methods[f"{n:02d}"] for n in range(1,14)))


def dimension_minimum(method, role):
    p.require(method in allowed_methods(role),"v7_role_method_invalid")
    return CROP_MIN if method==HYBRID and role==3 else NATIVE_MIN


def valid_output_dimensions(method,role,width,height):
    if type(width) is not int or type(height) is not int or width!=height:
        return False
    if not dimension_minimum(method,role)<=width<=MAX_OUTPUT:
        return False
    return width>=NATIVE_MIN or (method==HYBRID and role==3 and width<=CROP_MAX)


def checks_for(role):
    allowed_methods(role)
    return CHECKS | ({"neckTag"} if role==4 else {"approvedPhotoSources"} if role==13 else set())


def _square(v):
    return isinstance(v,list) and len(v)==2 and all(type(x) is int for x in v) and v[0]==v[1]


def _hash_fields(d,names):
    return all(p.valid_sha(d.get(k)) for k in names)


def _crop_valid(crop,source_px,out_px):
    if not (isinstance(crop,list) and len(crop)==4 and all(type(x) is int for x in crop)):
        return False
    x0,y0,x1,y1=crop
    return (0<=x0<x1<=source_px and 0<=y0<y1<=source_px
        and x1-x0==y1-y0==out_px and out_px<=int(source_px*.90)
        and (CROP_MIN<=out_px<=CROP_MAX if source_px==NATIVE_MIN else NATIVE_MIN<=out_px))


def validate_origin(method,role,origin,image_sha,width,height,identity):
    """Validate metadata from a trusted server-side origin verifier.

    Receipt hashes bind real evidence retained by that verifier. A worker
    manifest or worker-supplied boolean alone does not establish this trust.
    """
    p.require(isinstance(origin,dict),"v7_origin_invalid")
    common={"verifiedOriginEvidenceSha256","upscaled"}
    p.require(origin.get("upscaled") is False
        and p.valid_sha(origin.get("verifiedOriginEvidenceSha256")),"v7_origin_unverified")
    if method==NATIVE:
        p.require(set(origin)==common|{"providerReceiptSha256","nativeImageSha256","nativeDimensions"}
            and p.valid_sha(origin.get("providerReceiptSha256"))
            and origin.get("nativeImageSha256")==image_sha and origin.get("nativeDimensions")==[width,height]
            and _square(origin.get("nativeDimensions")),"v7_native_origin_mismatch")
    elif method==HYBRID:
        names={"blankSha256","blankProviderReceiptSha256","safeMaskSha256","geometryEvidenceSha256",
            "compositionReceiptSha256","compositorSha256","fullCompositeSha256","artworkSha256",
            "placementLockSha256","mappingPolicy","blankNativeDimensions","crop"}
        p.require(set(origin)==common|names
            and _hash_fields(origin,names-{"mappingPolicy","blankNativeDimensions","crop"})
            and origin["artworkSha256"]==identity.artwork_sha
            and origin["placementLockSha256"]==identity.placement_sha
            and origin["mappingPolicy"]==MAPPING and _square(origin["blankNativeDimensions"]),
            "v7_hybrid_origin_mismatch")
        src=origin["blankNativeDimensions"][0]
        p.require(NATIVE_MIN<=src<=MAX_OUTPUT,"v7_blank_resolution_invalid")
        crop=origin["crop"]
        if crop is None:
            p.require([width,height]==origin["blankNativeDimensions"]
                and image_sha==origin["fullCompositeSha256"],"v7_full_composite_mismatch")
        else:
            p.require(role==3 and _crop_valid(crop,src,width),"v7_crop_invalid")
    elif method==INFOGRAPHIC:
        p.require(set(origin)==common|{"infographicRendererSha256","sourcePhotoReceipts"}
            and p.valid_sha(origin.get("infographicRendererSha256")),"v7_infographic_origin_invalid")
        refs=origin.get("sourcePhotoReceipts")
        p.require(isinstance(refs,list) and len(refs)==len(DEPENDENCIES),"v7_infographic_dependencies_missing")
        for r,n in zip(refs,DEPENDENCIES):
            p.require(isinstance(r,dict) and set(r)=={"role","imageSha256","receiptSha256","placementLockSha256"}
                and type(r["role"]) is int and r["role"]==n
                and _hash_fields(r,{"imageSha256","receiptSha256","placementLockSha256"})
                and r["placementLockSha256"]==identity.placement_sha,"v7_infographic_dependency_invalid")
        p.require(len({r["imageSha256"] for r in refs})==len(refs),"v7_infographic_duplicate_sources")
    else:
        raise p.Conflict("v7_method_invalid")


def assess(profile,identity,*,role,epoch,attempt_id,plan_sha,method,image_sha,
           reviewed_sha,width,height,origin,checks,reviewer,worker,evidence_sha,
           physical_calibration=False):
    """Build the immutable V7 record. Only called by authenticated CAM review."""
    p.require(isinstance(profile,Profile) and isinstance(identity,p.PackIdentity)
        and type(epoch) is int and epoch>=1 and isinstance(attempt_id,str) and p._ID.fullmatch(attempt_id)
        and method==profile.method(role),"v7_attempt_scope_invalid")
    p.require(all(p.valid_sha(x) for x in (plan_sha,image_sha,evidence_sha))
        and reviewed_sha==image_sha,"v7_review_identity_mismatch")
    p.require(valid_output_dimensions(method,role,width,height),"v7_output_dimensions_invalid")
    p.require(all(isinstance(x,str) and p._ID.fullmatch(x) for x in (reviewer,worker))
        and reviewer!=worker,"v7_qa_self_approval_denied")
    p.require(physical_calibration is False,"v7_physical_calibration_unverified")
    p.require(isinstance(checks,dict) and set(checks)==checks_for(role)
        and all(type(x) is bool for x in checks.values()),"v7_qa_checks_invalid")
    validate_origin(method,role,origin,image_sha,width,height,identity)
    passed=all(checks.values())
    record={"policy":PROTOCOL,"packId":identity.pack_id,"tenantId":identity.tenant,
        "role":role,"epoch":epoch,"attemptId":attempt_id,"planSha256":plan_sha,
        "creativePlanSha256":profile.creative_plan_sha,"artworkSha256":identity.artwork_sha,
        "sourceSha256":identity.source_sha,"placementLockSha256":identity.placement_sha,
        "skillSha256":identity.skill_sha,"generationMethod":method,"imageSha256":image_sha,
        "width":width,"height":height,"reviewedBy":reviewer,"workerId":worker,
        "reviewEvidenceSha256":evidence_sha,"operatorPolicyReceiptSha256":profile.operator_policy_sha,
        "runnerBundleSha256":profile.runner_bundle_sha,"origin":origin,"checks":dict(checks),
        "minimumPublicationPx":dimension_minimum(method,role),
        "qaPass":passed,"nativeOriginVerified":method==NATIVE,"upscaled":False,
        "physicalCalibrationVerified":False,"previewOnly":not passed,
        "eligibleForStorageAdmission":passed,"publicationAuthorized":False}
    return {**record,"qaRecordSha256":p.canonical_sha(record)}


def verify_exact_png(data,sha,width,height):
    """Verify actual exact PNG, not a supplied dimension claim."""
    p.require(isinstance(data,bytes) and 57<=len(data)<=32*1024**2
        and p.valid_sha(sha) and hashlib.sha256(data).hexdigest()==sha,"v7_png_sha_mismatch")
    try:
        with Image.open(io.BytesIO(data)) as im:
            p.require(im.format=="PNG" and im.mode in ("RGB","RGBA","P")
                and getattr(im,"n_frames",1)==1
                and im.size==(width,height) and type(width) is int and type(height) is int
                and width==height and CROP_MIN<=width<=MAX_OUTPUT,"v7_png_invalid")
            im.verify()
        with Image.open(io.BytesIO(data)) as im:
            im.load()
            p.require(im.getexif().get(274,1)==1,"v7_png_orientation_invalid")
            p.require(im.convert("RGBA").getchannel("A").getextrema()==(255,255),
                      "v7_listing_photo_not_opaque")
            return im.convert("RGB")
    except p.Conflict:
        raise
    except (OSError,ValueError,TypeError,Image.DecompressionBombError) as exc:
        raise p.Conflict("v7_png_invalid") from exc


def verify_hybrid_exact_output(output,full_composite,blank,origin,width,height,image_sha):
    """Verify derivative pixel equality without trusting crop metadata alone.

    This is in addition to the trusted compositor's full art/mask/lock proof;
    it is not itself proof that an arbitrary supplied full composite is valid.
    """
    dims=origin["blankNativeDimensions"]
    p.require(_square(dims) and NATIVE_MIN<=dims[0]<=MAX_OUTPUT,"v7_blank_resolution_invalid")
    verify_exact_png(blank,origin["blankSha256"],*dims)
    full=verify_exact_png(full_composite,origin["fullCompositeSha256"],*dims)
    out=verify_exact_png(output,image_sha,width,height)
    crop=origin["crop"]
    if crop is None:
        p.require(output==full_composite,"v7_full_composite_mismatch")
    else:
        p.require(_crop_valid(crop,dims[0],width),"v7_crop_invalid")
        p.require(ImageChops.difference(full.crop(tuple(crop)),out).getbbox() is None,
                  "v7_crop_pixels_mismatch")
    return True


def contract():
    body={"protocol":PROTOCOL,"productionResolutionPolicy":"CAM_IMAGE_PRODUCTION_RESOLUTION_V2",
        "scope":"V7_METHOD_SPECIFIC_APPROVED_PLANS_ONLY",
        "nativeMinimumPx":NATIVE_MIN,
        "nativeMaximumPx":MAX_OUTPUT,"role03HybridCropMinimumPx":CROP_MIN,
        "role03HybridCropMaximumPx":CROP_MAX,"noUpscale":True,
        "mappingPolicy":MAPPING,"sizingPolicy":SIZING,
        "methodsByRole":{f"{n:02d}":list(allowed_methods(n)) for n in range(1,14)},
        "legacyPublicationMinimumPx":p.PUBLICATION_MIN_NATIVE,
        "requiresTrustedOriginEvidence":True,"requiresIndependentQa":True,
        "requiresImmutableOperatorPolicy":True,"requiresVerifiedStorage":True,
        "v7WireAdapterVerified":False,"claimEnabled":False,"rendererAllowed":False,
        "newPackAspectAuthority":"ORIGINAL_NATIVE_MASTER_VISIBLE_ALPHA_BOUNDS",
        "existingPlacementLocksImmutable":True,
        "hybridRole03CropMustMatchFullCompositePixels":True,
        "status":"PREPARED_DISABLED"}
    return {**body,"contractSha256":p.canonical_sha(body)}
