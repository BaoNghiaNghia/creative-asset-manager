"""SMS-authoritative color references, display, and immutable worker color plans.

Catalog references are an authenticated SMS snapshot, not live target choices.
No photo is certified from a HEX or worker claim alone.
"""
from functools import lru_cache
import json
from pathlib import Path
from urllib.parse import urlsplit
from .sms_mockup_sync import catalog, digest, resolve_color, SHA
from .color_match_palette import ALGORITHM, SMS_C1717_COLORS

VERSION = "CAM_SMS_COLOR_MATCH_V3"
PLAN = "CAM_SMS_COLOR_PLAN_V1"
ASSIGN = "CAM_SMS_OPERATOR_COLOR_V1"
REF = Path(__file__).with_name("sms_color_reference.json")
BASE_IDS = {i: name for i, name, hx, configured in SMS_C1717_COLORS if configured and hx}

@lru_cache(maxsize=1)
def references():
    data=json.loads(REF.read_text(encoding="utf-8"))
    if data["schema"]!="CAM_SMS_COLOR_REFERENCE_V1":
        raise ValueError("sms_color_reference_schema")
    for sku,entry in data["garments"].items():
        known={c["name"].casefold():c for c in catalog()["garments"][sku]["colors"]}
        rows=entry["colors"]
        if len(rows)!=len(known) or len({c["name"].casefold() for c in rows})!=len(rows):
            raise ValueError("sms_color_reference_catalog_mismatch")
        for c in rows:
            expected=known[c["name"].casefold()]
            if (c.get("hex") or "").casefold()!=(expected.get("hex") or "").casefold():
                raise ValueError("sms_color_reference_hex_mismatch")
            u=c.get("referenceUrl")
            if u:
                v=urlsplit(u)
                if v.scheme!="https" or v.netloc!="storagesmsprod.blob.core.windows.net" or not v.path.startswith("/external-media/") or v.query or v.fragment:
                    raise ValueError("sms_color_reference_url_invalid")
    return data

def palette(sku):
    return references()["garments"][sku]["colors"]

def print_palette():
    allowed=set(references()["defaultPrintTemplate"]["colors"])
    return [c for c in palette("C1717") if c["name"] in allowed and c["hex"] and c["referenceUrl"]]

def base_metadata(raw):
    if not isinstance(raw,dict):return None
    data={k:v for k,v in raw.items() if k not in ("operator_assignment","extension_plan","picked_ten_plan")}
    return data or None

def revision(row):
    return digest(getattr(row,"sms_color_metadata",None))

def assignment(row):
    raw=getattr(row,"sms_color_metadata",None)
    x=raw.get("operator_assignment") if isinstance(raw,dict) else None
    if not isinstance(x,dict):return None
    try:
        canonical=make_assignment(row,x.get("color_name"))
    except (ValueError,TypeError):
        return None
    if x!=canonical:return None
    return canonical

def make_assignment(row,name):
    if row.slot not in (1,2,4,5,6,7,8,9,10) or not SHA.fullmatch(row.output_sha256) or not SHA.fullmatch(row.design_sha256):
        raise ValueError("color_assignment_identity_invalid")
    c=resolve_color(row.garment_code,name)
    return {"schema":ASSIGN,"garment_code":row.garment_code,"slot":row.slot,
            "design_sha256":row.design_sha256,"output_sha256":row.output_sha256,
            "color_name":c["name"],"color_hex":c["hex"],"color_source":"operator_verified"}

def set_assignment(row,name):
    x=make_assignment(row,name)
    row.sms_color_metadata={**(row.sms_color_metadata or {}),"operator_assignment":x}
    return x

def display(row):
    from .sms_mockup_sync import row_metadata
    from .garment_color_observation import row_observation
    from .extension_color_evidence import row_plan
    from .picked_colors import observed_plan
    m=assignment(row) or row_metadata(row) or observed_plan(row) or row_plan(row)
    o=row_observation(row)
    out={"name":None,"hex":None,"status":"review","revision":revision(row),"suggestions":[]}
    if row.slot in (3,13):
        return {**out,"status":"not_applicable"}
    refs={c["name"]:c for c in palette(row.garment_code)}
    if o:
        out["suggestions"]=[refs[v["name"]] for v in o.get("alternatives",[])
            if isinstance(v,dict) and v.get("name") in refs][:3]
    if m and m.get("color_name"):
        name=m["color_name"]
        status="verified" if m.get("color_source")=="operator_verified" else "planned"
        # CV is advisory: an uncertain measurement does not erase the planned color.
        if status!="verified" and o and o.get("status")=="candidate" and o.get("candidate_name")!=name:
            status="mismatch"
        return {**out,"name":name,"hex":m.get("color_hex"),"status":status}
    if o and o.get("status")=="candidate":
        return {**out,"name":o["candidate_name"],"hex":o["candidate_hex"],"status":"candidate"}
    return out

def role_colors(colors):
    if not isinstance(colors,list) or len(colors)!=9 or len(set(colors))!=9:
        raise ValueError("nine_distinct_sms_colors_required")
    return {**{str(i):colors[0] for i in range(1,5)},
            **{str(i):colors[i-4] for i in range(5,13)},"13":None}

def _eligible(match,sha):
    if not isinstance(match,dict) or match.get("version")!=ALGORITHM or match.get("output_sha256")!=sha:
        return []
    e=match.get("eligible_colors")
    if not isinstance(e,list) or len(e)>56 or any(not isinstance(x,str) for x in e):
        return []
    unsafe=match.get("unsafe_colors")
    if not isinstance(unsafe,list) or any(not isinstance(x,str) for x in unsafe):
        return []
    pool={c["name"] for c in print_palette()}
    return list(dict.fromkeys(BASE_IDS[x] for x in e if x in BASE_IDS and x not in unsafe and BASE_IDS[x] in pool))

def new_plan(artwork_sha,match):
    eligible=_eligible(match,artwork_sha)
    colors=print_palette()
    plan={"protocol":PLAN,"artworkSha256":artwork_sha,
          "paletteSnapshotSha256":digest(references()),
          "template":references()["defaultPrintTemplate"]["name"],
          "templateId":references()["defaultPrintTemplate"]["id"],
          "templateVersion":references()["defaultPrintTemplate"]["version"],
          "templateAuthority":"default_print_pool_not_target_assignment",
          "allowedColors":colors,"recommendedColors":eligible,
          "mode":"cam_locked" if len(eligible)>=9 else "needs_worker_selection",
          "roleColors":role_colors(eligible[:9]) if len(eligible)>=9 else None}
    return plan

def select_worker_plan(plan,colors):
    if not isinstance(plan,dict) or plan.get("protocol")!=PLAN or plan.get("mode")!="needs_worker_selection":
        raise ValueError("color_plan_already_locked")
    roles=role_colors(colors)
    if any(name not in {c["name"] for c in plan["allowedColors"]} for name in colors):
        raise ValueError("color_not_in_sms_plan")
    return {**plan,"mode":"worker_locked","roleColors":roles}

def check_role(plan,role,color):
    if not plan:return
    if plan.get("roleColors") is None:
        raise ValueError("image_color_plan_selection_required")
    if plan["roleColors"].get(str(role))!=color or str(role) not in plan["roleColors"]:
        raise ValueError("image_color_plan_mismatch")
