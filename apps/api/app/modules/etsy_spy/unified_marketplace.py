"""Unified Etsy + Amazon marketplace read/decision bridge for Eligible listings.

Keeps unpicked Amazon listings in `amazon_spy_listings` while bridging their
bijective `98...` redesign keys into Eligible auto-extraction and projecting
Etsy + Amazon seamlessly in `/etsy-spy` (`Eligible listings`, `Picked`, `Later`,
daily buckets, and occasion facets).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException
from sqlalchemy import and_, asc, case, desc, func, literal, not_, or_, select
from sqlalchemy.orm import Session

from app.modules.amazon_spy.eligibility import (
    amazon_eligible_sql_conditions,
    is_amazon_row_eligible,
)
from app.modules.amazon_spy.model import (
    AmazonSpyAgent,
    AmazonSpyBlacklist,
    AmazonSpyKeyword,
    AmazonSpyLater,
    AmazonSpyListing,
    AmazonSpyPicked,
    AmazonSpySession,
    AmazonSpyTrademark,
    utcnow,
)
from app.modules.amazon_spy.redesign_bridge import (
    ASIN_RE,
    VirtualRedesignListing,
    asin_to_redesign_key,
    cancel_amazon_unpicked_redesign,
    enqueue_amazon_picked_redesign,
    redesign_key_to_asin,
    virtual_listing_for_amazon,
)
from app.modules.amazon_spy.service import (
    freshness as amazon_freshness,
    verified_amazon_image_url,
    verified_amazon_product_url,
)
from app.modules.muse_bridge.model import CamMuseJob
from app.modules.processing.model import ProcessingJobModel
from . import commercial_garment as commercial
from .extraction import EXTRACTION_JOB_TYPE, lock_extraction_queue
from .groups import CATEGORY_GROUPS, GROUP_RANKS, category_rank_expression
from .listing_images import image_generation_source_expression
from .model import (
    EtsySpyBlacklist,
    EtsySpyListing,
    EtsySpyListingImage,
    EtsySpyPicked,
)
from .service import title_keyword_fallback
from .tiktok_skill import (
    JOB_TYPE as TIKTOK_LISTING_JOB_TYPE,
    cancel_for_unpick as cancel_tiktok_skill_on_unpick,
    queue_on_pick as queue_tiktok_skill_on_pick,
)

VALID_MARKETPLACES = frozenset({"all", "etsy", "amazon"})
FULFILLMENT_LABELS = {
    "MERCH_ON_DEMAND": "Amazon Merch",
    "FBA_3P": "Amazon FBA",
    "FBM_POD": "Amazon FBM",
}


def normalize_marketplace(value: str | None) -> str:
    clean = (value or "all").strip().lower()
    if not clean:
        return "all"
    if clean not in VALID_MARKETPLACES:
        raise HTTPException(422, "marketplace must be all, etsy, or amazon")
    return clean


def _amazon_tables_present(db: Session) -> bool:
    from sqlalchemy import inspect as sa_inspect

    return bool(sa_inspect(db.connection()).has_table("amazon_spy_listings"))


def combined_blacklist_phrases(db: Session, tenant_id: str) -> list[str]:
    e_p = set(
        db.scalars(
            select(EtsySpyBlacklist.phrase).where(EtsySpyBlacklist.tenant_id == tenant_id)
        ).all()
    )
    a_p = (
        set(
            db.scalars(
                select(AmazonSpyBlacklist.phrase).where(AmazonSpyBlacklist.tenant_id == tenant_id)
            ).all()
        )
        if _amazon_tables_present(db)
        else set()
    )
    return sorted(p.strip() for p in (e_p | a_p) if p and p.strip())


def _amazon_blacklist_exclusion(phrases: list[str]):
    tokens = [phrase.strip().lower() for phrase in phrases if phrase and phrase.strip()]
    if not tokens:
        return None
    haystack = func.lower(
        func.coalesce(AmazonSpyListing.title, "")
        + literal("\n")
        + func.coalesce(AmazonSpyListing.design_phrase, "")
        + literal("\n")
        + func.coalesce(AmazonSpyListing.brand_name, "")
        + literal("\n")
        + func.coalesce(AmazonSpyListing.keyword, "")
    )
    return not_(or_(*(haystack.like(f"%{token}%") for token in tokens)))


def amazon_day_condition(
    tenant_id: str,
    pick_state: str,
    since: datetime,
    before: datetime,
):
    if pick_state == "picked":
        return (
            select(literal(1))
            .select_from(AmazonSpyPicked)
            .where(
                AmazonSpyPicked.tenant_id == tenant_id,
                AmazonSpyPicked.listing_key == AmazonSpyListing.listing_key,
                AmazonSpyPicked.picked_at >= since,
                AmazonSpyPicked.picked_at < before,
            )
            .correlate(AmazonSpyListing)
            .exists()
        )
    if pick_state == "later":
        manual_day = (
            select(literal(1))
            .select_from(AmazonSpyLater)
            .where(
                AmazonSpyLater.tenant_id == tenant_id,
                AmazonSpyLater.listing_key == AmazonSpyListing.listing_key,
                AmazonSpyLater.updated_at >= since,
                AmazonSpyLater.updated_at < before,
            )
            .correlate(AmazonSpyListing)
            .exists()
        )
        manual_exists = (
            select(literal(1))
            .select_from(AmazonSpyLater)
            .where(
                AmazonSpyLater.tenant_id == tenant_id,
                AmazonSpyLater.listing_key == AmazonSpyListing.listing_key,
            )
            .correlate(AmazonSpyListing)
            .exists()
        )
        return or_(
            manual_day,
            and_(
                not_(manual_exists),
                AmazonSpyListing.qualification_bucket == "later",
                AmazonSpyListing.observed_at >= since,
                AmazonSpyListing.observed_at < before,
            ),
        )
    return and_(AmazonSpyListing.observed_at >= since, AmazonSpyListing.observed_at < before)


def amazon_demand_gate_condition():
    """Amazon Spy Eligible gate: strictly > 100 ratings (item_reviews) OR Bought >= 100."""
    return or_(
        func.coalesce(AmazonSpyListing.item_reviews, 0) > 100,
        func.coalesce(AmazonSpyListing.bought_past_month, 0) >= 100,
    )


def amazon_state_conditions(
    db: Session,
    tenant_id: str,
    pick_state: str = "eligible",
    observed_bounds: tuple[datetime, datetime] | None = None,
    *,
    image_gallery: bool = False,
    phrases: list[str] | None = None,
) -> list[Any]:
    if pick_state not in {"eligible", "picked", "later"}:
        raise HTTPException(422, "Invalid product view")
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
    if image_gallery:
        has_img = (
            select(literal(1))
            .select_from(AmazonSpyPicked)
            .join(
                EtsySpyListingImage,
                and_(
                    EtsySpyListingImage.tenant_id == AmazonSpyPicked.tenant_id,
                    EtsySpyListingImage.listing_key == AmazonSpyPicked.redesign_listing_key,
                ),
            )
            .where(
                AmazonSpyPicked.tenant_id == tenant_id,
                AmazonSpyPicked.listing_key == AmazonSpyListing.listing_key,
            )
            .correlate(AmazonSpyListing)
            .exists()
        )
        preds.extend((picked_exists, has_img))
        return preds

    if pick_state == "picked":
        preds.append(picked_exists)
        if observed_bounds is not None:
            preds.append(amazon_day_condition(tenant_id, "picked", *observed_bounds))
        return preds

    bl_phrases = combined_blacklist_phrases(db, tenant_id) if phrases is None else phrases
    preds.extend(
        (
            AmazonSpyListing.is_current.is_(True),
            ~AmazonSpyListing.title.ilike("%custom%"),
        )
    )
    bl_cond = _amazon_blacklist_exclusion(bl_phrases)
    if bl_cond is not None:
        preds.append(bl_cond)

    if pick_state == "later":
        preds.extend(
            (
                not_(picked_exists),
                or_(later_exists, AmazonSpyListing.qualification_bucket == "later"),
            )
        )
    else:
        preds.extend(
            (
                not_(picked_exists),
                not_(later_exists),
                *amazon_eligible_sql_conditions(),
            )
        )
    if observed_bounds is not None:
        preds.append(amazon_day_condition(tenant_id, pick_state, *observed_bounds))
    return preds


def tenant_has_amazon_activity(db: Session, tenant_id: str) -> bool:
    if not _amazon_tables_present(db):
        return False
    if db.scalar(
        select(AmazonSpyListing.listing_key)
        .where(AmazonSpyListing.tenant_id == tenant_id)
        .limit(1)
    ):
        return True
    return (
        db.scalar(
            select(AmazonSpyAgent.id)
            .where(AmazonSpyAgent.tenant_id == tenant_id, AmazonSpyAgent.active.is_(True))
            .limit(1)
        )
        is not None
    )


def unified_freshness(
    db: Session,
    tenant_id: str,
    etsy_fresh: dict[str, Any],
    marketplace: str = "all",
) -> dict[str, Any]:
    if not _amazon_tables_present(db):
        if marketplace == "amazon":
            return {
                "source_status": "never_synced",
                "last_synced_at": None,
                "last_seen_at": None,
                "agent_count": 0,
                "online_agents": 0,
            }
        return etsy_fresh
    if marketplace == "etsy" or (marketplace == "all" and not tenant_has_amazon_activity(db, tenant_id)):
        return etsy_fresh
    amz_fresh = amazon_freshness(db, tenant_id)
    if marketplace == "amazon":
        a_status = amz_fresh.get("source_status") or "never_synced"
        if a_status == "unpaired":
            a_status = "never_synced"
        amz_active = int(amz_fresh.get("active_agents") or 0)
        return {
            "source_status": a_status,
            "last_synced_at": amz_fresh.get("last_synced_at"),
            "last_seen_at": amz_fresh.get("last_seen_at"),
            "agent_count": amz_active,
            "online_agents": amz_active if a_status == "online" else 0,
        }

    def _parse_dt(val: Any) -> datetime | None:
        if val is None:
            return None
        if isinstance(val, datetime):
            return val if val.tzinfo else val.replace(tzinfo=timezone.utc)
        if isinstance(val, str):
            try:
                dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
                return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
            except ValueError:
                return None
        return None

    e_seen, a_seen = _parse_dt(etsy_fresh.get("last_seen_at")), _parse_dt(amz_fresh.get("last_seen_at"))
    e_sync, a_sync = _parse_dt(etsy_fresh.get("last_synced_at")), _parse_dt(amz_fresh.get("last_synced_at"))
    last_seen = max((d for d in (e_seen, a_seen) if d is not None), default=None)
    last_synced = max((d for d in (e_sync, a_sync) if d is not None), default=None)

    e_status = etsy_fresh.get("source_status") or "never_synced"
    a_status = amz_fresh.get("source_status") or "never_synced"
    if "online" in (e_status, a_status):
        status = "online"
    elif "sync_delayed" in (e_status, a_status):
        status = "sync_delayed"
    elif "offline" in (e_status, a_status):
        status = "offline"
    else:
        status = "never_synced"

    amz_active = int(amz_fresh.get("active_agents") or 0)
    amz_online = amz_active if a_status == "online" else 0
    return {
        "source_status": status,
        "last_synced_at": last_synced,
        "last_seen_at": last_seen,
        "agent_count": int(etsy_fresh.get("agent_count") or 0) + amz_active,
        "online_agents": int(etsy_fresh.get("online_agents") or 0) + amz_online,
    }


def amazon_summary_snapshot(db: Session, tenant_id: str) -> dict[str, Any]:
    if not _amazon_tables_present(db):
        return {
            "freshness": {
                "source_status": "never_synced",
                "active_agents": 0,
                "last_synced_at": None,
                "last_seen_at": None,
                "last_inventory_at": None,
            },
            "sessions": 0,
            "keywords": 0,
            "listings": 0,
            "picked": 0,
            "picked_images": {"checked": 0, "complete": 0, "missing": 0},
            "picked_ideas": {"unlisted": 0, "listed": 0, "discarded": 0},
            "later": 0,
            "search": 0,
            "shop": 0,
            "trademarks": 0,
            "tm_pending": 0,
            "tm_checked": 0,
            "last_inventory_at": None,
        }
    phrases = combined_blacklist_phrases(db, tenant_id)
    eligible_preds = amazon_state_conditions(db, tenant_id, "eligible", phrases=phrases)
    later_preds = amazon_state_conditions(db, tenant_id, "later", phrases=phrases)

    tm_join = and_(
        AmazonSpyTrademark.tenant_id == AmazonSpyListing.tenant_id,
        AmazonSpyTrademark.agent_id == AmazonSpyListing.agent_id,
        AmazonSpyTrademark.check_id == AmazonSpyListing.tm_key,
        AmazonSpyTrademark.kind == "product",
    )
    unique = func.count(func.distinct(AmazonSpyListing.listing_key))
    eligible_count, search_count, shop_count, tm_pending, tm_checked = db.execute(
        select(
            unique,
            unique.filter(AmazonSpyListing.source_kind == "search"),
            unique.filter(AmazonSpyListing.source_kind.in_(("shop", "store"))),
            unique.filter(
                and_(
                    AmazonSpyTrademark.check_id.is_(None),
                    or_(
                        AmazonSpyListing.tm_risk.is_(None),
                        AmazonSpyListing.tm_risk.in_(("pending", "unknown")),
                    ),
                )
            ),
            unique.filter(
                or_(
                    AmazonSpyTrademark.status.in_(("complete", "cached", "checked")),
                    AmazonSpyListing.tm_risk.in_(
                        ("clear", "no_match_in_loaded_data", "potential_conflict", "common_word")
                    ),
                )
            ),
        )
        .select_from(AmazonSpyListing)
        .outerjoin(AmazonSpyTrademark, tm_join)
        .where(*eligible_preds)
    ).one()

    later_count = int(
        db.scalar(select(func.count(AmazonSpyListing.listing_key)).where(*later_preds)) or 0
    )

    from .sms_listing_idea_lifecycle import listing_idea_bucket

    picked_rkeys = (
        select(AmazonSpyPicked.redesign_listing_key.label("listing_key"))
        .join(
            AmazonSpyListing,
            and_(
                AmazonSpyListing.tenant_id == AmazonSpyPicked.tenant_id,
                AmazonSpyListing.listing_key == AmazonSpyPicked.listing_key,
            ),
        )
        .where(AmazonSpyPicked.tenant_id == tenant_id)
        .distinct()
        .subquery()
    )
    idea_bucket = listing_idea_bucket(tenant_id, picked_rkeys.c.listing_key).label("idea_bucket")
    picked_ideas = {"unlisted": 0, "listed": 0, "discarded": 0}
    for bucket, amount in db.execute(
        select(idea_bucket, func.count()).select_from(picked_rkeys).group_by("idea_bucket")
    ):
        picked_ideas[bucket] = int(amount)
    picked_count = sum(picked_ideas.values())

    checked_imgs = 0
    complete_imgs = 0
    for full_url, thumb_url in db.execute(
        select(AmazonSpyListing.full_image_url, AmazonSpyListing.thumbnail_url)
        .join(
            AmazonSpyPicked,
            and_(
                AmazonSpyPicked.tenant_id == AmazonSpyListing.tenant_id,
                AmazonSpyPicked.listing_key == AmazonSpyListing.listing_key,
            ),
        )
        .where(AmazonSpyListing.tenant_id == tenant_id)
    ):
        checked_imgs += 1
        if verified_amazon_image_url(full_url) or verified_amazon_image_url(thumb_url):
            complete_imgs += 1

    keywords_count = int(
        db.scalar(
            select(func.count(func.distinct(AmazonSpyKeyword.keyword))).where(
                AmazonSpyKeyword.tenant_id == tenant_id
            )
        )
        or 0
    )
    sessions_count = int(
        db.scalar(
            select(func.count(AmazonSpySession.source_session_id)).where(
                AmazonSpySession.tenant_id == tenant_id
            )
        )
        or 0
    )
    trademarks_count = int(
        db.scalar(
            select(func.count())
            .select_from(AmazonSpyTrademark)
            .where(AmazonSpyTrademark.tenant_id == tenant_id)
        )
        or 0
    )
    fresh = amazon_freshness(db, tenant_id)
    return {
        "freshness": fresh,
        "sessions": sessions_count,
        "keywords": keywords_count,
        "listings": int(eligible_count or 0),
        "picked": picked_count,
        "picked_images": {
            "checked": checked_imgs,
            "complete": complete_imgs,
            "missing": checked_imgs - complete_imgs,
        },
        "picked_ideas": picked_ideas,
        "later": later_count,
        "search": int(search_count or 0),
        "shop": int(shop_count or 0),
        "trademarks": trademarks_count,
        "tm_pending": int(tm_pending or 0),
        "tm_checked": int(tm_checked or 0),
        "last_inventory_at": fresh.get("last_inventory_at"),
    }


def compose_unified_summary(
    db: Session,
    tenant_id: str,
    etsy_summary: dict[str, Any],
    marketplace: str,
) -> dict[str, Any]:
    if not tenant_has_amazon_activity(db, tenant_id) and marketplace == "all":
        return etsy_summary

    amz = amazon_summary_snapshot(db, tenant_id)
    etsy_eligible = int(etsy_summary.get("listings") or 0)
    amz_eligible = int(amz["listings"])
    marketplace_counts = {
        "all": etsy_eligible + amz_eligible,
        "etsy": etsy_eligible,
        "amazon": amz_eligible,
    }

    if marketplace == "etsy":
        return {**etsy_summary, "marketplace": "etsy", "marketplace_counts": marketplace_counts}

    if marketplace == "amazon":
        amz_fresh = unified_freshness(db, tenant_id, etsy_summary, "amazon")
        return {
            **etsy_summary,
            **amz_fresh,
            "last_inventory_at": amz["last_inventory_at"],
            "sessions": amz["sessions"],
            "keywords": amz["keywords"],
            "listings": amz["listings"],
            "picked": amz["picked"],
            "picked_images": amz["picked_images"],
            "picked_ideas": amz["picked_ideas"],
            "later": amz["later"],
            "search": amz["search"],
            "shop": amz["shop"],
            "trademarks": amz["trademarks"],
            "tm_pending": amz["tm_pending"],
            "tm_checked": amz["tm_checked"],
            "marketplace": "amazon",
            "marketplace_counts": marketplace_counts,
        }

    merged_fresh = unified_freshness(db, tenant_id, etsy_summary, "all")
    e_inv = etsy_summary.get("last_inventory_at")
    a_inv = amz.get("last_inventory_at")
    e_pi = etsy_summary.get("picked_images") or {"checked": 0, "complete": 0, "missing": 0}
    a_pi = amz["picked_images"]
    e_ideas = etsy_summary.get("picked_ideas") or {"unlisted": 0, "listed": 0, "discarded": 0}
    a_ideas = amz["picked_ideas"]
    return {
        **etsy_summary,
        **merged_fresh,
        "sessions": int(etsy_summary.get("sessions") or 0) + amz["sessions"],
        "keywords": int(etsy_summary.get("keywords") or 0) + amz["keywords"],
        "listings": etsy_eligible + amz_eligible,
        "picked": int(etsy_summary.get("picked") or 0) + amz["picked"],
        "picked_images": {
            "checked": int(e_pi.get("checked") or 0) + a_pi["checked"],
            "complete": int(e_pi.get("complete") or 0) + a_pi["complete"],
            "missing": int(e_pi.get("missing") or 0) + a_pi["missing"],
        },
        "picked_ideas": {
            "unlisted": int(e_ideas.get("unlisted") or 0) + a_ideas["unlisted"],
            "listed": int(e_ideas.get("listed") or 0) + a_ideas["listed"],
            "discarded": int(e_ideas.get("discarded") or 0) + a_ideas["discarded"],
        },
        "later": int(etsy_summary.get("later") or 0) + amz["later"],
        "search": int(etsy_summary.get("search") or 0) + amz["search"],
        "shop": int(etsy_summary.get("shop") or 0) + amz["shop"],
        "trademarks": int(etsy_summary.get("trademarks") or 0) + amz["trademarks"],
        "tm_pending": int(etsy_summary.get("tm_pending") or 0) + amz["tm_pending"],
        "tm_checked": int(etsy_summary.get("tm_checked") or 0) + amz["tm_checked"],
        "last_inventory_at": a_inv or e_inv,
        "marketplace": "all",
        "marketplace_counts": marketplace_counts,
    }


def amazon_observed_day_counts(
    db: Session,
    tenant_id: str,
    pick_state: str,
    windows: list[tuple[datetime, datetime]],
) -> tuple[list[int], list[int]]:
    if not windows:
        return [], []
    if not _amazon_tables_present(db):
        return [0] * len(windows), [0] * len(windows)
    counts = [0] * len(windows)
    if pick_state != "picked":
        base_preds = amazon_state_conditions(db, tenant_id, pick_state)
        expressions = [
            func.count(func.distinct(AmazonSpyListing.listing_key)).filter(
                amazon_day_condition(tenant_id, pick_state, since, before)
            )
            for since, before in windows
        ]
        counts_row = db.execute(
            select(*expressions).select_from(AmazonSpyListing).where(*base_preds)
        ).one()
        counts = [int(c or 0) for c in counts_row]

        if pick_state != "eligible":
            return counts, [0] * len(windows)

    picked_exprs = [
        func.count(func.distinct(AmazonSpyPicked.listing_key)).filter(
            AmazonSpyPicked.picked_at >= since,
            AmazonSpyPicked.picked_at < before,
        )
        for since, before in windows
    ]
    p_row = db.execute(
        select(*picked_exprs)
        .select_from(AmazonSpyPicked)
        .join(
            AmazonSpyListing,
            and_(
                AmazonSpyListing.tenant_id == AmazonSpyPicked.tenant_id,
                AmazonSpyListing.listing_key == AmazonSpyPicked.listing_key,
            ),
        )
        .where(AmazonSpyPicked.tenant_id == tenant_id)
    ).one()
    picked_counts = [int(c or 0) for c in p_row]
    return (picked_counts if pick_state == "picked" else counts), picked_counts


def amazon_day_group_counts(
    db: Session,
    tenant_id: str,
    observed_bounds: tuple[datetime, datetime] | None,
    pick_state: str,
    listing_ideas: str = "",
) -> dict[int, int]:
    if not _amazon_tables_present(db):
        return {}
    preds = amazon_state_conditions(db, tenant_id, pick_state, observed_bounds)
    rank_expr = category_rank_expression(AmazonSpyListing).label("rank")
    query = select(rank_expr, func.count().label("cnt")).select_from(AmazonSpyListing)
    if listing_ideas:
        from .sms_listing_idea_lifecycle import LISTING_IDEA_FILTERS, listing_idea_bucket

        if pick_state != "picked" or listing_ideas not in LISTING_IDEA_FILTERS:
            raise HTTPException(422, "Invalid Picked Listing Ideas filter")
        query = query.join(
            AmazonSpyPicked,
            and_(
                AmazonSpyPicked.tenant_id == AmazonSpyListing.tenant_id,
                AmazonSpyPicked.listing_key == AmazonSpyListing.listing_key,
            ),
        )
        if listing_ideas != "all":
            query = query.where(
                listing_idea_bucket(tenant_id, AmazonSpyPicked.redesign_listing_key).in_(
                    LISTING_IDEA_FILTERS[listing_ideas]
                )
            )
    query = query.where(*preds).group_by(rank_expr)
    return {int(r): int(c) for r, c in db.execute(query).all()}


def _amazon_tm_expression():
    return case(
        (AmazonSpyTrademark.live_count > 0, "LIVE"),
        (
            or_(
                AmazonSpyTrademark.unknown_count > 0,
                AmazonSpyTrademark.risk == "warning",
            ),
            "review",
        ),
        (AmazonSpyTrademark.dead_count > 0, "DEAD"),
        (
            AmazonSpyTrademark.status.in_(("complete", "cached", "checked")),
            "no_match",
        ),
        (AmazonSpyListing.tm_risk == "potential_conflict", "LIVE"),
        (AmazonSpyListing.tm_risk == "common_word", "LIVE"),
        (
            AmazonSpyListing.tm_risk.in_(("clear", "no_match_in_loaded_data")),
            "no_match",
        ),
        else_="pending",
    )


def _amazon_tm_fields(
    row: AmazonSpyListing,
    check: AmazonSpyTrademark | None,
) -> dict[str, Any]:
    if check is not None:
        if check.status in ("pending", "running"):
            tm_label = "pending"
        elif check.live_count > 0:
            tm_label = "LIVE"
        elif check.unknown_count > 0 or check.risk == "warning":
            tm_label = "review"
        elif check.dead_count > 0:
            tm_label = "DEAD"
        elif check.status in ("complete", "cached", "checked"):
            tm_label = "no_match"
        else:
            tm_label = "unverified"
        return {
            "tm": tm_label,
            "tmStatus": check.status or "checked",
            "tmCommonWord": bool(check.risk == "common_word" or row.tm_risk == "common_word"),
            "tmSource": check.source or "USPTO Class 025",
            "tmCheckedAt": check.checked_at,
            "tmSourceAsOf": None,
            "tmMatches": check.matched_json
            if isinstance(check.matched_json, list)
            and tm_label in {"LIVE", "DEAD", "review", "unverified"}
            else [],
        }

    risk = (row.tm_risk or "").strip().lower()
    if risk in ("clear", "no_match_in_loaded_data", "no_match"):
        return {
            "tm": "no_match",
            "tmStatus": "checked",
            "tmCommonWord": False,
            "tmSource": "USPTO Class 025",
            "tmCheckedAt": row.observed_at,
            "tmSourceAsOf": None,
            "tmMatches": [],
        }
    if risk == "common_word":
        return {
            "tm": "LIVE",
            "tmStatus": "checked",
            "tmCommonWord": True,
            "tmSource": "USPTO Class 025",
            "tmCheckedAt": row.observed_at,
            "tmSourceAsOf": None,
            "tmMatches": [],
        }
    if risk == "potential_conflict":
        return {
            "tm": "LIVE",
            "tmStatus": "checked",
            "tmCommonWord": False,
            "tmSource": "USPTO Class 025",
            "tmCheckedAt": row.observed_at,
            "tmSourceAsOf": None,
            "tmMatches": [],
        }
    return {
        "tm": "pending",
        "tmStatus": "pending",
        "tmCommonWord": False,
        "tmSource": None,
        "tmCheckedAt": None,
        "tmSourceAsOf": None,
        "tmMatches": [],
    }


@dataclass(frozen=True)
class UnifiedAmazonRowAdapter:
    """Presents an AmazonSpyListing with its 18-digit redesign `listing_key`."""

    listing_key: str
    raw_asin: str
    rep_asin: str
    row: AmazonSpyListing
    later_row: AmazonSpyLater | None = None
    is_amazon_adapter: bool = True

    @property
    def title(self) -> str | None:
        return self.row.title

    @property
    def keyword(self) -> str | None:
        return self.row.keyword

    @property
    def source_session_id(self) -> str | None:
        return self.row.source_session_id

    @property
    def source_kind(self) -> str:
        return "shop" if self.row.source_kind in ("shop", "store") else "search"

    @property
    def observed_at(self) -> datetime | None:
        return self.row.observed_at


def _amazon_badge_display(row: AmazonSpyListing) -> str:
    if row.bestseller:
        return "Best Seller"
    if row.search_badge and row.search_badge.strip():
        badge = row.search_badge.strip()
        if badge not in ("MERCH_ON_DEMAND", "FBA_3P", "FBM_POD"):
            return badge
    return FULFILLMENT_LABELS.get(row.fulfillment_class or "", "Amazon")


def serialize_amazon_unified_item(
    adapter: UnifiedAmazonRowAdapter,
    tmcheck: AmazonSpyTrademark | None,
    *,
    picked: bool = False,
) -> dict[str, Any]:
    row = adapter.row
    meta = row.metadata_json if isinstance(row.metadata_json, dict) else {}
    raw_sms = meta.get("keywordSms")
    sms = (
        [kw.strip() for kw in raw_sms if isinstance(kw, str) and kw.strip()]
        if isinstance(raw_sms, list)
        else []
    )
    if not sms and row.design_phrase and row.design_phrase.strip():
        sms = [row.design_phrase.strip()]
    fallback = title_keyword_fallback(row.title) if not sms else ""
    sms_values = sms or ([fallback] if fallback else [])
    sms_status = "ready" if sms else ("title_fallback" if fallback else "not_checked")
    sms_query = sms[0] if sms else fallback

    commercial_fields: dict[str, Any] = {}
    if commercial.enabled(row.tenant_id):
        sms_values = commercial.adapt_keywords(sms_values, require_target=True)
        sms_query = commercial.adapt_keyword(sms_query, require_target=True)
        sms_status = "c1717_adapted" if sms_values else "not_checked"
        commercial_fields = {
            "targetGarment": commercial.GARMENT,
            "commercialCopyPolicy": commercial.POLICY,
            "keywordSmsSourceStatus": meta.get("keywordSmsStatus") or "ready",
        }

    meta_imgs = meta.get("imageUrls") if isinstance(meta.get("imageUrls"), list) else []
    first_meta_img = next(
        (verified_amazon_image_url(u) for u in meta_imgs if verified_amazon_image_url(u)),
        None,
    )
    full_img = (
        verified_amazon_image_url(row.full_image_url)
        or verified_amazon_image_url(meta.get("fullImageUrl"))
        or first_meta_img
        or verified_amazon_image_url(row.thumbnail_url)
        or verified_amazon_image_url(meta.get("thumbnailUrl"))
    )
    thumb_img = (
        verified_amazon_image_url(row.thumbnail_url)
        or verified_amazon_image_url(meta.get("thumbnailUrl"))
        or first_meta_img
        or full_img
    )
    try:
        prod_url = verified_amazon_product_url(row.url) or f"https://www.amazon.com/dp/{adapter.rep_asin}"
    except HTTPException:
        prod_url = f"https://www.amazon.com/dp/{adapter.rep_asin}"
    badge = _amazon_badge_display(row)
    fulfillment = row.fulfillment_class or "FBM_POD"
    later_manual = adapter.later_row is not None
    is_later = not picked and (later_manual or row.qualification_bucket == "later")
    later_reason = (
        adapter.later_row.reason
        if adapter.later_row and adapter.later_row.reason
        else ("Kho mùa vụ Amazon: " + (row.occasion_lane or "seasonal"))
        if is_later
        else None
    )

    return {
        **commercial_fields,
        "marketplace": "amazon",
        "amazonAsin": adapter.raw_asin,
        "parentAsin": adapter.raw_asin,
        "representativeAsin": adapter.rep_asin,
        "fulfillmentClass": fulfillment,
        "fulfillmentLabel": FULFILLMENT_LABELS.get(fulfillment, "Amazon"),
        "brandName": row.brand_name,
        "sellerName": row.seller_name,
        "merchantId": row.merchant_id,
        "priceUsd": row.price_usd,
        "boughtPastMonth": row.bought_past_month,
        "bsrClothing": row.bsr_clothing,
        "bsrSub": row.bsr_sub,
        "bsrSubCategory": row.bsr_sub_category,
        "dateFirstAvailable": row.date_first_available,
        "daysOnMarket": row.days_on_market,
        "rating": row.rating,
        "eligibilityGate": row.eligibility_gate,
        "sessionId": row.source_session_id or "",
        "keyword": row.keyword or "",
        "sourceKind": adapter.source_kind,
        "sourceKinds": [adapter.source_kind],
        "listingKey": adapter.listing_key,
        "picked": picked,
        "later": is_later,
        "laterManual": later_manual,
        "laterReason": later_reason,
        "laterScore": 100 if is_later else None,
        "laterSeedKey": None,
        "laterAutoKeyword": None,
        "pageTitle": row.title or row.design_phrase or adapter.rep_asin,
        "url": prod_url,
        "badge": badge,
        "thumbnailUrl": thumb_img,
        "fullImageUrl": full_img,
        "searchBadge": row.search_badge or FULFILLMENT_LABELS.get(fulfillment, "Amazon"),
        "bought24h": row.bought_past_month,
        "views24h": None,
        "inCarts": None,
        "itemReviews": row.item_reviews,
        "cartLowerBound": False,
        "demandScore": row.demand_score,
        "shopPosition": None,
        "shopReviewDiscovery": None,
        "searchPosition": None,
        "sourceShopUrl": row.source_shop_url,
        "bestseller": bool(row.bestseller),
        "observedAt": row.observed_at,
        "metadata": {
            **(meta if isinstance(meta, dict) else {}),
            "marketplace": "amazon",
            "amazonAsin": adapter.raw_asin,
            "parentAsin": adapter.raw_asin,
            "representativeAsin": adapter.rep_asin,
            "fulfillmentClass": fulfillment,
            "thumbnailUrl": thumb_img,
            "fullImageUrl": full_img,
        },
        "reviewAssessment": None,
        "keywordSms": sms_values,
        "keywordSmsQuery": sms_query,
        "keywordSmsStatus": sms_status,
        "keywordSmsCheckedAt": None,
        **_amazon_tm_fields(row, tmcheck),
    }


def build_amazon_listings_query(
    db: Session,
    tenant_id: str,
    *,
    q: str = "",
    session_id: str | None = None,
    source: str = "",
    badge: str = "",
    tm: str = "",
    sort: str = "observedAt",
    direction: str = "desc",
    pick_state: str = "eligible",
    observed_bounds: tuple[datetime, datetime] | None = None,
    group_key: str = "",
    image_gallery: bool = False,
    listing_ideas: str = "",
) -> tuple[Any, Any]:
    preds = amazon_state_conditions(
        db,
        tenant_id,
        pick_state,
        observed_bounds,
        image_gallery=image_gallery,
    )
    if group_key:
        rank = GROUP_RANKS.get(group_key, len(CATEGORY_GROUPS))
        preds.append(category_rank_expression(AmazonSpyListing) == rank)

    search_q = q.strip()
    if search_q:
        token = f"%{search_q[:160]}%"
        q_clauses = [
            AmazonSpyListing.title.ilike(token),
            AmazonSpyListing.keyword.ilike(token),
            AmazonSpyListing.design_phrase.ilike(token),
            AmazonSpyListing.brand_name.ilike(token),
            AmazonSpyListing.listing_key.ilike(token),
            AmazonSpyListing.representative_asin.ilike(token),
        ]
        mapped_asin = redesign_key_to_asin(search_q)
        if mapped_asin:
            q_clauses.append(AmazonSpyListing.listing_key == mapped_asin)
        preds.append(or_(*q_clauses))

    if session_id and session_id != "all":
        preds.append(AmazonSpyListing.source_session_id == session_id[:150])

    if source == "search":
        preds.append(AmazonSpyListing.source_kind == "search")
    elif source == "shop":
        preds.append(AmazonSpyListing.source_kind.in_(("shop", "store")))

    if badge and badge != "all":
        preds.append(
            or_(
                AmazonSpyListing.search_badge.ilike(f"%{badge[:65]}%"),
                AmazonSpyListing.fulfillment_class.ilike(f"%{badge[:65]}%"),
            )
        )

    tm_join = and_(
        AmazonSpyTrademark.tenant_id == AmazonSpyListing.tenant_id,
        AmazonSpyTrademark.agent_id == AmazonSpyListing.agent_id,
        AmazonSpyTrademark.check_id == AmazonSpyListing.tm_key,
        AmazonSpyTrademark.kind == "product",
    )
    tm_status = _amazon_tm_expression()
    if tm in {"LIVE", "DEAD", "no_match", "pending", "unverified", "review"}:
        preds.append(tm_status == tm)
    elif tm == "hide_live":
        preds.append(tm_status != "LIVE")
    elif tm == "attention":
        preds.append(
            and_(
                tm_status.in_(("LIVE", "review", "unverified")),
                AmazonSpyListing.tm_risk.is_distinct_from("common_word"),
            )
        )
    elif tm == "common_word":
        preds.append(AmazonSpyListing.tm_risk == "common_word")
    elif tm == "sms":
        preds.append(literal(False))

    picked_join = and_(
        AmazonSpyPicked.tenant_id == AmazonSpyListing.tenant_id,
        AmazonSpyPicked.listing_key == AmazonSpyListing.listing_key,
    )
    later_join = and_(
        AmazonSpyLater.tenant_id == AmazonSpyListing.tenant_id,
        AmazonSpyLater.listing_key == AmazonSpyListing.listing_key,
    )

    query = (
        select(AmazonSpyListing, AmazonSpyTrademark, AmazonSpyLater)
        .outerjoin(AmazonSpyTrademark, tm_join)
        .outerjoin(AmazonSpyPicked, picked_join)
        .outerjoin(AmazonSpyLater, later_join)
    )
    total_q = (
        select(func.count(AmazonSpyListing.listing_key))
        .select_from(AmazonSpyListing)
        .outerjoin(AmazonSpyTrademark, tm_join)
        .outerjoin(AmazonSpyPicked, picked_join)
    )

    if listing_ideas:
        from .sms_listing_idea_lifecycle import LISTING_IDEA_FILTERS, listing_idea_bucket

        if pick_state != "picked" or image_gallery or listing_ideas not in LISTING_IDEA_FILTERS:
            raise HTTPException(422, "Invalid Picked Listing Ideas filter")
        if listing_ideas != "all":
            idea_pred = listing_idea_bucket(tenant_id, AmazonSpyPicked.redesign_listing_key).in_(
                LISTING_IDEA_FILTERS[listing_ideas]
            )
            preds.append(idea_pred)

    query = query.where(*preds)
    total_q = total_q.where(*preds)

    cols: dict[str, Any] = {
        "observedAt": AmazonSpyListing.observed_at,
        "keyword": AmazonSpyListing.keyword,
        "sourceKind": AmazonSpyListing.source_kind,
        "badge": func.coalesce(AmazonSpyListing.search_badge, AmazonSpyListing.fulfillment_class),
        "bought24h": AmazonSpyListing.bought_past_month,
        "views24h": AmazonSpyListing.bought_past_month,
        "inCarts": AmazonSpyListing.item_reviews,
        "demandScore": AmazonSpyListing.demand_score,
        "pageTitle": func.lower(AmazonSpyListing.title),
        "tm": tm_status,
        "keywordSms": func.lower(
            func.coalesce(AmazonSpyListing.design_phrase, AmazonSpyListing.title)
        ),
    }
    column = cols.get(sort, AmazonSpyListing.observed_at)
    if sort == "listingIdeas":
        from .sms_listing_idea_lifecycle import sort_keys as sms_idea_sort_keys

        idea_keys = sms_idea_sort_keys(tenant_id)
        query = query.outerjoin(
            idea_keys,
            idea_keys.c.listing_key == AmazonSpyPicked.redesign_listing_key,
        )
        column = idea_keys.c.idea_number
    elif pick_state in {"picked", "eligible"} and sort in {
        "design",
        "listingImage",
        "listingImageMuse",
        "listingImageExtension",
        "listingImageRecent",
        "videoUgc",
        "tiktokListing",
    }:
        rkey_col = AmazonSpyPicked.redesign_listing_key
        if sort == "design":
            column = (
                select(
                    case(
                        (
                            and_(
                                ProcessingJobModel.status == "completed",
                                ProcessingJobModel.cancellation_requested.is_(False),
                            ),
                            1,
                        ),
                        else_=0,
                    )
                )
                .where(
                    ProcessingJobModel.tenant_id == tenant_id,
                    ProcessingJobModel.job_type == EXTRACTION_JOB_TYPE,
                    ProcessingJobModel.entity_type == "etsy_listing",
                    ProcessingJobModel.entity_id == rkey_col,
                )
                .order_by(ProcessingJobModel.created_at.desc(), ProcessingJobModel.id.desc())
                .limit(1)
                .correlate(AmazonSpyPicked)
                .scalar_subquery()
            )
        elif sort == "listingImageRecent":
            column = (
                select(func.max(EtsySpyListingImage.created_at))
                .where(
                    EtsySpyListingImage.tenant_id == tenant_id,
                    EtsySpyListingImage.listing_key == rkey_col,
                )
                .correlate(AmazonSpyPicked)
                .scalar_subquery()
            )
        elif sort in {"listingImage", "listingImageMuse", "listingImageExtension"}:
            img_q = select(func.count()).select_from(EtsySpyListingImage).where(
                EtsySpyListingImage.tenant_id == tenant_id,
                EtsySpyListingImage.listing_key == rkey_col,
            )
            if sort != "listingImage":
                producer = "muse" if sort == "listingImageMuse" else "extension"
                img_q = img_q.where(image_generation_source_expression() == producer)
            column = img_q.correlate(AmazonSpyPicked).scalar_subquery()
        elif sort == "videoUgc":
            column = func.coalesce(
                select(func.count())
                .select_from(CamMuseJob)
                .where(
                    CamMuseJob.tenant_id == tenant_id,
                    CamMuseJob.listing_key == rkey_col,
                )
                .correlate(AmazonSpyPicked)
                .scalar_subquery(),
                0,
            )
        elif sort == "tiktokListing":
            column = (
                select(
                    case(
                        (ProcessingJobModel.cancellation_requested.is_(True), 0),
                        (ProcessingJobModel.status == "completed", 4),
                        (ProcessingJobModel.status == "processing", 3),
                        (ProcessingJobModel.status.in_(("pending", "retry")), 2),
                        (ProcessingJobModel.status == "failed", 1),
                        else_=0,
                    )
                )
                .where(
                    ProcessingJobModel.tenant_id == tenant_id,
                    ProcessingJobModel.entity_type == "etsy_listing",
                    ProcessingJobModel.entity_id == rkey_col,
                    ProcessingJobModel.job_type == TIKTOK_LISTING_JOB_TYPE,
                )
                .order_by(ProcessingJobModel.created_at.desc(), ProcessingJobModel.id.desc())
                .limit(1)
                .correlate(AmazonSpyPicked)
                .scalar_subquery()
            )

    order_fn = asc if direction == "asc" else desc
    query = query.order_by(
        column.is_(None),
        order_fn(column),
        AmazonSpyListing.observed_at.desc().nulls_last(),
        AmazonSpyListing.listing_key.asc(),
    )
    return query, total_q


def wrap_amazon_rows(
    rows: list[Any],
) -> list[tuple[UnifiedAmazonRowAdapter, AmazonSpyTrademark | None]]:
    wrapped: list[tuple[UnifiedAmazonRowAdapter, AmazonSpyTrademark | None]] = []
    for amz_row, amz_tm, amz_later in rows:
        rkey = asin_to_redesign_key(amz_row.listing_key)
        rep = amz_row.representative_asin or amz_row.listing_key
        wrapped.append(
            (
                UnifiedAmazonRowAdapter(
                    listing_key=rkey,
                    raw_asin=amz_row.listing_key,
                    rep_asin=rep,
                    row=amz_row,
                    later_row=amz_later,
                ),
                amz_tm,
            )
        )
    return wrapped


def _ts_float(val: datetime | None) -> float | None:
    if val is None:
        return None
    dt = val if val.tzinfo else val.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _batch_post_sort_values(
    db: Session,
    tenant_id: str,
    keys: set[str],
    sort: str,
) -> dict[str, Any]:
    if not keys:
        return {}
    if sort == "listingImageRecent":
        return {
            k: _ts_float(dt)
            for k, dt in db.execute(
                select(EtsySpyListingImage.listing_key, func.max(EtsySpyListingImage.created_at))
                .where(
                    EtsySpyListingImage.tenant_id == tenant_id,
                    EtsySpyListingImage.listing_key.in_(keys),
                )
                .group_by(EtsySpyListingImage.listing_key)
            ).all()
        }
    if sort in {"listingImage", "listingImageMuse", "listingImageExtension"}:
        q = select(EtsySpyListingImage.listing_key, func.count()).where(
            EtsySpyListingImage.tenant_id == tenant_id,
            EtsySpyListingImage.listing_key.in_(keys),
        )
        if sort != "listingImage":
            producer = "muse" if sort == "listingImageMuse" else "extension"
            q = q.where(image_generation_source_expression() == producer)
        counts = {k: int(c) for k, c in db.execute(q.group_by(EtsySpyListingImage.listing_key)).all()}
        return {k: counts.get(k, 0) for k in keys}
    if sort == "videoUgc":
        counts: dict[str, int] = {}
        for job in db.scalars(
            select(CamMuseJob).where(
                CamMuseJob.tenant_id == tenant_id,
                CamMuseJob.listing_key.in_(keys),
            )
        ):
            receipts = (job.output_receipts or {}).get("drive_uploads") or {}
            cnt = 0
            for ratio in ("9:16", "16:9"):
                r = receipts.get(ratio) or {}
                if (
                    r.get("storageVerified") is True
                    and r.get("storage_provider") == "google_drive_managed"
                    and r.get("drive_file_id")
                    and r.get("drive_folder_id")
                ):
                    cnt += 1
            counts[job.listing_key] = cnt
        return {k: counts.get(k, 0) for k in keys}
    if sort == "design":
        vals: dict[str, int] = {}
        for job in db.scalars(
            select(ProcessingJobModel)
            .where(
                ProcessingJobModel.tenant_id == tenant_id,
                ProcessingJobModel.job_type == EXTRACTION_JOB_TYPE,
                ProcessingJobModel.entity_type == "etsy_listing",
                ProcessingJobModel.entity_id.in_(keys),
            )
            .order_by(ProcessingJobModel.created_at.desc(), ProcessingJobModel.id.desc())
        ):
            vals.setdefault(
                job.entity_id,
                1 if (job.status == "completed" and not job.cancellation_requested) else 0,
            )
        return vals
    if sort == "tiktokListing":
        vals = {}
        rank_map = {"completed": 4, "processing": 3, "pending": 2, "retry": 2, "failed": 1}
        for job in db.scalars(
            select(ProcessingJobModel)
            .where(
                ProcessingJobModel.tenant_id == tenant_id,
                ProcessingJobModel.job_type == TIKTOK_LISTING_JOB_TYPE,
                ProcessingJobModel.entity_type == "etsy_listing",
                ProcessingJobModel.entity_id.in_(keys),
            )
            .order_by(ProcessingJobModel.created_at.desc(), ProcessingJobModel.id.desc())
        ):
            vals.setdefault(
                job.entity_id,
                0 if job.cancellation_requested else rank_map.get(job.status, 0),
            )
        return vals
    if sort == "listingIdeas":
        from .sms_listing_idea_lifecycle import sort_keys as sms_idea_sort_keys

        idea_keys = sms_idea_sort_keys(tenant_id)
        return {
            k: int(num) if num is not None else None
            for k, num in db.execute(
                select(idea_keys.c.listing_key, idea_keys.c.idea_number).where(
                    idea_keys.c.listing_key.in_(keys)
                )
            ).all()
        }
    return {}


def _comparable_sort_value(
    item: Any,
    tmcheck: Any,
    sort: str,
    post_map: dict[str, Any],
) -> Any:
    if sort in post_map or sort in {
        "listingImageRecent",
        "listingImage",
        "listingImageMuse",
        "listingImageExtension",
        "videoUgc",
        "design",
        "tiktokListing",
        "listingIdeas",
    }:
        return post_map.get(item.listing_key)

    is_amz = getattr(item, "is_amazon_adapter", False)
    src = item.row if is_amz else item

    if sort == "observedAt":
        return _ts_float(src.observed_at)
    if sort == "demandScore":
        return src.demand_score
    if sort == "bought24h":
        return src.bought_past_month if is_amz else src.bought24h
    if sort == "views24h":
        return src.bought_past_month if is_amz else src.views24h
    if sort == "inCarts":
        return src.item_reviews if is_amz else src.in_carts
    if sort == "pageTitle":
        return (src.title or "").lower()
    if sort == "keyword":
        return (src.keyword or "").lower()
    if sort == "sourceKind":
        return item.source_kind
    if sort == "badge":
        if is_amz:
            return _amazon_badge_display(src).lower()
        return ((src.badge or src.search_badge) or "").lower()
    if sort == "keywordSms":
        if is_amz:
            return ((src.design_phrase or src.title) or "").lower()
        meta = src.metadata_json if isinstance(src.metadata_json, dict) else {}
        kws = meta.get("keywordSms")
        first = kws[0] if isinstance(kws, list) and kws and isinstance(kws[0], str) else None
        return ((first or src.title) or "").lower()
    if sort == "tm":
        if is_amz:
            return _amazon_tm_fields(src, tmcheck)["tm"]
        if tmcheck is None or tmcheck.status in ("pending", "running"):
            return "pending"
        if tmcheck.live_count > 0:
            return "LIVE"
        if tmcheck.dead_count > 0:
            return "DEAD"
        return "no_match"
    return _ts_float(src.observed_at)


def merge_unified_pages(
    db: Session,
    tenant_id: str,
    etsy_rows: list[tuple[Any, Any]],
    amz_rows: list[tuple[UnifiedAmazonRowAdapter, AmazonSpyTrademark | None]],
    *,
    sort: str,
    direction: str,
    page: int,
    page_size: int,
) -> list[tuple[Any, Any]]:
    combined = list(etsy_rows) + list(amz_rows)
    if not combined:
        return []
    post_sorts = {
        "listingImageRecent",
        "listingImage",
        "listingImageMuse",
        "listingImageExtension",
        "videoUgc",
        "design",
        "tiktokListing",
        "listingIdeas",
    }
    post_map = (
        _batch_post_sort_values(
            db,
            tenant_id,
            {pair[0].listing_key for pair in combined},
            sort,
        )
        if sort in post_sorts
        else {}
    )
    reverse = direction != "asc"
    non_null = []
    nulls = []
    for pair in combined:
        val = _comparable_sort_value(pair[0], pair[1], sort, post_map)
        if val is None:
            nulls.append(pair)
        else:
            non_null.append((val, pair))

    non_null.sort(
        key=lambda entry: (
            entry[0],
            _ts_float(entry[1][0].observed_at) or 0.0,
            entry[1][0].listing_key,
        ),
        reverse=reverse,
    )
    ordered = [entry[1] for entry in non_null] + nulls
    start = (page - 1) * page_size
    return ordered[start : start + page_size]


def _lookup_canonical_asin(db: Session, tenant_id: str, candidate_asin: str) -> str | None:
    if db.get(AmazonSpyListing, (tenant_id, candidate_asin)) is not None:
        return candidate_asin
    if db.get(AmazonSpyPicked, (tenant_id, candidate_asin)) is not None:
        return candidate_asin
    return db.scalar(
        select(AmazonSpyListing.listing_key)
        .where(
            AmazonSpyListing.tenant_id == tenant_id,
            AmazonSpyListing.representative_asin == candidate_asin,
        )
        .limit(1)
    )


def diagnose_amazon_visibility(
    db: Session,
    tenant_id: str,
    raw_query: str,
    observed_bounds: tuple[datetime, datetime] | None,
    page: int,
) -> dict[str, str] | None:
    if not _amazon_tables_present(db):
        return None
    clean = raw_query.strip()
    if not clean:
        return None
    upper = clean.upper()
    if ASIN_RE.fullmatch(upper) and not clean.isdigit():
        asin = upper
    else:
        asin = redesign_key_to_asin(clean)
    if not asin:
        return None
    canon = _lookup_canonical_asin(db, tenant_id, asin)
    if canon is not None:
        asin = canon
    row = db.get(AmazonSpyListing, (tenant_id, asin))
    if row is None:
        if clean.isdigit() and asin.isdigit():
            return None
        return {"listingKey": asin, "reason": "not_in_cam_projection"}
    if not row.is_current:
        return {"listingKey": asin, "reason": "inactive_inventory"}
    if db.get(AmazonSpyPicked, (tenant_id, asin)) is not None:
        return {"listingKey": asin, "reason": "picked"}
    if db.get(AmazonSpyLater, (tenant_id, asin)) is not None or row.qualification_bucket == "later":
        return {"listingKey": asin, "reason": "later"}
    if row.title and "custom" in row.title.lower():
        return {"listingKey": asin, "reason": "custom_title"}
    phrases = [p.lower() for p in combined_blacklist_phrases(db, tenant_id)]
    hay = " ".join(filter(None, [row.title, row.design_phrase, row.brand_name, row.keyword])).lower()
    if any(p in hay for p in phrases):
        return {"listingKey": asin, "reason": "blacklist"}
    if not is_amazon_row_eligible(row):
        return {"listingKey": asin, "reason": "qualification_or_source_evidence"}
    if observed_bounds is not None:
        since, before = observed_bounds
        obs = row.observed_at
        if obs is not None and obs.tzinfo is None:
            obs = obs.replace(tzinfo=timezone.utc)
        if obs is None or not (since <= obs < before):
            return {"listingKey": asin, "reason": "different_observed_day"}
    return {"listingKey": asin, "reason": "page_or_filter" if page > 1 else "eligible_other_filter"}


def resolve_amazon_identity(
    db: Session,
    tenant_id: str,
    raw_key: str,
) -> tuple[str, str] | None:
    if not _amazon_tables_present(db):
        return None
    clean = (raw_key or "").strip()
    if not clean:
        return None
    upper = clean.upper()
    if ASIN_RE.fullmatch(upper):
        if not clean.isdigit():
            canon = _lookup_canonical_asin(db, tenant_id, upper) or upper
            return canon, asin_to_redesign_key(canon)
        has_etsy_10 = db.scalar(
            select(EtsySpyListing.listing_key)
            .where(EtsySpyListing.tenant_id == tenant_id, EtsySpyListing.listing_key == clean)
            .limit(1)
        )
        if has_etsy_10 is not None:
            return None
        canon = _lookup_canonical_asin(db, tenant_id, upper)
        if canon is not None:
            return canon, asin_to_redesign_key(canon)
        return None

    mapped_asin = redesign_key_to_asin(clean)
    if mapped_asin is None:
        return None
    has_etsy = db.scalar(
        select(EtsySpyListing.listing_key)
        .where(EtsySpyListing.tenant_id == tenant_id, EtsySpyListing.listing_key == clean)
        .limit(1)
    )
    if has_etsy is not None:
        return None
    canon = _lookup_canonical_asin(db, tenant_id, mapped_asin)
    if canon is not None:
        return canon, asin_to_redesign_key(canon)
    if not mapped_asin.isdigit():
        return mapped_asin, clean
    return None


def resolve_amazon_virtual_listing(
    db: Session,
    tenant_id: str,
    listing_key: str,
) -> VirtualRedesignListing | None:
    if not _amazon_tables_present(db):
        return None
    asin = redesign_key_to_asin(listing_key)
    if not asin:
        return None
    canon = _lookup_canonical_asin(db, tenant_id, asin) or asin
    amz = db.get(AmazonSpyListing, (tenant_id, canon))
    if amz is None:
        return None
    return virtual_listing_for_amazon(amz, listing_key)


def resolve_amazon_preflight_source(
    db: Session,
    tenant_id: str,
    listing_key: str,
) -> dict[str, Any] | None:
    if not _amazon_tables_present(db):
        return None
    asin = redesign_key_to_asin(listing_key)
    if not asin:
        return None
    canon = _lookup_canonical_asin(db, tenant_id, asin) or asin
    amz = db.get(AmazonSpyListing, (tenant_id, canon))
    if amz is None:
        return None
    rep = amz.representative_asin or amz.listing_key
    return {
        "title": amz.title or amz.design_phrase or rep,
        "keyword": amz.keyword or "",
        "etsy_url": amz.url or f"https://www.amazon.com/dp/{rep}",
        "views24h": None,
        "in_carts": None,
        "bought24h": amz.bought_past_month,
        "item_reviews": amz.item_reviews,
        "marketplace": "amazon",
        "amazon_asin": rep,
        "bought_past_month": amz.bought_past_month,
        "bsr_clothing": amz.bsr_clothing,
    }


def write_unified_amazon_pick(
    db: Session,
    tenant_id: str,
    caller_key: str,
    asin: str,
    rkey: str,
    *,
    picked: bool,
    garments: list[str] | None = None,
) -> dict[str, Any]:
    from .garment_bundles import normalize_garments, picked_garments

    target_garments = normalize_garments(garments) if picked else []
    lock_extraction_queue(db, tenant_id)
    now = utcnow()
    existing = db.get(AmazonSpyPicked, (tenant_id, asin))
    if picked:
        amz = db.get(AmazonSpyListing, (tenant_id, asin))
        if amz is None or not amz.is_current:
            raise HTTPException(404, "Eligible Amazon listing not found")
        if amz.title and "custom" in amz.title.lower():
            raise HTTPException(404, "Eligible Amazon listing not found")
        phrases = [p.lower() for p in combined_blacklist_phrases(db, tenant_id)]
        hay = " ".join(filter(None, [amz.title, amz.design_phrase, amz.brand_name, amz.keyword])).lower()
        if any(p in hay for p in phrases):
            raise HTTPException(404, "Eligible Amazon listing not found")
        if isinstance(amz.metadata_json, dict) and amz.metadata_json.get("cloudUnpicked"):
            cleaned_meta = dict(amz.metadata_json)
            cleaned_meta.pop("cloudUnpicked", None)
            amz.metadata_json = cleaned_meta
        picked_at = existing.picked_at if existing is not None else now
        redesign_key, _job = enqueue_amazon_picked_redesign(
            db, tenant_id, amz, picked_at, garments=target_garments
        )
        if existing is None:
            db.add(
                AmazonSpyPicked(
                    tenant_id=tenant_id,
                    listing_key=asin,
                    redesign_listing_key=redesign_key,
                    picked_at=picked_at,
                )
            )
        later_row = db.get(AmazonSpyLater, (tenant_id, asin))
        if later_row is not None:
            db.delete(later_row)
        bridged = db.get(EtsySpyPicked, (tenant_id, redesign_key))
        final_garments = picked_garments(bridged) if bridged is not None else target_garments
        v_listing = virtual_listing_for_amazon(amz, redesign_key)
        queue_tiktok_skill_on_pick(
            db,
            tenant_id,
            v_listing,  # type: ignore[arg-type]
            picked_at,
            automatic=True,
            garment_code=final_garments[0],
        )
    else:
        if existing is not None:
            db.delete(existing)
        amz = db.get(AmazonSpyListing, (tenant_id, asin))
        if amz is not None:
            if amz.qualification_bucket == "picked":
                amz.qualification_bucket = "eligible"
            meta = dict(amz.metadata_json) if isinstance(amz.metadata_json, dict) else {}
            if meta.get("extensionPickSynced"):
                meta["cloudUnpicked"] = True
                amz.metadata_json = meta
        cancel_amazon_unpicked_redesign(db, tenant_id, asin)
        cancel_tiktok_skill_on_unpick(db, tenant_id, rkey)

    db.commit()
    if picked:
        return {"listingKey": caller_key, "picked": True, "targetGarments": final_garments}
    return {"listingKey": caller_key, "picked": False}


def write_unified_amazon_later(
    db: Session,
    tenant_id: str,
    caller_key: str,
    asin: str,
    rkey: str,
    *,
    later: bool,
) -> dict[str, Any]:
    if later:
        if (
            db.get(AmazonSpyPicked, (tenant_id, asin)) is not None
            or db.get(EtsySpyPicked, (tenant_id, rkey)) is not None
        ):
            raise HTTPException(409, "Unpick this product before using Later")
        amz = db.get(AmazonSpyListing, (tenant_id, asin))
        if amz is None or not amz.is_current:
            raise HTTPException(404, "Eligible Amazon listing not found")
        existing = db.get(AmazonSpyLater, (tenant_id, asin))
        if existing is None:
            db.add(
                AmazonSpyLater(
                    tenant_id=tenant_id,
                    listing_key=asin,
                    occasion_lane=amz.occasion_lane,
                    reason="Lưu từ Eligible listings",
                    updated_at=utcnow(),
                )
            )
        else:
            existing.updated_at = utcnow()
    else:
        existing = db.get(AmazonSpyLater, (tenant_id, asin))
        if existing is not None:
            db.delete(existing)
        amz = db.get(AmazonSpyListing, (tenant_id, asin))
        if amz is not None and amz.qualification_bucket == "later":
            amz.qualification_bucket = "eligible"

    db.commit()
    return {"listingKey": caller_key, "later": later}


def apply_unified_amazon_bulk(
    db: Session,
    tenant_id: str,
    action: str,
    amazon_pairs: list[tuple[str, str, str]],
    *,
    garments: list[str] | None = None,
) -> tuple[list[str], list[dict[str, str]]]:
    phrases = [p.lower() for p in combined_blacklist_phrases(db, tenant_id)]
    now = utcnow()
    applied: list[str] = []
    skipped: list[dict[str, str]] = []

    for caller_key, asin, rkey in amazon_pairs:
        amz = db.get(AmazonSpyListing, (tenant_id, asin))
        hay = (
            " ".join(filter(None, [amz.title, amz.design_phrase, amz.brand_name, amz.keyword])).lower()
            if amz
            else ""
        )
        is_bl = any(p in hay for p in phrases) if amz else False
        is_picked = (
            db.get(AmazonSpyPicked, (tenant_id, asin)) is not None
            or db.get(EtsySpyPicked, (tenant_id, rkey)) is not None
        )
        is_later = db.get(AmazonSpyLater, (tenant_id, asin)) is not None

        if amz is None or not amz.is_current or (amz.title and "custom" in amz.title.lower()) or is_bl:
            skipped.append({"listingKey": caller_key, "reason": "not_eligible"})
            continue
        if action == "pick" and is_picked:
            skipped.append({"listingKey": caller_key, "reason": "already_picked"})
            continue
        if action == "later" and is_picked:
            skipped.append({"listingKey": caller_key, "reason": "must_unpick_first"})
            continue
        if action == "later" and (is_later or amz.qualification_bucket == "later"):
            skipped.append({"listingKey": caller_key, "reason": "already_later"})
            continue

        if action == "pick":
            from .garment_bundles import normalize_garments

            target_garments = normalize_garments(garments)
            redesign_key, _job = enqueue_amazon_picked_redesign(
                db, tenant_id, amz, now, garments=target_garments
            )
            db.add(
                AmazonSpyPicked(
                    tenant_id=tenant_id,
                    listing_key=asin,
                    redesign_listing_key=redesign_key,
                    picked_at=now,
                )
            )
            later_row = db.get(AmazonSpyLater, (tenant_id, asin))
            if later_row is not None:
                db.delete(later_row)
            v_listing = virtual_listing_for_amazon(amz, redesign_key)
            queue_tiktok_skill_on_pick(
                db,
                tenant_id,
                v_listing,  # type: ignore[arg-type]
                now,
                automatic=True,
                garment_code=target_garments[0],
            )
        else:
            db.add(
                AmazonSpyLater(
                    tenant_id=tenant_id,
                    listing_key=asin,
                    occasion_lane=amz.occasion_lane,
                    reason="Lưu hàng loạt từ Eligible listings",
                    updated_at=now,
                )
            )
        applied.append(caller_key)

    return applied, skipped
