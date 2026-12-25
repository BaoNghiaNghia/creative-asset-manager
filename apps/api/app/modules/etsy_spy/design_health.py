"""Passive delivery signals for Gemini. Never change ownership or replay a send."""
from collections import Counter, defaultdict
from datetime import timedelta, timezone
import os

from sqlalchemy import func, select

from app.modules.processing.model import ProcessingJobModel as Job
from .extraction import EXTRACTION_JOB_TYPE
from .model import EtsySpyAgent

TIMEOUT = "gemini_target_result_timeout"
GAP = timedelta(hours=2)


def utc(value):
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def summarize(rows, now):
    """Rows are newest first. A late mapped image breaks a timeout streak."""
    count = sum(bool(r[2]) for r in rows)
    run = 0
    for stamp, reason, mapped in rows:
        if mapped or reason != TIMEOUT:
            break
        run += 1
    until = utc(rows[0][0]) + GAP if run >= 4 else None
    return dict(samples=len(rows), received=count, streak=run,
                warning=run >= 2, score=(count + 2)/(len(rows) + 4),
                resume=until.timestamp() if until and until > now else None)


def signals(db, tenant, now):
    p = Job.payload_json
    recent = select(
        Job.claimed_by.label("owner"), Job.completed_at.label("stamp"),
        p["result"]["reason"].as_string().label("reason"),
        p["design_assets"][0]["id"].as_string().label("mapped"),
        func.row_number().over(partition_by=Job.claimed_by,
            order_by=(Job.completed_at.desc(), Job.id.desc())).label("n"),
    ).where(Job.tenant_id == tenant, Job.entity_type == "etsy_listing",
            Job.job_type == EXTRACTION_JOB_TYPE, Job.status == "completed",
            Job.cancellation_requested.is_(False), Job.claimed_by.is_not(None),
            p["execution_provider"].as_string() == "gemini_web",
            Job.completed_at >= now - timedelta(days=7), Job.completed_at <= now).subquery()
    data = defaultdict(list)
    for r in db.execute(select(recent).where(recent.c.n <= 24).order_by(recent.c.n)):
        data[r.owner].append((r.stamp, r.reason, r.mapped))
    return {owner: summarize(rows, now) for owner, rows in data.items()}


def workload(db, tenant, now):
    live, expired = Counter(), Counter()
    for who, until in db.execute(select(Job.claimed_by, Job.lease_expires_at).where(
            Job.tenant_id == tenant, Job.job_type == EXTRACTION_JOB_TYPE,
            Job.status == "processing", Job.cancellation_requested.is_(False))):
        (live if until and utc(until) > now else expired)[who] += 1
    return live, expired


def enabled(tenant):
    return (tenant == os.getenv("CAM_ETSY_DESIGN_RETRY_TENANT", "creative-assets-prod")
            and os.getenv("CAM_DESIGN_HEALTH_ROUTING", "1") == "1")


def decision(db, agent, now, job=None, stats=None):
    """Caller holds the tenant claim lock. Only fresh, unsent tasks may yield."""
    tenant = agent.tenant_id
    if not enabled(tenant):
        return None
    owner = "etsy-image:" + agent.id
    stats = signals(db, tenant, now) if stats is None else stats
    mine = stats.get(owner)
    if not mine:
        return None
    if mine["resume"]:
        return "design_target_timeout_cooldown"
    if (job is None or job.attempt_count or mine["samples"] < 5 or
            now - utc(job.created_at) >= timedelta(seconds=25) or
            (job.payload_json or {}).get("retry")):
        return None
    # A short head start only. Never reserve a job or wait indefinitely.
    from .image_agent import _gemini_web_agent
    peers = db.scalars(select(EtsySpyAgent).where(
        EtsySpyAgent.tenant_id == tenant, EtsySpyAgent.active.is_(True),
        EtsySpyAgent.id != agent.id, EtsySpyAgent.last_seen_at >= now - timedelta(seconds=65)))
    live, expired = workload(db, tenant, now)
    for peer in peers:
        key = "etsy-image:" + peer.id
        score = stats.get(key)
        if (score and _gemini_web_agent(peer) and not live[key] and not expired[key]
                and not score["warning"] and score["samples"] >= 5
                and score["score"] >= mine["score"] + 0.15):
            return "design_prefer_ready_peer"
    return None
