"""Tenant-scoped, stable ownership of manually submitted Scout roots.

The first two tree Scouts retain their slots through restarts and outages.
Never rebalance on heartbeat loss: both SQLite queues may be disconnected.
"""
from datetime import datetime, timezone, timedelta
import json
from sqlalchemy import select, func
from .model import (EtsySpyAgent as Agent, EtsySpySession as SessionRow,
                    EtsySpyKeyword as Keyword, EtsySpyParentKeyword as Parent,
                    EtsySpyListing as Listing, EtsySpyLog as Log)

START = datetime(2026, 12, 17, 17, tzinfo=timezone.utc)
END = START + timedelta(days=1)


def aware(value):
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def owner(keyword):
    # Frozen partition seed for the existing 10+10 rollout. No ordering,
    # mutable priority or process-specific Python hash in the partition.
    value = 210
    for letter in " ".join(keyword.lower().split()):
        value = (value * 31 + ord(letter)) & 0xffffffff
    return 1 + value % 101 % 2


def make_plan(rows, agent_id, slots):
    if len(slots) != 2 or agent_id not in slots:
        return None
    roots = [{"keyword": r.keyword, "owner": owner(r.keyword),
              "batch": aware(r.created_at) < END}
             for r in rows if r.source == "manual" and aware(r.created_at) >= START]
    if not roots:
        return None
    return {"version": 1, "station": slots.index(agent_id) + 1,
            "agentId": agent_id, "roots": roots}


def roster(db, tenant):
    # Image-generation agents share the table but never own tree sessions.
    tree = select(SessionRow.agent_id).where(
        SessionRow.tenant_id == tenant, SessionRow.mode == "tree")
    agents = db.scalars(select(Agent).where(
        Agent.tenant_id == tenant, Agent.id.in_(tree)
    ).order_by(Agent.created_at, Agent.id).limit(2)).all()
    rows = db.scalars(select(Parent).where(
        Parent.tenant_id == tenant, Parent.created_at >= START, Parent.source == "manual"
    ).order_by(Parent.created_at, Parent.keyword_key)).all()
    return agents, rows


def assignment(db, agent):
    agents, rows = roster(db, agent.tenant_id)
    return make_plan(rows, agent.id, [a.id for a in agents])


def alert(status, sync_age, observation_age, completion_age, repeats):
    if status == "paused_verification":
        return "verification"
    if sync_age > 300:
        return "offline"
    if status != "running":
        return status or "idle"
    if repeats >= 3:
        return "repeated_error"
    if min(observation_age, completion_age) >= 900:
        return "stalled"
    return "running"


def dashboard(db, tenant):
    now = datetime.now(timezone.utc)
    agents, rows = roster(db, tenant)
    slots = [a.id for a in agents]
    output = []
    def age(value):
        return max(0, int((now - aware(value)).total_seconds())) if value else 10**9

    for index, agent in enumerate(agents, 1):
        session = db.scalar(select(SessionRow).where(
            SessionRow.tenant_id == tenant, SessionRow.agent_id == agent.id,
            SessionRow.mode == "tree"
        ).order_by(SessionRow.started_at.desc().nullslast(), SessionRow.updated_at.desc()).limit(1))
        if not session:
            continue
        sid = session.source_session_id
        plan = make_plan(rows, agent.id, slots)
        assigned = [x for x in (plan or {}).get("roots", []) if x["owner"] == index]
        owned = {x["keyword"].lower() for x in assigned}
        records = db.scalars(select(Keyword).where(
            Keyword.tenant_id == tenant, Keyword.agent_id == agent.id,
            Keyword.source_session_id == sid, Keyword.depth == 0,
            func.lower(Keyword.keyword).in_(owned)
        ).order_by(Keyword.updated_at.desc().nullslast(), Keyword.node_id)).all()
        jobs = {}
        for row in records:
            jobs.setdefault(row.keyword.lower(), row)
        for item in assigned:
            k = jobs.get(item["keyword"].lower())
            item.update(status=k.status if k else "waiting", matches=(k.matched_count or 0) if k else 0)
        scope = (Log.tenant_id == tenant, Log.agent_id == agent.id, Log.source_session_id == sid)
        sample = db.scalar(select(Log).where(*scope, Log.category == "scout_progress",
            Log.event_at >= now - timedelta(minutes=6)).order_by(Log.event_at.desc()).limit(1))
        metric = {}
        if sample:
            try:
                data = json.loads(sample.message or "{}")
                if isinstance(data, dict):
                    metric = data
            except ValueError:
                pass
        def progress(name):
            try:
                return aware(datetime.fromisoformat(str(metric[name]).replace("Z", "+00:00")))
            except (ValueError, KeyError, OverflowError):
                return None
        scanned, completed = progress("observedAt"), progress("completedAt")
        repeats = db.scalar(select(func.count()).select_from(Log).where(
            *scope, Log.event_at >= now - timedelta(minutes=15),
            (Log.level == "error") | (Log.action == "futureOccasionLockHold")
        ).group_by(Log.category, Log.action).order_by(func.count().desc()).limit(1)) or 0
        latest = db.scalar(select(func.max(Listing.observed_at)).where(
            Listing.tenant_id == tenant, Listing.agent_id == agent.id, Listing.is_current.is_(True)))
        state = alert(session.status, age(agent.last_synced_at),
                      age(scanned or session.started_at), age(completed or session.started_at), repeats)
        if state == "stalled" and not sample:
            state = "no_telemetry"
        if not agent.active:
            state = "offline"
        output.append(dict(station=index, machine=agent.machine_label or agent.name,
            status=state, phase=session.phase, keyword=session.keyword, revision=session.revision,
            syncedAt=agent.last_synced_at, observedAt=scanned, completedAt=completed, latestMatch=latest,
            completed=metric.get("completed") if type(metric.get("completed")) is int else None,
            errors=repeats, applied=metric.get("station")==index, roots=assigned))
    return {"machines": output, "at": now}
