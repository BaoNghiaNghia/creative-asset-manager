from __future__ import annotations

from datetime import datetime, timedelta, timezone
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
from app.modules.auth_persistence.model import TenantMembershipModel, TenantModel, UserModel
from app.modules.authorization.model import PlatformAdminAssignmentModel, RoleModel
from app.modules.authorization.seed import seed_tenant_rbac
from app.modules.authorization.service import TenantAuthorizationService
from app.modules.mcp.auth import authenticate_mcp_token
from app.modules.mcp.mutation_gate import McpMutationGateError, execute_mutation_gate
from app.modules.mcp.repository import McpCredentialRepository
from app.modules.mcp.router import router as mcp_router


class McpAuthAndProtocolTest(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_engine(
            "sqlite+pysqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.factory = sessionmaker(self.engine, class_=Session, expire_on_commit=False)

        with self.factory() as session:
            tenant = TenantModel(id="tenant-a", name="Tenant A", slug="tenant-a", status="active")
            user = UserModel(id="user-1", primary_email="viewer@example.com", status="active")
            admin_user = UserModel(id="user-admin", primary_email="admin@example.com", status="active")
            session.add_all([tenant, user, admin_user])
            session.flush()
            mem1 = TenantMembershipModel(id="mem-1", tenant_id="tenant-a", user_id="user-1", status="active")
            mem_admin = TenantMembershipModel(
                id="mem-admin", tenant_id="tenant-a", user_id="user-admin", status="active"
            )
            session.add_all([mem1, mem_admin, PlatformAdminAssignmentModel(user_id="user-1", status="active")])
            session.flush()
            seed_tenant_rbac(session, "tenant-a")
            viewer_role = session.scalar(
                select(RoleModel).where(RoleModel.tenant_id == "tenant-a", RoleModel.role_key == "viewer")
            )
            operator_role = session.scalar(
                select(RoleModel).where(RoleModel.tenant_id == "tenant-a", RoleModel.role_key == "operator")
            )
            assert viewer_role is not None and operator_role is not None
            authz = TenantAuthorizationService(session)
            authz.assign_role(tenant_id="tenant-a", membership_id="mem-1", role_id=viewer_role.id)
            authz.assign_role(tenant_id="tenant-a", membership_id="mem-admin", role_id=operator_role.id)

            repo = McpCredentialRepository(session)
            self.cred, self.raw_token = repo.create_credential(
                tenant_id="tenant-a",
                user_id="user-1",
                membership_id="mem-1",
                name="Viewer Read Key",
                allowed_permissions=["assets.read", "search.read", "tenant_roles.manage"],
                allow_mutations=False,
                rate_limit_per_minute=3,
            )
            self.narrow_cred, self.narrow_token = repo.create_credential(
                tenant_id="tenant-a",
                user_id="user-1",
                membership_id="mem-1",
                name="Assets Only Key",
                allowed_permissions=["assets.read"],
                allow_mutations=False,
                rate_limit_per_minute=10,
            )
            self.expired_cred, self.expired_token = repo.create_credential(
                tenant_id="tenant-a",
                user_id="user-1",
                membership_id="mem-1",
                name="Expired Key",
                allowed_permissions=["assets.read"],
                expires_at=datetime.now(timezone.utc) - timedelta(minutes=5),
            )
            self.revoked_cred, self.revoked_token = repo.create_credential(
                tenant_id="tenant-a",
                user_id="user-1",
                membership_id="mem-1",
                name="Revoked Key",
                allowed_permissions=["assets.read"],
            )
            repo.revoke_credential(tenant_id="tenant-a", credential_id=self.revoked_cred.id)
            self.mut_cred, self.mut_token = repo.create_credential(
                tenant_id="tenant-a",
                user_id="user-admin",
                membership_id="mem-admin",
                name="Phase 2 Gate Key",
                allowed_permissions=["assets.read", "assets.upload"],
                allow_mutations=True,
                rate_limit_per_minute=20,
            )
            session.commit()

    def tearDown(self) -> None:
        self.engine.dispose()

    def _build_client(self, *, enabled: bool = True) -> TestClient:
        settings = Settings(CAM_MCP_ENABLED=enabled)
        api = FastAPI()
        api.state.settings = settings
        api.include_router(mcp_router)
        return TestClient(api)

    def test_fail_closed_when_cam_mcp_disabled(self) -> None:
        disabled = Settings(CAM_MCP_ENABLED=False)
        with patch("app.modules.mcp.router.get_settings", return_value=disabled), patch(
            "app.modules.mcp.auth.get_settings", return_value=disabled
        ), patch("app.modules.mcp.auth.SessionLocal", self.factory):
            client = self._build_client(enabled=False)
            headers = {"Authorization": f"Bearer {self.raw_token}"}
            self.assertEqual(client.post("/api/v1/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers=headers).status_code, 404)
            self.assertEqual(client.get("/api/v1/mcp", headers=headers).status_code, 404)
            self.assertEqual(client.delete("/api/v1/mcp", headers=headers).status_code, 404)

    def test_stateless_http_method_and_payload_guards(self) -> None:
        enabled_settings = Settings(CAM_MCP_ENABLED=True)
        with patch("app.modules.mcp.router.get_settings", return_value=enabled_settings), patch(
            "app.modules.mcp.auth.get_settings", return_value=enabled_settings
        ), patch("app.modules.mcp.auth.SessionLocal", self.factory):
            client = self._build_client(enabled=True)
            headers = {"Authorization": f"Bearer {self.narrow_token}"}
            self.assertEqual(client.get("/api/v1/mcp", headers=headers).status_code, 405)
            self.assertEqual(client.delete("/api/v1/mcp", headers=headers).status_code, 405)

            bad_ct = client.post(
                "/api/v1/mcp",
                content=b'{"jsonrpc":"2.0","id":1,"method":"ping"}',
                headers={**headers, "Content-Type": "text/plain"},
            )
            self.assertEqual(bad_ct.status_code, 415)

            huge = b'{"jsonrpc":"2.0","id":1,"method":"ping","pad":"' + (b"a" * (262_144 + 32)) + b'"}'
            too_big = client.post(
                "/api/v1/mcp",
                content=huge,
                headers={**headers, "Content-Type": "application/json"},
            )
            self.assertEqual(too_big.status_code, 413)

    def test_auth_token_lifecycle_user_status_and_no_secret_reflection(self) -> None:
        enabled_settings = Settings(CAM_MCP_ENABLED=True)
        with patch("app.modules.mcp.router.get_settings", return_value=enabled_settings), patch(
            "app.modules.mcp.auth.get_settings", return_value=enabled_settings
        ), patch("app.modules.mcp.auth.SessionLocal", self.factory):
            client = self._build_client(enabled=True)
            body = {"jsonrpc": "2.0", "id": 1, "method": "ping"}

            self.assertEqual(client.post("/api/v1/mcp", json=body).status_code, 401)
            bogus = "cam_mcp_bogus123_supersecretvalue9999999999999999"
            bad_resp = client.post("/api/v1/mcp", json=body, headers={"Authorization": f"Bearer {bogus}"})
            self.assertEqual(bad_resp.status_code, 401)
            self.assertNotIn(bogus, bad_resp.text)
            self.assertNotIn("supersecretvalue", bad_resp.text)

            exp_resp = client.post("/api/v1/mcp", json=body, headers={"Authorization": f"Bearer {self.expired_token}"})
            self.assertEqual(exp_resp.status_code, 401)
            self.assertNotIn(self.expired_token, exp_resp.text)

            rev_resp = client.post("/api/v1/mcp", json=body, headers={"Authorization": f"Bearer {self.revoked_token}"})
            self.assertEqual(rev_resp.status_code, 401)
            self.assertNotIn(self.revoked_token, rev_resp.text)

            with self.factory() as session:
                user = session.get(UserModel, "user-1")
                assert user is not None
                user.status = "disabled"
                session.commit()
            disabled_resp = client.post("/api/v1/mcp", json=body, headers={"Authorization": f"Bearer {self.narrow_token}"})
            self.assertEqual(disabled_resp.status_code, 403)

            with self.factory() as session:
                user = session.get(UserModel, "user-1")
                mem = session.get(TenantMembershipModel, "mem-1")
                assert user is not None and mem is not None
                user.status = "active"
                mem.status = "suspended"
                session.commit()
            suspended_resp = client.post("/api/v1/mcp", json=body, headers={"Authorization": f"Bearer {self.narrow_token}"})
            self.assertEqual(suspended_resp.status_code, 403)

    def test_least_privilege_intersection_rate_limit_and_jsonrpc_lifecycle(self) -> None:
        enabled_settings = Settings(CAM_MCP_ENABLED=True)
        with patch("app.modules.mcp.router.get_settings", return_value=enabled_settings), patch(
            "app.modules.mcp.auth.get_settings", return_value=enabled_settings
        ), patch("app.modules.mcp.auth.SessionLocal", self.factory), patch(
            "app.modules.mcp.tools.SessionLocal", self.factory
        ):
            with self.factory() as session:
                ctx = authenticate_mcp_token(session, self.raw_token, consume_quota=False)
                self.assertFalse(ctx.principal.platform_admin)
                self.assertEqual(ctx.principal.effective_permissions, frozenset({"assets.read", "search.read"}))
                self.assertNotIn("tenant_roles.manage", ctx.principal.effective_permissions)

            client = self._build_client(enabled=True)
            headers = {"Authorization": f"Bearer {self.raw_token}"}

            init_resp = client.post(
                "/api/v1/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": "init-1",
                    "method": "initialize",
                    "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "test", "version": "1.0"}},
                },
                headers=headers,
            )
            self.assertEqual(init_resp.status_code, 200)
            init_data = init_resp.json()["result"]
            self.assertEqual(init_data["protocolVersion"], "2025-03-26")
            self.assertIn("tools", init_data["capabilities"])

            notif_resp = client.post(
                "/api/v1/mcp",
                json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                headers=headers,
            )
            self.assertEqual(notif_resp.status_code, 202)

            list_resp = client.post(
                "/api/v1/mcp",
                json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                headers=headers,
            )
            self.assertEqual(list_resp.status_code, 200)
            tools = list_resp.json()["result"]["tools"]
            names = {tool["name"] for tool in tools}
            read_only_names = {
                "cam_list_sources",
                "cam_search_assets",
                "cam_get_asset",
                "cam_browse_explorer",
                "cam_list_tags",
                "cam_get_asset_metadata_batch",
                "cam_etsy_spy_query",
                "cam_etsy_spy_get_listing",
                "cam_tiktok_trending_music",
                "cam_gatorhats_query",
                "cam_gatorhats_get_item",
                "cam_review_board_query",
                "cam_ai_operations_query",
            }
            action_names = {
                "cam_explorer_asset_action",
                "cam_etsy_spy_action",
                "cam_gatorhats_keyword_action",
                "cam_gatorhats_products_action",
                "cam_gatorhats_reviews_and_ops_action",
                "cam_review_board_action",
                "cam_ai_operations_action",
            }
            self.assertEqual(names, read_only_names | action_names)
            for tool in tools:
                if tool["name"] in read_only_names:
                    self.assertTrue(tool["annotations"]["readOnlyHint"])
                else:
                    self.assertFalse(tool["annotations"]["readOnlyHint"])
                self.assertFalse(tool["annotations"]["destructiveHint"])

            limited_resp = client.post(
                "/api/v1/mcp",
                json={"jsonrpc": "2.0", "id": 3, "method": "ping"},
                headers=headers,
            )
            self.assertEqual(limited_resp.status_code, 429)
            self.assertIn("Retry-After", limited_resp.headers)

            denied_call = client.post(
                "/api/v1/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {"name": "cam_search_assets", "arguments": {"query": "cat"}},
                },
                headers={"Authorization": f"Bearer {self.narrow_token}"},
            )
            self.assertEqual(denied_call.status_code, 200)
            denied_result = denied_call.json()["result"]
            self.assertTrue(denied_result["isError"])
            self.assertIn("search.read", json.dumps(denied_result))

    def test_phase2_mutation_gate_three_layers(self) -> None:
        with self.factory() as session:
            readonly_ctx = authenticate_mcp_token(session, self.narrow_token, consume_quota=False)
            with self.assertRaises(McpMutationGateError) as ro_err:
                execute_mutation_gate(
                    session,
                    context=readonly_ctx,
                    tool_name="cam_assign_tags",
                    required_permission="assets.upload",
                    idempotency_key="idem-1",
                    confirmed=True,
                    payload={"asset_id": "a1", "tag_id": "t1"},
                    preview_fn=lambda: {"preview": True},
                    commit_fn=lambda: {"committed": True},
                )
            self.assertEqual(ro_err.exception.code, "mutations_disabled")

            mut_ctx = authenticate_mcp_token(session, self.mut_token, consume_quota=False)
            commits: list[int] = []
            preview = execute_mutation_gate(
                session,
                context=mut_ctx,
                tool_name="cam_assign_tags",
                required_permission="assets.upload",
                idempotency_key="idem-1",
                confirmed=False,
                payload={"asset_id": "a1", "tag_id": "t1"},
                preview_fn=lambda: {"would_assign": "t1"},
                commit_fn=lambda: commits.append(1) or {"assigned": "t1"},
            )
            self.assertEqual(preview["status"], "preview_confirmation_required")
            self.assertEqual(commits, [])

            committed = execute_mutation_gate(
                session,
                context=mut_ctx,
                tool_name="cam_assign_tags",
                required_permission="assets.upload",
                idempotency_key="idem-1",
                confirmed=True,
                payload={"asset_id": "a1", "tag_id": "t1"},
                preview_fn=lambda: {"would_assign": "t1"},
                commit_fn=lambda: commits.append(1) or {"assigned": "t1"},
            )
            session.commit()
            self.assertEqual(committed["result"]["assigned"], "t1")
            self.assertFalse(committed["idempotent_replay"])
            self.assertEqual(len(commits), 1)

            replayed = execute_mutation_gate(
                session,
                context=mut_ctx,
                tool_name="cam_assign_tags",
                required_permission="assets.upload",
                idempotency_key="idem-1",
                confirmed=True,
                payload={"asset_id": "a1", "tag_id": "t1"},
                preview_fn=lambda: {"would_assign": "t1"},
                commit_fn=lambda: commits.append(1) or {"assigned": "t1"},
            )
            self.assertTrue(replayed["idempotent_replay"])
            self.assertEqual(len(commits), 1)

            with self.assertRaises(McpMutationGateError) as conflict:
                execute_mutation_gate(
                    session,
                    context=mut_ctx,
                    tool_name="cam_assign_tags",
                    required_permission="assets.upload",
                    idempotency_key="idem-1",
                    confirmed=True,
                    payload={"asset_id": "a1", "tag_id": "DIFFERENT"},
                    preview_fn=lambda: {},
                    commit_fn=lambda: {},
                )
            self.assertEqual(conflict.exception.code, "idempotency_conflict")


if __name__ == "__main__":
    unittest.main()
