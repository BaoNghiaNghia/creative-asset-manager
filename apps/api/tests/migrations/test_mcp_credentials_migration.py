import tempfile
import unittest
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect


class McpCredentialsMigrationTest(unittest.TestCase):
    def test_single_head_upgrade_and_downgrade(self) -> None:
        api_dir = Path(__file__).resolve().parents[2]
        alembic_ini = api_dir / "alembic.ini"
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "mcp-migration.db"
            config = Config(str(alembic_ini))
            config.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")

            heads = ScriptDirectory.from_config(config).get_heads()
            self.assertEqual(heads, ["0230_cam_mcp_api_credentials"])

            command.upgrade(config, "head")

            engine = create_engine(f"sqlite:///{db_path}")
            inspector = inspect(engine)
            tables = set(inspector.get_table_names())
            self.assertTrue(
                {
                    "mcp_api_credentials",
                    "mcp_rate_limit_windows",
                    "mcp_idempotency_records",
                }.issubset(tables)
            )
            cred_uniques = {
                tuple(item["column_names"])
                for item in inspector.get_unique_constraints("mcp_api_credentials")
            }
            self.assertIn(("secret_hash",), cred_uniques)
            self.assertIn(("tenant_id", "id"), cred_uniques)

            idem_uniques = {
                tuple(item["column_names"])
                for item in inspector.get_unique_constraints("mcp_idempotency_records")
            }
            self.assertIn(
                ("tenant_id", "credential_id", "tool_name", "idempotency_key"),
                idem_uniques,
            )
            engine.dispose()

            command.downgrade(config, "0229_etsy_occasion_rank_v4")
            engine = create_engine(f"sqlite:///{db_path}")
            after_tables = set(inspect(engine).get_table_names())
            self.assertNotIn("mcp_api_credentials", after_tables)
            self.assertNotIn("mcp_rate_limit_windows", after_tables)
            self.assertNotIn("mcp_idempotency_records", after_tables)
            self.assertIn("tenants", after_tables)
            engine.dispose()


if __name__ == "__main__":
    unittest.main()
