from __future__ import annotations

from contextlib import ExitStack
from datetime import datetime, timezone
import json
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings
from app.core.database import Base, get_db
from app.domain.providers.contracts import AssetDownloadStream, OpenStoredAssetInput
from app.modules.assets.model import (
    AssetModel,
    AssetSourceLinkModel,
    ExternalSourceModel,
    SourceAssetModel,
)
from app.modules.auth_persistence.model import TenantMembershipModel, TenantModel, UserModel
from app.modules.authorization.folder_scope import (
    ViewerFolderScopeModel,
    viewer_folder_hierarchy_cache,
)
from app.modules.authorization.model import RoleModel
from app.modules.authorization.seed import seed_tenant_rbac
from app.modules.authorization.service import TenantAuthorizationService
from app.modules.etsy_spy.model import (
    EtsySpyAgent,
    EtsySpyListing,
    EtsySpyListingImage,
    EtsySpyPicked,
)
from app.modules.etsy_spy.router import router as etsy_spy_router
from app.modules.explorer.router import router as explorer_router
from app.modules.mcp.auth import authenticate_mcp_token
from app.modules.mcp.media_links import sign_mcp_media_url
from app.modules.mcp.repository import McpCredentialRepository
from app.modules.mcp.router import router as mcp_router
from app.modules.realistic_review_ugc.colorways import PRODUCTS_STAGE1_SELECTED_ROOT
from app.modules.realistic_review_ugc.model import (
    RrugcCampaignModel,
    RrugcCandidateModel,
    RrugcColorwayJobModel,
    RrugcEcommerceJobModel,
    RrugcExportModel,
    RrugcGenerationAttemptModel,
    RrugcImageOutputVersionModel,
    RrugcKeywordImageJobModel,
    RrugcKeywordVolumeModel,
    RrugcProductModel,
    RrugcProductReferenceModel,
    RrugcProductVariantModel,
    RrugcReferenceAssetModel,
    RrugcReferenceSetItemModel,
    RrugcReferenceSetModel,
    RrugcReviewTaskModel,
    RrugcSourcePlanModel,
    RrugcStage2JobModel,
    RrugcStage3AnalysisModel,
    RrugcSupervisorResultModel,
)
from app.modules.realistic_review_ugc.router import router as realistic_review_ugc_router
from app.modules.realistic_review_ugc.stage2 import TIKTOKSHOP_APPAREL_SKILL
from app.modules.realistic_review_ugc.typography_model import RrugcTypographyReferenceModel
from app.modules.realistic_review_ugc.typography_output_history import HISTORY_STAGE
from app.modules.realistic_review_ugc.workspace import (
    RRUGC_SOURCE_ROOT_FOLDER_ID,
    TIKTOKSHOP_SOURCE_ROOT_FOLDER_ID,
)
from app.modules.storage.model import AssetStorageObjectModel
from app.modules.video_generation.model import (
    VideoGenerationReferenceModel,
    VideoGenerationRunModel,
)

PUBLIC_ORIGIN = "https://creative-assets.ddns.net"


class _FakeManagedStorage:
    async def open_asset(self, inp: OpenStoredAssetInput) -> AssetDownloadStream:
        ctype = inp.content_type or "image/png"
        prefix = b"\x00\x00\x00\x18MP4_MANAGED:" if "video" in ctype else b"\x89PNG_MANAGED:"
        payload = prefix + inp.remote_file_id.encode("utf-8")

        async def _body():
            yield payload

        async def _close():
            return None

        return AssetDownloadStream(
            body=_body(),
            close=_close,
            status_code=200,
            content_type=ctype,
        )


class McpMediaLinksTest(unittest.TestCase):
    def setUp(self) -> None:
        viewer_folder_hierarchy_cache.clear()
        self.engine = create_engine(
            "sqlite+pysqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.factory = sessionmaker(self.engine, class_=Session, expire_on_commit=False)
        now = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)

        self.settings = Settings(
            CAM_MCP_ENABLED=True,
            PUBLIC_APP_URL=PUBLIC_ORIGIN,
            OAUTH_TOKEN_ENCRYPTION_KEYS="v1:test-mcp-media-signing-key-0123456789abcdef",
            TYPOGRAPHY_V2_ENABLED=True,
            TYPOGRAPHY_V2_CANARY_TENANT_IDS="tenant-a",
        )

        with self.factory() as session:
            t_a = TenantModel(id="tenant-a", name="Tenant A", slug="tenant-a", status="active")
            u_admin = UserModel(id="u-admin-a", primary_email="admin@a.test", status="active")
            u_viewer = UserModel(id="u-viewer-a", primary_email="viewer@a.test", status="active")
            u_etsy = UserModel(id="u-etsy-a", primary_email="etsy@a.test", status="active")
            session.add_all([t_a, u_admin, u_viewer, u_etsy])
            session.flush()

            m_admin = TenantMembershipModel(
                id="m-admin-a", tenant_id="tenant-a", user_id="u-admin-a", status="active"
            )
            m_viewer = TenantMembershipModel(
                id="m-viewer-a", tenant_id="tenant-a", user_id="u-viewer-a", status="active"
            )
            m_etsy = TenantMembershipModel(
                id="m-etsy-a",
                tenant_id="tenant-a",
                user_id="u-etsy-a",
                status="active",
                navigation_modules_json=["etsy-spy"],
            )
            session.add_all([m_admin, m_viewer, m_etsy])
            session.flush()

            seed_tenant_rbac(session, "tenant-a")
            authz = TenantAuthorizationService(session)
            r_admin = session.scalar(
                select(RoleModel).where(
                    RoleModel.tenant_id == "tenant-a", RoleModel.role_key == "tenant_admin"
                )
            )
            r_viewer = session.scalar(
                select(RoleModel).where(
                    RoleModel.tenant_id == "tenant-a", RoleModel.role_key == "viewer"
                )
            )
            assert r_admin is not None and r_viewer is not None
            authz.assign_role(tenant_id="tenant-a", membership_id="m-admin-a", role_id=r_admin.id)
            authz.assign_role(tenant_id="tenant-a", membership_id="m-viewer-a", role_id=r_viewer.id)
            authz.assign_role(tenant_id="tenant-a", membership_id="m-etsy-a", role_id=r_viewer.id)

            # Explorer folders & files (viewer restricted to folder-allowed)
            src_a = ExternalSourceModel(
                id="src-a1",
                tenant_id="tenant-a",
                source_key="gdrive-a",
                source_type="google_drive",
                display_name="Drive A",
                source_metadata={"root_folder_id": "root-a"},
                status="active",
            )
            session.add(src_a)
            session.flush()

            session.add_all(
                [
                    SourceAssetModel(
                        id="sa-folder-allowed",
                        tenant_id="tenant-a",
                        external_source_id="src-a1",
                        external_asset_id="folder-allowed",
                        filename="Allowed Folder",
                        mime_type="application/vnd.google-apps.folder",
                        source_metadata={"parents": ["root-a"], "is_folder": True},
                    ),
                    SourceAssetModel(
                        id="sa-folder-secret",
                        tenant_id="tenant-a",
                        external_source_id="src-a1",
                        external_asset_id="folder-secret",
                        filename="Secret Folder",
                        mime_type="application/vnd.google-apps.folder",
                        source_metadata={"parents": ["root-a"], "is_folder": True},
                    ),
                    SourceAssetModel(
                        id="sa-file-allowed",
                        tenant_id="tenant-a",
                        external_source_id="src-a1",
                        external_asset_id="ext-file-allowed",
                        filename="cat-mama.png",
                        mime_type="image/png",
                        size_bytes=1234,
                        source_metadata={"parents": ["folder-allowed"], "is_folder": False},
                    ),
                    SourceAssetModel(
                        id="sa-file-secret",
                        tenant_id="tenant-a",
                        external_source_id="src-a1",
                        external_asset_id="ext-file-secret",
                        filename="secret.png",
                        mime_type="image/png",
                        size_bytes=4321,
                        source_metadata={"parents": ["folder-secret"], "is_folder": False},
                    ),
                    ViewerFolderScopeModel(
                        tenant_id="tenant-a",
                        tenant_membership_id="m-viewer-a",
                        external_source_id="src-a1",
                        folder_external_id="folder-allowed",
                        folder_name="Allowed Folder",
                    ),
                ]
            )
            session.flush()

            asset_allowed = AssetModel(
                id="asset-allowed",
                tenant_id="tenant-a",
                content_hash="1" * 64,
                mime_type="image/png",
                size_bytes=1234,
            )
            asset_cw = AssetModel(
                id="asset-cw-1",
                tenant_id="tenant-a",
                content_hash="2" * 64,
                mime_type="image/png",
                size_bytes=4096,
            )
            asset_vid = AssetModel(
                id="asset-vid-1",
                tenant_id="tenant-a",
                content_hash="3" * 64,
                mime_type="video/mp4",
                size_bytes=81920,
            )
            asset_tt_cw = AssetModel(
                id="asset-tt-cw-1",
                tenant_id="tenant-a",
                content_hash="4" * 64,
                mime_type="image/png",
                size_bytes=4096,
            )
            asset_tt_vid = AssetModel(
                id="asset-tt-vid-1",
                tenant_id="tenant-a",
                content_hash="5" * 64,
                mime_type="video/mp4",
                size_bytes=81920,
            )
            session.add_all([asset_allowed, asset_cw, asset_vid, asset_tt_cw, asset_tt_vid])
            session.flush()

            session.add(
                AssetSourceLinkModel(
                    tenant_id="tenant-a",
                    asset_id="asset-allowed",
                    source_asset_id="sa-file-allowed",
                )
            )
            session.add_all(
                [
                    AssetStorageObjectModel(
                        id="aso-cw-1",
                        tenant_id="tenant-a",
                        asset_id="asset-cw-1",
                        content_hash="2" * 64,
                        storage_provider="google_drive",
                        storage_class="durable",
                        status="stored",
                        remote_file_id="rfile-cw-1",
                    ),
                    AssetStorageObjectModel(
                        id="aso-vid-1",
                        tenant_id="tenant-a",
                        asset_id="asset-vid-1",
                        content_hash="3" * 64,
                        storage_provider="google_drive",
                        storage_class="durable",
                        status="stored",
                        remote_file_id="rfile-video-1",
                    ),
                    AssetStorageObjectModel(
                        id="aso-tt-cw-1",
                        tenant_id="tenant-a",
                        asset_id="asset-tt-cw-1",
                        content_hash="4" * 64,
                        storage_provider="google_drive",
                        storage_class="durable",
                        status="stored",
                        remote_file_id="rfile-tt-cw-1",
                    ),
                    AssetStorageObjectModel(
                        id="aso-tt-vid-1",
                        tenant_id="tenant-a",
                        asset_id="asset-tt-vid-1",
                        content_hash="5" * 64,
                        storage_provider="google_drive",
                        storage_class="durable",
                        status="stored",
                        remote_file_id="rfile-tt-video-1",
                    ),
                ]
            )

            # GatorHats + TikTokShop entities
            kw = RrugcKeywordVolumeModel(
                id="kw-gator-1",
                tenant_id="tenant-a",
                keyword="dog mom hat",
                keyword_normalized="dog mom hat",
                search_volume=2400,
                picked=True,
                picked_at=now,
                fetched_at=now,
                last_requested_at=now,
                created_at=now,
                updated_at=now,
            )
            prod = RrugcProductModel(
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
            session.add_all([kw, prod])
            session.flush()

            var = RrugcProductVariantModel(
                id="var-gator-1",
                tenant_id="tenant-a",
                product_id="prod-gator-1",
                source_variant_id="sv-1",
                sku="GH-8869-BLK-OS",
                name="Natural Black",
                color="natural-black",
                status="active",
                created_at=now,
                updated_at=now,
            )
            session.add(var)
            session.flush()

            pref = RrugcProductReferenceModel(
                id="pref-gator-1",
                tenant_id="tenant-a",
                product_id="prod-gator-1",
                variant_id="var-gator-1",
                view_type="front",
                version=1,
                status="active",
                content_hash="6" * 64,
                remote_file_id="rfile-pref-1",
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
                query="dog mom cap",
                scout_token_hash="SCOUT_HASH_GATOR",
                product_id="prod-gator-1",
                status="running",
                created_by_user_id="u-admin-a",
                created_at=now,
                updated_at=now,
            )
            camp_tiktok = RrugcCampaignModel(
                id="camp-tiktok-1",
                tenant_id="tenant-a",
                name="TikTokShop Apparel",
                query="graphic tee",
                scout_token_hash="SCOUT_HASH_TT",
                status="running",
                created_by_user_id="u-admin-a",
                created_at=now,
                updated_at=now,
            )
            session.add_all([pref, camp_gator, camp_tiktok])
            session.flush()

            plan_rev = RrugcSourcePlanModel(
                id="plan-gator-rev-1",
                tenant_id="tenant-a",
                root_folder_id=RRUGC_SOURCE_ROOT_FOLDER_ID,
                source_file_id="gdrive-rev-1",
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
            plan_prod = RrugcSourcePlanModel(
                id="plan-gator-prod-1",
                tenant_id="tenant-a",
                root_folder_id=PRODUCTS_STAGE1_SELECTED_ROOT,
                source_file_id="stage1-sel-1",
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
            session.add_all([plan_rev, plan_prod, plan_tiktok])
            session.flush()

            session.add_all(
                [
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
                    RrugcImageOutputVersionModel(
                        id="outver-s1-2",
                        tenant_id="tenant-a",
                        stage="stage1",
                        job_id="kijob-1",
                        version=2,
                        front_design_size=95,
                        output_name="dog-mom-v2.png",
                        remote_file_id="rfile-stage1-2",
                        content_type="image/png",
                        size_bytes=51000,
                        width=1024,
                        height=1024,
                        created_at=now,
                    ),
                    RrugcImageOutputVersionModel(
                        id="outver-typo-1",
                        tenant_id="tenant-a",
                        stage=HISTORY_STAGE,
                        job_id="kw-gator-1",
                        version=1,
                        output_name="typo-v2-1.png",
                        remote_file_id="rfile-typo-hist-1",
                        content_type="image/png",
                        size_bytes=32000,
                        width=1024,
                        height=1024,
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
                        output_content_type="image/png",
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
                        output_remote_file_id="rfile-tt-ecom-1",
                        created_by_user_id="u-admin-a",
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
                        output_content_type="image/png",
                        created_by_user_id="u-admin-a",
                        created_at=now,
                        updated_at=now,
                    ),
                    RrugcColorwayJobModel(
                        id="cw-tiktok-1",
                        tenant_id="tenant-a",
                        source_plan_id="plan-tiktok-1",
                        source_revision="rev-tt1",
                        color_key="black",
                        stock_sha256="d" * 64,
                        skill_source="local",
                        skill_name="tiktok_cw",
                        status="completed",
                        output_remote_file_id="rfile-tt-cw-1",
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
                        alt_text="Dog mom cap selfie",
                        status="approved",
                        final_score=0.92,
                        created_at=now,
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
                        idempotency_key="idem-st4-1",
                        output_remote_file_id="rfile-st4-1",
                        output_content_type="image/png",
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
                        selected_candidate_ids_json=[],
                        selected_reference_snapshot_json=[],
                        status="completed",
                        idempotency_key="idem-st4-tt-1",
                        output_remote_file_id="rfile-st4-tt-1",
                        created_by_user_id="u-admin-a",
                        created_at=now,
                        updated_at=now,
                    ),
                ]
            )
            session.flush()

            session.add_all(
                [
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
                        review_text="Fits great!",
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
                        output_remote_file_id="rfile-gen-att-1",
                        idempotency_key="idem-gen-1",
                        created_by_user_id="u-admin-a",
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
                        content_hash="7" * 64,
                        remote_file_id="rfile-ref-1",
                        image_format="png",
                        created_by_user_id="u-admin-a",
                        created_at=now,
                        updated_at=now,
                    ),
                    VideoGenerationRunModel(
                        id="vrun-gator-1",
                        tenant_id="tenant-a",
                        provider="dola",
                        provider_model="seedance-v1",
                        prompt="360 turn of GatorHats cap",
                        aspect_ratio="9:16",
                        duration_seconds=5,
                        status="completed",
                        request_fingerprint="8" * 64,
                        client_request_id="creq-gator-1",
                        created_by_user_id="u-admin-a",
                        output_asset_id="asset-vid-1",
                        created_at=now,
                        updated_at=now,
                        completed_at=now,
                    ),
                    VideoGenerationRunModel(
                        id="vrun-tiktok-1",
                        tenant_id="tenant-a",
                        provider="dola",
                        provider_model="seedance-v1",
                        prompt="TikTok tee spin",
                        aspect_ratio="9:16",
                        duration_seconds=5,
                        status="completed",
                        request_fingerprint="9" * 64,
                        client_request_id="creq-tt-1",
                        created_by_user_id="u-admin-a",
                        output_asset_id="asset-tt-vid-1",
                        created_at=now,
                        updated_at=now,
                        completed_at=now,
                    ),
                ]
            )
            session.flush()

            session.add_all(
                [
                    VideoGenerationReferenceModel(
                        id="vref-gator-1",
                        tenant_id="tenant-a",
                        run_id="vrun-gator-1",
                        asset_id="asset-cw-1",
                        position=0,
                    ),
                    VideoGenerationReferenceModel(
                        id="vref-tt-1",
                        tenant_id="tenant-a",
                        run_id="vrun-tiktok-1",
                        asset_id="asset-tt-cw-1",
                        position=0,
                    ),
                    RrugcSupervisorResultModel(
                        id="sup-res-1",
                        tenant_id="tenant-a",
                        campaign_id="camp-gator-1",
                        generation_attempt_id="gen-att-1",
                        candidate_id="cand-gator-1",
                        product_id="prod-gator-1",
                        supervisor_skill_version="sup-v1",
                        status="pass",
                        summary="Pass",
                        created_at=now,
                        updated_at=now,
                    ),
                    RrugcReferenceSetModel(
                        id="ref-set-1",
                        tenant_id="tenant-a",
                        name="Dog Mom Style Pack",
                        campaign_id="camp-gator-1",
                        status="active",
                        created_by_user_id="u-admin-a",
                        created_at=now,
                        updated_at=now,
                    ),
                    RrugcTypographyReferenceModel(
                        id="typo-ws-1",
                        tenant_id="tenant-a",
                        workspace_id="tenant-a",
                        asset_id="ref-asset-1",
                        content_hash="7" * 64,
                        source_type="upload",
                        source_rights_status="owned",
                        privacy="workspace",
                        scope="workspace",
                        influence="balanced",
                        preference="positive",
                        priority=25,
                        tags_json=["varsity"],
                        analysis_status="ready",
                        editorial_status="approved",
                        created_by_user_id="u-admin-a",
                        created_at=now,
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
                    ),
                ]
            )
            session.flush()

            session.add(
                RrugcExportModel(
                    id="exp-1",
                    tenant_id="tenant-a",
                    campaign_id="camp-gator-1",
                    generation_attempt_id="gen-att-1",
                    review_task_id="rev-task-1",
                    catalog_asset_id="asset-cw-1",
                    content_hash="2" * 64,
                    storage_provider="google_drive",
                    remote_file_id="rfile-exp-1",
                    status="exported",
                    requested_by_user_id="u-admin-a",
                    exported_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )

            # Etsy Spy entities
            session.add_all(
                [
                    EtsySpyAgent(
                        id="es-agent-a1",
                        tenant_id="tenant-a",
                        name="Win-Scout-01",
                        token_hash="SECRET_HASH",
                        active=True,
                        last_seen_at=now,
                        created_at=now,
                    ),
                    EtsySpyListing(
                        tenant_id="tenant-a",
                        agent_id="es-agent-a1",
                        source_session_id="sess-1",
                        keyword="christmas dog shirt",
                        source_kind="search",
                        is_current=True,
                        has_search=True,
                        listing_key="1234567890",
                        title="Santa Paws Retro Tee",
                        badge="bestseller",
                        bought24h=35,
                        views24h=510,
                        observed_at=now,
                        updated_at=now,
                    ),
                    EtsySpyPicked(
                        tenant_id="tenant-a",
                        listing_key="1234567890",
                        picked_at=now,
                        listing_idea_draft={"title": "Santa Paws Draft"},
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
                        drive_folder_id="DRV_FOLDER",
                        drive_thumbnail_folder_id="DRV_THUMB_FOLDER",
                        drive_manifest_id="DRV_MANIFEST",
                        output_sha256="c" * 64,
                        thumbnail_sha256="d" * 64,
                        drive_file_id="DRV_FILE_1",
                        drive_thumbnail_id="DRV_THUMB_1",
                        native_width=2000,
                        native_height=2000,
                        created_at=now,
                    ),
                ]
            )
            session.flush()

            repo = McpCredentialRepository(session)
            self.admin_cred, self.admin_token = repo.create_credential(
                tenant_id="tenant-a",
                user_id="u-admin-a",
                membership_id="m-admin-a",
                name="Admin Full MCP",
                allowed_permissions=[
                    "assets.read",
                    "search.read",
                    "etsy_spy.read",
                    "realistic_review_ugc.read",
                    "typography_reference.read",
                ],
                rate_limit_per_minute=120,
            )
            self.viewer_cred, self.viewer_token = repo.create_credential(
                tenant_id="tenant-a",
                user_id="u-viewer-a",
                membership_id="m-viewer-a",
                name="Restricted Viewer MCP",
                allowed_permissions=["assets.read", "search.read"],
                rate_limit_per_minute=60,
            )
            self.etsy_cred, self.etsy_token = repo.create_credential(
                tenant_id="tenant-a",
                user_id="u-etsy-a",
                membership_id="m-etsy-a",
                name="Etsy Only MCP",
                allowed_permissions=["etsy_spy.read", "realistic_review_ugc.read"],
                rate_limit_per_minute=60,
            )
            self.low_quota_cred, self.low_quota_token = repo.create_credential(
                tenant_id="tenant-a",
                user_id="u-admin-a",
                membership_id="m-admin-a",
                name="Low Quota Media MCP",
                allowed_permissions=["realistic_review_ugc.read"],
                rate_limit_per_minute=1,
            )
            session.commit()

        self.api = FastAPI()
        self.api.state.settings = self.settings
        self.api.include_router(mcp_router)
        self.api.include_router(realistic_review_ugc_router)
        self.api.include_router(explorer_router, prefix="/api")
        self.api.include_router(etsy_spy_router)

        def _override_get_db():
            with self.factory() as db:
                yield db

        self.api.dependency_overrides[get_db] = _override_get_db

    def tearDown(self) -> None:
        viewer_folder_hierarchy_cache.clear()
        self.engine.dispose()

    def _enter_runtime_patches(self, stack: ExitStack) -> None:
        fake_storage = _FakeManagedStorage()
        for target in (
            "app.modules.mcp.router.get_settings",
            "app.modules.mcp.auth.get_settings",
            "app.modules.mcp.tools.get_settings",
            "app.modules.authorization.principal.get_settings",
            "app.modules.realistic_review_ugc.router.get_settings",
            "app.modules.realistic_review_ugc.typography_router.get_settings",
        ):
            stack.enter_context(patch(target, return_value=self.settings))
        for target in (
            "app.modules.mcp.auth.SessionLocal",
            "app.modules.mcp.tools.SessionLocal",
            "app.modules.authorization.principal.SessionLocal",
        ):
            stack.enter_context(patch(target, self.factory))
        stack.enter_context(
            patch(
                "app.modules.mcp.router.build_managed_storage_provider",
                return_value=fake_storage,
            )
        )
        stack.enter_context(
            patch(
                "app.modules.realistic_review_ugc.router.build_managed_storage_provider",
                return_value=fake_storage,
            )
        )
        stack.enter_context(
            patch(
                "app.modules.realistic_review_ugc.typography_router.build_managed_storage_provider",
                return_value=fake_storage,
                create=True,
            )
        )

    def _call_tool(self, client: TestClient, token: str, name: str, arguments: dict) -> dict:
        resp = client.post(
            "/api/v1/mcp",
            json={
                "jsonrpc": "2.0",
                "id": "1",
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            },
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        result = resp.json()["result"]
        self.assertFalse(bool(result.get("isError")), result["content"][0]["text"])
        return json.loads(result["content"][0]["text"])

    def _assert_signed_url(self, url: str | None) -> str:
        self.assertIsInstance(url, str)
        assert isinstance(url, str)
        self.assertTrue(url.startswith(f"{PUBLIC_ORIGIN}/api/"), url)
        self.assertIn("mcp_ticket=v1.", url)
        return url

    def test_gatorhats_tools_emit_signed_https_links_that_stream_without_cookies(self) -> None:
        with ExitStack() as stack:
            self._enter_runtime_patches(stack)
            mcp_client = TestClient(self.api, base_url=PUBLIC_ORIGIN)
            anon_client = TestClient(self.api, base_url=PUBLIC_ORIGIN)

            # 1. Keywords & Stage 1 images
            kw_res = self._call_tool(
                mcp_client, self.admin_token, "cam_gatorhats_query", {"dataset": "keywords"}
            )
            kw_item = kw_res["items"][0]
            self._assert_signed_url(kw_item["stage1_output_url"])
            self.assertEqual(len(kw_item["stage1_image_urls"]), 2)
            for u in kw_item["stage1_image_urls"]:
                self._assert_signed_url(u)

            ki_res = self._call_tool(
                mcp_client, self.admin_token, "cam_gatorhats_query", {"dataset": "keyword_images"}
            )
            ki_item = ki_res["items"][0]
            stage1_out_url = self._assert_signed_url(ki_item["output_url"])
            self._assert_signed_url(ki_item["thumbnail_url"])
            ver1_url = self._assert_signed_url(ki_item["output_urls"][0])
            ver2_url = self._assert_signed_url(ki_item["output_urls"][1])

            # Cookie-free, header-free GET on Stage 1 URLs streams actual PNG bytes!
            r_s1 = anon_client.get(stage1_out_url)
            self.assertEqual(r_s1.status_code, 200)
            self.assertEqual(r_s1.content, b"\x89PNG_MANAGED:rfile-stage1-1")

            r_v1 = anon_client.get(ver1_url)
            self.assertEqual(r_v1.status_code, 200)
            self.assertEqual(r_v1.content, b"\x89PNG_MANAGED:rfile-stage1-1")

            r_v2 = anon_client.get(ver2_url)
            self.assertEqual(r_v2.status_code, 200)
            self.assertEqual(r_v2.content, b"\x89PNG_MANAGED:rfile-stage1-2")

            # 2. Keyword detail + Typography V2 saved history
            kw_detail = self._call_tool(
                mcp_client,
                self.admin_token,
                "cam_gatorhats_get_item",
                {"item_type": "keyword", "item_id": "kw-gator-1"},
            )
            self.assertTrue(len(kw_detail["image_urls"]) >= 3)
            typo_hist_url = self._assert_signed_url(
                kw_detail["typography_v2_saved_history"]["items"][0]["output_url"]
            )
            r_typo_hist = anon_client.get(typo_hist_url)
            self.assertEqual(r_typo_hist.status_code, 200)
            self.assertEqual(r_typo_hist.content, b"\x89PNG_MANAGED:rfile-typo-hist-1")

            # 3. Products, Source Plans, Ecommerce, Colorways, Videos
            prod_res = self._call_tool(
                mcp_client, self.admin_token, "cam_gatorhats_query", {"dataset": "products"}
            )
            self._assert_signed_url(prod_res["items"][0]["primary_image_url"])
            self._assert_signed_url(prod_res["items"][0]["reference_image_urls"][0])

            prod_detail = self._call_tool(
                mcp_client,
                self.admin_token,
                "cam_gatorhats_get_item",
                {"item_type": "product", "item_id": "prod-gator-1"},
            )
            self._assert_signed_url(prod_detail["product"]["primary_image_url"])
            self._assert_signed_url(prod_detail["references"][0]["image_url"])

            sp_res = self._call_tool(
                mcp_client, self.admin_token, "cam_gatorhats_query", {"dataset": "source_plans"}
            )
            self._assert_signed_url(sp_res["items"][0]["source_image_url"])
            self._assert_signed_url(sp_res["items"][0]["source_preview_url"])

            ecom_res = self._call_tool(
                mcp_client, self.admin_token, "cam_gatorhats_query", {"dataset": "ecommerce_jobs"}
            )
            ecom_url = self._assert_signed_url(ecom_res["items"][0]["output_url"])
            self._assert_signed_url(ecom_res["items"][0]["thumbnail_url"])
            r_ecom = anon_client.get(ecom_url)
            self.assertEqual(r_ecom.status_code, 200)
            self.assertEqual(r_ecom.content, b"\x89PNG_MANAGED:rfile-ecom-1")

            cw_res = self._call_tool(
                mcp_client, self.admin_token, "cam_gatorhats_query", {"dataset": "colorways"}
            )
            cw_url = self._assert_signed_url(cw_res["items"][0]["output_url"])
            r_cw = anon_client.get(cw_url)
            self.assertEqual(r_cw.status_code, 200)
            self.assertEqual(r_cw.content, b"\x89PNG_MANAGED:rfile-cw-1")

            vid_res = self._call_tool(
                mcp_client, self.admin_token, "cam_gatorhats_query", {"dataset": "products_videos"}
            )
            vid_url = self._assert_signed_url(vid_res["items"][0]["video_url"])
            r_vid = anon_client.get(vid_url)
            self.assertEqual(r_vid.status_code, 200)
            self.assertEqual(r_vid.content, b"\x00\x00\x00\x18MP4_MANAGED:rfile-video-1")

            # 4. Stage 4, Generation & Delivery, References, Typography
            st4_res = self._call_tool(
                mcp_client, self.admin_token, "cam_gatorhats_query", {"dataset": "stage4_jobs"}
            )
            st4_url = self._assert_signed_url(st4_res["items"][0]["output_url"])
            self._assert_signed_url(st4_res["items"][0]["preview_url"])
            self._assert_signed_url(st4_res["items"][0]["before_url"])
            r_st4 = anon_client.get(st4_url)
            self.assertEqual(r_st4.status_code, 200)
            self.assertEqual(r_st4.content, b"\x89PNG_MANAGED:rfile-st4-1")

            for subview in ("attempts", "review_tasks", "exports"):
                gd_res = self._call_tool(
                    mcp_client,
                    self.admin_token,
                    "cam_gatorhats_query",
                    {"dataset": "generation_and_delivery", "subview": subview},
                )
                self._assert_signed_url(gd_res["items"][0]["output_url"])

            ref_res = self._call_tool(
                mcp_client,
                self.admin_token,
                "cam_gatorhats_query",
                {"dataset": "references_and_skills", "subview": "reference_assets"},
            )
            ref_url = self._assert_signed_url(ref_res["items"][0]["image_url"])
            r_ref = anon_client.get(ref_url)
            self.assertEqual(r_ref.status_code, 200)
            self.assertEqual(r_ref.content, b"\x89PNG_MANAGED:rfile-ref-1")

            typo_res = self._call_tool(
                mcp_client, self.admin_token, "cam_gatorhats_query", {"dataset": "typography"}
            )
            typo_img_url = self._assert_signed_url(typo_res["items"][0]["image_url"])
            self._assert_signed_url(typo_res["items"][0]["thumbnail_url"])
            r_typo = anon_client.get(typo_img_url)
            self.assertEqual(r_typo.status_code, 200)
            self.assertEqual(r_typo.content, b"\x89PNG_MANAGED:rfile-ref-1")

    def test_explorer_tools_emit_signed_links_and_enforce_viewer_folder_scope(self) -> None:
        async def _fake_open_google_media(token, item_id, range_header=None, http_client=None):
            payload = f"DRIVE_MEDIA:{item_id}".encode("utf-8")

            async def _iter():
                yield payload

            upstream = SimpleNamespace(
                status_code=200,
                headers={"content-type": "image/png", "content-length": str(len(payload))},
                aiter_raw=_iter,
            )
            return SimpleNamespace(), upstream

        with ExitStack() as stack:
            self._enter_runtime_patches(stack)
            stack.enter_context(
                patch(
                    "app.modules.explorer.router.TenantSourceResolver.resolve",
                    new=AsyncMock(
                        return_value=SimpleNamespace(
                            access_token="ya29.fake-drive-token",
                            provider_account_id="acct-a",
                            external_source_id="src-a1",
                            source_type="google_drive",
                        )
                    ),
                )
            )
            stack.enter_context(
                patch(
                    "app.modules.explorer.router.open_google_media",
                    new=AsyncMock(side_effect=_fake_open_google_media),
                )
            )
            stack.enter_context(
                patch("app.modules.explorer.router.close_google_media", new=AsyncMock())
            )
            stack.enter_context(
                patch(
                    "app.modules.mcp.tools.search_v3_endpoint",
                    new=AsyncMock(
                        return_value={
                            "items": [
                                {
                                    "id": "ext-file-allowed",
                                    "external_source_id": "src-a1",
                                    "provider": "google-drive",
                                    "name": "cat-mama.png",
                                    "mime_type": "image/png",
                                }
                            ],
                            "total": 1,
                        }
                    ),
                )
            )

            mcp_client = TestClient(self.api, base_url=PUBLIC_ORIGIN)
            anon_client = TestClient(self.api, base_url=PUBLIC_ORIGIN)

            browse = self._call_tool(
                mcp_client,
                self.viewer_token,
                "cam_browse_explorer",
                {"external_source_id": "src-a1", "folder_id": "folder-allowed"},
            )
            f0 = browse["files"][0]
            self._assert_signed_url(f0["preview_url"])
            img_url = self._assert_signed_url(f0["image_url"])
            media_url = self._assert_signed_url(f0["media_url"])

            asset_detail = self._call_tool(
                mcp_client, self.viewer_token, "cam_get_asset", {"asset_id": "asset-allowed"}
            )
            self._assert_signed_url(asset_detail["asset"]["image_url"])
            self._assert_signed_url(asset_detail["sources"][0]["media_url"])

            batch = self._call_tool(
                mcp_client,
                self.viewer_token,
                "cam_get_asset_metadata_batch",
                {"asset_ids": ["asset-allowed"]},
            )
            self._assert_signed_url(batch["items"][0]["image_url"])

            searched = self._call_tool(
                mcp_client, self.viewer_token, "cam_search_assets", {"query": "cat"}
            )
            self._assert_signed_url(searched["items"][0]["preview_url"])
            self._assert_signed_url(searched["items"][0]["image_url"])

            # Anonymous download via signed ticket succeeds for permitted file
            r_ok = anon_client.get(media_url)
            self.assertEqual(r_ok.status_code, 200)
            self.assertEqual(r_ok.content, b"DRIVE_MEDIA:ext-file-allowed")
            self.assertEqual(anon_client.get(img_url).status_code, 200)

            # Direct Bearer access to restricted folder file is blocked (even with search.read!)
            r_secret = anon_client.get(
                "/api/explorer/media/ext-file-secret?provider=google-drive&external_source_id=src-a1",
                headers={"Authorization": f"Bearer {self.viewer_token}"},
            )
            self.assertEqual(r_secret.status_code, 403)
            self.assertEqual(r_secret.json()["detail"]["code"], "viewer_folder_scope_denied")

            # Narrowing viewer folder scope immediately blocks previously signed ticket!
            with self.factory() as session:
                session.execute(
                    delete(ViewerFolderScopeModel).where(
                        ViewerFolderScopeModel.tenant_membership_id == "m-viewer-a"
                    )
                )
                session.add(
                    ViewerFolderScopeModel(
                        tenant_id="tenant-a",
                        tenant_membership_id="m-viewer-a",
                        external_source_id="src-a1",
                        folder_external_id="folder-secret",
                        folder_name="Secret Folder",
                    )
                )
                session.commit()
            viewer_folder_hierarchy_cache.clear()
            r_revoked_scope = anon_client.get(media_url)
            self.assertEqual(r_revoked_scope.status_code, 403)
            self.assertEqual(
                r_revoked_scope.json()["detail"]["code"], "viewer_folder_scope_denied"
            )

    def test_etsy_spy_tools_emit_signed_links_and_stream_without_cookies(self) -> None:
        with ExitStack() as stack:
            self._enter_runtime_patches(stack)
            stack.enter_context(
                patch(
                    "app.modules.etsy_spy.imagegen_drive.read_design_from_drive",
                    new=AsyncMock(return_value=b"\x89PNG_ETSY_LISTING_SLOT1"),
                )
            )
            stack.enter_context(
                patch(
                    "app.modules.mcp.etsy_spy_tools.latest_extraction_job",
                    return_value=SimpleNamespace(cancellation_requested=False),
                )
            )
            stack.enter_context(
                patch(
                    "app.modules.mcp.etsy_spy_tools.project_design_assets",
                    return_value=[
                        {
                            "asset_id": "des-1",
                            "thumbnail_url": "/api/v1/etsy-spy/image-agents/designs/job-1/des-1/thumbnail",
                            "original_url": "/api/v1/etsy-spy/image-agents/designs/job-1/des-1/original",
                        }
                    ],
                )
            )
            stack.enter_context(
                patch(
                    "app.modules.mcp.etsy_spy_tools.internal_review.summaries",
                    return_value={"1234567890": [{"id": "irev-1", "status": "ready"}]},
                )
            )

            mcp_client = TestClient(self.api, base_url=PUBLIC_ORIGIN)
            anon_client = TestClient(self.api, base_url=PUBLIC_ORIGIN)

            picked = self._call_tool(
                mcp_client,
                self.admin_token,
                "cam_etsy_spy_query",
                {"dataset": "listings", "pick_state": "picked"},
            )
            gallery_urls = picked["items"][0]["listing_image_urls"]
            self.assertTrue(len(gallery_urls) >= 1)
            slot1_url = self._assert_signed_url(gallery_urls[0])

            r_slot1 = anon_client.get(slot1_url)
            self.assertEqual(r_slot1.status_code, 200)
            self.assertEqual(r_slot1.content, b"\x89PNG_ETSY_LISTING_SLOT1")

            detail = self._call_tool(
                mcp_client,
                self.admin_token,
                "cam_etsy_spy_get_listing",
                {"listing_key": "1234567890"},
            )
            self._assert_signed_url(detail["designs"][0]["thumbnail_url"])
            self._assert_signed_url(detail["designs"][0]["original_url"])
            self._assert_signed_url(detail["internal_reviews"][0]["thumbnail_url"])
            self._assert_signed_url(detail["internal_reviews"][0]["original_url"])

    def test_direct_bearer_auth_works_on_media_without_quota_and_rejects_non_media_routes(
        self,
    ) -> None:
        with ExitStack() as stack:
            self._enter_runtime_patches(stack)
            client = TestClient(self.api, base_url=PUBLIC_ORIGIN)
            headers = {"Authorization": f"Bearer {self.low_quota_token}"}

            # 5 consecutive media GETs succeed even though rate_limit_per_minute == 1
            for _ in range(5):
                resp = client.get(
                    "/api/v1/realistic-review-ugc/keyword-images/jobs/kijob-1/output",
                    headers=headers,
                )
                self.assertEqual(resp.status_code, 200)
                self.assertEqual(resp.content, b"\x89PNG_MANAGED:rfile-stage1-1")

            # Non-media JSON routes reject MCP Bearer tokens
            r_keys = client.get("/api/v1/mcp/keys", headers=headers)
            self.assertEqual(r_keys.status_code, 401)
            r_prods = client.get("/api/v1/realistic-review-ugc/products", headers=headers)
            self.assertEqual(r_prods.status_code, 401)

            # Non-media route or POST method rejects mcp_ticket
            r_bad_ep = client.get("/api/v1/realistic-review-ugc/products?mcp_ticket=v1.x.9999999999.y")
            self.assertEqual(r_bad_ep.status_code, 401)
            self.assertEqual(r_bad_ep.json()["detail"]["code"], "invalid_mcp_media_ticket")

            r_bad_method = client.post(
                "/api/v1/realistic-review-ugc/keyword-images/jobs/kijob-1/output?mcp_ticket=v1.x.9999999999.y"
            )
            self.assertEqual(r_bad_method.status_code, 405)

    def test_ticket_tampering_expiry_and_credential_revocation(self) -> None:
        with ExitStack() as stack:
            self._enter_runtime_patches(stack)
            mcp_client = TestClient(self.api, base_url=PUBLIC_ORIGIN)
            anon_client = TestClient(self.api, base_url=PUBLIC_ORIGIN)

            ki_res = self._call_tool(
                mcp_client, self.admin_token, "cam_gatorhats_query", {"dataset": "keyword_images"}
            )
            valid_url = self._assert_signed_url(ki_res["items"][0]["output_url"])
            self.assertEqual(anon_client.get(valid_url).status_code, 200)

            parts = urlsplit(valid_url)
            q_pairs = parse_qsl(parts.query)
            ticket_val = dict(q_pairs)["mcp_ticket"]

            # 1. Tampered signature
            bad_sig = ticket_val[:-2] + ("AA" if not ticket_val.endswith("AA") else "BB")
            tampered_sig_url = urlunsplit(
                (parts.scheme, parts.netloc, parts.path, urlencode([("mcp_ticket", bad_sig)]), "")
            )
            r1 = anon_client.get(tampered_sig_url)
            self.assertEqual(r1.status_code, 401)
            self.assertEqual(r1.json()["detail"]["code"], "invalid_mcp_media_ticket")

            # 2. Tampered path (reusing valid ticket on a different job ID)
            other_path_url = urlunsplit(
                (
                    parts.scheme,
                    parts.netloc,
                    "/api/v1/realistic-review-ugc/colorways/cw-job-1/output",
                    parts.query,
                    "",
                )
            )
            self.assertEqual(anon_client.get(other_path_url).status_code, 401)

            # 3. Injected query parameter
            injected_q_url = f"{valid_url}&thumbnail=true"
            self.assertEqual(anon_client.get(injected_q_url).status_code, 401)

            # 4. Duplicate mcp_ticket parameter
            dup_ticket_url = f"{valid_url}&mcp_ticket={ticket_val}"
            self.assertEqual(anon_client.get(dup_ticket_url).status_code, 401)

            # 5. Expired ticket
            with self.factory() as session:
                ctx = authenticate_mcp_token(session, self.admin_token, consume_quota=False)
            expired_url = sign_mcp_media_url(
                "/api/v1/realistic-review-ugc/keyword-images/jobs/kijob-1/output",
                context=ctx,
                base_origin=PUBLIC_ORIGIN,
                settings=self.settings,
                now_epoch=1_000_000,
                ttl_seconds=60,
            )
            r_exp = anon_client.get(expired_url)
            self.assertEqual(r_exp.status_code, 401)
            self.assertEqual(r_exp.json()["detail"]["code"], "invalid_mcp_media_ticket")

            # 6. Revoking credential immediately invalidates previously signed URL
            with self.factory() as session:
                McpCredentialRepository(session).revoke_credential(
                    tenant_id="tenant-a", credential_id=self.admin_cred.id
                )
                session.commit()
            r_revoked = anon_client.get(valid_url)
            self.assertEqual(r_revoked.status_code, 401)
            self.assertEqual(r_revoked.json()["detail"]["code"], "invalid_mcp_media_ticket")

    def test_rbac_navigation_scope_and_tiktokshop_isolation_on_media(self) -> None:
        with ExitStack() as stack:
            self._enter_runtime_patches(stack)
            client = TestClient(self.api, base_url=PUBLIC_ORIGIN)

            # Etsy-Spy-only navigation scope cannot access GatorHats media
            r_nav_denied = client.get(
                "/api/v1/realistic-review-ugc/keyword-images/jobs/kijob-1/output",
                headers={"Authorization": f"Bearer {self.etsy_token}"},
            )
            self.assertEqual(r_nav_denied.status_code, 403)
            self.assertEqual(
                r_nav_denied.json()["detail"]["code"], "navigation_access_required"
            )

            # GatorHats MCP token cannot access TikTokShop media targets (404)
            admin_headers = {"Authorization": f"Bearer {self.admin_token}"}
            for tt_path in (
                "/api/v1/realistic-review-ugc/source-plans/plan-tiktok-1/image",
                "/api/v1/realistic-review-ugc/products-stage2/ecommerce/jobs/ecom-tiktok-1/output",
                "/api/v1/realistic-review-ugc/colorways/cw-tiktok-1/output",
                "/api/v1/realistic-review-ugc/stage2-jobs/st4-tiktok-1/output",
                "/api/v1/realistic-review-ugc/products-stage3/videos/vrun-tiktok-1/file",
            ):
                r_tt = client.get(tt_path, headers=admin_headers)
                self.assertEqual(r_tt.status_code, 404, f"Expected 404 for {tt_path}: {r_tt.text}")

            # workspace=tiktokshop query param is rejected by media matcher
            r_ws_tt = client.get(
                "/api/v1/realistic-review-ugc/keyword-images/jobs/kijob-1/output?workspace=tiktokshop",
                headers=admin_headers,
            )
            self.assertEqual(r_ws_tt.status_code, 401)
