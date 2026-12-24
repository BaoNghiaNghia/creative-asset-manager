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
from app.modules.auth_persistence.model import (
    AuthAuditEventModel,
    TenantMembershipModel,
    TenantModel,
    UserModel,
)
from app.modules.authorization.model import RoleModel
from app.modules.authorization.seed import seed_tenant_rbac
from app.modules.authorization.service import TenantAuthorizationService
from app.modules.mcp.repository import McpCredentialRepository
from app.modules.mcp.router import router as mcp_router
from app.modules.realistic_review_ugc.cap_stack_model import RrugcCapStackImageModel
from app.modules.realistic_review_ugc.colorways import PRODUCTS_STAGE1_SELECTED_ROOT
from app.modules.realistic_review_ugc.model import (
    RrugcCampaignModel,
    RrugcCandidateModel,
    RrugcImageOutputVersionModel,
    RrugcKeywordImageJobModel,
    RrugcKeywordVolumeModel,
    RrugcProductModel,
    RrugcSourcePlanModel,
    RrugcStage2JobModel,
    RrugcStage2SkillRegistryModel,
    RrugcStage3AnalysisModel,
)
from app.modules.realistic_review_ugc.workspace import (
    RRUGC_SOURCE_ROOT_FOLDER_ID,
    TIKTOKSHOP_SOURCE_ROOT_FOLDER_ID,
)


class McpGatorHatsActionsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_engine(
            "sqlite+pysqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.factory = sessionmaker(self.engine, class_=Session, expire_on_commit=False)
        now = datetime(2026, 12, 24, 9, 0, tzinfo=timezone.utc)

        with self.factory() as session:
            t_a = TenantModel(id="tenant-a", name="Tenant A", slug="tenant-a", status="active")
            t_b = TenantModel(id="tenant-b", name="Tenant B", slug="tenant-b", status="active")
            u_op = UserModel(id="u-op-a", primary_email="op@a.test", status="active")
            u_tt = UserModel(id="u-tt-a", primary_email="tt@a.test", status="active")
            u_b = UserModel(id="u-admin-b", primary_email="admin@b.test", status="active")
            session.add_all([t_a, t_b, u_op, u_tt, u_b])
            session.flush()

            m_op = TenantMembershipModel(
                id="m-op-a", tenant_id="tenant-a", user_id="u-op-a", status="active"
            )
            m_tt = TenantMembershipModel(
                id="m-tt-a",
                tenant_id="tenant-a",
                user_id="u-tt-a",
                status="active",
                navigation_modules_json=["tiktokshop"],
            )
            m_b = TenantMembershipModel(
                id="m-admin-b", tenant_id="tenant-b", user_id="u-admin-b", status="active"
            )
            session.add_all([m_op, m_tt, m_b])
            session.flush()

            seed_tenant_rbac(session, "tenant-a")
            seed_tenant_rbac(session, "tenant-b")
            authz = TenantAuthorizationService(session)

            def _role(tid: str, key: str) -> str:
                r = session.scalar(
                    select(RoleModel).where(RoleModel.tenant_id == tid, RoleModel.role_key == key)
                )
                assert r is not None
                return r.id

            authz.assign_role(
                tenant_id="tenant-a", membership_id="m-op-a", role_id=_role("tenant-a", "tenant_admin")
            )
            authz.assign_role(
                tenant_id="tenant-a", membership_id="m-tt-a", role_id=_role("tenant-a", "operator")
            )
            authz.assign_role(
                tenant_id="tenant-b", membership_id="m-admin-b", role_id=_role("tenant-b", "tenant_admin")
            )

            session.add_all(
                [
                    RrugcKeywordVolumeModel(
                        id="kw-dog-mom",
                        tenant_id="tenant-a",
                        keyword="Dog Mom Hat",
                        keyword_normalized="dog mom hat",
                        search_volume=3600,
                        competition="LOW",
                        cpc_low=0.35,
                        cpc_high=1.10,
                        picked=True,
                        picked_at=now,
                        trademark_status="no_match",
                        fetched_at=now,
                        last_requested_at=now,
                        created_at=now,
                        updated_at=now,
                    ),
                    RrugcKeywordVolumeModel(
                        id="kw-tenant-b",
                        tenant_id="tenant-b",
                        keyword="Secret Tenant B Hat",
                        keyword_normalized="secret tenant b hat",
                        search_volume=8800,
                        picked=True,
                        fetched_at=now,
                        last_requested_at=now,
                        created_at=now,
                        updated_at=now,
                    ),
                    RrugcKeywordImageJobModel(
                        id="kijob-dog-1",
                        tenant_id="tenant-a",
                        keyword_id="kw-dog-mom",
                        keyword_text="Dog Mom Hat",
                        skill_source="local",
                        skill_name="hat_embroidery_v1",
                        prompt_text="Arched DOG MOM",
                        status="completed",
                        output_remote_file_id="rf-s1-1",
                        output_content_type="image/png",
                        output_width=1024,
                        output_height=1024,
                        created_by_user_id="u-op-a",
                        created_at=now,
                        updated_at=now,
                        completed_at=now,
                    ),
                    RrugcImageOutputVersionModel(
                        id="ver-dog-1",
                        tenant_id="tenant-a",
                        stage="stage1",
                        job_id="kijob-dog-1",
                        version=1,
                        front_design_size=100,
                        output_name="dog-mom-v1.png",
                        remote_file_id="rf-s1-1",
                        content_type="image/png",
                        size_bytes=40960,
                        width=1024,
                        height=1024,
                        created_at=now,
                    ),
                    RrugcProductModel(
                        id="prod-b-1",
                        tenant_id="tenant-b",
                        sku="TB-CAP-1",
                        name="Tenant B Cap",
                        product_type="hat",
                        status="active",
                        created_by_user_id="u-admin-b",
                        created_at=now,
                        updated_at=now,
                    ),
                    RrugcCampaignModel(
                        id="camp-gh-1",
                        scout_token_hash="hash-camp-gh-1",
                        tenant_id="tenant-a",
                        name="GatorHats Summer Cap UGC",
                        query="baseball cap outdoor selfie",
                        status="running",
                        created_by_user_id="u-op-a",
                        created_at=now,
                        updated_at=now,
                    ),
                    RrugcCampaignModel(
                        id="camp-tt-1",
                        scout_token_hash="hash-camp-tt-1",
                        tenant_id="tenant-a",
                        name="TikTokShop Apparel UGC",
                        query="oversized tee selfie",
                        status="running",
                        created_by_user_id="u-op-a",
                        created_at=now,
                        updated_at=now,
                    ),
                ]
            )
            session.flush()
            session.add_all(
                [
                    RrugcSourcePlanModel(
                        id="plan-gh-rev-1",
                        tenant_id="tenant-a",
                        root_folder_id=RRUGC_SOURCE_ROOT_FOLDER_ID,
                        source_file_id="gh-rev-file-1",
                        source_relative_path="dog-mom-cap/review-source.png",
                        source_name="review-source.png",
                        source_mime_type="image/png",
                        source_revision="r1",
                        status="ready",
                        campaign_id="camp-gh-1",
                        created_by_user_id="u-op-a",
                        created_at=now,
                        updated_at=now,
                    ),
                    RrugcSourcePlanModel(
                        id="plan-gh-prod-1",
                        tenant_id="tenant-a",
                        root_folder_id=PRODUCTS_STAGE1_SELECTED_ROOT,
                        source_file_id="gh-prod-file-1",
                        source_relative_path="Selected/dog-mom.png",
                        source_name="dog-mom.png",
                        source_mime_type="image/png",
                        source_revision="p1",
                        status="ready",
                        created_by_user_id="u-op-a",
                        created_at=now,
                        updated_at=now,
                    ),
                    RrugcSourcePlanModel(
                        id="plan-tt-1",
                        tenant_id="tenant-a",
                        root_folder_id=TIKTOKSHOP_SOURCE_ROOT_FOLDER_ID,
                        source_file_id="tt-file-1",
                        source_relative_path="Apparel/tee.png",
                        source_name="tee.png",
                        source_mime_type="image/png",
                        source_revision="t1",
                        status="ready",
                        campaign_id="camp-tt-1",
                        created_by_user_id="u-op-a",
                        created_at=now,
                        updated_at=now,
                    ),
                    RrugcCandidateModel(
                        id="cand-gh-1",
                        tenant_id="tenant-a",
                        campaign_id="camp-gh-1",
                        source_key="pin-gh-1",
                        pin_url="https://pinterest.test/pin/1",
                        image_url="https://pinterest.test/img/1.jpg",
                        status="discovered",
                        created_at=now,
                        updated_at=now,
                    ),
                    RrugcCandidateModel(
                        id="cand-tt-1",
                        tenant_id="tenant-a",
                        campaign_id="camp-tt-1",
                        source_key="pin-tt-1",
                        pin_url="https://pinterest.test/pin/2",
                        image_url="https://pinterest.test/img/2.jpg",
                        status="discovered",
                        created_at=now,
                        updated_at=now,
                    ),
                    RrugcCapStackImageModel(
                        id="capimg-1",
                        tenant_id="tenant-a",
                        pin_key="pin-cap-1",
                        pin_url="https://pinterest.test/pin/cap1",
                        image_url="https://pinterest.test/img/cap1.jpg",
                        source_query="stacked baseball caps",
                        count_status="completed",
                        caps_detected=4,
                        created_at=now,
                        updated_at=now,
                    ),
                    RrugcStage2SkillRegistryModel(
                        id="reg-skill-1",
                        tenant_id="tenant-a",
                        source="local",
                        skill_name="gator_hat_ugc_v1",
                        display_name="Gator Hat UGC V1",
                        workflow="reviews",
                        enabled=True,
                        sync_state="ready",
                        validation_status="valid",
                        created_by_user_id="u-op-a",
                        created_at=now,
                        updated_at=now,
                    ),
                ]
            )
            session.flush()
            session.add(
                RrugcStage2JobModel(
                    id="s4job-gh-1",
                    selected_candidate_ids_json=["cand-gh-1"],
                    selected_reference_snapshot_json={},
                    idempotency_key="idem-s4job-gh-1",
                    tenant_id="tenant-a",
                    source_plan_id="plan-gh-rev-1",
                    campaign_id="camp-gh-1",
                    source_revision="r1",
                    skill_source="local",
                    skill_name="gator_hat_ugc_v1",
                    status="completed",
                    output_remote_file_id="rf-s4-out-1",
                    output_content_type="image/jpeg",
                    created_by_user_id="u-op-a",
                    created_at=now,
                    completed_at=now,
                    updated_at=now,
                )
            )
            session.flush()
            session.add(
                RrugcStage3AnalysisModel(
                    id="s5ana-gh-1",
                    analysis_version="v1",
                    tenant_id="tenant-a",
                    stage2_job_id="s4job-gh-1",
                    status="ready",
                    final_score=0.93,
                    photorealism_score=0.95,
                    review_fit_score=0.91,
                    reviewer_name="Sarah M.",
                    star_rating=5,
                    review_text="Love my new Dog Mom cap! Fits great and stitching is crisp.",
                    created_at=now,
                    completed_at=now,
                    updated_at=now,
                )
            )

            repo = McpCredentialRepository(session)
            _, self.full_action_token = repo.create_credential(
                tenant_id="tenant-a",
                user_id="u-op-a",
                membership_id="m-op-a",
                name="GatorHats Full Action Key",
                allowed_permissions=[
                    "realistic_review_ugc.read",
                    "realistic_review_ugc.run",
                    "realistic_review_ugc.configure",
                    "assets.generate",
                    "typography_reference.read",
                    "typography_generate.run",
                    "typography_reference.upload",
                    "typography_reference.manage",
                ],
                allow_mutations=True,
                rate_limit_per_minute=200,
            )
            _, self.run_only_token = repo.create_credential(
                tenant_id="tenant-a",
                user_id="u-op-a",
                membership_id="m-op-a",
                name="GatorHats Run Without Configure",
                allowed_permissions=["realistic_review_ugc.read", "realistic_review_ugc.run"],
                allow_mutations=True,
                rate_limit_per_minute=200,
            )
            _, self.readonly_token = repo.create_credential(
                tenant_id="tenant-a",
                user_id="u-op-a",
                membership_id="m-op-a",
                name="GatorHats Read Only Key",
                allowed_permissions=["realistic_review_ugc.read", "realistic_review_ugc.run"],
                allow_mutations=False,
                rate_limit_per_minute=200,
            )
            _, self.tiktok_token = repo.create_credential(
                tenant_id="tenant-a",
                user_id="u-tt-a",
                membership_id="m-tt-a",
                name="TikTok Only Key",
                allowed_permissions=["realistic_review_ugc.read", "realistic_review_ugc.run"],
                allow_mutations=True,
                rate_limit_per_minute=200,
            )
            session.commit()

        self.settings = Settings(
            CAM_MCP_ENABLED=True,
            PUBLIC_APP_URL="https://creative-assets.ddns.net",
        )
        self.app = FastAPI()
        self.app.include_router(mcp_router)

    def tearDown(self) -> None:
        self.engine.dispose()

    def _call_tool(
        self,
        client: TestClient,
        token: str,
        tool_name: str,
        arguments: dict,
    ) -> tuple[bool, dict]:
        resp = client.post(
            "/api/v1/mcp",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": tool_name, "arguments": arguments},
            },
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        result = resp.json()["result"]
        payload = json.loads(result["content"][0]["text"])
        return bool(result["isError"]), payload

    def test_keyword_text_lookup_suggestions_intelligence_and_loox_export(self) -> None:
        with (
            patch("app.modules.mcp.router.get_settings", return_value=self.settings),
            patch("app.modules.mcp.auth.get_settings", return_value=self.settings),
            patch("app.modules.mcp.tools.get_settings", return_value=self.settings),
            patch("app.modules.mcp.auth.SessionLocal", self.factory),
            patch("app.modules.mcp.tools.SessionLocal", self.factory),
        ):
            client = TestClient(self.app)

            # 1. Resolve keyword dossier by exact keyword text (case-insensitive)
            is_err, kw_doc = self._call_tool(
                client,
                self.readonly_token,
                "cam_gatorhats_get_item",
                {"item_type": "keyword", "item_id": "  dog mom hat  "},
            )
            self.assertFalse(is_err, kw_doc)
            self.assertEqual(kw_doc["keyword"]["id"], "kw-dog-mom")
            self.assertEqual(kw_doc["keyword"]["search_volume"], 3600)

            # 2. Keyword autocomplete suggestions & global search intelligence
            is_err, sugg = self._call_tool(
                client,
                self.readonly_token,
                "cam_gatorhats_query",
                {"dataset": "keywords", "sub_type": "suggestions", "query": "dog"},
            )
            self.assertFalse(is_err, sugg)
            self.assertEqual(sugg["sub_type"], "suggestions")

            is_err, intel = self._call_tool(
                client,
                self.readonly_token,
                "cam_gatorhats_query",
                {"dataset": "keywords", "sub_type": "search_intelligence"},
            )
            self.assertFalse(is_err, intel)
            self.assertEqual(intel["sub_type"], "search_intelligence")

            # 3. Stage 5 Loox export & Stage 4 active/completions & Colorway readiness
            is_err, loox = self._call_tool(
                client,
                self.readonly_token,
                "cam_gatorhats_query",
                {"dataset": "stage5_reviews", "sub_type": "loox_export"},
            )
            self.assertFalse(is_err, loox)
            self.assertEqual(loox["total"], 1)
            self.assertIn("Dog Mom cap", json.dumps(loox["items"]))

            is_err, cw_ready = self._call_tool(
                client,
                self.readonly_token,
                "cam_gatorhats_query",
                {"dataset": "colorways", "sub_type": "readiness", "workflow": "products"},
            )
            self.assertFalse(is_err, cw_ready)
            self.assertEqual(cw_ready["sub_type"], "readiness")

    def test_full_gatorhats_ui_actions_idempotency_and_preview_gate(self) -> None:
        with (
            patch("app.modules.mcp.router.get_settings", return_value=self.settings),
            patch("app.modules.mcp.auth.get_settings", return_value=self.settings),
            patch("app.modules.mcp.tools.get_settings", return_value=self.settings),
            patch("app.modules.mcp.auth.SessionLocal", self.factory),
            patch("app.modules.mcp.tools.SessionLocal", self.factory),
        ):
            client = TestClient(self.app)

            # 1. Keyword actions by keyword text: unpick -> pick, scout feedback, research inbox, Stage 1 size/feedback
            is_err, unpicked = self._call_tool(
                client,
                self.full_action_token,
                "cam_gatorhats_keyword_action",
                {"action": "pick_keyword", "keyword": "dog mom hat", "picked": False},
            )
            self.assertFalse(is_err, unpicked)
            self.assertFalse(unpicked["result"]["picked"])

            is_err, repicked = self._call_tool(
                client,
                self.full_action_token,
                "cam_gatorhats_keyword_action",
                {"action": "pick_keyword", "keyword": "DOG MOM HAT", "picked": True},
            )
            self.assertFalse(is_err, repicked)
            self.assertTrue(repicked["result"]["picked"])

            is_err, fb = self._call_tool(
                client,
                self.full_action_token,
                "cam_gatorhats_keyword_action",
                {
                    "action": "set_keyword_scout_feedback",
                    "keyword": "dog mom hat",
                    "feedback_action": "suggested",
                    "scope": "keyword",
                },
            )
            self.assertFalse(is_err, fb)

            is_err, imp = self._call_tool(
                client,
                self.full_action_token,
                "cam_gatorhats_keyword_action",
                {
                    "action": "import_research_signals",
                    "signals": [
                        {
                            "source": "etsy",
                            "channel": "hats",
                            "title": "Embroidered Cat Dad Washed Cap",
                            "url": "https://www.etsy.com/listing/555",
                            "excerpt": "Distressed cat dad baseball cap",
                        }
                    ],
                },
            )
            self.assertFalse(is_err, imp)

            is_err, s1_size = self._call_tool(
                client,
                self.full_action_token,
                "cam_gatorhats_keyword_action",
                {
                    "action": "set_stage1_front_design_size",
                    "job_id": "kijob-dog-1",
                    "version": 1,
                    "front_design_size": 110,
                },
            )
            self.assertFalse(is_err, s1_size)
            self.assertEqual(s1_size["result"]["front_design_size"], 110)

            # 2. Dry-run preview does NOT mutate database
            is_err, preview = self._call_tool(
                client,
                self.full_action_token,
                "cam_gatorhats_products_action",
                {
                    "action": "create_product",
                    "sku": "GH-DRYRUN-01",
                    "name": "Dry Run Hat",
                    "dry_run": True,
                },
            )
            self.assertFalse(is_err, preview)
            self.assertEqual(preview["status"], "preview_confirmation_required")
            with self.factory() as s:
                self.assertIsNone(
                    s.scalar(select(RrugcProductModel).where(RrugcProductModel.sku == "GH-DRYRUN-01"))
                )

            # 3. Products actions + idempotency replay + conflict detection
            prod_args = {
                "action": "create_product",
                "sku": "GH-8869-NVY",
                "name": "Gator Navy Washed Cap",
                "color": "navy",
                "idempotency_key": "idem-create-navy-cap",
            }
            is_err, created_p = self._call_tool(
                client, self.full_action_token, "cam_gatorhats_products_action", prod_args
            )
            self.assertFalse(is_err, created_p)
            self.assertFalse(created_p["idempotent_replay"])
            prod_id = created_p["result"]["id"]

            is_err, replayed_p = self._call_tool(
                client, self.full_action_token, "cam_gatorhats_products_action", prod_args
            )
            self.assertFalse(is_err, replayed_p)
            self.assertTrue(replayed_p["idempotent_replay"])
            self.assertEqual(replayed_p["result"]["id"], prod_id)

            is_err, conflict_p = self._call_tool(
                client,
                self.full_action_token,
                "cam_gatorhats_products_action",
                {**prod_args, "name": "Different Payload With Same Idem Key"},
            )
            self.assertTrue(is_err)
            self.assertEqual(conflict_p["error"]["code"], "idempotency_conflict")

            is_err, fp = self._call_tool(
                client,
                self.full_action_token,
                "cam_gatorhats_products_action",
                {
                    "action": "save_front_placement",
                    "left": 0.24,
                    "top": 0.29,
                    "width": 0.52,
                    "height": 0.26,
                    "upper_line": 0.32,
                    "lower_line": 0.53,
                },
            )
            self.assertFalse(is_err, fp)

            # 4. Reviews & Ops actions: campaign, candidate feedback, Stage 4 queue, Cap Stack, Scout agent, Skill note
            is_err, camp = self._call_tool(
                client,
                self.full_action_token,
                "cam_gatorhats_reviews_and_ops_action",
                {
                    "action": "create_campaign",
                    "name": "MCP Created Dog Mom Campaign",
                    "query": "dog mom vintage cap selfie",
                },
            )
            self.assertFalse(is_err, camp)
            new_camp_id = camp["result"]["id"]

            is_err, bound = self._call_tool(
                client,
                self.full_action_token,
                "cam_gatorhats_reviews_and_ops_action",
                {
                    "action": "bind_campaign_product",
                    "campaign_id": new_camp_id,
                    "product_id": prod_id,
                },
            )
            self.assertFalse(is_err, bound)

            is_err, cand_fb = self._call_tool(
                client,
                self.full_action_token,
                "cam_gatorhats_reviews_and_ops_action",
                {
                    "action": "mark_candidate_ai_feedback",
                    "candidate_id": "cand-gh-1",
                    "label": "real",
                    "note": "Verified real selfie via MCP",
                },
            )
            self.assertFalse(is_err, cand_fb)

            is_err, q_pause = self._call_tool(
                client,
                self.full_action_token,
                "cam_gatorhats_reviews_and_ops_action",
                {"action": "set_stage4_queue_paused", "paused": True},
            )
            self.assertFalse(is_err, q_pause)
            self.assertTrue(q_pause["result"]["paused"])

            is_err, cap_fb = self._call_tool(
                client,
                self.full_action_token,
                "cam_gatorhats_reviews_and_ops_action",
                {
                    "action": "set_cap_stack_feedback",
                    "image_id": "capimg-1",
                    "label": "good",
                    "caps_count": 5,
                },
            )
            self.assertFalse(is_err, cap_fb)

            is_err, agent = self._call_tool(
                client,
                self.full_action_token,
                "cam_gatorhats_reviews_and_ops_action",
                {"action": "create_scout_agent", "name": "MCP-Win-Scout-01"},
            )
            self.assertFalse(is_err, agent)
            self.assertTrue(agent["result"].get("one_time_pairing_key"))
            self.assertNotIn("token_hash", json.dumps(agent))
            self.assertNotIn("agent_token", json.dumps(agent))

            is_err, skill_note = self._call_tool(
                client,
                self.full_action_token,
                "cam_gatorhats_reviews_and_ops_action",
                {
                    "action": "update_stage2_skill_note",
                    "registry_id": "reg-skill-1",
                    "note": "Updated via GatorHats MCP",
                },
            )
            self.assertFalse(is_err, skill_note)

            with self.factory() as s:
                audits = list(
                    s.scalars(
                        select(AuthAuditEventModel).where(
                            AuthAuditEventModel.tenant_id == "tenant-a",
                            AuthAuditEventModel.action == "mcp_gatorhats_mutation",
                        )
                    )
                )
            self.assertGreaterEqual(len(audits), 10)

    def test_security_boundaries_readonly_rbac_tiktokshop_and_cross_tenant_blocked(self) -> None:
        with (
            patch("app.modules.mcp.router.get_settings", return_value=self.settings),
            patch("app.modules.mcp.auth.get_settings", return_value=self.settings),
            patch("app.modules.mcp.tools.get_settings", return_value=self.settings),
            patch("app.modules.mcp.auth.SessionLocal", self.factory),
            patch("app.modules.mcp.tools.SessionLocal", self.factory),
        ):
            client = TestClient(self.app)

            # 1. Read-only key (allow_mutations=False) cannot mutate even if owner has .run
            is_err, ro_res = self._call_tool(
                client,
                self.readonly_token,
                "cam_gatorhats_keyword_action",
                {"action": "pick_keyword", "keyword": "dog mom hat", "picked": False},
            )
            self.assertTrue(is_err)
            self.assertEqual(ro_res["error"]["code"], "mutations_disabled")

            # 2. Run-only key lacking realistic_review_ugc.configure cannot modify skills
            is_err, no_cfg = self._call_tool(
                client,
                self.run_only_token,
                "cam_gatorhats_reviews_and_ops_action",
                {
                    "action": "update_stage2_skill_note",
                    "registry_id": "reg-skill-1",
                    "note": "Blocked",
                },
            )
            self.assertTrue(is_err)
            self.assertEqual(no_cfg["error"]["code"], "permission_required")

            # 3. TikTokShop-only user cannot call any GatorHats action tool
            is_err, tt_user = self._call_tool(
                client,
                self.tiktok_token,
                "cam_gatorhats_keyword_action",
                {"action": "pick_keyword", "keyword": "dog mom hat", "picked": False},
            )
            self.assertTrue(is_err)
            self.assertEqual(tt_user["error"]["code"], "navigation_access_required")

            # 4. GatorHats operator cannot mutate TikTokShop campaign, candidate, or source plan
            for tool_name, bad_args in (
                (
                    "cam_gatorhats_reviews_and_ops_action",
                    {"action": "archive_campaign", "campaign_id": "camp-tt-1"},
                ),
                (
                    "cam_gatorhats_reviews_and_ops_action",
                    {
                        "action": "mark_candidate_ai_feedback",
                        "candidate_id": "cand-tt-1",
                        "label": "real",
                    },
                ),
                (
                    "cam_gatorhats_products_action",
                    {
                        "action": "queue_colorway_batch",
                        "source_plan_ids": ["plan-tt-1"],
                    },
                ),
                # 5. Cross-tenant Tenant-B keyword & product IDs strictly hidden
                (
                    "cam_gatorhats_keyword_action",
                    {"action": "pick_keyword", "keyword_id": "kw-tenant-b", "picked": False},
                ),
                (
                    "cam_gatorhats_products_action",
                    {"action": "archive_product", "product_id": "prod-b-1"},
                ),
            ):
                is_err, blocked = self._call_tool(
                    client, self.full_action_token, tool_name, bad_args
                )
                self.assertTrue(is_err, f"Expected block for {bad_args}, got {blocked}")
                self.assertIn(blocked["error"]["code"], {"item_not_found", "http_404", "product_not_found"})


if __name__ == "__main__":
    unittest.main()
