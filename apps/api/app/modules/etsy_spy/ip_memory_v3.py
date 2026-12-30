"""Closed-Loop Tenant IP Memory V3 for TikTok Spy.

Stores tenant-scoped dynamic IP & banned-brand entities in `etsy_spy_trademark_checks`
(`agent_id='cam-ip-memory-v3'`, `kind='ip_rule'`, `check_id='ip:<hash>'`) with zero DDL
migrations and a fast in-memory 5-second TTL cache.

Feeds Layer 0 (0ms offline screening) from two real operational feedback loops:
1. 1-click operator feedback ("Ghi nhớ chặn cụm IP này") inside the TikTok Spy Trademark modal / MCP.
2. Closed-loop extraction from SMS rejected listings (`R-638`, `R-652`...) so once SMS rejects a
   character, song lyric, or brand mascot, every future sibling listing is blocked at Layer 0.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import re
import threading
import time
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .model import EtsySpyListing, EtsySpyTrademark

IP_MEMORY_AGENT_ID = "cam-ip-memory-v3"
IP_MEMORY_KIND = "ip_rule"
IP_MEMORY_SOURCE = "CAM Closed-Loop IP Memory V3"

_CACHE_LOCK = threading.Lock()
_TENANT_CACHE: dict[str, tuple[float, dict[str, dict[str, Any]]]] = {}
_CACHE_TTL_SECONDS = 5.0

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_APOS_RE = re.compile(r"(?<=[a-z0-9])['\u2019`´](?=[a-z0-9])")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def normalize_ip_phrase(raw: str) -> str:
    lowered = _APOS_RE.sub("", (raw or "").strip().casefold())
    lowered = re.sub(r"\s*&\s*", " and ", lowered)
    return _NON_ALNUM_RE.sub(" ", lowered).strip()


def ip_rule_check_id(norm_phrase: str) -> str:
    digest = hashlib.sha256(norm_phrase.encode("utf-8")).hexdigest()[:40]
    return f"ip:{digest}"


def invalidate_ip_memory_cache(tenant_id: str | None = None) -> None:
    with _CACHE_LOCK:
        if tenant_id is None:
            _TENANT_CACHE.clear()
        else:
            _TENANT_CACHE.pop(tenant_id, None)


def get_tenant_ip_rules(db: Session | None, tenant_id: str | None) -> dict[str, dict[str, Any]]:
    """Return `{normalized_phrase: rule_dict}` for `tenant_id` with 5s in-memory caching."""
    if db is None or not tenant_id:
        return {}
    now_mono = time.monotonic()
    with _CACHE_LOCK:
        cached = _TENANT_CACHE.get(tenant_id)
        if cached is not None and (now_mono - cached[0]) < _CACHE_TTL_SECONDS:
            return cached[1]

    rows = db.scalars(
        select(EtsySpyTrademark).where(
            EtsySpyTrademark.tenant_id == tenant_id,
            EtsySpyTrademark.agent_id == IP_MEMORY_AGENT_ID,
            EtsySpyTrademark.kind == IP_MEMORY_KIND,
            EtsySpyTrademark.status == "active",
        )
    ).all()
    rules: dict[str, dict[str, Any]] = {}
    for row in rows:
        norm = normalize_ip_phrase(row.title or "")
        if not norm or len(norm) < 3:
            continue
        meta = (row.matched_json[0] if isinstance(row.matched_json, list) and row.matched_json else {}) or {}
        rules[norm] = {
            "phrase": norm,
            "displayPhrase": row.title or norm,
            "owner": str(meta.get("owner") or row.keyword or "Closed-Loop IP Memory"),
            "reason": str(meta.get("reason") or ""),
            "origin": str(meta.get("origin") or "manual"),
            "listingKey": str(meta.get("listingKey") or ""),
            "createdAt": row.checked_at.isoformat() if row.checked_at else None,
        }

    with _CACHE_LOCK:
        _TENANT_CACHE[tenant_id] = (now_mono, rules)
    return rules


def list_ip_memory_rules(db: Session, tenant_id: str) -> list[dict[str, Any]]:
    invalidate_ip_memory_cache(tenant_id)
    rules = get_tenant_ip_rules(db, tenant_id)
    return sorted(rules.values(), key=lambda r: (r.get("createdAt") or "", r["phrase"]), reverse=True)


def upsert_ip_memory_rule(
    db: Session,
    tenant_id: str,
    *,
    phrase: str,
    owner: str = "",
    reason: str = "",
    origin: str = "manual",
    listing_key: str = "",
    actor_id: str = "",
) -> dict[str, Any]:
    norm = normalize_ip_phrase(phrase)
    tokens = norm.split()
    if len(norm) < 3 or len(norm) > 120:
        raise ValueError("IP phrase must be between 3 and 120 characters.")
    if len(tokens) == 1 and len(norm) < 4:
        raise ValueError("Single-word IP phrase must be at least 4 characters.")

    cid = ip_rule_check_id(norm)
    stamp = utcnow()
    clean_owner = (owner or "Closed-Loop IP Memory").strip()[:120]
    meta = {
        "markText": norm,
        "displayPhrase": phrase.strip()[:120],
        "serialNumber": "IP-MEMORY",
        "liveStatus": "LIVE",
        "source": IP_MEMORY_SOURCE,
        "owner": clean_owner,
        "reason": (reason or "").strip()[:240],
        "origin": origin[:40],
        "listingKey": (listing_key or "").strip()[:32],
        "actorId": (actor_id or "").strip()[:64],
        "severity": "conflict",
        "category": "ip_memory",
    }

    existing = db.get(EtsySpyTrademark, (tenant_id, IP_MEMORY_AGENT_ID, cid))
    if existing is None:
        existing = EtsySpyTrademark(
            tenant_id=tenant_id,
            agent_id=IP_MEMORY_AGENT_ID,
            check_id=cid,
            kind=IP_MEMORY_KIND,
            title=phrase.strip()[:120],
            keyword=clean_owner,
            status="active",
            risk="potential_conflict",
            live_count=1,
            dead_count=0,
            unknown_count=0,
            matched_json=[meta],
            source=IP_MEMORY_SOURCE,
            checked_at=stamp,
        )
        db.add(existing)
    else:
        existing.title = phrase.strip()[:120]
        existing.keyword = clean_owner
        existing.status = "active"
        existing.risk = "potential_conflict"
        existing.live_count = 1
        existing.matched_json = [meta]
        existing.source = IP_MEMORY_SOURCE
        existing.checked_at = stamp
    db.flush()
    invalidate_ip_memory_cache(tenant_id)
    return {
        "phrase": norm,
        "displayPhrase": existing.title,
        "owner": clean_owner,
        "reason": meta["reason"],
        "origin": origin,
        "listingKey": meta["listingKey"],
    }


def delete_ip_memory_rule(db: Session, tenant_id: str, *, phrase: str) -> bool:
    norm = normalize_ip_phrase(phrase)
    if not norm:
        return False
    cid = ip_rule_check_id(norm)
    existing = db.get(EtsySpyTrademark, (tenant_id, IP_MEMORY_AGENT_ID, cid))
    if existing is None:
        return False
    db.delete(existing)
    db.flush()
    invalidate_ip_memory_cache(tenant_id)
    return True


def sync_sms_dropped_to_ip_memory(
    db: Session,
    tenant_id: str,
    dropped: dict[str, str] | None,
) -> int:
    """Learn high-confidence IP phrases from SMS-rejected listings (`R-638`, `R-652`...)."""
    if not dropped:
        return 0
    existing_rules = get_tenant_ip_rules(db, tenant_id)
    learned = 0
    for listing_key, r_code in list(dropped.items())[:100]:
        # Check if design_listing / mockup_triage / product TM check on this rejected listing
        # identified a primary conflict or review entity that isn't yet in IP Memory
        design_checks = db.scalars(
            select(EtsySpyTrademark).where(
                EtsySpyTrademark.tenant_id == tenant_id,
                EtsySpyTrademark.agent_id == "cam-design-tm-v2",
                EtsySpyTrademark.check_id.in_((f"lst:{listing_key}", f"mck:{listing_key}")),
            )
        ).all()
        candidates: list[tuple[str, str]] = []
        for chk in design_checks:
            for m in chk.matched_json or []:
                if isinstance(m, dict) and m.get("severity") in ("conflict", "review"):
                    txt = normalize_ip_phrase(str(m.get("markText") or ""))
                    if len(txt) >= 4 and len(txt.split()) <= 6:
                        candidates.append((txt, str(m.get("owner") or f"SMS {r_code}")))
        if not candidates:
            listing = db.scalar(
                select(EtsySpyListing).where(
                    EtsySpyListing.tenant_id == tenant_id,
                    EtsySpyListing.listing_key == str(listing_key),
                )
            )
            if listing and listing.tm_key:
                t_chk = db.get(EtsySpyTrademark, (tenant_id, listing.agent_id, listing.tm_key))
                if t_chk and isinstance(t_chk.matched_json, list):
                    for m in t_chk.matched_json:
                        if isinstance(m, dict) and m.get("severity") in ("conflict", "review"):
                            txt = normalize_ip_phrase(str(m.get("markText") or ""))
                            if len(txt) >= 4 and len(txt.split()) >= 2:
                                candidates.append((txt, str(m.get("owner") or f"SMS {r_code}")))
        for phrase, owner in candidates[:2]:
            if phrase not in existing_rules:
                upsert_ip_memory_rule(
                    db,
                    tenant_id,
                    phrase=phrase,
                    owner=owner,
                    reason=f"Auto-learned from SMS rejection {r_code} on #{listing_key}",
                    origin=f"sms_{r_code}",
                    listing_key=str(listing_key),
                )
                existing_rules[phrase] = {"phrase": phrase}
                learned += 1
    return learned
