"""Reconcile an explicitly identified cohort of terminal invalid-image jobs.

Default is a read-only preview. Apply changes pipeline status only, using the
same guarded repository transition as worker finalization. No retries, source
access, quota changes, or new jobs.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from uuid import UUID


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--job-id", action="append", required=True)
    parser.add_argument("--expected-database", default="creative_asset_manager")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    ids = sorted(set(args.job_id))
    if not 1 <= len(ids) <= 20 or len(ids) != len(args.job_id):
        parser.error("Provide 1 to 20 distinct explicit job IDs")
    try:
        if any(str(UUID(job_id)) != job_id for job_id in ids):
            raise ValueError("noncanonical UUID")
    except ValueError:
        parser.error("Job IDs must be canonical UUIDs")
    if not os.environ.get("DATABASE_URL", "").startswith("postgresql"):
        parser.error("An explicit PostgreSQL DATABASE_URL is required")

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "api"))
    from sqlalchemy import select, text
    from app.core.database import SessionLocal
    from app.modules.pipeline.terminal_analysis import (
        reconcile_terminal_invalid_image_pipeline,
    )
    from app.modules.processing.model import ProcessingJobModel

    with SessionLocal() as session:
        if not args.apply:
            session.execute(text("SET TRANSACTION READ ONLY"))
        session.execute(text("SET LOCAL statement_timeout = '3000ms'"))
        session.execute(text("SET LOCAL lock_timeout = '500ms'"))
        if session.scalar(text("SELECT current_database()")) != args.expected_database:
            raise RuntimeError("Unexpected database; no changes made")
        query = select(ProcessingJobModel).where(
            ProcessingJobModel.tenant_id == args.tenant,
            ProcessingJobModel.id.in_(ids),
        ).order_by(ProcessingJobModel.id).execution_options(populate_existing=True)
        if args.apply:
            query = query.with_for_update(skip_locked=True)
        jobs = list(session.scalars(query))
        if [job.id for job in jobs] != ids:
            session.rollback()
            print(json.dumps({"mode": "apply" if args.apply else "preview",
                              "requested": len(ids), "found": len(jobs),
                              "committed": False, "reason": "missing_or_locked_job"}))
            return 1
        results = {
            job.id: reconcile_terminal_invalid_image_pipeline(
                session, job, apply=args.apply
            )
            for job in jobs
        }
        accepted = sum(results.values())
        committed = args.apply and accepted == len(ids)
        if committed:
            session.commit()
        else:
            session.rollback()
        print(json.dumps({
            "mode": "apply" if args.apply else "preview",
            "tenant": args.tenant, "requested": len(ids), "accepted": accepted,
            "committed": committed, "jobs": results,
        }, sort_keys=True))
        return 0 if accepted == len(ids) else 1


if __name__ == "__main__":
    raise SystemExit(main())
