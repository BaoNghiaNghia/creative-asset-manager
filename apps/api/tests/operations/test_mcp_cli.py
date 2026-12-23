import json
import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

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
from app.operations import mcp_cli


class McpOperationsCliTest(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.factory = sessionmaker(self.engine, class_=Session, expire_on_commit=False)
        with self.factory() as session:
            tenant = TenantModel(id="tenant-a", name="Tenant A", slug="tenant-a", status="active")
            user = UserModel(id="user-1", primary_email="ops@example.com", display_name="Ops", status="active")
            disabled_user = UserModel(id="user-disabled", primary_email="off@example.com", status="disabled")
            session.add_all([tenant, user, disabled_user])
            session.flush()
            membership = TenantMembershipModel(
                id="mem-1",
                tenant_id="tenant-a",
                user_id="user-1",
                status="active",
            )
            session.add(membership)
            session.flush()
            seed_tenant_rbac(session, "tenant-a")
            viewer_role = session.scalar(
                select(RoleModel).where(
                    RoleModel.tenant_id == "tenant-a",
                    RoleModel.role_key == "viewer",
                )
            )
            assert viewer_role is not None
            TenantAuthorizationService(session).assign_role(
                tenant_id="tenant-a",
                membership_id="mem-1",
                role_id=viewer_role.id,
            )
            session.commit()

    def tearDown(self) -> None:
        self.engine.dispose()

    def test_create_list_and_revoke_key_lifecycle(self) -> None:
        with patch("app.operations.mcp_cli.SessionLocal", self.factory):
            with self.assertRaises(ValueError):
                mcp_cli.create_key(
                    tenant_id="tenant-a",
                    user_id="user-1",
                    name="Antigravity",
                    permissions=["assets.read", "search.read"],
                    rate_limit_per_minute=60,
                    expires_in_days=30,
                    allow_mutations=False,
                    reason="Initial MCP readout",
                    dry_run=False,
                    confirmed=False,
                )

            dry = mcp_cli.create_key(
                tenant_id="tenant-a",
                user_id="user-1",
                name="Antigravity",
                permissions=["assets.read", "search.read"],
                rate_limit_per_minute=60,
                expires_in_days=30,
                allow_mutations=False,
                reason="Dry run check",
                dry_run=True,
                confirmed=False,
            )
            self.assertTrue(dry["dry_run"])
            self.assertIsNone(dry["api_key"])
            self.assertEqual(mcp_cli.list_keys(tenant_id="tenant-a")["credentials"], [])

            created = mcp_cli.create_key(
                tenant_id="tenant-a",
                user_id="user-1",
                name="Antigravity",
                permissions=["assets.read", "search.read"],
                rate_limit_per_minute=45,
                expires_in_days=30,
                allow_mutations=False,
                reason="Provision Phase 1 read-only key",
                dry_run=False,
                confirmed=True,
            )
            raw_token = created["api_key"]
            self.assertIsInstance(raw_token, str)
            self.assertTrue(raw_token.startswith("cam_mcp_"))
            self.assertGreaterEqual(len(raw_token), 48)

            listed = mcp_cli.list_keys(tenant_id="tenant-a")
            self.assertEqual(len(listed["credentials"]), 1)
            summary = listed["credentials"][0]
            self.assertEqual(summary["name"], "Antigravity")
            self.assertEqual(summary["status"], "active")
            self.assertEqual(summary["rate_limit_per_minute"], 45)
            self.assertFalse(summary["allow_mutations"])
            self.assertNotIn("api_key", summary)
            self.assertNotIn("secret_hash", summary)
            self.assertNotIn(raw_token, json.dumps(listed))

            with self.factory() as session:
                events = list(session.scalars(select(AuthAuditEventModel)))
                self.assertTrue(any(e.action == "mcp_credential_created" for e in events))
                for event in events:
                    self.assertNotIn(raw_token, json.dumps(event.detail_json))

            buf = io.StringIO()
            with redirect_stdout(buf):
                code = mcp_cli.main(
                    [
                        "revoke-key",
                        "--tenant-id",
                        "tenant-a",
                        "--credential-id",
                        created["credential_id"],
                        "--reason",
                        "Rotate key",
                        "--confirm",
                    ]
                )
            self.assertEqual(code, 0)
            revoked_payload = json.loads(buf.getvalue())
            self.assertEqual(revoked_payload["status"], "revoked")

            listed_after = mcp_cli.list_keys(tenant_id="tenant-a")
            self.assertEqual(listed_after["credentials"][0]["status"], "revoked")

            auto_buf = io.StringIO()
            with redirect_stdout(auto_buf):
                auto_code = mcp_cli.main(
                    [
                        "create-key",
                        "--auto-owner",
                        "--name",
                        "AutoKey",
                        "--reason",
                        "One command VPS helper",
                        "--confirm",
                    ]
                )
            self.assertEqual(auto_code, 0)
            auto_created = json.loads(auto_buf.getvalue())
            self.assertEqual(auto_created["tenant_id"], "tenant-a")
            self.assertEqual(auto_created["user_id"], "user-1")
            self.assertTrue(auto_created["api_key"].startswith("cam_mcp_"))

    def test_rejects_invalid_permissions_and_disabled_or_non_member_users(self) -> None:
        with patch("app.operations.mcp_cli.SessionLocal", self.factory):
            with self.assertRaises(ValueError):
                mcp_cli.create_key(
                    tenant_id="tenant-a",
                    user_id="user-1",
                    name="BadPerm",
                    permissions=["platform_admin"],
                    rate_limit_per_minute=60,
                    expires_in_days=None,
                    allow_mutations=False,
                    reason="Invalid permission",
                    dry_run=True,
                    confirmed=False,
                )
            with self.assertRaises(LookupError):
                mcp_cli.create_key(
                    tenant_id="tenant-a",
                    user_id="user-disabled",
                    name="DisabledUser",
                    permissions=["assets.read"],
                    rate_limit_per_minute=60,
                    expires_in_days=None,
                    allow_mutations=False,
                    reason="Disabled user check",
                    dry_run=True,
                    confirmed=False,
                )


if __name__ == "__main__":
    unittest.main()
