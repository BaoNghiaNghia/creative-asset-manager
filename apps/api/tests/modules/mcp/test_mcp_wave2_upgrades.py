from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings
from app.core.database import Base
from types import SimpleNamespace
from app.modules.assets.model import (
    AssetModel,
    AssetSourceLinkModel,
    ExternalSourceModel,
    SourceAssetModel,
)
from app.modules.auth_persistence.model import (
    AuthAuditEventModel,
    TenantMembershipModel,
    TenantModel,
    UserModel,
)
from app.modules.authorization.folder_scope import ViewerFolderScopeModel
from app.modules.authorization.model import RoleModel
from app.modules.authorization.principal import (
    CurrentPrincipal,
    authorization_error,
    require_authenticated_principal,
)
from app.modules.authorization.seed import seed_tenant_rbac
from app.modules.authorization.service import TenantAuthorizationService
from app.modules.mcp.repository import McpCredentialRepository
from app.modules.mcp.router import router as mcp_router
from app.modules.processing.model import ProcessingJobModel
from app.modules.public_review.model import (
    AssetAnnotationModel,
    PublicShareGuestModel,
    PublicShareModel,
    PublicShareScopeModel,
)
from app.modules.storage.model import AssetStorageObjectModel


def _make_png_bytes(color: tuple[int, int, int] = (20, 120, 220)) -> bytes:
    img = Image.new("RGB", (64, 48), color=color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class _FakeManagedStorage:
    def __init__(self, blobs: dict[str, tuple[bytes, str]]) -> None:
        self._blobs = blobs

    async def open_asset(self, inp):
        raw, ct = self._blobs[inp.remote_file_id]

        async def _gen():
            yield raw

        async def _close():
            return None

        return SimpleNamespace(body=_gen(), content_type=ct, size_bytes=len(raw), close=_close)


class McpWave2UpgradesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_engine(
            "sqlite+pysqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.factory = sessionmaker(self.engine, class_=Session, expire_on_commit=False)

        self.png_bytes = _make_png_bytes()
        self.png_sha = hashlib.sha256(self.png_bytes).hexdigest()
        self.fake_storage = _FakeManagedStorage({"remote-rb-1": (self.png_bytes, "image/png")})

        with self.factory() as session:
            t_a = TenantModel(id="tenant-a", name="Tenant A", slug="tenant-a", status="active")
            t_b = TenantModel(id="tenant-b", name="Tenant B", slug="tenant-b", status="active")
            u_admin = UserModel(
                id="admin-a",
                primary_email="admin@example.test",
                display_name="Admin A",
                status="active",
            )
            u_viewer = UserModel(
                id="viewer-a",
                primary_email="viewer@example.test",
                display_name="Viewer A",
                status="active",
            )
            u_scoped = UserModel(
                id="scoped-viewer-a",
                primary_email="scoped@example.test",
                display_name="Scoped Viewer",
                status="active",
            )
            session.add_all([t_a, t_b, u_admin, u_viewer, u_scoped])
            session.flush()

            m_admin = TenantMembershipModel(
                id="mem-admin-a", tenant_id="tenant-a", user_id="admin-a", status="active"
            )
            m_viewer = TenantMembershipModel(
                id="mem-viewer-a", tenant_id="tenant-a", user_id="viewer-a", status="active"
            )
            m_scoped = TenantMembershipModel(
                id="mem-scoped-a", tenant_id="tenant-a", user_id="scoped-viewer-a", status="active"
            )
            session.add_all([m_admin, m_viewer, m_scoped])
            session.flush()

            seed_tenant_rbac(session, "tenant-a")
            seed_tenant_rbac(session, "tenant-b")

            def _rid(key: str) -> str:
                role = session.scalar(
                    select(RoleModel).where(
                        RoleModel.tenant_id == "tenant-a", RoleModel.role_key == key
                    )
                )
                assert role is not None
                return role.id

            authz = TenantAuthorizationService(session)
            authz.assign_role(
                tenant_id="tenant-a", membership_id="mem-admin-a", role_id=_rid("tenant_admin")
            )
            authz.assign_role(
                tenant_id="tenant-a", membership_id="mem-viewer-a", role_id=_rid("viewer")
            )
            authz.assign_role(
                tenant_id="tenant-a", membership_id="mem-scoped-a", role_id=_rid("viewer")
            )

            # Seed ExternalSource + Folder + Asset + StorageObject + Review Share + Annotation + Failed Job
            ext = ExternalSourceModel(
                id="src-1",
                tenant_id="tenant-a",
                source_type="google_drive",
                source_key="gdrive-main",
                display_name="Main Drive",
                status="active",
                source_metadata={"root_folder_id": "root"},
            )
            session.add(ext)
            session.flush()

            folder_allowed = SourceAssetModel(
                id="sa-folder-allowed",
                tenant_id="tenant-a",
                external_source_id="src-1",
                external_asset_id="folder-allowed",
                parent_external_id="root",
                filename="Allowed Folder",
                is_folder=True,
            )
            folder_secret = SourceAssetModel(
                id="sa-folder-secret",
                tenant_id="tenant-a",
                external_source_id="src-1",
                external_asset_id="folder-secret",
                parent_external_id="root",
                filename="Secret Folder",
                is_folder=True,
            )
            src_asset = SourceAssetModel(
                id="sa-img-1",
                tenant_id="tenant-a",
                external_source_id="src-1",
                external_asset_id="drive-file-1",
                parent_external_id="folder-secret",
                filename="hat-hero.png",
                mime_type="image/png",
                size_bytes=len(self.png_bytes),
                is_folder=False,
            )
            asset = AssetModel(
                id="asset-1",
                tenant_id="tenant-a",
                content_hash=self.png_sha,
                mime_type="image/png",
                size_bytes=len(self.png_bytes),
            )
            session.add_all([folder_allowed, folder_secret, src_asset, asset])
            session.flush()

            session.add(
                AssetSourceLinkModel(
                    tenant_id="tenant-a",
                    asset_id="asset-1",
                    source_asset_id="sa-img-1",
                )
            )
            session.add(
                AssetStorageObjectModel(
                    id="sto-1",
                    tenant_id="tenant-a",
                    asset_id="asset-1",
                    content_hash=self.png_sha,
                    storage_provider="managed_r2",
                    remote_file_id="remote-rb-1",
                    status="stored",
                )
            )
            # Restrict scoped-viewer-a to folder-allowed (so asset-1 in folder-secret is outside scope!)
            session.add(
                ViewerFolderScopeModel(
                    tenant_id="tenant-a",
                    tenant_membership_id="mem-scoped-a",
                    external_source_id="src-1",
                    folder_external_id="folder-allowed",
                )
            )

            share = PublicShareModel(
                id="share-1",
                public_id="pub-share-1",
                tenant_id="tenant-a",
                name="Q4 Hat Review",
                secret_digest="a" * 64,
                status="active",
                allow_comments=True,
                allow_download=False,
                created_by="admin-a",
            )
            session.add(share)
            session.flush()
            session.add(
                PublicShareScopeModel(
                    tenant_id="tenant-a",
                    share_id="share-1",
                    external_source_id="src-1",
                    folder_external_id="folder-secret",
                    folder_name="Secret Folder",
                )
            )
            guest = PublicShareGuestModel(
                id="guest-1",
                tenant_id="tenant-a",
                share_id="share-1",
                display_name="Client Alice",
            )
            session.add(guest)
            session.flush()

            issue = AssetAnnotationModel(
                id="issue-1",
                tenant_id="tenant-a",
                share_id="share-1",
                asset_id="asset-1",
                source_asset_id="sa-img-1",
                guest_id="guest-1",
                anchor_x=0.42,
                anchor_y=0.68,
                content_json={"type": "doc", "content": []},
                plain_text="Increase embroidery outline thickness on the brim logo.",
                status="open",
            )
            reply = AssetAnnotationModel(
                id="reply-1",
                tenant_id="tenant-a",
                share_id="share-1",
                asset_id="asset-1",
                source_asset_id="sa-img-1",
                guest_id="guest-1",
                parent_annotation_id="issue-1",
                content_json={"type": "doc", "content": []},
                plain_text="Agreed, let's make it 2.5mm.",
                status="open",
            )
            session.add_all([issue, reply])

            failed_job = ProcessingJobModel(
                id="job-fail-1",
                tenant_id="tenant-a",
                job_type="asset_analyze",
                entity_type="asset",
                entity_id="asset-1",
                idempotency_key="job-idem-1",
                payload_json={"asset_id": "asset-1"},
                status="failed",
                attempt_count=2,
                max_attempts=5,
                last_error_code="PROVIDER_TIMEOUT",
                last_error_message="Upstream AI timeout",
            )
            pending_job = ProcessingJobModel(
                id="job-pend-1",
                tenant_id="tenant-a",
                job_type="asset_analyze",
                entity_type="asset",
                entity_id="asset-1",
                idempotency_key="job-idem-2",
                payload_json={"asset_id": "asset-1"},
                status="pending",
                attempt_count=0,
                max_attempts=5,
            )
            session.add_all([failed_job, pending_job])

            repo = McpCredentialRepository(session)
            _, self.admin_token = repo.create_credential(
                tenant_id="tenant-a",
                user_id="admin-a",
                membership_id="mem-admin-a",
                name="Admin Full Wave2 Key",
                allowed_permissions=[
                    "assets.read",
                    "search.read",
                    "realistic_review_ugc.read",
                    "etsy_spy.read",
                    "public_review.read",
                    "public_review.resolve",
                    "public_review.manage",
                    "ai_operations.read",
                    "ai_budget.read",
                    "ai_jobs.retry",
                    "ai_jobs.cancel",
                ],
                allow_mutations=True,
                rate_limit_per_minute=120,
            )
            _, self.scoped_viewer_token = repo.create_credential(
                tenant_id="tenant-a",
                user_id="scoped-viewer-a",
                membership_id="mem-scoped-a",
                name="Scoped Viewer Review Key",
                allowed_permissions=["assets.read", "public_review.read"],
                allow_mutations=False,
                rate_limit_per_minute=60,
            )
            _, self.review_only_no_assets_token = repo.create_credential(
                tenant_id="tenant-a",
                user_id="viewer-a",
                membership_id="mem-viewer-a",
                name="Review Only No Assets Key",
                allowed_permissions=["public_review.read"],
                allow_mutations=False,
                rate_limit_per_minute=60,
            )
            session.commit()

        self.settings = Settings(
            CAM_MCP_ENABLED=True,
            PUBLIC_APP_URL="https://creative-assets.ddns.net",
            DATABASE_POOL_SIZE=8,
            DATABASE_MAX_OVERFLOW=4,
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

    def _principal_for(self, user_id: str, membership_id: str) -> CurrentPrincipal:
        with self.factory() as session:
            eff = TenantAuthorizationService(session).get_effective_permissions(
                tenant_id="tenant-a", user_id=user_id
            )
        return CurrentPrincipal(
            user_id=user_id,
            active_tenant_id="tenant-a",
            membership_id=membership_id,
            external_identity=None,
            effective_roles=eff.roles,
            effective_permissions=eff.permissions,
            platform_admin=False,
            session_id="sess-interactive",
            authorization_source="tenant_rbac",
            navigation_modules=eff.navigation_modules,
        )

    def _patches(self):
        return (
            patch("app.modules.mcp.router.get_settings", return_value=self.settings),
            patch("app.modules.mcp.auth.get_settings", return_value=self.settings),
            patch("app.modules.mcp.auth.SessionLocal", self.factory),
            patch("app.modules.mcp.tools.SessionLocal", self.factory),
            patch("app.modules.mcp.tools.get_settings", return_value=self.settings),
            patch("app.modules.mcp.ai_operations_tools.get_settings", return_value=self.settings),
            patch("app.modules.mcp.management.get_settings", return_value=self.settings),
            patch("app.modules.mcp.management.SessionLocal", self.factory),
            patch(
                "app.modules.mcp.inline_images.build_managed_storage_provider",
                return_value=self.fake_storage,
            ),
        )

    def _rpc(
        self,
        client: TestClient,
        token: str,
        method: str,
        params: dict | None = None,
        extra_headers: dict[str, str] | None = None,
    ):
        headers = {"Authorization": f"Bearer {token}", **(extra_headers or {})}
        return client.post(
            "/api/v1/mcp",
            headers=headers,
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
        )

    def test_mcp_protocol_resources_templates_completions_logging_and_headers(self) -> None:
        with (
            self._patches()[0],
            self._patches()[1],
            self._patches()[2],
            self._patches()[3],
            self._patches()[4],
            self._patches()[5],
            self._patches()[6],
            self._patches()[7],
            self._patches()[8],
        ):
            client = TestClient(self.app)

            init_res = self._rpc(
                client,
                self.admin_token,
                "initialize",
                {"protocolVersion": "2025-06-18"},
            )
            self.assertEqual(init_res.status_code, 200)
            self.assertEqual(init_res.headers.get("mcp-protocol-version"), "2025-06-18")
            caps = init_res.json()["result"]["capabilities"]
            self.assertIn("resources", caps)
            self.assertIn("completions", caps)
            self.assertIn("logging", caps)
            self.assertIn("prompts", caps)

            # Echo negotiated MCP-Protocol-Version header on subsequent requests
            log_ok = self._rpc(
                client,
                self.admin_token,
                "logging/setLevel",
                {"level": "warning"},
                extra_headers={"MCP-Protocol-Version": "2025-06-18"},
            )
            self.assertEqual(log_ok.status_code, 200)
            self.assertEqual(log_ok.headers.get("mcp-protocol-version"), "2025-06-18")
            self.assertEqual(log_ok.json()["result"], {})

            log_bad = self._rpc(client, self.admin_token, "logging/setLevel", {"level": "verbose"})
            self.assertEqual(log_bad.json()["error"]["code"], -32602)

            # Completions
            comp = self._rpc(
                client,
                self.admin_token,
                "completion/complete",
                {
                    "ref": {"type": "ref/prompt", "name": "visual-design-qa"},
                    "argument": {"name": "workspace", "value": "rev"},
                },
            )
            self.assertEqual(comp.json()["result"]["completion"]["values"], ["review-board"])

            # Prompts (5 prompts including review-board-triage & ai-job-queue-triage)
            prompts = self._rpc(client, self.admin_token, "prompts/list").json()["result"]["prompts"]
            self.assertEqual(len(prompts), 5)
            rb_prompt = self._rpc(
                client,
                self.admin_token,
                "prompts/get",
                {"name": "review-board-triage", "arguments": {"status": "open", "share_id": "share-1"}},
            ).json()["result"]
            self.assertIn("cam_review_board_query", rb_prompt["messages"][0]["content"]["text"])

            # tools/list(only_authorized=True) filters down strictly to authorized tools for narrow key
            narrow_all = self._rpc(client, self.review_only_no_assets_token, "tools/list").json()["result"]["tools"]
            self.assertEqual(len(narrow_all), 19)
            narrow_auth = self._rpc(
                client,
                self.review_only_no_assets_token,
                "tools/list",
                {"only_authorized": True},
            ).json()["result"]["tools"]
            self.assertEqual([t["name"] for t in narrow_auth], ["cam_review_board_query"])

            # Resources & Templates RBAC filtering + live read
            narrow_res = self._rpc(
                client, self.review_only_no_assets_token, "resources/list"
            ).json()["result"]["resources"]
            self.assertEqual(
                [r["uri"] for r in narrow_res],
                ["cam://workspace/overview", "cam://review-board/stats"],
            )
            narrow_tpl = self._rpc(
                client, self.review_only_no_assets_token, "resources/templates/list"
            ).json()["result"]["resourceTemplates"]
            self.assertEqual(
                [t["uriTemplate"] for t in narrow_tpl],
                ["cam://review-board/issues/{issue_id}"],
            )

            overview_doc = json.loads(
                self._rpc(
                    client,
                    self.review_only_no_assets_token,
                    "resources/read",
                    {"uri": "cam://workspace/overview"},
                ).json()["result"]["contents"][0]["text"]
            )
            self.assertEqual(overview_doc["authorized_tools"], ["cam_review_board_query"])

            issue_res_doc = json.loads(
                self._rpc(
                    client,
                    self.admin_token,
                    "resources/read",
                    {"uri": "cam://review-board/issues/issue-1"},
                ).json()["result"]["contents"][0]["text"]
            )
            self.assertEqual(issue_res_doc["issue"]["id"], "issue-1")
            self.assertIn("mcp_ticket=", issue_res_doc["issue"]["asset"]["preview_url"])

    def test_review_board_vision_folder_scope_and_actions(self) -> None:
        p = self._patches()
        with p[0], p[1], p[2], p[3], p[4], p[5], p[6], p[7], p[8]:
            client = TestClient(self.app)

            # 1. Admin gets signed preview link + inline WebP image block on issue_detail!
            detail_call = self._rpc(
                client,
                self.admin_token,
                "tools/call",
                {
                    "name": "cam_review_board_query",
                    "arguments": {
                        "dataset": "issue_detail",
                        "issue_id": "issue-1",
                        "include_inline_image": True,
                    },
                },
            ).json()["result"]
            self.assertFalse(detail_call["isError"])
            self.assertEqual(len(detail_call["content"]), 2)
            self.assertEqual(detail_call["content"][1]["type"], "image")
            self.assertEqual(detail_call["content"][1]["mimeType"], "image/webp")
            parsed_detail = json.loads(detail_call["content"][0]["text"])
            self.assertIn("mcp_ticket=", parsed_detail["issue"]["asset"]["preview_url"])
            self.assertEqual(len(parsed_detail["issue"]["replies"]), 1)

            # 2. Scoped viewer whose folder scope excludes folder-secret does NOT get asset media URL or inline image!
            scoped_call = self._rpc(
                client,
                self.scoped_viewer_token,
                "tools/call",
                {
                    "name": "cam_review_board_query",
                    "arguments": {
                        "dataset": "issue_detail",
                        "issue_id": "issue-1",
                        "include_inline_image": True,
                    },
                },
            ).json()["result"]
            self.assertFalse(scoped_call["isError"])
            self.assertEqual(len(scoped_call["content"]), 1)
            scoped_parsed = json.loads(scoped_call["content"][0]["text"])
            self.assertNotIn("preview_url", scoped_parsed["issue"]["asset"])

            # 3. Review-only key WITHOUT assets.read also does NOT leak inline asset bytes!
            no_asset_call = self._rpc(
                client,
                self.review_only_no_assets_token,
                "tools/call",
                {
                    "name": "cam_review_board_query",
                    "arguments": {
                        "dataset": "issue_detail",
                        "issue_id": "issue-1",
                        "include_inline_image": True,
                    },
                },
            ).json()["result"]
            self.assertEqual(len(no_asset_call["content"]), 1)

            # 4. Resolve & reopen issue + dry_run preview + share lifecycle via cam_review_board_action
            dry = json.loads(
                self._rpc(
                    client,
                    self.admin_token,
                    "tools/call",
                    {
                        "name": "cam_review_board_action",
                        "arguments": {"action": "resolve_issue", "issue_id": "issue-1", "dry_run": True},
                    },
                ).json()["result"]["content"][0]["text"]
            )
            self.assertEqual(dry["status"], "preview_confirmation_required")

            resolved = json.loads(
                self._rpc(
                    client,
                    self.admin_token,
                    "tools/call",
                    {
                        "name": "cam_review_board_action",
                        "arguments": {
                            "action": "resolve_issue",
                            "issue_id": "issue-1",
                            "idempotency_key": "rb-res-1",
                        },
                    },
                ).json()["result"]["content"][0]["text"]
            )
            self.assertEqual(resolved["status"], "committed")
            self.assertEqual(resolved["result"]["issue"]["status"], "resolved")

            reopened = json.loads(
                self._rpc(
                    client,
                    self.admin_token,
                    "tools/call",
                    {
                        "name": "cam_review_board_action",
                        "arguments": {"action": "reopen_issue", "issue_id": "issue-1"},
                    },
                ).json()["result"]["content"][0]["text"]
            )
            self.assertEqual(reopened["result"]["issue"]["status"], "open")

    def test_ai_operations_query_and_job_recovery_actions(self) -> None:
        p = self._patches()
        with p[0], p[1], p[2], p[3], p[4], p[5], p[6], p[7], p[8]:
            client = TestClient(self.app)

            failures_res = json.loads(
                self._rpc(
                    client,
                    self.admin_token,
                    "tools/call",
                    {"name": "cam_ai_operations_query", "arguments": {"dataset": "failures", "days": 30}},
                ).json()["result"]["content"][0]["text"]
            )
            self.assertEqual(failures_res["dataset"], "failures")
            self.assertTrue(any(item["error_code"] == "PROVIDER_TIMEOUT" for item in failures_res["items"]))

            retried = json.loads(
                self._rpc(
                    client,
                    self.admin_token,
                    "tools/call",
                    {
                        "name": "cam_ai_operations_action",
                        "arguments": {
                            "action": "retry_job",
                            "job_id": "job-fail-1",
                            "reason": "MCP automated retry",
                        },
                    },
                ).json()["result"]["content"][0]["text"]
            )
            self.assertEqual(retried["status"], "committed")
            self.assertIn(retried["result"]["job"]["status"], {"pending", "retry"})

            cancelled = json.loads(
                self._rpc(
                    client,
                    self.admin_token,
                    "tools/call",
                    {
                        "name": "cam_ai_operations_action",
                        "arguments": {
                            "action": "cancel_job",
                            "job_id": "job-pend-1",
                            "reason": "MCP cancel test",
                        },
                    },
                ).json()["result"]["content"][0]["text"]
            )
            self.assertEqual(cancelled["status"], "committed")

    def test_key_update_zero_downtime_rotation_usage_telemetry_and_diagnostics(self) -> None:
        p = self._patches()
        with p[0], p[1], p[2], p[3], p[4], p[5], p[6], p[7], p[8]:
            client = TestClient(self.app)
            self.current_principal = self._principal_for("viewer-a", "mem-viewer-a")

            # 1. Mint initial read-only key
            created = client.post(
                "/api/v1/mcp/keys",
                json={"name": "Laptop Key v1", "allowed_permissions": ["assets.read"], "rate_limit_per_minute": 30},
            ).json()
            raw_v1 = created["api_key"]
            cid_v1 = created["credential"]["credential_id"]

            # Make 2 RPC calls to generate live rate-limit usage telemetry
            self.assertEqual(self._rpc(client, raw_v1, "ping").status_code, 200)
            self.assertEqual(self._rpc(client, raw_v1, "ping").status_code, 200)

            listed = client.get("/api/v1/mcp/keys").json()
            v1_row = next(c for c in listed["credentials"] if c["credential_id"] == cid_v1)
            self.assertEqual(v1_row["requests_last_hour"], 2)
            self.assertEqual(v1_row["requests_current_minute"], 2)
            self.assertIsNotNone(v1_row["expires_in_days_remaining"])

            # 2. PATCH in-place to upgrade scopes & rate limit WITHOUT changing raw_v1 token!
            patched = client.patch(
                f"/api/v1/mcp/keys/{cid_v1}",
                json={
                    "name": "Laptop Key v1 (Upgraded)",
                    "allowed_permissions": ["assets.read", "public_review.resolve"],
                    "allow_mutations": True,
                    "rate_limit_per_minute": 90,
                },
            )
            self.assertEqual(patched.status_code, 200)
            p_cred = patched.json()["credential"]
            self.assertEqual(p_cred["name"], "Laptop Key v1 (Upgraded)")
            self.assertTrue(p_cred["allow_mutations"])
            self.assertIn("public_review.read", p_cred["allowed_permissions"])
            self.assertEqual(p_cred["rate_limit_per_minute"], 90)

            # Same raw_v1 token still authenticates with the upgraded permissions!
            diag_tok = client.post("/api/v1/mcp/diagnostics", json={"api_key": raw_v1})
            self.assertEqual(diag_tok.status_code, 200)
            diag_json = diag_tok.json()
            self.assertTrue(diag_json["ok"])
            self.assertTrue(diag_json["token_check"]["valid"])
            self.assertNotIn(raw_v1, diag_tok.text)
            self.assertIn("cam_review_board_action", diag_json["authorized_tools"])

            # 3. Zero-downtime rotation with 60-minute grace period: BOTH old and new keys work during grace!
            rotated = client.post(
                f"/api/v1/mcp/keys/{cid_v1}/rotate",
                json={"grace_period_minutes": 60, "expires_in_days": 90},
            )
            self.assertEqual(rotated.status_code, 201)
            rot_json = rotated.json()
            raw_v2 = rot_json["api_key"]
            cid_v2 = rot_json["credential"]["credential_id"]
            self.assertNotEqual(raw_v1, raw_v2)
            self.assertEqual(rot_json["previous_credential"]["status"], "active")

            self.assertEqual(self._rpc(client, raw_v1, "ping").status_code, 200)
            self.assertEqual(self._rpc(client, raw_v2, "ping").status_code, 200)

            # 4. Immediate rotation (grace_period_minutes=0) revokes old key immediately!
            rotated_imm = client.post(
                f"/api/v1/mcp/keys/{cid_v2}/rotate",
                json={"grace_period_minutes": 0},
            )
            self.assertEqual(rotated_imm.status_code, 201)
            raw_v3 = rotated_imm.json()["api_key"]
            self.assertEqual(self._rpc(client, raw_v2, "ping").status_code, 401)
            self.assertEqual(self._rpc(client, raw_v3, "ping").status_code, 200)

            with self.factory() as session:
                actions = set(
                    session.scalars(
                        select(AuthAuditEventModel.action).where(
                            AuthAuditEventModel.tenant_id == "tenant-a"
                        )
                    )
                )
            self.assertIn("mcp_credential_updated", actions)
            self.assertIn("mcp_credential_rotated", actions)


if __name__ == "__main__":
    unittest.main()
