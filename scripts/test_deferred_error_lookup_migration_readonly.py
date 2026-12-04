"""Database-free contract for adopting the live deferred-error index.

Run with the existing API interpreter. No database or provider is needed.
"""
import ast
from pathlib import Path
import runpy
import unittest
from unittest.mock import MagicMock, Mock, patch

from sqlalchemy import Column, Index, MetaData, String, Table, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex

ROOT = Path(__file__).resolve().parents[1]
MIGRATION = ROOT / "database/migrations/versions/0225_deferred_error_lookup.py"
MODEL = ROOT / "apps/api/app/modules/processing/model.py"


class DeferredErrorLookupMigrationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ns = runpy.run_path(str(MIGRATION), run_name="cam_deferred_error_lookup")
        cls.g = cls.ns["upgrade"].__globals__
        cls.good = dict(
            relkind="i", indisvalid=True, indisready=True, indislive=True,
            correct_table=True, definition=cls.ns["EXPECTED"],
        )

    def fake_op(self, dialect="postgresql"):
        op = MagicMock()
        bind = Mock()
        bind.dialect.name = dialect
        bind.execute.return_value.scalar_one.return_value = "original"
        op.get_bind.return_value = bind
        return op, bind

    def test_revision_chain(self):
        self.assertEqual("0225_deferred_error_lookup", self.ns["revision"])
        self.assertEqual("0224_pod_production_rbac", self.ns["down_revision"])

    def test_adopt_existing_without_ddl_or_commit_boundary(self):
        op, _ = self.fake_op()
        with patch.dict(self.g, {"op": op, "_catalog": Mock(return_value=self.good)}):
            self.ns["upgrade"]()
        op.execute.assert_not_called()
        op.get_context.assert_not_called()

    def test_conflicting_or_invalid_relation_rejected(self):
        for key, value in (
            ("relkind", "r"), ("indisvalid", False), ("indisready", False),
            ("indislive", False), ("correct_table", False), ("definition", "different"),
        ):
            with self.subTest(key=key):
                op, _ = self.fake_op()
                with patch.dict(self.g, {
                    "op": op, "_catalog": Mock(return_value={**self.good, key: value}),
                }):
                    with self.assertRaises(RuntimeError):
                        self.ns["upgrade"]()
                op.execute.assert_not_called()
                op.get_context.assert_not_called()

    def assert_restored(self, bind):
        calls = bind.execute.call_args_list
        self.assertEqual(len(self.ns["LIMITS"]) * 3, len(calls))
        self.assertEqual(
            [{"key": k, "value": "original"} for k in self.ns["LIMITS"]],
            [call.args[1] for call in calls[-len(self.ns["LIMITS"]):]],
        )

    def test_absent_index_build_is_concurrent_bounded_and_verified(self):
        op, bind = self.fake_op()
        catalog = Mock(side_effect=[None, None, self.good])
        with patch.dict(self.g, {"op": op, "_catalog": catalog}):
            self.ns["upgrade"]()
        self.assertEqual(catalog.call_count, 3)
        self.assertTrue(self.ns["CREATE"].startswith("CREATE INDEX CONCURRENTLY "))
        op.execute.assert_called_once_with(self.ns["CREATE"])
        op.get_context.return_value.autocommit_block.assert_called_once()
        self.assert_restored(bind)

    def test_failed_build_propagates_and_restores_limits(self):
        op, bind = self.fake_op()
        op.execute.side_effect = RuntimeError("build_failed")
        with patch.dict(self.g, {"op": op, "_catalog": Mock(side_effect=[None, None])}):
            with self.assertRaisesRegex(RuntimeError, "build_failed"):
                self.ns["upgrade"]()
        self.assert_restored(bind)

    def test_invalid_post_build_catalog_fails_closed(self):
        op, bind = self.fake_op()
        with patch.dict(self.g, {
            "op": op, "_catalog": Mock(side_effect=[None, None, {**self.good, "indisvalid": False}]),
        }):
            with self.assertRaises(RuntimeError):
                self.ns["upgrade"]()
        self.assert_restored(bind)

    def test_recheck_after_autocommit_boundary(self):
        op, _ = self.fake_op()
        with patch.dict(self.g, {"op": op, "_catalog": Mock(side_effect=[None, self.good])}):
            self.ns["upgrade"]()
        op.execute.assert_not_called()

    def test_conflict_after_autocommit_boundary_fails_closed(self):
        op, _ = self.fake_op()
        with patch.dict(self.g, {
            "op": op, "_catalog": Mock(side_effect=[None, {**self.good, "definition": "wrong"}]),
        }):
            with self.assertRaises(RuntimeError):
                self.ns["upgrade"]()
        op.execute.assert_not_called()

    def test_other_dialects_and_downgrade_do_not_issue_ddl(self):
        op, _ = self.fake_op("sqlite")
        with patch.dict(self.g, {
            "op": op, "_catalog": Mock(side_effect=AssertionError("unexpected catalog")),
        }):
            self.ns["upgrade"]()
            self.ns["downgrade"]()
        op.execute.assert_not_called()
        op.get_context.assert_not_called()

    def test_model_ddl_matches_catalog_contract(self):
        tree = ast.parse(MODEL.read_text(encoding="utf-8"))
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "ProcessingJobModel")
        expr = next(
            n for n in ast.walk(cls)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
            and n.func.attr == "ddl_if" and isinstance(n.func.value, ast.Call)
            and isinstance(n.func.value.args[0], ast.Constant)
            and n.func.value.args[0].value == self.ns["INDEX"]
        )
        index = eval(compile(ast.Expression(expr), str(MODEL), "eval"), {"Index": Index, "text": text})
        table = Table("processing_jobs", MetaData(), Column("tenant_id", String(255)),
                      Column("status", String(20)), Column("last_error_code", String(100)),
                      schema="public")
        table.append_constraint(index)
        actual = str(CreateIndex(index).compile(dialect=postgresql.dialect()))
        expected = self.ns["EXPECTED"].replace(" USING btree", "").replace(
            "WHERE (last_error_code IS NOT NULL)", "WHERE last_error_code IS NOT NULL")
        self.assertEqual(expected, actual)


if __name__ == "__main__":
    unittest.main()
