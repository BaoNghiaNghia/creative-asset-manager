"""Authenticated, idempotent Windows -> CAM Cloud replication for Amazon Spy."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import re
import secrets
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import desc, select, update
from sqlalchemy.orm import Session

from .eligibility import classify_amazon_listing, core_occasion_for_title, extract_design_phrase
from .model import (
    AmazonSpyAgent,
    AmazonSpyBatch,
    AmazonSpyBlacklist,
    AmazonSpyKeyword,
    AmazonSpyLater,
    AmazonSpyListing,
    AmazonSpyPicked,
    AmazonSpySession,
    AmazonSpyTrademark,
    utcnow,
)
from .redesign_bridge import ASIN_RE, enqueue_amazon_picked_redesign, virtual_listing_for_amazon

MAX_BATCH_BYTES = 2 * 1024 * 1024
MAX_BATCH_ROWS = 250
MAX_SECTION_ROWS = 250
MAX_INVENTORY_BYTES = 4 * 1024 * 1024
MAX_INVENTORY_ROWS = 15000
SECTIONS = ("sessions", "keywords", "listings", "trademarks")

_AMAZON_IMAGE_PATH_RE = re.compile(r"^/images/I/[A-Za-z0-9.,_%+-]+\.(?:jpg|jpeg|png|webp|gif)$", re.I)
_AMAZON_PRODUCT_HOSTS = frozenset({"www.amazon.com", "amazon.com"})


def clean_text(value: Any, maximum: int = 200, *, required: bool = False) -> str | None:
    if value is None:
        if required:
            raise HTTPException(422, "Missing required record identity")
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise HTTPException(422, "Invalid text field type")
    result = str(value).strip()
    if required and not result:
        raise HTTPException(422, "Missing required record identity")
    if len(result) > maximum:
        result = result[:maximum].strip()
    return result or None


def clean_asin(value: Any, *, required: bool = True) -> str | None:
    raw = clean_text(value, 16, required=required)
    if raw is None:
        return None
    upper = raw.upper()
    if not ASIN_RE.fullmatch(upper):
        raise HTTPException(422, "Invalid 10-character Amazon ASIN")
    return upper


def clean_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise HTTPException(422, "Invalid integer value")
    try:
        num = int(value)
        if num < -2_000_000_000 or num > 2_000_000_000:
            raise ValueError()
        return num
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, "Invalid integer value") from exc


def clean_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise HTTPException(422, "Invalid floating value")
    try:
        num = float(value)
        if num != num or abs(num) > 1e9:
            raise ValueError()
        return num
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, "Invalid floating value") from exc


def clean_moment(value: Any) -> datetime | None:
    if not value:
        return None
    if not isinstance(value, str) or len(value) > 48:
        raise HTTPException(422, "Invalid ISO-8601 timestamp")
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError as exc:
        raise HTTPException(422, "Invalid ISO-8601 timestamp") from exc


def verified_amazon_image_url(value: Any, *, strict: bool = False) -> str | None:
    """Allow ONLY direct HTTPS Amazon media CDN image URLs (`m.media-amazon.com/images/I/...`)."""
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        if strict:
            raise HTTPException(422, "Invalid Amazon image URL type")
        return None
    url = value.strip().replace("|", "%7C")
    if not url or len(url) > 1600:
        if strict and url:
            raise HTTPException(422, "Amazon image URL exceeds maximum length")
        return None
    try:
        parsed = urlsplit(url)
        valid = (
            parsed.scheme == "https"
            and parsed.hostname == "m.media-amazon.com"
            and not parsed.username
            and not parsed.password
            and parsed.port is None
            and not parsed.query
            and not parsed.fragment
            and bool(_AMAZON_IMAGE_PATH_RE.fullmatch(parsed.path or ""))
        )
    except ValueError:
        valid = False
    if not valid:
        if strict:
            raise HTTPException(422, "Disallowed Amazon image CDN URL")
        return None
    return url


def verified_amazon_product_url(value: Any) -> str | None:
    if value is None or value == "":
        return None
    url = clean_text(value, 1000)
    if not url:
        return None
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or (parsed.hostname or "").lower() not in _AMAZON_PRODUCT_HOSTS
        or parsed.username
        or parsed.password
        or parsed.port is not None
    ):
        raise HTTPException(422, "Disallowed Amazon product URL")
    return url


def create_amazon_agent(db: Session, tenant_id: str, name: str) -> tuple[AmazonSpyAgent, str]:
    raw_key = secrets.token_urlsafe(48)
    agent = AmazonSpyAgent(
        id=str(uuid4()),
        tenant_id=tenant_id,
        name=clean_text(name, 100, required=True) or "Amazon Scout",
        token_hash=hashlib.sha256(raw_key.encode("utf-8")).hexdigest(),
        active=True,
        created_at=utcnow(),
    )
    db.add(agent)
    db.commit()
    return agent, raw_key


def rotate_amazon_agent_token(db: Session, tenant_id: str, agent_id: str) -> tuple[AmazonSpyAgent, str]:
    agent = db.scalar(
        select(AmazonSpyAgent).where(
            AmazonSpyAgent.id == agent_id,
            AmazonSpyAgent.tenant_id == tenant_id,
        )
    )
    if agent is None:
        raise HTTPException(404, "Amazon Spy agent not found")
    raw_key = secrets.token_urlsafe(48)
    agent.token_hash = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()
    agent.active = True
    db.commit()
    return agent, raw_key


def authenticate_amazon_agent(db: Session, agent_id: str, authorization: str | None) -> AmazonSpyAgent:
    agent = db.get(AmazonSpyAgent, agent_id)
    match = re.fullmatch(r"Bearer ([A-Za-z0-9_-]{32,128})", authorization or "")
    candidate = hashlib.sha256((match.group(1) if match else "").encode("utf-8")).hexdigest()
    expected = agent.token_hash if agent is not None else "0" * 64
    valid = bool(
        agent is not None
        and agent.active
        and match
        and hmac.compare_digest(candidate, expected)
    )
    if not valid:
        raise HTTPException(401, "Invalid or revoked Amazon Spy agent credential")
    return agent


def freshness(db: Session, tenant_id: str) -> dict[str, Any]:
    agents = list(
        db.scalars(
            select(AmazonSpyAgent)
            .where(AmazonSpyAgent.tenant_id == tenant_id, AmazonSpyAgent.active.is_(True))
            .order_by(desc(AmazonSpyAgent.last_seen_at), desc(AmazonSpyAgent.created_at))
        )
    )
    now = utcnow()
    last_seen = max((a.last_seen_at for a in agents if a.last_seen_at), default=None)
    last_synced = max((a.last_synced_at for a in agents if a.last_synced_at), default=None)
    last_inventory = max((a.last_inventory_at for a in agents if a.last_inventory_at), default=None)
    if not agents:
        status = "unpaired"
    elif last_seen is None:
        status = "offline"
    else:
        seen_utc = last_seen.replace(tzinfo=timezone.utc) if last_seen.tzinfo is None else last_seen.astimezone(timezone.utc)
        age = now - seen_utc
        if age <= timedelta(minutes=6):
            status = "online"
        elif age <= timedelta(minutes=30):
            status = "sync_delayed"
        else:
            status = "offline"
    return {
        "source_status": status,
        "active_agents": len(agents),
        "last_seen_at": last_seen,
        "last_synced_at": last_synced,
        "last_inventory_at": last_inventory,
    }


def _bounded_metadata(row: dict[str, Any]) -> dict[str, Any]:
    """Preserve bounded non-secret Amazon Eligible V3 metadata fields."""
    allowed_lists = ("scoreReasons", "keywordAliases", "keywordSms")
    meta: dict[str, Any] = {}
    for key in allowed_lists:
        raw = row.get(key)
        if isinstance(raw, list):
            meta[key] = [
                str(item).strip()[:160]
                for item in raw[:24]
                if isinstance(item, (str, int)) and str(item).strip()
            ]
    raw_imgs = row.get("imageUrls") or row.get("images")
    if isinstance(raw_imgs, list):
        valid_imgs = [
            u for u in (verified_amazon_image_url(item, strict=False) for item in raw_imgs[:6]) if u
        ]
        if valid_imgs:
            meta["imageUrls"] = valid_imgs
    for scalar_key in ("keywordSmsStatus", "eligibilityLabel", "eligibilityGate", "qualificationBucket"):
        val = row.get(scalar_key)
        if isinstance(val, str) and val.strip():
            meta[scalar_key] = val.strip()[:160]
    encoded = json.dumps(meta, ensure_ascii=False)
    if len(encoded) > 16384:
        return {}
    return meta


def ingest_sync_batch(db: Session, agent: AmazonSpyAgent, payload: dict[str, Any]) -> dict[str, Any]:
    if payload.get("marketplace") not in (None, "amazon"):
        raise HTTPException(422, "Invalid marketplace for Amazon Spy sync")
    batch_id = clean_text(payload.get("batch_id"), 80, required=True)
    assert batch_id is not None
    existing = db.get(AmazonSpyBatch, (agent.tenant_id, agent.id, batch_id))
    now = utcnow()
    if existing is not None:
        agent.last_seen_at = now
        db.commit()
        return {"ok": True, "batch_id": batch_id, "rows": existing.row_count, "duplicate": True}

    records = payload.get("records")
    if not isinstance(records, dict):
        raise HTTPException(422, "Missing sync records object")

    total_rows = 0
    for section in SECTIONS:
        items = records.get(section, [])
        if items is None:
            continue
        if not isinstance(items, list) or len(items) > MAX_SECTION_ROWS:
            raise HTTPException(422, f"Invalid or oversized sync section: {section}")
        total_rows += len(items)
    if total_rows > MAX_BATCH_ROWS:
        raise HTTPException(422, "Sync batch exceeds maximum row limit")

    seen_sessions: dict[str, AmazonSpySession] = {}
    for s_row in records.get("sessions") or []:
        if not isinstance(s_row, dict):
            raise HTTPException(422, "Invalid session record")
        sid = clean_text(s_row.get("sessionId"), 150, required=True)
        assert sid is not None
        current = seen_sessions.get(sid) or db.get(AmazonSpySession, (agent.tenant_id, agent.id, sid))
        if current is None:
            current = AmazonSpySession(
                tenant_id=agent.tenant_id,
                agent_id=agent.id,
                source_session_id=sid,
            )
            db.add(current)
        seen_sessions[sid] = current
        current.mode = clean_text(s_row.get("mode"), 40)
        current.status = clean_text(s_row.get("status"), 50)
        current.phase = clean_text(s_row.get("phase"), 80)
        current.delivery_zip = clean_text(s_row.get("deliveryZip"), 24)
        current.revision = clean_int(s_row.get("revision")) or 0
        current.started_at = clean_moment(s_row.get("startedAt"))
        current.updated_at = clean_moment(s_row.get("updatedAt")) or now

    seen_keywords: dict[tuple[str, str], AmazonSpyKeyword] = {}
    for k_row in records.get("keywords") or []:
        if not isinstance(k_row, dict):
            raise HTTPException(422, "Invalid keyword record")
        sid = clean_text(k_row.get("sessionId"), 150, required=True)
        nid = clean_text(k_row.get("id"), 150, required=True)
        kw = clean_text(k_row.get("keyword"), 220, required=True)
        assert sid is not None and nid is not None and kw is not None
        current_kw = seen_keywords.get((sid, nid)) or db.get(AmazonSpyKeyword, (agent.tenant_id, agent.id, sid, nid))
        if current_kw is None:
            current_kw = AmazonSpyKeyword(
                tenant_id=agent.tenant_id,
                agent_id=agent.id,
                source_session_id=sid,
                node_id=nid,
                keyword=kw,
                updated_at=now,
            )
            db.add(current_kw)
        seen_keywords[(sid, nid)] = current_kw
        current_kw.keyword = kw
        current_kw.parent_id = clean_text(k_row.get("parentId"), 150)
        current_kw.depth = clean_int(k_row.get("depth")) or 0
        current_kw.priority = clean_int(k_row.get("priority")) or 0
        current_kw.occasion_lane = clean_text(k_row.get("occasionLane"), 64)
        current_kw.source_kind = clean_text(k_row.get("sourceKind"), 32)
        current_kw.status = clean_text(k_row.get("status"), 40)
        current_kw.tm_risk = clean_text(k_row.get("tmRisk"), 40)
        current_kw.updated_at = now

    seen_listings: dict[str, AmazonSpyListing] = {}
    for l_row in records.get("listings") or []:
        if not isinstance(l_row, dict):
            raise HTTPException(422, "Invalid listing record")
        asin = clean_asin(l_row.get("listingKey"), required=True)
        assert asin is not None
        rep_asin = clean_asin(l_row.get("representativeAsin"), required=False) or asin
        sid = clean_text(l_row.get("sessionId"), 150) or "amz-default-session"
        kw = clean_text(l_row.get("keyword"), 220) or "amazon-pod"
        title = clean_text(l_row.get("pageTitle") or l_row.get("title"), 1000, required=True)
        assert title is not None
        full_img = verified_amazon_image_url(l_row.get("fullImageUrl"), strict=True)
        thumb_img = verified_amazon_image_url(l_row.get("thumbnailUrl"), strict=True)
        img_source = l_row.get("imageSource")
        if isinstance(img_source, dict) and img_source.get("url") and not full_img:
            full_img = verified_amazon_image_url(img_source.get("url"), strict=True)
        gallery_list = l_row.get("imageUrls") or l_row.get("images")
        if isinstance(gallery_list, list) and not full_img:
            for candidate_img in gallery_list[:6]:
                first_valid = verified_amazon_image_url(candidate_img, strict=False)
                if first_valid:
                    full_img = first_valid
                    break
        prod_url = verified_amazon_product_url(l_row.get("url")) or f"https://www.amazon.com/dp/{rep_asin}"
        shop_url = verified_amazon_product_url(l_row.get("sourceShopUrl"))

        current_listing = seen_listings.get(asin) or db.get(AmazonSpyListing, (agent.tenant_id, asin))
        if current_listing is None:
            current_listing = AmazonSpyListing(
                tenant_id=agent.tenant_id,
                listing_key=asin,
                agent_id=agent.id,
                source_session_id=sid,
                keyword=kw,
                source_kind="shop" if l_row.get("sourceKind") == "shop" else "search",
                title=title,
                updated_at=now,
            )
            db.add(current_listing)
        seen_listings[asin] = current_listing

        raw_phrase = clean_text(l_row.get("designPhrase"), 320)
        brand_val = clean_text(l_row.get("brandName"), 220)
        fc_val = clean_text(l_row.get("fulfillmentClass"), 40)
        src_kind = "shop" if l_row.get("sourceKind") == "shop" else "search"
        sbadge_val = clean_text(l_row.get("searchBadge"), 120)
        bestseller_val = bool(l_row.get("bestseller") is True)
        bought_val = clean_int(l_row.get("boughtPastMonth"))
        bsr_val = clean_int(l_row.get("bsrClothing"))
        dom_val = clean_int(l_row.get("daysOnMarket"))
        rev_val = clean_int(l_row.get("itemReviews"))
        occ_val = clean_text(l_row.get("occasionLane"), 64) or core_occasion_for_title(title) or "evergreen"
        raw_incoming_tm_risk = clean_text(l_row.get("tmRisk"), 40)
        if (
            raw_incoming_tm_risk in (None, "not_checked", "pending", "unknown")
            and current_listing.tm_risk in ("no_match", "potential_conflict", "warning", "dead_only")
            and current_listing.title == title
        ):
            tm_risk_val = current_listing.tm_risk
        else:
            tm_risk_val = raw_incoming_tm_risk or "clear"
        incoming_tm_key = clean_text(l_row.get("tmKey"), 180)
        if not incoming_tm_key:
            incoming_tm_key = "amz-title-v2:" + hashlib.sha256(title.encode("utf-8")).hexdigest()[:48]
        obs_moment = clean_moment(l_row.get("observedAt")) or now
        resolved_img = full_img or thumb_img

        incoming_bucket = clean_text(l_row.get("qualificationBucket"), 32) or "eligible"
        verified_bucket, verified_reason = classify_amazon_listing(
            title=title,
            brand_name=brand_val,
            fulfillment_class=fc_val,
            source_kind=src_kind,
            occasion_lane=occ_val,
            tm_risk=tm_risk_val,
            bought_past_month=bought_val,
            bsr_clothing=bsr_val,
            days_on_market=dom_val,
            item_reviews=rev_val,
            search_badge=sbadge_val,
            bestseller=bestseller_val,
            has_image=bool(resolved_img),
            image_url=resolved_img,
            ref_dt=obs_moment,
        )
        prev_meta = current_listing.metadata_json if isinstance(current_listing.metadata_json, dict) else {}
        if incoming_bucket in ("observed", "rejected"):
            final_bucket = incoming_bucket
        elif incoming_bucket == "later" and verified_bucket != "observed":
            final_bucket = "later"
        elif incoming_bucket == "picked" and verified_bucket != "rejected" and not prev_meta.get("cloudUnpicked"):
            final_bucket = "picked" if bool(resolved_img) and "custom" not in title.lower() else verified_bucket
        else:
            final_bucket = verified_bucket

        current_listing.representative_asin = rep_asin
        current_listing.agent_id = agent.id
        current_listing.source_session_id = sid
        current_listing.keyword = kw
        current_listing.source_kind = src_kind
        current_listing.title = title
        current_listing.design_phrase = raw_phrase or (extract_design_phrase(title, brand_val) or None)
        current_listing.apparel_type = clean_text(l_row.get("apparelType"), 64)
        current_listing.fulfillment_class = fc_val
        current_listing.brand_name = brand_val
        current_listing.seller_name = clean_text(l_row.get("sellerName"), 220)
        current_listing.merchant_id = clean_text(l_row.get("merchantId"), 80)
        current_listing.url = prod_url
        current_listing.source_shop_url = shop_url
        current_listing.full_image_url = resolved_img
        current_listing.thumbnail_url = thumb_img or full_img
        current_listing.search_badge = sbadge_val
        current_listing.bestseller = bestseller_val
        current_listing.price_usd = clean_float(l_row.get("priceUsd"))
        current_listing.bought_past_month = bought_val
        current_listing.bsr_clothing = bsr_val
        current_listing.bsr_sub = clean_int(l_row.get("bsrSub"))
        current_listing.bsr_sub_category = clean_text(l_row.get("bsrSubCategory"), 160)
        current_listing.date_first_available = clean_text(l_row.get("dateFirstAvailable"), 64)
        current_listing.days_on_market = dom_val
        current_listing.rating = clean_float(l_row.get("rating"))
        current_listing.item_reviews = rev_val
        current_listing.demand_score = clean_int(l_row.get("demandScore")) or 0
        current_listing.qualification_bucket = final_bucket
        current_listing.eligibility_gate = (
            clean_text(l_row.get("eligibilityGate"), 64) or verified_reason
            if final_bucket == "eligible"
            else verified_reason
        )
        current_listing.eligibility_label = clean_text(l_row.get("eligibilityLabel"), 160)
        current_listing.occasion_lane = occ_val
        current_listing.tm_key = incoming_tm_key
        current_listing.tm_risk = tm_risk_val
        current_listing.occurrences = max(1, clean_int(l_row.get("occurrences")) or 1)
        current_listing.keyword_count = max(1, clean_int(l_row.get("keywordCount")) or 1)
        current_listing.variation_count = max(1, clean_int(l_row.get("variationCount")) or 1)
        current_listing.is_current = final_bucket != "rejected"
        new_meta = _bounded_metadata(l_row)
        if incoming_bucket == "picked":
            if prev_meta.get("extensionPickSynced"):
                new_meta["extensionPickSynced"] = True
            if prev_meta.get("cloudUnpicked"):
                new_meta["cloudUnpicked"] = True
        current_listing.metadata_json = new_meta
        current_listing.observed_at = obs_moment
        current_listing.updated_at = clean_moment(l_row.get("updatedAt")) or now

        if (
            incoming_bucket == "picked"
            and current_listing.is_current
            and bool(resolved_img)
            and "custom" not in title.lower()
            and tm_risk_val != "potential_conflict"
            and (fc_val or "").upper() != "AMAZON_RETAIL"
            and not new_meta.get("cloudUnpicked")
        ):
            from app.modules.etsy_spy.extraction import lock_extraction_queue
            from app.modules.etsy_spy.model import EtsySpyBlacklist
            from app.modules.etsy_spy.tiktok_skill import queue_on_pick as queue_tiktok_skill_on_pick

            bl_phrases = {
                p.strip().lower()
                for p in (
                    list(db.scalars(select(AmazonSpyBlacklist.phrase).where(AmazonSpyBlacklist.tenant_id == agent.tenant_id)).all())
                    + list(db.scalars(select(EtsySpyBlacklist.phrase).where(EtsySpyBlacklist.tenant_id == agent.tenant_id)).all())
                )
                if p and p.strip()
            }
            hay = " ".join(filter(None, [title, current_listing.design_phrase, brand_val, kw])).lower()
            if not any(p in hay for p in bl_phrases):
                lock_extraction_queue(db, agent.tenant_id)
                db.flush()
                existing_pick = db.get(AmazonSpyPicked, (agent.tenant_id, asin))
                picked_at = existing_pick.picked_at if existing_pick is not None else now
                redesign_key, _job = enqueue_amazon_picked_redesign(
                    db, agent.tenant_id, current_listing, picked_at
                )
                if existing_pick is None:
                    db.add(
                        AmazonSpyPicked(
                            tenant_id=agent.tenant_id,
                            listing_key=asin,
                            redesign_listing_key=redesign_key,
                            picked_at=picked_at,
                        )
                    )
                later_row = db.get(AmazonSpyLater, (agent.tenant_id, asin))
                if later_row is not None:
                    db.delete(later_row)
                v_listing = virtual_listing_for_amazon(current_listing, redesign_key)
                queue_tiktok_skill_on_pick(
                    db, agent.tenant_id, v_listing, picked_at, automatic=True  # type: ignore[arg-type]
                )
                updated_meta = dict(current_listing.metadata_json or {})
                updated_meta["extensionPickSynced"] = True
                current_listing.metadata_json = updated_meta

    seen_trademarks: dict[str, AmazonSpyTrademark] = {}
    for t_row in records.get("trademarks") or []:
        if not isinstance(t_row, dict):
            raise HTTPException(422, "Invalid trademark record")
        cid = clean_text(t_row.get("checkId"), 180)
        if not cid:
            continue
        current_tm = seen_trademarks.get(cid) or db.get(AmazonSpyTrademark, (agent.tenant_id, agent.id, cid))
        if current_tm is None:
            current_tm = AmazonSpyTrademark(
                tenant_id=agent.tenant_id,
                agent_id=agent.id,
                check_id=cid,
                kind=clean_text(t_row.get("kind"), 32) or "product",
            )
            db.add(current_tm)
        seen_trademarks[cid] = current_tm
        current_tm.keyword = clean_text(t_row.get("keyword"), 220)
        current_tm.title = clean_text(t_row.get("title"), 1000)
        current_tm.status = clean_text(t_row.get("status"), 32)
        current_tm.risk = clean_text(t_row.get("risk"), 40)
        current_tm.live_count = max(0, clean_int(t_row.get("liveCount")) or 0)
        current_tm.dead_count = max(0, clean_int(t_row.get("deadCount")) or 0)
        current_tm.unknown_count = max(0, clean_int(t_row.get("unknownCount")) or 0)
        matched = t_row.get("matched")
        current_tm.matched_json = matched[:20] if isinstance(matched, list) else []
        current_tm.source = clean_text(t_row.get("source"), 120)
        current_tm.checked_at = clean_moment(t_row.get("checkedAt")) or now

    db.add(
        AmazonSpyBatch(
            tenant_id=agent.tenant_id,
            agent_id=agent.id,
            batch_id=batch_id,
            row_count=total_rows,
            received_at=now,
        )
    )
    agent.last_seen_at = now
    agent.last_synced_at = now
    agent.last_cursor = clean_text(payload.get("cursor"), 180)
    agent.last_error = None
    db.commit()
    return {"ok": True, "batch_id": batch_id, "rows": total_rows}


def reconcile_listing_inventory(db: Session, agent: AmazonSpyAgent, payload: dict[str, Any]) -> dict[str, Any]:
    if payload.get("marketplace") not in (None, "amazon"):
        raise HTTPException(422, "Invalid marketplace for Amazon Spy inventory")
    items = payload.get("listings")
    if not isinstance(items, list) or len(items) > MAX_INVENTORY_ROWS:
        raise HTTPException(422, "Invalid or oversized Amazon listing inventory")

    active_keys: set[str] = set()
    for entry in items:
        if not isinstance(entry, dict):
            raise HTTPException(422, "Invalid inventory listing entry")
        asin = clean_asin(entry.get("listingKey"), required=True)
        assert asin is not None
        if asin in active_keys:
            raise HTTPException(422, "Duplicate ASIN in inventory snapshot")
        active_keys.add(asin)

    now = utcnow()
    existing_current = set(
        db.scalars(
            select(AmazonSpyListing.listing_key).where(
                AmazonSpyListing.tenant_id == agent.tenant_id,
                AmazonSpyListing.agent_id == agent.id,
                AmazonSpyListing.is_current.is_(True),
            )
        )
    )
    to_retire = existing_current - active_keys
    if to_retire:
        db.execute(
            update(AmazonSpyListing)
            .where(
                AmazonSpyListing.tenant_id == agent.tenant_id,
                AmazonSpyListing.agent_id == agent.id,
                AmazonSpyListing.listing_key.in_(to_retire),
            )
            .values(is_current=False, updated_at=now)
        )
    if active_keys:
        db.execute(
            update(AmazonSpyListing)
            .where(
                AmazonSpyListing.tenant_id == agent.tenant_id,
                AmazonSpyListing.agent_id == agent.id,
                AmazonSpyListing.listing_key.in_(active_keys),
                AmazonSpyListing.is_current.is_(False),
            )
            .values(is_current=True, updated_at=now)
        )

    agent.last_seen_at = now
    agent.last_inventory_at = clean_moment(payload.get("snapshot_at")) or now
    agent.last_inventory_count = len(active_keys)
    agent.last_error = None
    db.commit()
    return {"ok": True, "count": len(active_keys), "retired": len(to_retire)}
