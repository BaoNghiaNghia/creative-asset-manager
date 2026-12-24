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
from app.modules.assets.model import AssetModel
from app.modules.auth_persistence.model import TenantMembershipModel, TenantModel, UserModel
from app.modules.authorization.model import RoleModel
from app.modules.authorization.seed import seed_tenant_rbac
from app.modules.authorization.service import TenantAuthorizationService
from app.modules.etsy_spy.model import (
    EtsySpyAgent,
    EtsySpyBatch,
    EtsySpyBlacklist,
    EtsySpyColorFeedback,
    EtsySpyKeyword,
    EtsySpyLaterMatch,
    EtsySpyLaterSeed,
    EtsySpyListing,
    EtsySpyListingIdeaLifecycle,
    EtsySpyListingImage,
    EtsySpyListingImageDeletion,
    EtsySpyLog,
    EtsySpyParentKeyword,
    EtsySpyPicked,
    EtsySpyReviewReceipt,
    EtsySpySession,
    EtsySpySmsStatus,
    EtsySpyTrademark,
    EtsySpyWinKeyword,
)
from app.modules.etsy_spy.service import IMAGE_AGENT_NAME_PREFIX
from app.modules.mcp.repository import McpCredentialRepository
from app.modules.mcp.router import router as mcp_router
from app.modules.muse_bridge.model import CamMuseCommand, CamMuseJob
from app.modules.realistic_review_ugc.cap_stack_model import (
    RrugcCapStackControlModel,
    RrugcCapStackImageModel,
)
from app.modules.realistic_review_ugc.colorways import PRODUCTS_STAGE1_SELECTED_ROOT
from app.modules.realistic_review_ugc.model import (
    RrugcAiFeedbackModel,
    RrugcCampaignModel,
    RrugcCandidateModel,
    RrugcCodexAccountConfigModel,
    RrugcColorwayJobModel,
    RrugcDeliveryDestinationModel,
    RrugcDeliveryEventModel,
    RrugcDeliveryItemModel,
    RrugcDeliveryPackageModel,
    RrugcEcommerceJobModel,
    RrugcExportModel,
    RrugcFrontPlacementSettingModel,
    RrugcGenerationAttemptModel,
    RrugcImageOutputVersionModel,
    RrugcKeywordAgentOriginModel,
    RrugcKeywordCreativeBriefModel,
    RrugcKeywordImageJobModel,
    RrugcKeywordVolumeModel,
    RrugcProductModel,
    RrugcProductReferenceModel,
    RrugcProductVariantModel,
    RrugcProductsRunAllModel,
    RrugcReferenceAssetModel,
    RrugcReferenceSeedModel,
    RrugcReferenceSetItemModel,
    RrugcReferenceSetModel,
    RrugcResearchSignalModel,
    RrugcReviewTaskModel,
    RrugcScoutAgentModel,
    RrugcScoutQueryModel,
    RrugcScoutRunModel,
    RrugcSourcePlanModel,
    RrugcStage2JobModel,
    RrugcStage2SkillRegistryModel,
    RrugcStage2SkillVersionModel,
    RrugcStage3AnalysisModel,
    RrugcStage4QueueControlModel,
    RrugcStageSkillDefaultModel,
    RrugcSupervisorResultModel,
    RrugcThreeQuarterPlacementSettingModel,
    RrugcVisorAccentSelectionModel,
)
from app.modules.realistic_review_ugc.stage2 import TIKTOKSHOP_APPAREL_SKILL
from app.modules.realistic_review_ugc.typography_model import (
    RrugcTypographyAnalysisJobModel,
    RrugcTypographyPilotShortlistModel,
    RrugcTypographyReferenceModel,
    RrugcTypographyStyleDnaModel,
)
from app.modules.realistic_review_ugc.workspace import (
    RRUGC_SOURCE_ROOT_FOLDER_ID,
    TIKTOKSHOP_SOURCE_ROOT_FOLDER_ID,
)


class McpGatorHatsAndEtsySpyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_engine(
            "sqlite+pysqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.factory = sessionmaker(self.engine, class_=Session, expire_on_commit=False)
        now = datetime(2026, 12, 24, 6, 0, tzinfo=timezone.utc)

        with self.factory() as session:
            t_a = TenantModel(id="tenant-a", name="Tenant A", slug="tenant-a", status="active")
            t_b = TenantModel(id="tenant-b", name="Tenant B", slug="tenant-b", status="active")
            u_admin_a = UserModel(id="u-admin-a", primary_email="admin@a.test", status="active")
            u_viewer_a = UserModel(id="u-viewer-a", primary_email="viewer@a.test", status="active")
            u_etsy_a = UserModel(id="u-etsy-a", primary_email="etsy@a.test", status="active")
            u_tiktok_a = UserModel(id="u-tiktok-a", primary_email="tiktok@a.test", status="active")
            u_admin_b = UserModel(id="u-admin-b", primary_email="admin@b.test", status="active")
            session.add_all([t_a, t_b, u_admin_a, u_viewer_a, u_etsy_a, u_tiktok_a, u_admin_b])
            session.flush()

            m_admin_a = TenantMembershipModel(
                id="m-admin-a", tenant_id="tenant-a", user_id="u-admin-a", status="active"
            )
            m_viewer_a = TenantMembershipModel(
                id="m-viewer-a", tenant_id="tenant-a", user_id="u-viewer-a", status="active"
            )
            m_etsy_a = TenantMembershipModel(
                id="m-etsy-a",
                tenant_id="tenant-a",
                user_id="u-etsy-a",
                status="active",
                navigation_modules_json=["etsy-spy"],
            )
            m_tiktok_a = TenantMembershipModel(
                id="m-tiktok-a",
                tenant_id="tenant-a",
                user_id="u-tiktok-a",
                status="active",
                navigation_modules_json=["tiktokshop"],
            )
            m_admin_b = TenantMembershipModel(
                id="m-admin-b", tenant_id="tenant-b", user_id="u-admin-b", status="active"
            )
            session.add_all([m_admin_a, m_viewer_a, m_etsy_a, m_tiktok_a, m_admin_b])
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
                tenant_id="tenant-a", membership_id="m-admin-a", role_id=_role("tenant-a", "tenant_admin")
            )
            authz.assign_role(
                tenant_id="tenant-a", membership_id="m-viewer-a", role_id=_role("tenant-a", "viewer")
            )
            authz.assign_role(
                tenant_id="tenant-a", membership_id="m-etsy-a", role_id=_role("tenant-a", "viewer")
            )
            authz.assign_role(
                tenant_id="tenant-a", membership_id="m-tiktok-a", role_id=_role("tenant-a", "viewer")
            )
            authz.assign_role(
                tenant_id="tenant-b", membership_id="m-admin-b", role_id=_role("tenant-b", "tenant_admin")
            )
            # Create a custom role for viewer-a that also grants typography_reference.read
            typo_role = authz.create_custom_role(
                tenant_id="tenant-a",
                role_key="typo_reader",
                name="Typography Reader",
                permission_keys={"typography_reference.read"},
            )
            authz.assign_role(
                tenant_id="tenant-a", membership_id="m-viewer-a", role_id=typo_role.id
            )

            # ---------------- SEED ETSY SPY (TENANT A & TENANT B) ----------------
            session.add_all(
                [
                    EtsySpyAgent(
                        id="es-agent-a1",
                        tenant_id="tenant-a",
                        name="Win-Scout-01",
                        machine_label="WIN-01",
                        token_hash="SECRET_ETSY_AGENT_HASH_DO_NOT_LEAK",
                        active=True,
                        last_seen_at=now,
                        created_at=now,
                    ),
                    EtsySpyAgent(
                        id="es-img-a1",
                        tenant_id="tenant-a",
                        name=f"{IMAGE_AGENT_NAME_PREFIX}worker-01",
                        machine_label="IMG-01",
                        token_hash="SECRET_IMAGE_AGENT_HASH_DO_NOT_LEAK",
                        active=True,
                        last_seen_at=now,
                        created_at=now,
                    ),
                    EtsySpyAgent(
                        id="es-agent-b1",
                        tenant_id="tenant-b",
                        name="TenantB-Scout",
                        token_hash="SECRET_TENANT_B_AGENT_HASH",
                        active=True,
                        created_at=now,
                    ),
                    EtsySpySession(
                        tenant_id="tenant-a",
                        agent_id="es-agent-a1",
                        source_session_id="sess-christmas-01",
                        mode="discover",
                        status="running",
                        phase="search_scan",
                        keyword="christmas dog shirt",
                        revision=3,
                        started_at=now,
                        updated_at=now,
                    ),
                    EtsySpyBatch(
                        id="batch-a1",
                        tenant_id="tenant-a",
                        agent_id="es-agent-a1",
                        batch_id="b-001",
                        payload_sha256="1" * 64,
                        row_count=42,
                        received_at=now,
                    ),
                    EtsySpyKeyword(
                        tenant_id="tenant-a",
                        agent_id="es-agent-a1",
                        source_session_id="sess-christmas-01",
                        node_id="node-1",
                        keyword="christmas dog shirt",
                        depth=0,
                        priority=90.0,
                        status="done",
                        matched_count=12,
                        updated_at=now,
                    ),
                    EtsySpyKeyword(
                        tenant_id="tenant-b",
                        agent_id="es-agent-b1",
                        source_session_id="sess-b1",
                        node_id="node-b1",
                        keyword="tenant b private keyword",
                        status="done",
                        updated_at=now,
                    ),
                    EtsySpyParentKeyword(
                        tenant_id="tenant-a",
                        keyword_key="christmas dog shirt",
                        keyword="Christmas Dog Shirt",
                        priority=80,
                        source="manual",
                        created_at=now,
                        updated_at=now,
                    ),
                    EtsySpyWinKeyword(
                        tenant_id="tenant-a",
                        keyword_key="retro santa paws",
                        keyword="Retro Santa Paws",
                        created_at=now,
                    ),
                    EtsySpyBlacklist(
                        tenant_id="tenant-a",
                        phrase="official disney",
                        created_at=now,
                    ),
                    EtsySpyTrademark(
                        tenant_id="tenant-a",
                        agent_id="es-agent-a1",
                        check_id="tm-check-1",
                        kind="product",
                        keyword="christmas dog shirt",
                        title="Santa Paws Retro Tee",
                        status="no_match",
                        risk="low",
                        live_count=0,
                        dead_count=1,
                        matched_json=[
                            {
                                "markText": "SANTA PAWS VINTAGE CLUB",
                                "serialNumber": "98112233",
                                "liveStatus": "DEAD",
                            }
                        ],
                        source="uspto",
                        checked_at=now,
                    ),
                    # Eligible listing in tenant-a
                    EtsySpyListing(
                        tenant_id="tenant-a",
                        agent_id="es-agent-a1",
                        source_session_id="sess-christmas-01",
                        keyword="christmas dog shirt",
                        source_kind="search",
                        is_current=True,
                        has_search=True,
                        listing_key="1111222233",
                        title="Funny Christmas Dog Mama Shirt",
                        badge="bestseller",
                        search_badge="bestseller",
                        bought24h=18,
                        views24h=240,
                        in_carts=20,
                        item_reviews=55,
                        bestseller=True,
                        demand_score=88.5,
                        tm_key="tm-check-1",
                        observed_at=now,
                        updated_at=now,
                    ),
                    # Picked listing in tenant-a
                    EtsySpyListing(
                        tenant_id="tenant-a",
                        agent_id="es-agent-a1",
                        source_session_id="sess-christmas-01",
                        keyword="christmas dog shirt",
                        source_kind="search",
                        is_current=True,
                        has_search=True,
                        has_shop=True,
                        listing_key="1234567890",
                        title="Santa Paws Retro Tee",
                        badge="popular now",
                        bought24h=35,
                        views24h=510,
                        in_carts=25,
                        item_reviews=120,
                        bestseller=True,
                        demand_score=95.2,
                        tm_key="tm-check-1",
                        observed_at=now,
                        updated_at=now,
                    ),
                    # Later listing in tenant-a
                    EtsySpyListing(
                        tenant_id="tenant-a",
                        agent_id="es-agent-a1",
                        source_session_id="sess-christmas-01",
                        keyword="halloween dog shirt",
                        source_kind="shop",
                        is_current=True,
                        has_shop=True,
                        listing_key="2222333344",
                        title="Spooky Dog Lover Sweatshirt",
                        badge="bestseller",
                        bought24h=9,
                        views24h=110,
                        observed_at=now,
                        updated_at=now,
                    ),
                    # Foreign tenant-b listing
                    EtsySpyListing(
                        tenant_id="tenant-b",
                        agent_id="es-agent-b1",
                        source_session_id="sess-b1",
                        keyword="tenant b secret",
                        source_kind="search",
                        is_current=True,
                        has_search=True,
                        listing_key="9999999999",
                        title="Tenant B Confidential Listing",
                        observed_at=now,
                        updated_at=now,
                    ),
                    EtsySpyPicked(
                        tenant_id="tenant-a",
                        listing_key="1234567890",
                        picked_at=now,
                        listing_idea_draft={"title": "Santa Paws Draft"},
                    ),
                    EtsySpyLaterSeed(
                        tenant_id="tenant-a",
                        listing_key="2222333344",
                        title="Spooky Dog Lover Sweatshirt",
                        analysis_json={"topic": "halloween"},
                        created_at=now,
                    ),
                    EtsySpyLaterMatch(
                        tenant_id="tenant-a",
                        listing_key="2222333344",
                        seed_listing_key="2222333344",
                        score=92,
                        reason="topic_match",
                        state="matched",
                        updated_at=now,
                    ),
                    EtsySpyReviewReceipt(
                        tenant_id="tenant-a",
                        agent_id="es-agent-a1",
                        request_id="req-pick-1",
                        listing_key="1234567890",
                        action="pick",
                        keyword="christmas dog shirt",
                        evidence_hash="e" * 32,
                        payload_sha256="f" * 64,
                        outcome="applied",
                        confirmed_at=now,
                    ),
                    EtsySpyListingImage(
                        tenant_id="tenant-a",
                        listing_key="1234567890",
                        pack_id="sp-c1717001c1717001c1717001c1717001c1717001",
                        slot=1,
                        garment_code="C1717",
                        design_sha256="a" * 64,
                        source_sha256="b" * 64,
                        placement="front",
                        drive_folder_id="SECRET_DRIVE_FOLDER_ID_456",
                        drive_thumbnail_folder_id="SECRET_DRIVE_THUMB_FOLDER_789",
                        drive_manifest_id="SECRET_DRIVE_MANIFEST_012",
                        output_sha256="c" * 64,
                        thumbnail_sha256="d" * 64,
                        drive_file_id="SECRET_DRIVE_FILE_ID_123",
                        drive_thumbnail_id="SECRET_DRIVE_THUMB_ID_345",
                        native_width=2000,
                        native_height=2000,
                        sms_color_metadata={"color_id": "pepper"},
                        garment_color_observation={"observed": "Pepper"},
                        created_at=now,
                    ),
                    EtsySpyListingImageDeletion(
                        tenant_id="tenant-a",
                        listing_key="1234567890",
                        pack_id="sp-c1717001c1717001c1717001c1717001c1717001",
                        slot=9,
                        output_sha256="9" * 64,
                        deleted_at=now,
                    ),
                    EtsySpyColorFeedback(
                        event_id="cfb-1",
                        tenant_id="tenant-a",
                        listing_key="1234567890",
                        job_id="job-1",
                        asset_id="asset-1",
                        output_sha256="c" * 64,
                        color_id="pepper",
                        action="select",
                        scope="listing",
                        print_method="dtg",
                        created_at=now,
                    ),
                    EtsySpySmsStatus(
                        tenant_id="tenant-a",
                        listing_key="1234567890",
                        status="sent",
                        sms_code="IDEA-1001",
                        sms_id="sms-uuid-1",
                        sent_at=now,
                        updated_at=now,
                    ),
                    EtsySpyListingIdeaLifecycle(
                        tenant_id="tenant-a",
                        listing_key="1234567890",
                        idea_id="idea-uuid-1",
                        idea_code="IDEA-1001",
                        status="unlisted",
                        workflow="dtg",
                        observed_at=now,
                        evidence="sms_webhook",
                    ),
                    EtsySpyLog(
                        tenant_id="tenant-a",
                        agent_id="es-agent-a1",
                        event_id="ev-1",
                        source_session_id="sess-christmas-01",
                        event_at=now,
                        level="info",
                        source="scout",
                        phase="search_scan",
                        keyword="christmas dog shirt",
                        message="Scanned page 1 successfully",
                    ),
                ]
            )
            session.flush()
            session.add(
                CamMuseJob(
                    tenant_id="tenant-a",
                    listing_key="1234567890",
                    picked_at=now,
                    title="Santa Paws Retro Tee",
                    keyword="christmas dog shirt",
                    artwork_sha256="a" * 64,
                    source_state="ready",
                    status="completed",
                    lease_hash="SECRET_MUSE_LEASE_HASH_999",
                    attempts=1,
                    output_receipts={"video_sha256": "7" * 64},
                    created_at=now,
                    updated_at=now,
                )
            )
            session.flush()
            session.add(
                CamMuseCommand(
                    tenant_id="tenant-a",
                    command_id="cmd-1",
                    listing_key="1234567890",
                    action="create_video",
                    request_id="muse-req-1",
                    status="completed",
                    phase="create_video",
                    artwork_sha256="a" * 64,
                    lease_hash="SECRET_CMD_LEASE_HASH_888",
                    attempts=1,
                    details={"fps": 30},
                    created_at=now,
                    updated_at=now,
                )
            )

            # ---------------- SEED GATORHATS + TIKTOKSHOP + TENANT B ----------------
            kw_a = RrugcKeywordVolumeModel(
                id="kw-gator-1",
                tenant_id="tenant-a",
                keyword="dog mom hat",
                keyword_normalized="dog mom hat",
                search_volume=2400,
                competition="LOW",
                cpc_low=0.45,
                cpc_high=1.20,
                picked=True,
                picked_at=now,
                trademark_status="no_match",
                fetched_at=now,
                last_requested_at=now,
                created_at=now,
                updated_at=now,
            )
            kw_b = RrugcKeywordVolumeModel(
                id="kw-tenant-b",
                tenant_id="tenant-b",
                keyword="tenant b secret hat",
                keyword_normalized="tenant b secret hat",
                search_volume=9900,
                picked=True,
                fetched_at=now,
                last_requested_at=now,
                created_at=now,
                updated_at=now,
            )
            prod_a = RrugcProductModel(
                id="prod-gator-1",
                tenant_id="tenant-a",
                sku="GH-8869-BLK",
                name="Gator Vintage Washed Cap",
                product_type="hat",
                color="natural-black",
                brand="GatorHats",
                status="active",
                created_by_user_id="u-admin-a",
                created_at=now,
                updated_at=now,
            )
            prod_b = RrugcProductModel(
                id="prod-tenant-b",
                tenant_id="tenant-b",
                sku="TB-SECRET",
                name="Tenant B Hat",
                product_type="hat",
                status="active",
                created_by_user_id="u-admin-b",
                created_at=now,
                updated_at=now,
            )
            asset_cat_a = AssetModel(
                id="cat-asset-a1",
                tenant_id="tenant-a",
                content_hash="5" * 64,
                mime_type="image/png",
                size_bytes=4096,
            )
            session.add_all([kw_a, kw_b, prod_a, prod_b, asset_cat_a])
            session.flush()

            var_a = RrugcProductVariantModel(
                id="var-gator-1",
                tenant_id="tenant-a",
                product_id="prod-gator-1",
                source_variant_id="sv-1",
                sku="GH-8869-BLK-OS",
                name="Natural Black / One Size",
                color="natural-black",
                status="active",
                created_at=now,
                updated_at=now,
            )
            pref_a = RrugcProductReferenceModel(
                id="pref-gator-1",
                tenant_id="tenant-a",
                product_id="prod-gator-1",
                variant_id="var-gator-1",
                view_type="front",
                version=1,
                status="active",
                content_hash="4" * 64,
                content_type="image/png",
                size_bytes=2048,
                width=1200,
                height=1500,
                image_format="png",
                created_by_user_id="u-admin-a",
                created_at=now,
            )
            camp_gator = RrugcCampaignModel(
                id="camp-gator-1",
                tenant_id="tenant-a",
                name="GatorHats Dog Mom UGC",
                query="dog mom baseball cap selfie",
                product_id="prod-gator-1",
                status="running",
                scout_token_hash="SECRET_GATOR_CAMP_SCOUT_HASH",
                created_by_user_id="u-admin-a",
                created_at=now,
                updated_at=now,
            )
            camp_tiktok = RrugcCampaignModel(
                id="camp-tiktok-1",
                tenant_id="tenant-a",
                name="TikTokShop Apparel Secret Campaign",
                query="oversized graphic tee mirror selfie",
                status="running",
                scout_token_hash="SECRET_TIKTOK_CAMP_SCOUT_HASH",
                created_by_user_id="u-admin-a",
                created_at=now,
                updated_at=now,
            )
            session.add_all([var_a, pref_a, camp_gator, camp_tiktok])
            session.flush()

            plan_reviews = RrugcSourcePlanModel(
                id="plan-gator-rev-1",
                tenant_id="tenant-a",
                root_folder_id=RRUGC_SOURCE_ROOT_FOLDER_ID,
                source_file_id="gdrive-rev-file-1",
                source_relative_path="DogMom/dog-mom-hat.png",
                source_name="dog-mom-hat.png",
                source_mime_type="image/png",
                source_revision="rev-1",
                status="ready",
                campaign_id="camp-gator-1",
                created_by_user_id="u-admin-a",
                created_at=now,
                updated_at=now,
            )
            plan_products = RrugcSourcePlanModel(
                id="plan-gator-prod-1",
                tenant_id="tenant-a",
                root_folder_id=PRODUCTS_STAGE1_SELECTED_ROOT,
                source_file_id="stage1-sel-file-1",
                source_relative_path="Selected/dog-mom-artwork.png",
                source_name="dog-mom-artwork.png",
                source_mime_type="image/png",
                source_revision="rev-p1",
                status="ready",
                created_by_user_id="u-admin-a",
                created_at=now,
                updated_at=now,
            )
            plan_tiktok = RrugcSourcePlanModel(
                id="plan-tiktok-1",
                tenant_id="tenant-a",
                root_folder_id=TIKTOKSHOP_SOURCE_ROOT_FOLDER_ID,
                source_file_id="tiktok-file-1",
                source_relative_path="Apparel/tiktok-tee.png",
                source_name="tiktok-tee.png",
                source_mime_type="image/png",
                source_revision="rev-tt1",
                status="ready",
                campaign_id="camp-tiktok-1",
                created_by_user_id="u-admin-a",
                created_at=now,
                updated_at=now,
            )
            session.add_all([plan_reviews, plan_products, plan_tiktok])
            session.flush()

            session.add_all(
                [
                    RrugcKeywordAgentOriginModel(
                        id="orig-1",
                        tenant_id="tenant-a",
                        keyword_normalized="dog mom hat",
                        agent_key="pinterest-scout",
                        agent_name="Pinterest Scout",
                        source_platform="pinterest",
                        source_channel="quotes",
                        evidence_hash="8" * 64,
                        first_seen_at=now,
                    ),
                    RrugcResearchSignalModel(
                        id="sig-1",
                        tenant_id="tenant-a",
                        fingerprint="7" * 64,
                        source="reddit",
                        channel="r/dogmom",
                        url="https://example.com/post/1",
                        title="Best embroidered dog mom cap ideas",
                        excerpt="Vintage distressed dog mom cap",
                        status="approved",
                        keyword="dog mom hat",
                        created_by_user_id="u-admin-a",
                        created_at=now,
                    ),
                    RrugcKeywordCreativeBriefModel(
                        id="brief-1",
                        tenant_id="tenant-a",
                        keyword_id="kw-gator-1",
                        keyword_sha256="6" * 64,
                        prompt_version="v3.1",
                        status="completed",
                        brief_json={"headline": "DOG MOM", "layout": "arched"},
                        created_at=now,
                        updated_at=now,
                        completed_at=now,
                    ),
                    RrugcKeywordImageJobModel(
                        id="kijob-1",
                        tenant_id="tenant-a",
                        keyword_id="kw-gator-1",
                        keyword_text="dog mom hat",
                        skill_source="local",
                        skill_name="hat_embroidery_v1",
                        prompt_text="Arched vintage embroidery DOG MOM",
                        status="completed",
                        output_remote_file_id="rfile-stage1-1",
                        output_content_type="image/png",
                        output_width=1024,
                        output_height=1024,
                        created_by_user_id="u-admin-a",
                        created_at=now,
                        updated_at=now,
                        completed_at=now,
                    ),
                    RrugcImageOutputVersionModel(
                        id="outver-s1-1",
                        tenant_id="tenant-a",
                        stage="stage1",
                        job_id="kijob-1",
                        version=1,
                        front_design_size=95,
                        output_name="dog-mom-v1.png",
                        remote_file_id="rfile-stage1-1",
                        content_type="image/png",
                        size_bytes=50000,
                        width=1024,
                        height=1024,
                        created_at=now,
                    ),
                    RrugcFrontPlacementSettingModel(
                        tenant_id="tenant-a",
                        guide_left=0.25,
                        guide_top=0.30,
                        guide_width=0.50,
                        guide_height=0.25,
                        upper_line=0.33,
                        lower_line=0.52,
                        revision=2,
                        updated_at=now,
                    ),
                    RrugcThreeQuarterPlacementSettingModel(
                        tenant_id="tenant-a",
                        color_key="natural-black",
                        corners_json=[[0.2, 0.3], [0.7, 0.3], [0.7, 0.55], [0.2, 0.55]],
                        revision=1,
                        updated_at=now,
                    ),
                    RrugcVisorAccentSelectionModel(
                        id="visor-1",
                        tenant_id="tenant-a",
                        source_plan_id="plan-gator-prod-1",
                        source_revision="rev-p1",
                        material_remote_file_id="mat-1",
                        reference_sha256="2" * 64,
                        algorithm_version="v1",
                        mask_png=b"\x89PNG_RAW_BINARY_MASK_DO_NOT_DUMP",
                        mask_sha256="3" * 64,
                        layer_sha256="4" * 64,
                        selection_method="ml_ rope",
                        selected_pixels=1200,
                        thread_pixels=4800,
                        created_at=now,
                    ),
                    RrugcEcommerceJobModel(
                        id="ecom-job-1",
                        tenant_id="tenant-a",
                        source_plan_id="plan-gator-prod-1",
                        source_revision="rev-p1",
                        stage="slot1_front",
                        color_key="natural-black",
                        stock_sha256="a" * 64,
                        skill_source="local",
                        skill_name="ecom_front_v1",
                        status="completed",
                        output_remote_file_id="rfile-ecom-1",
                        output_width=1600,
                        output_height=2000,
                        created_by_user_id="u-admin-a",
                        created_at=now,
                        updated_at=now,
                    ),
                    RrugcEcommerceJobModel(
                        id="ecom-tiktok-1",
                        tenant_id="tenant-a",
                        source_plan_id="plan-tiktok-1",
                        source_revision="rev-tt1",
                        stage="slot1_front",
                        color_key="black",
                        stock_sha256="b" * 64,
                        skill_source="local",
                        skill_name="tiktok_ecom",
                        status="completed",
                        created_by_user_id="u-admin-a",
                        created_at=now,
                        updated_at=now,
                    ),
                    RrugcProductsRunAllModel(
                        id="runall-1",
                        tenant_id="tenant-a",
                        source_plan_id="plan-gator-prod-1",
                        source_revision="rev-p1",
                        color_key="natural-black",
                        started_by_user_id="u-admin-a",
                        colorway_skill_json={"skill_name": "cw_v1"},
                        status="completed",
                        current_slot=7,
                        created_at=now,
                        updated_at=now,
                    ),
                    RrugcColorwayJobModel(
                        id="cw-job-1",
                        tenant_id="tenant-a",
                        source_plan_id="plan-gator-prod-1",
                        source_revision="rev-p1",
                        color_key="vintage-navy",
                        stock_sha256="c" * 64,
                        skill_source="local",
                        skill_name="colorway_v1",
                        status="completed",
                        output_remote_file_id="rfile-cw-1",
                        created_by_user_id="u-admin-a",
                        created_at=now,
                        updated_at=now,
                    ),
                    RrugcCandidateModel(
                        id="cand-gator-1",
                        tenant_id="tenant-a",
                        campaign_id="camp-gator-1",
                        source_key="pin-gator-1",
                        pin_url="https://pinterest.com/pin/1001",
                        image_url="https://i.pinimg.com/1001.jpg",
                        alt_text="Woman wearing dog mom cap outdoors",
                        status="approved",
                        final_score=0.91,
                        ai_manual_label="real",
                        created_at=now,
                        updated_at=now,
                    ),
                    RrugcCandidateModel(
                        id="cand-tiktok-1",
                        tenant_id="tenant-a",
                        campaign_id="camp-tiktok-1",
                        source_key="pin-tiktok-1",
                        pin_url="https://pinterest.com/pin/2002",
                        image_url="https://i.pinimg.com/2002.jpg",
                        alt_text="TikTokShop tee selfie",
                        status="approved",
                        final_score=0.95,
                        created_at=now,
                        updated_at=now,
                    ),
                    RrugcStage4QueueControlModel(
                        tenant_id="tenant-a",
                        paused=False,
                        updated_at=now,
                    ),
                    RrugcStage2JobModel(
                        id="st4-gator-1",
                        tenant_id="tenant-a",
                        source_plan_id="plan-gator-rev-1",
                        campaign_id="camp-gator-1",
                        source_revision="rev-1",
                        skill_name="gator_ugc_swap_v2",
                        selected_candidate_ids_json=["cand-gator-1"],
                        selected_reference_snapshot_json=[],
                        status="completed",
                        idempotency_key="idem-st4-gator-1",
                        output_remote_file_id="rfile-st4-1",
                        created_by_user_id="u-admin-a",
                        created_at=now,
                        updated_at=now,
                        completed_at=now,
                    ),
                    RrugcStage2JobModel(
                        id="st4-tiktok-1",
                        tenant_id="tenant-a",
                        source_plan_id="plan-tiktok-1",
                        campaign_id="camp-tiktok-1",
                        source_revision="rev-tt1",
                        skill_name=TIKTOKSHOP_APPAREL_SKILL,
                        selected_candidate_ids_json=["cand-tiktok-1"],
                        selected_reference_snapshot_json=[],
                        status="completed",
                        idempotency_key="idem-st4-tiktok-1",
                        created_by_user_id="u-admin-a",
                        created_at=now,
                        updated_at=now,
                    ),
                ]
            )
            session.flush()

            session.add_all(
                [
                    RrugcAiFeedbackModel(
                        id="aifb-1",
                        tenant_id="tenant-a",
                        campaign_id="camp-gator-1",
                        candidate_id="cand-gator-1",
                        label="real",
                        note="Authentic phone selfie",
                        ai_risk_score=0.04,
                        created_by_user_id="u-admin-a",
                        created_at=now,
                    ),
                    RrugcStage3AnalysisModel(
                        id="st5-ana-1",
                        tenant_id="tenant-a",
                        stage2_job_id="st4-gator-1",
                        analysis_version="v1",
                        status="ready",
                        final_score=0.93,
                        photorealism_score=0.94,
                        review_fit_score=0.92,
                        reviewer_name="Sarah M.",
                        star_rating=5,
                        review_text="Love my new Dog Mom hat! Fits great.",
                        completed_at=now,
                        created_at=now,
                        updated_at=now,
                    ),
                    RrugcGenerationAttemptModel(
                        id="gen-att-1",
                        tenant_id="tenant-a",
                        campaign_id="camp-gator-1",
                        candidate_id="cand-gator-1",
                        product_id="prod-gator-1",
                        product_revision=1,
                        product_snapshot_json={"sku": "GH-8869-BLK"},
                        product_reference_snapshot_json=[],
                        worker_skill_version="ugc-v1",
                        status="completed",
                        idempotency_key="idem-gen-1",
                        created_by_user_id="u-admin-a",
                        created_at=now,
                        updated_at=now,
                    ),
                ]
            )
            session.flush()

            session.add(
                RrugcSupervisorResultModel(
                    id="sup-res-1",
                    tenant_id="tenant-a",
                    campaign_id="camp-gator-1",
                    generation_attempt_id="gen-att-1",
                    candidate_id="cand-gator-1",
                    product_id="prod-gator-1",
                    supervisor_skill_version="sup-v1",
                    status="pass",
                    summary="Clean embroidery geometry",
                    created_at=now,
                    updated_at=now,
                )
            )
            session.flush()

            session.add(
                RrugcReviewTaskModel(
                    id="rev-task-1",
                    tenant_id="tenant-a",
                    campaign_id="camp-gator-1",
                    candidate_id="cand-gator-1",
                    product_id="prod-gator-1",
                    generation_attempt_id="gen-att-1",
                    supervisor_result_id="sup-res-1",
                    queue_reason="supervisor_pass",
                    status="approved",
                    created_at=now,
                    updated_at=now,
                )
            )
            session.flush()

            session.add(
                RrugcExportModel(
                    id="exp-1",
                    tenant_id="tenant-a",
                    campaign_id="camp-gator-1",
                    generation_attempt_id="gen-att-1",
                    review_task_id="rev-task-1",
                    catalog_asset_id="cat-asset-a1",
                    content_hash="5" * 64,
                    storage_provider="google_drive",
                    remote_file_id="rfile-exp-1",
                    status="exported",
                    requested_by_user_id="u-admin-a",
                    exported_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
            session.add(
                RrugcDeliveryDestinationModel(
                    id="dest-1",
                    tenant_id="tenant-a",
                    name="GatorHats Loox Export Folder",
                    kind="google_drive_folder",
                    target_ref="folder-loox-1",
                    active=True,
                    created_by_user_id="u-admin-a",
                    created_at=now,
                    updated_at=now,
                )
            )
            session.flush()

            session.add(
                RrugcDeliveryPackageModel(
                    id="pkg-1",
                    tenant_id="tenant-a",
                    campaign_id="camp-gator-1",
                    destination_id="dest-1",
                    idempotency_key="idem-pkg-1",
                    status="delivered",
                    export_count=1,
                    delivered_count=1,
                    created_by_user_id="u-admin-a",
                    delivered_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
            session.flush()

            session.add_all(
                [
                    RrugcDeliveryItemModel(
                        id="ditem-1",
                        tenant_id="tenant-a",
                        package_id="pkg-1",
                        export_id="exp-1",
                        catalog_asset_id="cat-asset-a1",
                        source_remote_file_id="rfile-exp-1",
                        status="delivered",
                        delivered_at=now,
                        created_at=now,
                        updated_at=now,
                    ),
                    RrugcDeliveryEventModel(
                        id="dev-1",
                        tenant_id="tenant-a",
                        campaign_id="camp-gator-1",
                        package_id="pkg-1",
                        event_type="package_delivered",
                        severity="info",
                        message="Delivered 1 export",
                        idempotency_key="idem-dev-1",
                        created_at=now,
                    ),
                    RrugcCapStackControlModel(
                        tenant_id="tenant-a",
                        enabled=True,
                        run_created=5,
                        updated_at=now,
                    ),
                    RrugcCapStackImageModel(
                        id="cap-verified-1",
                        tenant_id="tenant-a",
                        pin_key="pin-cs-1",
                        pin_url="https://pinterest.com/pin/3001",
                        image_url="https://i.pinimg.com/3001.jpg",
                        alt_text="Stack of 3 washed dad caps",
                        source_query="stacked baseball caps",
                        caps_detected=3,
                        count_confidence=0.96,
                        count_status="counted",
                        is_cap_stack=True,
                        ai_suspected=False,
                        manual_label="good",
                        created_at=now,
                        updated_at=now,
                    ),
                    RrugcCapStackImageModel(
                        id="cap-pending-2",
                        tenant_id="tenant-a",
                        pin_key="pin-cs-2",
                        pin_url="https://pinterest.com/pin/3002",
                        image_url="https://i.pinimg.com/3002.jpg",
                        alt_text="Unverified cap photo",
                        count_status="pending",
                        created_at=now,
                        updated_at=now,
                    ),
                    RrugcReferenceAssetModel(
                        id="ref-asset-1",
                        tenant_id="tenant-a",
                        source_type="upload",
                        source_key="upload-ref-1",
                        original_filename="vintage-arch-sample.png",
                        source_campaign_id="camp-gator-1",
                        reference_type="artwork",
                        status="ready",
                        content_hash="e" * 64,
                        remote_file_id="rfile-ref-1",
                        created_by_user_id="u-admin-a",
                        created_at=now,
                        updated_at=now,
                    ),
                    RrugcReferenceAssetModel(
                        id="ref-asset-2",
                        tenant_id="tenant-a",
                        source_type="upload",
                        source_key="upload-ref-2",
                        original_filename="private-admin-typo.png",
                        reference_type="artwork",
                        status="ready",
                        content_hash="d" * 64,
                        remote_file_id="rfile-ref-2",
                        created_by_user_id="u-admin-a",
                        created_at=now,
                        updated_at=now,
                    ),
                ]
            )
            session.flush()

            session.add(
                RrugcReferenceSetModel(
                    id="ref-set-1",
                    tenant_id="tenant-a",
                    name="Dog Mom Style Pack",
                    campaign_id="camp-gator-1",
                    status="active",
                    created_by_user_id="u-admin-a",
                    created_at=now,
                    updated_at=now,
                )
            )
            session.add(
                RrugcStage2SkillRegistryModel(
                    id="skill-reg-1",
                    tenant_id="tenant-a",
                    source="local",
                    skill_name="gator_ugc_swap_v2",
                    display_name="Gator UGC Swap V2",
                    workflow="reviews",
                    enabled=True,
                    default_version="2.0",
                    latest_version="2.0",
                    synced_version="2.0",
                    sync_state="ready",
                    validation_status="valid",
                    created_at=now,
                    updated_at=now,
                )
            )
            session.add_all(
                [
                    RrugcScoutAgentModel(
                        id="scout-gator-1",
                        tenant_id="tenant-a",
                        name="Gator-Pin-Scout-1",
                        token_hash="SECRET_RRUGC_GATOR_SCOUT_HASH",
                        workspace="gatorhats",
                        status="ready",
                        active=True,
                        created_by_user_id="u-admin-a",
                        created_at=now,
                        updated_at=now,
                    ),
                    RrugcScoutAgentModel(
                        id="scout-tiktok-1",
                        tenant_id="tenant-a",
                        name="TikTok-Pin-Scout-1",
                        token_hash="SECRET_RRUGC_TIKTOK_SCOUT_HASH",
                        workspace="tiktokshop",
                        status="ready",
                        active=True,
                        created_by_user_id="u-admin-a",
                        created_at=now,
                        updated_at=now,
                    ),
                    RrugcScoutQueryModel(
                        id="sq-1",
                        tenant_id="tenant-a",
                        query="dog mom cap outfit",
                        query_normalized="dog mom cap outfit",
                        lane="seed",
                        completed_cycles=2,
                        scanned_pins=80,
                        found_quotes=14,
                        new_keywords=5,
                        lease_token="SECRET_SCOUT_QUERY_LEASE_TOKEN",
                        created_at=now,
                        updated_at=now,
                    ),
                    RrugcCodexAccountConfigModel(
                        tenant_id="tenant-a",
                        account_id="codex-primary",
                        display_name="Primary Codex Worker",
                        enabled=True,
                        max_concurrent=2,
                        stages_json=["stage1", "ecommerce"],
                        updated_at=now,
                    ),
                ]
            )
            session.flush()

            session.add_all(
                [
                    RrugcReferenceSetItemModel(
                        id="ref-set-item-1",
                        tenant_id="tenant-a",
                        reference_set_id="ref-set-1",
                        reference_asset_id="ref-asset-1",
                        role="lighting",
                        position=0,
                        created_at=now,
                        updated_at=now,
                    ),
                    RrugcReferenceSeedModel(
                        id="ref-seed-1",
                        tenant_id="tenant-a",
                        campaign_id="camp-gator-1",
                        reference_asset_id="ref-asset-1",
                        profile_key="outdoor",
                        label="positive",
                        created_by_user_id="u-admin-a",
                        created_at=now,
                        updated_at=now,
                    ),
                    RrugcStage2SkillVersionModel(
                        id="skill-ver-1",
                        tenant_id="tenant-a",
                        registry_id="skill-reg-1",
                        version="2.0",
                        is_default=True,
                        is_synced=True,
                        status="available",
                        created_at=now,
                    ),
                    RrugcStageSkillDefaultModel(
                        tenant_id="tenant-a",
                        stage="stage4",
                        registry_id="skill-reg-1",
                        updated_at=now,
                    ),
                    RrugcScoutRunModel(
                        id="srun-gator-1",
                        tenant_id="tenant-a",
                        campaign_id="camp-gator-1",
                        agent_id="scout-gator-1",
                        status="completed",
                        query="dog mom baseball cap selfie",
                        target_count=50,
                        max_scroll_batches=5,
                        auto_import=True,
                        submitted_count=20,
                        created_count=18,
                        started_at=now,
                        completed_at=now,
                        created_at=now,
                        updated_at=now,
                    ),
                    RrugcTypographyReferenceModel(
                        id="typo-ws-1",
                        tenant_id="tenant-a",
                        workspace_id="tenant-a",
                        asset_id="ref-asset-1",
                        content_hash="e" * 64,
                        source_type="upload",
                        source_rights_status="owned",
                        privacy="workspace",
                        scope="workspace",
                        influence="balanced",
                        preference="positive",
                        priority=25,
                        tags_json=["varsity", "arch"],
                        analysis_status="ready",
                        editorial_status="approved",
                        created_by_user_id="u-admin-a",
                        created_at=now,
                        updated_at=now,
                    ),
                    RrugcTypographyReferenceModel(
                        id="typo-priv-admin",
                        tenant_id="tenant-a",
                        workspace_id="tenant-a",
                        asset_id="ref-asset-2",
                        content_hash="d" * 64,
                        source_type="upload",
                        source_rights_status="owned",
                        privacy="private",
                        scope="workspace",
                        influence="balanced",
                        preference="neutral",
                        priority=0,
                        tags_json=["private"],
                        analysis_status="ready",
                        editorial_status="candidate",
                        created_by_user_id="u-admin-a",
                        created_at=now,
                        updated_at=now,
                    ),
                ]
            )
            session.flush()

            session.add_all(
                [
                    RrugcTypographyPilotShortlistModel(
                        id="typo-slot-1",
                        tenant_id="tenant-a",
                        reference_id="typo-ws-1",
                        slot=1,
                        selected_by_user_id="u-admin-a",
                        selected_at=now,
                    ),
                    RrugcTypographyStyleDnaModel(
                        id="typo-dna-1",
                        tenant_id="tenant-a",
                        reference_id="typo-ws-1",
                        analyzer_version="g3.0",
                        image_hash="e" * 64,
                        typography_region_json={"x": 0.1, "y": 0.2, "w": 0.8, "h": 0.4},
                        style_family="collegiate_arch",
                        font_mood_json={"serif": True, "weight": "bold"},
                        layout_graph_json={"lines": 2},
                        overlap_rules_json=[],
                        color_description="Cream thread on washed charcoal",
                        confidence=0.92,
                        analyzed_at=now,
                    ),
                    RrugcTypographyAnalysisJobModel(
                        id="typo-job-1",
                        tenant_id="tenant-a",
                        reference_id="typo-ws-1",
                        analyzer_version="g3.0",
                        image_hash="e" * 64,
                        status="completed",
                        attempt_count=1,
                        lease_token="SECRET_TYPO_JOB_LEASE_TOKEN",
                        created_at=now,
                        updated_at=now,
                    ),
                ]
            )
            session.flush()

            # Mint MCP credentials for testing
            cred_repo = McpCredentialRepository(session)
            _, self.admin_a_token = cred_repo.create_credential(
                tenant_id="tenant-a",
                user_id="u-admin-a",
                membership_id="m-admin-a",
                name="Admin A Full Read",
                allowed_permissions=[
                    "assets.read",
                    "search.read",
                    "realistic_review_ugc.read",
                    "etsy_spy.read",
                    "typography_reference.read",
                ],
                rate_limit_per_minute=500,
            )
            _, self.viewer_a_token = cred_repo.create_credential(
                tenant_id="tenant-a",
                user_id="u-viewer-a",
                membership_id="m-viewer-a",
                name="Viewer A Gator+Typo",
                allowed_permissions=[
                    "assets.read",
                    "realistic_review_ugc.read",
                    "typography_reference.read",
                ],
                rate_limit_per_minute=500,
            )
            _, self.etsy_only_token = cred_repo.create_credential(
                tenant_id="tenant-a",
                user_id="u-etsy-a",
                membership_id="m-etsy-a",
                name="Etsy Spy Scoped Key",
                allowed_permissions=["etsy_spy.read", "realistic_review_ugc.read"],
                rate_limit_per_minute=500,
            )
            _, self.tiktok_only_token = cred_repo.create_credential(
                tenant_id="tenant-a",
                user_id="u-tiktok-a",
                membership_id="m-tiktok-a",
                name="TikTokShop Key Attempting GatorHats",
                allowed_permissions=["assets.read", "realistic_review_ugc.read", "etsy_spy.read"],
                rate_limit_per_minute=500,
            )
            session.commit()

    def tearDown(self) -> None:
        self.engine.dispose()

    def _call(self, token: str, tool_name: str, arguments: dict | None = None) -> tuple[bool, dict, str]:
        enabled = Settings(CAM_MCP_ENABLED=True)
        api = FastAPI()
        api.state.settings = enabled
        api.include_router(mcp_router)
        client = TestClient(api)
        resp = client.post(
            "/api/v1/mcp",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "jsonrpc": "2.0",
                "id": "rpc-1",
                "method": "tools/call",
                "params": {"name": tool_name, "arguments": arguments or {}},
            },
        )
        self.assertEqual(resp.status_code, 200)
        result = resp.json()["result"]
        raw_text = result["content"][0]["text"]
        return bool(result.get("isError")), json.loads(raw_text), raw_text

    def _assert_no_secrets(self, serialized: str) -> None:
        forbidden_substrings = (
            "SECRET_ETSY_AGENT_HASH_DO_NOT_LEAK",
            "SECRET_IMAGE_AGENT_HASH_DO_NOT_LEAK",
            "SECRET_TENANT_B_AGENT_HASH",
            "SECRET_DRIVE_FILE_ID_123",
            "SECRET_DRIVE_FOLDER_ID_456",
            "SECRET_DRIVE_THUMB_FOLDER_789",
            "SECRET_DRIVE_MANIFEST_012",
            "SECRET_DRIVE_THUMB_ID_345",
            "SECRET_MUSE_LEASE_HASH_999",
            "SECRET_CMD_LEASE_HASH_888",
            "SECRET_GATOR_CAMP_SCOUT_HASH",
            "SECRET_TIKTOK_CAMP_SCOUT_HASH",
            "SECRET_RRUGC_GATOR_SCOUT_HASH",
            "SECRET_RRUGC_TIKTOK_SCOUT_HASH",
            "SECRET_SCOUT_QUERY_LEASE_TOKEN",
            "SECRET_TYPO_JOB_LEASE_TOKEN",
            "PNG_RAW_BINARY_MASK_DO_NOT_DUMP",
            '"token_hash"',
            '"scout_token_hash"',
            '"lease_hash"',
            '"lease_token"',
            '"drive_file_id"',
            '"drive_folder_id"',
        )
        for bad in forbidden_substrings:
            self.assertNotIn(bad, serialized)

    def test_etsy_spy_all_14_datasets_dossier_isolation_and_redaction(self) -> None:
        enabled = Settings(CAM_MCP_ENABLED=True)
        with (
            patch("app.modules.mcp.router.get_settings", return_value=enabled),
            patch("app.modules.mcp.auth.get_settings", return_value=enabled),
            patch("app.modules.mcp.tools.get_settings", return_value=enabled),
            patch("app.modules.mcp.auth.SessionLocal", self.factory),
            patch("app.modules.mcp.tools.SessionLocal", self.factory),
        ):
            # 1. Overview
            err, ov, raw = self._call(self.etsy_only_token, "cam_etsy_spy_query", {"dataset": "overview"})
            self.assertFalse(err, raw)
            self._assert_no_secrets(raw)
            self.assertEqual(ov["tenant_id"], "tenant-a")
            self.assertEqual(ov["configuration_counts"]["blacklist_phrases"], 1)
            self.assertEqual(ov["configuration_counts"]["win_keywords"], 1)
            self.assertEqual(ov["configuration_counts"]["configured_parent_keywords"], 1)
            self.assertEqual(ov["configuration_counts"]["paired_image_agents"], 1)
            self.assertEqual(ov["muse_video_jobs_by_status"].get("completed"), 1)

            # 2. Listings across eligible / picked / later — never leaks tenant-b
            err, elig, raw = self._call(
                self.etsy_only_token,
                "cam_etsy_spy_query",
                {"dataset": "listings", "pick_state": "eligible"},
            )
            self.assertFalse(err, raw)
            self._assert_no_secrets(raw)
            elig_keys = {
                str(item.get("listingKey") or item.get("listing_key"))
                for item in elig.get("items", [])
            }
            self.assertIn("1111222233", elig_keys)
            self.assertNotIn("9999999999", elig_keys)

            err, picked, raw = self._call(
                self.etsy_only_token,
                "cam_etsy_spy_query",
                {"dataset": "listings", "pick_state": "picked", "image_gallery": True},
            )
            self.assertFalse(err, raw)
            self._assert_no_secrets(raw)
            picked_keys = {
                str(item.get("listingKey") or item.get("listing_key"))
                for item in picked.get("items", [])
            }
            self.assertEqual(picked_keys, {"1234567890"})

            err, later, raw = self._call(
                self.etsy_only_token,
                "cam_etsy_spy_query",
                {"dataset": "listings", "pick_state": "later"},
            )
            self.assertFalse(err, raw)
            later_keys = {
                str(item.get("listingKey") or item.get("listing_key"))
                for item in later.get("items", [])
            }
            self.assertIn("2222333344", later_keys)

            # 3. Remaining 12 datasets
            for ds, extra_args in [
                ("observed_days", {"pick_state": "picked", "day_count": 7}),
                ("keywords", {}),
                ("parent_keywords", {}),
                ("win_keywords", {}),
                ("blacklist", {}),
                ("later_seeds", {}),
                ("sessions", {}),
                ("trademarks", {}),
                ("trademarks", {"trademark_queries": ["santa paws"], "trademark_mode": "partialMatch"}),
                ("sms_ideas", {}),
                ("media_audit", {}),
                ("agents_and_muse", {}),
                ("logs", {}),
            ]:
                err, data, raw = self._call(
                    self.etsy_only_token,
                    "cam_etsy_spy_query",
                    {"dataset": ds, **extra_args},
                )
                self.assertFalse(err, f"{ds} failed: {raw}")
                self._assert_no_secrets(raw)
                self.assertNotIn("Tenant B", raw)
                self.assertNotIn("tenant b", raw.lower())
                if ds == "trademarks" and "trademark_queries" in extra_args:
                    self.assertEqual(data["total"], 1)
                if ds == "media_audit":
                    self.assertIn("C1717", data["garment_color_palettes"])
                if ds == "agents_and_muse":
                    self.assertEqual(len(data["scout_agents"]), 1)
                    self.assertEqual(len(data["image_agents"]), 1)
                    self.assertEqual(data["muse_jobs"]["total"], 1)

            # 4. 360-degree single-listing dossier
            err, dossier, raw = self._call(
                self.etsy_only_token,
                "cam_etsy_spy_get_listing",
                {"listing_key": "1234567890", "include_preflight": True},
            )
            self.assertFalse(err, raw)
            self._assert_no_secrets(raw)
            self.assertEqual(dossier["listing_key"], "1234567890")
            self.assertTrue(dossier["queue_state"]["is_picked"])
            self.assertEqual(len(dossier["queue_state"]["review_receipts"]), 1)
            self.assertEqual(len(dossier["color_feedback"]), 1)
            self.assertEqual(len(dossier["deleted_image_slots"]), 1)
            self.assertIsNotNone(dossier["listing_gallery"])
            self.assertIsNotNone(dossier["sms_status"])
            self.assertEqual(len(dossier["sms_idea_lifecycle"]), 1)
            self.assertEqual(len(dossier["muse_commands"]), 1)
            self.assertIsNotNone(dossier["listing_idea_preflight"])

            # 5. Cross-tenant listing_key returns listing_not_found
            err, foreign_err, _ = self._call(
                self.etsy_only_token,
                "cam_etsy_spy_get_listing",
                {"listing_key": "9999999999"},
            )
            self.assertTrue(err)
            self.assertEqual(foreign_err["error"]["code"], "listing_not_found")

            # 6. Viewer without etsy_spy.read and TikTokShop-only user are both denied
            err, viewer_denied, _ = self._call(
                self.viewer_a_token, "cam_etsy_spy_query", {"dataset": "overview"}
            )
            self.assertTrue(err)
            self.assertEqual(viewer_denied["error"]["code"], "permission_required")

            err, tt_denied, _ = self._call(
                self.tiktok_only_token, "cam_etsy_spy_query", {"dataset": "overview"}
            )
            self.assertTrue(err)
            self.assertIn(tt_denied["error"]["code"], {"permission_required", "navigation_access_required"})

    def test_gatorhats_all_18_datasets_7_entity_types_and_tiktokshop_isolation(self) -> None:
        enabled = Settings(CAM_MCP_ENABLED=True)
        with (
            patch("app.modules.mcp.router.get_settings", return_value=enabled),
            patch("app.modules.mcp.auth.get_settings", return_value=enabled),
            patch("app.modules.mcp.tools.get_settings", return_value=enabled),
            patch("app.modules.mcp.auth.SessionLocal", self.factory),
            patch("app.modules.mcp.tools.SessionLocal", self.factory),
            patch(
                "app.modules.realistic_review_ugc.typography_router._tenant_can_use_v2",
                return_value=True,
            ),
        ):
            # 1. Overview verifies GatorHats counts and excludes TikTokShop & Tenant B
            err, ov, raw = self._call(self.admin_a_token, "cam_gatorhats_query", {"dataset": "overview"})
            self.assertFalse(err, raw)
            self._assert_no_secrets(raw)
            self.assertEqual(ov["stage0_keywords_and_research"]["total_keywords"], 1)
            self.assertEqual(ov["products_workflow"]["stage2_selected_designs"], 1)
            self.assertEqual(ov["products_workflow"]["stage2_ecommerce_jobs_by_status"], {"completed": 1})
            self.assertEqual(ov["reviews_workflow"]["reviews_source_plans"], 1)
            self.assertEqual(ov["reviews_workflow"]["campaigns_by_status"], {"running": 1})
            self.assertEqual(ov["reviews_workflow"]["total_candidates"], 1)
            self.assertEqual(ov["reviews_workflow"]["stage4_jobs_by_status"], {"completed": 1})
            self.assertEqual(ov["libraries_and_agents"]["gatorhats_scout_agents"], 1)

            # 2. All 18 datasets + sub_types
            dataset_calls = [
                ("keywords", {}),
                ("research_signals", {}),
                ("creative_briefs", {}),
                ("keyword_images", {}),
                ("products", {}),
                ("source_plans", {"workflow": "reviews"}),
                ("source_plans", {"workflow": "products", "colorway_sources": True}),
                ("ecommerce_jobs", {}),
                ("colorways", {"workflow": "products"}),
                ("products_videos", {}),
                ("campaigns", {}),
                ("candidates", {}),
                ("stage4_jobs", {}),
                ("stage5_reviews", {}),
                ("generation_and_delivery", {"sub_type": "attempts"}),
                ("generation_and_delivery", {"sub_type": "supervisor_results"}),
                ("generation_and_delivery", {"sub_type": "review_tasks"}),
                ("generation_and_delivery", {"sub_type": "exports"}),
                ("generation_and_delivery", {"sub_type": "deliveries"}),
                ("cap_stack", {"include_unverified": False}),
                ("cap_stack", {"include_unverified": True}),
                ("references_and_skills", {"sub_type": "reference_assets"}),
                ("references_and_skills", {"sub_type": "reference_sets"}),
                ("references_and_skills", {"sub_type": "skills"}),
                ("references_and_skills", {"sub_type": "scout_agents"}),
                ("references_and_skills", {"sub_type": "scout_runs"}),
                ("references_and_skills", {"sub_type": "scout_queries"}),
                ("references_and_skills", {"sub_type": "scout_metrics"}),
                ("references_and_skills", {"sub_type": "codex_configs"}),
                ("typography", {"sub_type": "references"}),
                ("typography", {"sub_type": "pilot_shortlist"}),
            ]
            for ds, extra in dataset_calls:
                err, payload, raw = self._call(
                    self.admin_a_token,
                    "cam_gatorhats_query",
                    {"dataset": ds, **extra},
                )
                self.assertFalse(err, f"{ds} ({extra}) failed: {raw}")
                self._assert_no_secrets(raw)
                # Strict Tenant B & TikTokShop exclusion across every dataset response!
                self.assertNotIn("tenant b", raw.lower())
                self.assertNotIn("TB-SECRET", raw)
                self.assertNotIn("camp-tiktok-1", raw)
                self.assertNotIn("plan-tiktok-1", raw)
                self.assertNotIn("cand-tiktok-1", raw)
                self.assertNotIn("st4-tiktok-1", raw)
                self.assertNotIn("ecom-tiktok-1", raw)
                self.assertNotIn("scout-tiktok-1", raw)

                if ds == "cap_stack" and not extra.get("include_unverified"):
                    self.assertEqual(payload["total"], 1)
                if ds == "cap_stack" and extra.get("include_unverified"):
                    self.assertEqual(payload["total"], 2)

            # 3. 360-degree cam_gatorhats_get_item across all 7 item_types
            for item_type, item_id in [
                ("keyword", "kw-gator-1"),
                ("product", "prod-gator-1"),
                ("source_plan", "plan-gator-prod-1"),
                ("source_plan", "plan-gator-rev-1"),
                ("campaign", "camp-gator-1"),
                ("candidate", "cand-gator-1"),
                ("job", "kijob-1"),
                ("job", "ecom-job-1"),
                ("job", "cw-job-1"),
                ("job", "st4-gator-1"),
                ("job", "gen-att-1"),
                ("typography_reference", "typo-ws-1"),
            ]:
                err, detail, raw = self._call(
                    self.admin_a_token,
                    "cam_gatorhats_get_item",
                    {"item_type": item_type, "item_id": item_id},
                )
                self.assertFalse(err, f"{item_type}:{item_id} failed: {raw}")
                self._assert_no_secrets(raw)
                self.assertEqual(detail["item_type"], item_type)

            # 4. TikTokShop IDs & Tenant B IDs MUST be rejected by cam_gatorhats_get_item
            for forbidden_type, forbidden_id in [
                ("source_plan", "plan-tiktok-1"),
                ("campaign", "camp-tiktok-1"),
                ("candidate", "cand-tiktok-1"),
                ("job", "st4-tiktok-1"),
                ("job", "ecom-tiktok-1"),
                ("keyword", "kw-tenant-b"),
                ("product", "prod-tenant-b"),
            ]:
                err, denied, _ = self._call(
                    self.admin_a_token,
                    "cam_gatorhats_get_item",
                    {"item_type": forbidden_type, "item_id": forbidden_id},
                )
                self.assertTrue(err, f"Expected denial for {forbidden_type}:{forbidden_id}")
                self.assertEqual(denied["error"]["code"], "item_not_found")

            # 5. Typography privacy enforcement: viewer-a can read workspace ref, NOT admin's private ref
            err, ws_typo, _ = self._call(
                self.viewer_a_token,
                "cam_gatorhats_get_item",
                {"item_type": "typography_reference", "item_id": "typo-ws-1"},
            )
            self.assertFalse(err)
            self.assertEqual(ws_typo["reference"]["pilot_shortlist_slot"], 1)

            err, priv_typo, _ = self._call(
                self.viewer_a_token,
                "cam_gatorhats_get_item",
                {"item_type": "typography_reference", "item_id": "typo-priv-admin"},
            )
            self.assertTrue(err)
            self.assertEqual(priv_typo["error"]["code"], "item_not_found")

            # 6. Navbar module enforcement: TikTokShop-only user and Etsy-Spy-only user are BOTH denied GatorHats!
            err, tt_gator_err, _ = self._call(
                self.tiktok_only_token,
                "cam_gatorhats_query",
                {"dataset": "overview"},
            )
            self.assertTrue(err)
            self.assertEqual(tt_gator_err["error"]["code"], "navigation_access_required")

            err, etsy_gator_err, _ = self._call(
                self.etsy_only_token,
                "cam_gatorhats_query",
                {"dataset": "overview"},
            )
            self.assertTrue(err)
            self.assertIn(
                etsy_gator_err["error"]["code"],
                {"permission_required", "navigation_access_required"},
            )

            # 7. TikTokShop-only user is ALSO blocked from Asset Explorer MCP tools!
            err, tt_assets_err, _ = self._call(
                self.tiktok_only_token,
                "cam_list_sources",
                {},
            )
            self.assertTrue(err)
            self.assertEqual(tt_assets_err["error"]["code"], "navigation_access_required")


if __name__ == "__main__":
    unittest.main()
