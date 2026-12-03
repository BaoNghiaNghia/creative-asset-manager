"""Validate the POD grant backfill against an isolated synthetic SQLite database."""
import importlib.util
import unittest
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, text


class PodProductionRbacMigrationTest(unittest.TestCase):
    def test_idempotent_admin_only_backfill(self):
        path = Path(__file__).resolve().parents[4] / "database/migrations/versions/0224_pod_production_rbac.py"
        spec = importlib.util.spec_from_file_location("pod_rbac", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        engine = create_engine("sqlite:///:memory:")
        try:
            with engine.begin() as conn:
                for sql in (
                    "CREATE TABLE permissions (id TEXT PRIMARY KEY, permission_key TEXT UNIQUE, description TEXT, status TEXT, created_at TEXT, updated_at TEXT)",
                    "CREATE TABLE roles (id TEXT PRIMARY KEY, role_key TEXT, status TEXT)",
                    "CREATE TABLE role_permissions (id TEXT PRIMARY KEY, role_id TEXT, permission_id TEXT, created_at TEXT, UNIQUE(role_id,permission_id))",
                    "INSERT INTO roles VALUES ('admin-a','tenant_admin','active'),('admin-b','tenant_admin','active'),('disabled','tenant_admin','disabled'),('viewer','viewer','active'),('operator','operator','active')",
                ):
                    conn.execute(text(sql))
                with Operations.context(MigrationContext.configure(conn)):
                    mod.upgrade()
                    mod.upgrade()
                grants = set(conn.execute(text("SELECT role_id, permission_key FROM role_permissions JOIN permissions ON permission_id=permissions.id")).all())
                self.assertEqual(grants, {(r,k) for r in ("admin-a","admin-b") for k in ("pod_production.read","pod_production.run")})
                self.assertEqual(conn.execute(text("SELECT count(*) FROM permissions")).scalar(), 2)
        finally:
            engine.dispose()
