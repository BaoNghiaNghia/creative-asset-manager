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

                # 5. CRITICAL INVARIANT: Unpicked Amazon Eligible listings NEVER enter auto-extraction!
                with self.SessionLocal() as s:
                    self.assertEqual(eligible_available_count(s, self.tenant_a.id), 0)
                    self.assertIsNone(enqueue_next_eligible(s, self.tenant_a.id))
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

                # Etsy Spy remains 100% isolated (0 listings, 0 picked)
                etsy_sum = self.client.get("/api/v1/etsy-spy/summary")
                self.assertEqual(etsy_sum.status_code, 200)
                self.assertEqual(etsy_sum.json()["listings"], 0)
                self.assertEqual(etsy_sum.json()["picked"], 0)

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

                etsy_sum_after = self.client.get("/api/v1/etsy-spy/summary")
                self.assertEqual(etsy_sum_after.json()["picked"], 0)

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

    def test_navigation_scope_separates_etsy_spy_and_amazon_spy_grants(self):
        self.assertEqual(navigation_for_api_path("/api/v1/amazon-spy/summary"), "amazon-spy")
        self.assertEqual(NAVIGATION_MODULES["amazon-spy"], {"etsy_spy.read", "etsy_spy.manage"})

        # Scoped ONLY to etsy-spy -> 403 on amazon-spy
        self.active_principal = CurrentPrincipal(
            user_id=self.user_a.id,
            active_tenant_id=self.tenant_a.id,
            membership_id=self.member_a.id,
            external_identity=None,
            effective_roles=frozenset({"operator"}),
            effective_permissions=frozenset({"etsy_spy.read", "etsy_spy.manage"}),
            platform_admin=False,
            session_id="scoped-etsy",
            authorization_source="tenant_rbac",
            navigation_modules=frozenset({"etsy-spy"}),
        )
        denied = self.client.get("/api/v1/amazon-spy/summary")
        self.assertEqual(denied.status_code, 403)

        # Scoped to amazon-spy -> 200 on amazon-spy, 403 on etsy-spy
        self.active_principal = CurrentPrincipal(
            user_id=self.user_a.id,
            active_tenant_id=self.tenant_a.id,
            membership_id=self.member_a.id,
            external_identity=None,
            effective_roles=frozenset({"operator"}),
            effective_permissions=frozenset({"etsy_spy.read", "etsy_spy.manage"}),
            platform_admin=False,
            session_id="scoped-amz",
            authorization_source="tenant_rbac",
            navigation_modules=frozenset({"amazon-spy"}),
        )
        allowed = self.client.get("/api/v1/amazon-spy/summary")
        self.assertEqual(allowed.status_code, 200)
        denied_etsy = self.client.get("/api/v1/etsy-spy/summary")
        self.assertEqual(denied_etsy.status_code, 403)


if __name__ == "__main__":
    unittest.main()
