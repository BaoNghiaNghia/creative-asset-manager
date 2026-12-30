from __future__ import annotations

from datetime import datetime, timezone
import json
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings
from app.core.database import Base
from app.modules.amazon_spy.model import (
    AmazonSpyAgent,
    AmazonSpyKeyword,
    AmazonSpyListing,
    AmazonSpyPicked,
    AmazonSpySession,
    AmazonSpyTrademark,
)
from app.modules.auth_persistence.model import (
    AuthAuditEventModel,
    TenantMembershipModel,
    TenantModel,
    UserModel,
)
from app.modules.authorization.model import RoleModel
from app.modules.authorization.principal import (
    CurrentPrincipal,
    authorization_error,
    require_authenticated_principal,
)
from app.modules.authorization.seed import seed_tenant_rbac
from app.modules.authorization.service import TenantAuthorizationService
from app.modules.etsy_spy.model import (
    EtsySpyListing,
    EtsySpyListingImage,
    EtsySpyPicked,
    EtsySpyTrademark,
)
from app.modules.mcp.router import router as mcp_router


class McpTiktokSpyFullParityTest(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_engine(
            "sqlite+pysqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.factory = sessionmaker(self.engine, class_=Session, expire_on_commit=False)
        now = datetime(2026, 12, 30, 1, 0, tzinfo=timezone.utc)

        with self.factory() as session:
            tenant = TenantModel(id="tenant-a", name="Tenant A", slug="tenant-a", status="active")
            viewer = UserModel(
                id="viewer-full",
                primary_email="viewer@tiktokspy.test",
                display_name="Viewer TiktokSpy",
                status="active",
            )
            session.add_all([tenant, viewer])
            session.flush()

            mem = TenantMembershipModel(
                id="mem-viewer-full",
                tenant_id="tenant-a",
                user_id="viewer-full",
                status="active",
            )
            session.add(mem)
            session.flush()

            seed_tenant_rbac(session, "tenant-a")
            viewer_role = session.scalar(
                select(RoleModel).where(
                    RoleModel.tenant_id == "tenant-a", RoleModel.role_key == "viewer"
                )
            )
            assert viewer_role is not None
            TenantAuthorizationService(session).assign_role(
                tenant_id="tenant-a", membership_id="mem-viewer-full", role_id=viewer_role.id
            )

            # Seed Etsy Eligible listing + cached trademark
            session.add_all(
                [
                    EtsySpyListing(
                        tenant_id="tenant-a",
                        agent_id="es-ag-1",
                        source_session_id="es-sess-1",
                        listing_key="1888111222",
                        source_kind="search",
                        has_search=True,
                        keyword="golden retriever shirt",
                        title="Retro Golden Retriever Social Club Shirt",
                        url="https://www.etsy.com/listing/1888111222",
                        badge="bestseller",
                        search_badge="bestseller",
                        bestseller=True,
                        views24h=220,
                        bought24h=15,
                        in_carts=24,
                        item_reviews=95,
                        demand_score=91.0,
                        is_current=True,
                        observed_at=now,
                        updated_at=now,
                        metadata_json={
                            "fullImageUrl": "https://i.etsystatic.com/12345/r/il/abc/1888111222.jpg",
                            "thumbnailUrl": "https://i.etsystatic.com/12345/r/il/abc/1888111222.jpg",
                        },
                    ),
                    EtsySpyTrademark(
                        tenant_id="tenant-a",
                        agent_id="es-ag-1",
                        check_id="es-tm-1",
                        kind="keyword",
                        keyword="golden social",
                        status="no_match",
                        live_count=0,
                        dead_count=1,
                        matched_json=[
                            {
                                "markText": "GOLDEN RETRIEVER LEGACY",
                                "serialNumber": "97111222",
                                "liveStatus": "DEAD",
                            }
                        ],
                        checked_at=now,
                    ),
                ]
            )

            # Seed Amazon Spy agent, session, keyword, trademark, and 3 Eligible Amazon ASINs
            amz_img = "https://m.media-amazon.com/images/I/B1test123._CLa%7C2140%2C2000%7C71abc.png"
            session.add_all(
                [
                    AmazonSpyAgent(
                        id="amz-ag-1",
                        tenant_id="tenant-a",
                        name="Win-Amazon-Scout-01",
                        machine_label="AMZ-WIN-01",
                        token_hash="SECRET_AMAZON_AGENT_TOKEN_HASH_999",
                        active=True,
                        last_seen_at=now,
                        last_synced_at=now,
                        created_at=now,
                    ),
                    AmazonSpySession(
                        tenant_id="tenant-a",
                        agent_id="amz-ag-1",
                        source_session_id="amz-sess-1",
                        mode="discover",
                        status="running",
                        phase="search_scan",
                        delivery_zip="10001",
                        revision=2,
                        started_at=now,
                        updated_at=now,
                    ),
                    AmazonSpyKeyword(
                        tenant_id="tenant-a",
                        agent_id="amz-ag-1",
                        source_session_id="amz-sess-1",
                        node_id="amz-kw-1",
                        keyword="golden retriever coffee shirt",
                        occasion_lane="evergreen",
                        source_kind="seed",
                        status="done",
                        tm_risk="clear",
                        priority=80,
                        updated_at=now,
                    ),
                    AmazonSpyTrademark(
                        tenant_id="tenant-a",
                        agent_id="amz-ag-1",
                        check_id="amz-tm-1",
                        kind="product",
                        keyword="golden retriever coffee",
                        title="Golden Retriever Espresso Club T-Shirt",
                        status="checked",
                        risk="clear",
                        live_count=0,
                        dead_count=1,
                        matched_json=[
                            {
                                "markText": "ESPRESSO PAWS CLUB",
                                "serialNumber": "98999111",
                                "liveStatus": "DEAD",
                            }
                        ],
                        source="USPTO Class 025",
                        checked_at=now,
                    ),
                    AmazonSpyListing(
                        tenant_id="tenant-a",
                        listing_key="B09TTKSPY1",
                        representative_asin="B09TTKSPY1",
                        agent_id="amz-ag-1",
                        source_session_id="amz-sess-1",
                        keyword="golden retriever coffee shirt",
                        source_kind="search",
                        title="Golden Retriever Espresso Club Funny Coffee T-Shirt",
                        design_phrase="Golden Retriever Espresso Club",
                        apparel_type="tshirt",
                        fulfillment_class="MERCH_ON_DEMAND",
                        brand_name="PawsRoast Tees",
                        url="https://www.amazon.com/dp/B09TTKSPY1",
                        full_image_url=amz_img,
                        thumbnail_url=amz_img,
                        bestseller=True,
                        price_usd=19.99,
                        bought_past_month=400,
                        bsr_clothing=32000,
                        days_on_market=20,
                        rating=4.8,
                        item_reviews=215,
                        demand_score=96,
                        qualification_bucket="eligible",
                        eligibility_gate="eligible_fresh_breakout_velocity",
                        occasion_lane="evergreen",
                        tm_key="amz-tm-1",
                        tm_risk="clear",
                        is_current=True,
                        observed_at=now,
                        updated_at=now,
                    ),
                    AmazonSpyListing(
                        tenant_id="tenant-a",
                        listing_key="B09TTKSPY2",
                        representative_asin="B09TTKSPY2",
                        agent_id="amz-ag-1",
                        source_session_id="amz-sess-1",
                        keyword="golden retriever coffee shirt",
                        source_kind="search",
                        title="Corgi Barista Latte Art Lover Graphic T-Shirt",
                        design_phrase="Corgi Barista Latte Art",
                        apparel_type="tshirt",
                        fulfillment_class="MERCH_ON_DEMAND",
                        brand_name="PawsRoast Tees",
                        url="https://www.amazon.com/dp/B09TTKSPY2",
                        full_image_url=amz_img,
                        thumbnail_url=amz_img,
                        bestseller=False,
                        price_usd=18.99,
                        bought_past_month=250,
                        bsr_clothing=55000,
                        days_on_market=30,
                        rating=4.7,
                        item_reviews=140,
                        demand_score=89,
                        qualification_bucket="eligible",
                        eligibility_gate="eligible_fresh_breakout_velocity",
                        occasion_lane="evergreen",
                        tm_risk="clear",
                        is_current=True,
                        observed_at=now,
                        updated_at=now,
                    ),
                    AmazonSpyListing(
                        tenant_id="tenant-a",
                        listing_key="B09TTKSPY3",
                        representative_asin="B09TTKSPY3",
                        agent_id="amz-ag-1",
                        source_session_id="amz-sess-1",
                        keyword="golden retriever coffee shirt",
                        source_kind="search",
                        title="Dachshund Bakery Sourdough Club Funny T-Shirt",
                        design_phrase="Dachshund Bakery Sourdough Club",
                        apparel_type="tshirt",
                        fulfillment_class="MERCH_ON_DEMAND",
                        brand_name="PawsRoast Tees",
                        url="https://www.amazon.com/dp/B09TTKSPY3",
                        full_image_url=amz_img,
                        thumbnail_url=amz_img,
                        bestseller=False,
                        price_usd=19.49,
                        bought_past_month=180,
                        bsr_clothing=78000,
                        days_on_market=25,
                        rating=4.6,
                        item_reviews=125,
                        demand_score=84,
                        qualification_bucket="eligible",
                        eligibility_gate="eligible_fresh_breakout_velocity",
                        occasion_lane="evergreen",
                        tm_risk="clear",
                        is_current=True,
                        observed_at=now,
                        updated_at=now,
                    ),
                ]
            )
            session.commit()

        self.settings = Settings(
            CAM_MCP_ENABLED=True,
            PUBLIC_APP_URL="https://creative-assets.ddns.net",
        )
        self.current_principal: CurrentPrincipal | None = None
        self.app = FastAPI()
        self.app.state.settings = self.settings
        self.app.include_router(mcp_router)

        def override_principal() -> CurrentPrincipal:
            if self.current_principal is None:
                raise authorization_error(401, "authentication_required", "Authentication is required")
            return self.current_principal

        self.app.dependency_overrides[require_authenticated_principal] = override_principal

    def tearDown(self) -> None:
        self.engine.dispose()

    def _viewer_principal(self) -> CurrentPrincipal:
        with self.factory() as session:
            eff = TenantAuthorizationService(session).get_effective_permissions(
                tenant_id="tenant-a", user_id="viewer-full"
            )
        return CurrentPrincipal(
            user_id="viewer-full",
            active_tenant_id="tenant-a",
            membership_id="mem-viewer-full",
            external_identity=None,
            effective_roles=eff.roles,
            effective_permissions=eff.permissions,
            platform_admin=False,
            session_id="sess-viewer",
            authorization_source="tenant_rbac",
            navigation_modules=eff.navigation_modules,
        )

    def _rpc(self, client: TestClient, token: str, method: str, params: dict | None = None) -> dict:
        resp = client.post(
            "/api/v1/mcp",
            headers={"Authorization": f"Bearer {token}"},
            json={"jsonrpc": "2.0", "id": "rpc-tt", "method": method, "params": params or {}},
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        return resp.json()

    def _tool(self, client: TestClient, token: str, name: str, arguments: dict) -> tuple[bool, dict, str]:
        body = self._rpc(client, token, "tools/call", {"name": name, "arguments": arguments})
        res = body["result"]
        txt = res["content"][0]["text"]
        return bool(res.get("isError")), json.loads(txt), txt

    def test_viewer_full_tiktok_spy_mcp_unified_amazon_garment_bundles_and_actions(self) -> None:
        with (
            patch("app.modules.mcp.router.get_settings", return_value=self.settings),
            patch("app.modules.mcp.auth.get_settings", return_value=self.settings),
            patch("app.modules.mcp.tools.get_settings", return_value=self.settings),
            patch("app.modules.mcp.management.get_settings", return_value=self.settings),
            patch("app.modules.mcp.auth.SessionLocal", self.factory),
            patch("app.modules.mcp.tools.SessionLocal", self.factory),
            patch("app.modules.mcp.management.SessionLocal", self.factory),
            patch("app.modules.etsy_spy.router.tiktok_skill_enabled", return_value=True),
        ):
            client = TestClient(self.app)
            self.current_principal = self._viewer_principal()
            self.assertIn("etsy_spy.read", self.current_principal.effective_permissions)
            self.assertIn("etsy_spy.manage", self.current_principal.effective_permissions)

            # 1. Pure viewer mints self-service full Tiktok Spy MCP key (Read + Write)
            created = client.post(
                "/api/v1/mcp/keys",
                json={
                    "name": "Viewer Tiktok Spy Full Key",
                    "allowed_permissions": ["etsy_spy.read", "etsy_spy.manage"],
                    "allow_mutations": True,
                    "rate_limit_per_minute": 120,
                },
            )
            self.assertEqual(created.status_code, 201, created.text)
            token = created.json()["api_key"]

            # 2. Unified overview, garment_options, garment_colors, agents_and_muse, and listings
            err, ov, raw_ov = self._tool(
                client, token, "cam_etsy_spy_query", {"dataset": "overview", "marketplace": "all"}
            )
            self.assertFalse(err, raw_ov)
            self.assertNotIn("SECRET_AMAZON_AGENT_TOKEN_HASH_999", raw_ov)
            self.assertEqual(ov["configuration_counts"]["paired_amazon_scout_agents"], 1)
            self.assertEqual(len(ov["garment_options"]["garments"]), 4)

            err, g_opts, _ = self._tool(client, token, "cam_etsy_spy_query", {"dataset": "garment_options"})
            self.assertFalse(err)
            self.assertEqual([g["code"] for g in g_opts["garments"]], ["C1717", "G180", "G185", "G500"])

            err, g_cols, _ = self._tool(
                client, token, "cam_etsy_spy_query", {"dataset": "garment_colors", "garment_code": "G185"}
            )
            self.assertFalse(err)
            self.assertEqual(g_cols["garment_code"], "G185")
            self.assertGreater(len(g_cols["colors"]), 5)

            err, elig_all, _ = self._tool(
                client,
                token,
                "cam_etsy_spy_query",
                {"dataset": "listings", "marketplace": "all", "pick_state": "eligible"},
            )
            self.assertFalse(err)
            self.assertEqual(elig_all["total"], 4)  # 1 Etsy + 3 Amazon

            err, elig_amz, _ = self._tool(
                client,
                token,
                "cam_etsy_spy_query",
                {"dataset": "listings", "marketplace": "amazon", "pick_state": "eligible"},
            )
            self.assertFalse(err)
            self.assertEqual(elig_amz["total"], 3)
            asins = {it.get("amazonAsin") for it in elig_amz["items"]}
            self.assertEqual(asins, {"B09TTKSPY1", "B09TTKSPY2", "B09TTKSPY3"})

            err, amz_kws, _ = self._tool(
                client,
                token,
                "cam_etsy_spy_query",
                {"dataset": "keywords", "marketplace": "amazon"},
            )
            self.assertFalse(err)
            self.assertEqual(amz_kws["total"], 1)

            err, amz_sess, _ = self._tool(
                client,
                token,
                "cam_etsy_spy_query",
                {"dataset": "sessions", "marketplace": "amazon"},
            )
            self.assertFalse(err)
            self.assertEqual(amz_sess["total"], 1)

            err, agents_doc, raw_ag = self._tool(
                client, token, "cam_etsy_spy_query", {"dataset": "agents_and_muse"}
            )
            self.assertFalse(err)
            self.assertNotIn("SECRET_AMAZON_AGENT_TOKEN_HASH_999", raw_ag)
            self.assertEqual(len(agents_doc["amazon_scout_agents"]), 1)

            # 3. Pick Amazon ASIN B09TTKSPY1 with multi-garment sequential bundles [C1717, G180, G185]
            err, pick_amz, raw_pick = self._tool(
                client,
                token,
                "cam_etsy_spy_action",
                {
                    "action": "pick_listing",
                    "listing_key": "b09ttkspy1",  # lowercase normalized to B09TTKSPY1
                    "garments": ["C1717", "G180", "G185"],
                },
            )
            self.assertFalse(err, raw_pick)
            self.assertEqual(pick_amz["status"], "committed")
            self.assertTrue(pick_amz["result"]["picked"])
            self.assertEqual(pick_amz["result"]["targetGarments"], ["C1717", "G180", "G185"])

            # 4. Append G500 via update_listing_garments & advance C1717 -> G180 via advance_garment_bundle
            err, upd_g, raw_upd = self._tool(
                client,
                token,
                "cam_etsy_spy_action",
                {
                    "action": "update_listing_garments",
                    "listing_key": "B09TTKSPY1",
                    "garments": ["G500"],
                    "garment_mode": "append",
                },
            )
            self.assertFalse(err, raw_upd)
            self.assertEqual(
                upd_g["result"]["targetGarments"], ["C1717", "G180", "G185", "G500"]
            )
            self.assertEqual(upd_g["result"]["activeBundleGarment"], "C1717")

            err, adv_g, raw_adv = self._tool(
                client,
                token,
                "cam_etsy_spy_action",
                {
                    "action": "advance_garment_bundle",
                    "listing_key": "B09TTKSPY1",
                    "garment_code": "C1717",
                    "reason": "MCP test advance to G180",
                },
            )
            self.assertFalse(err, raw_adv)
            self.assertEqual(adv_g["result"]["advancedGarment"], "C1717")
            self.assertEqual(adv_g["result"]["activeBundleGarment"], "G180")
            rkey = adv_g["result"]["listingKey"]

            # 5. Seed a Listing Image slot on Picked Amazon redesign_key and assign SMS color via ASIN!
            pack_id = "sp-" + ("a" * 40)
            with self.factory() as session:
                session.add(
                    EtsySpyListingImage(
                        tenant_id="tenant-a",
                        listing_key=rkey,
                        pack_id=pack_id,
                        slot=1,
                        garment_code="C1717",
                        design_sha256="1" * 64,
                        source_sha256="2" * 64,
                        placement="front",
                        output_sha256="3" * 64,
                        thumbnail_sha256="4" * 64,
                        drive_folder_id="PRIV_FOLDER_1",
                        drive_thumbnail_folder_id="PRIV_TFOLDER_1",
                        drive_file_id="PRIV_FILE_1",
                        drive_thumbnail_id="PRIV_TFILE_1",
                        native_width=2000,
                        native_height=2000,
                    )
                )
                session.commit()

            err, col_res, raw_col = self._tool(
                client,
                token,
                "cam_etsy_spy_action",
                {
                    "action": "set_listing_image_color",
                    "listing_key": "B09TTKSPY1",
                    "pack_id": pack_id,
                    "slot": 1,
                    "color_name": "Pepper",
                },
            )
            self.assertFalse(err, raw_col)
            self.assertEqual(col_res["result"]["colorDisplay"]["name"], "Pepper")
            self.assertEqual(col_res["result"]["colorDisplay"]["status"], "verified")

            # 6. Fetch 360-degree dossier by Amazon ASIN & via cam://etsy-spy/listings/B09TTKSPY1 resource
            err, dossier, raw_dos = self._tool(
                client,
                token,
                "cam_etsy_spy_get_listing",
                {"listing_key": "B09TTKSPY1", "include_preflight": True},
            )
            self.assertFalse(err, raw_dos)
            self.assertEqual(dossier["marketplace"], "amazon")
            self.assertEqual(dossier["amazon_asin"], "B09TTKSPY1")
            self.assertEqual(dossier["effective_listing_key"], rkey)
            self.assertTrue(dossier["queue_state"]["is_picked"])
            self.assertEqual(
                dossier["queue_state"]["target_garments"],
                ["C1717", "G180", "G185", "G500"],
            )
            self.assertEqual(dossier["garment_bundles"]["activeBundleGarment"], "G180")

            res_read = self._rpc(
                client,
                token,
                "resources/read",
                {"uri": "cam://etsy-spy/listings/B09TTKSPY1"},
            )
            res_doc = json.loads(res_read["result"]["contents"][0]["text"])
            self.assertEqual(res_doc["amazon_asin"], "B09TTKSPY1")

            # 7. Mixed Etsy + Amazon bulk_listing_decision + Amazon Later toggle
            err, bulk_res, raw_bulk = self._tool(
                client,
                token,
                "cam_etsy_spy_action",
                {
                    "action": "bulk_listing_decision",
                    "bulk_action": "pick",
                    "listing_keys": ["1888111222", "B09TTKSPY2"],
                    "garments": ["C1717", "G500"],
                },
            )
            self.assertFalse(err, raw_bulk)
            self.assertEqual(bulk_res["result"]["applied"], 2)

            err, lat_res, raw_lat = self._tool(
                client,
                token,
                "cam_etsy_spy_action",
                {"action": "set_listing_later", "listing_key": "B09TTKSPY3", "later": True},
            )
            self.assertFalse(err, raw_lat)
            self.assertTrue(lat_res["result"]["later"])

            # 8. Unified Blacklist, Trademark Lookup, Backfill TikTok Drafts, and Scout Agent Pairing
            err, bl_res, raw_bl = self._tool(
                client,
                token,
                "cam_etsy_spy_action",
                {"action": "add_blacklist", "marketplace": "all", "phrases": ["bootleg marvel"]},
            )
            self.assertFalse(err, raw_bl)
            self.assertIn("bootleg marvel", bl_res["result"]["combined_phrases"])

            err, tm_res, raw_tm = self._tool(
                client,
                token,
                "cam_etsy_spy_action",
                {
                    "action": "lookup_trademark",
                    "marketplace": "all",
                    "queries": ["espresso paws", "golden retriever legacy"],
                },
            )
            self.assertFalse(err, raw_tm)
            self.assertEqual(tm_res["result"]["total"], 2)

            err, bf_res, raw_bf = self._tool(
                client,
                token,
                "cam_etsy_spy_action",
                {"action": "backfill_tiktok_listings", "limit": 5, "backfill_dry_run": True},
            )
            self.assertFalse(err, raw_bf)
            self.assertTrue(bf_res["result"]["ok"])

            err, pair_amz, raw_pair = self._tool(
                client,
                token,
                "cam_etsy_spy_action",
                {
                    "action": "pair_scout_agent",
                    "marketplace": "amazon",
                    "agent_name": "AMZ-Desktop-02",
                },
            )
            self.assertFalse(err, raw_pair)
            new_agent_id = pair_amz["result"]["agent_id"]
            self.assertTrue(pair_amz["result"]["one_time_pairing_key"])

            err, rot_amz, raw_rot = self._tool(
                client,
                token,
                "cam_etsy_spy_action",
                {
                    "action": "rotate_scout_agent",
                    "marketplace": "amazon",
                    "agent_id": new_agent_id,
                },
            )
            self.assertFalse(err, raw_rot)
            self.assertNotEqual(rot_amz["result"]["one_time_pairing_key"], pair_amz["result"]["one_time_pairing_key"])

            err, rev_amz, raw_rev = self._tool(
                client,
                token,
                "cam_etsy_spy_action",
                {
                    "action": "revoke_scout_agent",
                    "marketplace": "amazon",
                    "agent_id": new_agent_id,
                },
            )
            self.assertFalse(err, raw_rev)
            self.assertTrue(rev_amz["result"]["ok"])

            with self.factory() as session:
                self.assertIsNotNone(session.get(AmazonSpyPicked, ("tenant-a", "B09TTKSPY1")))
                self.assertIsNotNone(session.get(AmazonSpyPicked, ("tenant-a", "B09TTKSPY2")))
                self.assertIsNotNone(session.get(EtsySpyPicked, ("tenant-a", "1888111222")))
                audits = set(
                    session.scalars(
                        select(AuthAuditEventModel.action).where(
                            AuthAuditEventModel.tenant_id == "tenant-a"
                        )
                    )
                )
                self.assertIn("mcp_etsy_spy_mutation", audits)
                self.assertIn("listing_image_color_assigned", audits)


if __name__ == "__main__":
    unittest.main()
