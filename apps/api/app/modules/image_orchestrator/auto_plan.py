"""Build the legacy C1717 product plan from CAM's verified source preflight."""
from . import policy as p, admission, print_box

def build(proof):
    from .v7_fresh_plan import sizing
    from .garment_geometry import describe
    import math
    p.require(proof.get("reason")=="NEW_PACK_AWAITING_SOURCE_PLAN_AND_FENCE"
        and proof.get("garmentSku")=="C1717"
        and all(proof.get(k) is True for k in ("originalBytesVerified",
            "sourceAnalysisVerified","sourceVisualQaVerified","driveDestinationVerified"))
        and p.valid_sha(proof.get("artworkSha256"))
        and p.valid_sha(proof.get("sourceSha256"))
        and p.valid_sha(proof.get("sourceVisualReviewSha256")),
        "automatic_source_not_ready")
    colors=proof.get("eligibleColorIds")
    p.require(isinstance(colors,list) and len(colors)>=9 and len(set(colors))==len(colors)
              and all(c in admission.PALETTE for c in colors),"automatic_nine_colors_required")
    bounds=proof["inkBounds"]
    target=sizing(bounds,"M")
    ratio=round((bounds[2]-bounds[0])/(bounds[3]-bounds[1]),2)
    p.require(ratio==proof["inkAspectRatio"] and ratio>0,"automatic_aspect_changed")
    # Target sizing only; never certify measured factory fit.
    length=describe("C1717","M")["supplierDimensions"]["bodyLengthMm"]
    width=math.floor(min(target["selectedWidthMm"],ratio*(length-200))*100+1e-8)/100
    p.require(width>0,"automatic_print_fit_unavailable")
    lock={**print_box.FIXED,"placement_side":"front_center",
        "artwork_sha256":proof["artworkSha256"],"print_width_mm":width,
        "width_source":"explicit_design_width","ink_aspect_ratio":ratio}
    lock["lock_sha256"]=print_box.lock_digest(lock)
    return {"skillSha256":p.SKILL_SHA256,"garmentSku":"C1717",
        "artworkSha256":proof["artworkSha256"],"sourceSha256":proof["sourceSha256"],
        "storagePlacement":"front","placementLock":lock,"mockupSize":"M",
        "paletteSha256":admission.PALETTE_SHA,
        "roleColors":{**{f"{n:02d}":colors[0] for n in range(1,5)},
                      **{f"{n:02d}":colors[n-4] for n in range(5,13)}},
        "infographicSwatches":colors[1:9],"infographicSourceRoles":[1,5,6,7],
        "v61GalleryPolicy":p.V61_GALLERY_POLICY}
