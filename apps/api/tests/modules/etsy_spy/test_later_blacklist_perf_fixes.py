"""Regression tests for Later seed capacity, incremental/cached Later matching,
Blacklist punctuation normalization, and single-pass summary / observed-days SQL.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy.dialects import postgresql

from app.modules.etsy_spy import later_queue
from app.modules.etsy_spy.later_queue import LATER_SEED_LIMIT
from app.modules.etsy_spy.model import EtsySpyLaterMatch, EtsySpyLaterSeed
from app.modules.etsy_spy.router import _blacklist_condition
from tests.modules.etsy_spy.test_etsy_spy import batch, pair, product, scenario, sync


def test_later_exceeds_500_seeds_and_skips_noop_replay_refresh(scenario, monkeypatch):
    client, db, principal = scenario
    assert LATER_SEED_LIMIT >= 10_000
    agent, headers = pair(client, db)
    now = datetime.now(timezone.utc)
    tenant = principal.active_tenant_id

    # Seed 500 existing manual Later seeds (the former hard ceiling in production).
    for idx in range(500):
        key = str(8000000000 + idx)
        db.add(
            EtsySpyLaterSeed(
                tenant_id=tenant,
                listing_key=key,
                title=f"Unique Topic Seed {idx} Shirt",
                analysis_json={},
                created_at=now,
            )
        )
        db.add(
            EtsySpyLaterMatch(
                tenant_id=tenant,
                listing_key=key,
                seed_listing_key=key,
                score=100,
                reason="Được chọn Later",
                state="matched",
                updated_at=now,
            )
        )
    db.commit()

    payload = batch("batch-beyond-500")
    payload["records"]["listings"] = [
        {
            **product(title="Vintage Goose Reading Book Shirt"),
            "listingKey": "8100000001",
            "url": "https://www.etsy.com/listing/8100000001/goose-book",
        },
        {
            **product(title="Funny Geese Bookworm Sweatshirt"),
            "listingKey": "8100000002",
            "url": "https://www.etsy.com/listing/8100000002/geese-bookworm",
        },
        {
            **product(title="Retro Frog Gardening Tee"),
            "listingKey": "8100000003",
            "url": "https://www.etsy.com/listing/8100000003/frog-garden",
        },
        {
            **product(title="Cute Toad Botanical Hoodie"),
            "listingKey": "8100000004",
            "url": "https://www.etsy.com/listing/8100000004/toad-botanical",
        },
    ]
    assert sync(client, agent, headers, payload).status_code == 200

    # 501st manual seed via single PUT succeeds and pulls related listing 8100000002.
    res_single = client.put(
        "/api/v1/etsy-spy/listings/8100000001/later",
        json={"later": True},
    )
    assert res_single.status_code == 200, res_single.text
    assert res_single.json() == {"listingKey": "8100000001", "later": True}

    # Idempotent replay on unchanged seed skips full refresh_later_matches.
    refresh_calls = []
    orig_refresh = later_queue.refresh_later_matches

    def tracked_refresh(*args, **kwargs):
        refresh_calls.append((args, kwargs))
        return orig_refresh(*args, **kwargs)

    monkeypatch.setattr("app.modules.etsy_spy.router.refresh_later_matches", tracked_refresh)
    replay = client.put(
        "/api/v1/etsy-spy/listings/8100000001/later",
        json={"later": True},
    )
    assert replay.status_code == 200
    assert refresh_calls == []

    # 502nd manual seed via bulk POST also succeeds without silent later_limit_reached skip.
    res_bulk = client.post(
        "/api/v1/etsy-spy/listings/bulk",
        json={"action": "later", "listingKeys": ["8100000003"]},
    )
    assert res_bulk.status_code == 200, res_bulk.text
    assert res_bulk.json()["applied"] == 1
    assert res_bulk.json()["skippedCount"] == 0
    assert len(refresh_calls) == 1

    later_rows = client.get("/api/v1/etsy-spy/listings?pick_state=later").json()
    assert {item["listingKey"] for item in later_rows["items"]} == {
        "8100000001",
        "8100000002",
        "8100000003",
        "8100000004",
    }


def test_blacklist_punctuation_boundaries_and_pg_regex_sql(scenario):
    client, db, _ = scenario
    agent, headers = pair(client, db)

    # PostgreSQL array compilation uses regexp_replace + LIKE ANY with one array_agg.
    pg_sql = str(_blacklist_condition("boostgame", pg_array=True).compile(dialect=postgresql.dialect()))
    assert pg_sql.count("array_agg(") == 1
    assert "LIKE ANY" in pg_sql
    assert "regexp_replace(" in pg_sql

    payload = batch("batch-punct-blacklist")
    payload["records"]["listings"] = [
        {
            **product(title="Vintage Loki Shirt: Marvel Hoodie"),
            "listingKey": "8200000001",
            "url": "https://www.etsy.com/listing/8200000001/loki",
        },
        {
            **product(title="Cute (Disney's) Princess Tee!"),
            "listingKey": "8200000002",
            "url": "https://www.etsy.com/listing/8200000002/disney",
        },
        {
            **product(title="Hungry Caterpillar Graphic Sweatshirt"),
            "listingKey": "8200000003",
            "url": "https://www.etsy.com/listing/8200000003/caterpillar",
        },
    ]
    assert sync(client, agent, headers, payload).status_code == 200
    assert client.get("/api/v1/etsy-spy/summary").json()["listings"] == 3

    added = client.post(
        "/api/v1/etsy-spy/blacklist",
        json={"phrases": ["Shirt: Marvel", "Disney's", "cat"]},
    )
    assert added.status_code == 200, added.text
    assert added.json()["phrases"] == ["cat", "disney s", "shirt marvel"]
    assert added.json()["visible_products"] == 1
    assert client.get("/api/v1/etsy-spy/summary").json()["listings"] == 1
    remaining = client.get("/api/v1/etsy-spy/listings?pick_state=eligible").json()
    assert [item["listingKey"] for item in remaining["items"]] == ["8200000003"]


def test_observed_days_and_summary_respect_auto_later_multi_alias_veto(scenario):
    client, db, _ = scenario
    agent, headers = pair(client, db)
    now_iso = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")

    payload = batch("batch-later-days")
    payload["records"]["listings"] = [
        # Unambiguous Halloween -> auto-Later
        {
            **product(title="Spooky Halloween Ghost Shirt"),
            "listingKey": "8300000001",
            "observedAt": now_iso,
            "updatedAt": now_iso,
            "url": "https://www.etsy.com/listing/8300000001/halloween",
        },
        # Conflicting Halloween + Christmas aliases for SAME listingKey -> vetoed (stays Eligible!)
        {
            **product(title="Cute Ghost Halloween Shirt"),
            "listingKey": "8300000002",
            "sourceKind": "search",
            "observedAt": now_iso,
            "updatedAt": now_iso,
            "url": "https://www.etsy.com/listing/8300000002/conflict",
        },
        {
            **product(title="Cute Ghost Christmas Shirt"),
            "listingKey": "8300000002",
            "sourceKind": "shop",
            "hasShop": True,
            "observedAt": now_iso,
            "updatedAt": now_iso,
            "url": "https://www.etsy.com/listing/8300000002/conflict",
        },
        # Manual Later seed
        {
            **product(title="Retro Pickleball Club Tee"),
            "listingKey": "8300000003",
            "observedAt": now_iso,
            "updatedAt": now_iso,
            "url": "https://www.etsy.com/listing/8300000003/pickleball",
        },
    ]
    assert sync(client, agent, headers, payload).status_code == 200
    assert client.put(
        "/api/v1/etsy-spy/listings/8300000003/later",
        json={"later": True},
    ).status_code == 200

    sum_json = client.get("/api/v1/etsy-spy/summary").json()
    assert sum_json["later"] == 2
    assert sum_json["listings"] == 1

    later_days = client.get(
        "/api/v1/etsy-spy/listings/observed-days?pick_state=later&day_count=7"
    ).json()
    assert sum(day["count"] for day in later_days["items"]) == 2

    elig_days = client.get(
        "/api/v1/etsy-spy/listings/observed-days?pick_state=eligible&day_count=7"
    ).json()
    assert sum(day["count"] for day in elig_days["items"]) == 1


def test_incremental_add_and_remove_seeds_match_full_refresh_exactly(scenario):
    client, db, principal = scenario
    agent, headers = pair(client, db)
    tenant = principal.active_tenant_id

    titles = [
        "Silly Goose Reading Book Club Tee",
        "Geese Bookworm Library Sweatshirt",
        "Funny Goose Latte Coffee Shirt",
        "Dachshund Wiener Dog Skateboard Tee",
        "Dachshund Skateboard Punk Hoodie",
        "Cat Mom Floral Minimalist Shirt",
        "Floral Minimalist Wildflower Botanical Tee",
        "Critical Thinking Overthinker Club Shirt",
        "Anxious Overthinking Brain Tee",
        "Plain Basic Everyday Crewneck",
    ]
    payload = batch("batch-incremental-parity")
    payload["records"]["listings"] = [
        {
            **product(title=title),
            "listingKey": str(8400000001 + idx),
            "url": f"https://www.etsy.com/listing/{8400000001 + idx}/item",
        }
        for idx, title in enumerate(titles)
    ]
    assert sync(client, agent, headers, payload).status_code == 200

    # Add seeds out of lexicographical order to exercise tie-breaking upgrades,
    # then remove one seed and verify exact parity with a scratch full refresh.
    for seed_key in ("8400000003", "8400000001", "8400000004", "8400000008"):
        assert client.put(
            f"/api/v1/etsy-spy/listings/{seed_key}/later",
            json={"later": True},
        ).status_code == 200

    # Dismiss one automatic match and remove seed 8400000001.
    assert client.put(
        "/api/v1/etsy-spy/listings/8400000009/later",
        json={"later": False},
    ).status_code == 200
    assert client.put(
        "/api/v1/etsy-spy/listings/8400000001/later",
        json={"later": False},
    ).status_code == 200

    def snapshot():
        rows = db.query(EtsySpyLaterMatch).filter_by(tenant_id=tenant).all()
        return {
            r.listing_key: (r.seed_listing_key, r.score, r.reason, r.state)
            for r in rows
        }

    incremental_state = snapshot()
    later_queue.refresh_later_matches(db, tenant)
    db.commit()
    full_state = snapshot()
    assert incremental_state == full_state


def test_extraction_queries_use_pg_array_hash_antijoin_and_scoped_keys():
    from types import SimpleNamespace
    from app.modules.etsy_spy.extraction import (
        extraction_access_condition,
        missing_eligible_query,
    )

    pg = postgresql.dialect()
    missing_sql = str(missing_eligible_query("boostgame", pg_array=True).compile(dialect=pg))
    assert "array_agg(" in missing_sql
    assert "LIKE ANY" in missing_sql
    assert "NOT IN (SELECT processing_jobs.entity_id" in missing_sql
    assert "replace(etsy_spy_blacklist.phrase" not in missing_sql

    fake_pg_db = SimpleNamespace(
        get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name="postgresql")),
        connection=lambda: None,
    )
    scoped_cond = extraction_access_condition(
        "boostgame", db=fake_pg_db, listing_keys=["1838568396"]
    )
    access_sql = str(scoped_cond.compile(dialect=pg))
    assert "array_agg(" in access_sql
    assert "LIKE ANY" in access_sql
    assert "replace(etsy_spy_blacklist.phrase" not in access_sql
    assert "etsy_spy_listings.listing_key IN (" in access_sql


