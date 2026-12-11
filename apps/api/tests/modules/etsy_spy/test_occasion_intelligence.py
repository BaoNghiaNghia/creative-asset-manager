"""Occasion vocabulary and one-pass projection contracts."""
from types import SimpleNamespace
import pytest
from sqlalchemy import create_engine, literal, select
from sqlalchemy.dialects import postgresql
from app.modules.etsy_spy.groups import (
    CATEGORY_GROUPS, GROUP_LABELS, GROUP_RANKS, category_rank_expression,
    category_phrase_condition,
)
from app.modules.etsy_spy.router import _day_group_listing_ranks

@pytest.mark.parametrize("title,keyword,group", [
    ("Mother's Day Dog Mom Tee", "dog shirt", "mothers_day"),
    ("Father’s Day Fishing Shirt", "dad gift", "fathers_day"),
    ("Funny Dad Football Shirt", "football", "sports"),
    ("Dog Mom Tee", "dog", "animals"),
    ("Mama Shirt", "mom", "family"),
    ("Super Bowl Shirt", "football", "super_bowl"),
    ("Football Valentine Shirt", "super bowl valentine", "valentine"),
    ("St. Patrick's Day Tee", "shirt", "st_patricks"),
    ("Easter Bunny Tee", "shirt", "easter"),
    ("Graduation Nurse Tee", "shirt", "graduation"),
    ("Teacher Appreciation Tee", "teacher", "teacher_appreciation"),
    ("Back-to-School Tee", "shirt", "back_to_school"),
    ("Fourth of July Tee", "shirt", "independence_day"),
    ("Lunar New Year Tee", "shirt", "lunar_new_year"),
    ("Happy New Year Tee", "shirt", "new_year"),
    ("Happy Birthday Mama", "shirt", "birthday"),
    ("Educate Tee", "abstract", "other"),
    ("Vintage 90s Bootleg Style Conrad Fisher T-Shirt", "shirt", "bootleg"),
    ("Vintage 90s Bootleg Style Connor RK800 T-Shirt Detroit Become Human", "gaming", "bootleg"),
    ("Vintage 90s Bootleg Style Silent Hill II James Sunderland T-shirt", "shirt", "bootleg"),
    ("Vintage 90s Bootleg Style Five Nights at Freddy's T-Shirt", "shirt", "bootleg"),
    ("Vintage 90s Bootleg Style Bucky Barnes T-Shirt", "movie", "bootleg"),
    ("90s BOOT-LEG Football T-Shirt", "football", "bootleg"),
    ("Retro Boot leg Music Tee", "music", "bootleg"),
    ("Retro Graphic Tee", "bootleg shirt", "bootleg"),
    ("Vintage 90s Graphic Tee", "retro shirt", "other"),
    ("Bootlegger Vintage Tee", "shirt", "other"),
    ("Christmas Bootleg Shirt", "bootleg", "christmas"),
    ("Valentine Bootleg T-Shirt", "bootleg", "valentine"),
    ("May The Course Be With You T-Shirt - Funny Golf", "shirt", "golf"),
    ("Universal Studios Family Shirts", "shirt", "travel"),
    ("Cousin Crew Shirts", "shirt", "family"),
    ("Cousins I'll Be There For You Matching Shirt", "shirt", "family"),
    ("Olivia Benson Law and Order Limited Vintage T-Shirt", "shirt", "movies"),
    ("Burning Up Shirt, Jonas Sweatshirt", "shirt", "music"),
    ("In My Connor Wood Eras Vintage Comfort Colors", "shirt", "pop_culture"),
    ("Vintage Japanese Tiger Graphic Tee Floral", "shirt", "animals"),
    ("Embroidered Big Sis Lil Bro Matching Sweatshirt", "shirt", "family"),
    ("Comfort Colors Thanks Alfonso DWTS Inspired", "shirt", "movies"),
    ("Nurse Christmas Tee", "nurse", "christmas"),
    ("Golf Valentine Shirt", "golf", "valentine"),
    ("Teacher T-Shirt", "shirt", "teachers"),
    ("Funny Pickleball Tee", "shirt", "sports"),
    ("Fishing Dad Shirt", "shirt", "outdoor"),
    ("Vintage Oversized Embroidered Comfort Colors Tee", "shirt", "other"),
    ("Burning Up Baby Tee", "shirt", "other"),
    ("Scattered Abstract Graphic Tee", "shirt", "aesthetic"),
    ("Vintage Coffee Lover Tee", "shirt", "food_drink"),
])
def test_primary_occasions(title, keyword, group):
    row = SimpleNamespace(title=literal(title), keyword=literal(keyword))
    with create_engine("sqlite://").connect() as db:
        rank = db.scalar(select(category_rank_expression(row)))
        assert rank == GROUP_RANKS.get(group, len(CATEGORY_GROUPS))
        if group != "other":
            assert db.scalar(select(category_phrase_condition(row, group)))

def test_postgresql_rank_query_is_materialized_and_compact():
    ranks = _day_group_listing_ranks("tenant", None, pick_state="picked")
    sql = str(select(ranks.c.listing_key).compile(dialect=postgresql.dialect()))
    assert "AS MATERIALIZED" in sql
    # Regression guard: avoid rebuilding a deep punctuation REPLACE tree for
    # each phrase of an ever-growing occasion vocabulary.
    assert "replace(" not in str(category_rank_expression(
        SimpleNamespace(title=literal("shirt"), keyword=literal("gift"))
    ).compile(dialect=postgresql.dialect())).lower()
    assert len(GROUP_LABELS) == len(set(GROUP_LABELS))


def test_persisted_rank_migration_matches_runtime_vocabulary():
    import importlib.util
    from pathlib import Path
    from sqlalchemy import column, String
    migration_path = (Path(__file__).resolve().parents[5] /
                      "database/migrations/versions/0229_etsy_occasion_rank_v4.py")
    spec = importlib.util.spec_from_file_location("occasion_v4_migration", migration_path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    # Changing precedence or keywords requires a new versioned migration,
    # not editing a frozen deployed migration or silently reinterpreting ranks.
    assert migration.FROZEN_GROUPS == CATEGORY_GROUPS
    row = SimpleNamespace(title=column("title", String), keyword=column("keyword", String))
    runtime_sql = str(category_rank_expression(row).compile(
        dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert runtime_sql == migration.rank_sql()
    assert "||" in migration.rank_sql()

    ranks = _day_group_listing_ranks("tenant", None, pick_state="picked",
                                    persisted_rank=True)
    sql = str(select(ranks.c.rank).compile(dialect=postgresql.dialect()))
    assert "min(etsy_spy_listings.occasion_rank_v4)" in sql
    assert "AS MATERIALIZED" in sql


def test_postgresql_occasion_filter_shares_one_scope_and_blacklist_array():
    from app.modules.etsy_spy.router import _listings_query, _blacklist_condition
    query, total = _listings_query("tenant", pick_state="eligible",
        group_key="bootleg", sort="views24h", persisted_rank=True)
    for statement in (query, total):
        sql = str(statement.compile(dialect=postgresql.dialect()))
        assert sql.count("etsy_occasion_scope AS MATERIALIZED") == 1
        assert "etsy_day_group_ranks" not in sql
        assert sql.count("array_agg(") == 1
        assert sql.count("WITH RECURSIVE") == 1
        assert "LIKE ANY" in sql
        assert "occasion_rank_v4" in sql
    legacy = str(_blacklist_condition("tenant").compile(dialect=postgresql.dialect()))
    assert "EXISTS" in legacy and "array_agg" not in legacy

