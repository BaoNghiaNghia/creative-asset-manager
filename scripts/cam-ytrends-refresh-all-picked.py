#!/usr/bin/env python3
"""Refresh Picked Etsy YTrends by exact keyword, with resumable V7 and durable V8 campaign checkpoints.

Dry-run by default. Uses the manual route's commercial title and keyword
variants. Never overwrites stronger evidence, and never claims an unavailable
keyword was refreshed. The network budget and cooldown protect the provider.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path

import httpx
from sqlalchemy import select

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.modules.etsy_spy.model import EtsySpyPicked
from app.modules.etsy_spy.ytrends_campaign import CampaignJournal, REVISION as V8_REVISION, atomic_json
from app.modules.etsy_spy import commercial_garment as commercial
from app.modules.etsy_spy.tiktok_skill import JOB_TYPE, attach_ytrends_evidence
from app.modules.etsy_spy.ytrends_mcp import (
    assemble_keyword_evidence, empty_evidence, keyword_variants,
    merge_keyword_evidence, verified_keyword_count,
)
from app.modules.etsy_spy.ytrends_bulk import (
    CHECKPOINT_KEY, REVISION as RESEARCH_REVISION, KeywordRun,
    checkpoint_entries, display_matches, guarded_apply,
)
from app.modules.processing.model import ProcessingJobModel


async def execute(tenant: str, limit: int, apply: bool, concurrency: int,
                  offset: int = 0, refresh_current: bool = False,
                  current_only: bool = False, max_requests: int = 120,
                  campaign: str | None = None, journal=None) -> dict:
    settings = get_settings()
    if not settings.ETSY_TIKTOK_YTRENDS_ENABLED:
        raise SystemExit("ytrends_disabled")
    counts = Counter()
    now = datetime.now(timezone.utc)
    seed = dict(journal.entries) if journal is not None else {}
    revision = V8_REVISION if campaign else RESEARCH_REVISION
    selected = []
    seen = set()
    with SessionLocal() as db:
        ids = list(dict.fromkeys(db.scalars(select(EtsySpyPicked.listing_key).where(
            EtsySpyPicked.tenant_id == tenant)).all()))
        counts["picked_total"] = len(ids)
        jobs = list(db.scalars(select(ProcessingJobModel).where(
            ProcessingJobModel.tenant_id == tenant,
            ProcessingJobModel.job_type == JOB_TYPE,
            ProcessingJobModel.entity_id.in_(ids),
        ).order_by(ProcessingJobModel.entity_id,
                   ProcessingJobModel.created_at.desc(),
                   ProcessingJobModel.id.desc())).all()) if ids else []
        counts["jobs_total"] = len(jobs)
        for job in jobs:
            kind = "latest" if job.entity_id not in seen else "history"
            seen.add(job.entity_id)
            payload = job.payload_json if isinstance(job.payload_json, dict) else {}
            draft = payload.get("result")
            title = payload.get("source_title")
            if job.status != "completed" or job.cancellation_requested or not isinstance(draft, dict):
                counts["not_completed_" + kind] += 1
                continue
            if not isinstance(title, str) or not title.strip():
                counts["missing_source_title_" + kind] += 1
                continue
            counts["eligible_" + kind] += 1
            if current_only and kind != "latest":
                continue
            effective = commercial.adapt_title(title) if commercial.enabled(tenant) else title
            queries = keyword_variants(effective)
            existing = {} if refresh_current else checkpoint_entries(payload, queries, now, campaign)
            if not queries:
                counts["no_safe_keyword_candidates_" + kind] += 1
            complete = bool(queries) and len(existing) == len(queries)
            if complete:
                counts["already_checked_" + kind] += 1
                if display_matches(draft.get("ytrends_evidence"), existing, queries):
                    counts["already_verified_" + kind] += 1
                else:
                    counts["already_checked_preserved_" + kind] += 1
            elif existing:
                counts["checkpoint_partial_" + kind] += 1
            for query, entry in existing.items():
                counts["checkpoint_snapshot_" + entry["evidence"]["as_of_date"]] += 1
                old = seed.get(query)
                key = lambda e: (e["evidence"]["as_of_date"], e["checked_at"])
                if old is None or key(entry) > key(old):
                    seed[query] = entry
            selected.append((job.id, job.entity_id, title, kind, queries, complete))
    counts["picked_without_jobs"] = len(ids) - len(seen)
    counts["eligible_jobs"] = len(selected)
    selected = selected[offset:offset + limit]
    counts["selected_complete_jobs"] = len(selected)
    pending = [r for r in selected if not r[5] and r[4]]
    all_queries = [q for r in pending for q in r[4]]
    unique_queries = set(all_queries)
    counts["selected_jobs"] = len(pending)
    counts["keyword_slots"] = len(all_queries)
    counts["unique_keywords"] = len(unique_queries)
    counts["duplicate_keyword_slots_saved"] = len(all_queries) - len(unique_queries)
    counts["checkpoint_reusable_keywords"] = len(unique_queries.intersection(seed))
    counts["planned_unique_live_keywords"] = len(unique_queries.difference(seed))
    counts["max_requests"] = max_requests

    def report(status: str, **extra):
        return {"mode": "apply" if apply else "dry_run", "tenant": tenant,
                "status": status, "limit": limit, "offset": offset,
                "requested_concurrency": concurrency, "effective_concurrency": 1,
                "campaign": campaign, "research_revision": revision,
                **dict(counts), **extra}

    if not apply or not pending:
        if apply and campaign:
            checked = counts["already_checked_latest"]
            status = ("campaign_complete" if checked == counts["picked_total"]
                      and counts["already_verified_latest"] == checked
                      else "campaign_review_required")
            return report(status)
        return report("already_checked" if apply else "preview")

    timeout = settings.ETSY_TIKTOK_YTRENDS_TIMEOUT_SECONDS
    token = settings.ETSY_TIKTOK_YTRENDS_BEARER_TOKEN.get_secret_value()
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(timeout, connect=min(timeout, 3.0)),
        trust_env=False, follow_redirects=False,
    ) as client:
        run = KeywordRun(token=token, timeout=timeout, client=client,
                         max_requests=max_requests, seed=seed, journal=journal)
        for job_id, listing_key, title, kind, queries, _ in pending:
            counts["jobs_processed"] += 1
            # Once the network circuit opens, continue distributing already
            # verified exact-keyword results without making further calls.
            results = [await run.resolve(q) for q in queries]
            entries = {q: run.entries[q] for q in queries if q in run.entries}
            if not entries:
                counts["untouched_" + kind] += 1
                continue
            fresh = assemble_keyword_evidence(queries, results)
            complete = len(entries) == len(queries)
            checked_at = max(e["checked_at"] for e in entries.values())
            with SessionLocal() as db:
                locked = db.scalar(select(ProcessingJobModel).where(
                    ProcessingJobModel.id == job_id,
                    ProcessingJobModel.tenant_id == tenant,
                    ProcessingJobModel.job_type == JOB_TYPE,
                    ProcessingJobModel.entity_id == listing_key,
                    ProcessingJobModel.status == "completed",
                    ProcessingJobModel.cancellation_requested.is_(False),
                    select(EtsySpyPicked.listing_key).where(
                        EtsySpyPicked.tenant_id == tenant,
                        EtsySpyPicked.listing_key == listing_key,
                    ).exists(),
                ).with_for_update(skip_locked=True))
                if locked is None:
                    counts["concurrent_change"] += 1
                    continue
                payload = dict(locked.payload_json or {})
                draft = payload.get("result")
                if not isinstance(draft, dict) or payload.get("source_title") != title:
                    counts["concurrent_change"] += 1
                    continue
                previous_entries = checkpoint_entries(
                    payload, queries, datetime.now(timezone.utc), campaign)
                # Preserve a concurrent, more recent exact-keyword observation.
                for query, entry in previous_entries.items():
                    if refresh_current and datetime.fromisoformat(entry["checked_at"]) < now:
                        continue
                    old = entries.get(query)
                    if old is None or (entry["evidence"]["as_of_date"], entry["checked_at"]) > (
                        old["evidence"]["as_of_date"], old["checked_at"]):
                        entries[query] = entry
                complete = len(entries) == len(queries)
                fresh = assemble_keyword_evidence(queries, [
                    entries[q]["evidence"] if q in entries else empty_evidence(q)
                    for q in queries
                ])
                checked_at = max(e["checked_at"] for e in entries.values())
                previous = draft.get("ytrends_evidence")
                merged = merge_keyword_evidence(previous, fresh)
                previous_metrics = verified_keyword_count(previous)
                next_metrics = verified_keyword_count(merged)
                checkpoint = {"revision": revision, "queries": queries,
                              "rows": entries, "complete": complete}
                if campaign:
                    checkpoint["campaign"] = campaign
                payload[CHECKPOINT_KEY] = checkpoint
                if next_metrics >= previous_metrics:
                    merged["research_revision"] = revision
                    merged["bulk_checked_complete"] = complete
                    merged["bulk_source_rows"] = len(entries)
                    merged["bulk_expected_rows"] = len(queries)
                    # Show observation time, not the time a cached row was copied.
                    merged["last_checked_at"] = checked_at
                    merged["refreshed_at"] = checked_at
                    payload["result"] = attach_ytrends_evidence(dict(draft), merged)
                    counts["verified_rows_before"] += previous_metrics
                    counts["verified_rows_after"] += next_metrics
                    counts["updated_" + kind] += 1
                else:
                    counts["preserved_better_evidence"] += 1
                current = payload["result"].get("ytrends_evidence")
                if complete:
                    counts["source_complete_" + kind] += 1
                    if display_matches(current, entries, queries):
                        counts["display_current_" + kind] += 1
                    else:
                        counts["complete_with_preserved_evidence_" + kind] += 1
                else:
                    counts["partial_" + kind] += 1
                if payload != locked.payload_json:
                    locked.payload_json = payload
                    db.commit()
                    counts["checkpoint_writes"] += 1
                for entry in entries.values():
                    counts["source_snapshot_" + entry["evidence"]["as_of_date"]] += 1
        counts.update(run.stats)
        counts["remaining_unique_keywords"] = len(unique_queries.difference(run.entries))
        status = run.stop_reason or (
            "completed" if counts["remaining_unique_keywords"] == 0 else "partial")
        return report(status, retry_after_seconds=run.retry_after_seconds)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--limit", type=int, default=1000)
    parser.add_argument("--concurrency", type=int, default=1,
                        help="Compatibility option; network calls are single-flight")
    parser.add_argument("--offset", type=int, default=0)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--refresh-current", action="store_true",
                        help="Ignore previous checkpoints and query the live source")
    parser.add_argument("--current-only", action="store_true")
    parser.add_argument("--max-requests", type=int, default=120,
                        help="Maximum live MCP requests including retries")
    parser.add_argument("--state-dir", type=Path,
                        help="Operator-controlled durable refresh lock and cooldown directory")
    parser.add_argument("--campaign", help="UTC start date of a persistent one-time campaign (YYYY-MM-DD)")
    args = parser.parse_args()
    if (not 1 <= args.limit <= 2500 or not 1 <= args.concurrency <= 4
            or not 0 <= args.offset <= 250_000 or not 1 <= args.max_requests <= 1500):
        raise SystemExit("invalid bounded refresh arguments")
    if not os.environ.get("DATABASE_URL", "").startswith("postgresql"):
        raise SystemExit("expected_authorized_postgres_runtime")
    if args.campaign:
        from app.modules.etsy_spy.ytrends_campaign import campaign_start
        if (not args.state_dir or not args.current_only or args.refresh_current or args.offset
                or args.limit != 2500 or campaign_start(args.campaign) > datetime.now(timezone.utc)):
            raise SystemExit("invalid campaign arguments")
    def perform():
        journal = CampaignJournal(args.state_dir, args.tenant, args.campaign) if args.campaign else None
        result = asyncio.run(execute(
            args.tenant, args.limit, args.apply, args.concurrency, args.offset,
            args.refresh_current, args.current_only, args.max_requests, args.campaign, journal))
        if args.campaign and args.apply:
            # Only write status while holding the global refresh lock.
            atomic_json(args.state_dir / ("status-" + args.campaign + ".json"), result)
            if result["status"] in {"campaign_complete", "campaign_review_required"}:
                atomic_json(args.state_dir / ("done-" + args.campaign + ".json"), result)
        return result
    result = guarded_apply(args.state_dir, perform) if args.apply and args.state_dir else perform()
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
