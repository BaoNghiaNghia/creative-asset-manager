"""Tenant-scoped, persistent, low-cost Later matching across Etsy Spy syncs.

Manual Later selects a source design-topic seed. The related queue is an indexed
projection, never a rewrite of Windows Scout records. Dismissals survive sync.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable
from functools import lru_cache

from sqlalchemy import select
from sqlalchemy.orm import Session

from .later_matching import (
    HIGH_SIGNAL_THEMES,
    PreparedTitle,
    analyze_title,
    match_prepared,
    prepare_title,
    priority_occasion_title,
)
from .model import EtsySpyLaterMatch as LaterMatch
from .model import EtsySpyLaterSeed as LaterSeed
from .model import EtsySpyListing as Listing, utcnow

LATER_SEED_LIMIT = 10_000
MAX_AUTO_MATCH_SCORE = 94


def seed_analysis(title: str) -> dict:
    value = analyze_title(title)
    return {"version": 1, "themes": sorted(value.themes),
            "terms": sorted(value.terms)[:80]}


@lru_cache(maxsize=32)
def _compile_seed_index(
    seed_items: tuple[tuple[str, str], ...],
    prepare_fn: Callable[[str], PreparedTitle],
) -> tuple[
    frozenset[str],
    tuple[PreparedTitle, ...],
    dict[tuple[frozenset[str], str], tuple[int, ...]],
    dict[tuple[frozenset[str], str], tuple[int, ...]],
]:
    seed_ids = frozenset(listing_key for listing_key, _ in seed_items)
    prepared = tuple(prepare_fn(title) for _, title in seed_items)
    raw_themes: dict[tuple[frozenset[str], str], list[int]] = defaultdict(list)
    raw_terms: dict[tuple[frozenset[str], str], list[int]] = defaultdict(list)
    for index, value in enumerate(prepared):
        for theme in value.topic.themes & HIGH_SIGNAL_THEMES:
            raw_themes[value.occasions, theme].append(index)
        for term in value.topic.terms:
            raw_terms[value.occasions, term].append(index)
    by_high_theme = {key: tuple(indices) for key, indices in raw_themes.items()}
    by_term = {key: tuple(indices) for key, indices in raw_terms.items()}
    return seed_ids, prepared, by_high_theme, by_term


def _candidate_seed_indices(
    candidates: list[PreparedTitle],
    by_high_theme: dict[tuple[frozenset[str], str], tuple[int, ...]],
    by_term: dict[tuple[frozenset[str], str], tuple[int, ...]],
) -> set[int]:
    """Exact inverted-index filter: >=1 high-signal theme OR >=2 shared terms."""
    possible: set[int] = set()
    for candidate in candidates:
        occ = candidate.occasions
        for theme in candidate.topic.themes & HIGH_SIGNAL_THEMES:
            hits = by_high_theme.get((occ, theme))
            if hits:
                possible.update(hits)
        seen_once: set[int] = set()
        for term in candidate.topic.terms:
            hits = by_term.get((occ, term))
            if hits:
                for idx in hits:
                    if idx in seen_once:
                        possible.add(idx)
                    else:
                        seen_once.add(idx)
    return possible


def remove_later_seeds(
    db: Session, tenant: str, listing_keys: Iterable[str],
) -> int:
    """Delete manual Later seeds and recompute only their dependent matches."""
    keys = set(listing_keys)
    if not keys:
        return 0
    seeds = list(db.scalars(select(LaterSeed).where(
        LaterSeed.tenant_id == tenant, LaterSeed.listing_key.in_(keys))).all())
    if not seeds:
        return 0
    removed_ids = {seed.listing_key for seed in seeds}
    dependent_ids = set(
        db.scalars(
            select(LaterMatch.listing_key).where(
                LaterMatch.tenant_id == tenant,
                LaterMatch.seed_listing_key.in_(removed_ids),
            )
        ).all()
    )
    for seed in seeds:
        db.delete(seed)
    db.flush()
    refresh_later_matches(db, tenant, listing_keys=removed_ids | dependent_ids)
    return len(seeds)


def release_seed_for_pick(db: Session, tenant: str, listing_keys: Iterable[str]) -> int:
    """Picking supersedes Later: drop manual seeds so they stop grouping.

    The caller must already hold the tenant Later edit serialization when
    required. Related automatic matches are recomputed once.
    """
    return remove_later_seeds(db, tenant, listing_keys)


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


def _apply_match_mutations(
    db: Session,
    tenant: str,
    to_insert: list[tuple[str, str, int, str]],
    to_update: dict[str, tuple[str, int, str]],
    to_delete: list[str],
) -> int:
    now = utcnow()
    if to_delete:
        for obj in db.scalars(
            select(LaterMatch).where(
                LaterMatch.tenant_id == tenant,
                LaterMatch.listing_key.in_(to_delete),
            )
        ):
            db.delete(obj)
    if to_update:
        for obj in db.scalars(
            select(LaterMatch).where(
                LaterMatch.tenant_id == tenant,
                LaterMatch.listing_key.in_(to_update),
            )
        ):
            best_seed, best_score, best_reason = to_update[obj.listing_key]
            obj.seed_listing_key = best_seed
            obj.score = best_score
            obj.reason = best_reason
            obj.state = "matched"
            obj.updated_at = now
    for listing_key, best_seed, best_score, best_reason in to_insert:
        db.add(LaterMatch(
            tenant_id=tenant,
            listing_key=listing_key,
            seed_listing_key=best_seed,
            score=best_score,
            reason=best_reason,
            state="matched",
            updated_at=now,
        ))
    return len(to_delete) + len(to_update) + len(to_insert)


def refresh_later_matches(
    db: Session,
    tenant: str,
    listing_keys: Iterable[str] | None = None,
    *,
    added_seed_keys: Iterable[str] | None = None,
) -> dict[str, int]:
    """Recompute only changed IDs during sync; incremental delta on seed adds."""
    keys = set(listing_keys) if listing_keys is not None else None
    if keys is not None and not keys:
        return {"matched": 0, "checked": 0}
    added_keys = set(added_seed_keys) if (added_seed_keys is not None and keys is None) else None
    if added_keys is not None and not added_keys:
        return {"matched": 0, "checked": 0}

    seed_items = tuple(
        (str(listing_key), str(title or ""))
        for listing_key, title in db.execute(
            select(LaterSeed.listing_key, LaterSeed.title)
            .where(LaterSeed.tenant_id == tenant)
            .order_by(LaterSeed.listing_key)
        )
    )
    if not seed_items and keys is not None:
        stale = list(
            db.scalars(
                select(LaterMatch.listing_key).where(
                    LaterMatch.tenant_id == tenant,
                    LaterMatch.listing_key.in_(keys),
                    LaterMatch.state == "matched",
                )
            )
        )
        if not stale:
            return {"matched": 0, "checked": 0}
        changed = _apply_match_mutations(db, tenant, [], {}, stale)
        return {"matched": changed, "checked": len(keys)}

    title_query = select(Listing.listing_key, Listing.title).where(
        Listing.tenant_id == tenant, Listing.is_current.is_(True),
    )
    match_query = select(
        LaterMatch.listing_key,
        LaterMatch.seed_listing_key,
        LaterMatch.score,
        LaterMatch.reason,
        LaterMatch.state,
    ).where(LaterMatch.tenant_id == tenant)
    if keys is not None:
        title_query = title_query.where(Listing.listing_key.in_(keys))
        match_query = match_query.where(LaterMatch.listing_key.in_(keys))

    titles: dict[str, set[str]] = defaultdict(set)
    for listing_key, title in db.execute(title_query):
        if isinstance(title, str) and title:
            titles[listing_key].add(title)
    prior: dict[str, tuple[str | None, int, str | None, str]] = {
        row[0]: (row[1], row[2], row[3], row[4])
        for row in db.execute(match_query)
    }

    to_insert: list[tuple[str, str, int, str]] = []
    to_update: dict[str, tuple[str, int, str]] = {}
    to_delete: list[str] = []

    if added_keys is not None:
        all_seed_ids = frozenset(k for k, _ in seed_items)
        added_items = tuple(item for item in seed_items if item[0] in added_keys)
        if added_items:
            _, added_prepared, added_themes, added_terms = _compile_seed_index(
                added_items, prepare_title
            )
            for listing_key, listing_titles in titles.items():
                old = prior.get(listing_key)
                if listing_key in all_seed_ids:
                    if old is None:
                        to_insert.append((listing_key, listing_key, 100, "Được chọn Later"))
                    elif (
                        old[3] != "matched"
                        or old[1] != 100
                        or old[0] != listing_key
                        or old[2] != "Được chọn Later"
                    ):
                        to_update[listing_key] = (listing_key, 100, "Được chọn Later")
                    continue
                if old is not None and old[3] == "dismissed":
                    continue
                candidates = [prepare_title(t) for t in listing_titles]
                possible = _candidate_seed_indices(candidates, added_themes, added_terms)
                if not possible:
                    continue
                if any(priority_occasion_title(t) for t in listing_titles):
                    continue
                best_score = 0
                best_seed: str | None = None
                best_reason: str | None = None
                for index in sorted(possible):
                    seed_key = added_items[index][0]
                    seed_prep = added_prepared[index]
                    for candidate in candidates:
                        match = match_prepared(seed_prep, candidate)
                        if match is not None and match.score > best_score:
                            best_score = match.score
                            best_seed = seed_key
                            best_reason = match.reason
                    if best_score >= MAX_AUTO_MATCH_SCORE:
                        break
                if best_seed is None:
                    continue
                assert best_reason is not None
                if old is None:
                    to_insert.append((listing_key, best_seed, best_score, best_reason))
                elif old[3] != "matched":
                    to_update[listing_key] = (best_seed, best_score, best_reason)
                elif best_score > old[1] or (
                    best_score == old[1] and (old[0] is None or best_seed < old[0])
                ):
                    to_update[listing_key] = (best_seed, best_score, best_reason)
        changed = _apply_match_mutations(db, tenant, to_insert, to_update, to_delete)
        return {"matched": changed, "checked": len(titles)}

    seed_ids, prepared, by_high_theme, by_term = _compile_seed_index(
        seed_items, prepare_title
    )
    considered = (set(titles) | set(prior)) if keys is None else keys

    for listing_key in considered:
        old = prior.get(listing_key)
        # Explicit dismissals are user-owned and must never be undone by sync.
        if old is not None and old[3] == "dismissed" and listing_key not in seed_ids:
            continue
        best_score = 0
        best_seed = None
        best_reason = None
        if listing_key in seed_ids and listing_key in titles:
            best_score, best_seed, best_reason = 100, listing_key, "Được chọn Later"
        elif seed_items and listing_key in titles and not any(
            priority_occasion_title(title) for title in titles[listing_key]
        ):
            # Keep current Valentine / Super Bowl candidates reviewable.
            # Explicit Later seed and dismissal branches above remain authoritative.
            candidates = [prepare_title(title) for title in titles[listing_key]]
            possible = _candidate_seed_indices(candidates, by_high_theme, by_term)
            # Keep the original seed order and title order for ties.
            for index in sorted(possible):
                seed_key = seed_items[index][0]
                seed_prepared = prepared[index]
                for candidate in candidates:
                    match = match_prepared(seed_prepared, candidate)
                    if match is not None and match.score > best_score:
                        best_score = match.score
                        best_seed = seed_key
                        best_reason = match.reason
                if best_score >= MAX_AUTO_MATCH_SCORE:
                    break
        if best_seed is None:
            if old is not None and old[3] == "matched":
                to_delete.append(listing_key)
            continue
        assert best_reason is not None
        if old is None:
            to_insert.append((listing_key, best_seed, best_score, best_reason))
        elif (
            old[3] != "matched"
            or old[1] != best_score
            or old[0] != best_seed
            or old[2] != best_reason
        ):
            to_update[listing_key] = (best_seed, best_score, best_reason)

    changed = _apply_match_mutations(db, tenant, to_insert, to_update, to_delete)
    return {"matched": changed, "checked": len(considered)}
