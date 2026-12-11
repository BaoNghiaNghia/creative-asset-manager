"""Bounded tenant-local pre-admission inventory, not a render queue.

Use the same latest Native Master selector as CAM Muse. Never infer that
old gallery receipts share a physical print box or are independently QA
verified. This module has no writes and never issues a lease.
"""
from collections import Counter, defaultdict
import hashlib,json,re,os
from sqlalchemy import select
from fastapi import HTTPException

from . import policy as p
from .model import ImagePack
from app.modules.etsy_spy.model import (EtsySpyPicked as Picked,
    EtsySpyListingImage as Gallery, EtsySpyListingImageDeletion as Deleted)
from app.modules.processing.model import ProcessingJobModel as Job
from app.modules.etsy_spy.extraction import EXTRACTION_JOB_TYPE
from app.modules.muse_bridge.latest_artwork import choose, enabled

MAX_SCAN=100
MAX_HISTORY=64
MAX_GALLERY=260


def reviewed_front(db,tenant,listing,selected,rows):
    """Reuse exact accepted visual placement evidence; read only."""
    from app.modules.muse_bridge.model import CamMuseJob
    from app.modules.muse_bridge.native_placement_review import choose_matches, approved_unknown
    from app.modules.muse_bridge.workflow_contract import advisory_admitted
    _,unknown=choose_matches([r for r in rows if r.status=="completed"],selected.digest)
    if unknown is None or unknown.locator!=(selected.job_id,selected.asset_id):
        return False
    job=db.get(CamMuseJob,(tenant,listing))
    if (job is None or job.artwork_sha256!=selected.digest or not selected.source_url
        or job.product_image_url!=selected.source_url):
        return False
    return approved_unknown(unknown,selected.digest,selected.source_url,
                            (job.output_receipts or {}).get("visual_qa"),
                            source_advisory=advisory_admitted(job))


def preview_gallery_snapshot(rows):
    """Only legacy Extension previews; never adopt them as WD receipts."""
    if not rows or len(rows)>MAX_GALLERY:
        return None
    entries=[]
    for row in rows:
        if (row.garment_code!="C1717"
                or not re.fullmatch(r"sp-[a-f0-9]{40}",row.pack_id or "")
                or not re.fullmatch(r"sg-[a-f0-9]{40}",row.source_job_id or "")
                or type(row.slot) is not int or not 1<=row.slot<=13
                or type(row.native_width) is not int or type(row.native_height) is not int
                or not 256<=row.native_width==row.native_height<1600
                or not all(p.valid_sha(x) for x in (row.design_sha256,row.source_sha256,
                         row.output_sha256,row.thumbnail_sha256))):
            return None
        entries.append([row.pack_id,row.slot,row.garment_code,row.placement,
                        row.design_sha256,row.source_sha256,row.output_sha256,
                        row.thumbnail_sha256,row.native_width,row.native_height,row.source_job_id])
    raw=json.dumps(sorted(entries),separators=(",",":"),ensure_ascii=True).encode()
    return {"policy":"CAM_WD_PRESERVE_LEGACY_PREVIEWS_V1",
            "sha256":hashlib.sha256(raw).hexdigest(),"count":len(entries),
            "packIds":sorted({r.pack_id for r in rows})}


def empty_gallery_recovery_enabled():
    # Picked is the positive generation intent. Only completely empty
    # galleries may use this narrow recovery lane; never revive deleted bytes.
    return os.getenv("CAM_MUSE_EMPTY_GALLERY_RECOVERY_ENABLED", "true").strip().lower()=="true"


def historical_deletion_snapshot(db,tenant,listing,*,exclude_pack=None):
    q=select(Deleted.pack_id,Deleted.slot,Deleted.output_sha256).where(
        Deleted.tenant_id==tenant,Deleted.listing_key==listing)
    if exclude_pack is not None:q=q.where(Deleted.pack_id!=exclude_pack)
    rows=list(db.execute(q.order_by(Deleted.pack_id,Deleted.slot,Deleted.output_sha256)
                         .limit(MAX_GALLERY+1)))
    if not rows or len(rows)>MAX_GALLERY:
        return None
    if any(not re.fullmatch(r"sp-[a-f0-9]{40}",r.pack_id or "")
           or type(r.slot) is not int or not 1<=r.slot<=13
           or not p.valid_sha(r.output_sha256) for r in rows):
        return None
    entries=[list(r) for r in rows]
    raw=json.dumps(entries,separators=(",",":"),ensure_ascii=True).encode()
    return {"policy":"CAM_WD_EMPTY_GALLERY_RECOVERY_V1",
            "sha256":hashlib.sha256(raw).hexdigest(),"count":len(entries),
            "packIds":sorted({r.pack_id for r in rows})}


def inspect_worker_listing(db,tenant,listing):
    return inspect_listing(db,tenant,listing,allow_reviewed_unknown=True,allow_legacy_previews=True)


def inspect_listing(db,tenant,listing,*,allow_reviewed_unknown=False,allow_legacy_previews=False):
    if not p._LISTING.fullmatch(listing) or db.get(Picked,(tenant,listing)) is None:
        raise HTTPException(404,"image_candidate_not_found")
    rows=list(db.execute(select(Job.id,Job.status,Job.cancellation_requested,Job.payload_json)
        .where(Job.tenant_id==tenant,Job.entity_type=="etsy_listing",
            Job.entity_id==listing,Job.job_type==EXTRACTION_JOB_TYPE,
            Job.cancellation_requested.is_(False),Job.status!="failed")
        .order_by(Job.created_at.desc(),Job.id.desc()).limit(MAX_HISTORY+1)))
    item={"listingId":listing,"garmentSku":"C1717","claimAllowed":False,
          "sourceMetadataVerified":False,"originalBytesVerified":False,
          "placementLockVerified":False,"legacyDrainVerified":False,
          "reason":"NO_NATIVE_MASTER"}
    if not enabled():
        return {**item,"reason":"LATEST_ARTWORK_POLICY_DISABLED"}
    if len(rows)>MAX_HISTORY:
        return {**item,"reason":"ARTWORK_HISTORY_REQUIRES_RECONCILIATION"}
    selected=choose(rows)
    if selected is None: return item
    reviewed=(allow_reviewed_unknown and selected.state=="saved"
              and selected.position=="unknown" and reviewed_front(db,tenant,listing,selected,rows))
    if selected.state!="saved" or (selected.position!="front" and not reviewed):
        return {**item,"reason":"LATEST_MASTER_NOT_VERIFIED_FRONT",
                "latestState":selected.state}
    row=next((x for x in rows if x.id==selected.job_id),None)
    payload=row.payload_json if row and isinstance(row.payload_json,dict) else {}
    assets=payload.get("design_assets")
    exact=[a for a in assets if isinstance(a,dict) and a.get("id")==selected.asset_id
           and a.get("output_sha256")==selected.digest] if isinstance(assets,list) else []
    if len(exact)!=1:
        return {**item,"reason":"NATIVE_MASTER_DESCRIPTOR_INVALID"}
    asset=exact[0]
    from .admission import validate_selected_asset
    from types import SimpleNamespace
    source_sha=asset.get("source_sha256")
    try:
        p.require(p.valid_sha(source_sha),"source_sha_unverified")
        source=validate_selected_asset(selected,rows,
            SimpleNamespace(artwork_sha256=selected.digest,source_sha256=source_sha),
            reviewed_unknown=reviewed)
    except (p.Conflict,TypeError,ValueError):
        return {**item,"reason":"NATIVE_MASTER_DESCRIPTOR_UNVERIFIED"}
    item.update(sourceMetadataVerified=True,artworkSha256=source["artworkSha256"],
        sourceSha256=source["sourceSha256"],sourceJobId=source["jobId"],
        sourceAssetId=source["assetId"],
        **({"sourcePlacementEvidence":"existing_exact_visual_review"} if reviewed else {}))
    from .worker_driven import reserved,LITE_TYPE
    if reserved(db,tenant,listing):
        return {**item,"reason":"WORKER_DRIVEN_PACK_EXISTS"}
    if allow_legacy_previews and db.scalar(select(Job.id).where(
            Job.tenant_id==tenant,Job.entity_id==listing,Job.job_type==LITE_TYPE).limit(1)) is not None:
        return {**item,"reason":"LEGACY_LITE_PACK_EXISTS"}
    central=select(ImagePack.pack_id).where(
        ImagePack.tenant_id==tenant,ImagePack.listing_key==listing)
    if not allow_legacy_previews:
        central=central.where(ImagePack.garment_sku=="C1717",ImagePack.artwork_sha256==selected.digest)
    existing=db.scalar(central.limit(1))
    if existing is not None:
        return {**item,"reason":"CENTRAL_PACK_EXISTS","packId":existing}
    gallery=list(db.execute(select(Gallery.pack_id,Gallery.slot,Gallery.design_sha256,
        Gallery.source_sha256,Gallery.placement,Gallery.garment_code,
        Gallery.native_width,Gallery.native_height,Gallery.source_job_id,
        Gallery.output_sha256,Gallery.thumbnail_sha256)
        .where(Gallery.tenant_id==tenant,Gallery.listing_key==listing)
        .limit(MAX_GALLERY+1)))
    if len(gallery)>MAX_GALLERY:
        return {**item,"reason":"GALLERY_REQUIRES_RECONCILIATION"}
    deleted=db.scalar(select(Deleted.slot).where(Deleted.tenant_id==tenant,
        Deleted.listing_key==listing).limit(1))
    if deleted is not None:
        # A completely deleted legacy gallery with no existing WD/Lite/central
        # reservation may get a NEW pack, not a replay of deleted content.
        if allow_legacy_previews and empty_gallery_recovery_enabled() and not gallery:
            snapshot=historical_deletion_snapshot(db,tenant,listing)
            if snapshot is not None:
                return {**item,"reason":"NEW_PACK_AWAITING_SOURCE_PLAN_AND_FENCE",
                        "historicalDeletionSnapshot":snapshot,"missingRoles":list(range(1,14))}
        return {**item,"reason":"DELETION_REQUIRES_RECONCILIATION"}
    if gallery:
        snapshot=preview_gallery_snapshot(gallery) if allow_legacy_previews else None
        if snapshot is not None:
            return {**item,"reason":"NEW_PACK_AWAITING_SOURCE_PLAN_AND_FENCE",
                    "legacyPreviewSnapshot":snapshot,"missingRoles":list(range(1,14)),
                    "legacyReceiptsAreCentralVerified":False}
        groups=defaultdict(set)
        for g in gallery:
            if (g.garment_code=="C1717" and g.placement=="front"
                and g.design_sha256==selected.digest and g.source_sha256==source_sha
                and type(g.slot) is int and 1<=g.slot<=13):
                groups[g.pack_id].add(g.slot)
        return {**item,"reason":"EXISTING_GALLERY_REQUIRES_RECONCILIATION",
            "legacyCurrentPacks":[{"legacyPackId":key,"storedRoles":sorted(slots),
                "missingRoles":sorted(set(range(1,14))-slots)}
                for key,slots in sorted(groups.items())],
            "legacyReceiptsAreCentralVerified":False}
    return {**item,"reason":"NEW_PACK_AWAITING_SOURCE_PLAN_AND_FENCE",
            "missingRoles":list(range(1,14))}


def discover(db,tenant,after="",limit=50,*,worker_driven=False):
    p.require(type(limit) is int and 1<=limit<=MAX_SCAN,"invalid_candidate_limit")
    keys=list(db.scalars(select(Picked.listing_key).where(
        Picked.tenant_id==tenant,Picked.listing_key>after)
        .order_by(Picked.listing_key).limit(limit+1)))
    page=[]
    for listing in keys[:limit]:
        if not p._LISTING.fullmatch(listing):
            page.append({"reason":"INVALID_LISTING_ID","claimAllowed":False})
            continue
        from app.modules.etsy_spy.sms_listing_idea_lifecycle import render_blocked
        if render_blocked(db, tenant, listing):
            page.append({"listingId": listing, "garmentSku": "C1717",
                         "claimAllowed": False, "reason": "SMS_LISTING_IDEA_DISCARDED"})
            continue
        page.append(inspect_worker_listing(db,tenant,listing) if worker_driven else inspect_listing(db,tenant,listing))
    counts=dict(Counter(x["reason"] for x in page))
    return {"protocol":"CAM_IMAGE_CANDIDATE_DISCOVERY_V1","scanned":len(page),
        "reasonCounts":counts,"candidateItems":page,
        "nextAfter":keys[limit-1] if len(keys)>limit else None,
        "candidateOnly":True,"queueAuthoritative":False,"claimAllowed":False,
        "workerDrivenAdmissionView":worker_driven}


async def load_original(db,tenant,listing,expected_sha,*,allow_reviewed_unknown=False):
    item=inspect_listing(db,tenant,listing,allow_reviewed_unknown=allow_reviewed_unknown)
    if (item.get("sourceMetadataVerified") is not True
            or item.get("artworkSha256")!=expected_sha):
        raise HTTPException(409,"candidate_artwork_changed")
    from app.modules.muse_bridge.router import _read_original_artwork
    response=await _read_original_artwork(db,tenant,item["sourceJobId"],
        item["sourceAssetId"],expected_sha,"muse-image-native.png")
    import hashlib,io
    from PIL import Image,UnidentifiedImageError
    raw=response.body
    if (response.headers.get("X-CAM-Artwork-Variant")!="original"
        or response.media_type!="image/png" or hashlib.sha256(raw).hexdigest()!=expected_sha):
        raise HTTPException(409,"original_artwork_proof_invalid")
    try:
        with Image.open(io.BytesIO(raw)) as im:
            if im.format!="PNG" or im.width*im.height>40000000:
                raise ValueError("invalid native size")
            w,h=im.size
            im.verify()
    except (UnidentifiedImageError,OSError,ValueError,Image.DecompressionBombError):
        raise HTTPException(409,"original_artwork_png_invalid") from None
    # Artwork may change while the provider fetch is in progress. Never
    # publish a proof for an obsolete original or return the raw PNG here.
    fresh=inspect_listing(db,tenant,listing,allow_reviewed_unknown=allow_reviewed_unknown)
    if fresh.get("artworkSha256")!=expected_sha or fresh.get("sourceJobId")!=item["sourceJobId"]:
        raise HTTPException(409,"candidate_artwork_changed")
    return response,{**fresh,"originalBytesVerified":True,"nativeWidth":w,"nativeHeight":h,
            "originalByteCount":len(raw),"sourceVisualQaVerified":False,
            "proofScope":"SHA_BOUND_ORIGINAL_BYTES_ONLY"}


async def verify_original(db,tenant,listing,expected_sha):
    _,proof=await load_original(db,tenant,listing,expected_sha)
    return proof