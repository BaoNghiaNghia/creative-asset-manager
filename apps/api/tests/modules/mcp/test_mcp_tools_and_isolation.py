from __future__ import annotations

import json
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings
from app.core.database import Base
from app.modules.ai_metadata.model import AssetAiAnalysisModel, MetadataProfileModel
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
from app.modules.explorer.folder_notes import FolderNoteModel
from app.modules.mcp.repository import McpCredentialRepository
from app.modules.mcp.router import router as mcp_router
from app.modules.metadata.model import AssetMetadataModel
from app.modules.tag.cache import tag_catalog_cache
from app.modules.tag.model import TagModel


class McpToolsAndIsolationTest(unittest.TestCase):
    def setUp(self) -> None:
        viewer_folder_hierarchy_cache.clear()
        tag_catalog_cache.clear()
        self.engine = create_engine(
            "sqlite+pysqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.factory = sessionmaker(self.engine, class_=Session, expire_on_commit=False)

        with self.factory() as session:
            t_a = TenantModel(id="tenant-a", name="Tenant A", slug="tenant-a", status="active")
            t_b = TenantModel(id="tenant-b", name="Tenant B", slug="tenant-b", status="active")
            u_viewer = UserModel(id="u-viewer", primary_email="v@a.test", status="active")
            u_op = UserModel(id="u-op", primary_email="op@a.test", status="active")
            u_b = UserModel(id="u-b", primary_email="op@b.test", status="active")
            session.add_all([t_a, t_b, u_viewer, u_op, u_b])
            session.flush()

            m_viewer = TenantMembershipModel(id="m-viewer", tenant_id="tenant-a", user_id="u-viewer", status="active")
            m_op = TenantMembershipModel(id="m-op", tenant_id="tenant-a", user_id="u-op", status="active")
            m_b = TenantMembershipModel(id="m-b", tenant_id="tenant-b", user_id="u-b", status="active")
            session.add_all([m_viewer, m_op, m_b])
            session.flush()

            seed_tenant_rbac(session, "tenant-a")
            seed_tenant_rbac(session, "tenant-b")
            authz = TenantAuthorizationService(session)
            r_viewer = session.scalar(select(RoleModel).where(RoleModel.tenant_id == "tenant-a", RoleModel.role_key == "viewer"))
            r_op = session.scalar(select(RoleModel).where(RoleModel.tenant_id == "tenant-a", RoleModel.role_key == "operator"))
            r_b = session.scalar(select(RoleModel).where(RoleModel.tenant_id == "tenant-b", RoleModel.role_key == "operator"))
            assert r_viewer and r_op and r_b
            authz.assign_role(tenant_id="tenant-a", membership_id="m-viewer", role_id=r_viewer.id)
            authz.assign_role(tenant_id="tenant-a", membership_id="m-op", role_id=r_op.id)
            authz.assign_role(tenant_id="tenant-b", membership_id="m-b", role_id=r_b.id)

            src_a = ExternalSourceModel(
                id="src-a1",
                tenant_id="tenant-a",
                source_key="gdrive-a",
                source_type="google_drive",
                display_name="Drive A",
                source_metadata={"root_folder_id": "root-a"},
                status="active",
            )
            src_b = ExternalSourceModel(
                id="src-b1",
                tenant_id="tenant-b",
                source_key="gdrive-b",
                source_type="google_drive",
                display_name="Drive B",
                source_metadata={"root_folder_id": "root-b"},
                status="active",
            )
            session.add_all([src_a, src_b])
            session.flush()

            f_allowed = SourceAssetModel(
                id="sa-folder-allowed",
                tenant_id="tenant-a",
                external_source_id="src-a1",
                external_asset_id="folder-allowed",
                filename="Allowed Campaign",
                mime_type="application/vnd.google-apps.folder",
                source_metadata={"parents": ["root-a"], "is_folder": True},
            )
            f_secret = SourceAssetModel(
                id="sa-folder-secret",
                tenant_id="tenant-a",
                external_source_id="src-a1",
                external_asset_id="folder-secret",
                filename="Executive Secret",
                mime_type="application/vnd.google-apps.folder",
                source_metadata={"parents": ["root-a"], "is_folder": True},
            )
            sa_allowed = SourceAssetModel(
                id="sa-file-allowed",
                tenant_id="tenant-a",
                external_source_id="src-a1",
                external_asset_id="ext-file-allowed",
                filename="cat-mama.png",
                mime_type="image/png",
                size_bytes=12345,
                source_metadata={"parents": ["folder-allowed"], "is_folder": False},
            )
            sa_secret = SourceAssetModel(
                id="sa-file-secret",
                tenant_id="tenant-a",
                external_source_id="src-a1",
                external_asset_id="ext-file-secret",
                filename="secret-plan.png",
                mime_type="image/png",
                size_bytes=54321,
                source_metadata={"parents": ["folder-secret"], "is_folder": False},
            )
            sa_b = SourceAssetModel(
                id="sa-file-b",
                tenant_id="tenant-b",
                external_source_id="src-b1",
                external_asset_id="ext-file-b",
                filename="tenant-b.png",
                mime_type="image/png",
                size_bytes=999,
                source_metadata={"parents": ["root-b"], "is_folder": False},
            )
            session.add_all([f_allowed, f_secret, sa_allowed, sa_secret, sa_b])
            session.flush()

            session.add(
                ViewerFolderScopeModel(
                    tenant_id="tenant-a",
                    tenant_membership_id="m-viewer",
                    external_source_id="src-a1",
                    folder_external_id="folder-allowed",
                    folder_name="Allowed Campaign",
                )
            )
            session.add(
                FolderNoteModel(
                    tenant_id="tenant-a",
                    external_source_id="src-a1",
                    folder_external_id="folder-allowed",
                    content_markdown="# Q4 Guidelines",
                )
            )

            hash_allowed = "a" * 64
            hash_secret = "b" * 64
            hash_other = "c" * 64
            asset_allowed = AssetModel(id="asset-allowed", tenant_id="tenant-a", content_hash=hash_allowed, mime_type="image/png", size_bytes=12345)
            asset_secret = AssetModel(id="asset-secret", tenant_id="tenant-a", content_hash=hash_secret, mime_type="image/png", size_bytes=54321)
            asset_b = AssetModel(id="asset-b1", tenant_id="tenant-b", content_hash=hash_other, mime_type="image/png", size_bytes=999)
            session.add_all([asset_allowed, asset_secret, asset_b])
            session.flush()

            session.add_all(
                [
                    AssetSourceLinkModel(tenant_id="tenant-a", asset_id="asset-allowed", source_asset_id="sa-file-allowed"),
                    AssetSourceLinkModel(tenant_id="tenant-a", asset_id="asset-secret", source_asset_id="sa-file-secret"),
                    AssetSourceLinkModel(tenant_id="tenant-b", asset_id="asset-b1", source_asset_id="sa-file-b"),
                ]
            )

            prof_a = MetadataProfileModel(
                id="prof-a",
                tenant_id="tenant-a",
                profile_name="pod-v3",
                profile_version="1.0",
                prompt_template="CONFIDENTIAL_PROMPT_DO_NOT_LEAK",
                search_config_json={"facet_paths": ["subject", "style"]},
                active=True,
            )
            prof_b = MetadataProfileModel(
                id="prof-b",
                tenant_id="tenant-b",
                profile_name="tenant-b-private",
                profile_version="1.0",
                prompt_template="SECRET_B",
                search_config_json={"facet_paths": ["secret_facet"]},
                active=True,
            )
            session.add_all([prof_a, prof_b])
            session.flush()

            session.add(
                AssetAiAnalysisModel(
                    id="ana-1",
                    tenant_id="tenant-a",
                    asset_id="asset-allowed",
                    content_hash=hash_allowed,
                    metadata_profile_id="prof-a",
                    metadata_profile="pod-v3",
                    metadata_profile_version="1.0",
                    prompt_version="p1",
                    pipeline_version="v1",
                    ai_provider="gemini",
                    ai_model="gemini-3.5-flash-lite",
                    status="completed",
                    metadata_json={
                        "design_type": "petfull",
                        "summary": "Cute cat mama illustration",
                        "leaked_access_token": "DO_NOT_RETURN_TOKEN_123",
                        "nested": {"signed_url": "https://secret-signed.example/x", "safe_field": "ok"},
                    },
                    search_projection={"visible_text": ["Best Cat Mama"]},
                    usage_json={"cost_micros": 4200, "input_tokens": 500},
                )
            )

            tag1 = TagModel(id="tag-winner", name="Winner", color="#00aa00", is_system=True)
            meta1 = AssetMetadataModel(account_id="tenant-a", provider="google-drive", item_id="ext-file-allowed", rating=5)
            meta1.tags.append(tag1)
            session.add_all([tag1, meta1])
            session.flush()

            repo = McpCredentialRepository(session)
            _, self.viewer_token = repo.create_credential(
                tenant_id="tenant-a",
                user_id="u-viewer",
                membership_id="m-viewer",
                name="Viewer MCP",
                allowed_permissions=["assets.read", "search.read"],
                rate_limit_per_minute=60,
            )
            _, self.op_token = repo.create_credential(
                tenant_id="tenant-a",
                user_id="u-op",
                membership_id="m-op",
                name="Operator MCP",
                allowed_permissions=["assets.read", "search.read", "ai_operations.read"],
                rate_limit_per_minute=60,
            )
            session.commit()

    def tearDown(self) -> None:
        viewer_folder_hierarchy_cache.clear()
        tag_catalog_cache.clear()
        self.engine.dispose()

    def _call_tool(self, token: str, name: str, arguments: dict | None = None) -> tuple[bool, dict]:
        enabled = Settings(CAM_MCP_ENABLED=True)
        api = FastAPI()
        api.state.settings = enabled
        api.include_router(mcp_router)
        client = TestClient(api)
        resp = client.post(
            "/api/v1/mcp",
            json={"jsonrpc": "2.0", "id": "call-1", "method": "tools/call", "params": {"name": name, "arguments": arguments or {}}},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(resp.status_code, 200)
        result = resp.json()["result"]
        payload = json.loads(result["content"][0]["text"])
        return bool(result.get("isError")), payload

    def test_sources_explorer_tags_and_viewer_folder_isolation(self) -> None:
        enabled = Settings(CAM_MCP_ENABLED=True)
        with patch("app.modules.mcp.router.get_settings", return_value=enabled), patch(
            "app.modules.mcp.auth.get_settings", return_value=enabled
        ), patch("app.modules.mcp.tools.get_settings", return_value=enabled), patch(
            "app.modules.mcp.auth.SessionLocal", self.factory
        ), patch("app.modules.mcp.tools.SessionLocal", self.factory):
            is_err, src_data = self._call_tool(self.viewer_token, "cam_list_sources")
            self.assertFalse(is_err)
            self.assertEqual([s["external_source_id"] for s in src_data["sources"]], ["src-a1"])
            self.assertEqual(src_data["sources"][0]["permitted_root_folder_ids"], ["folder-allowed"])
            self.assertIn("subject", src_data["search_capabilities"]["facet_names"])
            self.assertNotIn("secret_facet", src_data["search_capabilities"]["facet_names"])

            is_err, browse_ok = self._call_tool(
                self.viewer_token,
                "cam_browse_explorer",
                {"external_source_id": "src-a1", "folder_id": "folder-allowed"},
            )
            self.assertFalse(is_err)
            self.assertEqual([f["external_asset_id"] for f in browse_ok["files"]], ["ext-file-allowed"])
            self.assertEqual(browse_ok["files"][0]["asset_id"], "asset-allowed")
            self.assertEqual(browse_ok["folder_note"]["content_markdown"], "# Q4 Guidelines")

            is_err, browse_denied = self._call_tool(
                self.viewer_token,
                "cam_browse_explorer",
                {"external_source_id": "src-a1", "folder_id": "folder-secret"},
            )
            self.assertTrue(is_err)
            self.assertIn("scope", json.dumps(browse_denied).lower())

            is_err, browse_foreign = self._call_tool(
                self.op_token,
                "cam_browse_explorer",
                {"external_source_id": "src-b1"},
            )
            self.assertTrue(is_err)

            is_err, tags_data = self._call_tool(self.viewer_token, "cam_list_tags")
            self.assertFalse(is_err)
            self.assertEqual([t["id"] for t in tags_data["tags"]], ["tag-winner"])
            self.assertEqual([p["profile_name"] for p in tags_data["metadata_profiles"]], ["pod-v3"])
            self.assertNotIn("CONFIDENTIAL_PROMPT_DO_NOT_LEAK", json.dumps(tags_data))

    def test_get_asset_redaction_cost_visibility_batch_and_search(self) -> None:
        enabled = Settings(CAM_MCP_ENABLED=True)
        with patch("app.modules.mcp.router.get_settings", return_value=enabled), patch(
            "app.modules.mcp.auth.get_settings", return_value=enabled
        ), patch("app.modules.mcp.tools.get_settings", return_value=enabled), patch(
            "app.modules.mcp.auth.SessionLocal", self.factory
        ), patch("app.modules.mcp.tools.SessionLocal", self.factory):
            is_err, viewer_asset = self._call_tool(
                self.viewer_token,
                "cam_get_asset",
                {"content_hash": "a" * 64},
            )
            self.assertFalse(is_err)
            self.assertEqual(viewer_asset["asset"]["id"], "asset-allowed")
            self.assertEqual(viewer_asset["rating"], 5)
            self.assertEqual(viewer_asset["tag_ids"], ["tag-winner"])
            self.assertIsNone(viewer_asset["active_analysis"]["usage"])
            serialized = json.dumps(viewer_asset)
            self.assertNotIn("DO_NOT_RETURN_TOKEN_123", serialized)
            self.assertNotIn("secret-signed.example", serialized)
            self.assertEqual(viewer_asset["active_analysis"]["metadata_json"]["nested"]["safe_field"], "ok")

            is_err, op_asset = self._call_tool(
                self.op_token,
                "cam_get_asset",
                {"external_source_id": "src-a1", "external_asset_id": "ext-file-allowed"},
            )
            self.assertFalse(is_err)
            self.assertEqual(op_asset["active_analysis"]["usage"]["cost_micros"], 4200)

            is_err, secret_denied = self._call_tool(
                self.viewer_token,
                "cam_get_asset",
                {"asset_id": "asset-secret"},
            )
            self.assertTrue(is_err)

            is_err, cross_tenant = self._call_tool(
                self.op_token,
                "cam_get_asset",
                {"asset_id": "asset-b1"},
            )
            self.assertTrue(is_err)

            is_err, viewer_batch = self._call_tool(
                self.viewer_token,
                "cam_get_asset_metadata_batch",
                {"asset_ids": ["asset-allowed", "asset-secret", "asset-b1"]},
            )
            self.assertFalse(is_err)
            self.assertEqual([item["asset_id"] for item in viewer_batch["items"]], ["asset-allowed"])
            self.assertEqual(viewer_batch["items"][0]["rating"], 5)
            self.assertEqual(viewer_batch["items"][0]["design_type"], "petfull")

            is_err, op_batch = self._call_tool(
                self.op_token,
                "cam_get_asset_metadata_batch",
                {"asset_ids": ["asset-allowed", "asset-secret", "asset-b1"]},
            )
            self.assertFalse(is_err)
            self.assertEqual({item["asset_id"] for item in op_batch["items"]}, {"asset-allowed", "asset-secret"})

            fake_search_resp = {
                "search_version": "v3",
                "items": [{"internal_asset_id": "asset-allowed", "id": "ext-file-allowed", "external_source_id": "src-a1", "name": "cat-mama.png", "kind": "image", "mime_type": "image/png"}],
                "total": 1,
                "facets": {"subject": [{"value": "cat", "count": 1}]},
                "has_more": False,
                "next_cursor": None,
            }
            with patch("app.modules.mcp.tools.search_v3_endpoint", new=AsyncMock(return_value=fake_search_resp)) as mocked_search:
                is_err, search_out = self._call_tool(
                    self.viewer_token,
                    "cam_search_assets",
                    {"mode": "text", "query": "cat mama", "limit": 10},
                )
                self.assertFalse(is_err)
                self.assertEqual(search_out["total"], 1)
                called_principal = mocked_search.await_args.kwargs["principal"]
                self.assertEqual(called_principal.active_tenant_id, "tenant-a")
                self.assertFalse(called_principal.platform_admin)


if __name__ == "__main__":
    unittest.main()
