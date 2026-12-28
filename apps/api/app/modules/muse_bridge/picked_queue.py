"""Register missing Picked video jobs from CAM's authoritative source metadata.

The existing periodic queue recovery owns dispatch, not this helper.
No renderer calls, new extraction retries, QA verdicts or old job updates.
"""
from sqlalchemy import exists, select, func
from sqlalchemy.exc import IntegrityError
from app.modules.etsy_spy.garment_bundles import picked_garments
from app.modules.etsy_spy.model import EtsySpyPicked as Picked, EtsySpyListing as Listing
from .model import CamMuseJob
from . import latest_artwork

POLICY="CAM_VIDEO_PICKED_CONTINUOUS_V1"
LIMIT=100


def unregistered(tenant):
    present=exists(select(CamMuseJob.listing_key).where(
        CamMuseJob.tenant_id==tenant,CamMuseJob.listing_key==Picked.listing_key))
    return select(Picked).where(Picked.tenant_id==tenant,~present)


def enroll(db,tenant,now,limit=LIMIT):
    result={"newPickedVideoJobs":0,"newPickedSourceReviewJobs":0,
            "newPickedMissingSourceJobs":0,"unregisteredPickedListings":0}
    # A missing original remains visible as missing_source. Only the exact
    # authoritative saved generation can enter a genuine artwork review.
    # Do not infer the original from a gallery, thumbnail or old video.
    rows=list(db.scalars(unregistered(tenant).order_by(
        Picked.picked_at,Picked.listing_key).limit(limit)))
    selected=latest_artwork.load(db,tenant,[r.listing_key for r in rows])
    for pick in rows:
        key=pick.listing_key
        if not isinstance(key,str) or not key.isascii() or not key.isdigit() or not 5<=len(key)<=20:
            continue
        listing=db.scalar(select(Listing).where(Listing.tenant_id==tenant,
            Listing.listing_key==key).order_by(Listing.observed_at.desc().nullslast(),
                Listing.updated_at.desc().nullslast(),Listing.agent_id,
                Listing.source_session_id,Listing.keyword).limit(1))
        if listing is None or not listing.title:
            continue
        original=selected.get(key)
        ready=bool(original and original.state=="saved" and original.source_url
                   and original.position in ("front","unknown"))
        state="qa_hold" if ready else "missing_source"
        first_sku=picked_garments(pick)[0]
        receipts={latest_artwork.CURRENT:latest_artwork.revision_marker(
            original,None,now)} if ready else {}
        if first_sku!="C1717":
            receipts["activeGarment"]=first_sku
        data={"tenant_id":tenant,"listing_key":key,"picked_at":pick.picked_at,
              "title":listing.title,"keyword":listing.keyword,
              "status":state,"source_state":state,"attempts":0,
              "artwork_sha256":original.digest if ready else None,
              "product_image_url":original.source_url if ready else None,
              "artwork_asset_path":None,"created_at":now,"updated_at":now,
              "output_receipts":receipts}
        # Only insert; concurrent Windows sync may win. No overwrite of a
        # real job, prior QA/holds or receipts. FK protects against unpick.
        try:
            with db.begin_nested():
                db.add(CamMuseJob(**data))
                db.flush()
        except IntegrityError:
            if db.get(CamMuseJob,(tenant,key)) is None and db.get(Picked,(tenant,key)) is not None:
                raise
            continue
        result["newPickedVideoJobs"]+=1
        result["newPickedSourceReviewJobs" if ready else "newPickedMissingSourceJobs"]+=1
    result["unregisteredPickedListings"]=int(db.scalar(select(func.count()).select_from(
        unregistered(tenant).subquery())) or 0)
    return result