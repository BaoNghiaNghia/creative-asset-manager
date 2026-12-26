"""Tenant-scoped post-Spy title screening. No provider calls on sync or reads."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from functools import lru_cache
import json
import logging
import os
from pathlib import Path
import re

import sqlite3
from contextlib import closing
from sqlalchemy import and_, or_, select, text

from .model import EtsySpyAgent as Agent, EtsySpyListing as L, EtsySpyTrademark as T

LOG = logging.getLogger("uvicorn.error")
SOURCE = "USPTO · Class 025 (offline)"
LIMIT = 32
TTL = timedelta(days=30)
RELEASE = Path(__file__).resolve().parents[5]
FEED = RELEASE.parent.parent.joinpath("ops", "etsy-tm-sms-v1.json")
INDEX = FEED.parent.joinpath("etsy-tm-data", "marks.sqlite")
SPLIT = re.compile(r"[^a-z0-9]+")
BLANK = re.compile(r"\b(?:comfort colou?rs?(?: (?:1717|1566|6014))?|gildan(?: (?:18000|18500|5000))?|bella canvas(?: 3001)?|c1717)\b")
CODES = re.compile(r"R-[0-9]{1,12}")


def now():
    return datetime.now(timezone.utc)


@lru_cache(maxsize=1)
def _read_feed(path, stamp):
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
    hits = {k: {"code": cfg["dropped"][k], "asOf": cfg["as_of"]}
            for k in keys if k in cfg["dropped"]}
    if hits and db.scalar(select(Agent.id).where(
        Agent.tenant_id == tenant, Agent.id == cfg["agent_id"], Agent.active.is_(True)
    )):
        return hits
    return {}


def norm(s):
    return SPLIT.sub(" ", s.casefold()).strip()



GENERIC = frozenset("""a the and or an of for with my i on in this to at by is are as it its
shirt shirts t shirt tee tees tshirt tshirts tank top hoodie hoodies sweatshirt sweatshirts
crewneck crewnecks long sleeve unisex gift gifts graphic graphics retro vintage trendy print
printed women woman mens men girls boys kids design apparel funny cute style comfort colors
oversized cotton christmas holiday matching youth adult adults embroidered personalized
2024 2025 2026 2027 day birthday best family him her sale limited edition lovers lover
black white red blue pink green brown yellow gray get were our some these them but now new only here me tell all""".split())


# A common single word can be an actual registered mark. Preserve its status,
# evidence and LIVE filter. Only de-emphasize it when no other signal is present.
COMMON = frozenset("""love heart mom dad mama mother father grandma grandpa son daughter
sister brother boyfriend girlfriend girl boy man cat cats dog dogs bird animal bear
winter fall summer spring cozy ugly party game sports sport team ball gamer dance
music art vacation trip crew jumper bow floral stars gold dark moon nature light
hand face sky sun school teacher sunday favorite cute happy anniversary year time
day night life big little small baby one two just you not from what can we their
mine your them they about have be do been more out when who how why where like
no off so up will us go way too idea inspired vibes funny gift""".split())


def terms(title):
    """Only contiguous title words. Drop supplier names and generic apparel phrases."""
    if not title or not BLANK.sub(" ", norm(title)).strip():
        return []
    seq = norm(title).split()[:90]
    result = {}
    for size in range(1, min(len(seq), 8) + 1):
        for start in range(len(seq) - size + 1):
            part = seq[start:start+size]
            phrase = " ".join(part)
            if not any(w not in GENERIC and len(w) > 1 and not w.isnumeric() for w in part):
                continue
            if len(phrase) < 3 or phrase.isnumeric() or BLANK.search(phrase) or phrase == "gildan":
                continue
            result[phrase] = None
            if len(result) >= 180:
                return list(result)
    return list(result)


def match_index(index, title):
    phrases = terms(title)
    if not phrases:
        return "needs_review", "insufficient", []
    marks = []
    # Index lookup only. Cap evidence before returning it to the web API.
    # Select one representative per phrase and state *before* capping the
    # evidence. Otherwise a common word with many filings buries other marks.
    rows = index.execute(
        "SELECT phrase, serial, state, code, registered FROM ("
        "SELECT *, row_number() OVER (PARTITION BY phrase, state "
        "ORDER BY registered DESC, serial DESC) AS rn FROM marks WHERE phrase IN ("
        + ",".join("?" for _ in phrases) + ")) WHERE rn=1 "
        "ORDER BY (state='LIVE') DESC, (state='UNKNOWN') DESC, "
        "length(phrase) DESC, registered DESC, serial DESC", phrases,
    )
    for phrase, serial, state, code, registered in rows:
        if not re.fullmatch(r"[0-9]{8}", serial):
            continue
        marks.append({"markText": phrase, "serialNumber": serial, "liveStatus": state,
                      "source": SOURCE, "statusCode": code, "class": "025"})
    live = [m for m in marks if m["liveStatus"] == "LIVE"]
    unknown = any(m["liveStatus"] == "UNKNOWN" for m in marks)
    if live:
        risk = "common_word" if not unknown and all(
            m["markText"] in COMMON for m in live
        ) else "potential_conflict"
        marks.sort(key=lambda m: (m["liveStatus"] != "LIVE", m["markText"] in COMMON))
    else:
        risk = "warning" if unknown else "dead_only" if marks else "no_match"
    marks = marks[:10]
    return "complete", risk, marks


def open_index():
    db = sqlite3.connect(INDEX.as_uri() + "?mode=ro&immutable=1", uri=True, timeout=.15)
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("PRAGMA query_only=ON")
    db.execute("PRAGMA cache_size=-4096")
    return db


def tenant_for(db, config):
    # One active pairing establishes the tenant. No discovery of other customers.
    return db.scalar(select(Agent.tenant_id).where(
        Agent.id == config["agent_id"], Agent.active.is_(True)))


def guard(db):
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SET LOCAL lock_timeout = '200ms'"))
        db.execute(text("SET LOCAL statement_timeout = '1800ms'"))


def candidates(db, tenant, stamp, asof):
    linked = and_(T.tenant_id == L.tenant_id, T.agent_id == L.agent_id, T.check_id == L.tm_key)
    due = or_(T.check_id.is_(None), and_(T.kind == "product", or_(
        T.checked_at.is_(None), T.checked_at < stamp - TTL,
        and_(T.source == SOURCE, T.source_as_of < asof),
        and_(T.status.in_(["pending", "running"]), T.checked_at < stamp - timedelta(minutes=10)))))
    rows = db.execute(select(L.agent_id, L.tm_key, L.title, L.keyword)
        .select_from(L).outerjoin(T, linked).where(
            L.tenant_id == tenant, L.is_current.is_(True), L.tm_key.is_not(None),
            ~L.title.ilike("%custom%"), due)
        .order_by(L.observed_at.desc().nulls_last(), L.listing_key).limit(LIMIT*2)).all()
    todo = {}
    for agent, key, title, keyword in rows:
        todo.setdefault((agent, key), (title, keyword))
        if len(todo) == LIMIT:
            break
    return todo


def save(db, cfg, tenant, stamp, asof, updates):
    guard(db)
    if not updates or tenant_for(db, cfg) != tenant:
        return 0
    if db.get_bind().dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    stmt = insert(T).values(updates)
    result = db.execute(stmt.on_conflict_do_update(
        index_elements=[T.tenant_id, T.agent_id, T.check_id],
        set_={k: getattr(stmt.excluded, k) for k in updates[0]
              if k not in {"tenant_id", "agent_id", "check_id", "kind"}},
        where=and_(T.kind == "product", or_(T.checked_at.is_(None), T.checked_at < stamp))
    ).returning(T.check_id))
    # PostgreSQL can report -1 for rowcount on a multi-value upsert.
    # Count the returned keys, excluding any rows a concurrent writer won.
    saved = len(result.scalars().all())
    db.commit()
    return saved


def sweep(factory, cfg):
    stamp = now()
    with closing(open_index()) as index:
        day, total = index.execute("select asof,total from meta").fetchone()
        asof = datetime.fromisoformat(day).replace(tzinfo=timezone.utc)
        if total < 100000 or asof > stamp or stamp - asof > timedelta(days=90):
            raise ValueError("snapshot needs refresh")
        with factory() as db:
            guard(db)
            tenant = tenant_for(db, cfg)
            if not tenant:
                LOG.warning("etsy_tm paused inactive pairing")
                return 0
            jobs = candidates(db, tenant, stamp, asof)
        # Release the application connection before matching in a read-only local index.
        updates = []
        for (agent, key), (title, keyword) in jobs.items():
            status, risk, marks = match_index(index, title)
            counts = [m["liveStatus"] for m in marks]
            updates.append(dict(tenant_id=tenant, agent_id=agent, check_id=key, kind="product",
                title=title, keyword=keyword, status=status, risk=risk, matched_json=marks,
                source=SOURCE, source_as_of=asof, checked_at=stamp, live_count=counts.count("LIVE"),
                dead_count=counts.count("DEAD"), unknown_count=counts.count("UNKNOWN")))
    if updates:
        with factory() as db:
            return save(db, cfg, tenant, stamp, asof, updates)
    return 0


async def _loop(factory):
    import time
    await asyncio.sleep(12)
    checked = 0
    while True:
        delay = 45
        try:
            cfg = feed()
            if cfg and os.getloadavg()[0] < max(2, (os.cpu_count() or 1) * .85):
                start = time.monotonic()
                n = await asyncio.to_thread(sweep, factory, cfg)
                elapsed = time.monotonic() - start
                if n or checked:
                    checked += n
                    LOG.info("etsy_tm batch=%s run_total=%s elapsed_ms=%d", n, checked, elapsed*1000)
                    if not n:
                        checked = 0
                delay = max(3, min(60, elapsed * 30)) if n else 45
        except Exception as exc:
            LOG.warning("etsy_tm paused reason=%s", type(exc).__name__)
        await asyncio.sleep(delay)


async def serve(factory):
    # At most one worker on this CAM host even under multi-process Uvicorn.
    import fcntl
    with open(__file__, "rb") as lock:
        while True:
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                await asyncio.sleep(60)
                continue
            await _loop(factory)
