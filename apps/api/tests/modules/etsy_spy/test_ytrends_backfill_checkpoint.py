"""Exact-keyword V7 checkpoints: no production database or real MCP calls."""
from __future__ import annotations

import asyncio
import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from app.modules.etsy_spy import ytrends_bulk as bulk
from app.modules.etsy_spy.ytrends_mcp import empty_evidence, keyword_variants

SCRIPT = (Path(__file__).resolve().parents[5] / "scripts"
          / "cam-ytrends-refresh-all-picked.py")


def load_script():
    spec = importlib.util.spec_from_file_location(
        "cam_ytrends_full_picked_checkpoint", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


class FakeDB:
    def __init__(self, jobs):
        self.jobs = jobs
        self.jobs_by_id = {job.id: job for job in jobs}
        self.read_number = 0
        self.commits = 0

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def scalars(self, _statement):
        self.read_number += 1
        rows = ([job.entity_id for job in self.jobs]
                if self.read_number % 2 else self.jobs)
        return SimpleNamespace(all=lambda: rows)

    def scalar(self, statement):
        for value in statement.compile().params.values():
            if isinstance(value, str) and value in self.jobs_by_id:
                return self.jobs_by_id[value]
        raise AssertionError("Row lock did not target an existing job")

    def commit(self):
        self.commits += 1


def setup(monkeypatch, *, titles=None):
    script = load_script()
    titles = titles or ["You Are Enough Hooded Sweatshirt"]
    jobs = [
        SimpleNamespace(
            id=f"job-{i}", entity_id=f"10000000{i}", status="completed",
            cancellation_requested=False, created_at=None,
            payload_json={
                "source_title": title,
                "result": {"title": f"draft {i}", "warnings": []},
            },
        )
        for i, title in enumerate(titles)
    ]
    db = FakeDB(jobs)
    monkeypatch.setattr(script, "SessionLocal", lambda: db)
    monkeypatch.setattr(script, "get_settings", lambda: SimpleNamespace(
        ETSY_TIKTOK_YTRENDS_ENABLED=True,
        ETSY_TIKTOK_YTRENDS_BEARER_TOKEN=SimpleNamespace(get_secret_value=lambda: ""),
        ETSY_TIKTOK_YTRENDS_TIMEOUT_SECONDS=8.0,
    ))
    monkeypatch.setattr(script, "KeywordRun", lambda **kw: bulk.KeywordRun(
        **kw, minimum_interval=0, retry_delay=0))
    return script, db


def connected(query, n=17):
    return {**empty_evidence(query, "connected"),
            "as_of_date": "2026-12-08", "total_listings": n,
            "total_sellers": 2, "competition_level": "low"}


def run(script, *, apply=True, **kwargs):
    return asyncio.run(script.execute(
        "creative-assets-prod", limit=2500, apply=apply, concurrency=1,
        current_only=True, **kwargs))


def test_deduplicates_exact_keywords_across_different_source_titles(monkeypatch):
    script, db = setup(monkeypatch, titles=[
        "Retro Santa Sweatshirt", "Funny Santa Hoodie", "Retro Santa Shirt"])
    calls = []

    async def provider(query, **options):
        assert options["force_refresh"] and options["raw_query"]
        assert options["diagnostics"] and options["client"] is not None
        calls.append(query)
        return connected(query)

    monkeypatch.setattr(bulk, "research_etsy_keyword", provider)
    preview = run(script, apply=False)
    assert preview["duplicate_keyword_slots_saved"] > 0
    assert not calls and db.commits == 0
    out = run(script)
    assert out["status"] == "completed"
    assert len(calls) == len(set(calls)) == preview["unique_keywords"]
    assert out["source_complete_latest"] == out["display_current_latest"] == 3
    assert db.commits == 3
    assert out["keyword_reuse_hits"] == preview["duplicate_keyword_slots_saved"]
    for job in db.jobs:
        assert job.payload_json[bulk.CHECKPOINT_KEY]["complete"]


def test_partial_checkpoint_resumes_missing_keywords_and_honors_429(monkeypatch):
    script, db = setup(monkeypatch)
    queries = keyword_variants("You Are Enough T-shirt")
    calls = []

    async def limited(query, **_):
        calls.append(query)
        if query == queries[0]:
            return connected(query)
        return {**empty_evidence(query), "_diagnostic": {
            "failure": "http_429", "retry_after_seconds": 180}}

    monkeypatch.setattr(bulk, "research_etsy_keyword", limited)
    out = run(script)
    assert out["status"] == "provider_rate_or_cooldown"
    assert out["retry_after_seconds"] == 180
    assert calls == queries[:2]
    assert out["partial_latest"] == 1
    assert out.get("source_complete_latest", 0) == 0
    checkpoint = db.jobs[0].payload_json[bulk.CHECKPOINT_KEY]
    assert not checkpoint["complete"] and list(checkpoint["rows"]) == queries[:1]
    calls.clear()

    async def recovered(query, **_):
        calls.append(query)
        return connected(query, n=21)

    monkeypatch.setattr(bulk, "research_etsy_keyword", recovered)
    out = run(script)
    assert calls == queries[1:]
    assert out["display_current_latest"] == 1
    assert db.jobs[0].payload_json["result"]["ytrends_evidence"]["bulk_checked_complete"]
    preview = run(script, apply=False)
    assert preview["already_checked_latest"] == preview["already_verified_latest"] == 1
    assert preview["selected_jobs"] == 0


def test_dated_no_data_is_checked_without_inventing_metrics(monkeypatch):
    script, db = setup(monkeypatch)

    async def provider(query, **_):
        return {**empty_evidence(query, "no_data"), "as_of_date": "2026-12-08"}

    monkeypatch.setattr(bulk, "research_etsy_keyword", provider)
    out = run(script)
    assert out["source_complete_latest"] == out["display_current_latest"] == 1
    assert out["verified_rows_after"] == 0
    assert all(row["listings"] is None for row in
               db.jobs[0].payload_json["result"]["ytrends_evidence"]["keywords"])


def test_preserves_stronger_previous_evidence_and_reports_separately(monkeypatch):
    script, db = setup(monkeypatch)
    previous = {**connected("old"), "keywords": [
        {"keyword": f"old {i}", "status": "connected", "listings": i + 1,
         "competition": "low", "as_of_date": "2026-12-07"} for i in range(5)]}
    db.jobs[0].payload_json["result"]["ytrends_evidence"] = previous

    async def provider(query, **_):
        return connected(query)

    monkeypatch.setattr(bulk, "research_etsy_keyword", provider)
    out = run(script)
    assert out["source_complete_latest"] == 1
    assert out["complete_with_preserved_evidence_latest"] == 1
    assert out["preserved_better_evidence"] == 1
    assert out.get("display_current_latest", 0) == 0
    assert db.jobs[0].payload_json["result"]["ytrends_evidence"] == previous
    assert db.jobs[0].payload_json[bulk.CHECKPOINT_KEY]["complete"]
    preview = run(script, apply=False)
    assert preview["already_checked_preserved_latest"] == 1


def test_authorization_failure_and_no_source_rows_means_no_writes(monkeypatch):
    script, db = setup(monkeypatch)
    calls = []

    async def failed(query, **_):
        calls.append(query)
        return {**empty_evidence(query), "_diagnostic": {"failure": "http_403"}}

    monkeypatch.setattr(bulk, "research_etsy_keyword", failed)
    out = run(script)
    assert out["status"] == "provider_authorization_required"
    assert len(calls) == 1
    assert db.commits == 0


def test_expired_checkpoint_does_not_mark_product_current(monkeypatch):
    script, db = setup(monkeypatch)
    queries = keyword_variants("You Are Enough T-shirt")
    db.jobs[0].payload_json[bulk.CHECKPOINT_KEY] = {
        "revision": bulk.REVISION, "complete": True,
        "rows": {q: {"checked_at": (datetime.now(timezone.utc) - timedelta(hours=7)).isoformat(),
                     "evidence": connected(q)} for q in queries}}
    out = run(script, apply=False)
    assert out.get("already_checked_latest", 0) == 0
    assert out["selected_jobs"] == 1
    assert out["planned_unique_live_keywords"] == len(queries)


def test_request_budget_persists_and_resumes_without_duplicate_calls(monkeypatch):
    script, db = setup(monkeypatch)
    calls = []

    async def provider(query, **_):
        calls.append(query)
        return connected(query)

    monkeypatch.setattr(bulk, "research_etsy_keyword", provider)
    out = run(script, max_requests=1)
    assert out["status"] == "request_budget_reached"
    assert out["provider_requests"] == 1
    assert out["partial_latest"] == 1
    out = run(script, max_requests=10)
    assert out["status"] == "completed"
    assert len(calls) == len(set(calls))
    assert out["display_current_latest"] == 1


def test_cooldown_is_durable_across_operator_invocations(tmp_path):
    calls = []
    def apply():
        calls.append(1)
        return {"status": "provider_rate_or_cooldown", "retry_after_seconds": 180}
    first = bulk.guarded_apply(tmp_path, apply)
    assert first["not_before"]
    second = bulk.guarded_apply(tmp_path, apply)
    assert second["status"] == "provider_cooldown"
    assert second["provider_requests"] == 0
    assert len(calls) == 1


def test_current_only_does_not_mutate_historical_drafts(monkeypatch):
    script, db = setup(monkeypatch, titles=[
        "You Are Enough Hooded Sweatshirt", "Old Santa Shirt"])
    db.jobs[1].entity_id = db.jobs[0].entity_id
    calls = []

    async def provider(query, **_):
        calls.append(query)
        return connected(query)

    monkeypatch.setattr(bulk, "research_etsy_keyword", provider)
    out = run(script)
    assert calls == keyword_variants("You Are Enough T-shirt")
    assert out["eligible_latest"] == out["eligible_history"] == 1
    assert bulk.CHECKPOINT_KEY not in db.jobs[1].payload_json


def test_v8_campaign_retains_v7_progress_without_cross_campaign_reuse():
    now = datetime.now(timezone.utc)
    campaign = (now - timedelta(days=2)).date().isoformat()
    stamp = (now - timedelta(hours=12)).isoformat()
    q = "cat lover"
    row = {"checked_at": stamp, "evidence": connected(q)}
    payload = {bulk.CHECKPOINT_KEY: {"revision": bulk.REVISION, "rows": {q: row}}}
    assert bulk.checkpoint_entries(payload, [q], now) == {}
    assert bulk.checkpoint_entries(payload, [q], now, campaign) == {q: row}
    payload[bulk.CHECKPOINT_KEY].update(revision=bulk.CAMPAIGN_REVISION, campaign=campaign)
    assert bulk.checkpoint_entries(payload, [q], now, campaign) == {q: row}
    assert bulk.checkpoint_entries(payload, [q], now, now.date().isoformat()) == {}


def test_v8_journal_survives_restart_and_defers_failed_keyword(monkeypatch, tmp_path):
    from app.modules.etsy_spy.ytrends_campaign import CampaignJournal
    script, db = setup(monkeypatch, titles=["Retro Santa Sweatshirt", "Cat Lover Shirt"])
    campaign = datetime.now(timezone.utc).date().isoformat()
    calls = []
    bad = keyword_variants("Retro Santa T-shirt")[0]

    async def provider(q, **_):
        calls.append(q)
        if q == bad:
            return {**empty_evidence(q), "_diagnostic": {"failure": "invalid_mcp_response"}}
        return connected(q)

    monkeypatch.setattr(bulk, "research_etsy_keyword", provider)
    def journal():
        return CampaignJournal(tmp_path, "creative-assets-prod", campaign)
    first = run(script, campaign=campaign, journal=journal(), max_requests=1500)
    assert first["source_complete_latest"] == 1
    assert first["partial_latest"] == 1
    assert journal().deferred(bad)
    assert journal().entries
    calls.clear()
    second = run(script, campaign=campaign, journal=journal(), max_requests=1500)
    assert not calls
    assert second["keyword_backoff_deferred"] >= 1
    resumed = journal()
    resumed.failures[bad]["next_at"] = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
    resumed.save()

    async def recovered(q, **_):
        calls.append(q)
        return connected(q)
    monkeypatch.setattr(bulk, "research_etsy_keyword", recovered)
    last = run(script, campaign=campaign, journal=journal(), max_requests=1500)
    assert calls == [bad]
    assert last["source_complete_latest"] == 1
    assert run(script, campaign=campaign, journal=journal())["status"] == "campaign_complete"
    assert not journal().failures


def test_v8_reports_unqueryable_product_as_review_not_success(monkeypatch, tmp_path):
    from app.modules.etsy_spy.ytrends_campaign import CampaignJournal
    script, db = setup(monkeypatch)
    monkeypatch.setattr(script, "keyword_variants", lambda title: [])
    campaign = datetime.now(timezone.utc).date().isoformat()
    result = run(script, campaign=campaign, journal=CampaignJournal(tmp_path, "creative-assets-prod", campaign))
    assert result["status"] == "campaign_review_required"
    assert result["no_safe_keyword_candidates_latest"] == 1
    assert db.commits == 0
