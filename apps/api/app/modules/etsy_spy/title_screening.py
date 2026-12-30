"""Tenant-scoped post-Spy title screening V2 (Etsy + Amazon).

Uses Phrase Screener V2 (`marks_v2.sqlite` + Protected Product Terms + Curated IP / Fuzzy Evasion).
Never checks single common English dictionary words and never glues phrases across punctuation clauses.
No remote provider calls on sync or reads.
"""
from __future__ import annotations

import asyncio
from contextlib import closing
from datetime import datetime, timedelta, timezone
from functools import lru_cache
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
from typing import Any

from sqlalchemy import and_, inspect as sa_inspect, or_, select, text, update

from .model import EtsySpyAgent as Agent, EtsySpyListing as L, EtsySpyTrademark as T
from .phrase_screening_v2 import (
    SOURCE_V2,
    normalize_clause_text,
    open_index as _open_phrase_index,
    resolve_index_path,
    screen_text,
    split_clauses,
)

LOG = logging.getLogger("uvicorn.error")
SOURCE = SOURCE_V2
LIMIT = 128
TTL = timedelta(days=30)
RELEASE = Path(__file__).resolve().parents[5]
FEED = RELEASE.parent.parent.joinpath("ops", "etsy-tm-sms-v1.json")
INDEX = resolve_index_path()
CODES = re.compile(r"R-[0-9]{1,12}")


def now() -> datetime:
    return datetime.now(timezone.utc)


@lru_cache(maxsize=2)
def _read_feed(path: Path, stamp: tuple[int, int]):
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if data.get("enabled") is not True or not re.fullmatch(
        r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", data["agent_id"]
    ):
        return None
    rows = data["dropped"]
    if not isinstance(rows, dict) or len(rows) > 5000 or not all(
        re.fullmatch(r"\d{5,20}", k) and isinstance(v, str) and CODES.fullmatch(v)
        for k, v in rows.items()
    ):
        return None
    dt = datetime.fromisoformat(data["as_of"])
    if dt.tzinfo is None or dt > now() + timedelta(minutes=5):
        return None
    return data


def feed():
    try:
        stat = FEED.lstat()
        if FEED.is_symlink() or not FEED.is_file() or stat.st_size > 262144 or stat.st_mode & 0o022:
            return None
        return _read_feed(FEED, (stat.st_mtime_ns, stat.st_ino))
    except (OSError, KeyError, ValueError, TypeError, AttributeError):
        return None


def sms_flags(db, tenant, keys):
    cfg = feed()
    if not cfg:
        return {}
    hits = {
        k: {"code": cfg["dropped"][k], "asOf": cfg["as_of"]}
        for k in keys
        if k in cfg["dropped"]
    }
    if hits and db.scalar(
        select(Agent.id).where(
            Agent.tenant_id == tenant, Agent.id == cfg["agent_id"], Agent.active.is_(True)
        )
    ):
        return hits
    return {}


def norm(s: str) -> str:
    return normalize_clause_text(s, strip_blanks=False)


def terms(title: str) -> list[str]:
    """Contiguous clause-bounded phrases (`2..7` words) + protected 1-word product/IP terms."""
    if not title or not normalize_clause_text(title, strip_blanks=True):
        return []
    clauses = split_clauses(title, strip_blanks=True)
    result: dict[str, None] = {}
    for tokens in clauses:
        n = len(tokens)
        for size in range(2, min(n, 7) + 1):
            for start in range(n - size + 1):
                phrase = " ".join(tokens[start : start + size])
                if len(phrase) >= 3 and not phrase.isnumeric():
                    result[phrase] = None
                    if len(result) >= 180:
                        return list(result)
    return list(result)


def match_index(index: sqlite3.Connection, title: str):
    verdict = screen_text(title, index=index, surface="title", strip_blanks=True, allow_product_terms=True)
    return verdict.status, verdict.risk, verdict.matches


def open_index() -> sqlite3.Connection:
    return _open_phrase_index(INDEX)


def tenant_for(db, config):
    return db.scalar(
        select(Agent.tenant_id).where(Agent.id == config["agent_id"], Agent.active.is_(True))
    )


def guard(db):
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SET LOCAL lock_timeout = '200ms'"))
        db.execute(text("SET LOCAL statement_timeout = '2400ms'"))


def candidates(db, tenant: str, stamp: datetime, asof: datetime):
    linked = and_(T.tenant_id == L.tenant_id, T.agent_id == L.agent_id, T.check_id == L.tm_key)
    due = or_(
        T.check_id.is_(None),
        and_(
            T.kind == "product",
            or_(
                T.checked_at.is_(None),
                T.checked_at < stamp - TTL,
                T.source.is_(None),
                T.source != SOURCE,
                and_(T.source == SOURCE, T.source_as_of < asof),
                and_(
                    T.status.in_(["pending", "running"]),
                    T.checked_at < stamp - timedelta(minutes=10),
                ),
            ),
        ),
    )
    rows = db.execute(
        select(L.agent_id, L.tm_key, L.title, L.keyword)
        .select_from(L)
        .outerjoin(T, linked)
        .where(
            L.tenant_id == tenant,
            L.is_current.is_(True),
            L.tm_key.is_not(None),
            ~L.title.ilike("%custom%"),
            due,
        )
        .order_by(L.observed_at.desc().nulls_last(), L.listing_key)
        .limit(LIMIT * 2)
    ).all()
    todo: dict[tuple[str, str], tuple[str, str]] = {}
    for agent, key, title, keyword in rows:
        todo.setdefault((agent, key), (title, keyword))
        if len(todo) == LIMIT:
            break
    return todo


def _amazon_tables_present(db) -> bool:
    try:
        return bool(sa_inspect(db.connection()).has_table("amazon_spy_listings"))
    except Exception:
        return False


def amazon_tm_key_for_title(title: str) -> str:
    return "amz-title-v2:" + hashlib.sha256((title or "").encode("utf-8")).hexdigest()[:48]


def amazon_candidates(db, tenant: str, stamp: datetime) -> list[dict[str, Any]]:
    if not _amazon_tables_present(db):
        return []
    from app.modules.amazon_spy.model import AmazonSpyListing as AL, AmazonSpyTrademark as AT

    linked = and_(
        AT.tenant_id == AL.tenant_id,
        AT.agent_id == AL.agent_id,
        AT.check_id == AL.tm_key,
    )
    due = or_(
        AL.tm_key.is_(None),
        AT.check_id.is_(None),
        AT.checked_at.is_(None),
        AT.checked_at < stamp - TTL,
        AT.source.is_(None),
        AT.source != SOURCE,
        AL.tm_risk.in_(("not_checked", "pending", "unknown", "common_word")),
    )
    rows = db.execute(
        select(AL.listing_key, AL.agent_id, AL.tm_key, AL.title, AL.keyword)
        .select_from(AL)
        .outerjoin(AT, linked)
        .where(
            AL.tenant_id == tenant,
            AL.is_current.is_(True),
            ~AL.title.ilike("%custom%"),
            due,
        )
        .order_by(AL.observed_at.desc().nulls_last(), AL.listing_key)
        .limit(LIMIT)
    ).all()
    out: list[dict[str, Any]] = []
    for asin, agent_id, tm_key, title, keyword in rows:
        out.append(
            {
                "asin": asin,
                "agent_id": agent_id,
                "tm_key": tm_key or amazon_tm_key_for_title(title),
                "had_tm_key": bool(tm_key),
                "title": title,
                "keyword": keyword,
            }
        )
    return out


def save(db, cfg, tenant: str, stamp: datetime, asof: datetime, updates: list[dict[str, Any]]) -> int:
    guard(db)
    if not updates or tenant_for(db, cfg) != tenant:
        return 0
    if db.get_bind().dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    stmt = insert(T).values(updates)
    result = db.execute(
        stmt.on_conflict_do_update(
            index_elements=[T.tenant_id, T.agent_id, T.check_id],
            set_={
                k: getattr(stmt.excluded, k)
                for k in updates[0]
                if k not in {"tenant_id", "agent_id", "check_id", "kind"}
            },
            where=and_(
                T.kind == "product",
                or_(T.checked_at.is_(None), T.source != SOURCE, T.checked_at < stamp),
            ),
        ).returning(T.check_id)
    )
    saved = len(result.scalars().all())
    db.commit()
    return saved


def save_amazon(
    db,
    cfg,
    tenant: str,
    stamp: datetime,
    tm_updates: list[dict[str, Any]],
    listing_updates: list[dict[str, Any]],
) -> int:
    if not tm_updates and not listing_updates:
        return 0
    if not _amazon_tables_present(db):
        return 0
    guard(db)
    if tenant_for(db, cfg) != tenant:
        return 0
    from app.modules.amazon_spy.model import AmazonSpyListing as AL, AmazonSpyTrademark as AT

    if db.get_bind().dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert

    saved = 0
    if tm_updates:
        stmt = insert(AT).values(tm_updates)
        res = db.execute(
            stmt.on_conflict_do_update(
                index_elements=[AT.tenant_id, AT.agent_id, AT.check_id],
                set_={
                    k: getattr(stmt.excluded, k)
                    for k in tm_updates[0]
                    if k not in {"tenant_id", "agent_id", "check_id", "kind"}
                },
            ).returning(AT.check_id)
        )
        saved += len(res.scalars().all())
    for item in listing_updates:
        db.execute(
            update(AL)
            .where(AL.tenant_id == tenant, AL.listing_key == item["asin"])
            .values(tm_key=item["tm_key"], tm_risk=item["tm_risk"])
        )
    db.commit()
    return max(saved, len(listing_updates))


def sweep(factory, cfg) -> int:
    stamp = now()
    with closing(open_index()) as index:
        day, total = index.execute("SELECT asof, total FROM meta").fetchone()[:2]
        asof = datetime.fromisoformat(day).replace(tzinfo=timezone.utc)
        if total < 100000 or asof > stamp or stamp - asof > timedelta(days=90):
            raise ValueError("snapshot needs refresh")
        with factory() as db:
            guard(db)
            tenant = tenant_for(db, cfg)
            if not tenant:
                LOG.warning("etsy_tm paused inactive pairing")
                return 0
            from .ip_memory_v3 import get_tenant_ip_rules, sync_sms_dropped_to_ip_memory

            try:
                learned = sync_sms_dropped_to_ip_memory(db, tenant, cfg.get("dropped") if isinstance(cfg, dict) else None)
                if learned:
                    db.commit()
            except Exception:
                db.rollback()
            tenant_ip_rules = get_tenant_ip_rules(db, tenant)
            jobs = candidates(db, tenant, stamp, asof)
            amz_jobs = amazon_candidates(db, tenant, stamp)

        updates: list[dict[str, Any]] = []
        for (agent, key), (title, keyword) in jobs.items():
            verdict = screen_text(title, index=index, surface="title", tenant_ip_rules=tenant_ip_rules)
            updates.append(
                dict(
                    tenant_id=tenant,
                    agent_id=agent,
                    check_id=key,
                    kind="product",
                    title=title,
                    keyword=keyword,
                    status=verdict.status,
                    risk=verdict.risk,
                    matched_json=verdict.matches,
                    source=SOURCE,
                    source_as_of=asof,
                    checked_at=stamp,
                    live_count=verdict.live_count,
                    dead_count=verdict.dead_count,
                    unknown_count=verdict.unknown_count,
                )
            )

        amz_tm_dedup: dict[tuple[str, str], dict[str, Any]] = {}
        amz_listing_updates: list[dict[str, Any]] = []
        for job in amz_jobs:
            verdict = screen_text(job["title"], index=index, surface="title", tenant_ip_rules=tenant_ip_rules)
            amz_tm_dedup[(job["agent_id"], job["tm_key"])] = dict(
                tenant_id=tenant,
                agent_id=job["agent_id"],
                check_id=job["tm_key"],
                kind="product",
                title=job["title"],
                keyword=job["keyword"],
                status=verdict.status,
                risk=verdict.risk,
                matched_json=verdict.matches,
                source=SOURCE,
                checked_at=stamp,
                live_count=verdict.live_count,
                dead_count=verdict.dead_count,
                unknown_count=verdict.unknown_count,
            )
            amz_listing_updates.append(
                {
                    "asin": job["asin"],
                    "tm_key": job["tm_key"],
                    "tm_risk": verdict.risk,
                }
            )

    saved_total = 0
    if updates:
        with factory() as db:
            saved_total += save(db, cfg, tenant, stamp, asof, updates)
    if amz_tm_dedup or amz_listing_updates:
        with factory() as db:
            saved_total += save_amazon(
                db, cfg, tenant, stamp, list(amz_tm_dedup.values()), amz_listing_updates
            )
    return saved_total


async def _loop(factory):
    import time

    await asyncio.sleep(8)
    checked = 0
    while True:
        delay = 45.0
        try:
            cfg = feed()
            if cfg and os.getloadavg()[0] < max(2, (os.cpu_count() or 1) * 0.85):
                start = time.monotonic()
                n = await asyncio.to_thread(sweep, factory, cfg)
                elapsed = time.monotonic() - start
                if n or checked:
                    checked += n
                    LOG.info("etsy_tm_v2 batch=%s run_total=%s elapsed_ms=%d", n, checked, elapsed * 1000)
                    if not n:
                        checked = 0
                delay = max(1.5, min(30.0, elapsed * 12)) if n else 45.0
        except Exception as exc:
            LOG.warning("etsy_tm_v2 paused reason=%s", type(exc).__name__)
        await asyncio.sleep(delay)


async def serve(factory):
    import fcntl

    with open(__file__, "rb") as lock:
        while True:
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                await asyncio.sleep(60)
                continue
            await _loop(factory)
