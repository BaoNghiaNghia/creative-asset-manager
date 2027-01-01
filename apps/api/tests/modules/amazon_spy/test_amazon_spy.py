import os
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base, get_db
from app.main import create_app
from app.modules.amazon_spy import model as _amazon_models  # noqa: F401
from app.modules.amazon_spy.model import AmazonSpyAgent, AmazonSpyPicked
from app.modules.amazon_spy.redesign_bridge import (
    asin_to_redesign_key,
    redesign_key_to_asin,
)
from app.modules.amazon_spy.service import (
    verified_amazon_image_url,
    verified_amazon_product_url,
)
from app.modules.auth_persistence.model import TenantModel, UserModel
from app.modules.auth_persistence.tenant_membership import TenantMembershipService
from app.modules.authorization.navigation_scope import (
    NAVIGATION_MODULES,
    navigation_for_api_path,
)
from fastapi import Request
from app.modules.authorization.principal import CurrentPrincipal, _require_navigation_access, require_authenticated_principal
from app.modules.branding_dna import evidence_model as _brand_snapshot_models  # noqa: F401
from app.modules.etsy_spy import picked_fleet
from app.modules.etsy_spy.extraction import (
    EXTRACTION_JOB_TYPE,
    eligible_available_count,
    enqueue_next_eligible,
)
from app.modules.etsy_spy.service import verified_image_url
from app.modules.processing.model import ProcessingJobModel


class AmazonSpyModuleTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.SessionLocal = sessionmaker(self.engine, class_=Session, expire_on_commit=False)
        self.db = self.SessionLocal()

        membership = TenantMembershipService(self.db)
        self.tenant_a = membership.create_tenant(name="Tenant A", slug="amz-tenant-a")
        self.tenant_b = membership.create_tenant(name="Tenant B", slug="amz-tenant-b")
        self.user_a = UserModel(primary_email="ops-a@sample.test", status="active")
        self.user_b = UserModel(primary_email="ops-b@sample.test", status="active")
        self.db.add_all([self.user_a, self.user_b])
        self.db.flush()
        self.member_a = membership.add_member(tenant_id=self.tenant_a.id, user_id=self.user_a.id)
        self.member_b = membership.add_member(tenant_id=self.tenant_b.id, user_id=self.user_b.id)
        self.db.commit()

        self.active_principal = CurrentPrincipal(
            user_id=self.user_a.id,
            active_tenant_id=self.tenant_a.id,
            membership_id=self.member_a.id,
            external_identity=None,
            effective_roles=frozenset({"tenant_admin"}),
            effective_permissions=frozenset({"etsy_spy.read", "etsy_spy.manage"}),
            platform_admin=False,
            session_id="test-session-a",
            authorization_source="tenant_rbac",
            navigation_modules=None,
        )

        self.app = create_app()

        def _override_db():
            with self.SessionLocal() as s:
                yield s

        self.app.dependency_overrides[get_db] = _override_db
        def _override_principal(request: Request):
            _require_navigation_access(self.active_principal, request.url.path)
            return self.active_principal
        self.app.dependency_overrides[require_authenticated_principal] = _override_principal
        self.client = TestClient(self.app, base_url="http://testserver")

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_non_pod_shirt_accessories_and_plain_garments_excluded_from_eligible(self):
        from app.modules.amazon_spy.eligibility import classify_amazon_listing

        non_pod_titles = [
            "Shirt Stays For Men, Shirt Stays For Police And Military, Elastic Non slip and Durable Shirt Stay For Men",
            "Mens Shirt Stays Upgrade Adjustable Elastic Garter Military Shirts Holder with Non-slip Locking Clamps",
            "Shirt Stay for Men, Elastic Adjustable Men Shirt Garters with Anti-slip Locking Clamps Keep Shirt Tucked In",
            "Y-Style Shirt Stays For Men with Non-Slip Locking Clamps and Adjustable Elastic Straps",
            "Mens Classic Stainless Steel Initial Cufflinks 26 Alphabet Initial Letter Cufflinks Business Wedding Shirts A-Z",
            "Shirt Collar Support System set with 3 adjustable, 10 premium Collar Stays & a Durable tin Travel EDC Box Black",
            "Men’s Sweatshirts Long Sleeve Pullover Patchwork Plaid Jacquard Hoodie Casual Drawstring Hoody Top",
            "Trendy Queen Womens Square Neck Long Sleeve Shirts Cute Fall Fitted Tops",
            "Square Neck Shirt for Women - Long Sleeve Going Out Tops Double Lined Tight Crop T Shirt Slim Fit",
            "Womens Long Sleeve Shirts Tight Going Out Tops Basic Fall Clothes",
            "Travel Hoodie with Built-In Eye Mask Airplane Sweatshirt",
        ]
        for bad_title in non_pod_titles:
            bucket, reason = classify_amazon_listing(
                title=bad_title,
                brand_name="GenericBrand",
                bought_past_month=500,
                item_reviews=350,
                bsr_clothing=15000,
                has_image=True,
                image_url="https://m.media-amazon.com/images/I/71sample._AC_SL1500_.jpg",
            )
            self.assertEqual(bucket, "observed", f"Expected observed for {bad_title!r}, got {bucket} ({reason})")

        pod_titles = [
            "Professional Crop Duster - Farting Funny Fart Joke T Shirt for Men",
            "Some People Just Need A Hug - Brazilian Jiu Jitsu MMA BJJ T-Shirt",
            "Salted Butter Sweatshirt & Hoodie, Funny Butter Shirt",
        ]
        for good_title in pod_titles:
            bucket, reason = classify_amazon_listing(
                title=good_title,
                brand_name="Crazy Dog T-Shirts",
                bought_past_month=400,
                item_reviews=250,
                bsr_clothing=25000,
                has_image=True,
                image_url="https://m.media-amazon.com/images/I/71sample._AC_SL1500_.jpg",
            )
            self.assertEqual(bucket, "eligible", f"Expected eligible for {good_title!r}, got {bucket} ({reason})")

    def test_bijective_asin_redesign_key_mapping(self):
        for asin in ("0000000000", "B0B9ZFL74C", "B0D9XYZ123", "ZZZZZZZZZZ"):
            rkey = asin_to_redesign_key(asin)
            self.assertEqual(len(rkey), 18)
            self.assertTrue(rkey.isdigit())
            self.assertTrue(rkey.startswith("98"))
            self.assertEqual(redesign_key_to_asin(rkey), asin)

        with self.assertRaises(ValueError):
            asin_to_redesign_key("INVALID")
        self.assertIsNone(redesign_key_to_asin("4562780352"))
        self.assertIsNone(redesign_key_to_asin("989999999999999999"))

    def test_strict_amazon_cdn_and_ssrf_url_validation(self):
        good = "https://m.media-amazon.com/images/I/71+daughter._AC_SL1500_.jpg"
        self.assertEqual(verified_amazon_image_url(good, strict=True), good)
        self.assertEqual(verified_image_url(good), good)

        bad_urls = [
            "http://m.media-amazon.com/images/I/71daughter._AC_SL1500_.jpg",
            "https://m.media-amazon.com.evil.test/images/I/71daughter.jpg",
            "https://m.media-amazon.com/other/71daughter.jpg",
            "https://m.media-amazon.com/images/I/71daughter.jpg?sig=secret",
            "https://user:pass@m.media-amazon.com/images/I/71daughter.jpg",
            "https://m.media-amazon.com:8443/images/I/71daughter.jpg",
            "https://169.254.169.254/latest/meta-data",
        ]
        for bad in bad_urls:
            self.assertIsNone(verified_amazon_image_url(bad, strict=False))
            self.assertIsNone(verified_image_url(bad))

        self.assertEqual(
            verified_amazon_product_url("https://www.amazon.com/dp/B0B9ZFL74C"),
            "https://www.amazon.com/dp/B0B9ZFL74C",
        )

    def test_sync_inventory_tenant_isolation_and_picked_only_redesign(self):
        with tempfile.TemporaryDirectory() as tmp_storage:
            env_overrides = {
                "CAM_ETSY_EXTRACTION_WORKER_ENABLED": "1",
                "CAM_ETSY_ELIGIBLE_EXTRACTION_ENABLED": "1",
                "CAM_ETSY_EXTRACTION_STORAGE_ROOT": tmp_storage,
            }
            with patch.dict(os.environ, env_overrides, clear=False):
                # 1. Pair Windows Amazon Spy Scout Agent
                pair_res = self.client.post("/api/v1/amazon-spy/agents", json={"name": "DESKTOP-DV7AHB9"})
                self.assertEqual(pair_res.status_code, 201)
                paired = pair_res.json()
                agent_id = paired["agent_id"]
                raw_token = paired["token"]

                with self.SessionLocal() as s:
                    stored_agent = s.get(AmazonSpyAgent, agent_id)
                    self.assertIsNotNone(stored_agent)
                    self.assertNotEqual(stored_agent.token_hash, raw_token)

                # Reject invalid bearer token
                bad_hb = self.client.post(
                    f"/api/v1/amazon-spy/agents/{agent_id}/heartbeat",
                    headers={"Authorization": "Bearer wrong_token_value_12345678901234567890"},
                    json={"marketplace": "amazon"},
                )
                self.assertEqual(bad_hb.status_code, 401)

                auth_headers = {"Authorization": f"Bearer {raw_token}"}

                # 2. Heartbeat & Blacklist pull
                hb_res = self.client.post(
                    f"/api/v1/amazon-spy/agents/{agent_id}/heartbeat",
                    headers=auth_headers,
                    json={
                        "marketplace": "amazon",
                        "machine_label": "DESKTOP-DV7AHB9",
                        "local_api_version": "cam-amazon-spy-v3",
                        "extension_version": "1.0.0",
                    },
                )
                self.assertEqual(hb_res.status_code, 200)

                # 3. Reject SSRF image URL in sync payload
                ssrf_sync = self.client.post(
                    f"/api/v1/amazon-spy/agents/{agent_id}/sync",
                    headers=auth_headers,
                    json={
                        "schema_version": 1,
                        "marketplace": "amazon",
                        "batch_id": "batch-ssrf",
                        "records": {
                            "listings": [
                                {
                                    "listingKey": "B0SSRF1234",
                                    "pageTitle": "Bad Shirt",
                                    "fullImageUrl": "https://evil.example.com/images/I/bad.jpg",
                                }
                            ]
                        },
                    },
                )
                self.assertEqual(ssrf_sync.status_code, 422)

                # 4. Valid Eligible V3 sync batch
                sync_payload = {
                    "schema_version": 1,
                    "marketplace": "amazon",
                    "batch_id": "batch-001",
                    "cursor": "2026-12-27T14:00:00Z",
                    "records": {
                        "sessions": [
                            {
                                "sessionId": "amz-sess-1",
                                "mode": "tree",
                                "status": "running",
                                "phase": "pdp_enrichment",
                                "deliveryZip": "10001",
                                "revision": 5,
                            }
                        ],
                        "keywords": [
                            {
                                "sessionId": "amz-sess-1",
                                "id": "kw-1",
                                "keyword": "funny dad shirt",
                                "occasionLane": "fathers_day",
                                "sourceKind": "seed",
                                "status": "done",
                                "priority": 90,
                            }
                        ],
                        "listings": [
                            {
                                "listingKey": "B0B9ZFL74C",
                                "representativeAsin": "B0B9ZLDRKS",
                                "sessionId": "amz-sess-1",
                                "keyword": "funny dad shirt",
                                "sourceKind": "search",
                                "pageTitle": "Awesome Like My Daughter Funny Dad T-Shirt",
                                "designPhrase": "Awesome Like My Daughter",
                                "apparelType": "T-Shirt",
                                "fulfillmentClass": "MERCH_ON_DEMAND",
                                "brandName": "Funny Dad Tees",
                                "url": "https://www.amazon.com/dp/B0B9ZLDRKS",
                                "fullImageUrl": "https://m.media-amazon.com/images/I/71daughter._AC_SL1500_.jpg",
                                "thumbnailUrl": "https://m.media-amazon.com/images/I/71daughter._AC_UL480_.jpg",
                                "priceUsd": 19.99,
                                "boughtPastMonth": 6000,
                                "itemReviews": 1347,
                                "bsrClothing": 313,
                                "daysOnMarket": 120,
                                "demandScore": 96,
                                "qualificationBucket": "eligible",
                                "eligibilityGate": "merch_bsr_proven",
                                "occasionLane": "evergreen",
                                "scoreReasons": ["6,000+ bought/mo", "BSR #313"],
                                "keywordSms": ["funny dad shirt", "awesome like my daughter shirt"],
                            },
                            {
                                "listingKey": "B0FBA33344",
                                "representativeAsin": "B0FBA33344",
                                "sessionId": "amz-sess-1",
                                "keyword": "funny dad shirt",
                                "sourceKind": "shop",
                                "pageTitle": "Retro Grill Master Dad T-Shirt",
                                "designPhrase": "Retro Grill Master",
                                "apparelType": "T-Shirt",
                                "fulfillmentClass": "FBA_3P",
                                "brandName": "GrillBrand",
                                "url": "https://www.amazon.com/dp/B0FBA33344",
                                "fullImageUrl": "https://m.media-amazon.com/images/I/71grill._AC_SL1500_.jpg",
                                "thumbnailUrl": "https://m.media-amazon.com/images/I/71grill._AC_UL480_.jpg",
                                "priceUsd": 21.99,
                                "boughtPastMonth": 400,
                                "itemReviews": 215,
                                "bsrClothing": 42000,
                                "daysOnMarket": 45,
                                "demandScore": 84,
                                "qualificationBucket": "eligible",
                                "occasionLane": "fathers_day",
                            },
                        ],
                        "trademarks": [],
                    },
                }
                sync_res = self.client.post(
                    f"/api/v1/amazon-spy/agents/{agent_id}/sync",
                    headers=auth_headers,
                    json=sync_payload,
                )
                self.assertEqual(sync_res.status_code, 200)
                self.assertEqual(sync_res.json()["rows"], 4)

                # Idempotent replay
                replay_res = self.client.post(
                    f"/api/v1/amazon-spy/agents/{agent_id}/sync",
                    headers=auth_headers,
                    json=sync_payload,
                )
                self.assertEqual(replay_res.status_code, 200)
                self.assertTrue(replay_res.json().get("duplicate"))

                # 5. Unpicked Amazon Eligible listings are discoverable on-demand by Eligible auto-extraction
                with self.SessionLocal() as s:
                    self.assertEqual(eligible_available_count(s, self.tenant_a.id), 2)
                    jobs = list(
                        s.scalars(
                            select(ProcessingJobModel).where(
                                ProcessingJobModel.tenant_id == self.tenant_a.id,
                                ProcessingJobModel.job_type == EXTRACTION_JOB_TYPE,
                            )
                        )
                    )
                    self.assertEqual(len(jobs), 0)

                # Summary & Eligible listings check
                sum_res = self.client.get("/api/v1/amazon-spy/summary")
                self.assertEqual(sum_res.status_code, 200)
                summary = sum_res.json()
                self.assertEqual(summary["source_status"], "online")
                self.assertEqual(summary["eligible"], 2)
                self.assertEqual(summary["merch_count"], 1)
                self.assertEqual(summary["pod_3p_count"], 1)
                self.assertEqual(summary["picked"], 0)

                # Unified Eligible listings (/api/v1/etsy-spy) immediately surfaces Amazon items
                # while keeping Etsy-only filter (?marketplace=etsy) isolated and 0 auto-extractions!
                etsy_only_sum = self.client.get("/api/v1/etsy-spy/summary?marketplace=etsy")
                self.assertEqual(etsy_only_sum.status_code, 200)
                self.assertEqual(etsy_only_sum.json()["listings"], 0)
                self.assertEqual(etsy_only_sum.json()["picked"], 0)

                unified_sum = self.client.get("/api/v1/etsy-spy/summary")
                self.assertEqual(unified_sum.status_code, 200)
                self.assertEqual(unified_sum.json()["listings"], 2)
                self.assertEqual(unified_sum.json()["marketplace_counts"], {"all": 2, "etsy": 0, "amazon": 2})

                unified_list = self.client.get("/api/v1/etsy-spy/listings?pick_state=eligible")
                self.assertEqual(unified_list.status_code, 200)
                self.assertEqual(unified_list.json()["total"], 2)
                self.assertEqual({it["marketplace"] for it in unified_list.json()["items"]}, {"amazon"})
                self.assertEqual({it["amazonAsin"] for it in unified_list.json()["items"]}, {"B0B9ZFL74C", "B0FBA33344"})

                etsy_only_list = self.client.get("/api/v1/etsy-spy/listings?pick_state=eligible&marketplace=etsy")
                self.assertEqual(etsy_only_list.status_code, 200)
                self.assertEqual(etsy_only_list.json()["total"], 0)

                # 6. Tenant B isolation check
                self.active_principal = CurrentPrincipal(
                    user_id=self.user_b.id,
                    active_tenant_id=self.tenant_b.id,
                    membership_id=self.member_b.id,
                    external_identity=None,
                    effective_roles=frozenset({"tenant_admin"}),
                    effective_permissions=frozenset({"etsy_spy.read", "etsy_spy.manage"}),
                    platform_admin=False,
                    session_id="test-session-b",
                    authorization_source="tenant_rbac",
                    navigation_modules=None,
                )
                b_list = self.client.get("/api/v1/amazon-spy/listings")
                self.assertEqual(b_list.status_code, 200)
                self.assertEqual(b_list.json()["total"], 0)
                b_pick = self.client.put(
                    "/api/v1/amazon-spy/listings/B0B9ZFL74C/pick",
                    json={"picked": True},
                )
                self.assertEqual(b_pick.status_code, 404)

                # Switch back to Tenant A
                self.active_principal = CurrentPrincipal(
                    user_id=self.user_a.id,
                    active_tenant_id=self.tenant_a.id,
                    membership_id=self.member_a.id,
                    external_identity=None,
                    effective_roles=frozenset({"tenant_admin"}),
                    effective_permissions=frozenset({"etsy_spy.read", "etsy_spy.manage"}),
                    platform_admin=False,
                    session_id="test-session-a",
                    authorization_source="tenant_rbac",
                    navigation_modules=None,
                )

                # 7. Pick triggers AI Redesign job ONLY for the Picked ASIN!
                pick_res = self.client.put(
                    "/api/v1/amazon-spy/listings/B0B9ZFL74C/pick",
                    json={"picked": True},
                )
                self.assertEqual(pick_res.status_code, 200)
                self.assertTrue(pick_res.json()["redesignQueued"])

                expected_rkey = asin_to_redesign_key("B0B9ZFL74C")
                with self.SessionLocal() as s:
                    jobs = list(
                        s.scalars(
                            select(ProcessingJobModel).where(
                                ProcessingJobModel.tenant_id == self.tenant_a.id,
                                ProcessingJobModel.job_type == EXTRACTION_JOB_TYPE,
                            )
                        )
                    )
                    self.assertEqual(len(jobs), 1)
                    self.assertEqual(jobs[0].entity_id, expected_rkey)
                    self.assertEqual(
                        jobs[0].payload_json["source"]["url"],
                        "https://m.media-amazon.com/images/I/71daughter._AC_SL1500_.jpg",
                    )
                    self.assertEqual(jobs[0].payload_json["source_scope"], "picked")

                    # Picked Fleet bridge resolves title & source
                    v_listing = picked_fleet.latest_listing(s, self.tenant_a.id, expected_rkey)
                    self.assertIsNotNone(v_listing)
                    self.assertIn("Awesome Like My Daughter", v_listing.title)
                    titles = picked_fleet.catalog_titles(s, self.tenant_a.id, {expected_rkey})
                    self.assertIn("Awesome Like My Daughter", titles[expected_rkey])

                # Picked tab shows extraction queued; Etsy Spy Picked count STILL 0!
                picked_tab = self.client.get("/api/v1/amazon-spy/listings?state=picked")
                self.assertEqual(picked_tab.status_code, 200)
                self.assertEqual(picked_tab.json()["total"], 1)
                p_item = picked_tab.json()["items"][0]
                self.assertEqual(p_item["listingKey"], "B0B9ZFL74C")
                self.assertEqual(p_item["redesignListingKey"], expected_rkey)
                self.assertEqual(p_item["extraction"]["job_status"], "pending")

                etsy_only_after = self.client.get("/api/v1/etsy-spy/summary?marketplace=etsy")
                self.assertEqual(etsy_only_after.json()["picked"], 0)
                unified_sum_after = self.client.get("/api/v1/etsy-spy/summary")
                self.assertEqual(unified_sum_after.json()["picked"], 1)
                self.assertEqual(unified_sum_after.json()["listings"], 1)
                unified_picked = self.client.get("/api/v1/etsy-spy/listings?pick_state=picked")
                self.assertEqual(unified_picked.status_code, 200)
                self.assertEqual(unified_picked.json()["total"], 1)
                self.assertEqual(unified_picked.json()["items"][0]["amazonAsin"], "B0B9ZFL74C")
                self.assertEqual(unified_picked.json()["items"][0]["listingKey"], expected_rkey)

                # Test unified observed-days, observed-day-groups, Later & Pick via /api/v1/etsy-spy
                obs_days = self.client.get("/api/v1/etsy-spy/listings/observed-days?pick_state=eligible&day_count=7")
                self.assertEqual(obs_days.status_code, 200)
                obs_groups = self.client.get("/api/v1/etsy-spy/listings/observed-day-groups?day=all&pick_state=eligible")
                self.assertEqual(obs_groups.status_code, 200)
                self.assertEqual(obs_groups.json()["total"], 1)

                rkey_2 = asin_to_redesign_key("B0FBA33344")
                later_via_unified = self.client.put(
                    f"/api/v1/etsy-spy/listings/{rkey_2}/later",
                    json={"later": True},
                )
                self.assertEqual(later_via_unified.status_code, 200)
                self.assertTrue(later_via_unified.json()["later"])
                later_list = self.client.get("/api/v1/etsy-spy/listings?pick_state=later")
                self.assertEqual(later_list.status_code, 200)
                self.assertEqual(later_list.json()["total"], 1)
                self.assertEqual(later_list.json()["items"][0]["amazonAsin"], "B0FBA33344")
                unlater_via_unified = self.client.put(
                    f"/api/v1/etsy-spy/listings/{rkey_2}/later",
                    json={"later": False},
                )
                self.assertEqual(unlater_via_unified.status_code, 200)
                self.assertFalse(unlater_via_unified.json()["later"])

                # 8. Inventory reconciliation retires unpicked B0FBA33344 while keeping Picked B0B9ZFL74C
                inv_res = self.client.post(
                    f"/api/v1/amazon-spy/agents/{agent_id}/listing-inventory",
                    headers=auth_headers,
                    json={
                        "schema_version": 1,
                        "marketplace": "amazon",
                        "snapshot_at": "2026-12-27T14:05:00Z",
                        "listings": [
                            {
                                "marketplace": "amazon",
                                "sessionId": "amz-sess-1",
                                "keyword": "funny dad shirt",
                                "sourceKind": "search",
                                "listingKey": "B0B9ZFL74C",
                            }
                        ],
                    },
                )
                self.assertEqual(inv_res.status_code, 200)
                self.assertEqual(inv_res.json()["retired"], 1)

                # 9. Unpick cancels pending extraction cleanly
                unpick_res = self.client.put(
                    "/api/v1/amazon-spy/listings/B0B9ZFL74C/pick",
                    json={"picked": False},
                )
                self.assertEqual(unpick_res.status_code, 200)
                with self.SessionLocal() as s:
                    self.assertIsNone(s.get(AmazonSpyPicked, (self.tenant_a.id, "B0B9ZFL74C")))
                    job = s.scalar(
                        select(ProcessingJobModel).where(
                            ProcessingJobModel.tenant_id == self.tenant_a.id,
                            ProcessingJobModel.entity_id == expected_rkey,
                        )
                    )
                    self.assertTrue(job.cancellation_requested)

    def test_navigation_scope_unifies_amazon_spy_under_tiktok_spy_grant(self):
        self.assertEqual(navigation_for_api_path("/api/v1/amazon-spy/summary"), "etsy-spy")
        self.assertNotIn("amazon-spy", NAVIGATION_MODULES)

        # Scoped to Tiktok Spy ("etsy-spy") -> 200 on BOTH amazon-spy and etsy-spy APIs
        self.active_principal = CurrentPrincipal(
            user_id=self.user_a.id,
            active_tenant_id=self.tenant_a.id,
            membership_id=self.member_a.id,
            external_identity=None,
            effective_roles=frozenset({"operator"}),
            effective_permissions=frozenset({"etsy_spy.read", "etsy_spy.manage"}),
            platform_admin=False,
            session_id="scoped-tiktok-spy",
            authorization_source="tenant_rbac",
            navigation_modules=frozenset({"etsy-spy"}),
        )
        allowed_amz = self.client.get("/api/v1/amazon-spy/summary")
        self.assertEqual(allowed_amz.status_code, 200)
        allowed_etsy = self.client.get("/api/v1/etsy-spy/summary")
        self.assertEqual(allowed_etsy.status_code, 200)

        # Scoped to an unrelated module -> 403 on amazon-spy even if permission keys exist
        self.active_principal = CurrentPrincipal(
            user_id=self.user_a.id,
            active_tenant_id=self.tenant_a.id,
            membership_id=self.member_a.id,
            external_identity=None,
            effective_roles=frozenset({"operator"}),
            effective_permissions=frozenset({"etsy_spy.read", "etsy_spy.manage"}),
            platform_admin=False,
            session_id="scoped-other",
            authorization_source="tenant_rbac",
            navigation_modules=frozenset({"tiktokshop"}),
        )
        denied = self.client.get("/api/v1/amazon-spy/summary")
        self.assertEqual(denied.status_code, 403)

    def test_mixed_10_digit_etsy_and_amazon_pick_routing(self):
        from datetime import datetime, timezone
        from app.modules.amazon_spy.model import AmazonSpyListing
        from app.modules.etsy_spy.model import EtsySpyAgent, EtsySpyListing, EtsySpyPicked

        now = datetime(2026, 12, 27, 15, 0, tzinfo=timezone.utc)
        with self.SessionLocal() as s:
            e_agent = EtsySpyAgent(
                tenant_id=self.tenant_a.id,
                name="Etsy Scout",
                token_hash="hash-etsy-1",
                active=True,
                created_at=now,
            )
            a_agent = AmazonSpyAgent(
                tenant_id=self.tenant_a.id,
                name="Amazon Scout",
                token_hash="hash-amz-1",
                active=True,
                created_at=now,
            )
            s.add_all([e_agent, a_agent])
            s.flush()
            s.add(
                EtsySpyListing(
                    tenant_id=self.tenant_a.id,
                    agent_id=e_agent.id,
                    source_session_id="es-1",
                    keyword="retro cat shirt",
                    source_kind="search",
                    listing_key="1849201234",
                    title="Retro Cat Graphic Shirt",
                    url="https://www.etsy.com/listing/1849201234/retro-cat",
                    views24h=45,
                    has_search=True,
                    search_badge="Bestseller",
                    badge="Bestseller",
                    in_carts=20,
                    item_reviews=80,
                    demand_score=77.0,
                    is_current=True,
                    observed_at=now,
                    metadata_json={"thumbnailUrl": "https://i.etsystatic.com/12345/r/il/abcdef/1234567890/il_794xN.1234567890_abcd.jpg", "fullImageUrl": "https://i.etsystatic.com/12345/r/il/abcdef/1234567890/il_fullxfull.1234567890_abcd.jpg"},
                )
            )
            s.add(
                AmazonSpyListing(
                    tenant_id=self.tenant_a.id,
                    agent_id=a_agent.id,
                    source_session_id="as-1",
                    keyword="retro dog shirt",
                    source_kind="search",
                    listing_key="B0CATDOG99",
                    representative_asin="B0CHILD999",
                    title="Funny Retro Dog T-Shirt",
                    design_phrase="Funny Retro Dog",
                    fulfillment_class="MERCH_ON_DEMAND",
                    qualification_bucket="eligible",
                    url="https://www.amazon.com/dp/B0CHILD999",
                    thumbnail_url="https://m.media-amazon.com/images/I/71dog._AC_UL640_.jpg",
                    full_image_url="https://m.media-amazon.com/images/I/71dog._AC_SL1500_.jpg",
                    bought_past_month=300,
                    bsr_clothing=42000,
                    item_reviews=155,
                    demand_score=88.0,
                    tm_risk="clear",
                    is_current=True,
                    observed_at=now,
                    metadata_json={},
                )
            )
            s.commit()

        # Combined summary & marketplace filters
        all_sum = self.client.get("/api/v1/etsy-spy/summary")
        self.assertEqual(all_sum.status_code, 200)
        self.assertEqual(all_sum.json()["marketplace_counts"], {"all": 2, "etsy": 1, "amazon": 1})

        all_rows = self.client.get("/api/v1/etsy-spy/listings?pick_state=eligible")
        self.assertEqual(all_rows.status_code, 200)
        self.assertEqual(all_rows.json()["total"], 2)
        self.assertEqual({r["marketplace"] for r in all_rows.json()["items"]}, {"etsy", "amazon"})

        # 10-digit numeric Etsy listing ID must route to EtsySpyPicked, NOT Amazon!
        pick_etsy = self.client.put("/api/v1/etsy-spy/listings/1849201234/pick", json={"picked": True})
        self.assertEqual(pick_etsy.status_code, 200)
        with self.SessionLocal() as s:
            self.assertIsNotNone(s.get(EtsySpyPicked, (self.tenant_a.id, "1849201234")))
            self.assertIsNone(s.get(AmazonSpyPicked, (self.tenant_a.id, "1849201234")))

        # Picking Amazon via unified redesign key routes to AmazonSpyPicked + EtsySpyPicked bridge
        amz_rkey = asin_to_redesign_key("B0CATDOG99")
        pick_amz = self.client.put(f"/api/v1/etsy-spy/listings/{amz_rkey}/pick", json={"picked": True})
        self.assertEqual(pick_amz.status_code, 200)
        with self.SessionLocal() as s:
            self.assertIsNotNone(s.get(AmazonSpyPicked, (self.tenant_a.id, "B0CATDOG99")))
            self.assertIsNotNone(s.get(EtsySpyPicked, (self.tenant_a.id, amz_rkey)))

        # The redesign row exists for extraction only. Count the Amazon pick
        # once in All, and never as Etsy activity, across the 06:00 VN cutoff.
        from datetime import timedelta
        from app.modules.etsy_spy.router import _observed_day_bounds, scout_day

        start, _ = _observed_day_bounds(scout_day(datetime.now(timezone.utc)))
        with self.SessionLocal() as s:
            s.get(EtsySpyPicked, (self.tenant_a.id, "1849201234")).picked_at = start
            before = start - timedelta(seconds=1)
            s.get(AmazonSpyPicked, (self.tenant_a.id, "B0CATDOG99")).picked_at = before
            s.get(EtsySpyPicked, (self.tenant_a.id, amz_rkey)).picked_at = before
            s.add(EtsySpyPicked(tenant_id=self.tenant_b.id, listing_key="1849201234", picked_at=before))
            s.commit()

        def day_counts(marketplace, state):
            response = self.client.get("/api/v1/etsy-spy/listings/observed-days", params={
                "pick_state": state, "marketplace": marketplace, "day_count": 28,
            })
            self.assertEqual(response.status_code, 200)
            field = "pickedCount" if state == "eligible" else "count"
            return [row[field] for row in response.json()["items"]]

        for market, first_two in (("all", [1, 1]), ("etsy", [1, 0]), ("amazon", [0, 1])):
            with self.subTest(marketplace=market):
                expected = first_two + [0] * 26
                self.assertEqual(day_counts(market, "picked"), expected)
                self.assertEqual(day_counts(market, "eligible"), expected)

    def test_amazon_rating_or_bought_100_eligibility_gate_and_first_image_projection(self):
        pair_res = self.client.post("/api/v1/amazon-spy/agents", json={"name": "Gate-Scout"})
        self.assertEqual(pair_res.status_code, 201)
        agent_id = pair_res.json()["agent_id"]
        token = pair_res.json()["token"]
        headers = {"Authorization": f"Bearer {token}"}

        sync_res = self.client.post(
            f"/api/v1/amazon-spy/agents/{agent_id}/sync",
            headers=headers,
            json={
                "schema_version": 1,
                "marketplace": "amazon",
                "batch_id": "batch-gate-100",
                "records": {
                    "listings": [
                        {
                            "listingKey": "B0LOWPROOF",
                            "pageTitle": "Low Proof Funny Cat Shirt",
                            "fulfillmentClass": "MERCH_ON_DEMAND",
                            "boughtPastMonth": 50,
                            "itemReviews": 100,
                            "imageUrls": [
                                "https://m.media-amazon.com/images/I/71low._AC_SL1500_.jpg"
                            ],
                        },
                        {
                            "listingKey": "B0REV101OK",
                            "representativeAsin": "B0REV101CH",
                            "pageTitle": "High Rating Retro Goose Shirt",
                            "fulfillmentClass": "MERCH_ON_DEMAND",
                            "boughtPastMonth": 100,
                            "itemReviews": 101,
                            "imageUrls": [
                                "https://m.media-amazon.com/images/I/71firstHero._AC_UF1000,1000_QL80_.jpg",
                                "https://m.media-amazon.com/images/I/71secondChart._AC_SL1500_.jpg",
                            ],
                        },
                        {
                            "listingKey": "B0MERCHCLA",
                            "pageTitle": "Silly Goose Valentine Teacher T-Shirt",
                            "fulfillmentClass": "MERCH_ON_DEMAND",
                            "boughtPastMonth": 300,
                            "itemReviews": 215,
                            "observedAt": "2026-12-28T06:00:00Z",
                            "fullImageUrl": "https://m.media-amazon.com/images/I/B1pppR4gVKL._CLa%7C2140%2C2000%7C81kWK%2B5HQaL.png%7C0%2C0%2C2140%2C2000%2B0.0%2C0.0%2C2140.0%2C2000.0_AC_SL1500_.png",
                        },
                        {
                            "listingKey": "B0REVONLY1",
                            "pageTitle": "Reviews Only No Bought Shirt",
                            "fulfillmentClass": "MERCH_ON_DEMAND",
                            "boughtPastMonth": None,
                            "itemReviews": 500,
                            "fullImageUrl": "https://m.media-amazon.com/images/I/71revonly._AC_SL1500_.jpg",
                        },
                        {
                            "listingKey": "B0BUYONLY1",
                            "pageTitle": "Fast Mover Low Reviews Valentine Bow Sweatshirt",
                            "fulfillmentClass": "FBA_3P",
                            "boughtPastMonth": 100,
                            "itemReviews": 14,
                            "observedAt": "2026-12-28T06:00:00Z",
                            "fullImageUrl": "https://m.media-amazon.com/images/I/71fast._AC_SL1500_.jpg",
                        },
                        {
                            "listingKey": "B0BLANKIMG",
                            "pageTitle": "Gamesolotl Axolotl Gamer Anime Gifts Kawaii Boys Girls T-Shirt Small",
                            "fulfillmentClass": "MERCH_ON_DEMAND",
                            "boughtPastMonth": 200,
                            "itemReviews": 180,
                            "fullImageUrl": "https://m.media-amazon.com/images/I/B1pppR4gVKL._AC_SL1500_.png",
                        },
                        {
                            "listingKey": "B03DAOP001",
                            "pageTitle": "Men's 3D Printed Hoodie All Over Print Graphic Sweatshirt",
                            "fulfillmentClass": "FBA_3P",
                            "boughtPastMonth": 300,
                            "itemReviews": 168,
                            "fullImageUrl": "https://m.media-amazon.com/images/I/71nMeVRswtL._AC_SL1500_.jpg",
                        },
                        {
                            "listingKey": "B0JERSEY01",
                            "pageTitle": "American Football Jerseys for Men Unisex Replica Plain Workout Sport Game Shirts Casual Outwear",
                            "fulfillmentClass": "FBA_3P",
                            "boughtPastMonth": 300,
                            "itemReviews": 348,
                            "fullImageUrl": "https://m.media-amazon.com/images/I/715YaASD7uL._AC_SL1500_.jpg",
                        },
                        {
                            "listingKey": "B0COLLAR01",
                            "pageTitle": "Men's Casual Sweatshirt Pullover Sweater Casual Long Sleeve Stand Collar Quarter Button Sweaters",
                            "fulfillmentClass": "FBA_3P",
                            "boughtPastMonth": 1000,
                            "itemReviews": 2167,
                            "fullImageUrl": "https://m.media-amazon.com/images/I/71collar._AC_SL1500_.jpg",
                        },
                        {
                            "listingKey": "B0TODDLER1",
                            "pageTitle": "Toddler Baby Girls Sweatshirts Crewneck Pullover Long Sleeve Shirts Tops Girl Fall Winter Clothes 2-8T",
                            "fulfillmentClass": "FBA_3P",
                            "boughtPastMonth": 200,
                            "itemReviews": 1058,
                            "fullImageUrl": "https://m.media-amazon.com/images/I/71toddler._AC_SL1500_.jpg",
                        },
                        {
                            "listingKey": "B0ACIDWSH1",
                            "pageTitle": "Men Oversized Acid Wash Hoodie Vintage Heavyweight Cotton Top",
                            "fulfillmentClass": "FBA_3P",
                            "boughtPastMonth": 400,
                            "itemReviews": 149,
                            "fullImageUrl": "https://m.media-amazon.com/images/I/91QsQtAHFJL._AC_SL1500_.jpg",
                        },
                        {
                            "listingKey": "B0NONPOD01",
                            "pageTitle": "Men's Hawaiian Button Up Shirt with Chest Pocket, Beach Top",
                            "fulfillmentClass": "FBA_3P",
                            "boughtPastMonth": 200,
                            "itemReviews": 310,
                            "bsrClothing": 35000,
                            "observedAt": "2026-12-28T06:00:00Z",
                            "fullImageUrl": "https://m.media-amazon.com/images/I/71hawaii._AC_SL1500_.jpg",
                        },
                        {
                            "listingKey": "B0PLAIN001",
                            "pageTitle": "Womens Casual Hoodies Long Sleeve Sweatshirt Drawstring Hooded Pullover Top",
                            "fulfillmentClass": "FBA_3P",
                            "boughtPastMonth": 100,
                            "itemReviews": 2734,
                            "bsrClothing": 60832,
                            "observedAt": "2026-12-28T06:00:00Z",
                            "fullImageUrl": "https://m.media-amazon.com/images/I/71plain._AC_SL1500_.jpg",
                        },
                        {
                            "listingKey": "B0DEADBSR1",
                            "pageTitle": "Cute Dachshund Dinosaur Funny Wiener Dog T-Shirt",
                            "fulfillmentClass": "MERCH_ON_DEMAND",
                            "boughtPastMonth": None,
                            "itemReviews": 150,
                            "bsrClothing": 1344107,
                            "daysOnMarket": 1500,
                            "observedAt": "2026-12-28T06:00:00Z",
                            "fullImageUrl": "https://m.media-amazon.com/images/I/71dead._AC_SL1500_.jpg",
                        },
                        {
                            "listingKey": "B0OUTSEAS1",
                            "pageTitle": "My Favorite People Call Me Papa - Funny Fathers Day T Shirt for Papa",
                            "fulfillmentClass": "FBA_3P",
                            "boughtPastMonth": 500,
                            "itemReviews": 8510,
                            "bsrClothing": 15617,
                            "observedAt": "2026-12-28T06:00:00Z",
                            "fullImageUrl": "https://m.media-amazon.com/images/I/71papa._AC_SL1500_.jpg",
                        },
                    ]
                },
            },
        )
        self.assertEqual(sync_res.status_code, 200)

        # Both /api/v1/amazon-spy/listings and unified /api/v1/etsy-spy/listings
        # must surface ONLY items with Bought >= 100 AND Reviews > 100 AND printed POD design!
        amz_elig = self.client.get("/api/v1/amazon-spy/listings?state=eligible")
        self.assertEqual(amz_elig.status_code, 200)
        self.assertEqual({it["listingKey"] for it in amz_elig.json()["items"]}, {"B0REV101OK", "B0MERCHCLA"})

        uni_elig = self.client.get("/api/v1/etsy-spy/listings?pick_state=eligible")
        self.assertEqual(uni_elig.status_code, 200)
        uni_items = {it["amazonAsin"]: it for it in uni_elig.json()["items"]}
        self.assertEqual(set(uni_items.keys()), {"B0REV101OK", "B0MERCHCLA"})
        self.assertEqual(
            uni_items["B0REV101OK"]["thumbnailUrl"],
            "https://m.media-amazon.com/images/I/71firstHero._AC_UF1000,1000_QL80_.jpg",
        )
        self.assertEqual(
            uni_items["B0REV101OK"]["url"],
            "https://www.amazon.com/dp/B0REV101CH",
        )

        # Searching excluded B0LOWPROOF & B0NONPOD01 explains qualification_or_source_evidence,
        # while out-of-season B0OUTSEAS1 routes to Later!
        diag_res = self.client.get("/api/v1/etsy-spy/listings?pick_state=eligible&q=B0LOWPROOF")
        self.assertEqual(diag_res.status_code, 200)
        self.assertEqual(diag_res.json()["total"], 0)
        self.assertEqual(
            diag_res.json()["visibilityDiagnostic"],
            {"listingKey": "B0LOWPROOF", "reason": "qualification_or_source_evidence"},
        )

        nonpod_diag = self.client.get("/api/v1/etsy-spy/listings?pick_state=eligible&q=B0NONPOD01")
        self.assertEqual(nonpod_diag.status_code, 200)
        self.assertEqual(nonpod_diag.json()["total"], 0)
        self.assertEqual(
            nonpod_diag.json()["visibilityDiagnostic"],
            {"listingKey": "B0NONPOD01", "reason": "qualification_or_source_evidence"},
        )

        later_res = self.client.get("/api/v1/etsy-spy/listings?pick_state=later")
        self.assertEqual(later_res.status_code, 200)
        self.assertEqual({it["amazonAsin"] for it in later_res.json()["items"]}, {"B0OUTSEAS1"})


    def test_amazon_eligible_auto_extraction_claim_reuse_on_pick_and_extension_pick_sync(self):
        from uuid import uuid4
        from app.modules.etsy_spy import image_agent
        from app.modules.etsy_spy.service import IMAGE_AGENT_NAME_PREFIX, create_agent

        with tempfile.TemporaryDirectory() as tmp_storage:
            env_overrides = {
                "CAM_ETSY_EXTRACTION_WORKER_ENABLED": "1",
                "CAM_ETSY_ELIGIBLE_EXTRACTION_ENABLED": "1",
                "CAM_ETSY_EXTRACTION_STORAGE_ROOT": tmp_storage,
                "CAM_ETSY_IMAGE_ORCHESTRATOR_ENABLED": "1",
            }
            with patch.dict(os.environ, env_overrides, clear=False), patch.object(
                image_agent, "design_storage_capacity", return_value={"ready": True}
            ):
                pair_res = self.client.post("/api/v1/amazon-spy/agents", json={"name": "AutoExtract-Scout"})
                self.assertEqual(pair_res.status_code, 201)
                amz_agent_id = pair_res.json()["agent_id"]
                amz_headers = {"Authorization": f"Bearer {pair_res.json()['token']}"}

                with self.SessionLocal() as s:
                    img_agent, img_tkn = create_agent(
                        s,
                        self.tenant_a.id,
                        f"{IMAGE_AGENT_NAME_PREFIX}DESKTOP-DV7AHB9-ChatGPT-01",
                    )
                    img_agent_id = img_agent.id

                sync_res = self.client.post(
                    f"/api/v1/amazon-spy/agents/{amz_agent_id}/sync",
                    headers=amz_headers,
                    json={
                        "schema_version": 1,
                        "marketplace": "amazon",
                        "batch_id": "batch-auto-elig-1",
                        "records": {
                            "listings": [
                                {
                                    "listingKey": "B0ELIGNEW1",
                                    "pageTitle": "Funny Retro Goose Coffee Lover T-Shirt",
                                    "fulfillmentClass": "MERCH_ON_DEMAND",
                                    "boughtPastMonth": 500,
                                    "itemReviews": 220,
                                    "bsrClothing": 12000,
                                    "demandScore": 95,
                                    "observedAt": "2026-12-29T08:30:00Z",
                                    "fullImageUrl": "https://m.media-amazon.com/images/I/71gooseNew._AC_SL1500_.jpg",
                                },
                                {
                                    "listingKey": "B0ELIGOLD2",
                                    "pageTitle": "Vintage Raccoon Trash Club Funny T-Shirt",
                                    "fulfillmentClass": "FBA_3P",
                                    "boughtPastMonth": 250,
                                    "itemReviews": 140,
                                    "bsrClothing": 35000,
                                    "demandScore": 82,
                                    "observedAt": "2026-12-29T07:00:00Z",
                                    "fullImageUrl": "https://m.media-amazon.com/images/I/71raccoonOld._AC_SL1500_.jpg",
                                },
                            ]
                        },
                    },
                )
                self.assertEqual(sync_res.status_code, 200)

                with self.SessionLocal() as s:
                    self.assertEqual(eligible_available_count(s, self.tenant_a.id), 2)

                amz_elig_before = self.client.get("/api/v1/amazon-spy/listings?state=eligible")
                self.assertEqual(amz_elig_before.status_code, 200)
                before_by_asin = {it["listingKey"]: it for it in amz_elig_before.json()["items"]}
                self.assertEqual(before_by_asin["B0ELIGNEW1"]["extraction"]["status"], "not_queued")

                exec_session = str(uuid4())
                claim_res = self.client.post(
                    f"/api/v1/etsy-spy/image-agents/{img_agent_id}/claim",
                    headers={
                        "Authorization": f"Bearer {img_tkn}",
                        "X-CAM-Image-Worker": "orchestrator-v1",
                        "X-CAM-Executor-Session": exec_session,
                    },
                )
                self.assertEqual(claim_res.status_code, 200)
                task = claim_res.json()["task"]
                self.assertIsNotNone(task)
                expected_rkey_new = asin_to_redesign_key("B0ELIGNEW1")
                self.assertEqual(task["listing_key"], expected_rkey_new)
                self.assertEqual(
                    task["source"]["url"],
                    "https://m.media-amazon.com/images/I/71gooseNew._AC_SL1500_.jpg",
                )
                claimed_job_id = task["id"]

                amz_elig_mid = self.client.get("/api/v1/amazon-spy/listings?state=eligible")
                mid_by_asin = {it["listingKey"]: it for it in amz_elig_mid.json()["items"]}
                self.assertEqual(mid_by_asin["B0ELIGNEW1"]["extraction"]["job_id"], claimed_job_id)
                self.assertEqual(mid_by_asin["B0ELIGNEW1"]["extraction"]["status"], "processing")

                uni_elig_mid = self.client.get("/api/v1/etsy-spy/listings?pick_state=eligible")
                uni_by_asin = {it["amazonAsin"]: it for it in uni_elig_mid.json()["items"]}
                self.assertEqual(uni_by_asin["B0ELIGNEW1"]["extraction"]["job_id"], claimed_job_id)
                self.assertEqual(uni_by_asin["B0ELIGNEW1"]["extraction"]["status"], "processing")

                pick_res = self.client.put(
                    "/api/v1/amazon-spy/listings/B0ELIGNEW1/pick",
                    json={"picked": True},
                )
                self.assertEqual(pick_res.status_code, 200)
                with self.SessionLocal() as s:
                    jobs_for_new = list(
                        s.scalars(
                            select(ProcessingJobModel).where(
                                ProcessingJobModel.tenant_id == self.tenant_a.id,
                                ProcessingJobModel.job_type == EXTRACTION_JOB_TYPE,
                                ProcessingJobModel.entity_id == expected_rkey_new,
                            )
                        )
                    )
                    self.assertEqual(len(jobs_for_new), 1)
                    self.assertEqual(jobs_for_new[0].id, claimed_job_id)
                    self.assertEqual(eligible_available_count(s, self.tenant_a.id), 1)

                ext_pick_sync = self.client.post(
                    f"/api/v1/amazon-spy/agents/{amz_agent_id}/sync",
                    headers=amz_headers,
                    json={
                        "schema_version": 1,
                        "marketplace": "amazon",
                        "batch_id": "batch-ext-pick-1",
                        "records": {
                            "listings": [
                                {
                                    "listingKey": "B0EXTPICK1",
                                    "pageTitle": "Sarcastic Cat Mom Funny Graphic T-Shirt",
                                    "fulfillmentClass": "MERCH_ON_DEMAND",
                                    "boughtPastMonth": 350,
                                    "itemReviews": 180,
                                    "bsrClothing": 25000,
                                    "demandScore": 91,
                                    "qualificationBucket": "picked",
                                    "observedAt": "2026-12-29T09:00:00Z",
                                    "fullImageUrl": "https://m.media-amazon.com/images/I/71catMomPick._AC_SL1500_.jpg",
                                }
                            ]
                        },
                    },
                )
                self.assertEqual(ext_pick_sync.status_code, 200)
                ext_rkey = asin_to_redesign_key("B0EXTPICK1")
                with self.SessionLocal() as s:
                    self.assertIsNotNone(s.get(AmazonSpyPicked, (self.tenant_a.id, "B0EXTPICK1")))
                    ext_job = s.scalar(
                        select(ProcessingJobModel).where(
                            ProcessingJobModel.tenant_id == self.tenant_a.id,
                            ProcessingJobModel.job_type == EXTRACTION_JOB_TYPE,
                            ProcessingJobModel.entity_id == ext_rkey,
                            ProcessingJobModel.cancellation_requested.is_(False),
                        )
                    )
                    self.assertIsNotNone(ext_job)
                    self.assertEqual(ext_job.payload_json["source_scope"], "picked")

                unpick_ext = self.client.put(
                    "/api/v1/amazon-spy/listings/B0EXTPICK1/pick",
                    json={"picked": False},
                )
                self.assertEqual(unpick_ext.status_code, 200)

                stale_resync = self.client.post(
                    f"/api/v1/amazon-spy/agents/{amz_agent_id}/sync",
                    headers=amz_headers,
                    json={
                        "schema_version": 1,
                        "marketplace": "amazon",
                        "batch_id": "batch-ext-pick-stale-2",
                        "records": {
                            "listings": [
                                {
                                    "listingKey": "B0EXTPICK1",
                                    "pageTitle": "Sarcastic Cat Mom Funny Graphic T-Shirt",
                                    "fulfillmentClass": "MERCH_ON_DEMAND",
                                    "boughtPastMonth": 360,
                                    "itemReviews": 182,
                                    "bsrClothing": 24000,
                                    "demandScore": 92,
                                    "qualificationBucket": "picked",
                                    "observedAt": "2026-12-29T09:05:00Z",
                                    "fullImageUrl": "https://m.media-amazon.com/images/I/71catMomPick._AC_SL1500_.jpg",
                                }
                            ]
                        },
                    },
                )
                self.assertEqual(stale_resync.status_code, 200)
                with self.SessionLocal() as s:
                    self.assertIsNone(s.get(AmazonSpyPicked, (self.tenant_a.id, "B0EXTPICK1")))


if __name__ == "__main__":
    unittest.main()
