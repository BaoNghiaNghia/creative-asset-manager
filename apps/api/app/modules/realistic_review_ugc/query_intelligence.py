"""Tenant-wide Pinterest query intelligence: durable pool, learning and leases.

Search terms are exclusively about POD saying caps/trucker hats/dad hats.
Keyword feedback and safe discovered quotes expand into diverse niche/topic
queries rather than collapsing into a handful of static strings.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
from uuid import uuid4

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session

from .model import (
    RrugcKeywordVolumeModel, RrugcScoutFeedbackModel, RrugcScoutQueryModel,
)


# Expanded POD saying-cap discovery pool across distinct buyer & hobby niches.
DISCOVERY_SEEDS = (
    "funny embroidered trucker hat",
    "retro saying baseball cap",
    "vintage embroidered slogan hat",
    "western humor trucker hat",
    "minimal text embroidery cap",
    "sarcastic quote trucker hat",
    "food pun embroidered hat",
    "outdoors camping saying cap",
    "everyday dad hat embroidery",
    "cowgirl slogan trucker hat",
    "funny animal quote baseball cap",
    "hand holding embroidered cap",
    "selfie wearing slogan trucker hat",
    "workshop custom embroidery hat",
    "retro typography embroidered cap",
    "southern saying trucker hat",
    "out of office embroidered cap",
    "work humor saying trucker hat",
    "overstimulated funny embroidered dad hat",
    "introvert quote embroidered baseball cap",
    "anti social club humor trucker hat",
    "book lover saying embroidered dad hat",
    "reading humor embroidered baseball cap",
    "iced coffee funny embroidered cap",
    "caffeine humor saying trucker hat",
    "dirty martini embroidered baseball cap",
    "bartender humor saying trucker hat",
    "wine lover funny embroidered dad hat",
    "beer humor embroidered trucker hat",
    "sober humor saying baseball cap",
    "golf humor embroidered baseball cap",
    "bad golf funny trucker hat",
    "pickleball funny saying baseball cap",
    "fishing pun embroidered trucker hat",
    "lake life funny saying baseball cap",
    "boat humor embroidered trucker hat",
    "bbq grill dad embroidered baseball cap",
    "kitchen chef humor embroidered cap",
    "bagel pun embroidered dad hat",
    "pickle lover funny embroidered cap",
    "tired mom funny embroidered dad hat",
    "chaotic mom humor baseball cap",
    "girl dad embroidered baseball cap",
    "boy mom saying embroidered cap",
    "dog mom funny embroidered dad hat",
    "cat lover humor embroidered baseball cap",
    "running humor embroidered dad hat",
    "gym humor saying baseball cap",
    "gardening plant pun embroidered dad hat",
    "cowboy sarcasm embroidered trucker hat",
    "rodeo humor saying trucker hat",
    "country humor embroidered baseball cap",
    "short faith saying embroidered dad hat",
    "mental health humor embroidered cap",
    "adhd humor embroidered trucker hat",
    "unhinged funny saying trucker hat",
    "deadpan humor embroidered dad hat",
    "two word saying embroidered cap",
    "three word slogan embroidered dad hat",
    "distressed embroidered quote dad hat",
    "washed twill saying baseball cap",
    "two tone embroidered saying trucker hat",
    "foam front funny saying trucker hat",
    "sunday mood embroidered dad hat",
    "nap lover funny embroidered cap",
    "chronically tired humor baseball cap",
    "sarcastic office quote dad hat",
    "weekend mood saying embroidered cap",
)

STYLE_SEEDS = (
    "funny saying trucker hat",
    "humor embroidered baseball cap",
    "vintage lettering trucker cap",
    "short funny quote embroidered hat",
    "retro embroidered cap aesthetic",
    "sarcastic saying baseball cap",
    "western style embroidered trucker hat",
    "minimal stitched phrase cap",
    "clean front stitched quote dad hat",
    "lowercase embroidered saying dad cap",
    "serif embroidered quote baseball cap",
    "script embroidered saying trucker hat",
    "witty one liner embroidered baseball cap",
    "ironic slogan embroidered trucker hat",
    "dry humor stitched dad hat",
    "unbothered mood embroidered baseball cap",
    "coastal humor embroidered trucker hat",
    "beach vacation saying embroidered cap",
    "mountain outdoor humor baseball cap",
    "campfire weekend saying trucker hat",
    "brunch club funny embroidered dad hat",
    "taco margarita humor trucker hat",
    "pasta lover funny embroidered cap",
    "baker sourdough humor embroidered dad hat",
    "nurse shift humor embroidered cap",
    "teacher weekend saying embroidered dad hat",
    "blue collar humor trucker hat",
    "garage mechanic joke trucker hat",
    "truck driver humor embroidered cap",
    "hunting cabin humor trucker hat",
    "horse girl humor embroidered cap",
    "ranch life saying trucker hat",
    "bookworm introvert embroidered dad hat",
    "true crime humor embroidered cap",
    "podcast listener funny dad hat",
    "pilates matcha humor embroidered cap",
    "hot walk club embroidered dad hat",
    "dog dad funny embroidered baseball cap",
    "grandpa humor embroidered baseball cap",
    "grandma funny saying embroidered cap",
    "wifey hubby humor embroidered cap",
    "older millennial humor embroidered dad hat",
    "90s nostalgia funny embroidered cap",
    "petty sarcasm embroidered trucker hat",
)

PRODUCT_SUFFIXES = (
    "trucker hat",
    "embroidered cap",
    "baseball cap embroidery",
    "embroidered dad hat",
)
LANE_WEIGHTS = {"suggested": 35, "style": 25, "product": 25, "explore": 15}
MIN_REUSE = timedelta(minutes=90)
LEASE_TIME = timedelta(minutes=45)
MAX_QUERY_LENGTH = 240

_TOPIC_STOP_WORDS = frozenset({
    "what", "when", "where", "which", "while", "with", "without", "would", "could",
    "should", "have", "having", "been", "being", "from", "into", "onto", "upon",
    "over", "under", "again", "every", "never", "always", "just", "only", "very",
    "more", "most", "less", "some", "such", "than", "then", "them", "they", "their",
    "there", "these", "those", "this", "that", "your", "yours", "ours", "mine",
    "will", "shall", "cant", "dont", "doesnt", "didnt", "isnt", "arent", "wasnt",
    "werent", "wont", "here", "make", "made", "like", "know", "need", "want",
    "hat", "hats", "cap", "caps", "trucker", "baseball", "embroidered", "embroidery",
    "saying", "quote", "slogan",
})

_STYLE_NICHE_BUCKETS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("coffee", "espresso", "latte", "caffeine", "matcha"), "iced coffee caffeine humor embroidered cap"),
    (("golf", "bogey", "putt", "fairway", "caddy"), "golf humor saying embroidered baseball cap"),
    (("fish", "fishing", "angler", "bass", "trout", "bait"), "fishing pun embroidered trucker hat"),
    (("book", "read", "reading", "novel", "chapter", "library"), "book lover reading humor embroidered dad hat"),
    (("dog", "puppy", "canine", "bark", "retriever"), "dog lover funny saying embroidered dad hat"),
    (("cat", "kitty", "meow", "feline"), "cat humor saying embroidered baseball cap"),
    (("office", "work", "email", "meeting", "boss", "pto", "burnout", "disturb"), "out of office work humor embroidered cap"),
    (("martini", "wine", "beer", "whiskey", "tequila", "margarita", "drunk", "sober", "bartender", "brew"), "drinks cocktail humor embroidered trucker hat"),
    (("pickleball", "tennis", "paddle", "dink"), "pickleball humor saying embroidered baseball cap"),
    (("introvert", "antisocial", "social", "overstimulated", "anxious", "therapy", "tabs"), "introvert overstimulated humor embroidered dad hat"),
    (("cowboy", "western", "cowgirl", "rodeo", "ranch", "howdy"), "western vintage embroidered trucker hat"),
    (("bbq", "barbecue", "grill", "smoke", "brisket", "chef", "kitchen", "cook", "bagel", "pickle", "hotdog", "taco", "pizza"), "food cooking pun embroidered trucker hat"),
    (("faith", "jesus", "god", "blessed", "pray", "praise", "church", "grace", "lord"), "short faith saying embroidered baseball cap"),
    (("gym", "cardio", "run", "running", "miles", "workout", "pilates"), "gym running humor embroidered dad hat"),
    (("camp", "camping", "hiking", "trail", "outdoor", "mountain", "lake", "boat"), "outdoor adventure embroidered baseball cap"),
    (("dad", "father", "papa", "grandpa"), "dad humor saying embroidered baseball cap"),
    (("mom", "mama", "mother", "mommy"), "everyday mom humor embroidered dad hat"),
    (("retro", "vintage", "old", "1900s", "classic"), "retro lettering saying baseball cap"),
    (("funny", "joke", "pun", "sarcas", "trash", "broke", "chaos"), "funny humor quote embroidered trucker hat"),
)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: datetime | None) -> datetime | None:
    if dt and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def normalized(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip()).casefold()


def clean_phrase(text: str) -> str:
    phrase = re.sub(r"\s+", " ", str(text or "")).strip()[:120]
    phrase = re.sub(r"https?://\S+", "", phrase).strip()
    return phrase if len(phrase.split()) >= 2 else ""


def _topic_words(phrase: str, *, max_words: int = 3) -> list[str]:
    tokens = re.findall(r"[a-zA-Z]{3,}", str(phrase or "").lower())
    chosen: list[str] = []
    for token in tokens:
        if token in _TOPIC_STOP_WORDS or token in chosen:
            continue
        chosen.append(token)
        if len(chosen) >= max_words:
            break
    return chosen


def cap_query(phrase: str, variant: int = 0) -> str:
    phrase = clean_phrase(phrase)
    if not phrase:
        return "funny embroidered trucker hat"
    if re.search(r"\b(?:hat|cap|trucker)\b", phrase, re.I):
        return phrase[:MAX_QUERY_LENGTH]
    return f"{phrase} {PRODUCT_SUFFIXES[variant % len(PRODUCT_SUFFIXES)]}"[:MAX_QUERY_LENGTH]


def concise_anchor_query(phrase: str, variant: int = 0) -> str | None:
    """Condense >6-word quotes into a 4-7 word Pinterest topic-hat query."""
    cleaned = clean_phrase(phrase)
    if len(cleaned.split()) <= 6:
        return None
    topics = _topic_words(cleaned, max_words=4)
    if len(topics) < 2:
        return None
    suffix = PRODUCT_SUFFIXES[variant % len(PRODUCT_SUFFIXES)]
    return f"{' '.join(topics)} {suffix}"[:MAX_QUERY_LENGTH]


def style_query(phrase: str) -> str:
    """Expand a phrase into a specific niche style query without collapsing to 6 buckets."""
    low = normalized(phrase)
    words = set(re.findall(r"[a-z0-9]+", low))
    for triggers, template in _STYLE_NICHE_BUCKETS:
        if any(
            (trigger in words) if len(trigger) <= 4 else (trigger in low)
            for trigger in triggers
        ):
            return template
    topics = _topic_words(low, max_words=2)
    if topics:
        return f"{' '.join(topics)} saying embroidered trucker hat"[:MAX_QUERY_LENGTH]
    return "minimal typography saying trucker hat"


def add_query(
    session: Session, tenant_id: str, query: str, lane: str,
    *, source_keyword: str | None = None,
) -> None:
    query = re.sub(r"\s+", " ", query).strip()[:MAX_QUERY_LENGTH]
    key = normalized(query)
    if not key or lane not in LANE_WEIGHTS or len(query.split()) < 2:
        return
    exists = session.scalar(select(RrugcScoutQueryModel.id).where(
        RrugcScoutQueryModel.tenant_id == tenant_id,
        RrugcScoutQueryModel.query_normalized == key,
    ))
    if exists is not None:
        return
    session.add(RrugcScoutQueryModel(
        tenant_id=tenant_id, query=query, query_normalized=key,
        lane=lane, source_keyword=source_keyword,
    ))


def seed_pool(session: Session, tenant_id: str) -> None:
    """Incremental seeding from human feedback, safe high-volume quotes, and niche seeds."""
    from sqlalchemy.exc import IntegrityError

    blocked = {normalized(target) for target in session.scalars(
        select(RrugcScoutFeedbackModel.target_key).where(
            RrugcScoutFeedbackModel.tenant_id == tenant_id,
            RrugcScoutFeedbackModel.target_type == "keyword",
            RrugcScoutFeedbackModel.status == "blocked",
        )
    ).all()}
    suggested = session.execute(select(
        RrugcScoutFeedbackModel.keyword,
    ).where(
        RrugcScoutFeedbackModel.tenant_id == tenant_id,
        RrugcScoutFeedbackModel.target_type == "keyword",
        RrugcScoutFeedbackModel.status == "suggested",
    ).order_by(RrugcScoutFeedbackModel.updated_at.desc()).limit(200)).scalars().all()
    good = session.scalars(select(RrugcKeywordVolumeModel).where(
        RrugcKeywordVolumeModel.tenant_id == tenant_id,
        or_(RrugcKeywordVolumeModel.favorite.is_(True),
            RrugcKeywordVolumeModel.picked.is_(True)),
    ).order_by(RrugcKeywordVolumeModel.updated_at.desc()).limit(120)).all()
    # Automatically expand into safe high-volume discovered quote topics
    # without cloning danger/warning/unverified trademarks.
    discovered_safe = session.scalars(select(RrugcKeywordVolumeModel).where(
        RrugcKeywordVolumeModel.tenant_id == tenant_id,
        RrugcKeywordVolumeModel.trademark_status == "safe",
        RrugcKeywordVolumeModel.search_volume >= 50,
    ).order_by(
        RrugcKeywordVolumeModel.search_volume.desc(),
        RrugcKeywordVolumeModel.updated_at.desc(),
    ).limit(100)).all()

    suggested_keys = [normalized(phrase) for phrase in suggested]
    risk_rows = (
        session.execute(select(
            RrugcKeywordVolumeModel.keyword_normalized,
            RrugcKeywordVolumeModel.trademark_status,
        ).where(
            RrugcKeywordVolumeModel.tenant_id == tenant_id,
            RrugcKeywordVolumeModel.keyword_normalized.in_(suggested_keys),
        )).all()
        if suggested_keys else []
    )
    risk_by_key = {key: status for key, status in risk_rows}
    risk_by_key.update({normalized(row.keyword): row.trademark_status for row in good})

    candidates: list[tuple[str, str, str | None]] = []
    for i, phrase in enumerate(suggested + [row.keyword for row in good]):
        cleaned = clean_phrase(phrase)
        if not cleaned or normalized(cleaned) in blocked:
            continue
        risk = risk_by_key.get(normalized(cleaned))
        if risk not in {"danger", "warning"}:
            candidates.append((cap_query(cleaned, i), "suggested", cleaned))
            concise = concise_anchor_query(cleaned, i + 1)
            if concise:
                candidates.append((concise, "suggested", cleaned))
        candidates.append((style_query(cleaned), "style", cleaned))

    for i, row in enumerate(discovered_safe):
        cleaned = clean_phrase(row.keyword)
        if not cleaned or normalized(cleaned) in blocked:
            continue
        candidates.append((style_query(cleaned), "style", cleaned))
        topics = _topic_words(cleaned, max_words=2)
        if topics:
            suffix = PRODUCT_SUFFIXES[i % len(PRODUCT_SUFFIXES)]
            candidates.append((f"{' '.join(topics)} saying {suffix}", "explore", cleaned))

    candidates += [(term.strip(), "product", None) for term in DISCOVERY_SEEDS]
    candidates += [(term.strip(), "explore", None) for term in STYLE_SEEDS]

    existing = set(session.scalars(select(
        RrugcScoutQueryModel.query_normalized,
    ).where(RrugcScoutQueryModel.tenant_id == tenant_id)).all())
    for query, lane, source in candidates:
        key = normalized(query)
        if not key or key in existing:
            continue
        try:
            with session.begin_nested():
                add_query(session, tenant_id, query, lane, source_keyword=source)
                session.flush()
            existing.add(key)
        except IntegrityError:
            existing.add(key)
    session.commit()


def _is_low_marginal_yield(
    *, scanned_pins: int, new_keywords: int, duplicate_pins: int,
) -> bool:
    if new_keywords <= 0:
        return True
    if scanned_pins >= 20 and new_keywords <= 2:
        if duplicate_pins >= scanned_pins * 2 or (new_keywords / max(1, scanned_pins)) < 0.05:
            return True
    return False


def _score(row: RrugcScoutQueryModel, now: datetime) -> float:
    cycles = max(0, int(row.completed_cycles or 0))
    scans = max(1, int(row.scanned_pins or 0))
    duplicates_count = max(0, int(row.duplicate_pins or 0))
    total_seen = max(1, scans + duplicates_count)
    novelty = 100.0 * max(0, int(row.new_keywords or 0)) / scans
    duplicate_ratio = duplicates_count / total_seen
    fresh_bonus = 18.0 if cycles == 0 else max(0.0, 8.0 - 3.0 * cycles)
    saturation_penalty = min(24.0, 4.0 * cycles) + 35.0 * duplicate_ratio
    dry_penalty = min(36.0, 10.0 * max(0, int(row.empty_cycles or 0)))
    age = (
        (now - _aware(row.last_searched_at)).total_seconds() / 86400.0
        if row.last_searched_at else 7.0
    )
    return (
        30.0
        + fresh_bonus
        + min(40.0, novelty * 2.5)
        - saturation_penalty
        - dry_penalty
        + min(20.0, age * 2.0)
    )


def query_readiness(
    row: RrugcScoutQueryModel, now: datetime, blocked_keywords: set[str],
) -> str:
    """Single source of truth for lease eligibility and dashboard counters."""
    if (row.lane == "suggested" and row.source_keyword
            and normalized(row.source_keyword) in blocked_keywords):
        return "blocked"
    if row.lease_expires_at and _aware(row.lease_expires_at) >= now:
        return "leased"
    empty = max(0, int(row.empty_cycles or 0))
    cycles = max(0, int(row.completed_cycles or 0))
    scans = max(1, int(row.scanned_pins or 0))
    dups = max(0, int(row.duplicate_pins or 0))
    dup_fatigue = 1 if (cycles >= 3 and dups / max(1, scans + dups) >= 0.65) else 0
    multiplier = min(8, 1 + empty + dup_fatigue)
    reuse = MIN_REUSE * multiplier
    if row.last_searched_at and _aware(row.last_searched_at) >= now - reuse:
        return "cooldown"
    return "ready"


def blocked_query_keywords(session: Session, tenant_id: str) -> set[str]:
    return {normalized(key) for key in session.scalars(select(
        RrugcScoutFeedbackModel.target_key,
    ).where(
        RrugcScoutFeedbackModel.tenant_id == tenant_id,
        RrugcScoutFeedbackModel.target_type == "keyword",
        RrugcScoutFeedbackModel.status == "blocked",
    )).all()}


def claim_query(session: Session, tenant_id: str, agent_id: str) -> dict | None:
    now = utcnow()
    seed_pool(session, tenant_id)
    rows = session.scalars(select(RrugcScoutQueryModel).where(
        RrugcScoutQueryModel.tenant_id == tenant_id,
    )).all()
    blocked = blocked_query_keywords(session, tenant_id)
    available = [row for row in rows if query_readiness(row, now, blocked) == "ready"]
    if not available:
        return None
    history = {lane: sum(row.completed_cycles for row in rows if row.lane == lane)
               for lane in LANE_WEIGHTS}
    count = sum(history.values())
    by_lane: dict[str, list[RrugcScoutQueryModel]] = {name: [] for name in LANE_WEIGHTS}
    for row in available:
        if row.lane in by_lane:
            by_lane[row.lane].append(row)
    lanes = sorted(
        (lane for lane in LANE_WEIGHTS if by_lane[lane]),
        key=lambda lane: (count + 1) * LANE_WEIGHTS[lane] / 100 - history[lane],
        reverse=True,
    )
    for lane in lanes:
        ordered = sorted(
            by_lane[lane],
            key=lambda row: (_score(row, now), -(row.completed_cycles)),
            reverse=True,
        )
        for row in ordered[:25]:
            token = str(uuid4())
            change = session.execute(update(RrugcScoutQueryModel).where(
                RrugcScoutQueryModel.id == row.id,
                or_(RrugcScoutQueryModel.lease_expires_at.is_(None),
                    RrugcScoutQueryModel.lease_expires_at < now),
            ).values(lease_token=token, claimed_by_agent_id=agent_id,
                     lease_expires_at=now + LEASE_TIME).execution_options(synchronize_session=False))
            if change.rowcount:
                session.commit()
                return {"id": row.id, "query": row.query, "lane": lane,
                        "lease_token": token, "source_keyword": row.source_keyword}
    session.rollback()
    return None


def renew_query(
    session: Session, tenant_id: str, agent_id: str, item_id: str, lease_token: str,
) -> bool:
    now = utcnow()
    result = session.execute(update(RrugcScoutQueryModel).where(
        RrugcScoutQueryModel.id == item_id,
        RrugcScoutQueryModel.tenant_id == tenant_id,
        RrugcScoutQueryModel.claimed_by_agent_id == agent_id,
        RrugcScoutQueryModel.lease_token == lease_token,
        RrugcScoutQueryModel.lease_expires_at > now,
    ).values(lease_expires_at=now + LEASE_TIME).execution_options(synchronize_session=False))
    if result.rowcount:
        session.commit()
        return True
    session.rollback()
    return False


def release_owned_queries(session: Session, tenant_id: str, agent_id: str) -> int:
    """Best-effort graceful Windows stop: only this agent's live leases.

    The owner/token are erased atomically; any late response from the old
    process is rejected by finish_query's fencing predicate.
    """
    now = utcnow()
    result = session.execute(update(RrugcScoutQueryModel).where(
        RrugcScoutQueryModel.tenant_id == tenant_id,
        RrugcScoutQueryModel.claimed_by_agent_id == agent_id,
        RrugcScoutQueryModel.lease_token.is_not(None),
        RrugcScoutQueryModel.lease_expires_at > now,
    ).values(claimed_by_agent_id=None, lease_token=None, lease_expires_at=None))
    session.commit()
    return result.rowcount


def finish_query(
    session: Session, tenant_id: str, agent_id: str, item_id: str,
    lease_token: str, *, success: bool, scanned_pins: int,
    found_quotes: int, new_keywords: int, duplicate_pins: int,
    retryable: bool = False,
) -> bool:
    row = session.scalar(select(RrugcScoutQueryModel).where(
        RrugcScoutQueryModel.id == item_id,
        RrugcScoutQueryModel.tenant_id == tenant_id,
        RrugcScoutQueryModel.claimed_by_agent_id == agent_id,
        RrugcScoutQueryModel.lease_token == lease_token,
        RrugcScoutQueryModel.lease_expires_at > utcnow(),
    ).with_for_update())
    if row is None:
        return False
    now = utcnow()
    if success:
        row.completed_cycles += 1
        row.scanned_pins += scanned_pins
        row.found_quotes += found_quotes
        row.new_keywords += new_keywords
        row.duplicate_pins += duplicate_pins
        low_yield = _is_low_marginal_yield(
            scanned_pins=scanned_pins,
            new_keywords=new_keywords,
            duplicate_pins=duplicate_pins,
        )
        row.empty_cycles = row.empty_cycles + 1 if low_yield else 0
        row.last_searched_at = now
    elif not retryable:
        row.failed_cycles += 1
        row.last_searched_at = now
        row.empty_cycles += 1
    row.claimed_by_agent_id = None
    row.lease_token = None
    row.lease_expires_at = None
    row.updated_at = now
    session.commit()
    return True


def intelligence_summary(session: Session, tenant_id: str) -> dict:
    rows = session.scalars(select(RrugcScoutQueryModel).where(
        RrugcScoutQueryModel.tenant_id == tenant_id,
    ).order_by(RrugcScoutQueryModel.completed_cycles.desc())).all()
    now = utcnow()
    data = sorted(rows, key=lambda row: _aware(row.last_searched_at) or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    return {
        "total_queries": len(rows),
        "cycles_completed": sum(row.completed_cycles for row in rows),
        "new_keywords": sum(row.new_keywords for row in rows),
        "duplicate_pins": sum(row.duplicate_pins for row in rows),
        "active_leases": sum(bool(row.lease_expires_at and _aware(row.lease_expires_at) > now) for row in rows),
        "lanes": [
            {"lane": lane, "queries": sum(row.lane == lane for row in rows),
             "cycles": sum(row.completed_cycles for row in rows if row.lane == lane)}
            for lane in LANE_WEIGHTS
        ],
        "recent": [
            {"query": row.query, "lane": row.lane,
             "cycles": row.completed_cycles, "new_keywords": row.new_keywords,
             "scanned_pins": row.scanned_pins, "duplicate_pins": row.duplicate_pins,
             "last_searched_at": row.last_searched_at.isoformat() if row.last_searched_at else None}
            for row in data[:12]
        ],
    }
