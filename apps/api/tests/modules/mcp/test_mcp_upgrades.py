from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timedelta, timezone
import io
import json
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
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
from app.modules.authorization.seed import seed_tenant_rbac
from app.modules.authorization.service import TenantAuthorizationService
from app.modules.etsy_spy.model import (
    EtsySpyBlacklist,
    EtsySpyListing,
    EtsySpyPicked,
    EtsySpyTrademark,
    EtsySpyWinKeyword,
)
from app.modules.mcp.auth import authenticate_mcp_token
from app.modules.mcp.inline_images import download_external_https_bytes, resolve_mcp_upload_file
from app.modules.mcp.model import McpIdempotencyRecordModel, McpRateLimitWindowModel
from app.modules.mcp.repository import (
    McpCredentialRepository,
    _reset_prune_throttle,
    prune_stale_mcp_records,
)
from app.modules.mcp.router import router as mcp_router
from app.modules.mcp.tools import McpToolExecutionError
from app.modules.realistic_review_ugc.model import RrugcProductModel, RrugcProductReferenceModel
from app.modules.storage.model import AssetStorageObjectModel
from app.modules.tag.model import TagModel


def _make_png_bytes(width: int = 1200, height: int = 800, color: tuple[int, int, int] = (40, 110, 220)) -> bytes:
    img = Image.new("RGB", (width, height), color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class _FakeManagedStorage:
    def __init__(self, blobs: dict[str, bytes]):
        self.blobs = blobs

    async def open_asset(self, inp) :
        raw = self.blobs[inp.remote_file_id]

        async def _gen():
            yield raw

        async def _close():
            return None

        return SimpleNamespace(
            body=_gen(),
            content_type=inp.content_type or "image/png",
            size_bytes=len(raw),
            close=_close,
        )


class McpUpgradesTest(unittest.TestCase):
    def setUp(self) -> None:
        _reset_prune_throttle()
        self.engine = create_engine(
            "sqlite+pysqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.factory = sessionmaker(self.engine, class_=Session, expire_on_commit=False)

        self.sample_png = _make_png_bytes(1024, 768)
        self.fake_storage = _FakeManagedStorage(
            {
                "r2://asset-1.png": self.sample_png, "r2://asset-secret.png": self.sample_png,
                "r2://gator-prod-ref.png": _make_png_bytes(900, 900, (200, 80, 40)),
            }
        )

        now = datetime.now(timezone.utc)
        with self.factory() as session:
            tenant = TenantModel(id="tenant-a", name="Tenant A", slug="tenant-a", status="active")
            admin = UserModel(id="admin-a", primary_email="admin@example.test", status="active")
            viewer = UserModel(id="viewer-a", primary_email="viewer@example.test", status="active")
            session.add_all([tenant, admin, viewer])
            session.flush()

            mem_admin = TenantMembershipModel(
                id="mem-admin", tenant_id="tenant-a", user_id="admin-a", status="active"
            )
            mem_viewer = TenantMembershipModel(
                id="mem-viewer", tenant_id="tenant-a", user_id="viewer-a", status="active"
            )
            session.add_all([mem_admin, mem_viewer])
            session.flush()

            seed_tenant_rbac(session, "tenant-a")
            admin_role = session.scalar(
                select(RoleModel).where(
                    RoleModel.tenant_id == "tenant-a", RoleModel.role_key == "tenant_admin"
                )
            )
            viewer_role = session.scalar(
                select(RoleModel).where(
                    RoleModel.tenant_id == "tenant-a", RoleModel.role_key == "viewer"
                )
            )
            assert admin_role is not None and viewer_role is not None
            authz = TenantAuthorizationService(session)
            authz.assign_role(tenant_id="tenant-a", membership_id="mem-admin", role_id=admin_role.id)
            authz.assign_role(tenant_id="tenant-a", membership_id="mem-viewer", role_id=viewer_role.id)

            # Seed Explorer source, folders, asset, Managed Storage object, and system tags
            src = ExternalSourceModel(
                id="src-1",
                tenant_id="tenant-a",
                source_key="drive-main",
                source_type="google_drive",
                display_name="Main Drive",
                status="active",
                source_metadata={"root_folder_id": "root"},
            )
            folder_allowed = SourceAssetModel(
                id="sa-folder-allowed",
                tenant_id="tenant-a",
                external_source_id="src-1",
                external_asset_id="folder-allowed",
                parent_external_id="root",
                filename="listing - 1888999000 - Dog Mom Hat",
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
            sa_file = SourceAssetModel(
                id="sa-file-1",
                tenant_id="tenant-a",
                external_source_id="src-1",
                external_asset_id="drive-file-1",
                parent_external_id="folder-allowed",
                filename="dog-mom-cap.png",
                mime_type="image/png",
                size_bytes=len(self.sample_png),
                is_folder=False,
            )
            sa_secret_file = SourceAssetModel(
                id="sa-file-secret",
                tenant_id="tenant-a",
                external_source_id="src-1",
                external_asset_id="drive-file-secret",
                parent_external_id="folder-secret",
                filename="secret.png",
                mime_type="image/png",
                size_bytes=len(self.sample_png),
                is_folder=False,
            )
            asset_1 = AssetModel(
                id="asset-1",
                tenant_id="tenant-a",
                content_hash="a" * 64,
                mime_type="image/png",
                size_bytes=len(self.sample_png),
            )
            asset_secret = AssetModel(
                id="asset-secret",
                tenant_id="tenant-a",
                content_hash="b" * 64,
                mime_type="image/png",
                size_bytes=len(self.sample_png),
            )
            session.add_all(
                [src, folder_allowed, folder_secret, sa_file, sa_secret_file, asset_1, asset_secret]
            )
            session.flush()
            session.add_all(
                [
                    AssetSourceLinkModel(
                        tenant_id="tenant-a", asset_id="asset-1", source_asset_id="sa-file-1"
                    ),
                    AssetSourceLinkModel(
                        tenant_id="tenant-a",
                        asset_id="asset-secret",
                        source_asset_id="sa-file-secret",
                    ),
                    AssetStorageObjectModel(
                        id="stor-1",
                        tenant_id="tenant-a",
                        asset_id="asset-1",
                        content_hash="a" * 64,
                        storage_provider="cloudflare_r2",
                        status="stored",
                        remote_file_id="r2://asset-1.png",
                    ),
                    AssetStorageObjectModel(
                        id="stor-secret",
                        tenant_id="tenant-a",
                        asset_id="asset-secret",
                        content_hash="b" * 64,
                        storage_provider="cloudflare_r2",
                        status="stored",
                        remote_file_id="r2://asset-secret.png",
                    ),
                    ViewerFolderScopeModel(
                        tenant_id="tenant-a",
                        tenant_membership_id="mem-viewer",
                        external_source_id="src-1",
                        folder_external_id="folder-allowed",
                        folder_name="Allowed Product Folder",
                    ),
                    TagModel(id="tag-hero", name="Hero", color="#2563eb", group_key="role", is_system=True),
                    TagModel(id="tag-alt", name="Alt", color="#16a34a", group_key="role", is_system=True),
                    TagModel(id="tag-hat", name="Hat", color="#9333ea", group_key=None, is_system=True),
                ]
            )

            # Seed GatorHats product + reference
            prod = RrugcProductModel(
                id="prod-1",
                tenant_id="tenant-a",
                sku="GH-CAP-01",
                name="Vintage Washed Cap",
                product_type="hat",
                status="active",
                created_by_user_id="admin-a",
            )
            pref = RrugcProductReferenceModel(
                id="pref-1",
                tenant_id="tenant-a",
                product_id="prod-1",
                view_type="front",
                remote_file_id="r2://gator-prod-ref.png",
                content_hash="c" * 64,
                image_format="png",
                width=900,
                height=900,
                size_bytes=len(self.sample_png),
                version=1,
                content_type="image/png",
                created_by_user_id="admin-a",
            )
            session.add_all([prod, pref])

            # Seed qualified Etsy Spy listing + cached trademark
            listing = EtsySpyListing(
                tenant_id="tenant-a",
                agent_id="agent-1",
                source_session_id="sess-1",
                listing_key="1888999000",
                source_kind="search",
                has_search=True,
                keyword="dog mom hat",
                title="Vintage Embroidered Dog Mom Hat Gift For Her",
                url="https://www.etsy.com/listing/1888999000",
                badge="Bestseller",
                search_badge="Bestseller",
                bestseller=True,
                views24h=120,
                bought24h=8,
                in_carts=25,
                item_reviews=85,
                demand_score=92.5,
                is_current=True,
                observed_at=now,
                updated_at=now,
                metadata_json={"thumbnailUrl": "https://i.etsystatic.com/12345/r/il/abc/1888999000.jpg"},
            )
            tm = EtsySpyTrademark(
                tenant_id="tenant-a",
                agent_id="agent-1",
                check_id="tm-1",
                kind="keyword",
                keyword="dog mom",
                live_count=1,
                status="LIVE",
                matched_json=[
                    {
                        "markText": "DOG MOM CLUB",
                        "serialNumber": "97000111",
                        "liveStatus": "LIVE",
                    }
                ],
                checked_at=now,
            )
            session.add_all([listing, tm])
            session.flush()

            repo = McpCredentialRepository(session)
            self.admin_mut_cred, self.admin_mut_token = repo.create_credential(
                tenant_id="tenant-a",
                user_id="admin-a",
                membership_id="mem-admin",
                name="Admin Full Action Key",
                allowed_permissions=[
                    "assets.read",
                    "assets.manage",
                    "search.read",
                    "realistic_review_ugc.read",
                    "realistic_review_ugc.run",
                    "etsy_spy.read",
                    "etsy_spy.manage",
                ],
                allow_mutations=True,
                rate_limit_per_minute=120,
            )
            self.readonly_cred, self.readonly_token = repo.create_credential(
                tenant_id="tenant-a",
                user_id="viewer-a",
                membership_id="mem-viewer",
                name="Viewer Read Key",
                allowed_permissions=[
                    "assets.read",
                    "realistic_review_ugc.read",
                    "etsy_spy.read",
                ],
                allow_mutations=False,
                rate_limit_per_minute=120,
            )
            session.commit()

        self.settings = Settings(
            CAM_MCP_ENABLED=True,
            PUBLIC_APP_URL="https://creative-assets.ddns.net",
        )

    def tearDown(self) -> None:
        self.engine.dispose()

    def _client_ctx(self):
        api = FastAPI()
        api.state.settings = self.settings
        api.include_router(mcp_router)
        return (
            TestClient(api),
            patch("app.modules.mcp.router.get_settings", return_value=self.settings),
            patch("app.modules.mcp.auth.get_settings", return_value=self.settings),
            patch("app.modules.mcp.auth.SessionLocal", self.factory),
            patch("app.modules.mcp.tools.SessionLocal", self.factory),
            patch(
                "app.modules.mcp.inline_images.build_managed_storage_provider",
                return_value=self.fake_storage,
            ),
        )

    def test_mutation_payload_limit_22mib_vs_readonly_256kib(self) -> None:
        client, p1, p2, p3, p4, p5 = self._client_ctx()
        with p1, p2, p3, p4, p5:
            medium_payload = (
                b'{"jsonrpc":"2.0","id":1,"method":"ping","params":{"pad":"'
                + (b"x" * 350_000)
                + b'"}}'
            )
            ro_resp = client.post(
                "/api/v1/mcp",
                content=medium_payload,
                headers={
                    "Authorization": f"Bearer {self.readonly_token}",
                    "Content-Type": "application/json",
                },
            )
            self.assertEqual(ro_resp.status_code, 413)
            self.assertIn("256 KiB", ro_resp.json()["detail"]["message"])

            mut_resp = client.post(
                "/api/v1/mcp",
                content=medium_payload,
                headers={
                    "Authorization": f"Bearer {self.admin_mut_token}",
                    "Content-Type": "application/json",
                },
            )
            self.assertEqual(mut_resp.status_code, 200)
            self.assertEqual(mut_resp.json()["result"], {})

            over_22m = client.post(
                "/api/v1/mcp",
                content=b"{}",
                headers={
                    "Authorization": f"Bearer {self.admin_mut_token}",
                    "Content-Type": "application/json",
                    "Content-Length": str(23 * 1024 * 1024),
                },
            )
            self.assertEqual(over_22m.status_code, 413)
            self.assertIn("22 MiB", over_22m.json()["detail"]["message"])

    def test_upload_resolver_supports_asset_id_internal_url_and_ssrf_safe_external_https(self) -> None:
        with (
            patch("app.modules.mcp.auth.get_settings", return_value=self.settings),
            patch(
                "app.modules.mcp.inline_images.build_managed_storage_provider",
                return_value=self.fake_storage,
            ),
        ):
            with self.factory() as session:
                admin_ctx = authenticate_mcp_token(session, self.admin_mut_token, consume_quota=False)
                viewer_ctx = authenticate_mcp_token(session, self.readonly_token, consume_quota=False)

                # 1. Resolve via tenant asset_id from Managed Storage
                up_asset = asyncio.run(
                    resolve_mcp_upload_file(
                        {"asset_id": "asset-1"},
                        session=session,
                        context=admin_ctx,
                        default_filename="fallback.png",
                        default_content_type="image/png",
                    )
                )
                self.assertEqual(up_asset.filename, "dog-mom-cap.png")
                self.assertEqual(asyncio.run(up_asset.read()), self.sample_png)

                # 2. Folder-restricted viewer cannot load out-of-scope asset_id
                with self.assertRaises(McpToolExecutionError) as denied:
                    asyncio.run(
                        resolve_mcp_upload_file(
                            {"asset_id": "asset-secret"},
                            session=session,
                            context=viewer_ctx,
                            default_filename="fallback.png",
                            default_content_type="image/png",
                        )
                    )
                self.assertEqual(denied.exception.code, "viewer_folder_scope_denied")

                # 3. Resolve via internal CAM media URL
                up_internal = asyncio.run(
                    resolve_mcp_upload_file(
                        {
                            "file_url": "https://creative-assets.ddns.net/api/v1/realistic-review-ugc/products/prod-1/references/pref-1/image"
                        },
                        session=session,
                        context=admin_ctx,
                        default_filename="ref.png",
                        default_content_type="image/png",
                    )
                )
                self.assertGreater(len(asyncio.run(up_internal.read())), 100)

                # 4. SSRF blocks non-HTTPS, loopback, cloud metadata, and private DNS resolution
                for unsafe in (
                    "http://93.184.216.34/test.png",
                    "https://127.0.0.1/admin",
                    "https://169.254.169.254/latest/meta-data/",
                ):
                    with self.assertRaises(McpToolExecutionError) as ssrf_err:
                        asyncio.run(download_external_https_bytes(unsafe))
                    self.assertEqual(ssrf_err.exception.code, "unsafe_file_url")

                async def _private_dns(_host: str):
                    return ("10.0.0.25",)

                with self.assertRaises(McpToolExecutionError) as rebind_err:
                    asyncio.run(
                        download_external_https_bytes(
                            "https://evil.example.com/image.png",
                            dns_resolver=_private_dns,
                        )
                    )
                self.assertEqual(rebind_err.exception.code, "unsafe_file_url")

                # 5. Valid public HTTPS download with pinned IP + Host header succeeds
                async def _public_dns(_host: str):
                    return ("93.184.216.34",)

                def _mock_handler(req: httpx.Request) -> httpx.Response:
                    self.assertEqual(req.url.host, "93.184.216.34")
                    self.assertEqual(req.headers.get("Host"), "cdn.example.com")
                    return httpx.Response(
                        200,
                        content=self.sample_png,
                        headers={"content-type": "image/png"},
                    )

                data, fname, ct = asyncio.run(
                    download_external_https_bytes(
                        "https://cdn.example.com/assets/hat-front.png",
                        dns_resolver=_public_dns,
                        transport=httpx.MockTransport(_mock_handler),
                    )
                )
                self.assertEqual(data, self.sample_png)
                self.assertEqual(fname, "hat-front.png")
                self.assertEqual(ct, "image/png")

    def test_ttl_pruning_cleans_stale_idempotency_and_orphaned_rate_windows(self) -> None:
        now = datetime.now(timezone.utc)
        with self.factory() as session:
            session.add_all(
                [
                    McpIdempotencyRecordModel(
                        id="idem-stale",
                        tenant_id="tenant-a",
                        credential_id=self.admin_mut_cred.id,
                        tool_name="cam_etsy_spy_action",
                        idempotency_key="old-key",
                        request_hash="1" * 64,
                        response_json={"ok": True},
                        created_at=now - timedelta(days=9),
                    ),
                    McpIdempotencyRecordModel(
                        id="idem-fresh",
                        tenant_id="tenant-a",
                        credential_id=self.admin_mut_cred.id,
                        tool_name="cam_etsy_spy_action",
                        idempotency_key="fresh-key",
                        request_hash="2" * 64,
                        response_json={"ok": True},
                        created_at=now - timedelta(days=1),
                    ),
                    McpRateLimitWindowModel(
                        id="win-orphan-stale",
                        credential_id=self.readonly_cred.id,
                        window_start=(now - timedelta(hours=5)).replace(second=0, microsecond=0),
                        request_count=4,
                    ),
                ]
            )
            session.commit()

        _reset_prune_throttle()
        with self.factory() as session:
            repo = McpCredentialRepository(session)
            cred = repo.get_credential(
                credential_id=self.admin_mut_cred.id,
                tenant_id="tenant-a",
            )
            assert cred is not None
            allowed, _, _ = repo.consume_rate_limit(cred, now=now)
            self.assertTrue(allowed)
            session.commit()

            self.assertIsNone(session.get(McpIdempotencyRecordModel, "idem-stale"))
            self.assertIsNotNone(session.get(McpIdempotencyRecordModel, "idem-fresh"))
            self.assertIsNone(session.get(McpRateLimitWindowModel, "win-orphan-stale"))

            direct_stats = prune_stale_mcp_records(session, now=now + timedelta(days=10))
            self.assertGreaterEqual(direct_stats["pruned_idempotency_records"], 1)

    def test_multimodal_inline_image_vision_and_mcp_prompts(self) -> None:
        client, p1, p2, p3, p4, p5 = self._client_ctx()
        with p1, p2, p3, p4, p5:
            headers = {"Authorization": f"Bearer {self.admin_mut_token}"}

            # 1. initialize advertises prompts capability +prompts/list & prompts/get work
            init_res = client.post(
                "/api/v1/mcp",
                headers=headers,
                json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            ).json()["result"]
            self.assertIn("prompts", init_res["capabilities"])

            prompts_list = client.post(
                "/api/v1/mcp",
                headers=headers,
                json={"jsonrpc": "2.0", "id": 2, "method": "prompts/list"},
            ).json()["result"]["prompts"]
            prompt_names = {p["name"] for p in prompts_list}
            self.assertEqual(
                prompt_names,
                {"gatorhats-keyword-to-stage2", "etsy-spy-winning-hunt", "visual-design-qa", "review-board-triage", "ai-job-queue-triage"},
            )

            got_prompt = client.post(
                "/api/v1/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "prompts/get",
                    "params": {
                        "name": "gatorhats-keyword-to-stage2",
                        "arguments": {"keyword": "dog mom hat"},
                    },
                },
            ).json()["result"]
            self.assertIn("dog mom hat", got_prompt["messages"][0]["content"]["text"])

            missing_arg = client.post(
                "/api/v1/mcp",
                headers=headers,
                json={"jsonrpc": "2.0", "id": 4, "method": "prompts/get", "params": {"name": "visual-design-qa"}},
            ).json()
            self.assertEqual(missing_arg["error"]["code"], -32602)

            # 2. cam_get_asset default (no inline image) vs include_inline_image=True (<=512px WebP)
            default_call = client.post(
                "/api/v1/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {"name": "cam_get_asset", "arguments": {"asset_id": "asset-1"}},
                },
            ).json()["result"]
            self.assertEqual(len(default_call["content"]), 1)

            vision_asset = client.post(
                "/api/v1/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 6,
                    "method": "tools/call",
                    "params": {
                        "name": "cam_get_asset",
                        "arguments": {"asset_id": "asset-1", "include_inline_image": True},
                    },
                },
            ).json()["result"]
            self.assertFalse(vision_asset["isError"])
            self.assertEqual(len(vision_asset["content"]), 2)
            img_block = vision_asset["content"][1]
            self.assertEqual(img_block["type"], "image")
            self.assertEqual(img_block["mimeType"], "image/webp")
            with Image.open(io.BytesIO(base64.b64decode(img_block["data"]))) as decoded_webp:
                self.assertEqual(decoded_webp.format, "WEBP")
                self.assertLessEqual(max(decoded_webp.size), 512)

            # 3. cam_gatorhats_get_item(item_type='product', include_inline_image=True)
            vision_gator = client.post(
                "/api/v1/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 7,
                    "method": "tools/call",
                    "params": {
                        "name": "cam_gatorhats_get_item",
                        "arguments": {
                            "item_type": "product",
                            "item_id": "prod-1",
                            "include_inline_image": True,
                        },
                    },
                },
            ).json()["result"]
            self.assertFalse(vision_gator["isError"])
            self.assertEqual(len(vision_gator["content"]), 2)
            self.assertEqual(vision_gator["content"][1]["mimeType"], "image/webp")

    def test_etsy_spy_and_explorer_asset_write_actions_end_to_end(self) -> None:
        client, p1, p2, p3, p4, p5 = self._client_ctx()
        with p1, p2, p3, p4, p5:
            admin_headers = {"Authorization": f"Bearer {self.admin_mut_token}"}
            ro_headers = {"Authorization": f"Bearer {self.readonly_token}"}

            # 1. Read-only key is rejected cleanly on both new action tools
            for tool_name, sample_args in (
                ("cam_etsy_spy_action", {"action": "pick_listing", "listing_key": "1888999000"}),
                (
                    "cam_explorer_asset_action",
                    {"action": "set_rating", "asset_id": "asset-1", "rating": 5},
                ),
            ):
                denied = client.post(
                    "/api/v1/mcp",
                    headers=ro_headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 10,
                        "method": "tools/call",
                        "params": {"name": tool_name, "arguments": sample_args},
                    },
                ).json()["result"]
                self.assertTrue(denied["isError"])
                self.assertIn("mutations_disabled", denied["content"][0]["text"])

            # 2. Etsy Spy Actions: dry_run preview, Pick, Win Keywords, Blacklist, Parent Keyword, TM Lookup, Unpick
            preview_pick = json.loads(
                client.post(
                    "/api/v1/mcp",
                    headers=admin_headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 11,
                        "method": "tools/call",
                        "params": {
                            "name": "cam_etsy_spy_action",
                            "arguments": {
                                "action": "pick_listing",
                                "listing_key": "1888999000",
                                "dry_run": True,
                            },
                        },
                    },
                ).json()["result"]["content"][0]["text"]
            )
            self.assertEqual(preview_pick["status"], "preview_confirmation_required")

            picked_res = json.loads(
                client.post(
                    "/api/v1/mcp",
                    headers=admin_headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 12,
                        "method": "tools/call",
                        "params": {
                            "name": "cam_etsy_spy_action",
                            "arguments": {
                                "action": "pick_listing",
                                "listing_key": "1888999000",
                                "idempotency_key": "pick-1888999000",
                            },
                        },
                    },
                ).json()["result"]["content"][0]["text"]
            )
            self.assertEqual(picked_res["status"], "committed")
            self.assertTrue(picked_res["result"]["picked"])

            replay_pick = json.loads(
                client.post(
                    "/api/v1/mcp",
                    headers=admin_headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 13,
                        "method": "tools/call",
                        "params": {
                            "name": "cam_etsy_spy_action",
                            "arguments": {
                                "action": "pick_listing",
                                "listing_key": "1888999000",
                                "idempotency_key": "pick-1888999000",
                            },
                        },
                    },
                ).json()["result"]["content"][0]["text"]
            )
            self.assertTrue(replay_pick["idempotent_replay"])

            win_res = json.loads(
                client.post(
                    "/api/v1/mcp",
                    headers=admin_headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 14,
                        "method": "tools/call",
                        "params": {
                            "name": "cam_etsy_spy_action",
                            "arguments": {
                                "action": "add_win_keywords",
                                "keywords": ["Dog Mom Hat", "Vintage Cap"],
                            },
                        },
                    },
                ).json()["result"]["content"][0]["text"]
            )
            self.assertEqual(win_res["result"]["count"], 2)

            bl_res = json.loads(
                client.post(
                    "/api/v1/mcp",
                    headers=admin_headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 15,
                        "method": "tools/call",
                        "params": {
                            "name": "cam_etsy_spy_action",
                            "arguments": {"action": "add_blacklist", "phrases": ["disney", "nike"]},
                        },
                    },
                ).json()["result"]["content"][0]["text"]
            )
            self.assertIn("disney", bl_res["result"]["phrases"])

            parent_res = json.loads(
                client.post(
                    "/api/v1/mcp",
                    headers=admin_headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 16,
                        "method": "tools/call",
                        "params": {
                            "name": "cam_etsy_spy_action",
                            "arguments": {
                                "action": "upsert_parent_keyword",
                                "keyword": "dog mom hat",
                                "priority": 85,
                            },
                        },
                    },
                ).json()["result"]["content"][0]["text"]
            )
            self.assertEqual(parent_res["result"]["items"][0]["priority"], 85)

            tm_res = json.loads(
                client.post(
                    "/api/v1/mcp",
                    headers=admin_headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 17,
                        "method": "tools/call",
                        "params": {
                            "name": "cam_etsy_spy_action",
                            "arguments": {
                                "action": "lookup_trademark",
                                "queries": ["dog mom"],
                                "mode": "partialMatch",
                            },
                        },
                    },
                ).json()["result"]["content"][0]["text"]
            )
            self.assertEqual(tm_res["result"]["total"], 1)

            # 3. Asset Explorer Actions: assign_tags, set_rating, update_folder_note + cam_get_asset readback
            tag_res = json.loads(
                client.post(
                    "/api/v1/mcp",
                    headers=admin_headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 18,
                        "method": "tools/call",
                        "params": {
                            "name": "cam_explorer_asset_action",
                            "arguments": {
                                "action": "assign_tags",
                                "asset_id": "asset-1",
                                "tag_ids": ["tag-hero", "tag-hat"],
                            },
                        },
                    },
                ).json()["result"]["content"][0]["text"]
            )
            self.assertEqual(tag_res["status"], "committed")

            rate_res = json.loads(
                client.post(
                    "/api/v1/mcp",
                    headers=admin_headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 19,
                        "method": "tools/call",
                        "params": {
                            "name": "cam_explorer_asset_action",
                            "arguments": {
                                "action": "set_rating",
                                "asset_id": "asset-1",
                                "rating": 5,
                            },
                        },
                    },
                ).json()["result"]["content"][0]["text"]
            )
            self.assertEqual(rate_res["result"]["rating"], 5)

            note_res = json.loads(
                client.post(
                    "/api/v1/mcp",
                    headers=admin_headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 20,
                        "method": "tools/call",
                        "params": {
                            "name": "cam_explorer_asset_action",
                            "arguments": {
                                "action": "update_folder_note",
                                "external_source_id": "src-1",
                                "folder_id": "folder-allowed",
                                "content_markdown": "## Winning Hat SKU\nApproved for Q1.",
                            },
                        },
                    },
                ).json()["result"]["content"][0]["text"]
            )
            self.assertEqual(note_res["result"]["product_folder_kind"], "etsy")
            self.assertIn("Approved for Q1", note_res["result"]["folder_note"]["content_markdown"])

            asset_readback = json.loads(
                client.post(
                    "/api/v1/mcp",
                    headers=admin_headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 21,
                        "method": "tools/call",
                        "params": {"name": "cam_get_asset", "arguments": {"asset_id": "asset-1"}},
                    },
                ).json()["result"]["content"][0]["text"]
            )
            self.assertEqual(asset_readback["rating"], 5)
            self.assertEqual(asset_readback["tag_ids"], ["tag-hat", "tag-hero"])

            with self.factory() as session:
                self.assertIsNotNone(session.get(EtsySpyPicked, ("tenant-a", "1888999000")))
                self.assertIsNotNone(session.get(EtsySpyBlacklist, ("tenant-a", "disney")))
                self.assertIsNotNone(session.get(EtsySpyWinKeyword, ("tenant-a", "dog mom hat")))
                audit_actions = set(
                    session.scalars(
                        select(AuthAuditEventModel.action).where(
                            AuthAuditEventModel.tenant_id == "tenant-a"
                        )
                    )
                )
                self.assertIn("mcp_etsy_spy_mutation", audit_actions)
                self.assertIn("mcp_explorer_mutation", audit_actions)


if __name__ == "__main__":
    unittest.main()
