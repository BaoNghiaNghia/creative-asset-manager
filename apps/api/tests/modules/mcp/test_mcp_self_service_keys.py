from __future__ import annotations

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
from app.modules.authorization.principal import (
    CurrentPrincipal,
    authorization_error,
    require_authenticated_principal,
)
from app.modules.authorization.model import RoleModel
from app.modules.authorization.seed import seed_tenant_rbac
from app.modules.authorization.service import TenantAuthorizationService
from app.modules.mcp.router import router as mcp_router


class McpSelfServiceKeysTest(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_engine(
            "sqlite+pysqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.factory = sessionmaker(self.engine, class_=Session, expire_on_commit=False)

        with self.factory() as session:
            tenant_a = TenantModel(id="tenant-a", name="Tenant A", slug="tenant-a", status="active")
            tenant_b = TenantModel(id="tenant-b", name="Tenant B", slug="tenant-b", status="active")
            viewer_a = UserModel(
                id="viewer-a",
                primary_email="viewer-a@example.test",
                display_name="Viewer A",
                status="active",
            )
            viewer_a2 = UserModel(
                id="viewer-a2",
                primary_email="viewer-a2@example.test",
                display_name="Viewer A2",
                status="active",
            )
            etsy_only_a = UserModel(
                id="etsy-only-a",
                primary_email="etsy-only@example.test",
                display_name="Etsy Spy Only",
                status="active",
            )
            tiktok_only_a = UserModel(
                id="tiktok-only-a",
                primary_email="tiktok-only@example.test",
                display_name="TikTokShop Only",
                status="active",
            )
            admin_a = UserModel(
                id="admin-a",
                primary_email="admin-a@example.test",
                display_name="Admin A",
                status="active",
            )
            admin_b = UserModel(
                id="admin-b",
                primary_email="admin-b@example.test",
                display_name="Admin B",
                status="active",
            )
            session.add_all(
                [tenant_a, tenant_b, viewer_a, viewer_a2, etsy_only_a, tiktok_only_a, admin_a, admin_b]
            )
            session.flush()

            m_viewer_a = TenantMembershipModel(
                id="mem-viewer-a", tenant_id="tenant-a", user_id="viewer-a", status="active"
            )
            m_viewer_a2 = TenantMembershipModel(
                id="mem-viewer-a2", tenant_id="tenant-a", user_id="viewer-a2", status="active"
            )
            m_etsy_only_a = TenantMembershipModel(
                id="mem-etsy-only-a",
                tenant_id="tenant-a",
                user_id="etsy-only-a",
                status="active",
                navigation_modules_json=["etsy-spy"],
            )
            m_tiktok_only_a = TenantMembershipModel(
                id="mem-tiktok-only-a",
                tenant_id="tenant-a",
                user_id="tiktok-only-a",
                status="active",
                navigation_modules_json=["tiktokshop"],
            )
            m_admin_a = TenantMembershipModel(
                id="mem-admin-a", tenant_id="tenant-a", user_id="admin-a", status="active"
            )
            m_admin_b = TenantMembershipModel(
                id="mem-admin-b", tenant_id="tenant-b", user_id="admin-b", status="active"
            )
            session.add_all(
                [m_viewer_a, m_viewer_a2, m_etsy_only_a, m_tiktok_only_a, m_admin_a, m_admin_b]
            )
            session.flush()

            seed_tenant_rbac(session, "tenant-a")
            seed_tenant_rbac(session, "tenant-b")

            def _rid(tid: str, key: str) -> str:
                role = session.scalar(
                    select(RoleModel).where(RoleModel.tenant_id == tid, RoleModel.role_key == key)
                )
                assert role is not None
                return role.id

            auth_service = TenantAuthorizationService(session)
            auth_service.assign_role(
                tenant_id="tenant-a", membership_id="mem-viewer-a", role_id=_rid("tenant-a", "viewer")
            )
            auth_service.assign_role(
                tenant_id="tenant-a", membership_id="mem-viewer-a2", role_id=_rid("tenant-a", "viewer")
            )
            auth_service.assign_role(
                tenant_id="tenant-a", membership_id="mem-etsy-only-a", role_id=_rid("tenant-a", "viewer")
            )
            auth_service.assign_role(
                tenant_id="tenant-a", membership_id="mem-tiktok-only-a", role_id=_rid("tenant-a", "viewer")
            )
            auth_service.assign_role(
                tenant_id="tenant-a", membership_id="mem-admin-a", role_id=_rid("tenant-a", "tenant_admin")
            )
            auth_service.assign_role(
                tenant_id="tenant-b", membership_id="mem-admin-b", role_id=_rid("tenant-b", "tenant_admin")
            )
            session.commit()

        self.current_principal: CurrentPrincipal | None = None
        self.settings = Settings(
            CAM_MCP_ENABLED=True,
            PUBLIC_APP_URL="https://creative-assets.ddns.net",
            DATABASE_POOL_SIZE=8,
            DATABASE_MAX_OVERFLOW=4,
        )

        self.app = FastAPI()
        self.app.include_router(mcp_router)

        def override_principal() -> CurrentPrincipal:
            if self.current_principal is None:
                raise authorization_error(401, "authentication_required", "Authentication is required")
            return self.current_principal

        self.app.dependency_overrides[require_authenticated_principal] = override_principal

    def tearDown(self) -> None:
        self.engine.dispose()

    def _principal_for(
        self,
        *,
        tenant_id: str,
        user_id: str,
        membership_id: str,
        authorization_source: str = "tenant_rbac",
        session_id: str = "sess-interactive",
    ) -> CurrentPrincipal:
        with self.factory() as session:
            eff = TenantAuthorizationService(session).get_effective_permissions(
                tenant_id=tenant_id,
                user_id=user_id,
            )
        return CurrentPrincipal(
            user_id=user_id,
            active_tenant_id=tenant_id,
            membership_id=membership_id,
            external_identity=None,
            effective_roles=eff.roles,
            effective_permissions=eff.permissions,
            platform_admin=False,
            session_id=session_id,
            authorization_source=authorization_source,
            navigation_modules=eff.navigation_modules,
        )

    def _patched_client(self):
        return (
            patch("app.modules.mcp.router.get_settings", return_value=self.settings),
            patch("app.modules.mcp.auth.get_settings", return_value=self.settings),
            patch("app.modules.mcp.auth.SessionLocal", self.factory),
            patch("app.modules.mcp.management.get_settings", return_value=self.settings, create=True),
            patch("app.modules.mcp.management.SessionLocal", self.factory, create=True),
        )

    def test_user_can_create_list_connect_and_revoke_own_mcp_key(self) -> None:
        p1, p2, p3, p4, p5 = self._patched_client()
        with p1, p2, p3, p4, p5:
            client = TestClient(self.app)
            self.current_principal = self._principal_for(
                tenant_id="tenant-a", user_id="viewer-a", membership_id="mem-viewer-a"
            )

            info = client.get("/api/v1/mcp/keys")
            self.assertEqual(info.status_code, 200)
            body = info.json()
            self.assertTrue(body["enabled"])
            self.assertEqual(body["endpoint_url"], "https://creative-assets.ddns.net/api/v1/mcp")
            self.assertEqual(body["max_concurrent"], 4)
            self.assertEqual(
                body["default_permissions"],
                [
                    "assets.read",
                    "search.read",
                    "realistic_review_ugc.read",
                    "etsy_spy.read",
                    "public_review.read",
                ],
            )
            self.assertEqual(
                body["mutation_permissions"],
                [
                    "realistic_review_ugc.run",
                    "realistic_review_ugc.configure",
                    "etsy_spy.manage",
                    "public_review.resolve",
                ],
            )
            self.assertEqual(len(body["tools"]), 20)
            self.assertEqual(body["credentials"], [])

            created = client.post(
                "/api/v1/mcp/keys",
                json={"name": "Claude Desktop", "expires_in_days": 30, "rate_limit_per_minute": 60},
            )
            self.assertEqual(created.status_code, 201)
            self.assertEqual(created.headers.get("cache-control"), "no-store")
            created_json = created.json()
            raw_key = created_json["api_key"]
            cred_id = created_json["credential"]["credential_id"]
            self.assertTrue(raw_key.startswith("cam_mcp_"))
            self.assertFalse(created_json["credential"]["allow_mutations"])
            self.assertEqual(
                created_json["credential"]["allowed_permissions"],
                [
                    "assets.read",
                    "etsy_spy.read",
                    "public_review.read",
                    "realistic_review_ugc.read",
                    "search.read",
                ],
            )

            # Connect over MCP JSON-RPC using the newly minted Bearer key
            rpc = client.post(
                "/api/v1/mcp",
                headers={"Authorization": f"Bearer {raw_key}"},
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"protocolVersion": "2025-06-18"},
                },
            )
            self.assertEqual(rpc.status_code, 200)
            self.assertEqual(rpc.json()["result"]["protocolVersion"], "2025-06-18")

            # Subsequent list never leaks plaintext key or secret_hash
            listed = client.get("/api/v1/mcp/keys")
            self.assertEqual(listed.status_code, 200)
            listed_raw = listed.text
            self.assertNotIn(raw_key, listed_raw)
            self.assertNotIn("secret_hash", listed_raw)
            self.assertEqual(len(listed.json()["credentials"]), 1)
            self.assertEqual(listed.json()["credentials"][0]["status"], "active")

            # Revoke key and verify immediate denial on /api/v1/mcp
            revoked = client.post(
                f"/api/v1/mcp/keys/{cred_id}/revoke",
                json={"reason": "Finished testing laptop"},
            )
            self.assertEqual(revoked.status_code, 200)
            self.assertEqual(revoked.json()["credential"]["status"], "revoked")

            rpc_after = client.post(
                "/api/v1/mcp",
                headers={"Authorization": f"Bearer {raw_key}"},
                json={"jsonrpc": "2.0", "id": 2, "method": "ping"},
            )
            self.assertEqual(rpc_after.status_code, 401)

            with self.factory() as session:
                actions = list(
                    session.scalars(
                        select(AuthAuditEventModel.action).where(
                            AuthAuditEventModel.tenant_id == "tenant-a"
                        )
                    )
                )
            self.assertIn("mcp_credential_created", actions)
            self.assertIn("mcp_credential_revoked", actions)

    def test_navigation_module_scoping_etsy_spy_only_and_tiktokshop_isolation(self) -> None:
        p1, p2, p3, p4, p5 = self._patched_client()
        with p1, p2, p3, p4, p5:
            client = TestClient(self.app)

            # 1. Tenant admin gets GatorHats, Etsy Spy, Typography, and AI ops/budget grantable scopes
            self.current_principal = self._principal_for(
                tenant_id="tenant-a", user_id="admin-a", membership_id="mem-admin-a"
            )
            admin_info = client.get("/api/v1/mcp/keys").json()
            self.assertEqual(
                admin_info["default_permissions"],
                [
                    "assets.read",
                    "search.read",
                    "realistic_review_ugc.read",
                    "etsy_spy.read",
                    "typography_reference.read",
                    "public_review.read",
                ],
            )
            admin_grantable = {item["key"] for item in admin_info["grantable_permissions"]}
            self.assertEqual(
                admin_grantable,
                {
                    "assets.read",
                    "assets.manage",
                    "search.read",
                    "realistic_review_ugc.read",
                    "realistic_review_ugc.run",
                    "realistic_review_ugc.configure",
                    "assets.generate",
                    "etsy_spy.read",
                    "etsy_spy.manage",
                    "typography_reference.read",
                    "typography_generate.run",
                    "typography_reference.upload",
                    "typography_reference.manage",
                    "public_review.read",
                    "public_review.resolve",
                    "public_review.manage",
                    "ai_operations.read",
                    "ai_budget.read",
                    "ai_jobs.retry",
                    "ai_jobs.cancel",
                },
            )
            admin_action_key = client.post(
                "/api/v1/mcp/keys",
                json={"name": "GatorHats Full Operator", "allow_mutations": True},
            )
            self.assertEqual(admin_action_key.status_code, 201)
            self.assertTrue(admin_action_key.json()["credential"]["allow_mutations"])
            self.assertIn(
                "realistic_review_ugc.run",
                admin_action_key.json()["credential"]["allowed_permissions"],
            )

            # 2. Member assigned ONLY navigation_modules=["etsy-spy"] lacks assets.read/search.read
            #    but CAN mint an Etsy-Spy-scoped MCP key!
            self.current_principal = self._principal_for(
                tenant_id="tenant-a", user_id="etsy-only-a", membership_id="mem-etsy-only-a"
            )
            etsy_info = client.get("/api/v1/mcp/keys")
            self.assertEqual(etsy_info.status_code, 200)
            self.assertEqual(etsy_info.json()["default_permissions"], ["etsy_spy.read"])
            self.assertEqual(
                [p["key"] for p in etsy_info.json()["grantable_permissions"]],
                ["etsy_spy.read", "etsy_spy.manage"],
            )
            etsy_minted = client.post("/api/v1/mcp/keys", json={"name": "Etsy Spy Reader"})
            self.assertEqual(etsy_minted.status_code, 201)
            self.assertEqual(
                etsy_minted.json()["credential"]["allowed_permissions"],
                ["etsy_spy.read"],
            )
            etsy_escalate = client.post(
                "/api/v1/mcp/keys",
                json={"name": "NoGator", "allowed_permissions": ["realistic_review_ugc.read"]},
            )
            self.assertEqual(etsy_escalate.status_code, 403)

            # 3. Member assigned ONLY navigation_modules=["tiktokshop"] holds raw realistic_review_ugc.read
            #    for TikTokShop, yet MUST NOT be allowed to grant GatorHats MCP scope!
            self.current_principal = self._principal_for(
                tenant_id="tenant-a", user_id="tiktok-only-a", membership_id="mem-tiktok-only-a"
            )
            tt_info = client.get("/api/v1/mcp/keys")
            self.assertEqual(tt_info.status_code, 200)
            tt_grantable = {p["key"] for p in tt_info.json()["grantable_permissions"]}
            self.assertNotIn("realistic_review_ugc.read", tt_grantable)
            self.assertNotIn("realistic_review_ugc.run", tt_grantable)
            self.assertNotIn("realistic_review_ugc.configure", tt_grantable)
            self.assertNotIn("assets.generate", tt_grantable)
            self.assertNotIn("typography_reference.read", tt_grantable)
            self.assertNotIn("etsy_spy.read", tt_grantable)

            tt_denied_default = client.post("/api/v1/mcp/keys", json={"name": "TikTok Default"})
            self.assertEqual(tt_denied_default.status_code, 403)
            tt_denied_mut = client.post(
                "/api/v1/mcp/keys",
                json={"name": "TikTok Gator Mutate", "allow_mutations": True},
            )
            self.assertEqual(tt_denied_mut.status_code, 403)
            tt_denied_explicit = client.post(
                "/api/v1/mcp/keys",
                json={"name": "TikTok Gator Attempt", "allowed_permissions": ["realistic_review_ugc.run"]},
            )
            self.assertEqual(tt_denied_explicit.status_code, 403)

    def test_negative_authorization_escalation_and_bola_isolation(self) -> None:
        p1, p2, p3, p4, p5 = self._patched_client()
        with p1, p2, p3, p4, p5:
            client = TestClient(self.app)

            # 1. Unauthenticated denied
            self.current_principal = None
            self.assertEqual(client.get("/api/v1/mcp/keys").status_code, 401)
            self.assertEqual(client.post("/api/v1/mcp/keys", json={"name": "x"}).status_code, 401)

            # 2. MCP token principal cannot self-mint or list keys
            self.current_principal = self._principal_for(
                tenant_id="tenant-a",
                user_id="viewer-a",
                membership_id="mem-viewer-a",
                authorization_source="mcp_api_credential",
                session_id="mcp:cred-1",
            )
            denied_mcp = client.post("/api/v1/mcp/keys", json={"name": "SelfMint"})
            self.assertEqual(denied_mcp.status_code, 403)
            self.assertEqual(denied_mcp.json()["detail"]["code"], "interactive_session_required")

            # 3. Privilege escalation beyond user's effective permissions denied
            self.current_principal = self._principal_for(
                tenant_id="tenant-a", user_id="viewer-a", membership_id="mem-viewer-a"
            )
            escalate = client.post(
                "/api/v1/mcp/keys",
                json={"name": "Escalate", "allowed_permissions": ["assets.read", "ai_operations.read"]},
            )
            self.assertEqual(escalate.status_code, 403)
            self.assertEqual(escalate.json()["detail"]["code"], "permission_required")

            # 4. Standard user cannot exceed 120 req/min ceiling
            over_rate = client.post(
                "/api/v1/mcp/keys",
                json={"name": "HighRate", "rate_limit_per_minute": 300},
            )
            self.assertEqual(over_rate.status_code, 422)

            # Mint legitimate key as viewer-a
            minted_a = client.post("/api/v1/mcp/keys", json={"name": "ViewerA Key"})
            self.assertEqual(minted_a.status_code, 201)
            cred_a_id = minted_a.json()["credential"]["credential_id"]

            # 5. Intra-tenant BOLA: viewer-a2 cannot see or revoke viewer-a's key, nor list scope=tenant
            self.current_principal = self._principal_for(
                tenant_id="tenant-a", user_id="viewer-a2", membership_id="mem-viewer-a2"
            )
            self.assertEqual(client.get("/api/v1/mcp/keys").json()["credentials"], [])
            self.assertEqual(client.get("/api/v1/mcp/keys?scope=tenant").status_code, 403)
            self.assertEqual(
                client.post(f"/api/v1/mcp/keys/{cred_a_id}/revoke", json={"reason": "bola"}).status_code,
                403,
            )

            # 6. Cross-tenant isolation: admin-b in tenant-b cannot see or revoke tenant-a's key
            self.current_principal = self._principal_for(
                tenant_id="tenant-b", user_id="admin-b", membership_id="mem-admin-b"
            )
            self.assertEqual(client.get("/api/v1/mcp/keys?scope=tenant").json()["credentials"], [])
            self.assertEqual(
                client.post(f"/api/v1/mcp/keys/{cred_a_id}/revoke", json={"reason": "cross"}).status_code,
                404,
            )

            # 7. Tenant A admin CAN inspect scope=tenant and revoke compromised key in Tenant A
            self.current_principal = self._principal_for(
                tenant_id="tenant-a", user_id="admin-a", membership_id="mem-admin-a"
            )
            tenant_list = client.get("/api/v1/mcp/keys?scope=tenant")
            self.assertEqual(tenant_list.status_code, 200)
            self.assertEqual(len(tenant_list.json()["credentials"]), 1)
            self.assertEqual(tenant_list.json()["credentials"][0]["user_email"], "viewer-a@example.test")

            admin_revoke = client.post(
                f"/api/v1/mcp/keys/{cred_a_id}/revoke",
                json={"reason": "Admin rotation"},
            )
            self.assertEqual(admin_revoke.status_code, 200)
            self.assertEqual(admin_revoke.json()["credential"]["status"], "revoked")

    def test_disabled_flag_quota_cap_and_non_mcp_permission_rejection(self) -> None:
        p1, p2, p3, p4, p5 = self._patched_client()
        with p1, p2, p3, p4, p5:
            client = TestClient(self.app)
            self.current_principal = self._principal_for(
                tenant_id="tenant-a", user_id="admin-a", membership_id="mem-admin-a"
            )
            bad_perm = client.post(
                "/api/v1/mcp/keys",
                json={"name": "WritePerm", "allowed_permissions": ["assets.delete"]},
            )
            self.assertEqual(bad_perm.status_code, 422)
            self.assertEqual(bad_perm.json()["detail"]["code"], "invalid_mcp_permission")

            with patch("app.modules.mcp.management.MAX_ACTIVE_KEYS_PER_USER", 2):
                self.assertEqual(client.post("/api/v1/mcp/keys", json={"name": "K1"}).status_code, 201)
                self.assertEqual(client.post("/api/v1/mcp/keys", json={"name": "K2"}).status_code, 201)
                capped = client.post("/api/v1/mcp/keys", json={"name": "K3"})
                self.assertEqual(capped.status_code, 409)
                self.assertEqual(capped.json()["detail"]["code"], "mcp_active_key_limit_reached")

        disabled_settings = Settings(CAM_MCP_ENABLED=False, PUBLIC_APP_URL="https://creative-assets.ddns.net")
        with (
            patch("app.modules.mcp.router.get_settings", return_value=disabled_settings),
            patch("app.modules.mcp.management.get_settings", return_value=disabled_settings),
            patch("app.modules.mcp.management.SessionLocal", self.factory),
        ):
            client = TestClient(self.app)
            self.current_principal = self._principal_for(
                tenant_id="tenant-a", user_id="viewer-a", membership_id="mem-viewer-a"
            )
            status_resp = client.get("/api/v1/mcp/keys")
            self.assertEqual(status_resp.status_code, 200)
            self.assertFalse(status_resp.json()["enabled"])
            denied_create = client.post("/api/v1/mcp/keys", json={"name": "BlockedWhenOff"})
            self.assertEqual(denied_create.status_code, 503)
            self.assertEqual(denied_create.json()["detail"]["code"], "mcp_disabled")


if __name__ == "__main__":
    unittest.main()
