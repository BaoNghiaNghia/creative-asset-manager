"""Fresh V7 C1717 canary planning from exact original bytes.

This is a pre-admission planner, not a render grant. The 150% policy
matches the existing Extension editorial reference (150% linear once).
The physical panel still needs independent geometry/QA; nominal supplier
length is never a measured hem or height limit.
"""
from __future__ import annotations

from app.common.utils.ink_bounds import visible_ink_bounds
import hashlib,io,math
from PIL import Image
from . import policy as p,print_box,garment_geometry as g,creative_v7 as creative,admission,v7_output as v7

PROTOCOL="CAM_MUSE_IMAGE_V7_FRESH_CANARY_PLAN_V1"
BRIDGE_REFERENCE_SHA="3f0480b843fbecc019b4a27ec30e73425d62559ef64a3c3d74d816fb262654be"

def sizing(bounds,size):
    p.require(isinstance(bounds,(list,tuple)) and len(bounds)==4
              and all(type(n) is int for n in bounds),"v7_visible_bounds_invalid")
    w,h=bounds[2]-bounds[0],bounds[3]-bounds[1]
    p.require(w>0 and h>0,"v7_visible_bounds_invalid")
    ratio=w/h
    sms=g.describe("C1717",size)
    band=sms["productionBand"]
    maximum=band["maxWidthMm"]
    editorial_max=min(304.8,254*maximum/279.4)
    profile="tall" if round(h/w,4)>=1.15 else "wide" if round(h/w,4)<.85 else "normal"
    folded_max=min(editorial_max,225) if profile=="tall" else editorial_max
    reference=min(maximum*.78,ratio*folded_max)
    requested=reference*1.5
    ceilings=[requested,maximum,ratio*folded_max*1.5]
    if band["maxHeightMm"]>0:ceilings.append(ratio*band["maxHeightMm"])
    selected=math.floor((min(ceilings)+1e-8)*100)/100
    p.require(selected>0,"v7_print_fit_unavailable")
    return {"protocol":v7.SIZING,"referenceImplementationSha256":BRIDGE_REFERENCE_SHA,
        "visibleAlphaBounds":list(bounds),"aspectNumerator":w,"aspectDenominator":h,
        "measuredAspectRatio":round(ratio,8),"designProfile":profile,
        "referenceWidthMm":round(reference,6),"referenceHeightMm":round(reference/ratio,6),
        "requestedScale":1.5,"requestedWidthMm":round(requested,6),
        "requestedHeightMm":round(requested/ratio,6),
        "selectedWidthMm":selected,"selectedHeightMm":round(selected/ratio,6),
        "effectiveScale":round(selected/reference,8),"smsMaxWidthMm":maximum,
        "smsMaxHeightMm":band["maxHeightMm"] or None,
        "nominalChestWidthFraction":round(selected/sms["supplierDimensions"]["chestWidthMm"],8),
        "widthCapped":requested>maximum,"fullProductionFitVerified":False,
        "physicalCalibrationVerified":False}

def prepare(tenant,proof,original,*,profile,profile_evidence,size="M"):
    p.require(proof.get("reason")=="NEW_PACK_AWAITING_SOURCE_PLAN_AND_FENCE"
              and proof.get("garmentSku")=="C1717"
              and all(proof.get(k) is True for k in ("originalBytesVerified",
                 "sourceVisualQaVerified","sourceAnalysisVerified","driveDestinationVerified"))
              and p.valid_sha(proof.get("sourceVisualReviewSha256"))
              and p.valid_sha(proof.get("paletteEvidenceSha256")),"v7_source_preflight_required")
    p.require(isinstance(original,bytes) and hashlib.sha256(original).hexdigest()==proof["artworkSha256"],
              "v7_source_sha_mismatch")
    with Image.open(io.BytesIO(original)) as im:
        p.require(im.format=="PNG" and im.mode=="RGBA" and im.width*im.height<=12000000,
                  "v7_source_png_invalid")
        alpha=im.getchannel("A");bounds=visible_ink_bounds(alpha)
        p.require(bounds and alpha.getextrema()[0]==0 and list(bounds)==proof["inkBounds"],
                  "v7_source_alpha_bounds_changed")
    colors=proof.get("eligibleColorIds")
    p.require(isinstance(colors,list) and len(set(colors))>=9 and
              len(set(colors))==len(colors) and all(c in admission.PALETTE for c in colors),
              "v7_nine_eligible_colors_required")
    p.require(isinstance(profile,creative.ArtworkProfile) and p.valid_sha(profile_evidence),
              "v7_creative_profile_required")
    selection=sizing(bounds,size)
    lock={**print_box.FIXED,"placement_side":"front_center","artwork_sha256":proof["artworkSha256"],
          "print_width_mm":selection["selectedWidthMm"],"width_source":print_box.V7_WIDTH_SOURCE,
          "ink_aspect_ratio":selection["measuredAspectRatio"]}
    lock["lock_sha256"]=print_box.lock_digest(lock)
    product={"skillSha256":p.SKILL_SHA256,"garmentSku":"C1717",
             "artworkSha256":proof["artworkSha256"],"sourceSha256":proof["sourceSha256"],
             "storagePlacement":"front","placementLock":lock,"mockupSize":size,
             "paletteSha256":admission.PALETTE_SHA,
             "roleColors":{**{f"{n:02d}":colors[0] for n in range(1,5)},
                           **{f"{n:02d}":colors[n-4] for n in range(5,13)}},
             "infographicSwatches":colors[1:9],"infographicSourceRoles":[1,5,6,7]}
    # Creative plan hashes the base product, avoiding a cyclic product/creative digest.
    identity=p.PackIdentity(tenant,proof["listingId"],product["artworkSha256"],"C1717",1,
                            lock["lock_sha256"],product["sourceSha256"])
    from types import SimpleNamespace
    admission.validate_plan(product,SimpleNamespace(garment_sku="C1717",
        plan_sha256=p.canonical_sha(product),skill_sha256=p.SKILL_SHA256,
        artwork_sha256=identity.artwork_sha,source_sha256=identity.source_sha,
        placement_sha256=identity.placement_sha))
    plan=creative.plan_roles(listing=identity.listing,pack_id=identity.pack_id,
        plan_sha=p.canonical_sha(product),product=product,profile=profile,
        profile_evidence=profile_evidence,title=proof.get("title",""))
    # Select Hybrid for all worn roles for the first canary. The scene
    # planner remains responsible for occasion/pose diversity.
    from .admission import PALETTE
    role_plans=plan["rolePlans"]
    for n in creative.WORN:
        item=role_plans[f"{n:02d}"];item["method"]="controlled_hybrid"
        item["blankScenePrompt"]=creative.blank_prompt(item,PALETTE[item["colorId"]][0])
    plan["needsVerifiedGeometry"]=True
    plan["creativePlanSha256"]=p.canonical_sha({k:v for k,v in plan.items() if k!="creativePlanSha256"})
    methods={f"{n:02d}":v7.INFOGRAPHIC if n==13 else
        v7.HYBRID if n in v7.HYBRID_ROLES else v7.NATIVE for n in range(1,14)}
    result={"protocol":PROTOCOL,"listingId":identity.listing,"packId":identity.pack_id,
            "sourceProof":proof,"sizing":selection,"baseProductPlan":product,
            "baseProductPlanSha256":p.canonical_sha(product),"creativePlan":plan,
            "roleMethods":methods,"originalSha256":identity.artwork_sha,
            "status":"SOURCE_QA_VERIFIED_PLAN_PREPARED",
            "productionPlanAdmitted":False,"claimAllowed":False,"rendererAllowed":False,
            "publicationAuthorized":False,"operatorPolicyReceiptRequired":True,
            "runnerBundleVerificationRequired":True,"trustedOriginVerifierRequired":True}
    return {**result,"handoffSha256":p.canonical_sha(result)}
