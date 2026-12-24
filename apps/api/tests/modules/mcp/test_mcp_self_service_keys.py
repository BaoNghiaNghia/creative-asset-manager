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
            session.add_all([tenant_a, tenant_b, viewer_a, viewer_a2, admin_a, admin_b])
            session.flush()

            m_viewer_a = TenantMembershipModel(
                id="mem-viewer-a", tenant_id="tenant-a", user_id="viewer-a", status="active"
            )
            m_viewer_a2 = TenantMembershipModel(
                id="mem-viewer-a2", tenant_id="tenant-a", user_id="viewer-a2", status="active"
            )
            m_admin_a = TenantMembershipModel(
                id="mem-admin-a", tenant_id="tenant-a", user_id="admin-a", status="active"
            )
            m_admin_b = TenantMembershipModel(
                id="mem-admin-b", tenant_id="tenant-b", user_id="admin-b", status="active"
            )
            session.add_all([m_viewer_a, m_viewer_a2, m_admin_a, m_admin_b])
            session.flush()

            seed_tenant_rbac(session, "tenant-a")
            seed_tenant_rbac(session, "tenant-b")
            def _rid(tid: str, key: str) -> str:
                role = session.scalar(select(RoleModel).where(RoleModel.tenant_id == tid, RoleModel.role_key == key))
                assert role is not None
                return role.id
            auth_service = TenantAuthorizationService(session)
            auth_service.assign_role(tenant_id="tenant-a", membership_id="mem-viewer-a", role_id=_rid("tenant-a", "viewer"))
            auth_service.assign_role(tenant_id="tenant-a", membership_id="mem-viewer-a2", role_id=_rid("tenant-a", "viewer"))
            auth_service.assign_role(tenant_id="tenant-a", membership_id="mem-admin-a", role_id=_rid("tenant-a", "tenant_admin"))
            auth_service.assign_role(tenant_id="tenant-b", membership_id="mem-admin-b", role_id=_rid("tenant-b", "tenant_admin"))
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
            self.assertEqual(body["default_permissions"], ["assets.read", "search.read"])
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
        from unittest.mock import patch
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
