"""First-party CAM Etsy Spy read-only dashboard and authenticated Windows push API.

The source SQLite stays on Windows. CAM never contacts its loopback listener.
"""
from __future__ import annotations

import csv
import io
import os
import re
import json
import hashlib
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
import httpx
from fastapi.concurrency import run_in_threadpool
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse, RedirectResponse
from sqlalchemy import and_, any_, asc, case, cast, desc, func, or_, select, not_, literal, Text, tuple_
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Session, aliased

from app.core.database import get_db
from app.core.config import get_settings
from app.modules.processing.model import ProcessingJobModel
from app.modules.muse_bridge.model import CamMuseJob
from app.modules.muse_bridge.worker_failover import ManualWorkerChange
from app.modules.muse_bridge.ui import video_ugc_view, video_ugc_views
from app.modules.authorization.principal import CurrentPrincipal, require_permission
from .model import (
    EtsySpyAgent as Agent, EtsySpyBlacklist as Blacklist, EtsySpyPicked as Picked,
    EtsySpyLaterSeed as LaterSeed, EtsySpyLaterMatch as LaterMatch,
    EtsySpySmsStatus as SmsStatus,
    EtsySpyColorFeedback as ColorFeedback,
    EtsySpyListingImage as ListingImage,
    EtsySpyWinKeyword as WinKeyword,
    EtsySpyParentKeyword as ParentKeyword,
    EtsySpySession as SessionRow,
    EtsySpyKeyword as Keyword, EtsySpyListing as Listing,
    EtsySpyTrademark as Trademark, EtsySpyLog as Log,
    utcnow,
)
from .later_queue import (
    LATER_SEED_LIMIT, refresh_later_matches, release_seed_for_pick,
    remove_later_seeds, seed_analysis, suppress_removed_seed,
)
from .future_occasion import future_occasion_condition, future_occasion_pairs
from .auto_later_keywords import (
    EXPLICIT_OCCASIONS, keywords_for_tenant, batch_auto_later_labels,
    title_occasion_sql, other_occasion_sql,
)
from .groups import (CATEGORY_GROUPS, GROUP_LABELS, GROUP_RANKS, OTHER_GROUP_KEY,
                     category_rank_expression, listing_occasion_badges)
from .extension_observations import processing_monitors, projection as extension_progress
from .extraction import (EXTRACTION_JOB_TYPE, create_extraction_on_pick, create_extraction_retry, latest_extraction_job, cancel_pending_extractions, extraction_enabled, eligible_extraction_enabled, extraction_job_allowed, lock_extraction_queue, thumbnail_override_url, latest_thumbnail_override, create_thumbnail_reextraction)
from .design_artifacts import project_design_assets, MAX_DESIGNS_PER_JOB
from . import print_review, multi_print
from . import commercial_garment as commercial
from .tiktok_skill import (
    JOB_TYPE as TIKTOK_LISTING_JOB_TYPE,
    PROFILE_VERSION as TIKTOK_LISTING_PROFILE_VERSION,
    queue_on_pick as queue_tiktok_skill_on_pick,
    cancel_for_unpick as cancel_tiktok_skill_on_unpick,
    latest_job as latest_tiktok_skill_job,
    project as project_tiktok_skill,
    is_enabled as tiktok_skill_enabled,
    execution_engine as tiktok_skill_execution_engine,
    auto_on_pick_enabled as tiktok_auto_on_pick_enabled,
    retry_failed_draft as retry_tiktok_failed_draft,
    regenerate_completed_draft as regenerate_tiktok_completed_draft,
    attach_ytrends_evidence as attach_tiktok_ytrends_evidence,
)
from .ytrends_mcp import (research_etsy_keyword_set, merge_keyword_evidence,
                           verified_keyword_count, source_backed_keyword_count)
from .review_intents import apply_review_intent, get_review_receipt
from .request_metrics import ETSY_PERFORMANCE
from .listing_images import listing_image_router, listing_badges, image_generation_source_expression
from .service import (
    MAX_BATCH_BYTES, MAX_INVENTORY_BYTES, authenticate_agent, create_agent,
    moment, reconcile_listing_inventory, sync_batch, text, system_log_cutoff,
    verified_image_url, IMAGE_AGENT_NAME_PREFIX, title_keyword_fallback,
)

from .scout_dispatch import assignment, dashboard
from .title_screening import sms_flags
from .unified_marketplace import (
    amazon_day_group_counts,
    amazon_observed_day_counts,
    apply_unified_amazon_bulk,
    build_amazon_listings_query,
    compose_unified_summary,
    diagnose_amazon_visibility,
    merge_unified_pages,
    normalize_marketplace,
    resolve_amazon_identity,
    resolve_amazon_preflight_source,
    resolve_amazon_virtual_listing,
    serialize_amazon_unified_item,
    tenant_has_amazon_activity,
    unified_freshness,
    wrap_amazon_rows,
    write_unified_amazon_later,
    write_unified_amazon_pick,
)

router = APIRouter(prefix="/api/v1/etsy-spy", tags=["etsy-spy"])
READ = require_permission("etsy_spy.read")
MANAGE = require_permission("etsy_spy.manage")
MAX_CSV_ROWS = 20_000
VIETNAM_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
OBSERVED_DAY_START = time(6, 0)

def freshness(db: Session, tenant: str) -> dict[str, Any]:
    rows = db.scalars(select(Agent).where(
        Agent.tenant_id == tenant, Agent.active.is_(True),
        ~Agent.name.startswith(IMAGE_AGENT_NAME_PREFIX),
    )).all()
    recent = max((a.last_seen_at for a in rows if a.last_seen_at), default=None)
    synced = max((a.last_synced_at for a in rows if a.last_synced_at), default=None)
    now = utcnow()
    def age(value):
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return (now - value).total_seconds()
    status = ("never_synced" if synced is None else
              "offline" if recent is None or age(recent) > 120 else
              "sync_delayed" if age(synced) > 300 else "online")
    return {"source_status": status, "last_synced_at": synced,
            "last_seen_at": recent, "agent_count": len(rows),
            "online_agents": sum(1 for a in rows if a.last_seen_at and age(a.last_seen_at) <= 120)}


def count(db: Session, model: Any, tenant: str, conditions: list[Any] | None = None) -> int:
    return int(db.scalar(select(func.count()).select_from(model).where(
        model.tenant_id == tenant, *(conditions or [])
    )) or 0)


def _paged(db: Session, query: Any, total_query: Any, page: int, size: int) -> tuple[list, int]:
    total = int(db.scalar(total_query) or 0)
    rows = db.execute(query.limit(size).offset((page - 1) * size)).all()
    return rows, total


def _response(items: list, total: int, page: int, page_size: int, fresh: dict) -> dict:
    return jsonable_encoder({
        "items": items, "page": page, "page_size": page_size, "total": total,
        "pages": (total + page_size - 1) // page_size,
        "last_synced_at": fresh["last_synced_at"],
        "source_status": fresh["source_status"],
    })


def _direction(value: str):
    return asc if value == "asc" else desc


def _tm_label(check: Trademark | None) -> str:
    if check is None:
        return "pending"
    if check.status not in {"complete", "cached", "checked"}:
        return "pending" if check.status in {"pending", "running"} else "unverified"
    if check.live_count > 0:
        return "LIVE"
    if check.unknown_count or check.risk == "warning":
        return "review"
    if check.dead_count > 0:
        return "DEAD"
    return "no_match"


def _normalized_phrase(value: str) -> str:
    """Case-insensitive whole-word/phrase match, ignoring ASCII punctuation."""
    return " ".join(re.findall(r"[a-z0-9]+", str(value).casefold()))[:120]


BLACKLIST_PHRASE_LIMIT = 2_000


def _is_postgresql(db: Session) -> bool:
    return db.get_bind().dialect.name == "postgresql"


def _blacklist_condition(tenant: str, *, pg_array: bool = False):
    # Portable SQL for PostgreSQL and SQLite test fixtures. Preserve phrase
    # boundaries: 'cat' must not match 'caterpillar'. The source row is never
    # deleted; removing a phrase restores its visibility.
    if pg_array:
        # Aggregate once per tenant/request and normalize all non-alphanumeric
        # punctuation identically to _normalized_phrase().
        normalized_title = func.trim(
            func.regexp_replace(
                func.lower(func.coalesce(Listing.title, "")),
                r"[^a-z0-9]+",
                " ",
                "g",
            )
        )
        padded = literal(" ") + normalized_title + literal(" ")
        patterns = select(func.array_agg(literal("% ") + Blacklist.phrase + literal(" %"))).where(
            Blacklist.tenant_id == tenant).scalar_subquery()
        return not_(func.coalesce(padded.like(any_(cast(patterns, ARRAY(Text)))), False))
    # Flat AST depth for SQLite's 100-frame Lemon parser stack while matching
    # all ASCII punctuation identically to _normalized_phrase(). Blacklist.phrase
    # contains only [a-z0-9 ] tokens, so it has no regex metacharacters.
    title = func.lower(func.coalesce(Listing.title, ""))
    pattern = (
        literal(r"(^|[^a-z0-9])")
        + func.replace(Blacklist.phrase, " ", r"[^a-z0-9]+")
        + literal(r"([^a-z0-9]|$)")
    )
    forbidden = (
        select(literal(1))
        .select_from(Blacklist)
        .where(Blacklist.tenant_id == tenant, title.regexp_match(pattern))
        .exists()
    )
    return not_(forbidden)


def _blacklist_view(db: Session, tenant: str) -> dict:
    phrases = list(db.scalars(select(Blacklist.phrase).where(
        Blacklist.tenant_id == tenant).order_by(Blacklist.phrase)).all())
    fingerprint = hashlib.sha256("\n".join(phrases).encode("utf-8")).hexdigest()[:16]
    return {"phrases": phrases, "revision": fingerprint, "count": len(phrases)}


def _valid_source_badge(source: str):
    """Do not borrow a badge from another Search/Shop observation."""
    allowed = ("bestseller", "popular now")
    if source == "search":
        return and_(Listing.has_search.is_(True),
                    func.lower(func.trim(func.coalesce(Listing.search_badge, ""))).in_(allowed))
    return and_(Listing.has_shop.is_(True),
                func.lower(func.trim(func.coalesce(Listing.badge, ""))).in_(allowed))


def _seasonal_listing_condition(source: str | None = None, *, pairs: Any = None):
    return future_occasion_condition(Listing, Keyword.__table__, source=source, pairs=pairs)


def _shop_reviews_condition():
    """Mirror Scout's persisted Shop proof, not an obsolete first-20 cap."""
    discovery = Listing.metadata_json["shopReviewDiscovery"]
    review_source = and_(Listing.shop_position.is_(None),
                         discovery["version"].as_integer() == 1,
                         discovery["page"].as_integer().between(1, 10000),
                         discovery["stars"].as_integer().in_((4, 5)))
    shop_url = func.coalesce(Listing.source_shop_url, "").regexp_match(
        r"^https://(?:www[.])?etsy[.]com/shop/[A-Za-z0-9_-]{3,100}(?:[/?#].*)?$")
    return and_(
        Listing.source_kind == "shop",
        Listing.has_shop.is_(True), shop_url,
        or_(Listing.shop_position >= 1, review_source),
        Listing.cart_lower_bound.is_(True),
        Listing.in_carts >= 20,
        Listing.item_reviews > 3,
    )


def _qualified_listing_condition(*, pairs: Any = None):
    """Own-source badge+demand, verified Shop carts/reviews, or Future Occasion."""
    badge_demand = and_(
        or_(Listing.views24h > 5, Listing.in_carts >= 20),
        or_(_valid_source_badge("search"), _valid_source_badge("shop")),
    )
    return or_(badge_demand, _shop_reviews_condition(), _seasonal_listing_condition(pairs=pairs))


def _source_qualified_condition(source: str, *, pairs: Any = None):
    # The source facet/count must include the same source-owned Shop review
    # fallback as Eligible. Do not borrow badge or review evidence across sources.
    badge_demand = and_(_valid_source_badge(source),
                        or_(Listing.views24h > 5, Listing.in_carts >= 20))
    if source == "shop":
        return or_(badge_demand, _shop_reviews_condition(), _seasonal_listing_condition(source, pairs=pairs))
    return or_(badge_demand, _seasonal_listing_condition(source, pairs=pairs))


def _picked_condition(tenant: str):
    # One selection per tenant and Etsy Listing ID, regardless of the
    # number of sessions, keywords or Search/Shop observations.
    return Listing.listing_key.in_(
        select(Picked.listing_key).where(Picked.tenant_id == tenant)
    )


def _later_condition(tenant: str):
    # Matching is materialized once per Etsy Listing ID. Dismissals persist.
    return Listing.listing_key.in_(
        select(LaterMatch.listing_key).where(
            LaterMatch.tenant_id == tenant,
            LaterMatch.state == "matched",
        )
    )


def _auto_later_substrings(configured: set[str]) -> tuple[str, ...]:
    tokens: set[str] = set()
    for code in configured:
        for phrase in EXPLICIT_OCCASIONS.get(code, ()):
            words = re.findall(r"[a-z0-9]+", phrase.lower())
            if words:
                tokens.add(max(words, key=len))
    return tuple(sorted(tokens))


def _auto_later_ids(tenant: str, listing_keys: list[str] | set[str] | None = None):
    """IDs with a single, unambiguous title-owned target occasion.

    A source keyword does not identify the artwork's occasion. Across
    Search/Shop aliases of ONE listing ID, any conflicting explicit
    occasion vetoes auto-Later for the entire listing. SQL and the
    response-label helper use the same title-only phrase vocabulary.
    """
    source = aliased(Listing)
    configured = {value.lower() for value in keywords_for_tenant(tenant)}
    if not configured:
        return select(source.listing_key).where(literal(False))
    flags = {
        code: func.max(case((title_occasion_sql(source, code), 1), else_=0))
        for code in ("thanksgiving", "halloween")
    }
    other = func.max(case((other_occasion_sql(source), 1), else_=0))
    query = select(source.listing_key).where(
        source.tenant_id == tenant,
        source.is_current.is_(True),
    )
    if listing_keys is not None:
        # Restrict BEFORE aggregating title evidence. All current aliases
        # for each requested ID still vote, including conflicting occasions.
        query = query.where(source.listing_key.in_(listing_keys))
    else:
        # Cheap substring prefilter by listing_key: skips running 3 regexes
        # on ~98% of non-seasonal titles while still letting ALL current
        # aliases of every candidate listing_key vote on conflicting occasions.
        substrings = _auto_later_substrings(configured)
        if substrings:
            candidate = aliased(Listing)
            lowered = func.lower(func.coalesce(candidate.title, ""))
            candidate_keys = select(candidate.listing_key).where(
                candidate.tenant_id == tenant,
                candidate.is_current.is_(True),
                or_(*(lowered.like(f"%{token}%") for token in substrings)),
            )
            query = query.where(source.listing_key.in_(candidate_keys))
    return query.group_by(source.listing_key).having(
        or_(*(flags[code] == 1 for code in configured)),
        other == 0,
        not_(and_(flags["thanksgiving"] == 1, flags["halloween"] == 1)),
    )


def _auto_later_condition(
    tenant: str, *, listing_keys: list[str] | set[str] | None = None,
):
    if not keywords_for_tenant(tenant):
        return literal(False)
    if listing_keys is not None:
        return Listing.listing_key.in_(_auto_later_ids(tenant, listing_keys))
    auto_cte = _auto_later_ids(tenant).cte()
    return Listing.listing_key.in_(select(auto_cte.c.listing_key))


def _effective_picked_condition(tenant: str, *, auto_later: Any = None):
    # Explicit season routing takes visible precedence without destroying
    # previously Picked records or pending extraction provenance.
    auto = _auto_later_condition(tenant) if auto_later is None else auto_later
    return and_(_picked_condition(tenant), not_(auto))


def _effective_later_condition(tenant: str, *, auto_later: Any = None):
    auto = _auto_later_condition(tenant) if auto_later is None else auto_later
    return or_(_later_condition(tenant), auto)


def _auto_later_labels_for_ids(
    db: Session, tenant: str, listing_ids: set[str],
) -> dict[str, str]:
    if not listing_ids or not keywords_for_tenant(tenant):
        return {}
    rows = db.execute(select(
        Listing.listing_key, Listing.title, Listing.keyword,
    ).where(
        Listing.tenant_id == tenant,
        Listing.is_current.is_(True),
        Listing.listing_key.in_(listing_ids),
    )).all()
    return batch_auto_later_labels(tenant, rows)


def _blacklist_visible_count(db: Session, tenant: str):
    is_pg = _is_postgresql(db)
    return int(db.scalar(select(func.count(func.distinct(Listing.listing_key))).where(
        Listing.tenant_id == tenant, Listing.is_current.is_(True),
        ~Listing.title.ilike("%custom%"), _blacklist_condition(tenant, pg_array=is_pg),
        _qualified_listing_condition(), not_(_picked_condition(tenant)))) or 0)


@router.get("/blacklist")
def list_blacklist(principal: CurrentPrincipal = Depends(READ),
                   db: Session = Depends(get_db)):
    return _blacklist_view(db, principal.active_tenant_id)


def _write_add_blacklist(db: Session, tenant: str, values: list[str]) -> dict:
    current = set(db.scalars(select(Blacklist.phrase).where(
        Blacklist.tenant_id == tenant)).all())
    if len(current | set(values)) > BLACKLIST_PHRASE_LIMIT:
        raise HTTPException(422, f"Blacklist limited to {BLACKLIST_PHRASE_LIMIT} phrases")
    new_phrases = set(values) - current
    if new_phrases:
        now = utcnow()
        for phrase in new_phrases:
            db.add(Blacklist(tenant_id=tenant, phrase=phrase, created_at=now))
        db.commit()
    return {**_blacklist_view(db, tenant),
            "visible_products": _blacklist_visible_count(db, tenant)}


@router.post("/blacklist")
async def add_blacklist(request: Request, principal: CurrentPrincipal = Depends(MANAGE),
                        db: Session = Depends(get_db)):
    body = await request.json()
    raw = body.get("phrases") if isinstance(body, dict) else None
    if not isinstance(raw, list) or not 1 <= len(raw) <= 40:
        raise HTTPException(422, "Provide 1-40 blacklist phrases")
    values = []
    for item in raw:
        if not isinstance(item, str) or len(item) > 150:
            raise HTTPException(422, "Invalid blacklist phrase")
        phrase = _normalized_phrase(item)
        if len(phrase) < 2:
            raise HTTPException(422, "Blacklist phrase must contain at least 2 characters")
        values.append(phrase)
    return await run_in_threadpool(_write_add_blacklist, db, principal.active_tenant_id, values)


@router.delete("/blacklist/{phrase}")
def remove_blacklist(phrase: str, principal: CurrentPrincipal = Depends(MANAGE),
                     db: Session = Depends(get_db)):
    normalized = _normalized_phrase(phrase)
    if normalized:
        item = db.get(Blacklist, (principal.active_tenant_id, normalized))
        if item is not None:
            db.delete(item)
            db.commit()
    return {**_blacklist_view(db, principal.active_tenant_id),
            "visible_products": _blacklist_visible_count(db, principal.active_tenant_id)}


def _win_keyword_value(raw: Any) -> str:
    """Keep human-entered wording and punctuation, de-duplicate case-insensitively."""
    if not isinstance(raw, str) or len(raw) > 220:
        raise HTTPException(422, "Win Keyword must be a string of at most 220 characters")
    keyword = " ".join(raw.split())
    if len(keyword) < 2 or len(keyword) > 220:
        raise HTTPException(422, "Win Keyword must contain 2-220 characters")
    return keyword


def _win_keyword_view(db: Session, tenant: str) -> dict:
    rows = db.scalars(
        select(WinKeyword).where(WinKeyword.tenant_id == tenant)
        .order_by(WinKeyword.keyword_key)
    ).all()
    return {"keywords": [row.keyword for row in rows], "count": len(rows)}


@router.get("/win-keywords")
def list_win_keywords(
    principal: CurrentPrincipal = Depends(READ), db: Session = Depends(get_db),
):
    return _win_keyword_view(db, principal.active_tenant_id)


def _write_add_win_keywords(db: Session, tenant: str, keywords: dict[str, str]) -> dict:
    current = set(db.scalars(select(WinKeyword.keyword_key)
                             .where(WinKeyword.tenant_id == tenant)).all())
    if len(current | set(keywords)) > 1000:
        raise HTTPException(422, "Win Keyword list is limited to 1000 entries")
    added = False
    now = utcnow()
    for key, keyword in keywords.items():
        if key not in current:
            db.add(WinKeyword(tenant_id=tenant, keyword_key=key,
                              keyword=keyword, created_at=now))
            added = True
    if added:
        db.commit()
    return _win_keyword_view(db, tenant)


@router.post("/win-keywords")
async def add_win_keywords(
    request: Request, principal: CurrentPrincipal = Depends(MANAGE),
    db: Session = Depends(get_db),
):
    payload = await request.json()
    raw = payload.get("keywords") if isinstance(payload, dict) else None
    if not isinstance(raw, list) or not 1 <= len(raw) <= 40:
        raise HTTPException(422, "Provide 1-40 Win Keywords")
    keywords: dict[str, str] = {}
    for item in raw:
        keyword = _win_keyword_value(item)
        keywords.setdefault(keyword.casefold(), keyword)
    return await run_in_threadpool(_write_add_win_keywords, db, principal.active_tenant_id, keywords)


def _write_remove_win_keyword(db: Session, tenant: str, keyword: str) -> dict:
    item = db.get(WinKeyword, (tenant, keyword.casefold()))
    if item is not None:
        db.delete(item)
        db.commit()
    return _win_keyword_view(db, tenant)


@router.delete("/win-keywords")
async def remove_win_keyword(
    request: Request, principal: CurrentPrincipal = Depends(MANAGE),
    db: Session = Depends(get_db),
):
    payload = await request.json()
    keyword = _win_keyword_value(payload.get("keyword") if isinstance(payload, dict) else None)
    return await run_in_threadpool(_write_remove_win_keyword, db, principal.active_tenant_id, keyword)


def _parent_keyword_name(raw: Any) -> str:
    if not isinstance(raw, str) or len(raw) > 180:
        raise HTTPException(422, "Parent keyword must be a string of 2-180 characters")
    name = " ".join(raw.split())
    if len(name) < 2 or len(name) > 180:
        raise HTTPException(422, "Parent keyword must be 2-180 characters")
    return name


def _parent_keyword_key(name: str) -> str:
    return name.casefold()


def _parent_keyword_items(db: Session, tenant: str) -> dict:
    # Historical root nodes remain read-only. Manually configured settings
    # override the display and scheduler priority without rewriting Scout rows.
    # Priority 0 is the non-prioritized mode; it sorts last and is still sent
    # to Windows Agent (never silently deleted or excluded from Scout history).
    roots = db.execute(select(Keyword.keyword).where(
        Keyword.tenant_id == tenant, Keyword.parent_id.is_(None),
        Keyword.depth == 0).order_by(desc(Keyword.updated_at)).limit(20_000)).scalars()
    items: dict[str, dict] = {}
    for raw in roots:
        name = " ".join((raw or "").split())
        if len(name) < 2 or len(name) > 180:
            continue
        key = _parent_keyword_key(name)
        if key not in items:
            items[key] = {"keyword": name, "keywordKey": key, "priority": 50,
                          "source": "observed", "occurrences": 0}
        items[key]["occurrences"] += 1
    rows = db.scalars(select(ParentKeyword).where(
        ParentKeyword.tenant_id == tenant)).all()
    for row in rows:
        previous = items.get(row.keyword_key)
        items[row.keyword_key] = {
            "keyword": row.keyword, "keywordKey": row.keyword_key,
            "priority": row.priority, "source": row.source,
            "occurrences": previous["occurrences"] if previous else 0,
        }
    ordered = sorted(items.values(), key=lambda item: (
        -item["priority"], item["keyword"].casefold()))
    fingerprint = hashlib.sha256("|".join(
        f'{item["keywordKey"]}:{item["priority"]}:{item["source"]}'
        for item in ordered).encode("utf-8")).hexdigest()[:16]
    return {"items": ordered, "count": len(ordered), "revision": fingerprint}


@router.get("/parent-keywords")
def list_parent_keywords(
    principal: CurrentPrincipal = Depends(READ), db: Session = Depends(get_db),
):
    return _parent_keyword_items(db, principal.active_tenant_id)


async def _upsert_parent_keyword(request: Request, tenant: str, db: Session) -> dict:
    try:
        body = await request.json()
    except (ValueError, TypeError):
        raise HTTPException(422, "JSON object required") from None
    if not isinstance(body, dict):
        raise HTTPException(422, "JSON object required")
    name = _parent_keyword_name(body.get("keyword"))
    priority = body.get("priority", 50)
    # Zero explicitly means normal/non-prioritized, while 1..100 retains the
    # existing Windows Agent ranking contract; no schema or data migration.
    if isinstance(priority, bool) or not isinstance(priority, int) or not 0 <= priority <= 100:
        raise HTTPException(422, "Priority must be an integer from 0 to 100")
    key = _parent_keyword_key(name)
    row = db.get(ParentKeyword, (tenant, key))
    if row is None:
        current = _parent_keyword_items(db, tenant)
        if key not in {entry["keywordKey"] for entry in current["items"]} and current["count"] >= 200:
            raise HTTPException(422, "Parent keyword list limited to 200 entries")
        origin = "observed" if any(entry["keywordKey"] == key for entry in current["items"]) else "manual"
        db.add(ParentKeyword(tenant_id=tenant, keyword_key=key, keyword=name,
                             priority=priority, source=origin,
                             created_at=utcnow(), updated_at=utcnow()))
    else:
        row.priority = priority
        row.updated_at = utcnow()
    db.commit()
    return _parent_keyword_items(db, tenant)


@router.post("/parent-keywords")
async def add_parent_keyword(
    request: Request, principal: CurrentPrincipal = Depends(MANAGE),
    db: Session = Depends(get_db),
):
    return await _upsert_parent_keyword(request, principal.active_tenant_id, db)


@router.put("/parent-keywords")
async def update_parent_priority(
    request: Request, principal: CurrentPrincipal = Depends(MANAGE),
    db: Session = Depends(get_db),
):
    return await _upsert_parent_keyword(request, principal.active_tenant_id, db)


def scout_day(moment: datetime) -> date:
    return (moment.astimezone(VIETNAM_TZ) - timedelta(hours=OBSERVED_DAY_START.hour)).date()


def _observed_day_bounds(day: date) -> tuple[datetime, datetime]:
    """The Vietnamese calendar day begins at 06:00, with an exclusive end."""
    start = datetime.combine(day, OBSERVED_DAY_START, tzinfo=VIETNAM_TZ)
    end = datetime.combine(day + timedelta(days=1), OBSERVED_DAY_START, tzinfo=VIETNAM_TZ)
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


def _state_day_condition(
    tenant: str, pick_state: str, since: datetime, before: datetime, *,
    auto_later: Any = None,
):
    """The date belongs to the selected parent: observed, Picked, or Later action."""
    if pick_state == "picked":
        return (select(literal(1)).select_from(Picked).where(
            Picked.tenant_id == tenant, Picked.listing_key == Listing.listing_key,
            Picked.picked_at >= since, Picked.picked_at < before,
        ).exists())
    if pick_state == "later":
        manual_day = (select(literal(1)).select_from(LaterMatch).where(
            LaterMatch.tenant_id == tenant, LaterMatch.listing_key == Listing.listing_key,
            LaterMatch.state == "matched",
            LaterMatch.updated_at >= since, LaterMatch.updated_at < before,
        ).exists())
        if not keywords_for_tenant(tenant):
            return manual_day
        manual_exists = (select(literal(1)).select_from(LaterMatch).where(
            LaterMatch.tenant_id == tenant,
            LaterMatch.listing_key == Listing.listing_key,
            LaterMatch.state == "matched",
        ).exists())
        # Auto-Later is classified from current title/keyword observations;
        # use the latest active observation date for one Listing ID only if
        # no pre-existing manual Later action date exists.
        active = aliased(Listing)
        newest_observation = select(func.max(active.observed_at)).where(
            active.tenant_id == tenant,
            active.listing_key == Listing.listing_key,
            active.is_current.is_(True),
        ).scalar_subquery()
        auto = _auto_later_condition(tenant) if auto_later is None else auto_later
        return or_(
            manual_day,
            and_(not_(manual_exists), auto,
                 newest_observation >= since,
                 newest_observation < before),
        )
    return and_(Listing.observed_at >= since, Listing.observed_at < before)


def _listing_state_conditions(
    tenant: str, pick_state: str = "eligible", observed_day: date | None = None,
    *, pg_array: bool = False,
    listing_keys: list[str] | set[str] | None = None,
    occasion_pairs: Any = None,
) -> list[Any]:
    """One source of truth for the table, daily counts and topic groups."""
    if pick_state not in {"eligible", "picked", "later"}:
        raise HTTPException(422, "Invalid product view")
    # Equivalent disjoint state predicates; evaluate seasonal routing only once.
    picked = _picked_condition(tenant)
    manual_later = _later_condition(tenant)
    auto_later = _auto_later_condition(tenant, listing_keys=listing_keys)
    membership = (
        and_(picked, not_(auto_later)) if pick_state == "picked"
        else or_(auto_later, and_(not_(picked), manual_later)) if pick_state == "later"
        else and_(not_(picked), not_(manual_later), not_(auto_later))
    )
    condition = [Listing.tenant_id == tenant, membership]
    if listing_keys is not None:
        condition.append(Listing.listing_key.in_(listing_keys))
    # Picked is a durable, explicit user selection. Blacklist, Scout expiry,
    # source qualification and Custom filters govern DISCOVERY, not access to
    # already selected records and their existing private design PNGs.
    # Keep those discovery guards unchanged for Eligible and Later.
    if pick_state != "picked":
        condition.extend((
            Listing.is_current.is_(True),
            ~Listing.title.ilike("%custom%"),
            _blacklist_condition(tenant, pg_array=pg_array),
            _qualified_listing_condition(pairs=occasion_pairs),
        ))
    if observed_day is not None:
        since, before = _observed_day_bounds(observed_day)
        condition.append(_state_day_condition(
            tenant, pick_state, since, before, auto_later=auto_later,
        ))
    return condition


def _listings_query(
    tenant: str, *, q: str = "", session_id: str | None = None,
    source: str = "", badge: str = "", tm: str = "",
    sort: str = "observedAt", direction: str = "desc",
    pick_state: str = "eligible", observed_day: date | None = None,
    group_key: str = "", image_gallery: bool = False,
    listing_ideas: str = "", persisted_rank: bool = False,
) -> tuple[Any, Any]:
    shared_pairs = (
        future_occasion_pairs(Keyword.__table__)
        if not image_gallery and pick_state != "picked" and source in {"search", "shop"}
        else None
    )
    if image_gallery:
        # Keep the existing Picked ACL while bypassing discovery-only seasonal routing.
        if pick_state != "picked" or observed_day is not None or group_key:
            raise HTTPException(422, "Image gallery requires Picked scope and all days")
        condition = [Listing.tenant_id == tenant, _picked_condition(tenant),
            select(literal(1)).select_from(ListingImage).where(
                ListingImage.tenant_id == tenant,
                ListingImage.listing_key == Listing.listing_key,
            ).exists()]
    else:
        condition = _listing_state_conditions(
            tenant, pick_state, observed_day,
            pg_array=persisted_rank, occasion_pairs=shared_pairs,
        )
    group_keys = None
    if group_key:
        if group_key not in GROUP_LABELS:
            raise HTTPException(422, "Invalid occasion group filter")
        # Every Etsy Listing ID belongs to one deterministic group in its
        # parent status and selected day, regardless of repeated source rows.
        rank = GROUP_RANKS.get(group_key, len(CATEGORY_GROUPS))
        if persisted_rank:
            # One narrow, materialized parent/day scope, shared by the
            # occasion aggregate and the matching source observations.
            identity = tuple(Listing.__table__.primary_key.columns)
            scoped = select(*identity, Listing.occasion_rank_v4.label("rank")).where(
                *condition).cte("etsy_occasion_scope").prefix_with("MATERIALIZED", dialect="postgresql")
            ranks = select(scoped.c.listing_key).group_by(scoped.c.listing_key).having(
                func.min(scoped.c.rank) == rank)
            members = select(*(scoped.c[col.key] for col in identity)).where(
                scoped.c.listing_key.in_(ranks))
            condition = [tuple_(*identity).in_(members)]
        else:
            ranks = _day_group_listing_ranks(tenant, observed_day, pick_state=pick_state)
            group_keys = select(ranks.c.listing_key).where(ranks.c.rank == rank)
            if pick_state not in {"eligible", "later", "picked"}:
                condition.append(Listing.listing_key.in_(group_keys))
    if q:
        condition.append(or_(Listing.title.ilike("%" + q[:160] + "%"),
                             Listing.keyword.ilike("%" + q[:160] + "%"),
                             Listing.listing_key == q.strip()[:150]))
    if session_id and session_id != "all":
        condition.append(Listing.source_session_id == session_id[:150])
    if source in {"search", "shop"}:
        condition.append(_source_qualified_condition(source, pairs=shared_pairs))
    if badge and badge != "all":
        # Match the source's respective badge, not a badge from another view.
        if source == "search":
            condition.append(Listing.search_badge.ilike(badge[:65]))
        elif source == "shop":
            condition.append(Listing.badge.ilike(badge[:65]))
        else:
            condition.append(or_(Listing.badge.ilike(badge[:65]),
                                 Listing.search_badge.ilike(badge[:65])))
    joined = and_(Trademark.tenant_id == Listing.tenant_id,
                  Trademark.agent_id == Listing.agent_id,
                  Trademark.check_id == Listing.tm_key,
                  Trademark.kind == "product")
    status = _tm_expression()
    tm_condition = status == tm if tm in {
        "LIVE", "DEAD", "no_match", "pending", "unverified", "review"} else None
    # Apply TM only to the chosen observation. Earlier results must not resurrect an old row.
    if tm == "attention":
        tm_condition = and_(status.in_(["LIVE", "review", "unverified"]),
                            Trademark.risk.is_distinct_from("common_word"))
    if tm == "common_word":
        tm_condition = and_(status == "LIVE", Trademark.risk == "common_word")
    if tm == "hide_live":
        tm_condition = status != "LIVE"
    if tm_condition is not None and pick_state not in {"eligible", "later", "picked"}:
        condition.append(tm_condition)

    # Rank current Eligible observations after search/source/tenant filters,
    # before totals, sorting and pagination. Keep historical rows intact.
    root = Listing
    rank_filter = None
    if pick_state in {"eligible", "later", "picked"}:
        order = (
            (Listing.is_current.desc(),) if pick_state == "picked" else ()
        ) + (
            Listing.observed_at.desc().nulls_last(),
            Listing.updated_at.desc().nulls_last(),
            Listing.agent_id, Listing.source_session_id,
            Listing.keyword, Listing.source_kind,
        )
        rank_label = f"{pick_state}_rank"
        ranked = select(
            Listing,
            func.row_number().over(
                partition_by=(Listing.tenant_id, Listing.listing_key),
                order_by=order,
            ).label(rank_label),
        )
        ranked = ranked.where(*condition).subquery(f"etsy_{pick_state}_ranked")
        root = aliased(Listing, ranked)
        rank_filter = ranked.c[rank_label] == 1
        joined = and_(
            Trademark.tenant_id == root.tenant_id,
            Trademark.agent_id == root.agent_id,
            Trademark.check_id == root.tm_key,
            Trademark.kind == "product",
        )
    cols = {
        "observedAt": root.observed_at, "keyword": root.keyword,
        "sourceKind": root.source_kind,
        "badge": func.coalesce(root.badge, root.search_badge),
        "bought24h": root.bought24h, "views24h": root.views24h,
        "inCarts": root.in_carts, "demandScore": root.demand_score,
        "pageTitle": func.lower(root.title), "tm": status,
    }
    column = cols.get(sort, root.observed_at)
    if pick_state in {"picked", "eligible"}:
        # These headers are real, tenant-scoped server-side sorts. A
        # browser-only sort would silently misorder all pages after the first.
        # Correlate on the one canonical Picked listing row, using existing
        # processing-job and saved-image indexes without joining extra rows.
        if sort == "design":
            column = (select(func.count(ProcessingJobModel.id)).where(
                ProcessingJobModel.tenant_id == tenant,
                ProcessingJobModel.entity_type == "etsy_listing",
                ProcessingJobModel.entity_id == root.listing_key,
                ProcessingJobModel.job_type == EXTRACTION_JOB_TYPE,
                ProcessingJobModel.status == "completed",
                ProcessingJobModel.cancellation_requested.is_(False),
            ).correlate(root).scalar_subquery())
        elif sort == "listingImageRecent":
            column = select(func.max(ListingImage.created_at)).where(
                ListingImage.tenant_id == tenant,
                ListingImage.listing_key == root.listing_key,
            ).correlate(root).scalar_subquery()
        elif sort in {"listingImage", "listingImageMuse", "listingImageExtension"}:
            image_count = select(func.count(ListingImage.slot)).where(
                ListingImage.tenant_id == tenant,
                ListingImage.listing_key == root.listing_key,
            )
            if sort != "listingImage":
                producer = "muse" if sort == "listingImageMuse" else "extension"
                image_count = image_count.where(image_generation_source_expression() == producer)
            column = image_count.correlate(root).scalar_subquery()
        elif sort == "videoUgc":
            # Match video_ugc_view exactly: count only the two verified
            # managed-Drive MP4 receipts, not submitted or unverified renders.
            # CamMuseJob has a tenant/listing composite PK, so this correlated
            # lookup remains one row per Picked listing across all pages.
            uploads = CamMuseJob.output_receipts["drive_uploads"]
            saved = []
            for ratio in ("9:16", "16:9"):
                receipt = uploads[ratio]
                valid = and_(
                    receipt["storageVerified"].as_boolean().is_(True),
                    receipt["storage_provider"].as_string() == "google_drive_managed",
                    func.coalesce(receipt["drive_file_id"].as_string(), "") != "",
                    func.coalesce(receipt["drive_folder_id"].as_string(), "") != "",
                )
                saved.append(case((valid, 1), else_=0))
            column = func.coalesce(select(saved[0] + saved[1]).where(
                CamMuseJob.tenant_id == tenant,
                CamMuseJob.listing_key == root.listing_key,
            ).correlate(root).scalar_subquery(), 0)
        elif sort == "tiktokListing":
            # Use the *latest* job, exactly as the table's preview projection
            # does, so an old success never outranks a newer failed retry.
            column = (select(case(
                (ProcessingJobModel.cancellation_requested.is_(True), 0),
                (ProcessingJobModel.status == "completed", 4),
                (ProcessingJobModel.status == "processing", 3),
                (ProcessingJobModel.status.in_(("pending", "retry")), 2),
                (ProcessingJobModel.status == "failed", 1),
                else_=0,
            )).where(
                ProcessingJobModel.tenant_id == tenant,
                ProcessingJobModel.entity_type == "etsy_listing",
                ProcessingJobModel.entity_id == root.listing_key,
                ProcessingJobModel.job_type == TIKTOK_LISTING_JOB_TYPE,
            ).order_by(ProcessingJobModel.created_at.desc(),
                       ProcessingJobModel.id.desc()).limit(1)
              .correlate(root).scalar_subquery())
        elif sort == "keywordSms":
            # SQLAlchemy JSON indexing supports both SQLite test DB and
            # PostgreSQL production. No array expansion or row multiplication.
            # The displayed title fallback remains sortable when missing.
            first_keyword = root.metadata_json["keywordSms"][0].as_string()
            column = func.lower(func.coalesce(first_keyword, root.title))
    query = select(root, Trademark).outerjoin(Trademark, joined)
    total = select(func.count()).select_from(root).outerjoin(Trademark, joined)
    if sort == "listingIdeas":
        from .sms_listing_idea_lifecycle import sort_keys as sms_idea_sort_keys
        idea_keys = sms_idea_sort_keys(tenant)
        query = query.outerjoin(idea_keys, idea_keys.c.listing_key == root.listing_key)
        column = idea_keys.c.idea_number
    if rank_filter is not None:
        query = query.where(rank_filter)
        total = total.where(rank_filter)
        # Keep the expensive topic CASE outside the source-row ranking
        # subquery. SQLite otherwise overflows its SQL parser stack.
        if group_keys is not None:
            query = query.where(root.listing_key.in_(group_keys))
            total = total.where(root.listing_key.in_(group_keys))
        if pick_state == "eligible" and tm in ("sms", "attention", "hide_live"):
            from .title_screening import feed
            config = feed()
            sms_filter = literal(False)
            if config and config["dropped"]:
                allowed = select(Agent.id).where(Agent.tenant_id == tenant,
                    Agent.id == config["agent_id"], Agent.active.is_(True)).exists()
                sms_filter = and_(allowed, root.listing_key.in_(list(config["dropped"])))
            if tm == "sms":
                tm_condition = sms_filter
            elif tm == "hide_live":
                tm_condition = and_(tm_condition, not_(sms_filter))
            else:
                tm_condition = or_(tm_condition, sms_filter)
        if tm in {"LIVE", "hide_live", "no_match", "attention"}:
            from sqlalchemy.orm import aliased as _aliased
            DesignTM = _aliased(Trademark)
            design_live = select(literal(1)).where(
                DesignTM.tenant_id == tenant,
                DesignTM.agent_id == "cam-design-tm-v2",
                DesignTM.check_id.in_(
                    (literal("lst:") + root.listing_key, literal("mck:") + root.listing_key)
                ),
                DesignTM.live_count > 0,
            ).correlate(root).exists()
            if tm == "LIVE":
                tm_condition = or_(tm_condition, design_live)
            elif tm == "hide_live":
                tm_condition = and_(tm_condition, not_(design_live))
            elif tm == "no_match":
                tm_condition = and_(tm_condition, not_(design_live))
            elif tm == "attention":
                tm_condition = or_(tm_condition, design_live)
        if tm_condition is not None:
            query = query.where(tm_condition)
            total = total.where(tm_condition)
    else:
        query = query.where(*condition)
        total = total.where(*condition)
    # Filter the canonical rows and count before pagination. Existing callers
    # without this Picked-only UI filter retain their previous behavior.
    if listing_ideas:
        from .sms_listing_idea_lifecycle import LISTING_IDEA_FILTERS, listing_idea_bucket
        if pick_state != "picked" or image_gallery or listing_ideas not in LISTING_IDEA_FILTERS:
            raise HTTPException(422, "Invalid Picked Listing Ideas filter")
        if listing_ideas != "all":
            predicate = listing_idea_bucket(tenant, root.listing_key).in_(LISTING_IDEA_FILTERS[listing_ideas])
            query = query.where(predicate)
            total = total.where(predicate)
    # Unknown values (including a missing TikTok draft) stay at the end in
    # both directions; stable tie-breakers make cross-page sorting deterministic.
    query = query.order_by(column.is_(None), _direction(direction)(column),
                           root.source_session_id, root.keyword, root.listing_key)
    return query, total




def _day_group_listing_ranks(tenant: str, day: date | None, *, pick_state: str = "eligible",
                             persisted_rank: bool = False):
    """Exclusive topic per Listing ID, for one day or the entire parent scope."""
    # PG uses the current versioned generated rank. The portable SQLite fallback
    # preserves test/local semantics without requiring PG-only DDL.
    rank = Listing.occasion_rank_v4 if persisted_rank else category_rank_expression(Listing)
    return select(
        Listing.listing_key.label("listing_key"),
        func.min(rank).label("rank"),
    ).where(*_listing_state_conditions(tenant, pick_state, day,
                                        pg_array=persisted_rank)).group_by(
        Listing.listing_key
    ).cte("etsy_day_group_ranks").prefix_with("MATERIALIZED", dialect="postgresql")

def _tm_expression():
    from sqlalchemy import case
    return case(
        (Trademark.check_id.is_(None), "pending"),
        (Trademark.status.in_(["pending", "running"]), "pending"),
        (or_(Trademark.status.is_(None), Trademark.status.notin_(["complete", "cached", "checked"])), "unverified"),
        (Trademark.live_count > 0, "LIVE"),
        (or_(Trademark.unknown_count > 0, Trademark.risk == "warning"), "review"),
        (Trademark.dead_count > 0, "DEAD"),
        else_="no_match",
    )


def _listing_item(
    row: Listing, check: Trademark | None, *, picked: bool = False,
    later_match: LaterMatch | None = None, later_manual: bool = False,
    auto_later_keyword: str | None = None,
) -> dict:
    metadata = row.metadata_json if isinstance(row.metadata_json, dict) else {}
    sms = metadata.get("keywordSms")
    sms = [keyword for keyword in sms if isinstance(keyword, str) and keyword.strip()] if isinstance(sms, list) else []
    fallback = title_keyword_fallback(row.title) if not sms else ""
    sms_status = metadata.get("keywordSmsStatus") if sms else ("title_fallback" if fallback else (metadata.get("keywordSmsStatus") or "not_checked"))
    sms_values = sms or ([fallback] if fallback else [])
    sms_query = metadata.get("keywordSmsQuery") if sms else (fallback or metadata.get("keywordSmsQuery", ""))
    sms_checked_at = metadata.get("keywordSmsCheckedAt")
    commercial_fields = {}
    if commercial.enabled(getattr(row, "tenant_id", None)):
        sms_values = commercial.adapt_keywords(sms_values, require_target=True)
        sms_query = commercial.adapt_keyword(sms_query, require_target=True)
        # Derived phrases are not exact Etsy autocomplete observations.
        sms_status = "c1717_adapted" if sms_values else "not_checked"
        sms_checked_at = None
        commercial_fields = {"targetGarment": commercial.GARMENT,
                             "commercialCopyPolicy": commercial.POLICY,
                             "keywordSmsSourceStatus": metadata.get("keywordSmsStatus")}
    return {
        **commercial_fields,
        "marketplace": "etsy",
        "sessionId": row.source_session_id, "keyword": row.keyword,
        "sourceKind": row.source_kind,
        "sourceKinds": [kind for kind, present in (
            ("search", row.has_search), ("shop", row.has_shop)) if present],
        "listingKey": row.listing_key, "picked": picked,
        "later": bool((later_match is not None or auto_later_keyword) and not picked),
        "laterManual": later_manual and not auto_later_keyword,
        "laterReason": ("Tự động Later theo keyword: " + auto_later_keyword)
            if auto_later_keyword else later_match.reason if later_match else None,
        "laterScore": 100 if auto_later_keyword else
            later_match.score if later_match else None,
        "laterSeedKey": None if auto_later_keyword else
            later_match.seed_listing_key if later_match else None,
        "laterAutoKeyword": auto_later_keyword,
        "pageTitle": row.title, "url": row.url, "badge": row.badge,
        "thumbnailUrl": verified_image_url(metadata.get("thumbnailUrl")),
        "fullImageUrl": verified_image_url(metadata.get("fullImageUrl")),
        "searchBadge": row.search_badge, "bought24h": row.bought24h,
        "views24h": row.views24h, "inCarts": row.in_carts,
        "itemReviews": row.item_reviews, "cartLowerBound": row.cart_lower_bound,
        "demandScore": row.demand_score, "shopPosition": row.shop_position,
        "shopReviewDiscovery": metadata.get("shopReviewDiscovery")
            if isinstance(metadata.get("shopReviewDiscovery"), dict) else None,
        "searchPosition": row.search_position, "sourceShopUrl": row.source_shop_url,
        "bestseller": row.bestseller, "observedAt": row.observed_at,
        "metadata": row.metadata_json,
        "reviewAssessment": metadata.get("reviewAssessment")
            if isinstance(metadata.get("reviewAssessment"), dict) else None,
        "keywordSms": sms_values,
        "keywordSmsQuery": sms_query,
        "keywordSmsStatus": sms_status,
        "keywordSmsCheckedAt": sms_checked_at,
        "tm": _tm_label(check), "tmStatus": check.status if check else "pending",
        "tmCommonWord": bool(check and check.risk == "common_word"),
        "tmSource": check.source if check else None,
        "tmCheckedAt": check.checked_at if check else None,
        "tmSourceAsOf": check.source_as_of if check else None,
        "tmMatches": check.matched_json if check and _tm_label(check) in {"LIVE", "DEAD", "review", "unverified"} else [],
    }


@router.get("/summary")
def summary(
    marketplace: str = "all",
    principal: CurrentPrincipal = Depends(READ), db: Session = Depends(get_db),
):
    mkt = normalize_marketplace(marketplace)
    tenant = principal.active_tenant_id
    is_pg = _is_postgresql(db)
    fresh = freshness(db, tenant)
    shared_pairs = future_occasion_pairs(Keyword.__table__)
    auto_cond = _auto_later_condition(tenant)
    active = [Listing.tenant_id == tenant, Listing.is_current.is_(True),
              ~Listing.title.ilike("%custom%"), _blacklist_condition(tenant, pg_array=is_pg),
              _qualified_listing_condition(pairs=shared_pairs)]
    # Same denominator as the Windows Diagnostics: unique Etsy Listing IDs.
    # A listing may be discovered in *both* Search and Shop.
    unique = func.count(func.distinct(Listing.listing_key))
    picked_filter = _effective_picked_condition(tenant, auto_later=auto_cond)
    later_filter = _effective_later_condition(tenant, auto_later=auto_cond)
    selected = [Listing.tenant_id == tenant, picked_filter]
    # Count the same distinct durable Picked listings, with the exact same
    # lifecycle classification as the Listing Ideas table filter. A product
    # with several Idea rows belongs to only one group.
    from .sms_listing_idea_lifecycle import listing_idea_bucket
    picked_keys = select(Listing.listing_key).where(*selected).distinct().subquery()
    idea_bucket = listing_idea_bucket(tenant, picked_keys.c.listing_key).label("idea_bucket")
    picked_ideas = {"unlisted": 0, "listed": 0, "discarded": 0}
    for bucket, amount in db.execute(
        select(idea_bucket, func.count()).select_from(picked_keys).group_by("idea_bucket")
    ):
        picked_ideas[bucket] = int(amount)
    picked_count = sum(picked_ideas.values())
    # Read-only Etsy source URL completeness for the SAME durable Picked
    # denominator as /listings, including archived/blacklisted observations.
    # Missing Etsy CDN URLs are distinct from reviewed design PNG artifacts.
    picked_sources = {}
    for listing_key, metadata in db.execute(
        select(Listing.listing_key, Listing.metadata_json)
        .where(*selected)
    ):
        source = metadata if isinstance(metadata, dict) else {}
        thumb = verified_image_url(source.get("thumbnailUrl"))
        full = verified_image_url(source.get("fullImageUrl"))
        # Older CAM projection mirrors a thumbnail into fullImageUrl when
        # no full URL was supplied. That alias is not full-size evidence.
        full_size_alias = bool(full and re.search(
            r"/il_(?:fullxfull|[6-9][0-9]{2}x|[1-9][0-9]{3,}x)",
            full, flags=re.IGNORECASE))
        complete = bool(thumb and full and (thumb != full or full_size_alias))
        picked_sources[listing_key] = picked_sources.get(listing_key, False) or complete
    complete_count = sum(picked_sources.values())
    picked_images = {"checked": len(picked_sources), "complete": complete_count,
                     "missing": len(picked_sources) - complete_count}
    tm_join = and_(
        Trademark.tenant_id == Listing.tenant_id,
        Trademark.agent_id == Listing.agent_id,
        Trademark.check_id == Listing.tm_key,
        Trademark.kind == "product",
    )
    # Single pass over active non-Picked listings for Later + Eligible counts,
    # sharing one Future Occasion recursive CTE, one auto-Later CTE, and PG array blacklist.
    eligible_gate = not_(later_filter)
    (
        raw_later_count,
        listings_count,
        search_count,
        shop_count,
        pending,
        checked,
    ) = db.execute(
        select(
            unique.filter(later_filter),
            unique.filter(eligible_gate),
            unique.filter(eligible_gate, _source_qualified_condition("search", pairs=shared_pairs)),
            unique.filter(eligible_gate, _source_qualified_condition("shop", pairs=shared_pairs)),
            unique.filter(
                eligible_gate,
                or_(Trademark.check_id.is_(None), Trademark.status.in_(["pending", "running"])),
            ),
            unique.filter(
                eligible_gate,
                Trademark.status.in_(["complete", "cached", "checked"]),
            ),
        ).select_from(Listing).outerjoin(Trademark, tm_join).where(*active, not_(picked_filter))
    ).one()
    later_count = int(raw_later_count or 0)
    errors = count(db, Log, tenant, [Log.level == "error", Log.event_at >= system_log_cutoff()])
    warnings = count(db, Log, tenant, [Log.level.in_(["warn", "warning"]), Log.event_at >= system_log_cutoff()])
    inventories = db.scalars(select(Agent).where(
        Agent.tenant_id == tenant, Agent.active.is_(True))).all()
    last_inventory = max(
        (a.last_inventory_at for a in inventories if a.last_inventory_at),
        default=None)
    base_summary = {
        **fresh, "sessions": count(db, SessionRow, tenant),
        "keywords": count(db, Keyword, tenant),
        "listings": listings_count, "picked": picked_count,
        "picked_images": picked_images,
        "picked_ideas": picked_ideas,
        "later": later_count, "later_seeds": count(db, LaterSeed, tenant),
        "search": search_count, "shop": shop_count,
        "trademarks": count(db, Trademark, tenant),
        "tm_pending": pending, "tm_checked": checked,
        "last_inventory_at": last_inventory,
        "errors": errors, "warnings": warnings,
    }
    return jsonable_encoder(compose_unified_summary(db, tenant, base_summary, mkt))


@router.get("/scout-progress")
def scout_progress(principal: CurrentPrincipal = Depends(READ), db: Session = Depends(get_db)):
    return jsonable_encoder(dashboard(db, principal.active_tenant_id))


@router.get("/sessions")
def sessions(principal: CurrentPrincipal = Depends(READ), db: Session = Depends(get_db)):
    tenant = principal.active_tenant_id
    rows = db.scalars(select(SessionRow).where(SessionRow.tenant_id == tenant)
                      .order_by(desc(SessionRow.updated_at), SessionRow.source_session_id).limit(500)).all()
    return jsonable_encoder({"items": [
        {"id": row.source_session_id, "status": row.status, "phase": row.phase,
         "keyword": row.keyword, "mode": row.mode, "revision": row.revision,
         "startedAt": row.started_at, "updatedAt": row.updated_at}
        for row in rows
    ], **freshness(db, tenant)})


@router.get("/listings/observed-days")
def listing_observed_days(
    pick_state: str = Query("eligible", pattern="^(eligible|picked|later)$"),
    day_count: int = Query(10, ge=1, le=28),
    marketplace: str = "all",
    principal: CurrentPrincipal = Depends(READ), db: Session = Depends(get_db),
):
    mkt = normalize_marketplace(marketplace)
    """Up to twenty-eight 06:00 VN buckets, scoped to the selected product parent.

    Eligible dates use observation time, Picked dates use user picked_at,
    and Later dates use the last matching time. Every count is distinct
    per Etsy Listing ID and uses the same visibility rules as /listings.
    Eligible displays the same daily selection totals as the Picked tab.
    """
    tenant = principal.active_tenant_id
    is_pg = _is_postgresql(db)
    today = scout_day(datetime.now(VIETNAM_TZ))
    days = [today - timedelta(days=index) for index in range(day_count)]
    windows = [_observed_day_bounds(day) for day in days]
    if pick_state == "later":
        later_keys = (
            select(Listing.listing_key.label("listing_key"))
            .where(*_listing_state_conditions(tenant, "later", pg_array=is_pg))
            .distinct()
            .subquery("etsy_later_day_keys")
        )
        if keywords_for_tenant(tenant):
            active = aliased(Listing)
            newest_obs = (
                select(func.max(active.observed_at))
                .where(
                    active.tenant_id == tenant,
                    active.listing_key == later_keys.c.listing_key,
                    active.is_current.is_(True),
                )
                .correlate(later_keys)
                .scalar_subquery()
            )
            effective_at = func.coalesce(LaterMatch.updated_at, newest_obs).label("effective_at")
            dated = (
                select(later_keys.c.listing_key, effective_at)
                .select_from(later_keys)
                .outerjoin(
                    LaterMatch,
                    and_(
                        LaterMatch.tenant_id == tenant,
                        LaterMatch.listing_key == later_keys.c.listing_key,
                        LaterMatch.state == "matched",
                    ),
                )
                .subquery("etsy_later_effective_days")
            )
        else:
            dated = (
                select(
                    later_keys.c.listing_key,
                    LaterMatch.updated_at.label("effective_at"),
                )
                .select_from(later_keys)
                .join(
                    LaterMatch,
                    and_(
                        LaterMatch.tenant_id == tenant,
                        LaterMatch.listing_key == later_keys.c.listing_key,
                        LaterMatch.state == "matched",
                    ),
                )
                .subquery("etsy_later_effective_days")
            )
        expressions = [
            func.count().filter(dated.c.effective_at >= since, dated.c.effective_at < before)
            for since, before in windows
        ]
        counts = db.execute(select(*expressions).select_from(dated)).one()
    elif pick_state == "eligible":
        expressions = [
            func.count(func.distinct(Listing.listing_key)).filter(
                _state_day_condition(tenant, pick_state, since, before))
            for since, before in windows
        ]
        counts = db.execute(select(*expressions).select_from(Listing).where(
            *_listing_state_conditions(tenant, pick_state, pg_array=is_pg)
        )).one()

    # Only actual Etsy listings belong in the Etsy total. Amazon also writes
    # a Picked row for redesign, but is counted by the Amazon query below.
    picked_counts = [0] * len(days)
    if pick_state in ("eligible", "picked"):
        picked_keys = (
            select(Listing.listing_key.label("listing_key"))
            .where(*_listing_state_conditions(tenant, "picked", pg_array=is_pg))
            .distinct()
            .subquery("etsy_picked_day_keys")
        )
        dated = (
            select(
                picked_keys.c.listing_key,
                Picked.picked_at.label("effective_at"),
            )
            .select_from(picked_keys)
            .join(
                Picked,
                and_(
                    Picked.tenant_id == tenant,
                    Picked.listing_key == picked_keys.c.listing_key,
                ),
            )
            .subquery("etsy_picked_effective_days")
        )
        expressions = [
            func.count().filter(dated.c.effective_at >= since, dated.c.effective_at < before)
            for since, before in windows
        ]
        picked_counts = db.execute(select(*expressions).select_from(dated)).one()
        if pick_state == "picked":
            counts = picked_counts

    e_counts = [int(counts[index] or 0) for index in range(len(days))]
    e_picked = [int(picked_counts[index] or 0) for index in range(len(days))]
    if mkt == "amazon":
        e_counts, e_picked = amazon_observed_day_counts(db, tenant, pick_state, windows)
    elif mkt == "all" and tenant_has_amazon_activity(db, tenant):
        a_counts, a_picked = amazon_observed_day_counts(db, tenant, pick_state, windows)
        e_counts = [e_counts[i] + a_counts[i] for i in range(len(days))]
        e_picked = [e_picked[i] + a_picked[i] for i in range(len(days))]
    return {
        "pick_state": pick_state, "timezone": "Asia/Ho_Chi_Minh",
        "start_hour": 6,
        "items": [
            {"day": day.isoformat(), "count": e_counts[index],
             "pickedCount": e_picked[index]}
            for index, day in enumerate(days)
        ],
    }


@router.get("/listings/observed-day-groups")
def listing_observed_day_groups(
    day: date | Literal["all"],
    pick_state: str = Query("eligible", pattern="^(eligible|picked|later)$"),
    listing_ideas: str = "",
    marketplace: str = "all",
    principal: CurrentPrincipal = Depends(READ),
    db: Session = Depends(get_db),
):
    """Exclusive occasion totals for a day or all historical products in scope."""
    mkt = normalize_marketplace(marketplace)
    tenant = principal.active_tenant_id
    values: dict[int, int] = {}
    if mkt != "amazon":
        ranks = _day_group_listing_ranks(tenant, None if day == "all" else day, pick_state=pick_state,
                                        persisted_rank=db.get_bind().dialect.name == "postgresql")
        query = select(ranks.c.rank, func.count().label("count"))
        if listing_ideas:
            from .sms_listing_idea_lifecycle import LISTING_IDEA_FILTERS, listing_idea_bucket
            if pick_state != "picked" or listing_ideas not in LISTING_IDEA_FILTERS:
                raise HTTPException(422, "Invalid Picked Listing Ideas filter")
            if listing_ideas != "all":
                query = query.where(listing_idea_bucket(tenant, ranks.c.listing_key).in_(
                    LISTING_IDEA_FILTERS[listing_ideas]))
        results = db.execute(query.group_by(ranks.c.rank)).all()
        values = {int(rank): int(amount) for rank, amount in results}
    if mkt == "amazon" or (mkt == "all" and tenant_has_amazon_activity(db, tenant)):
        bounds = None if day == "all" else _observed_day_bounds(day)
        amz_values = amazon_day_group_counts(db, tenant, bounds, pick_state, listing_ideas)
        for rank_idx, cnt in amz_values.items():
            values[rank_idx] = values.get(rank_idx, 0) + cnt
    groups = [
        {"key": code, "label": label, "count": values.get(index, 0)}
        for index, (code, label, _) in enumerate(CATEGORY_GROUPS)
        if values.get(index, 0) > 0
    ]
    other = values.get(len(CATEGORY_GROUPS), 0)
    if other:
        groups.append({"key": OTHER_GROUP_KEY, "label": GROUP_LABELS[OTHER_GROUP_KEY],
                       "count": other})
    groups.sort(key=lambda entry: (-entry["count"],
                                  GROUP_RANKS.get(entry["key"], len(CATEGORY_GROUPS))))
    return {"day": "all" if day == "all" else day.isoformat(), "pick_state": pick_state,
            "listing_ideas": listing_ideas,
            "timezone": "Asia/Ho_Chi_Minh", "start_hour": 6,
            "total": sum(values.values()), "items": groups}


def _eligible_visibility_diagnostic(db: Session, tenant: str, listing_key: str,
                                    observed_day: date | None, page: int) -> dict:
    """Explain an empty exact-ID Eligible search using the real read predicates."""
    rows = db.execute(select(
        Listing.is_current.label("current"),
        Listing.observed_at.label("observed"),
        _qualified_listing_condition().label("qualified"),
        _blacklist_condition(tenant, pg_array=db.get_bind().dialect.name == "postgresql").label("blacklist_ok"),
        (~Listing.title.ilike("%custom%")).label("custom_ok"),
        _picked_condition(tenant).label("picked"),
        _later_condition(tenant).label("later"),
        _auto_later_condition(tenant).label("auto_later"),
    ).where(Listing.tenant_id == tenant, Listing.listing_key == listing_key)).mappings().all()
    result = {"listingKey": listing_key, "reason": "not_in_cam_projection"}
    if not rows:
        return result
    current = [row for row in rows if row["current"]]
    if not current:
        return {**result, "reason": "inactive_inventory"}
    if any(row["auto_later"] for row in current):
        return {**result, "reason": "automatic_later"}
    if any(row["picked"] for row in current):
        return {**result, "reason": "picked"}
    if any(row["later"] for row in current):
        return {**result, "reason": "later"}
    admitted = [row for row in current if row["qualified"] and row["blacklist_ok"] and row["custom_ok"]]
    if not admitted:
        if all(not row["custom_ok"] for row in current):
            reason = "custom_title"
        elif all(not row["blacklist_ok"] for row in current):
            reason = "blacklist"
        else:
            reason = "qualification_or_source_evidence"
        return {**result, "reason": reason}
    if observed_day is not None:
        since, before = _observed_day_bounds(observed_day)
        if not any(row["observed"] is not None and
                   since <= (row["observed"] if row["observed"].tzinfo else row["observed"].replace(tzinfo=timezone.utc)) < before
                   for row in admitted):
            return {**result, "reason": "different_observed_day"}
    return {**result, "reason": "page_or_filter" if page > 1 else "eligible_other_filter"}


@router.get("/listings")
def listings(
    page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=1000),
    q: str = "", session_id: str | None = None, source: str = "",
    badge: str = "", tm: str = "", sort: str = "observedAt", dir: str = "desc",
    pick_state: str = "eligible", observed_day: date | None = None,
    group_key: str = Query("", alias="group"), image_gallery: bool = False,
    listing_ideas: str = "", marketplace: str = "all",
    principal: CurrentPrincipal = Depends(READ), db: Session = Depends(get_db),
):
    mkt = normalize_marketplace(marketplace)
    tenant = principal.active_tenant_id
    if image_gallery and (pick_state != "picked" or observed_day is not None or group_key):
        raise HTTPException(422, "Image gallery requires Picked scope and all days")
    bounds = _observed_day_bounds(observed_day) if observed_day is not None else None

    if mkt == "amazon":
        amz_q, amz_total_q = build_amazon_listings_query(
            db, tenant, q=q, session_id=session_id, source=source, badge=badge,
            tm=tm, sort=sort, direction=dir, pick_state=pick_state,
            observed_bounds=bounds, group_key=group_key,
            image_gallery=image_gallery, listing_ideas=listing_ideas,
        )
        total = int(db.scalar(amz_total_q) or 0)
        amz_raw = db.execute(amz_q.limit(page_size).offset((page - 1) * page_size)).all() if total else []
        rows: list[tuple[Any, Any]] = wrap_amazon_rows(amz_raw)
    else:
        query, total_q = _listings_query(
            tenant, q=q, session_id=session_id, source=source, badge=badge,
            tm=tm, sort=sort, direction=dir, pick_state=pick_state,
            observed_day=observed_day, group_key=group_key, image_gallery=image_gallery,
            listing_ideas=listing_ideas, persisted_rank=db.get_bind().dialect.name == "postgresql",
        )
        amz_total = 0
        amz_q = None
        if mkt == "all" and tenant_has_amazon_activity(db, tenant):
            amz_q, amz_total_q = build_amazon_listings_query(
                db, tenant, q=q, session_id=session_id, source=source, badge=badge,
                tm=tm, sort=sort, direction=dir, pick_state=pick_state,
                observed_bounds=bounds, group_key=group_key,
                image_gallery=image_gallery, listing_ideas=listing_ideas,
            )
            amz_total = int(db.scalar(amz_total_q) or 0)
        if amz_total == 0:
            result = db.execute(query.add_columns(func.count().over().label("page_total"))
                                .limit(page_size).offset((page - 1) * page_size)).all()
            total = int(result[0][2]) if result else (int(db.scalar(total_q) or 0) if page > 1 else 0)
            rows = [(row[0], row[1]) for row in result]
        else:
            etsy_total = int(db.scalar(total_q) or 0)
            total = etsy_total + amz_total
            window = page * page_size
            e_part = [(r[0], r[1]) for r in db.execute(query.limit(window)).all()] if etsy_total else []
            a_part = wrap_amazon_rows(db.execute(amz_q.limit(window)).all()) if amz_q is not None else []
            rows = merge_unified_pages(
                db, tenant, e_part, a_part,
                sort=sort, direction=dir, page=page, page_size=page_size,
            )

    occasion_ranks: dict[str, int] = {}
    etsy_page_keys = {
        listing.listing_key for listing, _ in rows
        if not getattr(listing, "is_amazon_adapter", False)
    }
    if etsy_page_keys:
        if group_key:
            occasion_ranks = dict.fromkeys(etsy_page_keys, GROUP_RANKS.get(group_key, len(CATEGORY_GROUPS)))
        else:
            persisted = _is_postgresql(db)
            rank = Listing.occasion_rank_v4 if persisted else category_rank_expression(Listing)
            ambiguous_keys: list[str] = []
            for key, min_rank, max_rank in db.execute(
                select(Listing.listing_key, func.min(rank), func.max(rank)).where(
                    Listing.tenant_id == tenant,
                    Listing.listing_key.in_(etsy_page_keys),
                ).group_by(Listing.listing_key)
            ).all():
                if min_rank == max_rank:
                    occasion_ranks[key] = int(min_rank)
                else:
                    ambiguous_keys.append(key)
            if ambiguous_keys:
                scope = ([Listing.tenant_id == tenant, _picked_condition(tenant)] if image_gallery else
                         _listing_state_conditions(tenant, pick_state, observed_day,
                                                   pg_array=persisted, listing_keys=ambiguous_keys))
                for key, value in db.execute(
                    select(Listing.listing_key, func.min(rank)).where(
                        *scope, Listing.listing_key.in_(ambiguous_keys)
                    ).group_by(Listing.listing_key)
                ).all():
                    occasion_ranks[key] = int(value)
    later_by_key: dict[str, LaterMatch] = {}
    auto_by_key: dict[str, str] = {}
    seed_ids: set[str] = set()
    if (pick_state == "later" or image_gallery) and etsy_page_keys:
        auto_by_key = _auto_later_labels_for_ids(db, tenant, etsy_page_keys)
        later_by_key = {entry.listing_key: entry for entry in db.scalars(
            select(LaterMatch).where(LaterMatch.tenant_id == tenant,
                                    LaterMatch.listing_key.in_(etsy_page_keys),
                                    LaterMatch.state == "matched")).all()}
        seed_ids = set(db.scalars(select(LaterSeed.listing_key).where(
            LaterSeed.tenant_id == tenant, LaterSeed.listing_key.in_(etsy_page_keys))).all())
    from .sms_listing_idea_lifecycle import project as project_sms_ideas
    sms_ideas_by_key = project_sms_ideas(db, tenant, (listing.listing_key for listing, _ in rows))
    # One batched lookup for SMS receipts, distinct from keyword suggestions.
    sms_by_key: dict[str, dict] = {}
    if pick_state == "picked" and rows:
        ids = {listing.listing_key for listing, _ in rows}
        for sms in db.scalars(select(SmsStatus).where(
            SmsStatus.tenant_id == tenant, SmsStatus.listing_key.in_(ids)
        )).all():
            sms_by_key[sms.listing_key] = {
                "status": sms.status, "code": sms.sms_code if sms.status == "sent" else None,
                "sentAt": sms.sent_at if sms.status == "sent" else None,
                "updatedAt": sms.updated_at,
            }
    # One batched query for both extraction-capable listing views.
    extraction_by_key: dict[str, dict] = {}
    designs_by_key: dict[str, list[dict]] = {}
    overrides_by_key: dict[str, str] = {}
    if pick_state in {"picked", "eligible"} and rows:
        ids = {listing.listing_key for listing, _ in rows}
        jobs = db.scalars(select(ProcessingJobModel).where(
            ProcessingJobModel.tenant_id == tenant,
            ProcessingJobModel.job_type == "etsy_design_extract",
            ProcessingJobModel.entity_id.in_(ids),
        ).order_by(desc(ProcessingJobModel.created_at),
                   desc(ProcessingJobModel.id))).all()
        from . import design_retry
        retries = design_retry.views(db, tenant, jobs, utcnow())
        monitors = processing_monitors(db, tenant, jobs)
        replaced_designs: set[str] = set()
        for job in jobs:
            if override_url := thumbnail_override_url(job):
                overrides_by_key.setdefault(job.entity_id, override_url)
            if job.cancellation_requested:
                continue
            if job.entity_id not in replaced_designs:
                mapped = designs_by_key.setdefault(job.entity_id, [])
                new_assets = project_design_assets(job)
                if new_assets and len(mapped) < MAX_DESIGNS_PER_JOB + 2:
                    mapped.extend(new_assets[:MAX_DESIGNS_PER_JOB + 2 - len(mapped)])
                    # An accepted retry supplies a NEW listing-level generation.
                    # During pending/failed retries, keep previously saved PNGs.
                    # Once its first reviewed PNG exists, hide superseded designs
                    # in the Picked projection; old immutable jobs remain intact.
                    detail = job.payload_json if isinstance(job.payload_json, dict) else {}
                    if isinstance(detail.get("retry"), dict):
                        replaced_designs.add(job.entity_id)
            if job.entity_id in extraction_by_key:
                continue
            detail = job.payload_json if isinstance(job.payload_json, dict) else {}
            result = detail.get("result") if isinstance(detail.get("result"), dict) else {}
            qa = result.get("qa") if isinstance(result.get("qa"), dict) else {}
            candidate = detail.get("review_candidate") if isinstance(detail.get("review_candidate"), dict) else {}
            source_review = detail.get("source_review")
            watermark_hold = (isinstance(source_review, dict)
                              and source_review.get("reason") == "watermark_protected_source"
                              and source_review.get("source_sha256") == result.get("source_sha256"))
            extraction_by_key[job.entity_id] = {
                **extension_progress(job, utcnow(), monitors),
                **({"design_retry": retries[job.entity_id]} if job.entity_id in retries else {}),
                "job_id": job.id, "source_scope": detail.get("source_scope", "picked"),
                "status": "watermark_hold" if watermark_hold else result.get("status") or
                    ("cancelled" if job.cancellation_requested else job.status),
                "engine": result.get("engine") or "fast_then_ai",
                "manual_qa_required": True,
                "reason": "watermark_protected_source" if watermark_hold else (
                    result.get("reason") if isinstance(result.get("reason"), str) else None),
                "review_flags": qa.get("review_flags", []),
                "upscale_factor": qa.get("upscale_factor"),
                "print_ready": False,
                "rights_status": "unverified",
                "candidate_ready": candidate.get("status") == "review_candidate",
                "candidate_method": candidate.get("method") if candidate.get("status") == "review_candidate" else None,
            }
    from .internal_review import summaries
    review_by_key = (summaries(db, tenant, {listing.listing_key for listing, _ in rows},
                               designs=designs_by_key)
                     if pick_state in {"picked", "eligible"} and rows else {})
    listing_image_badges = listing_badges(
        db, tenant, {listing.listing_key for listing, _ in rows}
    ) if pick_state == "picked" and rows else {}
    video_ugc_by_key = {}
    bundle_proj_by_key: dict[str, dict[str, Any]] = {}
    if pick_state == "picked" and rows:
        from .garment_bundles import project_picked_garment_bundles
        ids = {listing.listing_key for listing, _ in rows}
        muse_jobs = list(db.scalars(
            select(CamMuseJob).where(CamMuseJob.tenant_id == tenant,
                                     CamMuseJob.listing_key.in_(ids))).all())
        video_ugc_by_key = video_ugc_views(db, tenant, muse_jobs)
        bundle_proj_by_key = project_picked_garment_bundles(
            db,
            tenant,
            ids,
            listing_image_badges=listing_image_badges,
            muse_jobs_by_key={j.listing_key: j for j in muse_jobs},
        )
    # Single tenant-scoped query across the current Picked page; never N+1.
    tiktok_by_key: dict[str, dict] = {}
    if pick_state == "picked" and rows:
        ids = {listing.listing_key for listing, _ in rows}
        for job in db.scalars(select(ProcessingJobModel).where(
            ProcessingJobModel.tenant_id == tenant,
            ProcessingJobModel.job_type == TIKTOK_LISTING_JOB_TYPE,
            ProcessingJobModel.entity_id.in_(ids),
        ).order_by(desc(ProcessingJobModel.created_at),
                   desc(ProcessingJobModel.id))).all():
            tiktok_by_key.setdefault(job.entity_id, project_tiktok_skill(job))
    flags = sms_flags(db, tenant, {item.listing_key for item, _ in rows}) if pick_state in {"eligible", "picked"} and rows else {}
    from .design_tm_screening import (
        batch_design_checks_by_listing,
        batch_mockup_checks_by_listing,
        merge_title_and_design_tm,
    )
    page_lkeys = {item.listing_key for item, _ in rows} if pick_state in {"eligible", "picked"} and rows else set()
    design_checks_by_key = batch_design_checks_by_listing(db, tenant, page_lkeys) if page_lkeys else {}
    mockup_checks_by_key = batch_mockup_checks_by_listing(db, tenant, page_lkeys) if page_lkeys else {}
    forced_group_rank = GROUP_RANKS.get(group_key) if group_key in GROUP_RANKS else None
    serialized_rows = []
    for listing, tmcheck in rows:
        is_amz = getattr(listing, "is_amazon_adapter", False)
        base_item = (
            serialize_amazon_unified_item(listing, tmcheck, picked=pick_state == "picked")
            if is_amz
            else _listing_item(
                listing, tmcheck, picked=pick_state == "picked",
                later_match=later_by_key.get(listing.listing_key),
                later_manual=listing.listing_key in seed_ids,
                auto_later_keyword=auto_by_key.get(listing.listing_key),
            )
        )
        if pick_state in {"eligible", "picked"}:
            base_item = merge_title_and_design_tm(
                base_item,
                design_check=design_checks_by_key.get(listing.listing_key),
                has_extracted_design=bool(designs_by_key.get(listing.listing_key)),
                mockup_check=mockup_checks_by_key.get(listing.listing_key),
            )
        occ_rank = forced_group_rank if is_amz else occasion_ranks.get(listing.listing_key)
        default_extract_status = (
            ("not_queued" if eligible_extraction_enabled() else "disabled")
            if pick_state == "eligible"
            else ("source_missing" if extraction_enabled() else "disabled")
        )
        serialized_rows.append({
            **({"tmSms": flags[listing.listing_key]} if listing.listing_key in flags else {}),
            **base_item,
            "occasions": listing_occasion_badges(listing.title, listing.keyword, occ_rank),
            "smsListingIdeas": sms_ideas_by_key.get(listing.listing_key, []),
            **({"thumbnailUrl": overrides_by_key[listing.listing_key],
                "fullImageUrl": overrides_by_key[listing.listing_key],
                "thumbnailOverrideUrl": overrides_by_key[listing.listing_key]}
               if listing.listing_key in overrides_by_key else {}),
            **({"galleryLater": (
                bool(listing.later_row is not None or listing.row.qualification_bucket == "later")
                if is_amz
                else (listing.listing_key in auto_by_key or listing.listing_key in later_by_key)
            )} if image_gallery else {}),
            **((lambda bp: {
                "targetGarments": bp.get("targetGarments", ["C1717"]),
                "activeBundleGarment": bp.get("activeBundleGarment", "C1717"),
                "garmentBundles": bp.get("garmentBundles", []),
                "tiktokListingByGarment": bp.get("tiktokListingByGarment", {}),
                "videoUgcByGarment": bp.get("videoUgcByGarment", {}),
                "tiktokListing": (
                    (bp.get("tiktokListingByGarment") or {}).get(bp.get("activeBundleGarment", "C1717"))
                    if (
                        ((bp.get("tiktokListingByGarment") or {}).get(bp.get("activeBundleGarment", "C1717")) or {}).get("status") != "not_queued"
                        or "C1717" not in bp.get("targetGarments", ["C1717"])
                    )
                    else (
                        tiktok_by_key.get(listing.listing_key)
                        or (bp.get("tiktokListingByGarment") or {}).get(bp.get("activeBundleGarment", "C1717"))
                        or {"status": "not_queued", "draft_only": True}
                    )
                ),
                "smsPush": sms_by_key.get(listing.listing_key),
                "listingImages": listing_image_badges.get(listing.listing_key, []),
                "videoUgc": (
                    video_ugc_by_key.get(listing.listing_key)
                    if "C1717" in bp.get("targetGarments", ["C1717"]) and listing.listing_key in video_ugc_by_key
                    else (bp.get("videoUgcByGarment") or {}).get(
                        bp.get("activeBundleGarment", "C1717"),
                        video_ugc_by_key.get(listing.listing_key, {"status": "not_queued", "count": 0, "videos": []}),
                    )
                ),
            })(bundle_proj_by_key.get(listing.listing_key, {}))
               if pick_state == "picked" else {}),
            **({"internalReview": review_by_key.get(listing.listing_key, []),
                "designs": designs_by_key.get(listing.listing_key, []),
                "extraction": extraction_by_key.get(listing.listing_key,
                    {"status": default_extract_status, "manual_qa_required": True})}
               if pick_state in {"picked", "eligible"} else {}),
        })
    response = _response(
        serialized_rows, total, page, page_size,
        unified_freshness(db, tenant, freshness(db, tenant), mkt),
    )
    if not rows and pick_state == "eligible":
        amz_diag = diagnose_amazon_visibility(db, tenant, q, bounds, page) if mkt != "etsy" else None
        if amz_diag is not None:
            response["visibilityDiagnostic"] = amz_diag
        elif mkt != "amazon" and re.fullmatch(r"[0-9]{5,20}", q.strip()):
            response["visibilityDiagnostic"] = _eligible_visibility_diagnostic(db, tenant, q.strip(), observed_day, page)
    return response


def _color_feedback_asset(db: Session, tenant: str, listing_key: str,
                          job_id: str, asset_id: str, sha: str) -> bool:
    """Every feedback event must reference a real completed Picked design."""
    if db.get(Picked, (tenant, listing_key)) is None:
        return False
    job = db.scalar(select(ProcessingJobModel).where(
        ProcessingJobModel.tenant_id == tenant,
        ProcessingJobModel.id == job_id,
        ProcessingJobModel.entity_id == listing_key,
        ProcessingJobModel.job_type == "etsy_design_extract",
        ProcessingJobModel.status == "completed",
        ProcessingJobModel.cancellation_requested.is_(False),
    ))
    if job is None or not isinstance(job.payload_json, dict):
        return False
    payload = job.payload_json
    if asset_id in ("fast", "candidate"):
        key = "result" if asset_id == "fast" else "review_candidate"
        record = payload.get(key)
        status = "needs_review" if asset_id == "fast" else "review_candidate"
        return (isinstance(record, dict) and record.get("status") == status
                and record.get("output_sha256") == sha)
    assets = payload.get("design_assets")
    return isinstance(assets, list) and any(
        isinstance(row, dict) and row.get("id") == asset_id
        and row.get("output_sha256") == sha
        for row in assets
    )


@router.post("/listings/{listing_key}/design-color-feedback", status_code=201)
async def save_design_color_feedback(
    listing_key: str, request: Request,
    principal: CurrentPrincipal = Depends(MANAGE),
    db: Session = Depends(get_db),
):
    """Only explicit saved choices/rejections; no passive click telemetry.

    The endpoint stores only a color ID, design SHA, method and decision,
    never image bytes, listing titles, user identity or unrelated activity.
    """
    if not re.fullmatch(r"[0-9]{5,20}", listing_key):
        raise HTTPException(422, "Invalid Etsy Listing ID")
    content_length = request.headers.get("content-length")
    if content_length and (not content_length.isdigit() or int(content_length) > 2048):
        raise HTTPException(413, "Color feedback too large")
    raw = await request.body()
    if len(raw) > 2048:
        raise HTTPException(413, "Color feedback too large")
    try:
        payload = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(422, "JSON object required") from None
    if not isinstance(payload, dict):
        raise HTTPException(422, "Invalid color feedback")
    job_id, asset_id, digest = (payload.get(name) for name in
                                ("job_id", "asset_id", "output_sha256"))
    action, color = payload.get("action"), payload.get("color_id")
    method, scope = payload.get("print_method", "unknown"), payload.get("scope", "design")
    from .color_match_palette import SMS_C1717_COLORS
    valid_colors = {row[0] for row in SMS_C1717_COLORS if row[2]}
    if (not isinstance(job_id, str) or
            not re.fullmatch(r"[0-9a-f-]{36}", job_id) or
            not isinstance(asset_id, str) or
            not (re.fullmatch(r"[0-9a-f]{24}", asset_id) or asset_id in ("fast", "candidate")) or
            not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest) or
            action not in ("selected", "rejected") or
            not isinstance(color, str) or color not in valid_colors or
            method not in ("unknown", "dtg", "dtf", "screen") or
            scope not in ("design", "product")):
        raise HTTPException(422, "Invalid color feedback fields")
    tenant = principal.active_tenant_id
    if not _color_feedback_asset(db, tenant, listing_key, job_id, asset_id, digest):
        raise HTTPException(404, "Picked Design does not match current SHA")
    record = ColorFeedback(
        tenant_id=tenant, listing_key=listing_key, job_id=job_id,
        asset_id=asset_id, output_sha256=digest, color_id=color,
        action=action, print_method=method, scope=scope,
    )
    db.add(record)
    db.commit()
    return {"recorded": True, "action": action, "color_id": color}


@router.get("/listings/{listing_key}/design-color-feedback")
def list_design_color_feedback(
    listing_key: str,
    job_id: str = Query(..., min_length=36, max_length=36),
    asset_id: str = Query(..., min_length=4, max_length=24),
    output_sha256: str = Query(..., min_length=64, max_length=64),
    principal: CurrentPrincipal = Depends(READ),
    db: Session = Depends(get_db),
):
    """Limited, tenant-bound feedback state for the visible design only."""
    tenant = principal.active_tenant_id
    if (not re.fullmatch(r"[0-9]{5,20}", listing_key) or
            not re.fullmatch(r"[0-9a-f-]{36}", job_id) or
            not (re.fullmatch(r"[0-9a-f]{24}", asset_id) or asset_id in ("fast", "candidate")) or
            not re.fullmatch(r"[0-9a-f]{64}", output_sha256)):
        raise HTTPException(422, "Invalid design")
    if not _color_feedback_asset(db, tenant, listing_key, job_id, asset_id, output_sha256):
        raise HTTPException(404, "Picked Design does not match current SHA")
    rows = db.scalars(select(ColorFeedback).where(
        ColorFeedback.tenant_id == tenant,
        ColorFeedback.listing_key == listing_key,
        ColorFeedback.job_id == job_id,
        ColorFeedback.asset_id == asset_id,
        ColorFeedback.output_sha256 == output_sha256,
    ).order_by(ColorFeedback.created_at.desc(), ColorFeedback.event_id.desc())
                     .limit(200)).all()
    latest: dict[str, str] = {}
    tally: dict[str, dict[str, int]] = {}
    for row in rows:
        latest.setdefault(row.color_id, row.action)
        bucket = tally.setdefault(row.color_id, {"selected": 0, "rejected": 0})
        bucket[row.action] += 1
    return {"latest": latest, "counts": tally, "sample_limit": 200}


@router.get("/garment-options")
def list_garment_options(principal: CurrentPrincipal = Depends(READ)):
    """Available apparel models for Eligible Pick & Picked sequential garment bundles."""
    from .garment_bundles import DEFAULT_GARMENTS, GARMENT_CATALOG

    return {
        "defaultGarments": list(DEFAULT_GARMENTS),
        "garments": [dict(item) for item in GARMENT_CATALOG],
    }


@router.put("/listings/{listing_key}/pick")
async def set_listing_pick(
    listing_key: str, request: Request,
    principal: CurrentPrincipal = Depends(MANAGE), db: Session = Depends(get_db),
):
    """Idempotent, reversible user decision independent of Windows sync rows."""
    if not (re.fullmatch(r"[0-9]{5,20}", listing_key) or re.fullmatch(r"[A-Za-z0-9]{10}", listing_key)):
        raise HTTPException(422, "Invalid Listing ID")
    try:
        payload = await request.json()
    except ValueError:
        raise HTTPException(422, "JSON object required") from None
    if not isinstance(payload, dict) or not isinstance(payload.get("picked"), bool):
        raise HTTPException(422, "picked must be true or false")
    from .garment_bundles import normalize_garments
    if payload["picked"] and "garments" in payload:
        normalize_garments(payload.get("garments"))
    return await run_in_threadpool(_write_pick, db, principal.active_tenant_id, listing_key, payload)


def _write_pick(db: Session, tenant: str, listing_key: str, payload: dict):
    from .garment_bundles import merge_target_garments, normalize_garments, picked_garments

    requested_garments = normalize_garments(payload.get("garments")) if payload["picked"] else []
    amz_id = resolve_amazon_identity(db, tenant, listing_key)
    if amz_id is not None:
        return write_unified_amazon_pick(
            db,
            tenant,
            listing_key,
            amz_id[0],
            amz_id[1],
            picked=payload["picked"],
            garments=requested_garments if payload["picked"] else None,
        )
    lock_extraction_queue(db, tenant)
    target = db.get(Picked, (tenant, listing_key))
    extraction_job = None
    if payload["picked"]:
        eligible = db.scalar(select(Listing).where(
            Listing.tenant_id == tenant,
            Listing.listing_key == listing_key,
            Listing.is_current.is_(True),
            ~Listing.title.ilike("%custom%"),
            _blacklist_condition(tenant, pg_array=_is_postgresql(db)),
            _qualified_listing_condition(),
        ).order_by(desc(Listing.observed_at), desc(Listing.updated_at)).limit(1))
        if eligible is None:
            raise HTTPException(404, "Eligible listing not found")
        if db.scalar(_auto_later_ids(tenant, [listing_key])) is not None:
            raise HTTPException(409, "Listing is automatically classified Later by seasonal keyword")
        if target is None:
            target = Picked(
                tenant_id=tenant,
                listing_key=listing_key,
                picked_at=utcnow(),
                target_garments=requested_garments,
            )
            db.add(target)
        elif "garments" in payload and payload.get("garments") is not None:
            target.target_garments = merge_target_garments(
                picked_garments(target), requested_garments, mode="append"
            )
        final_garments = picked_garments(target)
        extraction_job = create_extraction_on_pick(db, tenant, eligible, target.picked_at)
        queue_tiktok_skill_on_pick(
            db,
            tenant,
            eligible,
            target.picked_at,
            automatic=True,
            garment_code=final_garments[0],
        )
        if db.get(LaterSeed, (tenant, listing_key)) is not None:
            _lock_later_edits(db, tenant)
            release_seed_for_pick(db, tenant, [listing_key])
    else:
        if target is not None:
            db.delete(target)
        cancel_pending_extractions(db, tenant, listing_key)
        cancel_tiktok_skill_on_unpick(db, tenant, listing_key)
    db.commit()
    if payload["picked"]:
        return {
            "listingKey": listing_key,
            "picked": True,
            "targetGarments": picked_garments(target),
        }
    return {"listingKey": listing_key, "picked": False}


def _resolve_picked_listing_key(db: Session, tenant: str, raw_key: str) -> str:
    if re.fullmatch(r"[0-9]{5,20}", raw_key) and db.get(Picked, (tenant, raw_key)) is not None:
        return raw_key
    amz_id = resolve_amazon_identity(db, tenant, raw_key)
    if amz_id is not None and db.get(Picked, (tenant, amz_id[1])) is not None:
        return amz_id[1]
    raise HTTPException(404, "Picked listing not found")


@router.put("/listings/{listing_key}/garments")
async def update_picked_listing_garments(
    listing_key: str,
    request: Request,
    principal: CurrentPrincipal = Depends(MANAGE),
    db: Session = Depends(get_db),
):
    """Update or append sequential garment bundles on an already-Picked listing."""
    if not (re.fullmatch(r"[0-9]{5,20}", listing_key) or re.fullmatch(r"[A-Za-z0-9]{10}", listing_key)):
        raise HTTPException(422, "Invalid Listing ID")
    try:
        payload = await request.json()
    except ValueError:
        raise HTTPException(422, "JSON object required") from None
    if not isinstance(payload, dict):
        raise HTTPException(422, "JSON object required")
    from .garment_bundles import normalize_garments

    requested = normalize_garments(payload.get("garments"), allow_none=False)
    mode = str(payload.get("mode") or "set").strip().lower()
    if mode not in ("set", "append"):
        raise HTTPException(422, "mode must be set or append")
    return await run_in_threadpool(
        _write_picked_garments, db, principal.active_tenant_id, listing_key, requested, mode
    )


def _write_picked_garments(
    db: Session, tenant: str, raw_key: str, requested: list[str], mode: str
) -> dict[str, Any]:
    from . import picked_fleet as pf
    from .garment_bundles import (
        garment_has_verified_vertical_video,
        merge_target_garments,
        picked_garments,
        plan_entity_id,
        project_picked_garment_bundles,
    )

    lock_extraction_queue(db, tenant)
    rkey = _resolve_picked_listing_key(db, tenant, raw_key)
    picked = db.scalar(
        select(Picked)
        .where(Picked.tenant_id == tenant, Picked.listing_key == rkey)
        .with_for_update()
    )
    if picked is None:
        raise HTTPException(404, "Picked listing not found")

    existing = picked_garments(picked)
    mjob = db.get(CamMuseJob, (tenant, rkey))
    started_skus: set[str] = set()
    for sku in db.scalars(
        select(ListingImage.garment_code)
        .where(ListingImage.tenant_id == tenant, ListingImage.listing_key == rkey)
        .distinct()
    ).all():
        started_skus.add(sku)
    for sku in existing:
        if pf.tracked(db, tenant, plan_entity_id(rkey, sku)) is not None:
            started_skus.add(sku)
        if garment_has_verified_vertical_video(mjob, sku):
            started_skus.add(sku)

    updated = merge_target_garments(existing, requested, mode=mode, protected=started_skus)
    picked.target_garments = updated
    db.flush()

    proj = project_picked_garment_bundles(
        db,
        tenant,
        {rkey},
        listing_image_badges=listing_badges(db, tenant, {rkey}),
        muse_jobs_by_key={rkey: mjob} if mjob is not None else {},
    ).get(rkey, {})

    active_sku = proj.get("activeBundleGarment", updated[0])
    listing = db.scalar(
        select(Listing)
        .where(Listing.tenant_id == tenant, Listing.listing_key == rkey, Listing.is_current.is_(True))
        .order_by(desc(Listing.observed_at), desc(Listing.updated_at))
        .limit(1)
    )
    if listing is None:
        listing = resolve_amazon_virtual_listing(db, tenant, rkey)  # type: ignore[assignment]
    if listing is not None:
        queue_tiktok_skill_on_pick(
            db, tenant, listing, picked.picked_at, automatic=True, garment_code=active_sku
        )

    db.commit()
    proj = project_picked_garment_bundles(
        db,
        tenant,
        {rkey},
        listing_image_badges=listing_badges(db, tenant, {rkey}),
        muse_jobs_by_key={rkey: mjob} if mjob is not None else {},
    ).get(rkey, {})
    return {"ok": True, "listingKey": rkey, **proj}


@router.post("/listings/{listing_key}/bundles/{garment_code}/advance")
async def advance_picked_garment_bundle(
    listing_key: str,
    garment_code: str,
    request: Request,
    principal: CurrentPrincipal = Depends(MANAGE),
    db: Session = Depends(get_db),
):
    """Operator safety valve: unlock the next garment bundle when current bundle is held."""
    if not (re.fullmatch(r"[0-9]{5,20}", listing_key) or re.fullmatch(r"[A-Za-z0-9]{10}", listing_key)):
        raise HTTPException(422, "Invalid Listing ID")
    from .garment_bundles import normalize_garment_code

    sku = normalize_garment_code(garment_code, default="")
    reason = "operator_advance"
    raw = await request.body()
    if raw:
        try:
            body = json.loads(raw)
            if isinstance(body, dict) and isinstance(body.get("reason"), str) and body["reason"].strip():
                reason = body["reason"].strip()[:120]
        except ValueError:
            raise HTTPException(422, "Invalid JSON body") from None
    return await run_in_threadpool(
        _write_bundle_advance, db, principal.active_tenant_id, listing_key, sku, reason
    )


def _write_bundle_advance(
    db: Session, tenant: str, raw_key: str, sku: str, reason: str
) -> dict[str, Any]:
    from .garment_bundles import (
        picked_garments,
        project_picked_garment_bundles,
        record_bundle_advance,
    )

    lock_extraction_queue(db, tenant)
    rkey = _resolve_picked_listing_key(db, tenant, raw_key)
    picked = db.scalar(
        select(Picked)
        .where(Picked.tenant_id == tenant, Picked.listing_key == rkey)
        .with_for_update()
    )
    if picked is None:
        raise HTTPException(404, "Picked listing not found")
    garments = picked_garments(picked)
    if sku not in garments:
        raise HTTPException(404, "Garment bundle is not enabled on this listing")
    if garments[-1] == sku:
        raise HTTPException(409, "No subsequent garment bundle to advance to")

    record_bundle_advance(picked, sku, reason=reason)
    db.flush()

    mjob = db.get(CamMuseJob, (tenant, rkey))
    proj = project_picked_garment_bundles(
        db,
        tenant,
        {rkey},
        listing_image_badges=listing_badges(db, tenant, {rkey}),
        muse_jobs_by_key={rkey: mjob} if mjob is not None else {},
    ).get(rkey, {})
    next_sku = proj.get("activeBundleGarment", garments[-1])

    listing = db.scalar(
        select(Listing)
        .where(Listing.tenant_id == tenant, Listing.listing_key == rkey, Listing.is_current.is_(True))
        .order_by(desc(Listing.observed_at), desc(Listing.updated_at))
        .limit(1)
    )
    if listing is None:
        listing = resolve_amazon_virtual_listing(db, tenant, rkey)  # type: ignore[assignment]
    if listing is not None:
        queue_tiktok_skill_on_pick(
            db, tenant, listing, picked.picked_at, automatic=True, garment_code=next_sku
        )

    db.commit()
    proj = project_picked_garment_bundles(
        db,
        tenant,
        {rkey},
        listing_image_badges=listing_badges(db, tenant, {rkey}),
        muse_jobs_by_key={rkey: mjob} if mjob is not None else {},
    ).get(rkey, {})
    return {"ok": True, "listingKey": rkey, "advancedGarment": sku, **proj}

def _enqueue_missing_picked(db: Session, tenant: str, max_jobs: int, preview: bool) -> dict:
    """Shared idempotent SQL selection for API and explicit production backfill.

    Queueing work is independent from claiming work; worker daily caps still apply.
    """
    existing = select(ProcessingJobModel.id).where(
        ProcessingJobModel.tenant_id == tenant,
        ProcessingJobModel.job_type == EXTRACTION_JOB_TYPE,
        ProcessingJobModel.entity_type == "etsy_listing",
        ProcessingJobModel.entity_id == Picked.listing_key,
        ProcessingJobModel.cancellation_requested.is_(False),
    ).correlate(Picked).exists()
    eligible = (
        select(Picked, Listing)
        .join(Listing, and_(Listing.tenant_id == Picked.tenant_id,
                            Listing.listing_key == Picked.listing_key))
        .where(Picked.tenant_id == tenant, Listing.is_current.is_(True),
               ~Listing.title.ilike("%custom%"),
               _blacklist_condition(tenant, pg_array=_is_postgresql(db)), _qualified_listing_condition(),
               ~existing)
        .order_by(Picked.picked_at.asc(), Picked.listing_key.asc(),
                  desc(Listing.observed_at), desc(Listing.updated_at))
        .limit(2000)
    )
    seen: set[str] = set()
    count_created = count_ready = no_source = 0
    for picked, listing in db.execute(eligible):
        if picked.listing_key in seen:
            continue
        seen.add(picked.listing_key)
        metadata = listing.metadata_json if isinstance(listing.metadata_json, dict) else {}
        source = verified_image_url(metadata.get("fullImageUrl")) or verified_image_url(
            metadata.get("thumbnailUrl"))
        if not source:
            no_source += 1
            continue
        count_ready += 1
        if not preview:
            job = create_extraction_on_pick(db, tenant, listing, picked.picked_at)
            if job is not None:
                count_created += 1
        if count_ready >= max_jobs:
            break
    if not preview:
        db.commit()
    return {"created": count_created, "ready": count_ready,
            "skipped_no_source": no_source}


@router.post("/extractions/backfill")
async def backfill_picked_extractions(
    request: Request,
    principal: CurrentPrincipal = Depends(MANAGE),
    db: Session = Depends(get_db),
):
    """Enqueue previously Picked designs without replaying Pick or Scout.

    Conservative one-slot pilot first; after the daily cap is raised, each
    operator request can enqueue at most 200 verified-source jobs. Results
    remain unverified, manual-QA-only and never print-ready.
    """
    from .image_agent import daily_cap, claimed_today, storage_capacity
    from .extraction import EXTRACTION_JOB_TYPE
    if not extraction_enabled():
        raise HTTPException(503, "Windows Image Agent extraction is disabled")
    if not storage_capacity()["ready"]:
        raise HTTPException(503, "Etsy extraction storage is not ready")
    try:
        payload = await request.json()
    except ValueError:
        raise HTTPException(422, "JSON object required") from None
    if not isinstance(payload, dict):
        raise HTTPException(422, "JSON object required")
    limit = payload.get("limit", 1)
    preview = payload.get("dry_run", True)
    queue_only = payload.get("queue_only", False)
    if type(queue_only) is not bool:
        raise HTTPException(422, "queue_only must be boolean")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
        raise HTTPException(422, "limit must be an integer between 1 and 200")
    if not isinstance(preview, bool):
        raise HTTPException(422, "dry_run must be boolean")
    tenant = principal.active_tenant_id
    cap = daily_cap()
    # Queue-only backfill creates idempotent metadata jobs; the independent
    # claim cap still limits actual downloads/extraction from Windows.
    max_jobs = min(limit, 200) if queue_only else min(limit, 1 if cap == 1 else cap)
    # Keep the original strict pilot behavior unless explicitly queueing only.
    if cap == 1 and not queue_only:
        if claimed_today(db, tenant) >= 1:
            return {"ok": True, "dry_run": preview, "created": 0,
                    "ready": 0, "skipped_no_source": 0, "blocked": "pilot_daily_cap_reached"}
        unresolved = db.scalar(select(func.count()).select_from(ProcessingJobModel).where(
            ProcessingJobModel.tenant_id == tenant,
            ProcessingJobModel.job_type == EXTRACTION_JOB_TYPE,
            ProcessingJobModel.status.in_(("pending", "retry", "processing")),
            ProcessingJobModel.cancellation_requested.is_(False),
        )) or 0
        if unresolved:
            return {"ok": True, "dry_run": preview, "created": 0,
                    "ready": 0, "skipped_no_source": 0, "blocked": "pilot_job_pending"}

    results = _enqueue_missing_picked(db, tenant, max_jobs, preview)
    return {"ok": True, "dry_run": preview, "queue_only": queue_only,
            **results, "limit": max_jobs, "manual_qa_required": True,
            "rights_status": "unverified"}

@router.post("/listings/{listing_key}/thumbnail/reextract")
async def replace_listing_thumbnail(
    listing_key: str, request: Request,
    principal: CurrentPrincipal = Depends(MANAGE),
    db: Session = Depends(get_db),
):
    """Save an explicit Etsy CDN source and queue one immutable extraction."""
    if not re.fullmatch(r"[0-9]{5,20}", listing_key):
        raise HTTPException(422, "Invalid Etsy Listing ID")
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(422, "JSON object required") from None
    source_url = verified_image_url(body.get("image_url")) if isinstance(body, dict) and set(body) == {"image_url"} else None
    if not source_url:
        raise HTTPException(422, "Use a direct HTTPS Etsy CDN image URL")
    tenant = principal.active_tenant_id
    lock_extraction_queue(db, tenant)
    is_pg = _is_postgresql(db)
    listing = None
    for scope in ("picked", "eligible"):
        listing = db.scalar(select(Listing).where(
            *_listing_state_conditions(tenant, scope, pg_array=is_pg, listing_keys=[listing_key]),
            Listing.listing_key == listing_key,
        ).order_by(desc(Listing.observed_at), desc(Listing.updated_at)).limit(1))
        if listing is not None:
            break
    if listing is None:
        v_amz = resolve_amazon_virtual_listing(db, tenant, listing_key)
        if v_amz is not None:
            scope = "picked" if db.get(Picked, (tenant, listing_key)) is not None else "eligible"
            listing = v_amz  # type: ignore[assignment]
    if listing is None:
        raise HTTPException(404, "Eligible or Picked listing not found")
    if not extraction_enabled() or (scope == "eligible" and not eligible_extraction_enabled()):
        raise HTTPException(503, "Design extraction is disabled")
    from .image_agent import orchestrator_enabled, design_storage_capacity, storage_capacity
    if not (design_storage_capacity() if orchestrator_enabled() else storage_capacity())["ready"]:
        raise HTTPException(503, "Design extraction storage is not ready")
    active = db.scalars(select(ProcessingJobModel).where(
        ProcessingJobModel.tenant_id == tenant,
        ProcessingJobModel.job_type == EXTRACTION_JOB_TYPE,
        ProcessingJobModel.entity_type == "etsy_listing",
        ProcessingJobModel.entity_id == listing_key,
        ProcessingJobModel.cancellation_requested.is_(False),
        ProcessingJobModel.status.in_(("pending", "retry", "processing")),
    ).with_for_update()).all()
    if len(active) == 1 and thumbnail_override_url(active[0]) == source_url:
        return {"ok": True, "already_queued": True, "job_id": active[0].id,
                "status": active[0].status, "thumbnailUrl": source_url}
    if any(job.status == "processing" for job in active):
        raise HTTPException(409, "An extraction is running; retry when it finishes")
    for job in active:
        job.cancellation_requested = True
    job = create_thumbnail_reextraction(db, tenant, listing, source_url, scope)
    db.commit()
    return {"ok": True, "already_queued": False, "job_id": job.id,
            "status": job.status, "thumbnailUrl": source_url}


@router.post("/listings/{listing_key}/extraction/retry")
async def retry_picked_design_extraction(
    listing_key: str, request: Request,
    principal: CurrentPrincipal = Depends(MANAGE),
    db: Session = Depends(get_db),
):
    """Retry from an already saved design with the current Windows/Image Agent flow.

    The old SHA-bound PNG is never changed. Replays while pending return the
    same job; another in-flight extraction cannot be silently superseded.
    """
    if not re.fullmatch(r"[0-9]{5,20}", listing_key):
        raise HTTPException(422, "Invalid Etsy Listing ID")
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(422, "JSON object required") from None
    if (not isinstance(body, dict) or
        set(body) != {"job_id", "asset_id", "output_sha256"} or
        not isinstance(body["job_id"], str) or
        not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", body["job_id"]) or
        not isinstance(body["asset_id"], str) or
        not re.fullmatch(r"(?:fast|candidate|[0-9a-f]{24})", body["asset_id"]) or
        not isinstance(body["output_sha256"], str) or
        not re.fullmatch(r"[0-9a-f]{64}", body["output_sha256"])):
        raise HTTPException(422, "Valid saved Design identity required")
    if not extraction_enabled():
        raise HTTPException(503, "Windows Image Agent extraction is disabled")
    from .image_agent import (
        orchestrator_enabled, design_storage_capacity, storage_capacity,
    )
    storage = (design_storage_capacity() if orchestrator_enabled()
               else storage_capacity())
    if not storage["ready"]:
        raise HTTPException(503, "Design extraction storage is not ready")

    tenant = principal.active_tenant_id
    # Serialize source changes and retries using the extraction queue lock.
    lock_extraction_queue(db, tenant)
    picked = db.scalar(select(Picked).where(
        Picked.tenant_id == tenant, Picked.listing_key == listing_key,
    ).with_for_update())
    if picked is None:
        raise HTTPException(404, "Picked listing not found")
    old = db.scalar(select(ProcessingJobModel).where(
        ProcessingJobModel.id == body["job_id"],
        ProcessingJobModel.tenant_id == tenant,
        ProcessingJobModel.job_type == EXTRACTION_JOB_TYPE,
        ProcessingJobModel.entity_type == "etsy_listing",
        ProcessingJobModel.entity_id == listing_key,
        ProcessingJobModel.status == "completed",
        ProcessingJobModel.cancellation_requested.is_(False),
    ).limit(1))
    if old is None:
        raise HTTPException(404, "Saved Design source job not found")
    selected = next((asset for asset in project_design_assets(old)
                     if asset["id"] == body["asset_id"] and
                     asset["output_sha256"] == body["output_sha256"]), None)
    if selected is None:
        raise HTTPException(409, "Design image has changed; refresh the gallery")
    previous_payload = old.payload_json if isinstance(old.payload_json, dict) else {}
    source = previous_payload.get("source")
    source_url = latest_thumbnail_override(db, tenant, listing_key) or verified_image_url(
        source.get("url") if isinstance(source, dict) else None)
    if not source_url:
        raise HTTPException(409, "Original Etsy image source is unavailable")
    active = db.scalar(select(ProcessingJobModel).where(
        ProcessingJobModel.tenant_id == tenant,
        ProcessingJobModel.job_type == EXTRACTION_JOB_TYPE,
        ProcessingJobModel.entity_type == "etsy_listing",
        ProcessingJobModel.entity_id == listing_key,
        ProcessingJobModel.cancellation_requested.is_(False),
        ProcessingJobModel.status.in_(("pending", "retry", "processing")),
    ).order_by(ProcessingJobModel.created_at.desc(),
               ProcessingJobModel.id.desc()).limit(1))
    retry_identity = {"source_job_id": old.id, "asset_id": selected["id"],
                      "output_sha256": selected["output_sha256"]}
    if active:
        details = active.payload_json if isinstance(active.payload_json, dict) else {}
        previous_retry = details.get("retry")
        if isinstance(previous_retry, dict) and all(
            previous_retry.get(key) == value
            for key, value in retry_identity.items()
        ):
            return {"ok": True, "already_queued": True,
                    "job_id": active.id, "status": active.status,
                    "manual_qa_required": True}
        raise HTTPException(409, "An extraction for this listing is already running")
    job = create_extraction_retry(db, tenant, listing_key, old, selected, source_url)
    db.commit()
    return {"ok": True, "already_queued": False,
            "job_id": job.id, "status": job.status,
            "manual_qa_required": True}


@router.get("/listings/{listing_key}/extraction")
def listing_extraction_status(
    listing_key: str,
    principal: CurrentPrincipal = Depends(READ), db: Session = Depends(get_db),
):
    """Read-only, tenant-scoped status; no image generation or external side effects."""
    if not re.fullmatch(r"[0-9]{5,20}", listing_key):
        raise HTTPException(422, "Invalid Etsy Listing ID")
    tenant = principal.active_tenant_id
    job = latest_extraction_job(db, tenant, listing_key)
    if db.get(Picked, (tenant, listing_key)) is None:
        if job is not None and not extraction_job_allowed(db, tenant, job):
            return {"listingKey": listing_key, "status": "not_picked", "job_id": None}
        if job is None:
            current = db.scalar(select(Listing.listing_key).where(
                *_listing_state_conditions(
                    tenant, "eligible", pg_array=_is_postgresql(db), listing_keys=[listing_key]
                ),
                Listing.listing_key == listing_key).limit(1))
            return {"listingKey": listing_key, "status": ("not_queued" if eligible_extraction_enabled() else "disabled")
                    if current else "not_picked", "job_id": None}
    if job is None:
        return {"listingKey": listing_key, "status": "source_missing" if extraction_enabled() else "disabled",
                "job_id": None}
    detail = job.payload_json if isinstance(job.payload_json, dict) else {}
    result = detail.get("result") if isinstance(detail.get("result"), dict) else {}
    qa = result.get("qa") if isinstance(result.get("qa"), dict) else {}
    candidate = detail.get("review_candidate") if isinstance(detail.get("review_candidate"), dict) else {}
    source_review = detail.get("source_review")
    watermark_hold = (isinstance(source_review, dict)
                      and source_review.get("reason") == "watermark_protected_source"
                      and source_review.get("source_sha256") == result.get("source_sha256"))
    from . import design_retry
    history = db.scalars(select(ProcessingJobModel).where(
        *design_retry.scope(tenant), ProcessingJobModel.entity_id == listing_key
    ).order_by(desc(ProcessingJobModel.created_at), desc(ProcessingJobModel.id))).all()
    retries = design_retry.views(db, tenant, history, utcnow()) if history and history[0].id == job.id else {}
    return {
        **({"design_retry": retries[listing_key]} if listing_key in retries else {}),
        **extension_progress(job, utcnow(), processing_monitors(db, tenant, [job])),
        "listingKey": listing_key, "job_id": job.id,
        "status": "watermark_hold" if watermark_hold else result.get("status") or job.status,
        "job_status": job.status,
        "cancellation_requested": job.cancellation_requested,
        "engine": result.get("engine") or "fast_then_ai", "manual_qa_required": True,
        "reason": "watermark_protected_source" if watermark_hold else (
            result.get("reason") if isinstance(result.get("reason"), str) else None),
        "review_flags": qa.get("review_flags", []),
        "upscale_factor": qa.get("upscale_factor"),
        "candidate_ready": candidate.get("status") == "review_candidate",
        "candidate_method": candidate.get("method") if candidate.get("status") == "review_candidate" else None,
        "candidate_upscale_factor": (candidate.get("qa") or {}).get("upscale_factor"),
        "print_ready": False, "rights_status": "unverified",
        "last_error": job.last_error_code,
    }


@router.get("/tiktok-listings/overview")
def tiktok_skill_overview(
    principal: CurrentPrincipal = Depends(READ),
    db: Session = Depends(get_db),
):
    tenant = principal.active_tenant_id
    counts = {status: int(value) for status, value in db.execute(
        select(ProcessingJobModel.status, func.count()).where(
            ProcessingJobModel.tenant_id == tenant,
            ProcessingJobModel.job_type == TIKTOK_LISTING_JOB_TYPE,
            ProcessingJobModel.cancellation_requested.is_(False),
        ).group_by(ProcessingJobModel.status))}
    return {"enabled": tiktok_skill_enabled(), "version": TIKTOK_LISTING_PROFILE_VERSION,
            "execution_engine": tiktok_skill_execution_engine(),
            "keyword_source": "ytrends_etsy_context",
            "ytrends_enabled": get_settings().ETSY_TIKTOK_YTRENDS_ENABLED,
            "auto_on_pick": tiktok_auto_on_pick_enabled(),
            "counts": counts, "draft_only": True}


@router.get("/listings/{listing_key}/tiktok-listing")
def listing_tiktok_skill_detail(
    listing_key: str,
    garment: str = Query(""),
    principal: CurrentPrincipal = Depends(READ),
    db: Session = Depends(get_db),
):
    """Tenant-safe, draft-only four-field TikTok Shop listing preview."""
    if not re.fullmatch(r"[0-9]{5,20}", listing_key):
        raise HTTPException(422, "Invalid Etsy Listing ID")
    tenant = principal.active_tenant_id
    picked = db.get(Picked, (tenant, listing_key))
    if picked is None:
        raise HTTPException(404, "Picked listing not found")
    from .garment_bundles import normalize_garment_code, picked_garments, tiktok_entity_id

    default_sku = picked_garments(picked)[0]
    sku = normalize_garment_code(garment, default=default_sku)
    eid = tiktok_entity_id(listing_key, sku)
    current = latest_tiktok_skill_job(db, tenant, listing_key, garment_code=sku)
    view = project_tiktok_skill(current, detail=True)
    if current is not None:
        payload = current.payload_json if isinstance(current.payload_json, dict) else {}
        parent_id = payload.get("regenerate_of_job_id")
        if isinstance(parent_id, str) and len(parent_id) == 36:
            previous = db.scalar(select(ProcessingJobModel).where(
                ProcessingJobModel.id == parent_id,
                ProcessingJobModel.tenant_id == tenant,
                ProcessingJobModel.job_type == TIKTOK_LISTING_JOB_TYPE,
                ProcessingJobModel.entity_id == eid,
                ProcessingJobModel.status == "completed",
                ProcessingJobModel.cancellation_requested.is_(False),
            ))
            old = previous.payload_json if previous is not None else None
            if isinstance(old, dict) and isinstance(old.get("result"), dict):
                view["previous_draft"] = project_tiktok_skill(
                    previous, detail=True).get("result", old["result"])
                view["previous_job_id"] = previous.id
    return {"listingKey": listing_key, "garmentCode": sku, "enabled": tiktok_skill_enabled(), **view}


@router.get("/listings/{listing_key}/print-review/{sku}")
def get_print_review(listing_key: str, sku: Literal["C1717", "G180", "G185", "G500"],
                     response: Response, principal: CurrentPrincipal = Depends(READ),
                     db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "private, no-store"
    tenant = principal.active_tenant_id
    audit = print_review.review(db, tenant, listing_key, sku)
    audit["draft"] = multi_print.summary(multi_print.row_for(db, tenant, listing_key, sku), audit)
    return audit


@router.post("/listings/{listing_key}/print-review/{sku}/draft")
def create_print_draft(listing_key: str, sku: Literal["C1717","G180","G185","G500"],
                       body: multi_print.RequestDraft, principal: CurrentPrincipal = Depends(MANAGE),
                       db: Session = Depends(get_db)):
    return multi_print.change(db, principal.active_tenant_id, listing_key, sku, body, principal.user_id)


@router.get("/listings/{listing_key}/print-review/{sku}/draft/{batch}/{slot}")
def view_print_draft(listing_key: str, sku: Literal["C1717","G180","G185","G500"],
                     batch: str, slot: int, principal: CurrentPrincipal = Depends(READ),
                     db: Session = Depends(get_db)):
    t = principal.active_tenant_id
    row = multi_print.row_for(db,t,listing_key,sku)
    if not row or row.payload_json["batch"] != batch:
        raise HTTPException(404, "missing_draft")
    multi_print.current(db,t,row.payload_json)
    return multi_print.photo(t,row.payload_json,slot)


@router.post("/listings/{listing_key}/print-review/{sku}")
def set_print_review(listing_key: str, sku: Literal["C1717", "G180", "G185", "G500"],
                     body: print_review.Decision, response: Response,
                     principal: CurrentPrincipal = Depends(MANAGE), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "private, no-store"
    return print_review.review(db, principal.active_tenant_id, listing_key, sku,
                               decision=body, actor=principal.user_id)


def _listing_idea_preflight_view(
    db: Session,
    tenant: str,
    picked: Picked,
    *,
    draft_override=None,
    garment_code: str | None = None,
) -> dict:
    from types import SimpleNamespace
    from .listing_idea_preflight import compose, table_video_links
    from .listing_sms_sync import audit_media, idea_plan, RECEIPT_KEY
    from .garment_bundles import (
        BUNDLE_OVERRIDES_KEY,
        VALID_GARMENTS,
        garment_bundle_receipt,
        normalize_garment_code,
        picked_garments,
        plan_entity_id,
        video_view_for_garment,
    )
    key = picked.listing_key
    garments = picked_garments(picked)
    sku = normalize_garment_code(garment_code, default=garments[0]) if garment_code else garments[0]
    listing = db.scalar(select(Listing).where(
        Listing.tenant_id == tenant, Listing.listing_key == key,
    ).order_by(Listing.is_current.desc(), desc(Listing.observed_at),
               desc(Listing.updated_at)).limit(1))
    source = ({
        "title": listing.title, "keyword": listing.keyword,
        "etsy_url": "https://www.etsy.com/listing/" + key,
        "views24h": listing.views24h, "in_carts": listing.in_carts,
        "bought24h": listing.bought24h, "item_reviews": listing.item_reviews,
    } if listing is not None else resolve_amazon_preflight_source(db, tenant, key))
    seo = project_tiktok_skill(latest_tiktok_skill_job(db, tenant, key, garment_code=sku), detail=True)
    extraction = latest_extraction_job(db, tenant, key)
    designs = (project_design_assets(extraction)
               if extraction is not None and not extraction.cancellation_requested else [])
    muse_job = db.get(CamMuseJob, (tenant, key))
    if sku == "C1717":
        scoped_muse = muse_job
        video = video_ugc_views(db, tenant, [muse_job])[key] if muse_job else video_ugc_view(None)
    else:
        video = video_view_for_garment(muse_job, sku, listing_key=key)
        if muse_job is not None:
            rec_sku = garment_bundle_receipt(muse_job, sku)
            scoped_muse = SimpleNamespace(
                listing_key=muse_job.listing_key,
                artwork_sha256=rec_sku.get("artworkSha256") or muse_job.artwork_sha256,
                artwork_asset_path=muse_job.artwork_asset_path,
                status=muse_job.status,
                source_state=muse_job.source_state,
                output_receipts=rec_sku,
            )
        else:
            scoped_muse = None
    table_links = table_video_links(scoped_muse, video, key)
    image_rows = db.scalars(select(ListingImage).where(
        ListingImage.tenant_id == tenant, ListingImage.listing_key == key)).all()
    from . import picked_fleet as pf, sms_picked_ten as ten, sms_listing_idea_lifecycle as lifecycle
    from .listing_idea_preflight import sms_tiktok_target_video_plan
    plans_by_sku: dict[str, dict] = {}
    valid_plans_by_sku: dict[str, dict] = {}
    valid_packs: set[str] = set()
    if image_rows:
        picked_iso = pf.when(picked.picked_at).isoformat()
        blocked: bool | None = None
        candidate_skus = list(dict.fromkeys([
            *garments,
            sku,
            *(r.garment_code for r in image_rows if getattr(r, "garment_code", None)),
        ]))
        for g_sku in candidate_skus:
            if g_sku not in VALID_GARMENTS:
                continue
            p_row = pf.tracked(db, tenant, plan_entity_id(key, g_sku))
            p_json = p_row.payload_json if p_row and isinstance(p_row.payload_json, dict) else None
            if p_json:
                plans_by_sku[g_sku] = p_json
                if (
                    isinstance(p_json.get("pack"), str)
                    and p_json["pack"]
                    and p_json.get("picked_at") == picked_iso
                ):
                    if blocked is None:
                        blocked = lifecycle.render_blocked(db, tenant, key)
                    if not blocked:
                        valid_plans_by_sku[g_sku] = p_json
                        valid_packs.add(p_json["pack"])
    active = valid_plans_by_sku.get(sku)
    if plans_by_sku or any(ten.marked(r) for r in image_rows):
        # A previous pack may still supply a gallery preview. Never offer it for SMS.
        image_rows = [r for r in image_rows if r.pack_id in valid_packs]
    scoped_image_rows = [r for r in image_rows if r.garment_code == sku]
    draft = picked.listing_idea_draft if draft_override is None else draft_override
    draft = draft if isinstance(draft, dict) else {}
    from .sms_mockup_incremental import KEY as mockup_progress_key, POLICY as incremental_policy
    from .listing_image_exif_sanitizer import CLEAN_EXPORT_KEY, public_clean_export_summary
    legacy_draft = {k: v for k, v in draft.items() if k not in (RECEIPT_KEY,mockup_progress_key,BUNDLE_OVERRIDES_KEY,CLEAN_EXPORT_KEY)}
    from .design_tm_screening import (
        batch_design_checks_by_listing,
        batch_mockup_checks_by_listing,
        extract_listing_scrub_terms,
    )
    from .ip_memory_v3 import get_tenant_ip_rules
    design_tm_row = (
        batch_design_checks_by_listing(db, tenant, {key}).get(key)
        or batch_mockup_checks_by_listing(db, tenant, {key}).get(key)
    )
    scrub_terms = extract_listing_scrub_terms(
        db, tenant, key, source_title=str((source or {}).get("title") or "")
    )
    tenant_ip_rules = get_tenant_ip_rules(db, tenant)
    view = compose(listing_key=key, source=source, seo=seo, designs=designs,
                   video_ugc=video, listing_image_count=len(scoped_image_rows), table_links=table_links,
                   saved=legacy_draft, design_tm=design_tm_row,
                   extra_scrub_terms=scrub_terms, tenant_ip_rules=tenant_ip_rules)
    view["garmentCode"] = sku
    view["media_integrity"] = audit_media(extraction, designs, scoped_muse, image_rows)
    view["sms_sync_v2"] = idea_plan(listing_key=key, source=source, seo=seo,
        extraction=extraction, designs=designs, muse=scoped_muse, table_links=table_links,
        saved=draft)
    from .sms_mockup_sync import project as project_sms_mockups
    master_sha = (view["media_integrity"].get("video_artwork_sha256")
                  if view["media_integrity"].get("current_video_master_verified") else None)
    vertical = sms_tiktok_target_video_plan(table_links)["candidates"]
    video_shas_by_sku: dict[str, str | None] = {}
    for g_sku in valid_plans_by_sku:
        if g_sku == sku:
            video_shas_by_sku[g_sku] = vertical[0]["sha256"] if vertical else None
        elif muse_job is not None:
            g_vid = video_view_for_garment(muse_job, g_sku, listing_key=key)
            g_rec = garment_bundle_receipt(muse_job, g_sku)
            g_proxy = SimpleNamespace(
                listing_key=muse_job.listing_key,
                artwork_sha256=g_rec.get("artworkSha256") or muse_job.artwork_sha256,
                output_receipts=g_rec,
            )
            g_cand = sms_tiktok_target_video_plan(table_video_links(g_proxy, g_vid, key))["candidates"]
            video_shas_by_sku[g_sku] = g_cand[0]["sha256"] if g_cand else None
        else:
            video_shas_by_sku[g_sku] = None
    # SMS draft order is separate from the immutable ten-role generation contract.
    # Never reinterpret an existing append-only transfer as a fresh one.
    prior = draft.get(mockup_progress_key)
    if not isinstance(prior, dict):
        prior = {}
    for code, raw in list(valid_plans_by_sku.items()):
        if not print_review.enabled(tenant, raw):
            continue
        check = print_review.inspect(tenant, key, raw, extraction)
        extra = bool(check["photos"]) or check["placement"] == "back"
        order = list(ten.ORDER) if prior.get("pack_id") == raw.get("pack") and not prior.get(
            "publication_order") else list(ten.DRAFT_ORDER)
        valid_plans_by_sku[code] = {**raw, "_print_status": {**print_review.summary(check),
                                                               "version": check["version"]},
                                     "_manual_photos": extra, "_draft_order": order}
        if code == sku:
            view["print_review"] = print_review.summary(check)
            if not check["ready"] or extra:
                gate = view["sms_sync_v2"]
                gate["ready_for_idea_review"] = False
                gate["blockers"].append("separate_product_photos_required" if extra else "print_review_required")
                gate.update(payload=None, candidate_id=None)
    view["sms_mockups_v4"] = project_sms_mockups(
        image_rows,
        master_sha,
        picked_plan=valid_plans_by_sku.get(sku),
        video_sha=vertical[0]["sha256"] if vertical else None,
        picked_plans_by_sku=valid_plans_by_sku,
        video_shas_by_sku=video_shas_by_sku,
    )
    progress = draft.get(mockup_progress_key)
    pending = progress.get("pending") if isinstance(progress,dict) else None
    view["sms_mockups_v41"] = {
        "policy":incremental_policy,
        "packs":[{"pack_id":p["pack_id"],"garment_code":p["garment_code"],
                  "review_sha256":p["review_sha256"],**p["incremental"]} for p in view["sms_mockups_v4"]["packs"]],
        "received_count":len(progress.get("received",[])) if isinstance(progress,dict) else 0,
        "pending_readback":bool(pending),
        "pending_operation_id":pending.get("operation_id") if isinstance(pending,dict) else None,
        "pending_expected_count":pending.get("expected_count") if isinstance(pending,dict) else None,
        "last_warnings":progress.get("last_warnings",[]) if isinstance(progress,dict) else [],
        "automatic_sms_writes":False}
    active_pack_id = active.get("pack") if isinstance(active, dict) else None
    view["sms_clean_exports"] = public_clean_export_summary(draft.get(CLEAN_EXPORT_KEY), pack_id=active_pack_id)
    view["sms_clean_exports_by_pack"] = {
        p["pack_id"]: public_clean_export_summary(
            draft.get(CLEAN_EXPORT_KEY), pack_id=p["pack_id"], include_slots=False
        )
        for p in view["sms_mockups_v4"]["packs"]
        if isinstance(p.get("pack_id"), str)
    }
    view["marketplace_blockers"] = list(view["blockers"])
    return view


@router.get("/listings/{listing_key}/listing-idea-preflight")
def listing_idea_preflight(
    listing_key: str,
    garment: str = Query(""),
    principal: CurrentPrincipal = Depends(READ),
    db: Session = Depends(get_db),
):
    """Compose a tenant-scoped draft from CAM; never send to SMS."""
    if not re.fullmatch(r"[0-9]{5,20}", listing_key):
        raise HTTPException(422, "Invalid Etsy Listing ID")
    tenant = principal.active_tenant_id
    picked = db.get(Picked, (tenant, listing_key))
    if picked is None:
        raise HTTPException(404, "Picked listing not found")
    return _listing_idea_preflight_view(db, tenant, picked, garment_code=garment or None)


@router.put("/listings/{listing_key}/listing-idea-preflight")
async def save_listing_idea_preflight(
    listing_key: str,
    request: Request,
    garment: str = Query(""),
    principal: CurrentPrincipal = Depends(MANAGE),
    db: Session = Depends(get_db),
):
    """Save explicit operator draft data; no external write, upload, or publish."""
    from .listing_idea_preflight import validate_draft
    if not re.fullmatch(r"[0-9]{5,20}", listing_key):
        raise HTTPException(422, "Invalid Etsy Listing ID")
    tenant = principal.active_tenant_id
    picked = db.scalar(select(Picked).where(
        Picked.tenant_id == tenant, Picked.listing_key == listing_key,
    ).with_for_update())
    if picked is None:
        raise HTTPException(404, "Picked listing not found")
    raw = await request.body()
    if len(raw) > 128 * 1024:
        raise HTTPException(413, "Listing idea draft too large")
    try:
        data = validate_draft(json.loads(raw))
    except (ValueError, TypeError, RecursionError):
        raise HTTPException(422, "Invalid listing idea draft")
    from .garment_bundles import BUNDLE_OVERRIDES_KEY
    from .listing_sms_sync import RECEIPT_KEY
    previous = picked.listing_idea_draft
    from .sms_mockup_incremental import KEY as mockup_progress_key
    from .listing_image_exif_sanitizer import CLEAN_EXPORT_KEY
    for internal_key in (RECEIPT_KEY,mockup_progress_key,BUNDLE_OVERRIDES_KEY,CLEAN_EXPORT_KEY):
        if isinstance(previous,dict) and isinstance(previous.get(internal_key),dict):
            data[internal_key]=previous[internal_key]
    view = _listing_idea_preflight_view(
        db, tenant, picked, draft_override=data,
        garment_code=(garment or data.get("garment_code") or None),
    )
    if data.get("design_sha256") and not view["selected_design"]:
        raise HTTPException(409, "Design changed or is not part of this listing")
    if data.get("rights_review_sha256") and (
            not view["selected_design"] or
            data["rights_review_sha256"] != view["selected_design"]["output_sha256"]):
        raise HTTPException(409, "Rights review must refer to selected design")
    if data.get("seo_review_job_id") and data["seo_review_job_id"] != view["seo"]["job_id"]:
        raise HTTPException(409, "SEO draft changed")
    picked.listing_idea_draft = data
    db.commit()
    return view


@router.get("/listing-media-audit")
def listing_media_audit(response: Response, after: str | None = Query(None),
                        limit: int = Query(20, ge=1, le=50),
                        principal: CurrentPrincipal = Depends(READ),
                        db: Session = Depends(get_db)):
    """Bounded, tenant-scoped read-only reconciliation; no regeneration."""
    if after is not None and not re.fullmatch(r"[0-9]{5,20}", after):
        raise HTTPException(422, "Invalid listing audit cursor")
    tenant = principal.active_tenant_id
    stmt = select(Picked).where(Picked.tenant_id == tenant)
    if after is not None:
        stmt = stmt.where(Picked.listing_key > after)
    picked_rows = db.scalars(stmt.order_by(Picked.listing_key).limit(limit + 1)).all()
    items = []
    for picked in picked_rows[:limit]:
        view = _listing_idea_preflight_view(db, tenant, picked)
        plan = view["sms_sync_v2"]
        media = view["media_integrity"]
        clean_exp = view.get("sms_clean_exports")
        items.append({"listing_key": picked.listing_key,
                      "media_integrity": media,
                      "ready_for_idea_review": plan["ready_for_idea_review"],
                      "idea_blockers": plan["blockers"],
                      "readback_state": plan["readback_state"],
                      "sms_clean_ready": bool(isinstance(clean_exp, dict) and clean_exp.get("complete_ten")),
                      "sms_clean_software": clean_exp.get("software") if isinstance(clean_exp, dict) else None})
    response.headers["Cache-Control"] = "no-store"
    return {"policy": "CAM_SMS_SYNC_V2", "items": items, "read_only": True,
            "next_after": picked_rows[limit - 1].listing_key if len(picked_rows) > limit else None}


@router.get("/sms-listing-ideas/snapshot")
def sms_listing_idea_links(response: Response, principal: CurrentPrincipal = Depends(READ),
                           db: Session = Depends(get_db)):
    from .sms_listing_idea_lifecycle import export_links
    response.headers["Cache-Control"] = "private, no-store"
    return export_links(db, principal.active_tenant_id)


@router.post("/sms-listing-ideas/snapshot")
async def sms_listing_idea_observations(request: Request, response: Response,
                                       principal: CurrentPrincipal = Depends(MANAGE),
                                       db: Session = Depends(get_db)):
    from .sms_listing_idea_lifecycle import ingest
    response.headers["Cache-Control"] = "no-store"
    if (request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json"
            or request.headers.get("sec-fetch-site", "").lower() == "cross-site"):
        raise HTTPException(415, "SMS observations require same-site JSON")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 512 * 1024:
            raise HTTPException(413, "SMS observation batch too large")
        raw.extend(chunk)
    try:
        result = ingest(db, principal.active_tenant_id, json.loads(raw))
    except (ValueError, TypeError, RecursionError):
        raise HTTPException(422, "Invalid SMS lifecycle observation") from None
    db.commit()
    return result


@router.get("/sms-sync-stage")
def sms_sync_stage(response: Response, principal: CurrentPrincipal = Depends(MANAGE),
                   db: Session = Depends(get_db)):
    """Read operator evidence for this tenant only; no SMS, Drive or CAM writes."""
    from .sms_sync_stage import load_stage, project_stage
    response.headers["Cache-Control"] = "private, no-store"
    tenant = principal.active_tenant_id
    try:
        stage = load_stage(tenant)
    except (OSError, ValueError, TypeError, RecursionError):
        raise HTTPException(503, "SMS stage unavailable") from None
    if stage is None:
        return project_stage(None, {})
    keys = [row["etsy_id"] for row in stage["receipts"]]
    records = db.execute(select(Picked.listing_key, Picked.listing_idea_draft).where(
        Picked.tenant_id == tenant, Picked.listing_key.in_(keys))).all()
    return project_stage(stage, dict(records))


async def _sms_mockup_body(request):
    if (request.headers.get("content-type","").split(";")[0].strip().lower()!="application/json"
            or request.headers.get("sec-fetch-site","").lower()=="cross-site"):
        raise HTTPException(415,"SMS mockup review requires same-site JSON")
    raw=bytearray()
    async for chunk in request.stream():
        if len(raw)+len(chunk)>16384:
            raise HTTPException(413,"SMS mockup request too large")
        raw.extend(chunk)
    try:
        body=json.loads(raw)
    except (ValueError,TypeError,RecursionError):
        raise HTTPException(422,"Invalid SMS mockup request") from None
    if not isinstance(body,dict) or body.get("confirm") is not True:
        raise HTTPException(422,"Explicit mockup review confirmation required")
    return body


def _sms_mockup_pack(db, tenant, listing_key, body, *, lock=False):
    from .sms_mockup_sync import pack_sha, SHA
    if (not re.fullmatch(r"[0-9]{5,20}", listing_key)
            or not isinstance(body.get("pack_id"),str)
            or not re.fullmatch(r"sp-[a-f0-9]{40}",body["pack_id"])
            or body.get("garment_code") not in ("C1717","G500","G180","G185")
            or not isinstance(body.get("expected_pack_sha256"),str)
            or not SHA.fullmatch(body["expected_pack_sha256"])):
        raise HTTPException(422,"Invalid SMS mockup pack identity")
    stmt=select(Picked).where(Picked.tenant_id==tenant,Picked.listing_key==listing_key)
    picked=db.scalar(stmt.with_for_update() if lock else stmt)
    if picked is None:
        raise HTTPException(404,"Picked listing not found")
    view=_listing_idea_preflight_view(db,tenant,picked,garment_code=body["garment_code"])
    matches=[p for p in view["sms_mockups_v4"]["packs"] if p["pack_id"]==body["pack_id"]
             and p["garment_code"]==body["garment_code"]]
    if (len(matches)!=1 or not matches[0]["matches_current_master"]
            or pack_sha(matches[0])!=body["expected_pack_sha256"]):
        raise HTTPException(409,"SMS mockup pack changed or current master unavailable")
    stmt=select(ListingImage).where(ListingImage.tenant_id==tenant,
            ListingImage.listing_key==listing_key,ListingImage.pack_id==body["pack_id"],
            ListingImage.garment_code==body["garment_code"]).order_by(ListingImage.slot)
    rows=list(db.scalars(stmt.with_for_update() if lock else stmt))
    return matches[0],rows,view


@router.post("/listings/{listing_key}/sms-mockups-color-evidence")
async def report_sms_mockup_colors(listing_key:str,request:Request,response:Response,
        principal:CurrentPrincipal=Depends(MANAGE),db:Session=Depends(get_db)):
    raise HTTPException(410, "Retired color protocol. Use the verified ten-image plan.")


@router.post("/listings/{listing_key}/sms-mockups-prepare")
async def prepare_sms_mockups(listing_key:str,request:Request,response:Response,
        principal:CurrentPrincipal=Depends(MANAGE),db:Session=Depends(get_db)):
    """Prepare exact update-only review payload for an existing SMS Idea using clean PTS/Canva PNGs."""
    from .listing_image_exif_sanitizer import (
        ensure_pack_sms_clean_exports,
        normalize_profile_choice,
        public_clean_export_summary,
    )
    from .sms_mockup_share import prepare
    from .sms_mockup_sync import pack_sha
    from types import SimpleNamespace
    import httpx
    body=await _sms_mockup_body(request)
    response.headers["Cache-Control"]="private, no-store"
    req_keys={"confirm","pack_id","garment_code","expected_pack_sha256","target_id","shop","color_choices","current_mockups"}
    if ((set(body)-{"metadata_profile"})!=req_keys or not req_keys.issubset(body)
            or body["shop"]!="Tiktok_McGowanshopdesigns" or type(body["current_mockups"]) is not int or body["current_mockups"]!=0
            or not isinstance(body["color_choices"],list) or not 1<=len(body["color_choices"])<=100
            or any(not isinstance(c,str) or not 1<=len(c)<=64 for c in body["color_choices"])):
        raise HTTPException(422,"Existing empty target and live color choices required")
    raw_profile=body.get("metadata_profile","auto")
    if not isinstance(raw_profile,str):
        raise HTTPException(422,"Invalid metadata_profile")
    try:
        metadata_profile=normalize_profile_choice(raw_profile)
    except ValueError:
        raise HTTPException(422,"Unsupported metadata_profile; use auto, photoshop, pts, or canva") from None
    tenant=principal.active_tenant_id
    pack,rows,view=_sms_mockup_pack(db,tenant,listing_key,body)
    if view["sms_mockups_v41"]["pending_readback"] or view["sms_mockups_v41"]["received_count"]:
        raise HTTPException(409,"Use incremental mockup reconciliation for existing progress")
    plan=view["sms_sync_v2"]
    receipt=plan.get("last_reported_readback") or {}
    if (plan.get("readback_state")!="reported_counts_match" or receipt.get("target_id")!=body["target_id"]
            or plan.get("garment")!=body["garment_code"]):
        raise HTTPException(409,"Record matching SMS Idea receipt before mockup handoff")
    refs=[SimpleNamespace(slot=r.slot,output_sha256=r.output_sha256,drive_file_id=r.drive_file_id,
                          drive_thumbnail_id=r.drive_thumbnail_id) for r in rows]
    db.rollback()
    try:
        clean_state=await ensure_pack_sms_clean_exports(
            db,tenant_id=tenant,listing_key=listing_key,pack_id=body["pack_id"],garment_code=body["garment_code"],requested_profile=metadata_profile
        )
        db.rollback()
        result=await prepare(pack,refs,body["color_choices"],target_id=body["target_id"],shop=body["shop"],
                             clean_exports=clean_state["slots"])
    except (ValueError,TypeError,httpx.HTTPError) as exc:
        raise HTTPException(409,detail={"code":"SMS_MOCKUP_PREPARE_BLOCKED","reason":str(exc)[:160] if isinstance(exc,ValueError) else "media_unavailable"}) from None
    _,fresh_rows,fresh=_sms_mockup_pack(db,tenant,listing_key,body)
    if ([(r.slot,r.output_sha256,r.drive_file_id,r.drive_thumbnail_id) for r in fresh_rows] !=
        [(r.slot,r.output_sha256,r.drive_file_id,r.drive_thumbnail_id) for r in refs]):
        raise HTTPException(409,"Original file identity changed during preparation")
    if (fresh["sms_sync_v2"].get("readback_state")!="reported_counts_match"
            or fresh["sms_sync_v2"].get("last_reported_readback")!=receipt):
        raise HTTPException(409,"SMS receipt changed during preparation")
    return {**result,"idea_id":receipt["idea_id"],"idea_code":receipt["idea_code"],
            "listing_key":listing_key,"pack_sha256":pack_sha(pack),
            "sms_clean_exports":public_clean_export_summary(clean_state,pack_id=body["pack_id"]),
            "sms_written":False}


@router.post("/listings/{listing_key}/sms-mockups-incremental-prepare")
async def prepare_sms_mockups_incremental(listing_key:str,request:Request,response:Response,
        principal:CurrentPrincipal=Depends(MANAGE),db:Session=Depends(get_db)):
    """Reserve one operator-reviewed append using clean PTS/Canva PNGs; never call SMS from CAM."""
    from . import sms_mockup_incremental as inc
    from .listing_image_exif_sanitizer import (
        ensure_pack_sms_clean_exports,
        normalize_profile_choice,
        public_clean_export_summary,
    )
    from .sms_mockup_share import verify_incremental_originals
    from app.modules.auth_persistence.model import AuthAuditEventModel
    from types import SimpleNamespace
    import httpx
    body=await _sms_mockup_body(request)
    response.headers["Cache-Control"]="private, no-store"
    req_keys={"confirm","pack_id","garment_code","expected_pack_sha256","target_id","shop","snapshot","allow_low_resolution"}
    if ((set(body)-{"metadata_profile"})!=req_keys or not req_keys.issubset(body)
        or body["shop"]!=inc.SHOP or type(body["allow_low_resolution"]) is not bool):
        raise HTTPException(422,"Exact incremental review required")
    raw_profile=body.get("metadata_profile","auto")
    if not isinstance(raw_profile,str):
        raise HTTPException(422,"Invalid metadata_profile")
    try:
        metadata_profile=normalize_profile_choice(raw_profile)
    except ValueError:
        raise HTTPException(422,"Unsupported metadata_profile; use auto, photoshop, pts, or canva") from None
    tenant=principal.active_tenant_id
    pack,rows,view=_sms_mockup_pack(db,tenant,listing_key,body)
    plan=view["sms_sync_v2"];receipt=plan.get("last_reported_readback") or {}
    if (plan.get("readback_state")!="reported_counts_match" or receipt.get("target_id")!=body["target_id"]
        or plan.get("garment")!=body["garment_code"]):
        raise HTTPException(409,"Record matching SMS Idea receipt before mockup handoff")
    def current_progress(picked):
        draft=picked.listing_idea_draft if isinstance(picked.listing_idea_draft,dict) else {}
        return draft.get(inc.KEY)
    picked=db.get(Picked,(tenant,listing_key))
    progress=current_progress(picked)
    opts={"idea_id":receipt["idea_id"],"target_id":body["target_id"],"shop":body["shop"],
          "allow_low_resolution":body["allow_low_resolution"]}
    clean_state=None
    try:
        live=inc.snapshot(body["snapshot"])
        slots=inc.pending_slots(pack,progress,live,**opts)
        refs=[SimpleNamespace(slot=r.slot,output_sha256=r.output_sha256,drive_file_id=r.drive_file_id,
                             drive_thumbnail_id=r.drive_thumbnail_id) for r in rows]
        db.rollback()
        if slots:
            clean_state=await ensure_pack_sms_clean_exports(
                db,tenant_id=tenant,listing_key=listing_key,pack_id=body["pack_id"],garment_code=body["garment_code"],requested_profile=metadata_profile
            )
            db.rollback()
        evidence,total=await verify_incremental_originals(
            pack,refs,slots,clean_exports=clean_state["slots"] if clean_state else None
        )
        operation,initial=inc.plan_next(pack,progress,live,evidence,**opts)
    except (ValueError,TypeError,httpx.HTTPError) as exc:
        raise HTTPException(409,detail={"code":"SMS_MOCKUP_INCREMENTAL_BLOCKED",
                "reason":str(exc)[:160] if isinstance(exc,ValueError) else "media_unavailable"}) from None
    _,fresh_rows,fresh=_sms_mockup_pack(db,tenant,listing_key,body,lock=True)
    picked=db.get(Picked,(tenant,listing_key))
    if (current_progress(picked)!=progress or fresh["sms_sync_v2"].get("readback_state")!="reported_counts_match"
        or fresh["sms_sync_v2"].get("last_reported_readback")!=receipt or
        [(r.slot,r.output_sha256,r.drive_file_id,r.drive_thumbnail_id) for r in fresh_rows] !=
        [(r.slot,r.output_sha256,r.drive_file_id,r.drive_thumbnail_id) for r in refs]):
        raise HTTPException(409,"SMS mockup state changed during preparation")
    if operation["state"]=="review_required":
        draft=dict(picked.listing_idea_draft or {})
        draft[inc.KEY]=inc.reserve(initial,operation)
        picked.listing_idea_draft=draft
        db.add(AuthAuditEventModel(tenant_id=tenant,actor_id=principal.user_id,
            action="sms_mockup_incremental_reserved",detail_json={"listing_key":listing_key,
              "operation_id":operation["operation_id"],"slots":slots,
              "metadata_software":clean_state["software"] if clean_state else None}))
        db.commit()
    return {**operation,"original_bytes_verified":total,
            "metadata_sanitized":bool(clean_state is not None),
            "sms_clean_exports":public_clean_export_summary(clean_state,pack_id=body["pack_id"]) if clean_state else None,
            "sms_written":False,"live_sms_verified_by_cam":False,"idea_code":receipt["idea_code"]}


@router.post("/listings/{listing_key}/sms-mockups-incremental-readback")
async def report_sms_mockups_incremental(listing_key:str,request:Request,response:Response,
        principal:CurrentPrincipal=Depends(MANAGE),db:Session=Depends(get_db)):
    """Explicit reconciliation; never retry an uncertain SMS write."""
    from . import sms_mockup_incremental as inc
    from app.modules.auth_persistence.model import AuthAuditEventModel
    body=await _sms_mockup_body(request)
    response.headers["Cache-Control"]="private, no-store"
    if (not re.fullmatch(r"[0-9]{5,20}",listing_key) or
        set(body)!={"confirm","operation_id","snapshot","outcome"} or
        body["outcome"] not in ("applied","partially_applied","not_applied")):
        raise HTTPException(422,"Exact operator readback required")
    tenant=principal.active_tenant_id
    picked=db.scalar(select(Picked).where(Picked.tenant_id==tenant,
        Picked.listing_key==listing_key).with_for_update())
    if picked is None:
        raise HTTPException(404,"Picked listing not found")
    draft=dict(picked.listing_idea_draft or {})
    old=draft.get(inc.KEY)
    try:
        progress=inc.record(old,body["operation_id"],body["snapshot"],outcome=body["outcome"])
    except (ValueError,TypeError) as exc:
        raise HTTPException(409,detail={"code":str(exc)}) from None
    draft[inc.KEY]=progress
    picked.listing_idea_draft=draft
    db.add(AuthAuditEventModel(tenant_id=tenant,actor_id=principal.user_id,
        action="sms_mockup_incremental_readback",detail_json={"listing_key":listing_key,
            "operation_id":body["operation_id"],"outcome":body["outcome"],
            "received_count":len(progress["received"])}))
    db.commit()
    return {"policy":inc.POLICY,"received_count":len(progress["received"]),
            "outcome":progress["last_outcome"],"warnings":progress.get("last_warnings",[]),
            "sms_image_bytes_verified":False,"sms_written":False}


@router.post("/listings/{listing_key}/sms-sync-readback")
async def report_sms_sync_readback(listing_key: str, request: Request, response: Response,
                                   principal: CurrentPrincipal = Depends(MANAGE),
                                   db: Session = Depends(get_db)):
    """Persist attributable external SMS count evidence, never claim a live SMS fetch."""
    from .listing_sms_sync import RECEIPT_KEY, validate_readback
    from app.modules.auth_persistence.model import AuthAuditEventModel

    response.headers["Cache-Control"] = "no-store"
    if not re.fullmatch(r"[0-9]{5,20}", listing_key):
        raise HTTPException(422, "Invalid Etsy Listing ID")
    if (request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json"
            or request.headers.get("sec-fetch-site", "").lower() == "cross-site"):
        raise HTTPException(415, "SMS readback requires same-site JSON")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 8192:
            raise HTTPException(413, "SMS readback request too large")
        raw.extend(chunk)
    try:
        body = json.loads(raw)
    except (ValueError, TypeError, RecursionError):
        raise HTTPException(422, "Invalid SMS readback") from None
    tenant = principal.active_tenant_id
    picked = db.scalar(select(Picked).where(Picked.tenant_id == tenant,
        Picked.listing_key == listing_key).with_for_update())
    if picked is None:
        raise HTTPException(404, "Picked listing not found")
    db.scalar(select(CamMuseJob).where(CamMuseJob.tenant_id == tenant,
        CamMuseJob.listing_key == listing_key).with_for_update())
    plan = _listing_idea_preflight_view(db, tenant, picked)["sms_sync_v2"]
    try:
        record = validate_readback(body, plan)
    except ValueError as exc:
        raise HTTPException(409, detail={"code": str(exc)}) from None
    draft = dict(picked.listing_idea_draft) if isinstance(picked.listing_idea_draft, dict) else {}
    old = draft.get(RECEIPT_KEY)
    if isinstance(old, dict) and any(old.get(k) != record[k] for k in ("idea_id", "target_id", "idea_code")):
        raise HTTPException(409, detail={"code": "SMS_READBACK_IDENTITY_CONFLICT"})
    if isinstance(old, dict) and all(old.get(k) == v for k, v in record.items()):
        return {"state": "reported_counts_match", "live_sms_verified_by_cam": False,
                "target_video_identity_verified": False, "record": old, "changed": False}
    record["reported_at"] = datetime.now(timezone.utc).isoformat()
    draft[RECEIPT_KEY] = record
    picked.listing_idea_draft = draft
    db.add(AuthAuditEventModel(tenant_id=tenant, actor_id=principal.user_id,
        action="sms_sync_v2_readback_reported", detail_json={
            "listing_key": listing_key, "candidate_id": record["candidate_id"],
            "idea_code": record["idea_code"], "target_id": record["target_id"],
            "evidence": record["evidence"], "target_videos": record["target_videos"]}))
    db.commit()
    return {"state": "reported_counts_match", "live_sms_verified_by_cam": False,
            "target_video_identity_verified": False, "record": record, "changed": True}


@router.post("/listings/{listing_key}/sms-video-share")
async def sms_video_share(listing_key: str, request: Request, response: Response,
                          principal: CurrentPrincipal = Depends(MANAGE),
                          db: Session = Depends(get_db)):
    """Confirmed per-file MP4 handoff, not a worker or marketplace operation."""
    from .sms_video_share import select_proof, live, ShareError, POLICY
    from app.modules.auth_persistence.model import AuthAuditEventModel
    from sqlalchemy.exc import DBAPIError

    response.headers["Cache-Control"] = "no-store"
    if not re.fullmatch(r"[0-9]{5,20}", listing_key):
        raise HTTPException(422, "Invalid Etsy Listing ID")
    if (request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json"
            or request.headers.get("sec-fetch-site", "").lower() == "cross-site"):
        raise HTTPException(415, "SMS video share requires same-site JSON")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 4096:
            raise HTTPException(413, "SMS video share request too large")
        raw.extend(chunk)
    try:
        body = json.loads(raw)
    except (ValueError, TypeError, RecursionError):
        raise HTTPException(422, "Invalid SMS video share request") from None
    tenant = principal.active_tenant_id
    if db.get(Picked, (tenant, listing_key)) is None:
        raise HTTPException(404, "Picked listing not found")

    def locked_proof():
        job = db.scalar(select(CamMuseJob).where(
            CamMuseJob.tenant_id == tenant, CamMuseJob.listing_key == listing_key,
        ).with_for_update(nowait=True))
        return select_proof(job, tenant, listing_key, body)

    def record(state, proof, code=None):
        db.add(AuthAuditEventModel(tenant_id=tenant, actor_id=principal.user_id,
            action="sms_video_share_" + state, detail_json={
                "policy": POLICY, "listing_key": listing_key, "aspect": proof.aspect,
                "sha256": proof.digest, "operation": body["action"], "code": code,
            }))
        db.commit()

    try:
        proof = locked_proof()
        # Persist an attributable intent before the external ACL change. Reacquire
        # the lock and revalidate the exact receipt after committing that intent.
        record("attempt", proof)
        proof = locked_proof()
        try:
            result = await live(proof, body["action"])
        except ShareError as exc:
            record("failed", proof, exc.code)
            raise
        try:
            record("complete", proof)
        except Exception:
            db.rollback()
            raise HTTPException(502, detail={"code": "SMS_VIDEO_SHARE_AUDIT_REVIEW_REQUIRED"}) from None
        return result
    except DBAPIError as exc:
        state = getattr(exc.orig, "sqlstate", None) or getattr(exc.orig, "pgcode", None)
        if state == "55P03":
            raise HTTPException(409, detail={"code": "SMS_VIDEO_BUSY"}) from None
        raise
    except ShareError as exc:
        raise HTTPException(exc.status, detail={"code": exc.code}) from None
    finally:
        db.rollback()


@router.post("/listings/{listing_key}/tiktok-listing/queue")
def queue_listing_tiktok_skill(
    listing_key: str,
    garment: str = Query(""),
    principal: CurrentPrincipal = Depends(MANAGE),
    db: Session = Depends(get_db),
):
    """Enqueue exactly one skill version/source; never run AI on request thread."""
    if not re.fullmatch(r"[0-9]{5,20}", listing_key):
        raise HTTPException(422, "Invalid Etsy Listing ID")
    if not tiktok_skill_enabled():
        raise HTTPException(503, "TikTok listing draft worker not enabled")
    tenant = principal.active_tenant_id
    picked = db.get(Picked, (tenant, listing_key))
    if picked is None:
        raise HTTPException(404, "Picked listing not found")
    from .garment_bundles import normalize_garment_code, picked_garments

    sku = normalize_garment_code(garment, default=picked_garments(picked)[0])
    listing = db.scalar(select(Listing).where(
        Listing.tenant_id == tenant, Listing.listing_key == listing_key,
        Listing.is_current.is_(True)).order_by(
            desc(Listing.observed_at), desc(Listing.updated_at)).limit(1))
    if listing is None:
        listing = resolve_amazon_virtual_listing(db, tenant, listing_key)  # type: ignore[assignment]
    if listing is None:
        raise HTTPException(409, "Listing photo source unavailable")
    job = queue_tiktok_skill_on_pick(db, tenant, listing, picked.picked_at, garment_code=sku)
    if job is None:
        raise HTTPException(409, "Verified source image unavailable")
    db.commit()
    return {"listingKey": listing_key, "garmentCode": sku, **project_tiktok_skill(job)}


@router.post("/listings/{listing_key}/tiktok-listing/retry")
def retry_listing_tiktok_skill(
    listing_key: str,
    garment: str = Query(""),
    principal: CurrentPrincipal = Depends(MANAGE),
    db: Session = Depends(get_db),
):
    """Explicit, bounded manual retry for a failed Picked listing draft."""
    if not re.fullmatch(r"[0-9]{5,20}", listing_key):
        raise HTTPException(422, "Invalid Etsy Listing ID")
    if not tiktok_skill_enabled():
        raise HTTPException(503, "TikTok listing draft worker not enabled")
    tenant = principal.active_tenant_id
    picked = db.get(Picked, (tenant, listing_key))
    if picked is None:
        raise HTTPException(404, "Picked listing not found")
    from .garment_bundles import normalize_garment_code, picked_garments

    sku = normalize_garment_code(garment, default=picked_garments(picked)[0])
    listing = db.scalar(select(Listing).where(
        Listing.tenant_id == tenant, Listing.listing_key == listing_key,
        Listing.is_current.is_(True)).order_by(
            desc(Listing.observed_at), desc(Listing.updated_at)).limit(1))
    if listing is None:
        listing = resolve_amazon_virtual_listing(db, tenant, listing_key)  # type: ignore[assignment]
    if listing is None:
        raise HTTPException(409, "Listing photo source unavailable")
    job = retry_tiktok_failed_draft(db, tenant, listing, picked.picked_at, garment_code=sku)
    if job is None:
        raise HTTPException(409, "Verified source image unavailable")
    if job.status == "failed":
        raise HTTPException(409, "Manual retry limit reached")
    db.commit()
    return {"listingKey": listing_key, "garmentCode": sku, **project_tiktok_skill(job)}


@router.post("/listings/{listing_key}/tiktok-listing/regenerate")
def regenerate_listing_tiktok_skill(
    listing_key: str,
    garment: str = Query(""),
    principal: CurrentPrincipal = Depends(MANAGE),
    db: Session = Depends(get_db),
):
    """Create a new YTrends-aware draft with the configured engine; preserve old."""
    if not re.fullmatch(r"[0-9]{5,20}", listing_key):
        raise HTTPException(422, "Invalid Etsy Listing ID")
    if not tiktok_skill_enabled():
        raise HTTPException(503, "TikTok listing worker not enabled")
    tenant = principal.active_tenant_id
    picked = db.get(Picked, (tenant, listing_key))
    if picked is None:
        raise HTTPException(404, "Picked listing not found")
    from .garment_bundles import normalize_garment_code, picked_garments

    sku = normalize_garment_code(garment, default=picked_garments(picked)[0])
    listing = db.scalar(select(Listing).where(
        Listing.tenant_id == tenant,
        Listing.listing_key == listing_key,
        Listing.is_current.is_(True),
    ).order_by(desc(Listing.observed_at), desc(Listing.updated_at)).limit(1))
    if listing is None:
        listing = resolve_amazon_virtual_listing(db, tenant, listing_key)  # type: ignore[assignment]
    if listing is None:
        raise HTTPException(409, "Listing photo source unavailable")
    job = regenerate_tiktok_completed_draft(db, tenant, listing, picked.picked_at, garment_code=sku)
    if job is None:
        raise HTTPException(409, "Completed draft, verified image, or regeneration quota unavailable")
    db.commit()
    return {"listingKey": listing_key, "garmentCode": sku, "enabled": True,
            **project_tiktok_skill(job)}


@router.post("/listings/{listing_key}/tiktok-listing/ytrends/refresh")
async def refresh_listing_tiktok_ytrends(
    listing_key: str,
    garment: str = Query(""),
    principal: CurrentPrincipal = Depends(MANAGE),
    db: Session = Depends(get_db),
):
    """Explicit Etsy research refresh for a completed draft, without Gemini spend."""
    if not re.fullmatch(r"[0-9]{5,20}", listing_key):
        raise HTTPException(422, "Invalid Etsy Listing ID")
    settings = get_settings()
    if not tiktok_skill_enabled() or not settings.ETSY_TIKTOK_YTRENDS_ENABLED:
        raise HTTPException(503, "YTrends research is disabled")
    tenant = principal.active_tenant_id
    picked = db.get(Picked, (tenant, listing_key))
    if picked is None:
        raise HTTPException(404, "Picked listing not found")
    from .garment_bundles import normalize_garment_code, picked_garments

    sku = normalize_garment_code(garment, default=picked_garments(picked)[0])
    current = latest_tiktok_skill_job(db, tenant, listing_key, garment_code=sku)
    payload = current.payload_json if current is not None else None
    if (current is None or current.status != "completed" or
            current.cancellation_requested or not isinstance(payload, dict) or
            not isinstance(payload.get("result"), dict)):
        raise HTTPException(409, "Completed Picked listing draft required")
    source_title = payload.get("source_title")
    if not isinstance(source_title, str):
        raise HTTPException(409, "Source title unavailable")
    evidence = await research_etsy_keyword_set(
        commercial.adapt_title(source_title, garment_code=sku) if commercial.enabled(tenant) else source_title, enabled=True,
        bearer_token=settings.ETSY_TIKTOK_YTRENDS_BEARER_TOKEN.get_secret_value(),
        timeout_seconds=settings.ETSY_TIKTOK_YTRENDS_TIMEOUT_SECONDS,
        force_refresh=True,  # a user click must query the source, not 6h cache
    )
    # Revalidate tenant, ownership and completed status after the network wait.
    locked = db.scalar(select(ProcessingJobModel).where(
        ProcessingJobModel.id == current.id,
        ProcessingJobModel.tenant_id == tenant,
        ProcessingJobModel.job_type == TIKTOK_LISTING_JOB_TYPE,
        ProcessingJobModel.status == "completed",
        ProcessingJobModel.cancellation_requested.is_(False),
    ).with_for_update())
    if locked is None or db.get(Picked, (tenant, listing_key)) is None:
        raise HTTPException(409, "Draft changed while researching")
    locked_payload = dict(locked.payload_json or {})
    if not isinstance(locked_payload.get("result"), dict):
        raise HTTPException(409, "Draft no longer available")
    old_result = dict(locked_payload["result"])
    merged = merge_keyword_evidence(old_result.get("ytrends_evidence"), evidence)
    # Five candidate keywords with null metrics are NOT a successful MCP
    # refresh. Keep the existing draft untouched when all provider calls fail
    # (including when the MCP returns an unavailable five-row placeholder).
    if not source_backed_keyword_count(merged):
        raise HTTPException(503, "YTrends currently has no verified Etsy source response; previous draft preserved")
    if verified_keyword_count(merged) < verified_keyword_count(
            old_result.get("ytrends_evidence")):
        raise HTTPException(503, "YTrends returned fewer verified rows; previous research preserved")
    locked_payload["result"] = attach_tiktok_ytrends_evidence(
        old_result, merged)
    locked.payload_json = locked_payload
    db.commit()
    return {"listingKey": listing_key, "enabled": True,
            **project_tiktok_skill(locked, detail=True)}


@router.post("/tiktok-listings/backfill")
async def backfill_picked_tiktok_skill(
    request: Request,
    principal: CurrentPrincipal = Depends(MANAGE),
    db: Session = Depends(get_db),
):
    """Bounded, idempotent backfill; dry-run by default and no synchronous AI calls."""
    if not tiktok_skill_enabled():
        raise HTTPException(503, "TikTok listing draft worker not enabled")
    try:
        data = await request.json()
    except ValueError:
        raise HTTPException(422, "JSON object required") from None
    if not isinstance(data, dict) or set(data) - {"limit", "dry_run"}:
        raise HTTPException(422, "Only limit and dry_run supported")
    from app.core.config import get_settings
    max_batch = max(1, min(200, get_settings().ETSY_TIKTOK_BACKFILL_MAX_PER_REQUEST))
    limit = data.get("limit", 5)
    preview = data.get("dry_run", True)
    if type(limit) is not int or not 1 <= limit <= max_batch or type(preview) is not bool:
        raise HTTPException(422, "Invalid backfill options")
    tenant = principal.active_tenant_id
    rows = db.execute(select(Picked, Listing).join(
        Listing, and_(Listing.tenant_id == Picked.tenant_id,
                      Listing.listing_key == Picked.listing_key)).where(
        Picked.tenant_id == tenant, Listing.is_current.is_(True),
        ~Listing.title.ilike("%custom%"),
        _blacklist_condition(tenant, pg_array=_is_postgresql(db)), _qualified_listing_condition(),
        ~select(ProcessingJobModel.id).where(
            ProcessingJobModel.tenant_id == tenant,
            ProcessingJobModel.job_type == TIKTOK_LISTING_JOB_TYPE,
            ProcessingJobModel.entity_id == Picked.listing_key,
            ProcessingJobModel.cancellation_requested.is_(False),
        ).correlate(Picked).exists(),
    ).order_by(Picked.picked_at.asc(), desc(Listing.updated_at)).limit(2500))
    seen: set[str] = set()
    created = ready = missing_image = 0
    for picked, listing in rows:
        if picked.listing_key in seen:
            continue
        seen.add(picked.listing_key)
        metadata = listing.metadata_json if isinstance(listing.metadata_json, dict) else {}
        photo = verified_image_url(metadata.get("fullImageUrl")) or verified_image_url(
            metadata.get("thumbnailUrl"))
        if not photo:
            missing_image += 1
            continue
        ready += 1
        if not preview and queue_tiktok_skill_on_pick(db, tenant, listing, picked.picked_at):
            created += 1
        if ready >= limit:
            break
    if not preview:
        db.commit()
    return {"ok": True, "dry_run": preview, "ready": ready, "created": created,
            "missing_image": missing_image, "limit": limit,
            "max_batch": max_batch,
            "keyword_source": "ytrends_etsy_context", "draft_only": True}


@router.put("/listings/{listing_key}/later")
async def set_listing_later(
    listing_key: str, request: Request,
    principal: CurrentPrincipal = Depends(MANAGE), db: Session = Depends(get_db),
):
    """Use one listing as a Later topic seed; related current/future IDs follow.

    Later is an internal review classification, not a blacklist or Scout command.
    Removing a manual seed recomputes its related group; dismissing an automatic
    match suppresses only that listing, even after future Windows syncs.
    """
    if not (re.fullmatch(r"[0-9]{5,20}", listing_key) or re.fullmatch(r"[A-Za-z0-9]{10}", listing_key)):
        raise HTTPException(422, "Invalid Listing ID")
    try:
        payload = await request.json()
    except ValueError:
        raise HTTPException(422, "JSON object required") from None
    if not isinstance(payload, dict) or not isinstance(payload.get("later"), bool):
        raise HTTPException(422, "later must be true or false")
    return await run_in_threadpool(_write_later, db, principal.active_tenant_id, listing_key, payload)


def _lock_later_edits(db: Session, tenant: str) -> None:
    # Two browser writes can now arrive together. Serialize their seed
    # snapshots per tenant without holding the extraction/worker queue lock.
    if db.get_bind().dialect.name == "postgresql":
        digest = hashlib.sha256(("cam:later:v1:" + tenant).encode()).digest()
        key = int.from_bytes(digest[:8], "big", signed=True)
        db.scalar(select(func.pg_advisory_xact_lock(key)))


def _write_later(db: Session, tenant: str, listing_key: str, payload: dict):
    amz_id = resolve_amazon_identity(db, tenant, listing_key)
    if amz_id is not None:
        return write_unified_amazon_later(
            db, tenant, listing_key, amz_id[0], amz_id[1], later=payload["later"]
        )
    _lock_later_edits(db, tenant)
    is_pg = _is_postgresql(db)
    identity = (tenant, listing_key)
    seed = db.get(LaterSeed, identity)
    match = db.get(LaterMatch, identity)
    if db.scalar(_auto_later_ids(tenant, [listing_key])) is not None:
        if not payload["later"]:
            raise HTTPException(409, "Automatic Later keyword rule cannot be dismissed")
        return {"listingKey": listing_key, "later": True, "auto": True}
    if payload["later"]:
        if db.get(Picked, identity) is not None:
            raise HTTPException(409, "Unpick this product before using Later")
        # Keep the same qualification, tenant and blacklist gates as Pick.
        source = db.scalar(select(Listing).where(
            Listing.tenant_id == tenant,
            Listing.listing_key == listing_key,
            Listing.is_current.is_(True),
            ~Listing.title.ilike("%custom%"),
            _blacklist_condition(tenant, pg_array=is_pg),
            _qualified_listing_condition(),
        ).order_by(desc(Listing.observed_at)).limit(1))
        if source is None:
            raise HTTPException(404, "Eligible listing not found")
        seed_inserted = False
        seed_title_changed = False
        if seed is None:
            if count(db, LaterSeed, tenant) >= LATER_SEED_LIMIT:
                raise HTTPException(422, f"Later has reached the {LATER_SEED_LIMIT} seed limit")
            db.add(LaterSeed(
                tenant_id=tenant, listing_key=listing_key,
                title=source.title, analysis_json=seed_analysis(source.title),
                created_at=utcnow(),
            ))
            seed_inserted = True
        elif seed.title != source.title:
            seed.title = source.title
            seed.analysis_json = seed_analysis(source.title)
            seed_title_changed = True
        if seed_title_changed:
            db.flush()
            refresh_later_matches(db, tenant)
        elif (
            seed_inserted
            or match is None
            or match.state != "matched"
            or match.seed_listing_key != listing_key
        ):
            db.flush()
            refresh_later_matches(db, tenant, added_seed_keys=[listing_key])
    elif seed is not None:
        remove_later_seeds(db, tenant, [listing_key])
        # Explicit removal must take the listing out of Later even when it
        # still resembles another seed; a new manual Later can re-seed it.
        suppress_removed_seed(db, tenant, listing_key)
    elif match is not None and match.state != "dismissed":
        match.state = "dismissed"
        match.reason = "Đã ẩn khỏi Later"
        match.updated_at = utcnow()
    db.commit()
    return {"listingKey": listing_key, "later": payload["later"]}


@router.post("/listings/bulk")
async def bulk_listing_decision(
    request: Request,
    principal: CurrentPrincipal = Depends(MANAGE),
    db: Session = Depends(get_db),
):
    """One guarded transaction for the currently selected Eligible rows.

    The Later operation adds topic seeds and rebuilds related matches only once.
    Pick continues to create its existing external-only extraction receipt.
    Windows SMS Ideas sees new picks through the complete Picked feed.
    """
    try:
        payload = await request.json()
    except ValueError:
        raise HTTPException(422, "JSON object required") from None
    if not isinstance(payload, dict):
        raise HTTPException(422, "JSON object required")
    action = payload.get("action")
    ids = payload.get("listingKeys")
    if action not in {"pick", "later"}:
        raise HTTPException(422, "action must be pick or later")
    if not isinstance(ids, list) or not 1 <= len(ids) <= 200:
        raise HTTPException(422, "Select 1-200 listing IDs from the visible page")
    if any(not isinstance(item, str) or not (
        re.fullmatch(r"[0-9]{5,20}", item) or re.fullmatch(r"[A-Za-z0-9]{10}", item)
    ) for item in ids) or len(set(ids)) != len(ids):
        raise HTTPException(422, "Invalid or duplicate listing ID")
    from .garment_bundles import normalize_garments
    target_garments = normalize_garments(payload.get("garments")) if action == "pick" else None
    return await run_in_threadpool(
        _write_bulk, db, principal.active_tenant_id, action, ids, target_garments
    )


def _write_bulk(
    db: Session,
    tenant: str,
    action: str,
    ids: list[str],
    garments: list[str] | None = None,
):
    from .garment_bundles import normalize_garments
    target_garments = normalize_garments(garments) if action == "pick" else []
    if action == "later":
        _lock_later_edits(db, tenant)
    else:
        lock_extraction_queue(db, tenant)
    is_pg = _is_postgresql(db)
    amz_pairs: list[tuple[str, str, str]] = []
    etsy_ids: list[str] = []
    for item in ids:
        resolved = resolve_amazon_identity(db, tenant, item)
        if resolved is not None:
            amz_pairs.append((item, resolved[0], resolved[1]))
        else:
            etsy_ids.append(item)
    amz_applied, amz_skipped = (
        apply_unified_amazon_bulk(db, tenant, action, amz_pairs, garments=target_garments)
        if amz_pairs
        else ([], [])
    )
    if not etsy_ids:
        db.commit()
        return {
            "ok": True, "action": action, "requested": len(ids),
            "applied": len(amz_applied), "appliedListingKeys": amz_applied,
            "skippedCount": len(amz_skipped), "skipped": amz_skipped,
            **({"targetGarments": target_garments} if action == "pick" else {}),
        }
    total_requested = len(ids)
    ids = etsy_ids
    qualified = db.scalars(select(Listing).where(
        Listing.tenant_id == tenant, Listing.listing_key.in_(ids),
        Listing.is_current.is_(True), ~Listing.title.ilike("%custom%"),
        _blacklist_condition(tenant, pg_array=is_pg), _qualified_listing_condition(),
    ).order_by(desc(Listing.observed_at), desc(Listing.updated_at))).all()
    sources = {}
    for source in qualified:
        sources.setdefault(source.listing_key, source)
    blocked = set(db.scalars(_auto_later_ids(tenant, ids)).all())
    picked = {row.listing_key: row for row in db.scalars(select(Picked).where(
        Picked.tenant_id == tenant, Picked.listing_key.in_(ids))).all()}
    seeds = set(db.scalars(select(LaterSeed.listing_key).where(
        LaterSeed.tenant_id == tenant, LaterSeed.listing_key.in_(ids))).all())
    remaining_seeds = max(0, LATER_SEED_LIMIT - count(db, LaterSeed, tenant)) if action == "later" else 0
    applied, skipped = [], []
    for listing_id in ids:
        source = sources.get(listing_id)
        reason = (
            "not_eligible" if source is None else
            "automatic_later" if listing_id in blocked else
            "already_picked" if action == "pick" and listing_id in picked else
            "must_unpick_first" if action == "later" and listing_id in picked else
            "already_later" if action == "later" and listing_id in seeds else
            "later_limit_reached" if action == "later" and remaining_seeds <= 0 else None
        )
        if reason:
            skipped.append({"listingKey": listing_id, "reason": reason})
            continue
        if action == "pick":
            decision = Picked(
                tenant_id=tenant,
                listing_key=listing_id,
                picked_at=utcnow(),
                target_garments=target_garments,
            )
            db.add(decision)
            create_extraction_on_pick(db, tenant, source, decision.picked_at)
            queue_tiktok_skill_on_pick(
                db,
                tenant,
                source,
                decision.picked_at,
                automatic=True,
                garment_code=target_garments[0],
            )
        else:
            db.add(LaterSeed(
                tenant_id=tenant, listing_key=listing_id,
                title=source.title, analysis_json=seed_analysis(source.title),
                created_at=utcnow(),
            ))
            remaining_seeds -= 1
        applied.append(listing_id)
    if action == "later" and applied:
        db.flush()
        refresh_later_matches(db, tenant, added_seed_keys=applied)
    elif action == "pick" and seeds.intersection(applied):
        _lock_later_edits(db, tenant)
        db.flush()
        release_seed_for_pick(db, tenant, seeds.intersection(applied))
    all_applied = applied + amz_applied
    all_skipped = skipped + amz_skipped
    db.commit()
    return {"ok": True, "action": action, "requested": total_requested,
            "applied": len(all_applied), "appliedListingKeys": all_applied,
            "skippedCount": len(all_skipped), "skipped": all_skipped,
            **({"targetGarments": target_garments} if action == "pick" else {})}


@router.get("/keywords")
def keywords(
    page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=1000),
    q: str = "", session_id: str | None = None, status: str = "",
    sort: str = "updatedAt", dir: str = "desc",
    principal: CurrentPrincipal = Depends(READ), db: Session = Depends(get_db),
):
    tenant = principal.active_tenant_id
    where = [Keyword.tenant_id == tenant]
    if q: where.append(Keyword.keyword.ilike("%" + q[:160] + "%"))
    if session_id and session_id != "all": where.append(Keyword.source_session_id == session_id[:150])
    if status and status != "all": where.append(Keyword.status == status[:50])
    columns = {
        "updatedAt": Keyword.updated_at, "keyword": Keyword.keyword,
        "depth": Keyword.depth, "priority": Keyword.priority,
        "status": Keyword.status, "matchedCount": Keyword.matched_count,
    }
    rows, total = _paged(db,
        select(Keyword).where(*where).order_by(
            _direction(dir)(columns.get(sort, Keyword.updated_at)), Keyword.node_id),
        select(func.count()).select_from(Keyword).where(*where), page, page_size,
    )
    return _response([{
        "sessionId": row.source_session_id, "id": row.node_id,
        "parentId": row.parent_id, "keyword": row.keyword, "depth": row.depth,
        "priority": row.priority, "status": row.status, "reason": row.reason,
        "evidence": row.evidence_json, "matchedCount": row.matched_count,
        "sourceUrl": row.source_url, "updatedAt": row.updated_at,
    } for (row,) in rows], total, page, page_size, freshness(db, tenant))


@router.get("/trademarks")
def trademarks(
    page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=1000),
    q: str = "", status: str = "", kind: str = "",
    sort: str = "checkedAt", dir: str = "desc",
    principal: CurrentPrincipal = Depends(READ), db: Session = Depends(get_db),
):
    tenant = principal.active_tenant_id
    where = [Trademark.tenant_id == tenant]
    if q: where.append(or_(Trademark.keyword.ilike("%" + q[:160] + "%"),
                           Trademark.title.ilike("%" + q[:160] + "%")))
    if status: where.append(Trademark.status == status[:35])
    if kind: where.append(Trademark.kind == kind[:30])
    cols = {"checkedAt": Trademark.checked_at, "keyword": Trademark.keyword,
            "title": Trademark.title, "status": Trademark.status,
            "liveCount": Trademark.live_count}
    rows, total = _paged(db,
        select(Trademark).where(*where).order_by(
            _direction(dir)(cols.get(sort, Trademark.checked_at)), Trademark.check_id),
        select(func.count()).select_from(Trademark).where(*where), page, page_size,
    )
    return _response([{
        "checkId": row.check_id, "kind": row.kind,
        "keyword": row.keyword, "title": row.title, "status": row.status,
        "risk": row.risk, "liveCount": row.live_count,
        "deadCount": row.dead_count, "unknownCount": row.unknown_count,
        "matched": row.matched_json, "checkedAt": row.checked_at,
        "source": row.source, "sourceAsOf": row.source_as_of,
    } for (row,) in rows], total, page, page_size, freshness(db, tenant))


@router.post("/trademarks/lookup")
async def trademark_lookup(
    request: Request, principal: CurrentPrincipal = Depends(READ),
    db: Session = Depends(get_db),
):
    # Read-only offline phrase + USPTO Class 025 V2 lookup merged with tenant cache.
    from .phrase_screening_v2 import ADVISORY_NOTE, SOURCE_V2, lookup_trademark_queries

    data = await request.json()
    queries = data.get("queries") if isinstance(data, dict) else None
    mode = data.get("mode") if isinstance(data, dict) else None
    if (not isinstance(queries, list) or not 1 <= len(queries) <= 30
            or any(not isinstance(x, str) or not 1 <= len(x.strip()) <= 160 for x in queries)
            or mode not in {"exactMatch", "partialMatch"}):
        raise HTTPException(422, "Provide 1–30 queries and exactMatch or partialMatch")
    normalized = [" ".join(re.findall(r"[a-z0-9]+", x.casefold())) for x in queries]
    if any(not term for term in normalized):
        raise HTTPException(422, "Empty normalized trademark query")

    seen: dict[str, dict] = {}
    use_offline_index = (
        db.get_bind().dialect.name == "postgresql"
        or bool(os.getenv("CAM_ETSY_TM_INDEX_V2_PATH", "").strip())
    )
    if use_offline_index:
        for match in lookup_trademark_queries(queries, mode=mode):
            name = " ".join(re.findall(r"[a-z0-9]+", str(match.get("markText") or "").casefold()))
            key = str(match.get("serialNumber") or "") + ":" + name + ":" + str(match.get("liveStatus") or "")
            seen.setdefault(key, match)

    cached = db.scalars(select(Trademark).where(
        Trademark.tenant_id == principal.active_tenant_id,
        Trademark.matched_json.is_not(None),
    ).limit(5_000)).all()
    for item in cached:
        if not isinstance(item.matched_json, list):
            continue
        for match in item.matched_json:
            if not isinstance(match, dict):
                continue
            name = " ".join(re.findall(r"[a-z0-9]+", str(match.get("markText") or "").casefold()))
            if not name:
                continue
            if any(name == query if mode == "exactMatch" else query in name for query in normalized):
                key = str(match.get("serialNumber") or "") + ":" + name + ":" + str(match.get("liveStatus") or "")
                seen.setdefault(key, match)
    return {"queries": queries, "mode": mode, "matched": list(seen.values())[:200],
            "total": len(seen), "source": SOURCE_V2,
            "advisory": ADVISORY_NOTE}


@router.post("/trademarks/check-design/{listing_key}")
async def trademark_check_extracted_design(
    listing_key: str,
    force: bool = False,
    principal: CurrentPrincipal = Depends(READ),
    db: Session = Depends(get_db),
):
    """On-demand synchronous TM phrase + Visual IP check (Extracted PNG if ready, else Pre-Extraction Mockup + Title)."""
    from app.modules.amazon_spy.redesign_bridge import ASIN_RE, asin_to_redesign_key

    clean_key = (listing_key or "").strip()
    if ASIN_RE.fullmatch(clean_key.upper()):
        clean_key = asin_to_redesign_key(clean_key.upper())
    elif not re.fullmatch(r"[0-9]{5,24}", clean_key):
        raise HTTPException(422, "Invalid listing key")
    from sqlalchemy.orm import sessionmaker
    from .design_tm_screening import screen_listing_best_available
    from .phrase_screening_v2 import ADVISORY_NOTE

    bind = db.get_bind()
    db.rollback()
    factory = sessionmaker(bind=bind, expire_on_commit=False)
    result = await screen_listing_best_available(
        factory,
        tenant_id=principal.active_tenant_id,
        listing_key=clean_key,
        force_rescan=force,
    )
    return jsonable_encoder({**result, "advisory": ADVISORY_NOTE})


@router.get("/trademarks/ip-memory")
def list_trademark_ip_memory(
    principal: CurrentPrincipal = Depends(READ),
    db: Session = Depends(get_db),
):
    """List tenant-scoped Closed-Loop IP Memory rules."""
    from .ip_memory_v3 import list_ip_memory_rules

    items = list_ip_memory_rules(db, principal.active_tenant_id)
    return {"items": items, "total": len(items)}


@router.post("/trademarks/ip-memory")
async def add_trademark_ip_memory(
    request: Request,
    principal: CurrentPrincipal = Depends(MANAGE),
    db: Session = Depends(get_db),
):
    """1-click operator Closed-Loop IP Memory addition (blocks phrase across Layer 0 in 0ms)."""
    from .ip_memory_v3 import upsert_ip_memory_rule

    try:
        data = await request.json()
    except ValueError:
        raise HTTPException(422, "JSON object required") from None
    if not isinstance(data, dict):
        raise HTTPException(422, "JSON object required")
    phrase = str(data.get("phrase") or "").strip()
    owner = str(data.get("owner") or "").strip()
    reason = str(data.get("reason") or "").strip()
    listing_key = str(data.get("listingKey") or data.get("listing_key") or "").strip()
    try:
        rule = upsert_ip_memory_rule(
            db,
            principal.active_tenant_id,
            phrase=phrase,
            owner=owner,
            reason=reason,
            origin="manual_operator",
            listing_key=listing_key,
            actor_id=principal.user_id,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    db.commit()
    return {"status": "saved", "rule": rule}


@router.delete("/trademarks/ip-memory")
def remove_trademark_ip_memory(
    phrase: str = Query(..., min_length=2, max_length=140),
    principal: CurrentPrincipal = Depends(MANAGE),
    db: Session = Depends(get_db),
):
    from .ip_memory_v3 import delete_ip_memory_rule

    deleted = delete_ip_memory_rule(db, principal.active_tenant_id, phrase=phrase)
    db.commit()
    return {"status": "deleted" if deleted else "not_found", "phrase": phrase}


def _log_query(
    tenant: str, *, q: str = "", level: str = "", source: str = "",
    phase: str = "", session_id: str | None = None, keyword: str = "",
    sort: str = "at", direction: str = "desc",
):
    where = [Log.tenant_id == tenant, Log.event_at >= system_log_cutoff()]
    if q: where.append(or_(Log.message.ilike("%" + q[:160] + "%"),
                           Log.stack.ilike("%" + q[:160] + "%")))
    if level: where.append(Log.level == level[:25])
    if source: where.append(Log.source == source[:80])
    if phase: where.append(Log.phase == phase[:100])
    if keyword: where.append(Log.keyword.ilike("%" + keyword[:160] + "%"))
    if session_id and session_id != "all": where.append(Log.source_session_id == session_id[:150])
    cols = {"at": Log.event_at, "level": Log.level, "source": Log.source,
            "phase": Log.phase, "keyword": Log.keyword}
    return (select(Log).where(*where).order_by(
        _direction(direction)(cols.get(sort, Log.event_at)), Log.event_id),
        select(func.count()).select_from(Log).where(*where), where)


def _log_item(row: Log) -> dict:
    return {"eventId": row.event_id, "sessionId": row.source_session_id,
            "at": row.event_at, "level": row.level, "source": row.source,
            "category": row.category, "action": row.action, "phase": row.phase,
            "keyword": row.keyword, "message": row.message, "stack": row.stack}


@router.get("/logs")
def logs(
    page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=1000),
    q: str = "", level: str = "", source: str = "",
    phase: str = "", session_id: str | None = None, keyword: str = "",
    sort: str = "at", dir: str = "desc",
    principal: CurrentPrincipal = Depends(READ), db: Session = Depends(get_db),
):
    tenant = principal.active_tenant_id
    query, totals, _ = _log_query(
        tenant, q=q, level=level, source=source, phase=phase,
        session_id=session_id, keyword=keyword, sort=sort, direction=dir,
    )
    rows, total = _paged(db, query, totals, page, page_size)
    return _response([_log_item(row) for (row,) in rows], total, page, page_size,
                     freshness(db, tenant))


@router.get("/logs/stats")
def log_stats(
    level: str = "", source: str = "", phase: str = "",
    session_id: str | None = None, keyword: str = "", q: str = "",
    principal: CurrentPrincipal = Depends(READ), db: Session = Depends(get_db),
):
    _, _, where = _log_query(principal.active_tenant_id, q=q, level=level,
                             source=source, phase=phase,
                             session_id=session_id, keyword=keyword)
    records = db.execute(select(Log.level, func.count()).where(*where).group_by(Log.level)).all()
    levels = {name or "unknown": int(value) for name, value in records}
    return {"total": sum(levels.values()), "errors": levels.get("error", 0),
            "warnings": levels.get("warning", 0) + levels.get("warn", 0),
            "levels": levels}


def _csv_cell(value: Any) -> str:
    if value is None: return ""
    if isinstance(value, datetime): value = value.isoformat()
    value = str(value)
    if value.lstrip().startswith(("=", "+", "-", "@", "\t", "\r", "\n")):
        return "'" + value
    return value[:4000]


def _csv_response(headers: list[str], rows: list[dict], filename: str):
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(headers)
    for row in rows:
        writer.writerow([_csv_cell(row.get(key)) for key in headers])
    body = "\ufeff" + buffer.getvalue()
    return StreamingResponse(iter((body,)), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"',
                 "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
                 "X-Export-Limit": str(MAX_CSV_ROWS)})


@router.get("/export.csv")
def export_listings(
    q: str = "", session_id: str | None = None, source: str = "",
    badge: str = "", tm: str = "", sort: str = "observedAt", dir: str = "desc",
    pick_state: str = "eligible", observed_day: date | None = None,
    group_key: str = Query("", alias="group"), image_gallery: bool = False,
    principal: CurrentPrincipal = Depends(READ), db: Session = Depends(get_db),
):
    query, _ = _listings_query(principal.active_tenant_id, q=q, session_id=session_id,
                              source=source, badge=badge, tm=tm,
                              sort=sort, direction=dir, pick_state=pick_state,
                              observed_day=observed_day, group_key=group_key,
                              image_gallery=image_gallery,
                              persisted_rank=db.get_bind().dialect.name == "postgresql")
    rows = db.execute(query.limit(MAX_CSV_ROWS)).all()
    headers = ["sessionId", "keyword", "sourceKind", "badge", "tm", "bought24h",
               "views24h", "inCarts", "demandScore", "pageTitle", "url", "observedAt"]
    return _csv_response(headers, [_listing_item(listing, check, picked=pick_state == "picked")
                                   for listing, check in rows],
                         "CAM-Etsy-Spy-Listings.csv")


@router.get("/logs/export.csv")
def export_logs(
    q: str = "", level: str = "", source: str = "", phase: str = "",
    session_id: str | None = None, keyword: str = "",
    sort: str = "at", dir: str = "desc",
    principal: CurrentPrincipal = Depends(READ), db: Session = Depends(get_db),
):
    query, _, _ = _log_query(principal.active_tenant_id, q=q, level=level,
        source=source, phase=phase, session_id=session_id, keyword=keyword,
        sort=sort, direction=dir)
    headers = ["at", "level", "source", "category", "action", "phase",
               "sessionId", "keyword", "message", "stack", "eventId"]
    return _csv_response(headers, [_log_item(row) for (row,) in db.execute(
        query.limit(MAX_CSV_ROWS)).all()], "CAM-Etsy-Spy-Logs.csv")


@router.get("/agents")
def list_agents(
    principal: CurrentPrincipal = Depends(READ), db: Session = Depends(get_db),
):
    agents = db.scalars(select(Agent).where(
        Agent.tenant_id == principal.active_tenant_id,
        ~Agent.name.startswith(IMAGE_AGENT_NAME_PREFIX),
    ).order_by(desc(Agent.created_at))).all()
    return jsonable_encoder({"items": [
        {"id": item.id, "name": item.name, "machine_label": item.machine_label,
         "active": item.active, "extension_version": item.extension_version,
         "local_api_version": item.local_api_version, "last_seen_at": item.last_seen_at,
         "last_synced_at": item.last_synced_at, "cursor": item.last_cursor}
        for item in agents
    ]})


@router.post("/agents", status_code=201)
async def pair_agent(
    request: Request, principal: CurrentPrincipal = Depends(MANAGE),
    db: Session = Depends(get_db),
):
    payload = await request.json()
    if not isinstance(payload, dict):
        raise HTTPException(422, "Invalid request")
    name = text(payload.get("name"), 100, required=True)
    if name.startswith(IMAGE_AGENT_NAME_PREFIX):
        raise HTTPException(422, "Image Agent identity must be paired through the dedicated endpoint")
    agent, secret = create_agent(db, principal.active_tenant_id, name)
    return {"agent_id": agent.id, "token": secret,
            "notice": "Save this token on the Windows tool now. It will not be shown again."}


@router.post("/agents/{agent_id}/revoke")
def revoke_agent(
    agent_id: str, principal: CurrentPrincipal = Depends(MANAGE),
    db: Session = Depends(get_db),
):
    row = db.get(Agent, agent_id)
    if row is None or row.tenant_id != principal.active_tenant_id:
        raise HTTPException(404, "Agent not found")
    row.active = False
    db.commit()
    return {"ok": True}


@router.post("/agents/{agent_id}/rotate")
def rotate_agent(
    agent_id: str, principal: CurrentPrincipal = Depends(MANAGE),
    db: Session = Depends(get_db),
):
    import hashlib, secrets
    row = db.get(Agent, agent_id)
    if row is None or row.tenant_id != principal.active_tenant_id or not row.active:
        raise HTTPException(404, "Agent not found")
    secret = secrets.token_urlsafe(48)
    row.token_hash = hashlib.sha256(secret.encode()).hexdigest()
    db.commit()
    return {"agent_id": row.id, "token": secret,
            "notice": "The previous credential has been revoked. Save this token once."}


@router.post("/agents/{agent_id}/heartbeat")
async def agent_heartbeat(
    agent_id: str, request: Request, authorization: str | None = Header(None),
    db: Session = Depends(get_db),
):
    agent = await run_in_threadpool(authenticate_agent, db, agent_id, authorization)
    if int(request.headers.get("content-length", "0") or "0") > 4096:
        raise HTTPException(413, "Heartbeat too large")
    data = await request.json()
    if not isinstance(data, dict): raise HTTPException(422, "Invalid heartbeat")
    agent.machine_label = text(data.get("machine_label"), 100)
    agent.extension_version = text(data.get("extension_version"), 40)
    agent.local_api_version = text(data.get("local_api_version"), 40)
    agent.last_seen_at = utcnow()
    await run_in_threadpool(db.commit)
    return {"ok": True, "agent_id": agent.id, "server_time": utcnow()}


@router.get("/agents/{agent_id}/parent-keywords")
def agent_parent_keywords(
    agent_id: str, authorization: str | None = Header(None),
    db: Session = Depends(get_db),
):
    agent = authenticate_agent(db, agent_id, authorization)
    payload = {"ok": True, **_parent_keyword_items(db, agent.tenant_id)}
    plan = assignment(db, agent)
    if plan:
        payload["fleetPlan"] = plan
    return payload


@router.get("/agents/{agent_id}/blacklist")
def agent_blacklist(agent_id: str, authorization: str | None = Header(None),
                    db: Session = Depends(get_db)):
    agent = authenticate_agent(db, agent_id, authorization)
    return {"ok": True, **_blacklist_view(db, agent.tenant_id)}


@router.get("/agents/{agent_id}/picked-listings")
def agent_picked_listings(
    agent_id: str, response: Response,
    authorization: str | None = Header(None),
    db: Session = Depends(get_db),
):
    """Complete, tenant-scoped Picked snapshot for the outbound Windows agent.

    A partial list must never be represented as complete: the Windows agent
    uses this checksum to atomically replace its last verified Picked IDs.
    """
    agent = authenticate_agent(db, agent_id, authorization)
    if agent.name.startswith(IMAGE_AGENT_NAME_PREFIX):
        raise HTTPException(403, "Windows Etsy Spy agent required")
    rows = db.execute(
        select(Picked.listing_key, Picked.picked_at)
        .where(Picked.tenant_id == agent.tenant_id,
               Picked.listing_key.not_in(_auto_later_ids(agent.tenant_id)))
        .order_by(Picked.listing_key.asc())
        .limit(10_001)
    ).all()
    if len(rows) > 10_000:
        raise HTTPException(413, "Picked snapshot exceeds safe Windows limit")
    items = []
    for listing_id, picked_at in rows:
        if not re.fullmatch(r"[0-9]{5,20}", listing_id):
            raise HTTPException(409, "Picked inventory contains an invalid Etsy listing ID")
        if picked_at is None:
            raise HTTPException(409, "Picked inventory contains an invalid timestamp")
        if picked_at.tzinfo is None:
            picked_at = picked_at.replace(tzinfo=timezone.utc)
        items.append({"listingId": listing_id,
                      "pickedAt": picked_at.astimezone(timezone.utc)
                          .isoformat(timespec="microseconds").replace("+00:00", "Z")})
    revision = hashlib.sha256(json.dumps(
        items, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()
    response.headers["Cache-Control"] = "no-store"
    return {"ok": True, "complete": True, "total": len(items),
            "revision": revision, "items": items}



@router.get("/agents/{agent_id}/listings/{listing_key}/listing-idea-preflight")
def agent_listing_idea_preflight(
    agent_id: str, listing_key: str, response: Response,
    authorization: str | None = Header(None), db: Session = Depends(get_db),
):
    """Read one picked product for SMS review using the paired Scout credential.

    No browser session, signed media URLs, marketplace writes or attestations.
    Never accept a caller-supplied tenant, and exclude the Image Agent role.
    """
    agent = authenticate_agent(db, agent_id, authorization)
    if not re.fullmatch(r"[0-9]{5,20}", listing_key):
        raise HTTPException(422, "Invalid Etsy Listing ID")
    picked = db.scalar(select(Picked).where(
        Picked.tenant_id == agent.tenant_id, Picked.listing_key == listing_key,
        Picked.listing_key.not_in(_auto_later_ids(agent.tenant_id)),
    ))
    if picked is None:
        raise HTTPException(404, "Picked listing not found")
    view = _listing_idea_preflight_view(db, agent.tenant_id, picked)
    # Use the same draft composition as the operator UI, but do not return
    # media routes, image contents, private storage identifiers or raw receipts.
    design_fields = ("id", "position", "variant", "output_sha256",
                     "artwork_kind", "status", "rights_status", "color_match")
    def safe_design(item):
        return {k: item[k] for k in design_fields if k in item}
    videos = view.get("video_ugc") or {}
    media_status = {
        "status": videos.get("status"), "count": videos.get("count", 0),
        "artworkSha256": videos.get("artworkSha256"),
        "videos": [
            {k: item[k] for k in ("aspectRatio", "qaStatus", "storageVerified",
                "width", "height", "durationSeconds") if k in item}
            for item in videos.get("videos", [])
        ],
    }
    selected = view.get("selected_design")
    response.headers["Cache-Control"] = "no-store"
    return {**view, "designs": [safe_design(item) for item in view["designs"]],
            "selected_design": safe_design(selected) if selected else None,
            "video_ugc": media_status, "agent_export": True}


def _sms_reference_artwork(db: Session, tenant: str, listing_key: str, digest: str):
    """Bind the reference to the exact current Muse design and Picked listing."""
    from app.modules.muse_bridge.router import ARTWORK_PATH
    if not db.get(Picked, (tenant, listing_key)):
        raise HTTPException(404, "Picked listing not found")
    job = db.get(CamMuseJob, (tenant, listing_key))
    if (not job or job.artwork_sha256 != digest
            or not ARTWORK_PATH.fullmatch(job.artwork_asset_path or "")):
        raise HTTPException(404, "Current design reference unavailable")
    job_id, asset_id = job.artwork_asset_path.split("/")[6:8]
    extraction = db.get(ProcessingJobModel, job_id)
    if (not extraction or extraction.tenant_id != tenant
            or extraction.entity_id != listing_key
            or extraction.cancellation_requested
            or extraction.job_type != EXTRACTION_JOB_TYPE):
        raise HTTPException(404, "Current design reference unavailable")
    return job_id, asset_id


@router.post("/agents/{agent_id}/listings/{listing_key}/sms-design-preview-ticket")
def mint_sms_design_preview_ticket(
    agent_id: str, listing_key: str, design_sha256: str, response: Response,
    authorization: str | None = Header(None), db: Session = Depends(get_db),
):
    """Explicitly request a temporary preview for an internal SMS reference."""
    import time as clock
    from urllib.parse import urlsplit
    from .sms_design_preview import DIGEST, LISTING_ID, TTL, signature
    agent = authenticate_agent(db, agent_id, authorization)
    if not LISTING_ID.fullmatch(listing_key) or not DIGEST.fullmatch(design_sha256):
        raise HTTPException(422, "Invalid design identity")
    _sms_reference_artwork(db, agent.tenant_id, listing_key, design_sha256)
    settings = get_settings()
    secret = settings.R2_VIDEO_MEDIA_SIGNING_SECRET.get_secret_value()
    origin = settings.PUBLIC_APP_URL.rstrip("/")
    parsed = urlsplit(origin)
    if (len(secret) < 32 or parsed.scheme != "https" or not parsed.hostname
            or parsed.path or parsed.query or parsed.fragment or parsed.username or parsed.password):
        raise HTTPException(503, "SMS preview signing not configured")
    expiry = int(clock.time()) + TTL
    token = signature(secret, agent.id, agent.tenant_id, listing_key, design_sha256, expiry)
    response.headers["Cache-Control"] = "no-store"
    url = (origin + "/api/v1/etsy-spy/sms-design-preview/" + agent.id + "/" + listing_key
           + "/" + design_sha256 + "?exp=" + str(expiry) + "&sig=" + token)
    return {"listingKey": listing_key, "designSha256": design_sha256, "previewUrl": url,
            "expiresAtUnix": expiry, "previewOnly": True, "maxEdgePx": 720}


@router.api_route("/sms-design-preview/{agent_id}/{listing_key}/{digest}", methods=["GET", "HEAD"])
async def fetch_sms_design_preview(
    agent_id: str, listing_key: str, digest: str, exp: int, sig: str, request: Request,
    db: Session = Depends(get_db),
):
    """Bearer link, narrowly scoped to one preview and valid for five minutes."""
    from starlette.concurrency import run_in_threadpool
    from .sms_design_preview import AGENT_ID, verify, render_preview
    from app.modules.muse_bridge.router import _read_original_artwork
    agent = db.get(Agent, agent_id) if AGENT_ID.fullmatch(agent_id) else None
    secret = get_settings().R2_VIDEO_MEDIA_SIGNING_SECRET.get_secret_value()
    if (not agent or not agent.active or agent.name.startswith(IMAGE_AGENT_NAME_PREFIX)
            or not verify(secret, agent_id, agent.tenant_id, listing_key, digest, exp, sig)):
        raise HTTPException(404, "Reference preview unavailable")
    tenant = agent.tenant_id
    job_id, asset_id = _sms_reference_artwork(db, tenant, listing_key, digest)
    original = await _read_original_artwork(db, tenant, job_id, asset_id, digest, "design-source.png")
    preview = await run_in_threadpool(render_preview, original.body, digest)
    return Response(preview, media_type="image/png", headers={
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Content-Disposition": 'inline; filename="design-reference.png"',
    })


@router.post("/agents/{agent_id}/review-intents")
async def agent_submit_review_intent(
    agent_id: str, request: Request, response: Response,
    authorization: str | None = Header(None),
    db: Session = Depends(get_db),
):
    """One real CAM Pick/Later/Win mutation, atomically recorded once.

    No user cookie, arbitrary browser token or privilege escalation:
    the valid Windows Etsy Spy agent can affect only its own tenant/listings
    that CAM already accepted as Eligible through synchronized evidence.
    """
    agent = authenticate_agent(db, agent_id, authorization)
    if agent.name.startswith(IMAGE_AGENT_NAME_PREFIX):
        raise HTTPException(403, "Windows Etsy Spy agent required")
    raw = await request.body()
    if len(raw) > 2048:
        raise HTTPException(413, "Review intent request too large")
    if not request.headers.get("content-type", "").startswith("application/json"):
        raise HTTPException(415, "JSON request required")
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(422, "Invalid JSON request") from None
    response.headers["Cache-Control"] = "no-store"
    is_pg = _is_postgresql(db)
    return await run_in_threadpool(
        apply_review_intent,
        db,
        agent,
        data,
        qualified=_qualified_listing_condition,
        blacklisted=lambda t: _blacklist_condition(t, pg_array=is_pg),
        auto_later=_auto_later_condition,
    )


@router.get("/agents/{agent_id}/review-intents/{request_id}")
def agent_review_intent_receipt(
    agent_id: str, request_id: str, response: Response,
    authorization: str | None = Header(None),
    db: Session = Depends(get_db),
):
    """Authenticated read-only reconciliation after an uncertain HTTP reply."""
    agent = authenticate_agent(db, agent_id, authorization)
    if agent.name.startswith(IMAGE_AGENT_NAME_PREFIX):
        raise HTTPException(403, "Windows Etsy Spy agent required")
    response.headers["Cache-Control"] = "no-store"
    return get_review_receipt(db, agent, request_id)


_SMS_STATES = frozenset({
    "pending", "retry_wait", "backfill_waiting", "needs_source",
    "sending", "sent", "blocked_auth", "needs_review", "failed",
})


def _sms_datetime(value: object) -> datetime:
    if not isinstance(value, str) or len(value) > 40:
        raise HTTPException(422, "Invalid SMS timestamp")
    try:
        timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(422, "Invalid SMS timestamp") from None
    if timestamp.tzinfo is None:
        raise HTTPException(422, "SMS timestamp must include timezone")
    timestamp = timestamp.astimezone(timezone.utc)
    if timestamp > utcnow() + timedelta(minutes=5):
        raise HTTPException(422, "SMS timestamp is in the future")
    return timestamp


@router.post("/agents/{agent_id}/sms-status")
async def ingest_agent_sms_status(
    agent_id: str, request: Request,
    authorization: str | None = Header(None), db: Session = Depends(get_db),
):
    """Idempotent per-listing delivery state from the paired Windows SMS worker.

    Only a receipt-bearing 'sent' is shown as present on SMS. A stale pending
    snapshot never overwrites a confirmed send, including across re-Picks.
    """
    agent = authenticate_agent(db, agent_id, authorization)
    if agent.name.startswith(IMAGE_AGENT_NAME_PREFIX):
        raise HTTPException(403, "Windows Etsy Spy agent required")
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > 1_000_000:
            raise HTTPException(413, "SMS status batch too large")
        chunks.append(chunk)
    try:
        payload = json.loads(b"".join(chunks))
    except (ValueError, TypeError):
        raise HTTPException(422, "Invalid SMS status JSON") from None
    values = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(values, list) or len(values) > 2500:
        raise HTTPException(422, "Invalid SMS status batch")
    normalized = []
    identifiers = set()
    for item in values:
        if not isinstance(item, dict):
            raise HTTPException(422, "Invalid SMS status entry")
        listing_id = item.get("listingId")
        status = item.get("status")
        if not isinstance(listing_id, str) or not re.fullmatch(r"[0-9]{5,20}", listing_id):
            raise HTTPException(422, "Invalid SMS listing ID")
        if listing_id in identifiers or status not in _SMS_STATES:
            raise HTTPException(422, "Duplicate listing or invalid SMS state")
        identifiers.add(listing_id)
        code = item.get("smsCode")
        sms_id = item.get("smsId")
        if code is not None and (not isinstance(code, str) or len(code) > 80):
            raise HTTPException(422, "Invalid SMS receipt code")
        if sms_id is not None and (not isinstance(sms_id, str) or len(sms_id) > 80):
            raise HTTPException(422, "Invalid SMS receipt ID")
        sent_at = _sms_datetime(item["sentAt"]) if item.get("sentAt") else None
        updated_at = _sms_datetime(item.get("updatedAt"))
        if status == "sent" and (not (code or sms_id) or sent_at is None):
            raise HTTPException(422, "Confirmed SMS receipt required")
        normalized.append((listing_id, status, code, sms_id, sent_at, updated_at))
    tenant = agent.tenant_id
    picked = set(db.scalars(select(Picked.listing_key).where(
        Picked.tenant_id == tenant, Picked.listing_key.in_(identifiers)
    )).all()) if identifiers else set()
    current = {item.listing_key: item for item in db.scalars(
        select(SmsStatus).where(
            SmsStatus.tenant_id == tenant, SmsStatus.listing_key.in_(picked)
        )
    ).all()} if picked else {}
    changed = 0
    for listing_id, status, code, sms_id, sent_at, updated_at in normalized:
        if listing_id not in picked:
            continue  # An Unpick raced with the worker snapshot.
        old = current.get(listing_id)
        if old:
            prior = old.updated_at
            if prior.tzinfo is None:
                prior = prior.replace(tzinfo=timezone.utc)
            if (old.status == "sent" and status != "sent") or prior > updated_at:
                continue
            if old.status == "sent" and status == "sent" and prior == updated_at:
                continue
        if old is None:
            old = SmsStatus(tenant_id=tenant, listing_key=listing_id,
                            status=status, updated_at=updated_at)
            db.add(old)
        old.status = status
        old.updated_at = updated_at
        if status == "sent":
            old.sms_code = code
            old.sms_id = sms_id
            old.sent_at = sent_at
        changed += 1
    db.commit()
    return {"ok": True, "received": len(normalized), "updated": changed}


@router.get("/agents/{agent_id}/sync-status")
def agent_sync_status(
    agent_id: str, authorization: str | None = Header(None),
    db: Session = Depends(get_db),
):
    agent = authenticate_agent(db, agent_id, authorization)
    return jsonable_encoder({"ok": True, "cursor": agent.last_cursor,
                             "last_synced_at": agent.last_synced_at,
                             "last_inventory_at": agent.last_inventory_at,
                             "last_inventory_count": agent.last_inventory_count,
                             "active": agent.active})


@router.post("/agents/{agent_id}/listing-inventory")
async def ingest_listing_inventory(
    agent_id: str, request: Request, authorization: str | None = Header(None),
    db: Session = Depends(get_db),
):
    """Reconcile the complete current Windows listing projection, not its history."""
    agent = await run_in_threadpool(authenticate_agent, db, agent_id, authorization)
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_INVENTORY_BYTES:
            raise HTTPException(413, "Listing inventory too large")
        chunks.append(chunk)
    return await run_in_threadpool(reconcile_listing_inventory, db, agent, b"".join(chunks))


@router.post("/agents/{agent_id}/sync")
async def ingest_agent(
    agent_id: str, request: Request, authorization: str | None = Header(None),
    db: Session = Depends(get_db),
):
    agent = await run_in_threadpool(authenticate_agent, db, agent_id, authorization)
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BATCH_BYTES: raise HTTPException(413, "Sync batch too large")
        chunks.append(chunk)
    return await run_in_threadpool(sync_batch, db, agent, b"".join(chunks))

# Mounted after standard Etsy Spy routes; transport remains opt-in.
from .image_agent import image_router
router.include_router(image_router)
router.include_router(listing_image_router)

@router.get("/muse-monitor")
def read_muse_monitor(
    response: Response, principal: CurrentPrincipal = Depends(READ),
    db: Session = Depends(get_db),
):
    """CAM session and Etsy Spy permission; no Muse bearer in the browser."""
    from app.modules.muse_bridge.monitor import monitor_report
    return monitor_report(response, principal, db)


@router.put("/muse-monitor/workers/{worker_id}")
def set_muse_worker_admission(
    worker_id: str, body: ManualWorkerChange, response: Response,
    principal: CurrentPrincipal = Depends(MANAGE), db: Session = Depends(get_db),
):
    """Operator can pause new grants; never activate credentials or revoke a lease."""
    from app.modules.muse_bridge import router as muse, monitor
    from app.modules.muse_bridge.worker_failover import MANUAL_WORKERS, change_manual_worker
    from app.modules.image_orchestrator.lite_api import lock_tenant
    _, tenant = muse._configured()
    if principal.active_tenant_id != tenant or worker_id not in MANUAL_WORKERS:
        raise HTTPException(404, "muse_worker_unknown")
    flow = "image" if worker_id.startswith("muse-image-") else "video"
    # Serialize with the same transaction lock as the corresponding claim path.
    if flow == "image":
        lock_tenant(db, tenant)
    else:
        muse._serialize_video_command_claim(db, tenant)
    registration = monitor.worker_registration_summary(tenant)
    if registration[flow].get(worker_id) != "REGISTERED":
        raise HTTPException(409, "muse_worker_not_activated")
    response.headers["Cache-Control"] = "private, no-store"
    return change_manual_worker(tenant, worker_id, body)


@router.post("/video-ugc/{listing_id}/regenerate", status_code=202)
async def regenerate_muse_ugc_video(
    listing_id: str, expected: dict[str, str],
    garment: str = Query(""),
    principal: CurrentPrincipal = Depends(MANAGE), db: Session = Depends(get_db),
):
    """Delete selected verified outputs and queue new Muse work (manage only)."""
    from app.modules.muse_bridge.regeneration import regenerate
    tenant = principal.active_tenant_id
    if not db.get(Picked, (tenant, listing_id)):
        raise HTTPException(404, "Picked listing not found")
    return await regenerate(db, tenant, listing_id, expected, **({"garment_code": garment} if garment else {}))


@router.get("/video-ugc/{listing_id}/{aspect}")
async def read_muse_ugc_video(
    listing_id: str, aspect: str, request: Request,
    garment: str = Query(""),
    principal: CurrentPrincipal = Depends(READ), db: Session = Depends(get_db),
):
    """Private CAM-authenticated playback; never expose Muse/Drive credentials.

    Only CAM-verified MP4s under the right listing/design Drive folder can play.
    Range requests are passed to Google Drive for normal browser seeking.
    """
    from app.modules.etsy_spy.imagegen_drive import provider_and_folder
    from app.modules.etsy_spy.listing_drive_folders import (
        ROOT_FOLDER_ID, verify_listing_file_provenance,
    )
    if not re.fullmatch(r"[0-9]{5,20}", listing_id) or aspect not in ("vertical", "horizontal"):
        raise HTTPException(404, "Video not found")
    tenant = principal.active_tenant_id
    if not db.get(Picked, (tenant, listing_id)):
        raise HTTPException(404, "Listing no longer Picked")
    from .garment_bundles import garment_bundle_receipt, job_active_garment, normalize_garment_code
    job = db.get(CamMuseJob, (tenant, listing_id))
    if garment:
        sku = normalize_garment_code(garment)
        receipt = garment_bundle_receipt(job, sku)
    else:
        sku = ""
        receipt = job.output_receipts if job and isinstance(job.output_receipts, dict) else {}
    uploads = receipt.get("drive_uploads") or {}
    ratio = "9:16" if aspect == "vertical" else "16:9"
    video = uploads.get(ratio) if isinstance(uploads, dict) else None
    artwork_sha = str((receipt.get("artworkSha256") if garment else None) or (job.artwork_sha256 if job else "") or "")
    if (not isinstance(video, dict) or video.get("storageVerified") is not True
            or video.get("storage_provider") != "google_drive_managed"
            or not job or not artwork_sha):
        raise HTTPException(404, "CAM-verified MP4 unavailable")
    if not sku:
        sku = str(video.get("garmentCode") or job_active_garment(job) or "C1717").strip().upper()
    remote_id = str(video.get("drive_file_id") or "")
    folder_id = str(video.get("drive_folder_id") or "")
    sha = str(video.get("sha256") or "")
    from app.modules.muse_bridge.video_asset_identity import video_asset_id
    try:
        expected_asset_id = video_asset_id(
            listing_id, artwork_sha, aspect, video.get("storageRevision"),
            **({"garment_code": sku} if sku != "C1717" else {}),
        )
    except ValueError as exc:
        raise HTTPException(404, "Video metadata invalid") from exc
    if (not re.fullmatch(r"[A-Za-z0-9_-]{10,128}", remote_id)
            or not re.fullmatch(r"[A-Za-z0-9_-]{10,128}", folder_id)
            or not re.fullmatch(r"[a-f0-9]{64}", sha)):
        raise HTTPException(404, "Video metadata invalid")
    requested_range = request.headers.get("range", "")
    if requested_range and not re.fullmatch(r"bytes=\d*-\d*", requested_range):
        raise HTTPException(416, "Invalid media range")
    # Authorize every request using Picked, tenant and verified job receipts
    # before touching any shared cache or issuing a short-lived Worker ticket.
    # An R2 hit skips the expensive Google Drive metadata proof; the cache was
    # staged only AFTER the authoritative Drive receipt had been verified.
    from app.modules.muse_bridge.ugc_media_cache import (
        config_for_tenant, available, object_key, signed_url,
        worker_ready, proxy_video,
    )
    config = config_for_tenant(tenant)
    db.rollback()  # Never hold a SELECT transaction across external I/O.
    is_cached = bool(config and await available(config, tenant=tenant, sha=sha, kind="playback"))
    if config:
        ETSY_PERFORMANCE.cache(is_cached, label="ugc_r2_playback")
    if is_cached:
        if await worker_ready(config, tenant=tenant, kind="playback"):
            url = signed_url(config, object_key(tenant, sha, "playback"))
            if url:
                return RedirectResponse(url, status_code=302, headers={
                    "Cache-Control": "private, no-store",
                    "Vary": "Cookie, Authorization",
                    "Referrer-Policy": "no-referrer",
                    "X-CAM-UGC-Delivery": "r2-edge",
                })
        proxied = await proxy_video(config, tenant=tenant, sha=sha,
                                    requested_range=requested_range)
        if proxied is not None:
            status, headers, stream = proxied
            return StreamingResponse(stream, status_code=status,
                                     media_type="video/mp4", headers=headers)
    provider, root = provider_and_folder()
    if root != ROOT_FOLDER_ID:
        raise HTTPException(503, "Video storage misconfigured")
    await verify_listing_file_provenance(
        provider=provider, remote_file_id=remote_id,
        folder_id=folder_id, tenant_id=tenant,
        asset_id=expected_asset_id, sha256=sha,
    )
    token = await provider.get_access_token()
    client = httpx.AsyncClient(
        headers={"Authorization": f"Bearer {token}"},
        timeout=httpx.Timeout(90, connect=10, read=90),
    )
    try:
        upstream = await client.send(client.build_request(
            "GET", f"https://www.googleapis.com/drive/v3/files/{remote_id}",
            params={"alt": "media", "supportsAllDrives": "true"},
            headers={"Range": requested_range} if requested_range else {},
        ), stream=True)
        if upstream.status_code not in (200, 206):
            await upstream.aclose()
            await client.aclose()
            raise HTTPException(503, "Private Drive MP4 playback unavailable")
    except (httpx.RequestError, httpx.TimeoutException) as exc:
        await client.aclose()
        raise HTTPException(503, "Private Drive stream unavailable") from exc

    async def stream():
        try:
            async for chunk in upstream.aiter_bytes():
                yield chunk
        finally:
            await upstream.aclose()
            await client.aclose()

    headers = {
        "Cache-Control": "private, no-cache, must-revalidate",
        "Vary": "Cookie, Authorization",
        "X-CAM-UGC-Delivery": "drive",
        "X-Accel-Buffering": "no",
        "X-Content-Type-Options": "nosniff",
        "Accept-Ranges": "bytes",
        "Content-Disposition": f'inline; filename="ugc-{aspect}.mp4"',
    }
    for key in ("content-range", "content-length"):
        if upstream.headers.get(key):
            headers[key.title()] = upstream.headers[key]
    return StreamingResponse(stream(), status_code=upstream.status_code,
                             media_type="video/mp4", headers=headers)

@router.get("/video-ugc/{listing_id}/{aspect}/poster/{size}")
async def read_muse_ugc_poster(
    listing_id: str, aspect: str, size: int, request: Request,
    garment: str = Query(""),
    principal: CurrentPrincipal = Depends(READ), db: Session = Depends(get_db),
):
    """Private cached WebP from a Drive-verified MP4; never expose originals.

    Every request checks the live Picked/tenant ACL before an edge ticket.
    No poster is generated by GET (which would renew the fixed 30-day TTL).
    """
    if (not re.fullmatch(r"[0-9]{5,20}", listing_id) or
            aspect not in ("vertical", "horizontal") or size not in (320, 640)):
        raise HTTPException(404, "Video poster unavailable")
    tenant = principal.active_tenant_id
    if not db.get(Picked, (tenant, listing_id)):
        raise HTTPException(404, "Video poster unavailable")
    from .garment_bundles import garment_bundle_receipt, job_active_garment, normalize_garment_code
    job = db.get(CamMuseJob, (tenant, listing_id))
    if garment:
        sku = normalize_garment_code(garment)
        receipt = garment_bundle_receipt(job, sku)
    else:
        sku = ""
        receipt = (job.output_receipts or {}) if job else {}
    uploads = receipt.get("drive_uploads") if isinstance(receipt, dict) else {}
    ratio = "9:16" if aspect == "vertical" else "16:9"
    video = uploads.get(ratio) if isinstance(uploads, dict) else None
    resolved_art_sha = str((receipt.get("artworkSha256") if garment else None) or (job.artwork_sha256 if job else "") or "")
    if (not isinstance(video, dict) or video.get("storageVerified") is not True
            or video.get("storage_provider") != "google_drive_managed"
            or not job or not resolved_art_sha):
        raise HTTPException(404, "Video poster unavailable")
    if not sku:
        sku = str(video.get("garmentCode") or job_active_garment(job) or "C1717").strip().upper()
    sha = str(video.get("sha256") or "")
    remote_id = str(video.get("drive_file_id") or "")
    folder_id = str(video.get("drive_folder_id") or "")
    if (not re.fullmatch(r"[a-f0-9]{64}", sha) or
            not re.fullmatch(r"[A-Za-z0-9_-]{10,128}", remote_id) or
            not re.fullmatch(r"[A-Za-z0-9_-]{10,128}", folder_id)):
        raise HTTPException(404, "Video poster unavailable")

    from app.modules.muse_bridge.ugc_media_cache import (
        config_for_tenant, available, object_key, signed_url,
        worker_ready, read_poster,
    )
    config = config_for_tenant(tenant)
    artwork_sha = resolved_art_sha
    db.rollback()
    kind = f"poster{size}"
    poster_cached = bool(config and await available(config, tenant=tenant, sha=sha, kind=kind))
    if config:
        ETSY_PERFORMANCE.cache(poster_cached, label="ugc_r2_poster")
    if poster_cached and await worker_ready(config, tenant=tenant, kind=kind):
        url = signed_url(config, object_key(tenant, sha, kind))
        if url:
            return RedirectResponse(url, status_code=302, headers={
                "Cache-Control": "private, no-store",
                "Vary": "Cookie, Authorization",
                "Referrer-Policy": "no-referrer",
                "X-CAM-UGC-Delivery": "r2-edge",
            })
    etag = '"' + hashlib.sha256(f"{sha}:poster-{size}".encode()).hexdigest() + '"'
    headers = {
        "Cache-Control": "private, no-cache, must-revalidate",
        "Vary": "Cookie, Authorization",
        "ETag": etag,
        "X-Content-Type-Options": "nosniff",
        "X-CAM-UGC-Delivery": "r2-proxy",
    }
    if poster_cached and request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    payload = await read_poster(config, tenant=tenant, sha=sha, size=size) if poster_cached else None
    if payload is None:
        from app.modules.muse_bridge.ugc_drive_poster import read_drive_poster
        payload = await read_drive_poster(
            tenant=tenant, listing_id=listing_id, artwork_sha=artwork_sha,
            sha=sha, aspect=aspect, remote_id=remote_id, folder_id=folder_id, size=size,
            **({"storage_revision": video["storageRevision"]} if "storageRevision" in video else {}),
            **({"garment_code": sku} if sku != "C1717" else {}),
        )
        if payload is None:
            raise HTTPException(404, "Video poster unavailable")
        headers["X-CAM-UGC-Delivery"] = "drive-poster"
        headers["ETag"] = '"' + hashlib.sha256(payload).hexdigest() + '"'
        if request.headers.get("if-none-match") == headers["ETag"]:
            return Response(status_code=304, headers=headers)
    return Response(payload, media_type="image/webp", headers=headers)