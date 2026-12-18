"""SHA-bound garment colour observation, independent of planned/SMS colour.

A photographic swatch is not a certified manufacturer dye. CV candidates are
review evidence, never automatic SMS colour assignments. Ambiguous regions,
macro crops, backgrounds and close catalogue shades are allowed to abstain.
"""
from __future__ import annotations

import hashlib
import io
import re
from functools import lru_cache

from .sms_mockup_sync import catalog, digest, resolve_color, SHA

SCHEMA = "CAM_GARMENT_COLOR_OBSERVATION_V2"
METHOD = "bilateral_fabric_patch_lab_v1"
MAX_BYTES = 32 * 1024 * 1024
SOURCES = {"original", "thumbnail"}


def _rgb_to_lab(rgb):
    import numpy as np
    # Standard sRGB/D65 CIELAB conversion; no neural weights or external calls.
    linear=np.where(rgb<=.04045,rgb/12.92,((rgb+.055)/1.055)**2.4)
    xyz=linear @ np.array([[.4124564,.2126729,.0193339],
                           [.3575761,.7151522,.1191920],
                           [.1804375,.0721750,.9503041]])
    x=xyz/np.array([.95047,1.,1.08883])
    delta=6/29
    f=np.where(x>delta**3,np.cbrt(x),x/(3*delta**2)+4/29)
    return np.stack((116*f[...,1]-16,500*(f[...,0]-f[...,1]),
                     200*(f[...,1]-f[...,2])),axis=-1)


def _lab_to_rgb(lab):
    import numpy as np
    fy=(lab[0]+16)/116
    f=np.array([fy+lab[1]/500,fy,fy-lab[2]/200])
    delta=6/29
    xyz=np.where(f>delta,f**3,3*delta**2*(f-4/29))*np.array([.95047,1.,1.08883])
    lin=xyz @ np.array([[3.2404542,-.9692660,.0556434],
                        [-1.5371385,1.8760108,-.2040259],
                        [-.4985314,.0415560,1.0572252]])
    return np.clip(np.where(lin<=.0031308,12.92*lin,1.055*np.maximum(lin,0)**(1/2.4)-.055),0,1)


@lru_cache(maxsize=8)
def _palette(sku):
    import numpy as np
    colors = [c for c in catalog()["garments"][sku]["colors"]
              if isinstance(c.get("hex"),str) and re.fullmatch(r"#[0-9a-fA-F]{6}",c["hex"])]
    if len(colors)<3:raise ValueError("insufficient_palette_swatches")
    rgb = np.array([[int(c["hex"].lstrip("#")[i:i+2],16) for i in (0,2,4)]
                    for c in colors], dtype=np.float32) / 255
    lab = _rgb_to_lab(rgb)
    return colors, lab


def _distance(a, b):
    import numpy as np
    # Lower the influence of lighting on L*, but retain hue/chroma differences.
    return np.sqrt(np.sum(((a-b)*np.array([.78,1.,1.]))**2,axis=-1))


def _base(sku, slot, image_sha, input_sha, source):
    if (sku not in catalog()["garments"] or not isinstance(slot,int)
            or not 1<=slot<=13 or source not in SOURCES
            or not isinstance(image_sha,str) or not SHA.fullmatch(image_sha)
            or not isinstance(input_sha,str) or not SHA.fullmatch(input_sha)
            or (source=="original" and image_sha!=input_sha)):
        raise ValueError("invalid_color_observation_identity")
    return {"schema":SCHEMA,"method":METHOD,"garment_code":sku,"slot":slot,
            "output_sha256":image_sha,"input_sha256":input_sha,"input_source":source,
            "palette_sha256":digest(catalog()),"status":"review",
            "candidate_name":None,"candidate_hex":None,"observed_hex":None,
            "confidence":0.0,"alternatives":[],"reason":"insufficient_fabric_evidence",
            "sms_verified":False}


def observe(png, *, sku, slot, image_sha, input_sha, source="original"):
    """Read verified bytes; return evidence or abstain, never guess from slot."""
    out=_base(sku,slot,image_sha,input_sha,source)
    if not isinstance(png,bytes) or not 0<len(png)<=MAX_BYTES or hashlib.sha256(png).hexdigest()!=input_sha:
        raise ValueError("color_observation_input_sha_mismatch")
    if slot in (3,13):
        return {**out,"status":"not_applicable","reason":"infographic"}
    import numpy as np
    from PIL import Image,ImageOps
    with Image.open(io.BytesIO(png)) as im:
        if im.width<120 or im.height<120 or im.width*im.height>8192**2:
            return {**out,"reason":"unsupported_image_dimensions"}
        im=ImageOps.exif_transpose(im).convert("RGBA")
        im.thumbnail((288,288))
        rgba=np.asarray(im)
    h,w=rgba.shape[:2]
    rgb=rgba[:,:,:3].astype(np.float32)/255
    lab=_rgb_to_lab(rgb)
    alpha=rgba[:,:,3]
    # Adjacent central-torso patches, away from the typical chest print,
    # neck/face and trousers. These are geometric priors, not a semantic mask.
    centers=[(x,y) for y in (.22,.34,.46,.58,.70)
             for x in (.25,.34,.66,.75)]
    def sample(x,y,r=.036):
        x1,x2=int((x-r)*w),int((x+r)*w)
        y1,y2=int((y-r)*h),int((y+r)*h)
        a=alpha[y1:y2,x1:x2]
        if a.size<25 or np.mean(a>=250)<.98:return None
        a=lab[y1:y2,x1:x2].reshape(-1,3)
        m=np.median(a,axis=0)
        spread=float(np.quantile(_distance(a,m),.8))
        return m,spread
    edges=[p[0] for x in (.06,.94) for y in (.22,.40,.58,.76)
           if (p:=sample(x,y)) is not None and p[1]<=11]
    patches=[]
    for x,y in centers:
        p=sample(x,y)
        if p is None or p[1]>11:continue
        m,spread=p
        if m[0]<8:continue
        # Reject strongly background-like interior patches, including walls.
        edge_hits=sum(float(_distance(m,e))<6 for e in edges)
        if edge_hits>=3:continue
        patches.append((x,y,m,spread))
    if len(patches)<4:
        return {**out,"reason":"too_few_uniform_fabric_patches","sample_count":len(patches)}
    points=np.array([p[2] for p in patches])
    groups=[]
    for seed in points:
        mask=_distance(points,seed)<=11
        members=[p for p,ok in zip(patches,mask) if ok]
        sides=len({p[0]<.5 for p in members})
        levels=len({p[1] for p in members})
        # Both garment sides are mandatory; reward vertical coverage.
        if len(members)<4 or sides!=2 or levels<2:continue
        median=np.median(points[mask],axis=0)
        score=len(members)+.35*levels-.10*float(np.median(_distance(points[mask],median)))
        groups.append((score,mask,median))
    if not groups:
        return {**out,"reason":"no_bilateral_fabric_consensus","sample_count":len(patches)}
    groups.sort(key=lambda g:g[0],reverse=True)
    _,mask,m=groups[0]
    support=int(mask.sum())
    competitors=[g for g in groups[1:] if float(_distance(m,g[2]))>18
                 and int(g[1].sum())>=support-1]
    dispersion=float(np.quantile(_distance(points[mask],m),.8))
    # Report the measured colour separately from the nearest catalogue swatch.
    measured=_lab_to_rgb(m)
    measured_hex="#"+"".join(f"{int(round(float(np.clip(v,0,1))*255)):02X}" for v in measured)
    colors, labs=_palette(sku)
    ds=_distance(labs,m)
    order=np.argsort(ds)[:3]
    alternatives=[{"name":colors[i]["name"],"hex":colors[i]["hex"],
                   "distance":round(float(ds[i]),2)} for i in order]
    best,second=alternatives[:2]
    margin=second["distance"]-best["distance"]
    # Confidence is an evidence-quality score, NOT a calibrated probability.
    strength=min(1.,support/9)*min(1.,support/max(1,len(patches))/.65)
    quality=max(0.,1.-dispersion/18)*max(0.,1.-best["distance"]/27)
    confidence=round(float(min(.95,.40*strength+.35*quality+.25*min(1.,max(0.,margin)/9))),3)
    out.update(observed_hex=measured_hex,alternatives=alternatives,
               sample_count=len(patches),support_count=support,
               dispersion=round(dispersion,2),margin=round(margin,2),
               confidence=confidence)
    if slot==2:
        out["reason"]="macro_crop_requires_review"
    elif competitors:
        out["reason"]="multiple_plausible_fabric_regions"
    elif support<5 or support/len(patches)<.43 or dispersion>9:
        out["reason"]="weak_fabric_consensus"
    elif best["distance"]>15 or margin<3.5 or confidence<.68:
        out["reason"]="ambiguous_catalogue_shade"
    else:
        out.update(status="candidate",candidate_name=best["name"],
                   candidate_hex=best["hex"],reason="bilateral_fabric_consensus")
    return out


def safe_observe(png, *, sku, slot, image_sha, input_sha=None, source="original"):
    """Optional enrichment must never block a valid image upload."""
    try:
        return observe(png,sku=sku,slot=slot,image_sha=image_sha,
                       input_sha=input_sha or image_sha,source=source)
    except Exception:
        return None


def row_observation(row):
    """Expose only evidence bound to the exact current saved image."""
    v=getattr(row,"garment_color_observation",None)
    if not isinstance(v,dict):return None
    if (v.get("schema")!=SCHEMA or v.get("method")!=METHOD or
        (v.get("palette_sha256")!=digest(catalog()) and not
         (row.garment_code in ("C1717","G500","G180") and
          v.get("palette_sha256")=="ea073469511464943a10a911825ab733ab62342aee6ddcc897e38e2745b2b89e")) or
        v.get("garment_code")!=row.garment_code or v.get("slot")!=row.slot or
        v.get("output_sha256")!=row.output_sha256 or
        v.get("sms_verified") is not False):return None
    src=v.get("input_source")
    if src not in SOURCES or v.get("input_sha256")!=(row.output_sha256 if src=="original" else row.thumbnail_sha256):
        return None
    if v.get("status") not in ("candidate","review","not_applicable"):return None
    if row.slot == 3:
        return {**_base(row.garment_code, row.slot, row.output_sha256, v["input_sha256"], src),
                "status": "not_applicable", "reason": "infographic"}
    if v["status"]=="candidate":
        try:
            if resolve_color(row.garment_code,v.get("candidate_name"))["hex"]!=v.get("candidate_hex"):return None
        except ValueError:return None
    return v


def sms_color_advisory(observation, planned):
    """A colour candidate never grants the right to assign an SMS variant."""
    if not observation:
        return "observation_missing"
    if observation["status"]=="not_applicable":
        return "not_applicable"
    if planned and planned.get("color_source")=="operator_verified":
        return "operator_verified"
    if observation["status"]!="candidate":
        return "observation_review"
    if not planned:
        return "candidate_requires_verification"
    return ("plan_matches_observation" if planned.get("color_name")==observation["candidate_name"]
            else "plan_color_mismatch")


def sms_allowed(photo):
    """New evidence can veto a planned colour, not manufacture verified metadata.

    Legacy metadata without an observation preserves the existing operator review
    behaviour. New candidates alone never become exact variant names.
    """
    m=photo.get("metadata")
    if not m:return False
    if m.get("color_source")=="operator_verified":return True
    obs=photo.get("color_observation")
    return not obs or sms_color_advisory(obs,m)=="plan_matches_observation"
