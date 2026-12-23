"""Search Intelligence v2: cross-agent leasing, discovery feedback and scoring."""
from __future__ import annotations

from datetime import timedelta
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.modules.realistic_review_ugc.model import (
    RrugcKeywordVolumeModel, RrugcScoutFeedbackModel, RrugcScoutQueryModel,
)
from app.modules.realistic_review_ugc.query_intelligence import (
    claim_query, finish_query, intelligence_summary, normalized,
    seed_pool, cap_query, style_query, utcnow,
)


def create_db():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    RrugcKeywordVolumeModel.__table__.create(engine)
    RrugcScoutFeedbackModel.__table__.create(engine)
    RrugcScoutQueryModel.__table__.create(engine)
    return engine





def test_graceful_windows_stop_releases_only_owned_query_and_priority_leases():
    from app.modules.realistic_review_ugc.query_intelligence import release_owned_queries
    from app.modules.realistic_review_ugc.scout_feedback import (
        claim_priority, release_owned_priority,
    )
    engine = create_db()
    try:
        with Session(engine) as s:
            own = claim_query(s, "tenant-a", "agent-a")
            other = claim_query(s, "tenant-a", "agent-b")
            s.add(RrugcScoutFeedbackModel(
                tenant_id="tenant-a", target_type="keyword", target_key="sample cap",
                display_value="Sample Cap", keyword="Sample Cap", status="suggested",
                updated_by_user_id="operator",
            ))
            s.commit()
            priority = claim_priority(s, "tenant-a", "agent-a")
            assert own and other and priority
            assert release_owned_queries(s, "tenant-b", "agent-a") == 0
            assert release_owned_priority(s, "tenant-b", "agent-a") == 0
            assert release_owned_queries(s, "tenant-a", "agent-a") == 1
            assert release_owned_priority(s, "tenant-a", "agent-a") == 1
            assert release_owned_queries(s, "tenant-a", "agent-a") == 0
            assert not finish_query(s, "tenant-a", "agent-a", own["id"], own["lease_token"],
                                    success=True, scanned_pins=10, found_quotes=1,
                                    new_keywords=1, duplicate_pins=0)
            assert s.get(RrugcScoutQueryModel, other["id"]).claimed_by_agent_id == "agent-b"
            from app.modules.realistic_review_ugc.scout_feedback import finish_priority
            assert not finish_priority(s, "tenant-a", "agent-a", priority["id"],
                                       priority["lease_token"], True)
            assert claim_priority(s, "tenant-a", "agent-b")["id"] == priority["id"]
    finally:
        engine.dispose()

def test_query_expansion_remains_product_focused_and_not_one_seed():
    assert cap_query("Houston Astros") == "Houston Astros trucker hat"
    assert cap_query("Retro Saying", 1) == "Retro Saying embroidered cap"
    assert cap_query("funny retro hat") == "funny retro hat"
    assert "hat" in style_query("funny hotdog")
    assert "cap" in style_query("vintage western") or "hat" in style_query("vintage western")


def test_feedback_creates_multiple_lanes_and_blocked_keywords_are_not_explored():
    engine = create_db()
    try:
        with Session(engine) as s:
            s.add_all([
                RrugcScoutFeedbackModel(
                    tenant_id="tenant-a", target_type="keyword", target_key="hotdog comedy",
                    display_value="Hotdog Comedy", keyword="Hotdog Comedy", status="suggested",
                    updated_by_user_id="u",
                ),
                RrugcScoutFeedbackModel(
                    tenant_id="tenant-a", target_type="keyword", target_key="brand blocked",
                    display_value="Brand Blocked", keyword="Brand Blocked", status="blocked",
                    updated_by_user_id="u",
                ),
                RrugcKeywordVolumeModel(
                    tenant_id="tenant-a", keyword="Western Joke",
                    keyword_normalized="western joke", favorite=True, trademark_status="safe",
                ),
                RrugcKeywordVolumeModel(
                    tenant_id="tenant-b", keyword="Other Tenant Secret",
                    keyword_normalized="other tenant secret", favorite=True,
                ),
            ])
            s.commit()
            seed_pool(s, "tenant-a")
            pool = s.scalars(select(RrugcScoutQueryModel).where(
                RrugcScoutQueryModel.tenant_id == "tenant-a",
            )).all()
            assert len(pool) >= 25
            assert {"suggested", "style", "product", "explore"}.issubset({r.lane for r in pool})
            assert any("hotdog" in r.query_normalized and "hat" in r.query_normalized for r in pool)
            assert all("other tenant secret" not in r.query_normalized for r in pool)
            assert all("brand blocked" not in r.query_normalized for r in pool)
    finally:
        engine.dispose()


def test_lease_exclusive_between_agents_and_completion_tracks_performance():
    engine = create_db()
    try:
        with Session(engine) as s:
            first = claim_query(s, "tenant-a", "agent-1")
            assert first is not None
            second = claim_query(s, "tenant-a", "agent-2")
            assert second is not None and first["id"] != second["id"]
            assert first["query"] != second["query"]
            assert not finish_query(s, "tenant-a", "agent-2", first["id"], first["lease_token"],
                                    success=True, scanned_pins=10, found_quotes=3,
                                    new_keywords=2, duplicate_pins=1)
            assert finish_query(s, "tenant-a", "agent-1", first["id"], first["lease_token"],
                                success=True, scanned_pins=10, found_quotes=3,
                                new_keywords=2, duplicate_pins=1)
            assert not finish_query(s, "tenant-a", "agent-1", first["id"], first["lease_token"],
                                    success=True, scanned_pins=99, found_quotes=3,
                                    new_keywords=9, duplicate_pins=1)
            old = s.get(RrugcScoutQueryModel, first["id"])
            assert old.completed_cycles == 1 and old.new_keywords == 2
            assert old.scanned_pins == 10 and old.duplicate_pins == 1
            state = intelligence_summary(s, "tenant-a")
            assert state["cycles_completed"] == 1
            assert state["active_leases"] == 1
            assert state["new_keywords"] == 2
    finally:
        engine.dispose()


def test_duplicate_no_progress_queries_cool_down_and_lease_recovery():
    engine = create_db()
    try:
        with Session(engine) as s:
            task = claim_query(s, "tenant-a", "agent-1")
            assert task
            row = s.get(RrugcScoutQueryModel, task["id"])
            row.lease_expires_at = utcnow() - timedelta(minutes=1)
            # Occupy all other candidates to specifically exercise expiry
            # reclaim instead of ordinary fair-share selection.
            for candidate in s.scalars(select(RrugcScoutQueryModel)).all():
                if candidate.id != task["id"]:
                    candidate.lease_token = "other-lease"
                    candidate.claimed_by_agent_id = "agent-existing"
                    candidate.lease_expires_at = utcnow() + timedelta(hours=1)
            s.commit()
            claimed_elsewhere = claim_query(s, "tenant-a", "agent-2")
            assert claimed_elsewhere and claimed_elsewhere["id"] == task["id"]
            assert not finish_query(s, "tenant-a", "agent-1", task["id"], task["lease_token"],
                                    success=False, scanned_pins=0, found_quotes=0,
                                    new_keywords=0, duplicate_pins=0)
            assert finish_query(s, "tenant-a", "agent-2", task["id"], claimed_elsewhere["lease_token"],
                                success=True, scanned_pins=0, found_quotes=0,
                                new_keywords=0, duplicate_pins=0)
            fresh = s.get(RrugcScoutQueryModel, task["id"])
            assert fresh.empty_cycles == 1
            # All other candidates are leased, and the completed no-progress
            # query is cooling down, so the scheduler must not repeat it.
            next_task = claim_query(s, "tenant-a", "agent-3")
            assert next_task is None
    finally:
        engine.dispose()

def test_query_renewal_preserves_exclusive_lease():
    from app.modules.realistic_review_ugc.query_intelligence import renew_query

    engine = create_db()
    try:
        with Session(engine) as session:
            task = claim_query(session, "tenant-a", "agent-1")
            assert task is not None
            assert not renew_query(session, "tenant-a", "agent-2", task["id"], task["lease_token"])
            assert renew_query(session, "tenant-a", "agent-1", task["id"], task["lease_token"])
            row = session.get(RrugcScoutQueryModel, task["id"])
            assert row.claimed_by_agent_id == "agent-1"
            assert not finish_query(
                session, "tenant-a", "agent-2", task["id"], task["lease_token"],
                success=False, scanned_pins=0, found_quotes=0,
                new_keywords=0, duplicate_pins=0,
            )
            assert finish_query(
                session, "tenant-a", "agent-1", task["id"], task["lease_token"],
                success=True, scanned_pins=100, found_quotes=20,
                new_keywords=10, duplicate_pins=30,
            )
            assert row.lease_token is None
    finally:
        engine.dispose()

def test_transient_gemini_backpressure_releases_without_penalizing_quality():
    engine = create_db()
    try:
        with Session(engine) as session:
            task = claim_query(session, "tenant-a", "agent-1")
            assert task is not None
            row = session.get(RrugcScoutQueryModel, task["id"])
            assert finish_query(
                session, "tenant-a", "agent-1", task["id"], task["lease_token"],
                success=False, retryable=True, scanned_pins=3,
                found_quotes=2, new_keywords=1, duplicate_pins=0,
            )
            session.refresh(row)
            assert row.completed_cycles == 0
            assert row.failed_cycles == 0
            assert row.empty_cycles == 0
            assert row.last_searched_at is None
            assert row.lease_token is None
            assert row.claimed_by_agent_id is None
            # The query is still available for a future cycle.
            remaining = session.scalars(select(RrugcScoutQueryModel).where(
                RrugcScoutQueryModel.tenant_id == "tenant-a",
                RrugcScoutQueryModel.id == task["id"],
            )).one()
            assert remaining.query == task["query"]
    finally:
        engine.dispose()


def test_expanded_seed_pool_and_diverse_style_queries_avoid_six_bucket_collapse():
    phrases = [
        "iced coffee club",
        "golf bogey king",
        "bass fishing weekend",
        "put my book down",
        "tired dog mom",
        "out of office",
        "dirty martini please",
        "pickleball legend",
        "introvert social battery",
        "western rodeo cowboy",
        "barbecue grill dad",
        "faith over fear",
    ]
    distinct_styles = {normalized(style_query(p)) for p in phrases}
    assert len(distinct_styles) >= 10
    assert all("hat" in q or "cap" in q for q in distinct_styles)

    engine = create_db()
    try:
        with Session(engine) as s:
            s.add_all([
                RrugcScoutFeedbackModel(
                    tenant_id="tenant-a", target_type="keyword",
                    target_key="what a friend we have in jesus in every season i will praise him",
                    display_value="WHAT A FRIEND WE HAVE IN JESUS IN EVERY SEASON I WILL PRAISE HIM",
                    keyword="WHAT A FRIEND WE HAVE IN JESUS IN EVERY SEASON I WILL PRAISE HIM",
                    status="suggested", updated_by_user_id="u",
                ),
                RrugcKeywordVolumeModel(
                    tenant_id="tenant-a", keyword="Iced Coffee Club",
                    keyword_normalized="iced coffee club", search_volume=480,
                    picked=False, favorite=False, trademark_status="safe",
                ),
                RrugcKeywordVolumeModel(
                    tenant_id="tenant-a", keyword="Los Angeles Dodgers",
                    keyword_normalized="los angeles dodgers", search_volume=22200,
                    picked=False, favorite=False, trademark_status="danger",
                ),
            ])
            s.commit()
            seed_pool(s, "tenant-a")
            pool = s.scalars(select(RrugcScoutQueryModel).where(
                RrugcScoutQueryModel.tenant_id == "tenant-a",
            )).all()
            assert len(pool) >= 100
            queries_norm = {r.query_normalized for r in pool}
            assert any("coffee" in q for q in queries_norm)
            assert all("dodgers" not in q for q in queries_norm)
            suggested_rows = [r for r in pool if "jesus" in r.query_normalized or "praise" in r.query_normalized]
            assert any(len(r.query.split()) <= 8 for r in suggested_rows)
    finally:
        engine.dispose()


def test_marginal_yield_scoring_and_low_yield_duplicate_heavy_cooldown():
    from app.modules.realistic_review_ugc.query_intelligence import _score, query_readiness

    now = utcnow()
    fresh = RrugcScoutQueryModel(
        tenant_id="tenant-a", query="fresh pod niche embroidered cap",
        query_normalized="fresh pod niche embroidered cap", lane="product",
        completed_cycles=0, scanned_pins=0, new_keywords=0, duplicate_pins=0,
        empty_cycles=0,
    )
    saturated = RrugcScoutQueryModel(
        tenant_id="tenant-a", query="exhausted old saying trucker hat",
        query_normalized="exhausted old saying trucker hat", lane="product",
        completed_cycles=4, scanned_pins=120, new_keywords=30, duplicate_pins=260,
        empty_cycles=1, last_searched_at=now - timedelta(hours=4),
    )
    assert _score(fresh, now) > _score(saturated, now)

    engine = create_db()
    try:
        with Session(engine) as s:
            task = claim_query(s, "tenant-a", "agent-1")
            assert task is not None
            assert finish_query(
                s, "tenant-a", "agent-1", task["id"], task["lease_token"],
                success=True, scanned_pins=30, found_quotes=2,
                new_keywords=1, duplicate_pins=90,
            )
            row = s.get(RrugcScoutQueryModel, task["id"])
            assert row.empty_cycles == 1
            assert query_readiness(row, utcnow() + timedelta(minutes=95), set()) == "cooldown"
    finally:
        engine.dispose()
