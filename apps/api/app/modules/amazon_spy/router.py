"""Tenant-isolated CAM Cloud API router for the Amazon Spy workspace."""
from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.encoders import jsonable_encoder
from sqlalchemy import and_, asc, desc, func, not_, or_, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.modules.authorization.principal import CurrentPrincipal, require_permission
from app.modules.etsy_spy.extraction import eligible_extraction_enabled, lock_extraction_queue
from .eligibility import amazon_eligible_sql_conditions
from .model import (
    AmazonSpyAgent,
    AmazonSpyBlacklist,
    AmazonSpyKeyword,
    AmazonSpyLater,
    AmazonSpyListing,
    AmazonSpyPicked,
    AmazonSpySession,
    utcnow,
)
from app.modules.etsy_spy.tiktok_skill import (
    cancel_for_unpick as cancel_tiktok_skill_on_unpick,
    queue_on_pick as queue_tiktok_skill_on_pick,
)
from .redesign_bridge import (
    asin_to_redesign_key,
    cancel_amazon_unpicked_redesign,
    enqueue_amazon_picked_redesign,
    project_amazon_picked_redesign,
    virtual_listing_for_amazon,
)
from .service import (
    MAX_BATCH_BYTES,
    MAX_INVENTORY_BYTES,
    authenticate_amazon_agent,
    clean_asin,
    clean_text,
    create_amazon_agent,
    freshness,
    ingest_sync_batch,
    reconcile_listing_inventory,
    rotate_amazon_agent_token,
    verified_amazon_image_url,
)

router = APIRouter(prefix="/api/v1/amazon-spy", tags=["amazon-spy"])
READ = require_permission("etsy_spy.read")
MANAGE = require_permission("etsy_spy.manage")


async def _bounded_json(request: Request, limit_bytes: int) -> dict[str, Any]:
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > limit_bytes:
            raise HTTPException(413, "Request payload exceeds size limit")
    try:
        parsed = json.loads(data or b"{}")
    except (ValueError, UnicodeDecodeError) as exc:
        raise HTTPException(422, "Valid JSON object required") from exc
    if not isinstance(parsed, dict):
        raise HTTPException(422, "Valid JSON object required")
    return parsed


def _blacklist_phrases(db: Session, tenant_id: str) -> list[str]:
    return list(
        db.scalars(
            select(AmazonSpyBlacklist.phrase)
            .where(AmazonSpyBlacklist.tenant_id == tenant_id)
            .order_by(AmazonSpyBlacklist.phrase.asc())
        )
    )


def _blacklist_exclusion_condition(phrases: list[str]):
    tokens = [phrase.strip().lower() for phrase in phrases if phrase and phrase.strip()]
    if not tokens:
        return None
    haystack = func.lower(
        func.coalesce(AmazonSpyListing.title, "")
        + "\n"
        + func.coalesce(AmazonSpyListing.design_phrase, "")
        + "\n"
        + func.coalesce(AmazonSpyListing.brand_name, "")
        + "\n"
        + func.coalesce(AmazonSpyListing.keyword, "")
    )
    return not_(or_(*(haystack.like(f"%{token}%") for token in tokens)))


def _state_predicates(tenant_id: str, state: str, phrases: list[str]) -> list[Any]:
    picked_exists = (
        select(AmazonSpyPicked.listing_key)
        .where(
            AmazonSpyPicked.tenant_id == tenant_id,
            AmazonSpyPicked.listing_key == AmazonSpyListing.listing_key,
        )
        .correlate(AmazonSpyListing)
        .exists()
    )
    later_exists = (
        select(AmazonSpyLater.listing_key)
        .where(
            AmazonSpyLater.tenant_id == tenant_id,
            AmazonSpyLater.listing_key == AmazonSpyListing.listing_key,
        )
        .correlate(AmazonSpyListing)
        .exists()
    )

    preds: list[Any] = [AmazonSpyListing.tenant_id == tenant_id]
    if state == "picked":
        preds.append(picked_exists)
        return preds

    preds.append(AmazonSpyListing.is_current.is_(True))
    preds.append(~AmazonSpyListing.title.ilike("%custom%"))
    bl_cond = _blacklist_exclusion_condition(phrases)
    if bl_cond is not None:
        preds.append(bl_cond)

    if state == "later":
        preds.append(not_(picked_exists))
        preds.append(or_(later_exists, AmazonSpyListing.qualification_bucket == "later"))
    else:
        preds.append(not_(picked_exists))
        preds.append(not_(later_exists))
        preds.extend(amazon_eligible_sql_conditions())
    return preds


def _serialize_listing(
    row: AmazonSpyListing,
    *,
    picked_row: AmazonSpyPicked | None = None,
    later_row: AmazonSpyLater | None = None,
    redesign_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    meta = row.metadata_json if isinstance(row.metadata_json, dict) else {}
    rep_asin = row.representative_asin or row.listing_key
    item: dict[str, Any] = {
        "marketplace": "amazon",
        "listingKey": row.listing_key,
        "representativeAsin": rep_asin,
        "sessionId": row.source_session_id,
        "keyword": row.keyword,
        "sourceKind": row.source_kind,
        "pageTitle": row.title,
        "designPhrase": row.design_phrase,
        "apparelType": row.apparel_type or "T-Shirt",
        "fulfillmentClass": row.fulfillment_class or "FBM_POD",
        "brandName": row.brand_name,
        "sellerName": row.seller_name,
        "merchantId": row.merchant_id,
        "url": row.url or f"https://www.amazon.com/dp/{rep_asin}",
        "sourceShopUrl": row.source_shop_url,
        "fullImageUrl": verified_amazon_image_url(row.full_image_url)
        or next(
            (
                verified_amazon_image_url(u)
                for u in (meta.get("imageUrls") if isinstance(meta.get("imageUrls"), list) else [])
                if verified_amazon_image_url(u)
            ),
            None,
        )
        or verified_amazon_image_url(row.thumbnail_url),
        "thumbnailUrl": verified_amazon_image_url(row.thumbnail_url)
        or verified_amazon_image_url(row.full_image_url)
        or next(
            (
                verified_amazon_image_url(u)
                for u in (meta.get("imageUrls") if isinstance(meta.get("imageUrls"), list) else [])
                if verified_amazon_image_url(u)
            ),
            None,
        ),
        "searchBadge": row.search_badge,
        "bestseller": bool(row.bestseller),
        "priceUsd": row.price_usd,
        "boughtPastMonth": row.bought_past_month,
        "bsrClothing": row.bsr_clothing,
        "bsrSub": row.bsr_sub,
        "bsrSubCategory": row.bsr_sub_category,
        "dateFirstAvailable": row.date_first_available,
        "daysOnMarket": row.days_on_market,
        "rating": row.rating,
        "itemReviews": row.item_reviews,
        "demandScore": row.demand_score,
        "qualificationBucket": row.qualification_bucket or "eligible",
        "eligibilityGate": row.eligibility_gate,
        "eligibilityLabel": row.eligibility_label,
        "occasionLane": row.occasion_lane or "evergreen",
        "tmKey": row.tm_key,
        "tmRisk": row.tm_risk or "clear",
        "occurrences": row.occurrences,
        "keywordCount": row.keyword_count,
        "variationCount": row.variation_count,
        "scoreReasons": meta.get("scoreReasons", []),
        "keywordAliases": meta.get("keywordAliases", []),
        "keywordSms": meta.get("keywordSms", []),
        "keywordSmsStatus": meta.get("keywordSmsStatus", "ready"),
        "picked": picked_row is not None,
        "pickedAt": picked_row.picked_at if picked_row is not None else None,
        "later": picked_row is None and (later_row is not None or row.qualification_bucket == "later"),
        "laterManual": later_row is not None,
        "laterReason": later_row.reason if later_row is not None else None,
        "observedAt": row.observed_at,
        "updatedAt": row.updated_at,
    }
    if redesign_info is not None:
        item.update(redesign_info)
    return item


@router.get("/agents/{agent_id}/blacklist")
def agent_pull_blacklist(
    agent_id: str,
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    agent = authenticate_amazon_agent(db, agent_id, authorization)
    phrases = _blacklist_phrases(db, agent.tenant_id)
    return {"ok": True, "phrases": phrases}


@router.post("/agents/{agent_id}/heartbeat")
async def agent_heartbeat(
    agent_id: str,
    request: Request,
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    agent = authenticate_amazon_agent(db, agent_id, authorization)
    body = await _bounded_json(request, 8192)
    now = utcnow()
    agent.last_seen_at = now
    if body.get("machine_label"):
        agent.machine_label = clean_text(body.get("machine_label"), 100)
    if body.get("local_api_version"):
        agent.local_api_version = clean_text(body.get("local_api_version"), 40)
    if body.get("extension_version"):
        agent.extension_version = clean_text(body.get("extension_version"), 40)
    agent.last_error = None
    db.commit()
    return {"ok": True, "agent_id": agent.id, "seen_at": now.isoformat()}


@router.post("/agents/{agent_id}/sync")
async def agent_sync_batch(
    agent_id: str,
    request: Request,
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    agent = authenticate_amazon_agent(db, agent_id, authorization)
    payload = await _bounded_json(request, MAX_BATCH_BYTES)
    return await run_in_threadpool(ingest_sync_batch, db, agent, payload)


@router.post("/agents/{agent_id}/listing-inventory")
async def agent_reconcile_inventory(
    agent_id: str,
    request: Request,
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    agent = authenticate_amazon_agent(db, agent_id, authorization)
    payload = await _bounded_json(request, MAX_INVENTORY_BYTES)
    return await run_in_threadpool(reconcile_listing_inventory, db, agent, payload)


@router.get("/summary")
def read_summary(
    response: Response,
    principal: CurrentPrincipal = Depends(READ),
    db: Session = Depends(get_db),
):
    response.headers["Cache-Control"] = "private, no-store"
    tenant = principal.active_tenant_id
    fresh = freshness(db, tenant)
    phrases = _blacklist_phrases(db, tenant)

    eligible_preds = _state_predicates(tenant, "eligible", phrases)
    picked_preds = _state_predicates(tenant, "picked", phrases)
    later_preds = _state_predicates(tenant, "later", phrases)

    eligible_count = int(
        db.scalar(select(func.count(AmazonSpyListing.listing_key)).where(*eligible_preds)) or 0
    )
    merch_count = int(
        db.scalar(
            select(func.count(AmazonSpyListing.listing_key)).where(
                *eligible_preds, AmazonSpyListing.fulfillment_class == "MERCH_ON_DEMAND"
            )
        )
        or 0
    )
    pod_3p_count = max(0, eligible_count - merch_count)
    picked_count = int(
        db.scalar(select(func.count(AmazonSpyListing.listing_key)).where(*picked_preds)) or 0
    )
    later_count = int(
        db.scalar(select(func.count(AmazonSpyListing.listing_key)).where(*later_preds)) or 0
    )
    keywords_count = int(
        db.scalar(
            select(func.count(func.distinct(AmazonSpyKeyword.keyword))).where(
                AmazonSpyKeyword.tenant_id == tenant
            )
        )
        or 0
    )
    sessions_count = int(
        db.scalar(
            select(func.count(AmazonSpySession.source_session_id)).where(
                AmazonSpySession.tenant_id == tenant
            )
        )
        or 0
    )

    occasions: list[dict[str, Any]] = []
    for lane, cnt in db.execute(
        select(
            func.coalesce(AmazonSpyListing.occasion_lane, "evergreen").label("lane"),
            func.count(AmazonSpyListing.listing_key).label("cnt"),
        )
        .where(*eligible_preds)
        .group_by("lane")
        .order_by(desc("cnt"), asc("lane"))
    ):
        occasions.append({"key": str(lane), "count": int(cnt)})

    return jsonable_encoder(
        {
            **fresh,
            "marketplace": "amazon",
            "eligible": eligible_count,
            "listings": eligible_count,
            "picked": picked_count,
            "later": later_count,
            "blacklist": len(phrases),
            "keywords": keywords_count,
            "sessions": sessions_count,
            "merch_count": merch_count,
            "pod_3p_count": pod_3p_count,
            "occasions": occasions,
        }
    )


@router.get("/listings")
def list_amazon_listings(
    response: Response,
    state: str = Query("eligible", pattern="^(eligible|picked|later)$"),
    q: str = Query("", max_length=160),
    occasion: str = Query("all", max_length=64),
    fulfillment: str = Query("all", max_length=40),
    source: str = Query("all", pattern="^(all|search|shop)$"),
    sort: str = Query(
        "demandScore",
        pattern="^(demandScore|boughtPastMonth|bsrClothing|daysOnMarket|observedAt|priceUsd|pickedAt)$",
    ),
    direction: str = Query("desc", pattern="^(asc|desc)$"),
    page: int = Query(1, ge=1, le=5000),
    page_size: int = Query(100, ge=10, le=500),
    principal: CurrentPrincipal = Depends(READ),
    db: Session = Depends(get_db),
):
    response.headers["Cache-Control"] = "private, no-store"
    tenant = principal.active_tenant_id
    phrases = _blacklist_phrases(db, tenant)
    preds = _state_predicates(tenant, state, phrases)

    search_q = q.strip()
    if search_q:
        like_q = f"%{search_q}%"
        upper_q = search_q.upper()
        preds.append(
            or_(
                AmazonSpyListing.listing_key == upper_q,
                AmazonSpyListing.representative_asin == upper_q,
                AmazonSpyListing.title.ilike(like_q),
                AmazonSpyListing.design_phrase.ilike(like_q),
                AmazonSpyListing.brand_name.ilike(like_q),
                AmazonSpyListing.seller_name.ilike(like_q),
                AmazonSpyListing.keyword.ilike(like_q),
            )
        )

    if occasion and occasion != "all":
        preds.append(func.coalesce(AmazonSpyListing.occasion_lane, "evergreen") == occasion)

    if fulfillment and fulfillment != "all":
        if fulfillment == "3P_ALL":
            preds.append(AmazonSpyListing.fulfillment_class.in_(("FBA_3P", "FBM_POD")))
        else:
            preds.append(AmazonSpyListing.fulfillment_class == fulfillment)

    if source in ("search", "shop"):
        preds.append(AmazonSpyListing.source_kind == source)

    total = int(
        db.scalar(select(func.count(AmazonSpyListing.listing_key)).where(*preds)) or 0
    )

    dir_fn = asc if direction == "asc" else desc
    sort_columns = {
        "demandScore": AmazonSpyListing.demand_score,
        "boughtPastMonth": AmazonSpyListing.bought_past_month,
        "bsrClothing": AmazonSpyListing.bsr_clothing,
        "daysOnMarket": AmazonSpyListing.days_on_market,
        "observedAt": AmazonSpyListing.observed_at,
        "priceUsd": AmazonSpyListing.price_usd,
    }

    stmt = select(AmazonSpyListing).where(*preds)
    if state == "picked" and sort == "pickedAt":
        stmt = stmt.join(
            AmazonSpyPicked,
            and_(
                AmazonSpyPicked.tenant_id == AmazonSpyListing.tenant_id,
                AmazonSpyPicked.listing_key == AmazonSpyListing.listing_key,
            ),
        ).order_by(dir_fn(AmazonSpyPicked.picked_at), AmazonSpyListing.listing_key.asc())
    else:
        col = sort_columns.get(sort, AmazonSpyListing.demand_score)
        stmt = stmt.order_by(
            col.is_(None),
            dir_fn(col),
            desc(AmazonSpyListing.demand_score),
            AmazonSpyListing.listing_key.asc(),
        )

    rows = list(db.scalars(stmt.offset((page - 1) * page_size).limit(page_size)))
    row_keys = {r.listing_key for r in rows}

    picked_map: dict[str, AmazonSpyPicked] = {}
    later_map: dict[str, AmazonSpyLater] = {}
    if row_keys:
        picked_map = {
            p.listing_key: p
            for p in db.scalars(
                select(AmazonSpyPicked).where(
                    AmazonSpyPicked.tenant_id == tenant,
                    AmazonSpyPicked.listing_key.in_(row_keys),
                )
            )
        }
        later_map = {
            l_item.listing_key: l_item
            for l_item in db.scalars(
                select(AmazonSpyLater).where(
                    AmazonSpyLater.tenant_id == tenant,
                    AmazonSpyLater.listing_key.in_(row_keys),
                )
            )
        }

    redesign_map: dict[str, dict[str, Any]] = {}
    if state == "picked" and picked_map:
        redesign_map = project_amazon_picked_redesign(
            db,
            tenant,
            {asin: p.redesign_listing_key for asin, p in picked_map.items()},
        )
    elif state in ("eligible", "later") and row_keys:
        redesign_map = project_amazon_picked_redesign(
            db,
            tenant,
            {asin: asin_to_redesign_key(asin) for asin in row_keys},
            default_unqueued_status="not_queued" if eligible_extraction_enabled() else "disabled",
        )

    items = [
        _serialize_listing(
            r,
            picked_row=picked_map.get(r.listing_key),
            later_row=later_map.get(r.listing_key),
            redesign_info=redesign_map.get(r.listing_key),
        )
        for r in rows
    ]
    return jsonable_encoder(
        {
            "items": items,
            "total": total,
            "page": page,
            "page_size": page_size,
            **freshness(db, tenant),
        }
    )


def _apply_pick_decision(
    db: Session,
    tenant_id: str,
    listing_keys: list[str],
    picked: bool,
) -> dict[str, Any]:
    lock_extraction_queue(db, tenant_id)
    now = utcnow()
    updated_keys: list[str] = []
    queued_jobs = 0

    for asin in listing_keys:
        existing = db.get(AmazonSpyPicked, (tenant_id, asin))
        if picked:
            listing = db.get(AmazonSpyListing, (tenant_id, asin))
            if listing is None:
                if len(listing_keys) == 1:
                    raise HTTPException(404, "Amazon listing not found")
                continue
            if isinstance(listing.metadata_json, dict) and listing.metadata_json.get("cloudUnpicked"):
                cleaned_meta = dict(listing.metadata_json)
                cleaned_meta.pop("cloudUnpicked", None)
                listing.metadata_json = cleaned_meta
            picked_at = existing.picked_at if existing is not None else now
            redesign_key, job = enqueue_amazon_picked_redesign(db, tenant_id, listing, picked_at)
            if existing is None:
                existing = AmazonSpyPicked(
                    tenant_id=tenant_id,
                    listing_key=asin,
                    redesign_listing_key=redesign_key,
                    picked_at=picked_at,
                )
                db.add(existing)
            later_row = db.get(AmazonSpyLater, (tenant_id, asin))
            if later_row is not None:
                db.delete(later_row)
            v_listing = virtual_listing_for_amazon(listing, redesign_key)
            queue_tiktok_skill_on_pick(
                db, tenant_id, v_listing, picked_at, automatic=True  # type: ignore[arg-type]
            )
            if job is not None:
                queued_jobs += 1
            updated_keys.append(asin)
        else:
            if existing is not None:
                db.delete(existing)
            listing = db.get(AmazonSpyListing, (tenant_id, asin))
            if listing is not None:
                if listing.qualification_bucket == "picked":
                    listing.qualification_bucket = "eligible"
                meta = dict(listing.metadata_json) if isinstance(listing.metadata_json, dict) else {}
                if meta.get("extensionPickSynced"):
                    meta["cloudUnpicked"] = True
                    listing.metadata_json = meta
            cancel_amazon_unpicked_redesign(db, tenant_id, asin)
            cancel_tiktok_skill_on_unpick(db, tenant_id, asin_to_redesign_key(asin))
            updated_keys.append(asin)

    db.commit()
    return {
        "ok": True,
        "picked": picked,
        "listingKeys": updated_keys,
        "count": len(updated_keys),
        "redesignQueued": queued_jobs,
    }


@router.put("/listings/{listing_key}/pick")
async def set_amazon_listing_pick(
    listing_key: str,
    request: Request,
    principal: CurrentPrincipal = Depends(MANAGE),
    db: Session = Depends(get_db),
):
    asin = clean_asin(listing_key, required=True)
    assert asin is not None
    payload = await _bounded_json(request, 2048)
    if not isinstance(payload.get("picked"), bool):
        raise HTTPException(422, "picked must be true or false")
    result = await run_in_threadpool(
        _apply_pick_decision,
        db,
        principal.active_tenant_id,
        [asin],
        payload["picked"],
    )
    return {
        "listingKey": asin,
        "picked": payload["picked"],
        "redesignQueued": result["redesignQueued"] > 0,
    }


@router.post("/listings/bulk-pick")
async def bulk_set_amazon_listing_pick(
    request: Request,
    principal: CurrentPrincipal = Depends(MANAGE),
    db: Session = Depends(get_db),
):
    payload = await _bounded_json(request, 16384)
    if not isinstance(payload.get("picked"), bool):
        raise HTTPException(422, "picked must be true or false")
    raw_keys = payload.get("listing_keys")
    if not isinstance(raw_keys, list) or not 1 <= len(raw_keys) <= 100:
        raise HTTPException(422, "listing_keys must contain 1 to 100 ASINs")
    asins: list[str] = []
    seen: set[str] = set()
    for k in raw_keys:
        asin = clean_asin(k, required=True)
        assert asin is not None
        if asin not in seen:
            seen.add(asin)
            asins.append(asin)
    return await run_in_threadpool(
        _apply_pick_decision,
        db,
        principal.active_tenant_id,
        asins,
        payload["picked"],
    )


def _apply_later_decision(
    db: Session, tenant: str, asin: str, payload: dict[str, Any],
) -> dict[str, Any]:
    if payload["later"]:
        if db.get(AmazonSpyPicked, (tenant, asin)) is not None:
            raise HTTPException(409, "Unpick the listing before moving it to Later")
        listing = db.get(AmazonSpyListing, (tenant, asin))
        if listing is None:
            raise HTTPException(404, "Amazon listing not found")
        row = db.get(AmazonSpyLater, (tenant, asin))
        if row is None:
            row = AmazonSpyLater(
                tenant_id=tenant,
                listing_key=asin,
                occasion_lane=listing.occasion_lane,
                reason=clean_text(payload.get("reason"), 200) or "Saved for seasonal review",
                updated_at=utcnow(),
            )
            db.add(row)
        else:
            row.updated_at = utcnow()
            if payload.get("reason"):
                row.reason = clean_text(payload.get("reason"), 200)
    else:
        row = db.get(AmazonSpyLater, (tenant, asin))
        if row is not None:
            db.delete(row)
        listing = db.get(AmazonSpyListing, (tenant, asin))
        if listing is not None and listing.qualification_bucket == "later":
            listing.qualification_bucket = "eligible"
    db.commit()
    return {"listingKey": asin, "later": payload["later"]}


@router.put("/listings/{listing_key}/later")
async def set_amazon_listing_later(
    listing_key: str,
    request: Request,
    principal: CurrentPrincipal = Depends(MANAGE),
    db: Session = Depends(get_db),
):
    asin = clean_asin(listing_key, required=True)
    assert asin is not None
    payload = await _bounded_json(request, 2048)
    if not isinstance(payload.get("later"), bool):
        raise HTTPException(422, "later must be true or false")
    return await run_in_threadpool(
        _apply_later_decision, db, principal.active_tenant_id, asin, payload,
    )


def _blacklist_snapshot(db: Session, tenant_id: str) -> dict[str, Any]:
    rows = list(
        db.scalars(
            select(AmazonSpyBlacklist)
            .where(AmazonSpyBlacklist.tenant_id == tenant_id)
            .order_by(desc(AmazonSpyBlacklist.created_at), AmazonSpyBlacklist.phrase.asc())
        )
    )
    return {
        "items": [{"phrase": r.phrase, "createdAt": r.created_at} for r in rows],
        "phrases": [r.phrase for r in rows],
    }


@router.get("/blacklist")
def list_blacklist(
    principal: CurrentPrincipal = Depends(READ),
    db: Session = Depends(get_db),
):
    return jsonable_encoder(_blacklist_snapshot(db, principal.active_tenant_id))


def _apply_add_blacklist(
    db: Session, tenant: str, phrases: list[str],
) -> dict[str, Any]:
    existing_map = {
        row.phrase: row
        for row in db.scalars(
            select(AmazonSpyBlacklist).where(AmazonSpyBlacklist.tenant_id == tenant)
        )
    }
    now = utcnow()
    first_row: AmazonSpyBlacklist | None = None
    added = False
    for phrase in phrases:
        row = existing_map.get(phrase)
        if row is None:
            row = AmazonSpyBlacklist(tenant_id=tenant, phrase=phrase, created_at=now)
            db.add(row)
            existing_map[phrase] = row
            added = True
        if first_row is None:
            first_row = row
    if added:
        db.commit()
    assert first_row is not None
    snapshot = _blacklist_snapshot(db, tenant)
    return jsonable_encoder({
        "ok": True,
        "phrase": first_row.phrase,
        "createdAt": first_row.created_at,
        **snapshot,
    })


@router.post("/blacklist", status_code=201)
async def add_blacklist_phrase(
    request: Request,
    principal: CurrentPrincipal = Depends(MANAGE),
    db: Session = Depends(get_db),
):
    body = await _bounded_json(request, 8192)
    raw_list = body.get("phrases")
    phrases: list[str] = []
    if isinstance(raw_list, list):
        if not 1 <= len(raw_list) <= 40:
            raise HTTPException(422, "Provide 1 to 40 blacklist phrases")
        for item in raw_list:
            cleaned = clean_text(item, 120, required=True)
            assert cleaned is not None
            norm = " ".join(cleaned.split()).lower()
            if len(norm) < 2:
                raise HTTPException(422, "Blacklist phrase must be at least 2 characters")
            if norm not in phrases:
                phrases.append(norm)
    else:
        raw = clean_text(body.get("phrase"), 120, required=True)
        assert raw is not None
        phrase = " ".join(raw.split()).lower()
        if len(phrase) < 2:
            raise HTTPException(422, "Blacklist phrase must be at least 2 characters")
        phrases.append(phrase)
    return await run_in_threadpool(
        _apply_add_blacklist, db, principal.active_tenant_id, phrases,
    )


@router.delete("/blacklist")
def remove_blacklist_phrase(
    phrase: str = Query(..., min_length=1, max_length=120),
    principal: CurrentPrincipal = Depends(MANAGE),
    db: Session = Depends(get_db),
):
    normalized = " ".join(phrase.strip().split()).lower()
    existing = db.get(AmazonSpyBlacklist, (principal.active_tenant_id, normalized))
    if existing is not None:
        db.delete(existing)
        db.commit()
    snapshot = _blacklist_snapshot(db, principal.active_tenant_id)
    return jsonable_encoder({"ok": True, "phrase": normalized, **snapshot})


@router.get("/keywords")
def list_keywords(
    q: str = Query("", max_length=160),
    occasion: str = Query("all", max_length=64),
    page: int = Query(1, ge=1, le=500),
    page_size: int = Query(100, ge=10, le=500),
    principal: CurrentPrincipal = Depends(READ),
    db: Session = Depends(get_db),
):
    tenant = principal.active_tenant_id
    preds: list[Any] = [AmazonSpyKeyword.tenant_id == tenant]
    if q.strip():
        preds.append(AmazonSpyKeyword.keyword.ilike(f"%{q.strip()}%"))
    if occasion and occasion != "all":
        preds.append(func.coalesce(AmazonSpyKeyword.occasion_lane, "evergreen") == occasion)

    total = int(
        db.scalar(
            select(func.count(func.distinct(AmazonSpyKeyword.keyword))).where(*preds)
        )
        or 0
    )
    grouped = db.execute(
        select(
            AmazonSpyKeyword.keyword.label("keyword"),
            func.max(AmazonSpyKeyword.occasion_lane).label("occasion_lane"),
            func.max(AmazonSpyKeyword.source_kind).label("source_kind"),
            func.max(AmazonSpyKeyword.status).label("status"),
            func.max(AmazonSpyKeyword.tm_risk).label("tm_risk"),
            func.max(AmazonSpyKeyword.priority).label("priority"),
            func.max(AmazonSpyKeyword.updated_at).label("updated_at"),
        )
        .where(*preds)
        .group_by(AmazonSpyKeyword.keyword)
        .order_by(desc("priority"), desc("updated_at"), asc("keyword"))
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()

    kw_names = {row.keyword for row in grouped}
    listing_stats: dict[str, tuple[int, int]] = {}
    if kw_names:
        for kw_val, cnt, max_bought in db.execute(
            select(
                AmazonSpyListing.keyword,
                func.count(AmazonSpyListing.listing_key),
                func.coalesce(func.max(AmazonSpyListing.bought_past_month), 0),
            )
            .where(
                AmazonSpyListing.tenant_id == tenant,
                AmazonSpyListing.is_current.is_(True),
                AmazonSpyListing.keyword.in_(kw_names),
            )
            .group_by(AmazonSpyListing.keyword)
        ):
            listing_stats[str(kw_val)] = (int(cnt), int(max_bought))

    items = [
        {
            "keyword": row.keyword,
            "occasionLane": row.occasion_lane or "evergreen",
            "sourceKind": row.source_kind or "seed",
            "status": row.status or "pending",
            "tmRisk": row.tm_risk or "clear",
            "priority": int(row.priority or 0),
            "eligibleCount": listing_stats.get(row.keyword, (0, 0))[0],
            "topBoughtPastMonth": listing_stats.get(row.keyword, (0, 0))[1],
            "updatedAt": row.updated_at,
        }
        for row in grouped
    ]
    return jsonable_encoder(
        {"items": items, "total": total, "page": page, "page_size": page_size}
    )


@router.get("/agents")
def list_agents(
    response: Response,
    principal: CurrentPrincipal = Depends(READ),
    db: Session = Depends(get_db),
):
    response.headers["Cache-Control"] = "private, no-store"
    rows = list(
        db.scalars(
            select(AmazonSpyAgent)
            .where(AmazonSpyAgent.tenant_id == principal.active_tenant_id)
            .order_by(desc(AmazonSpyAgent.created_at))
        )
    )
    return jsonable_encoder(
        {
            "items": [
                {
                    "id": a.id,
                    "name": a.name,
                    "machineLabel": a.machine_label,
                    "active": a.active,
                    "extensionVersion": a.extension_version,
                    "localApiVersion": a.local_api_version,
                    "lastSeenAt": a.last_seen_at,
                    "lastSyncedAt": a.last_synced_at,
                    "lastInventoryAt": a.last_inventory_at,
                    "lastInventoryCount": a.last_inventory_count,
                    "createdAt": a.created_at,
                }
                for a in rows
            ]
        }
    )


@router.post("/agents", status_code=201)
async def pair_agent(
    request: Request,
    response: Response,
    principal: CurrentPrincipal = Depends(MANAGE),
    db: Session = Depends(get_db),
):
    response.headers["Cache-Control"] = "no-store"
    body = await _bounded_json(request, 4096)
    name = clean_text(body.get("name"), 100, required=True)
    assert name is not None
    agent, issued_token = create_amazon_agent(db, principal.active_tenant_id, name)
    return {
        "agent_id": agent.id,
        "name": agent.name,
        "token": issued_token,
        "tenant_id": principal.active_tenant_id,
        "route_prefix": "/api/v1/amazon-spy/agents",
        "notice": "Save this token in data/cam-sync-config.json on the Windows Scout machine. Shown once.",
    }


@router.post("/agents/{agent_id}/rotate")
def rotate_agent(
    agent_id: str,
    response: Response,
    principal: CurrentPrincipal = Depends(MANAGE),
    db: Session = Depends(get_db),
):
    response.headers["Cache-Control"] = "no-store"
    agent, issued_token = rotate_amazon_agent_token(db, principal.active_tenant_id, agent_id)
    return {
        "agent_id": agent.id,
        "name": agent.name,
        "token": issued_token,
        "tenant_id": principal.active_tenant_id,
        "route_prefix": "/api/v1/amazon-spy/agents",
    }


@router.delete("/agents/{agent_id}")
def revoke_agent(
    agent_id: str,
    principal: CurrentPrincipal = Depends(MANAGE),
    db: Session = Depends(get_db),
):
    agent = db.scalar(
        select(AmazonSpyAgent).where(
            AmazonSpyAgent.id == agent_id,
            AmazonSpyAgent.tenant_id == principal.active_tenant_id,
        )
    )
    if agent is None:
        raise HTTPException(404, "Amazon Spy agent not found")
    agent.active = False
    db.commit()
    return {"ok": True, "agent_id": agent.id, "active": False}
