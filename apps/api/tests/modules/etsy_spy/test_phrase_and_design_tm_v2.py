"""Regression tests for Phrase Screener V2, Post-Extraction Design TM/IP, and Outbound SEO Gates."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
from io import BytesIO
import json
import sqlite3
from types import SimpleNamespace

from PIL import Image
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base
from app.modules.amazon_spy.model import AmazonSpyAgent, AmazonSpyListing, AmazonSpyTrademark
from app.modules.etsy_spy import design_tm_screening, listing_idea_preflight, tiktok_skill, title_screening
from app.modules.etsy_spy.design_artifacts import design_asset_id
from app.modules.etsy_spy.extraction import EXTRACTION_JOB_TYPE
from app.modules.etsy_spy.model import (
    EtsySpyAgent,
    EtsySpyBlacklist,
    EtsySpyKeyword,
    EtsySpyLaterMatch,
    EtsySpyListing,
    EtsySpyListingIdeaLifecycle,
    EtsySpyPicked,
    EtsySpyTrademark,
)
from app.modules.etsy_spy.phrase_screening_v2 import (
    screen_design_phrases,
    screen_outbound_copy,
    screen_text,
)
from app.modules.processing.model import ProcessingJobModel


def _build_mock_index(path) -> None:
    with sqlite3.connect(path) as sql:
        sql.executescript(
            """
            CREATE TABLE marks(
                phrase TEXT NOT NULL,
                serial TEXT NOT NULL,
                state TEXT NOT NULL,
                code TEXT,
                registered INTEGER NOT NULL,
                std_char INTEGER NOT NULL,
                draw_cd TEXT
            );
            CREATE TABLE meta(asof TEXT, total INTEGER, version TEXT, schema_version TEXT);
            """
        )
        sql.execute(
            "INSERT INTO meta VALUES (?,?,?,?)",
            (datetime.now(timezone.utc).date().isoformat(), 220000, "rev-v2", "v2"),
        )
        sql.executemany(
            "INSERT INTO marks VALUES (?,?,?,?,?,?,?)",
            [
                ("goose", "85000001", "LIVE", "800", 1, 1, "4"),
                ("winter", "85000002", "LIVE", "800", 1, 1, "4"),
                ("halloween", "85227807", "LIVE", "800", 1, 0, "3"),
                ("girl dinner", "98301192", "LIVE", "654", 0, 1, "4"),
                ("mamba mentality", "87111222", "LIVE", "700", 1, 1, "4"),
                ("stylized emblem phrase", "86111222", "LIVE", "700", 1, 0, "3"),
            ],
        )


def test_phrase_screener_v2_eliminates_single_word_noise_and_catches_evasions(tmp_path):
    idx_path = tmp_path / "marks_v2.sqlite"
    _build_mock_index(idx_path)
    with sqlite3.connect(idx_path) as idx:
        # 1. Single dictionary words and ordinary POD idioms must be clean
        clean = screen_text(
            "Silly Goose On The Loose Comfort Colors 1717 Sweatshirt, Weird Indie Winter Cozy Mama Gift",
            index=idx,
        )
        assert clean.risk == "no_match"
        assert clean.live_count == 0

        # 2. Protected product terms (Onesie, Dri-Fit, Velcro) caught immediately
        onesie = screen_text("Funny Christmas Baby Onesie®, Cute Toddler Tee", index=idx)
        assert onesie.risk == "potential_conflict"
        assert onesie.primary_conflict == "onesie"

        # 3. Seller misspelling + bootleg evasion ("Residence Evil" -> "resident evil")
        bootleg = screen_text("Unisex Residence Evil Leon S. Kennedy Bootleg T-Shirt", index=idx)
        assert bootleg.risk == "potential_conflict"
        assert any(m["markText"] == "resident evil" for m in bootleg.matches)

        # 4. Pending USPTO application -> warning (review), NOT LIVE red conflict
        pending = screen_text("Retro Girl Dinner Graphic Tee", index=idx)
        assert pending.risk == "warning"
        assert pending.live_count == 0
        assert pending.unknown_count == 1

        # 5. Stylized-only mark -> warning (review)
        stylized = screen_text("Stylized Emblem Phrase Hoodie", index=idx)
        assert stylized.risk == "warning"
        assert stylized.live_count == 0

        # 6. Registered Standard Character multi-word slogan on Design -> LIVE conflict
        slogan = screen_design_phrases(["MAMBA MENTALITY", "24 FOREVER"], index=idx)
        assert slogan.risk == "potential_conflict"
        assert slogan.primary_conflict == "mamba mentality"


def test_unified_sweep_screens_both_etsy_and_amazon_listings(tmp_path, monkeypatch):
    idx_path = tmp_path / "marks_v2.sqlite"
    _build_mock_index(idx_path)
    monkeypatch.setattr(title_screening, "INDEX", idx_path)

    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    from app.modules.auth_persistence.model import TenantModel

    Base.metadata.create_all(
        engine,
        tables=[
            TenantModel.__table__,
            EtsySpyAgent.__table__,
            EtsySpyListing.__table__,
            EtsySpyTrademark.__table__,
            AmazonSpyAgent.__table__,
            AmazonSpyListing.__table__,
            AmazonSpyTrademark.__table__,
        ],
    )
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    tenant = "tenant-prod"
    agent_id = "11111111-2222-3333-4444-555555555555"
    amz_agent_id = "66666666-7777-8888-9999-000000000000"

    with factory() as db:
        db.add(TenantModel(id=tenant, name="Prod", slug="prod"))
        db.add(
            EtsySpyAgent(
                id=agent_id, tenant_id=tenant, name="Etsy Win", token_hash="a" * 64, active=True
            )
        )
        db.add(
            AmazonSpyAgent(
                id=amz_agent_id, tenant_id=tenant, name="Amz Win", token_hash="b" * 64, active=True
            )
        )
        db.add(
            EtsySpyListing(
                tenant_id=tenant,
                agent_id=agent_id,
                source_session_id="s1",
                keyword="goose tee",
                source_kind="search",
                listing_key="4400112233",
                title="Silly Goose Winter Cozy Shirt",
                tm_key="e" * 64,
                is_current=True,
            )
        )
        db.add(
            AmazonSpyListing(
                tenant_id=tenant,
                listing_key="B0DRPEP123",
                agent_id=amz_agent_id,
                source_session_id="as1",
                keyword="soda shirt",
                source_kind="search",
                title="Vintage Dr Pepper Est 1885 Graphic T-Shirt",
                tm_risk="not_checked",
                tm_key=None,
                is_current=True,
            )
        )
        db.commit()

    feed_file = tmp_path / "sms.json"
    feed_file.write_text(
        json.dumps(
            {
                "enabled": True,
                "agent_id": agent_id,
                "as_of": datetime.now(timezone.utc).isoformat(),
                "dropped": {},
            }
        )
    )
    feed_file.chmod(0o600)
    monkeypatch.setattr(title_screening, "FEED", feed_file)

    saved = title_screening.sweep(factory, title_screening.feed())
    assert saved >= 2

    with factory() as db:
        e_tm = db.get(EtsySpyTrademark, (tenant, agent_id, "e" * 64))
        assert e_tm is not None and e_tm.risk == "no_match" and e_tm.live_count == 0
        amz = db.get(AmazonSpyListing, (tenant, "B0DRPEP123"))
        assert amz is not None and amz.tm_risk == "potential_conflict" and amz.tm_key
        a_tm = db.get(AmazonSpyTrademark, (tenant, amz_agent_id, amz.tm_key))
        assert a_tm is not None and a_tm.live_count >= 1


def test_alpha_aware_design_preparation_and_post_extraction_sha_caching(tmp_path, monkeypatch):
    # 1. Pure white ink on transparent PNG gets dark high-contrast backdrop
    white_img = Image.new("RGBA", (300, 200), (0, 0, 0, 0))
    for x in range(80, 220):
        for y in range(60, 140):
            white_img.putpixel((x, y), (252, 252, 252, 255))
    buf = BytesIO()
    white_img.save(buf, format="PNG")
    png_bytes = buf.getvalue()
    digest = hashlib.sha256(png_bytes).hexdigest()

    jpeg_bytes, mime = design_tm_screening.prepare_design_vision_image(png_bytes)
    assert mime == "image/jpeg" and len(jpeg_bytes) > 200
    with Image.open(BytesIO(jpeg_bytes)) as out_im:
        # Corner backdrop pixel should be dark charcoal (~28,32,40) so white ink is visible
        r, g, b = out_im.getpixel((2, 2))
        assert r < 60 and g < 60 and b < 70

    # 2. Screen extracted Design PNG & verify SHA-256 cache prevents duplicate AI calls
    idx_path = tmp_path / "marks_v2.sqlite"
    _build_mock_index(idx_path)
    monkeypatch.setenv("CAM_ETSY_TM_INDEX_V2_PATH", str(idx_path))
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_WORKER_ENABLED", "1")
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_STORAGE_ROOT", str(tmp_path))

    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(
        engine,
        tables=[
            EtsySpyBlacklist.__table__,
            EtsySpyKeyword.__table__,
            EtsySpyLaterMatch.__table__,
            EtsySpyListing.__table__,
            EtsySpyPicked.__table__,
            EtsySpyTrademark.__table__,
            ProcessingJobModel.__table__,
        ],
    )
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    tenant = "boostgame"
    job_id = "12345678-1234-1234-1234-123456789abc"
    asset_id = design_asset_id(job_id, "front", 1, digest)

    with factory() as db:
        db.add(EtsySpyPicked(tenant_id=tenant, listing_key="550011"))
        db.add(EtsySpyPicked(tenant_id=tenant, listing_key="550022"))
        for idx_num, lkey in enumerate(("550011", "550022"), start=1):
            jid = job_id[:-1] + str(idx_num)
            aid = design_asset_id(jid, "front", 1, digest)
            db.add(
                ProcessingJobModel(
                    id=jid,
                    tenant_id=tenant,
                    entity_type="etsy_listing",
                    entity_id=lkey,
                    job_type=EXTRACTION_JOB_TYPE,
                    idempotency_key=f"ext-{lkey}",
                    status="completed",
                    payload_json={
                        "result": {"status": "needs_review"},
                        "design_assets": [
                            {
                                "id": aid,
                                "position": "front",
                                "variant": 1,
                                "method": "imagegen",
                                "output_sha256": digest,
                                "storage_provider": "google_drive_managed",
                                "drive_file_id": "driveFile123456",
                            }
                        ],
                    },
                )
            )
        db.commit()

    vision_calls = 0

    async def fake_load(_factory, *, tenant_id, job_id, asset_id):
        return png_bytes, digest

    async def fake_vision(_factory, *, tenant_id, image_bytes, image_mime):
        nonlocal vision_calls
        vision_calls += 1
        return (
            {
                "extracted_phrases": ["MAMBA MENTALITY"],
                "visual_ip": {
                    "has_violation": True,
                    "risk": "conflict",
                    "category": "character",
                    "entity_name": "Pikachu",
                    "owner": "Nintendo / Pokémon",
                    "confidence": 0.96,
                    "reason": "Recognizable Pikachu character artwork",
                },
            },
            "gemini_backup_1:gemini-3.5-flash-lite",
        )

    monkeypatch.setattr(design_tm_screening, "load_extracted_design_png", fake_load)
    monkeypatch.setattr(design_tm_screening, "analyze_design_with_vision", fake_vision)

    import asyncio

    res1 = asyncio.run(
        design_tm_screening.screen_listing_extracted_designs(
            factory, tenant_id=tenant, listing_key="550011"
        )
    )
    assert res1["status"] == "complete"
    assert res1["risk"] == "potential_conflict"
    assert res1["live_count"] == 2
    assert vision_calls == 1

    # Second listing sharing the same extracted Design PNG SHA-256 hits cache with ZERO vision calls!
    res2 = asyncio.run(
        design_tm_screening.screen_listing_extracted_designs(
            factory, tenant_id=tenant, listing_key="550022"
        )
    )
    assert res2["status"] == "complete"
    assert res2["risk"] == "potential_conflict"
    assert vision_calls == 1

    # Verify unified projection merges clean Title + conflicting Extracted Design -> LIVE
    with factory() as db:
        d_map = design_tm_screening.batch_design_checks_by_listing(db, tenant, {"550011"})
        merged = design_tm_screening.merge_title_and_design_tm(
            {"tm": "no_match", "tmMatches": []},
            design_check=d_map["550011"],
            has_extracted_design=True,
        )
        assert merged["tm"] == "LIVE"
        assert merged["tmTitle"] == "no_match"
        assert merged["tmDesign"] == "LIVE"
        assert merged["tmTriggerSurface"] == "design_visual"
        assert merged["tmPrimaryConflict"] == "Pikachu"


def test_outbound_tiktok_seo_and_preflight_block_trademark_leaks():
    # Outbound SEO copy containing "Onesie" or wrong blank brand ("Bella Canvas") is rejected
    verdict = screen_outbound_copy(
        title="Funny Holiday Baby Onesie Graphic Bodysuit",
        highlights=["Cute holiday graphic for family photos and winter celebrations"],
        search_terms=["baby onesie", "holiday gift"],
        target_garment="C1717",
    )
    assert verdict.risk == "potential_conflict"

    # Preflight blocks outbound SEO conflict and unreviewed Design IP conflict
    design_tm_mock = SimpleNamespace(
        live_count=1,
        risk="potential_conflict",
        title="JUST DO IT",
        matched_json=[{"markText": "just do it", "severity": "conflict"}],
    )
    view = listing_idea_preflight.compose(
        listing_key="1234567890",
        source={"title": "Athletic Shirt", "keyword": "gym tee"},
        seo={
            "status": "needs_fact_check",
            "job_id": "seo-1",
            "result": {
                "title": "Athletic Baby Onesie Workout Shirt",
                "description": "Clean description.",
                "highlights": ["a", "b", "c", "d", "e"],
                "search_terms": ["t1", "t2", "t3", "t4", "t5", "t6"],
            },
        },
        designs=[{"source": "mapped", "output_sha256": "a" * 64, "position": "front", "id": "d1"}],
        video_ugc={"status": "not_queued", "count": 0, "videos": []},
        listing_image_count=0,
        saved={},
        design_tm=design_tm_mock,
    )
    assert "outbound_seo_trademark_conflict" in view["blockers"]
    assert "design_tm_ip_conflict_detected" in view["blockers"]
    assert view["trademark_preflight"]["seo_conflicts"] == ["onesie"]
    assert view["trademark_preflight"]["design_conflicts"] == ["just do it"]


def _build_mock_v3_index(path) -> None:
    with sqlite3.connect(path) as sql:
        sql.executescript(
            """
            CREATE TABLE marks(
                phrase TEXT NOT NULL,
                serial TEXT NOT NULL,
                state TEXT NOT NULL,
                code TEXT,
                registered INTEGER NOT NULL,
                std_char INTEGER NOT NULL,
                draw_cd TEXT,
                in_025 INTEGER NOT NULL DEFAULT 1,
                ent_mask INTEGER NOT NULL DEFAULT 0,
                supp_reg INTEGER NOT NULL DEFAULT 0,
                incontestable INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE meta(asof TEXT, total INTEGER, version TEXT, schema_version TEXT);
            """
        )
        sql.execute(
            "INSERT INTO meta VALUES (?,?,?,?)",
            (datetime.now(timezone.utc).date().isoformat(), 1387639, "rev-v3", "v3"),
        )
        sql.executemany(
            "INSERT INTO marks VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            [
                # Multi-class Entertainment IP outside Class 025 (009|028|041 -> ent_mask = 1|4|8 = 13)
                ("elderbrook spire", "88592135", "LIVE", "700", 1, 1, "4", 0, 13, 0, 1),
                # Multi-class Book/Audio IP outside Class 025 (009|016 -> ent_mask = 1|2 = 3)
                ("starlight chronicle", "99211327", "LIVE", "700", 1, 1, "4", 0, 3, 0, 0),
                # Supplemental Register Class 025 weak mark ("cool aunt")
                ("cool aunt", "88847057", "LIVE", "700", 1, 1, "4", 1, 0, 1, 0),
                # Single-class 025 clothing brand used as competitor SEO filler ("animal lover")
                ("animal lover", "87654321", "LIVE", "700", 1, 1, "4", 1, 0, 0, 0),
            ],
        )


def test_tm_v3_multiclass_ip_supplemental_scrub_mockup_gate_and_ip_memory(tmp_path, monkeypatch):
    from app.modules.etsy_spy import extraction
    from app.modules.etsy_spy.ip_memory_v3 import (
        get_tenant_ip_rules,
        sync_sms_dropped_to_ip_memory,
        upsert_ip_memory_rule,
    )

    v3_path = tmp_path / "marks_v3.sqlite"
    _build_mock_v3_index(v3_path)
    monkeypatch.setenv("CAM_ETSY_TM_INDEX_V3_PATH", str(v3_path))

    with sqlite3.connect(v3_path) as idx:
        # 1. Multi-class franchise IP outside Class 025 (pure USPTO V3 SQL lookup) -> hard LIVE conflict
        sh = screen_text("Retro Foggy Town Elderbrook Spire Restless Dreams Tee", index=idx)
        assert sh.risk == "potential_conflict"
        assert sh.live_count >= 1
        assert sh.primary_conflict == "elderbrook spire"
        assert sh.matches[0]["category"] == "uspto_multiclass_ip"
        assert sh.matches[0]["classes"] == "009,028,041"

        dcc = screen_text("Princess Donut Starlight Chronicle Bookish Shirt", index=idx)
        assert dcc.risk == "potential_conflict"
        assert dcc.primary_conflict == "starlight chronicle"
        assert dcc.matches[0]["classes"] == "009,016"

        # 2. Supplemental Register ("cool aunt") & secondary SEO filler ("animal lover") -> scrub_seo (NOT Red LIVE!)
        aunt = screen_text(
            "Off To Commit Aunt Foolery Sweatshirt, Cool Aunt Gift, Funny Animal Lover Tee",
            index=idx,
        )
        assert aunt.risk == "no_match"
        assert aunt.live_count == 0
        assert "cool aunt" in aunt.scrub_terms
        assert "animal lover" in aunt.scrub_terms

        # Outbound TikTok SEO copy MUST still block scrub_terms if accidentally emitted
        leaked = screen_outbound_copy(
            title="Off To Commit Aunt Foolery Cool Aunt Comfort Colors Tee",
            highlights=["Soft ring-spun cotton graphic tee for family gatherings"],
            search_terms=["aunt humor shirt", "family gift"],
            target_garment="C1717",
            extra_scrub_terms=aunt.scrub_terms,
        )
        assert leaked.risk == "potential_conflict"

        clean_seo = screen_outbound_copy(
            title="Off To Commit Aunt Foolery Graphic Tee, Funny Auntie Humor Shirt",
            highlights=["Soft garment-dyed cotton tee with playful auntie humor print"],
            search_terms=["funny auntie shirt", "aunt humor gift"],
            target_garment="C1717",
            extra_scrub_terms=aunt.scrub_terms,
        )
        assert clean_seo.risk == "no_match"

    # 3. Pre-Extraction Mockup Triage + Print-vs-SEO Separation + Auto-Extraction IP Gate + Closed-Loop IP Memory
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(
        engine,
        tables=[
            EtsySpyBlacklist.__table__,
            EtsySpyKeyword.__table__,
            EtsySpyLaterMatch.__table__,
            EtsySpyListing.__table__,
            EtsySpyListingIdeaLifecycle.__table__,
            EtsySpyPicked.__table__,
            EtsySpyTrademark.__table__,
            ProcessingJobModel.__table__,
        ],
    )
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    tenant = "tenant-v3"
    agent_id = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"

    with factory() as db:
        # Clean concept listing whose competitor title starts with a single-class 025 phrase ("Animal Lover")
        db.add(
            EtsySpyListing(
                tenant_id=tenant,
                agent_id=agent_id,
                source_session_id="s-v3",
                keyword="possum shirt",
                source_kind="search",
                has_search=True,
                search_badge="popular now",
                views24h=200,
                in_carts=25,
                listing_key="770011",
                title="Animal Lover Possum Trash Club Tee",
                metadata_json={"thumbnailUrl": "https://i.etsystatic.com/11111/r/il/abcdef/1111111111/il_794xN.1111111111_abcd.jpg"},
                tm_key="1" * 64,
                is_current=True,
            )
        )
        db.add(
            EtsySpyTrademark(
                tenant_id=tenant,
                agent_id=agent_id,
                check_id="1" * 64,
                kind="product",
                title="Animal Lover Possum Trash Club Tee",
                status="complete",
                risk="potential_conflict",
                live_count=1,
                dead_count=0,
                unknown_count=0,
                matched_json=[{"markText": "animal lover", "severity": "conflict"}],
                source="USPTO · Multi-Class IP V3",
            )
        )
        # Stealth visual bootleg listing with innocent generic title ("Dark Fantasy Sword Ring Tee")
        db.add(
            EtsySpyListing(
                tenant_id=tenant,
                agent_id=agent_id,
                source_session_id="s-v3",
                keyword="fantasy shirt",
                source_kind="search",
                has_search=True,
                search_badge="popular now",
                views24h=200,
                in_carts=25,
                listing_key="770022",
                title="Dark Fantasy Sword Ring Tee",
                metadata_json={"thumbnailUrl": "https://i.etsystatic.com/22222/r/il/abcdef/2222222222/il_794xN.2222222222_efgh.jpg"},
                tm_key="2" * 64,
                is_current=True,
            )
        )
        db.add(
            EtsySpyTrademark(
                tenant_id=tenant,
                agent_id=agent_id,
                check_id="2" * 64,
                kind="product",
                title="Dark Fantasy Sword Ring Tee",
                status="complete",
                risk="no_match",
                live_count=0,
                dead_count=0,
                unknown_count=0,
                matched_json=[],
                source="USPTO · Multi-Class IP V3",
            )
        )
        # Closed-Loop IP Memory rule (manual operator addition)
        upsert_ip_memory_rule(
            db,
            tenant,
            phrase="Zephyrion Blade",
            owner="Studio Novel IP",
            reason="Custom banned franchise character",
            origin="manual_operator",
            listing_key="4596517551",
        )
        db.commit()

        rules = get_tenant_ip_rules(db, tenant)
        assert "zephyrion blade" in rules
        mem_verdict = screen_text("Retro Zephyrion Blade Trident Comfort Tee", tenant_ip_rules=rules)
        assert mem_verdict.risk == "potential_conflict"
        assert mem_verdict.primary_conflict == "zephyrion blade"
        assert mem_verdict.matches[0]["category"] == "ip_memory"

    # Simulate Mockup Triage outcomes:
    # - 770011: clean printed text "POSSUM TRASH CLUB" -> rescues "animal lover" in title to SAFE_CONCEPT_SCRUB_SEO!
    # - 770022: stealth visual IP "The Lord of the Rings" -> blocks 770022 from wasting auto-extraction slots!
    sample_img = Image.new("RGB", (240, 240), (240, 240, 240))
    buf = BytesIO()
    sample_img.save(buf, format="JPEG")
    raw_jpg = buf.getvalue()

    async def fake_fetch_thumb(url: str):
        return raw_jpg

    async def fake_mockup_vision(_factory, *, tenant_id, image_bytes, image_mime, prompt=None, allow_codex_fallback=True):
        if "Sword Ring" in str(prompt or ""):
            return (
                {
                    "extracted_phrases": ["ONE RING TO RULE THEM ALL"],
                    "visual_ip": {
                        "has_violation": True,
                        "risk": "conflict",
                        "category": "movie_tv",
                        "entity_name": "The Lord of the Rings",
                        "owner": "Middle-earth Enterprises",
                        "confidence": 0.97,
                        "reason": "Tolkien One Ring inscription and Narsil hilt",
                    },
                },
                "gemini_1:gemini-2.5-flash",
            )
        return (
            {
                "extracted_phrases": ["POSSUM TRASH CLUB"],
                "visual_ip": {
                    "has_violation": False,
                    "risk": "clean",
                    "category": "none",
                    "entity_name": "",
                    "owner": "",
                    "confidence": 0.98,
                    "reason": "",
                },
            },
            "gemini_2:gemini-2.5-flash",
        )

    monkeypatch.setattr(design_tm_screening, "download_verified_mockup_image", fake_fetch_thumb)
    monkeypatch.setattr(design_tm_screening, "analyze_design_with_vision", fake_mockup_vision)

    import asyncio

    m1 = asyncio.run(
        design_tm_screening.screen_listing_mockup_triage(
            factory, tenant_id=tenant, listing_key="770011"
        )
    )
    m2 = asyncio.run(
        design_tm_screening.screen_listing_mockup_triage(
            factory, tenant_id=tenant, listing_key="770022"
        )
    )
    assert m1["status"] == "complete" and m1["risk"] == "no_match"
    assert m2["status"] == "complete" and m2["risk"] == "potential_conflict"

    with factory() as db:
        m_map = design_tm_screening.batch_mockup_checks_by_listing(db, tenant, {"770011", "770022"})
        # 770011: Title had single-class 025 "animal lover", but shirt only prints "POSSUM TRASH CLUB"
        merged_clean = design_tm_screening.merge_title_and_design_tm(
            {
                "tm": "LIVE",
                "tmMatches": [
                    {
                        "markText": "animal lover",
                        "serialNumber": "87654321",
                        "liveStatus": "LIVE",
                        "severity": "conflict",
                        "category": "uspto_wordmark",
                        "isHardIp": False,
                    }
                ],
            },
            design_check=None,
            has_extracted_design=False,
            mockup_check=m_map["770011"],
        )
        assert merged_clean["tm"] == "no_match"
        assert merged_clean["tmDecision"] == "safe_scrub_seo"
        assert merged_clean["tmScrubTerms"] == ["animal lover"]
        assert merged_clean["tmVisualStage"] == "mockup_triage"

        # 770022: Title was no_match, Mockup Triage caught LOTR -> excluded from missing_eligible_query!
        # 770011: Title had single-class 025 "animal lover", Mockup Triage cleared as no_match -> rescued into missing_eligible_query!
        eligible_candidates = [
            r.listing_key for r in db.scalars(extraction.missing_eligible_query(tenant)).all()
        ]
        assert "770011" in eligible_candidates
        assert "770022" not in eligible_candidates

        # And SMS rejection on 770022 auto-learns "the lord of the rings" into Closed-Loop IP Memory!
        learned = sync_sms_dropped_to_ip_memory(db, tenant, {"770022": "R-638"})
        db.commit()
        assert learned >= 1
        assert "the lord of the rings" in get_tenant_ip_rules(db, tenant)
