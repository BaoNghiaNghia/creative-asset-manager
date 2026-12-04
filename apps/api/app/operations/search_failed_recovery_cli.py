"""Explicit operator entrypoint for the bounded search-failure recovery.

Run with the authorized production environment runner. This tool never edits
index documents, deletes staging, opens held queues, or completes pipelines.
Preview is read-only; --apply queues at most two previously reviewed IDs.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict
import json


def run_recovery(session, settings, *, tenant_id, pipeline_ids, apply, queue):
    from sqlalchemy import text

    if session.get_bind().dialect.name != "postgresql":
        raise RuntimeError("PostgreSQL production connection required")
    if not apply:
        session.execute(text("SET TRANSACTION READ ONLY"))
    session.execute(text("SET LOCAL statement_timeout = '10s'"))
    session.execute(text("SET LOCAL lock_timeout = '1s'"))
    if apply:
        locked = session.scalar(text(
            "SELECT pg_try_advisory_xact_lock(hashtext(:key))"
        ), {"key": f"cam-search-failed-recovery:{tenant_id}"})
        if not locked:
            session.rollback()
            return {"outcome": "busy", "receipts": []}, 2
    preview = queue(session, settings, tenant_id=tenant_id,
                    pipeline_ids=pipeline_ids, apply=False)
    eligible = (
        len(preview) == len(pipeline_ids)
        and {r.pipeline_id for r in preview} == set(pipeline_ids)
        and all(r.outcome == "eligible" for r in preview)
    )
    if not apply or not eligible:
        session.rollback()
        return {
            "outcome": "preview" if eligible else "blocked",
            "receipts": [asdict(r) for r in preview],
        }, 0 if eligible else 2
    receipts = queue(session, settings, tenant_id=tenant_id,
                     pipeline_ids=pipeline_ids, apply=True)
    if (
        len(receipts) != len(pipeline_ids)
        or {r.pipeline_id for r in receipts} != set(pipeline_ids)
        or any(r.outcome != "queued" or not r.job_id for r in receipts)
    ):
        session.rollback()
        # Do not report IDs for jobs rolled back by this transaction.
        return {
            "outcome": "rolled_back",
            "receipts": [{"pipeline_id": r.pipeline_id, "outcome": r.outcome}
                         for r in receipts],
        }, 2
    session.commit()
    return {"outcome": "queued", "receipts": [asdict(r) for r in receipts]}, 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant-id", required=True)
    parser.add_argument("--pipeline-id", action="append", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    ids = tuple(args.pipeline_id)
    if not args.tenant_id.strip() or not 1 <= len(ids) <= 2 or len(set(ids)) != len(ids):
        parser.error("supply one or two unique reviewed pipeline IDs")
    if any(not value.strip() for value in ids):
        parser.error("empty pipeline ID")
    # Check production settings before importing the database runtime. Never
    # fall back to the application's default local SQLite database.
    from app.core.config import get_settings
    settings = get_settings()
    if not settings.is_production or not str(settings.DATABASE_URL or "").startswith("postgresql"):
        print(json.dumps({"outcome": "blocked", "reason": "production_settings_required"}))
        return 2
    from app.core.database import SessionLocal
    from app.modules.pipeline.search_failed_recovery import queue_search_failed_recovery
    with SessionLocal() as session:
        try:
            report, code = run_recovery(
                session, settings, tenant_id=args.tenant_id, pipeline_ids=ids,
                apply=args.apply, queue=queue_search_failed_recovery,
            )
        except Exception as exc:
            session.rollback()
            # Do not expose raw database or provider exceptions.
            report, code = {"outcome": "failed", "error_type": type(exc).__name__}, 2
    print(json.dumps(report, sort_keys=True))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
