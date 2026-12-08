"""Bounded, source-backed keyword reuse for operator-triggered Etsy refreshes.

Checkpoints contain only typed public Etsy evidence. They are tenant-scoped by
the caller's database selection, expire after six hours and never include
credentials or provider error bodies.
"""
from __future__ import annotations

import asyncio
from collections import Counter
from datetime import date, datetime, timedelta, timezone
import time
import fcntl
import json
import os
from pathlib import Path
import tempfile
from typing import Any

import httpx

from .ytrends_mcp import SOURCE, empty_evidence, research_etsy_keyword

REVISION = "full-picked-keyword-checkpoint-20261208-v7"
CHECKPOINT_KEY = "ytrends_bulk_checkpoint"
MAX_AGE = timedelta(hours=6)


def source_backed(query: str, evidence: Any) -> bool:
    if (not isinstance(evidence, dict) or evidence.get("source") != SOURCE
            or evidence.get("marketplace") != "etsy"
            or evidence.get("query") != query):
        return False
    try:
        date.fromisoformat(evidence.get("as_of_date"))
    except (ValueError, TypeError):
        return False
    if evidence.get("status") == "no_data":
        return True
    count = evidence.get("total_listings")
    return (evidence.get("status") == "connected"
            and type(count) is int and 0 <= count <= 100_000_000)


CAMPAIGN_REVISION = "full-picked-continuous-campaign-20261208-v8"


def checkpoint_entries(payload: dict, queries: list[str], now: datetime, campaign: str | None = None) -> dict:
    record = payload.get(CHECKPOINT_KEY)
    if not isinstance(record, dict):
        return {}
    if campaign:
        start = datetime.combine(date.fromisoformat(campaign), datetime.min.time(), tzinfo=timezone.utc)
        if not (record.get("revision") == REVISION or
                (record.get("revision") == CAMPAIGN_REVISION and record.get("campaign") == campaign)):
            return {}
    elif record.get("revision") != REVISION:
        return {}
    rows = record.get("rows")
    if not isinstance(rows, dict):
        return {}
    out = {}
    for query in queries:
        entry = rows.get(query)
        if not isinstance(entry, dict) or not source_backed(query, entry.get("evidence")):
            continue
        try:
            stamp = datetime.fromisoformat(entry["checked_at"])
            if stamp.tzinfo is None or stamp > now:
                continue
            if campaign and stamp < start:
                continue
            if not campaign and now - stamp > MAX_AGE:
                continue
        except (ValueError, TypeError, KeyError):
            continue
        out[query] = entry
    return out


def display_matches(evidence: Any, entries: dict, queries: list[str]) -> bool:
    """True only if every candidate is actually represented in the visible data."""
    if not isinstance(evidence, dict) or not queries or len(entries) != len(queries):
        return False
    if evidence.get("source") != SOURCE or evidence.get("marketplace") != "etsy":
        return False
    rows = evidence.get("keywords")
    if not isinstance(rows, list):
        return False
    visible = {r.get("keyword"): r for r in rows if isinstance(r, dict)}
    for query in queries:
        actual = visible.get(query, {})
        latest = entries[query]["evidence"]
        if (actual.get("status") != latest.get("status")
                or actual.get("as_of_date") != latest.get("as_of_date")
                or actual.get("listings") != latest.get("total_listings")
                or actual.get("competition") != latest.get("competition_level")):
            return False
    return True


def guarded_apply(state_dir: Path, execute) -> dict:
    """Serialize production bulk runs and honor provider cooldown across invocations.

    The root-operated wrapper supplies the state directory. State contains only
    the sanitized reason and next permitted time, not tenant IDs or secrets.
    """
    state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    state = state_dir / "cooldown.json"
    with (state_dir / "refresh.lock").open("a") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"status": "another_refresh_running", "provider_requests": 0}
        if state.exists():
            try:
                record = json.loads(state.read_text())
                until = datetime.fromisoformat(record["not_before"])
                if until.tzinfo is None:
                    raise ValueError("naive cooldown")
            except (OSError, ValueError, TypeError, KeyError):
                return {"status": "invalid_cooldown_state", "provider_requests": 0}
            remaining = (until - datetime.now(timezone.utc)).total_seconds()
            if remaining > 0:
                return {"status": "provider_cooldown", "provider_requests": 0,
                        "not_before": until.isoformat(),
                        "retry_after_seconds": int(remaining) + 1,
                        "previous_stop_reason": record.get("reason")}
        result = execute()
        delay = result.get("retry_after_seconds")
        if result.get("status") == "provider_authorization_required":
            delay = 900
        if type(delay) is int and delay > 0:
            # An unreasonable upstream Retry-After means stop, not hammer.
            seconds = min(delay, 365 * 86400)
            until = datetime.now(timezone.utc) + timedelta(seconds=seconds)
            record = {"reason": result["status"], "not_before": until.isoformat()}
            with tempfile.NamedTemporaryFile(mode="w", dir=state_dir, delete=False) as tmp:
                json.dump(record, tmp)
                tmp.flush()
                os.fsync(tmp.fileno())
                name = tmp.name
            os.replace(name, state)
            result["not_before"] = until.isoformat()
        elif state.exists():
            state.unlink()
        return result


class KeywordRun:
    """Single-flight exact-keyword refresh with a finite network budget.

    429, authorization failures and explicit Retry-After stop the current run;
    callers must wait before starting another. Transient transport/5xx errors
    get one bounded retry. Four consecutive unverified queries open the circuit.
    """
    def __init__(self, *, token: str, timeout: float, client: httpx.AsyncClient,
                 max_requests: int, seed: dict | None = None,
                 minimum_interval: float = 0.75, retry_delay: float = 2.0,
                 journal=None):
        self.token = token
        self.timeout = timeout
        self.client = client
        self.max_requests = max_requests
        self.minimum_interval = minimum_interval
        self.retry_delay = retry_delay
        self.journal = journal
        self.interval = minimum_interval
        self.entries = dict(seed or {})
        self.failed: set[str] = set()
        self.stats = Counter()
        self.stop_reason: str | None = None
        self.retry_after_seconds: int | None = None
        self._last_request = 0.0
        self._streak = 0
        self._lock = asyncio.Lock()

    def _stop(self, reason: str, cooldown: int | None = None):
        self.stop_reason = reason
        self.retry_after_seconds = cooldown

    async def resolve(self, query: str) -> dict:
        async with self._lock:
            if query in self.entries:
                self.stats["keyword_reuse_hits"] += 1
                return self.entries[query]["evidence"]
            if self.stop_reason or query in self.failed:
                self.stats["keyword_deferred_or_failed_reuse"] += 1
                return empty_evidence(query)
            if self.journal is not None and self.journal.deferred(query):
                self.stats["keyword_backoff_deferred"] += 1
                return empty_evidence(query)
            if self.journal is not None and self.journal.deferred(query):
                self.stats["keyword_backoff_deferred"] += 1
                return empty_evidence(query)
            outcome = empty_evidence(query)
            for attempt in range(2):
                if self.stats["provider_requests"] >= self.max_requests:
                    self._stop("request_budget_reached")
                    return empty_evidence(query)
                await asyncio.sleep(max(0.0, self.interval -
                                        (time.monotonic() - self._last_request)))
                self._last_request = time.monotonic()
                self.stats["provider_requests"] += 1
                try:
                    response = await research_etsy_keyword(
                        query, raw_query=True, force_refresh=True, enabled=True,
                        bearer_token=self.token, timeout_seconds=self.timeout,
                        client=self.client, diagnostics=True)
                except Exception:
                    response = {**empty_evidence(query),
                                "_diagnostic": {"failure": "internal_adapter_error"}}
                outcome = {k: v for k, v in response.items() if k != "_diagnostic"}
                if source_backed(query, outcome):
                    self.entries[query] = {
                        "checked_at": datetime.now(timezone.utc).isoformat(),
                        "evidence": outcome,
                    }
                    if self.journal is not None:
                        self.journal.success(query, self.entries[query])
                        self.interval = max(self.minimum_interval, self.interval * 0.9)
                    self.stats["provider_source_backed"] += 1
                    self.stats["provider_" + outcome["status"]] += 1
                    self._streak = 0
                    return outcome
                diagnostic = response.get("_diagnostic") or {}
                failure = diagnostic.get("failure", "unverified_response")
                cooldown = diagnostic.get("retry_after_seconds")
                self.stats["failure_" + failure] += 1
                if failure in {"http_401", "http_403"}:
                    self._stop("provider_authorization_required")
                    break
                if failure == "http_429" or cooldown is not None:
                    self._stop("provider_rate_or_cooldown", max(60, cooldown or 300))
                    break
                transient = failure in {"timeout", "transport", "http_408"} or (
                    failure.startswith("http_5"))
                if attempt == 0 and transient and self.stats["provider_requests"] < self.max_requests:
                    self.stats["provider_retries"] += 1
                    await asyncio.sleep(self.retry_delay)
                    continue
                break
            self.failed.add(query)
            if self.journal is not None and not self.stop_reason:
                self.journal.failure(query, failure)
                self.interval = min(4.0, max(self.minimum_interval, self.interval * 1.5))
            self.stats["provider_unverified_keywords"] += 1
            self._streak += 1
            if not self.stop_reason and self._streak >= 4:
                self._stop("provider_degraded", 300)
            return empty_evidence(query)
