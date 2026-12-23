"""Tenant-scoped, persistent, low-cost Later matching across Etsy Spy syncs.

Manual Later selects a source design-topic seed. The related queue is an indexed
projection, never a rewrite of Windows Scout records. Dismissals survive sync.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from .later_matching import (
    analyze_title, match_prepared, prepare_title, priority_occasion_title,
)
from .model import EtsySpyLaterMatch as LaterMatch
from .model import EtsySpyLaterSeed as LaterSeed
from .model import EtsySpyListing as Listing, utcnow


def seed_analysis(title: str) -> dict:
    value = analyze_title(title)
    return {"version": 1, "themes": sorted(value.themes),
            "terms": sorted(value.terms)[:80]}


def release_seed_for_pick(db: Session, tenant: str, listing_keys: Iterable[str]) -> int:
    """Picking supersedes Later: drop manual seeds so they stop grouping.

    The caller must already hold the tenant Later edit serialization when
    required. Related automatic matches are recomputed once.
    """
    keys = set(listing_keys)
    if not keys:
        return 0
    seeds = list(db.scalars(select(LaterSeed).where(
        LaterSeed.tenant_id == tenant, LaterSeed.listing_key.in_(keys))).all())
    for seed in seeds:
        db.delete(seed)
    if seeds:
        db.flush()
        refresh_later_matches(db, tenant)
    return len(seeds)


def suppress_removed_seed(db: Session, tenant: str, listing_key: str) -> None:
    """After a user removes a seed, keep that listing out of automatic Later.

    Without this, the former seed may silently stay in Later as a related
    match of another seed, contradicting the explicit removal.
    """
    match = db.get(LaterMatch, (tenant, listing_key))
    if match is None:
        db.add(LaterMatch(tenant_id=tenant, listing_key=listing_key,
                          seed_listing_key=None, score=0, reason="Đã bỏ khỏi Later",
                          state="dismissed", updated_at=utcnow()))
    else:
        match.state = "dismissed"
        match.seed_listing_key = None
        match.score = 0
        match.reason = "Đã bỏ khỏi Later"
        match.updated_at = utcnow()


def refresh_later_matches(
    db: Session, tenant: str, listing_keys: Iterable[str] | None = None,
) -> dict[str, int]:
    """Recompute only changed IDs during sync; all active IDs on seed edits.

    A listing with multiple sessions/keywords or Search+Shop is matched once
    by Listing ID, choosing the best corresponding title and seed.
    """
    keys = set(listing_keys) if listing_keys is not None else None
    if keys is not None and not keys:
        return {"matched": 0, "checked": 0}
    seeds = list(db.scalars(select(LaterSeed).where(
        LaterSeed.tenant_id == tenant).order_by(LaterSeed.listing_key)).all())
    # Without seeds, incoming scout batches cannot create new Later rows.
    if not seeds and keys is not None:
        return {"matched": 0, "checked": 0}

    title_query = select(Listing.listing_key, Listing.title).where(
        Listing.tenant_id == tenant, Listing.is_current.is_(True),
    )
    match_query = select(LaterMatch).where(LaterMatch.tenant_id == tenant)
    if keys is not None:
        title_query = title_query.where(Listing.listing_key.in_(keys))
        match_query = match_query.where(LaterMatch.listing_key.in_(keys))
    titles: dict[str, set[str]] = defaultdict(set)
    for listing_key, title in db.execute(title_query):
        if isinstance(title, str) and title:
            titles[listing_key].add(title)
    prior = {item.listing_key: item for item in db.scalars(match_query)}
    seed_by_id = {item.listing_key: item for item in seeds}
    # Local to this tenant and refresh. Every possible match shares an
    # occasion scope and at least one term OR theme (e.g. critical thinking
    # and overthinking can share a theme without any literal term).
    prepared = [prepare_title(seed.title) for seed in seeds]
    by_token: dict[tuple[frozenset[str], str], set[int]] = defaultdict(set)
    for index, value in enumerate(prepared):
        for token in value.topic.terms | value.topic.themes:
            by_token[value.occasions, token].add(index)
    considered = (set(titles) | set(prior)) if keys is None else keys
    changed = 0
    for listing_key in considered:
        old = prior.get(listing_key)
        # Explicit dismissals are user-owned and must never be undone by sync.
        if old is not None and old.state == "dismissed" and listing_key not in seed_by_id:
            continue
        best_score = 0
        best_seed = None
        best_reason = None
        if listing_key in seed_by_id and listing_key in titles:
            best_score, best_seed, best_reason = 100, listing_key, "Được chọn Later"
        elif seeds and listing_key in titles and not any(
            priority_occasion_title(title) for title in titles[listing_key]
        ):
            # Keep current Valentine / Super Bowl candidates reviewable.
            # Explicit Later seed and dismissal branches above remain authoritative.
            candidates = [prepare_title(title) for title in titles[listing_key]]
            possible: set[int] = set()
            for candidate in candidates:
                for token in candidate.topic.terms | candidate.topic.themes:
                    possible.update(by_token.get((candidate.occasions, token), ()))
            # Keep the original seed order and title order for ties.
            for index in sorted(possible):
                seed = seeds[index]
                for candidate in candidates:
                    match = match_prepared(prepared[index], candidate)
                    if match is not None and match.score > best_score:
                        best_score = match.score
                        best_seed = seed.listing_key
                        best_reason = match.reason
        if best_seed is None:
            if old is not None and old.state == "matched":
                db.delete(old)
                changed += 1
            continue
        if old is None:
            db.add(LaterMatch(
                tenant_id=tenant, listing_key=listing_key,
                seed_listing_key=best_seed, score=best_score,
                reason=best_reason, state="matched", updated_at=utcnow(),
            ))
            changed += 1
        elif (old.state != "matched" or old.score != best_score or
              old.seed_listing_key != best_seed or old.reason != best_reason):
            old.seed_listing_key = best_seed
            old.score = best_score
            old.reason = best_reason
            old.state = "matched"
            old.updated_at = utcnow()
            changed += 1
    return {"matched": changed, "checked": len(considered)}
