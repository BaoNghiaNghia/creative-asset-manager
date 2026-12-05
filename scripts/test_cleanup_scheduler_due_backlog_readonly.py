"""Database-free contract for due-only cleanup scheduling.

Uses the actual SQLAlchemy predicate over non-null fixture columns. No engine,
session connection, schema creation, provider call, or storage mutation.
"""
from datetime import datetime, timedelta, timezone
import os
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

# Same fail-closed contract as the cleanup credential regression suite.
# This unreachable URL is a guard only; no database is created or contacted.
if os.environ.get("DATABASE_URL") != "postgresql+psycopg://offline@127.0.0.1:1/offline_no_database":
    raise RuntimeError("Standalone contract requires the explicitly offline DATABASE_URL")

from sqlalchemy.engine import Engine
from sqlalchemy.sql import operators
from sqlalchemy.sql.elements import (
    BinaryExpression, BindParameter, BooleanClauseList, Grouping,
)
with patch.object(Engine, "connect", side_effect=AssertionError("DB I/O forbidden")), \
     patch.object(Engine, "raw_connection", side_effect=AssertionError("DB I/O forbidden")):
    from app.modules.storage.managed_cleanup_scheduler import (
        ManagedStorageCleanupScheduler,
    )

NOW = datetime(2026, 12, 5, 5, tzinfo=timezone.utc)
TENANT = "tenant-a"


def evaluate(node, row):
    """Evaluate only the supported SQL predicate nodes on non-null fixtures."""
    if isinstance(node, Grouping):
        return evaluate(node.element, row)
    if isinstance(node, BooleanClauseList):
        values = (evaluate(part, row) for part in node.clauses)
        if node.operator is operators.and_:
            return all(values)
        if node.operator is operators.or_:
            return any(values)
    if isinstance(node, BinaryExpression):
        left, right = evaluate(node.left, row), evaluate(node.right, row)
        if node.operator is operators.eq:
            return left == right
        if node.operator is operators.in_op:
            return left in right
        if node.operator is operators.le:
            return left <= right
        if node.operator is operators.lt:
            return left < right
    if isinstance(node, BindParameter):
        return node.value
    if getattr(node, "name", None) in row:
        return row[node.name]
    raise AssertionError(f"Unsupported predicate node: {type(node).__name__}")


def fixture(**changes):
    row = dict(
        tenant_id=TENANT, job_type="asset_analyze", status="pending",
        next_attempt_at=NOW, attempt_count=0, max_attempts=5,
    )
    row.update(changes)
    return row


def settings(*, peak=True, capacity=False):
    hour = NOW.astimezone().hour
    return SimpleNamespace(
        MANAGED_STORAGE_CLEANUP_PEAK_START_HOUR=0 if peak else (hour + 1) % 24,
        MANAGED_STORAGE_CLEANUP_PEAK_END_HOUR=0 if peak else (hour + 2) % 24,
        MANAGED_STORAGE_STAGING_MAX_BYTES=1000 if capacity else 0,
        GOOGLE_MANAGED_STORAGE_ROOT_FOLDER_ID="folder-a" if capacity else "",
        MANAGED_STORAGE_CLEANUP_PRESSURE_PERCENT=80,
        MANAGED_STORAGE_CLEANUP_CRITICAL_PERCENT=95,
        MANAGED_STORAGE_CLEANUP_PEAK_INTERVAL_SECONDS=300,
        MANAGED_STORAGE_CLEANUP_PEAK_BATCH_SIZE=50,
        MANAGED_STORAGE_CLEANUP_OFFPEAK_BATCH_SIZE=300,
        MANAGED_STORAGE_CLEANUP_INTERVAL_SECONDS=3600,
    )


class CleanupSchedulerDueBacklogContract(unittest.TestCase):
    def setUp(self):
        self.connect = self.enterContext(patch.object(
            Engine, "connect", side_effect=AssertionError("DB I/O forbidden")
        ))
        self.raw_connection = self.enterContext(patch.object(
            Engine, "raw_connection", side_effect=AssertionError("DB I/O forbidden")
        ))

    def tearDown(self):
        self.connect.assert_not_called()
        self.raw_connection.assert_not_called()

    def policy(self, rows, *, peak=True):
        session = Mock()
        session.scalar.side_effect = lambda query: (
            "matching-job" if any(evaluate(query.whereclause, r) for r in rows)
            else None
        )
        result = ManagedStorageCleanupScheduler(
            None, settings(peak=peak)
        )._policy(session, TENANT, NOW)
        session.scalar.assert_called_once()
        session.commit.assert_not_called()
        return (result.priority, result.interval_seconds, result.batch_size, result.reason)

    def test_due_waiting_jobs_protect_cleanup(self):
        for status in ("pending", "retry"):
            for deadline in (NOW - timedelta(seconds=1), NOW):
                with self.subTest(status=status, deadline=deadline):
                    self.assertEqual(
                        self.policy([fixture(status=status, next_attempt_at=deadline)]),
                        (10, 300, 50, "peak_with_image_backlog"),
                    )

    def test_running_last_attempt_protects_even_if_deadline_future(self):
        self.assertEqual(self.policy([fixture(
            status="processing", attempt_count=5,
            next_attempt_at=NOW + timedelta(days=1),
        )]), (10, 300, 50, "peak_with_image_backlog"))

    def test_parked_and_future_waiting_jobs_do_not_count(self):
        rows = [
            fixture(job_type=job_type, next_attempt_at=datetime(2099, 1, 1, tzinfo=timezone.utc))
            for job_type in ("search_index_sync", "visual_index_sync")
        ] + [
            fixture(status=status, next_attempt_at=NOW + timedelta(seconds=1))
            for status in ("pending", "retry")
        ]
        self.assertEqual(self.policy(rows), (30, 300, 50, "peak_idle"))
        self.assertEqual(self.policy(rows + [fixture()]),
                         (10, 300, 50, "peak_with_image_backlog"))

    def test_exhausted_terminal_unrelated_and_cross_tenant_ignored(self):
        rows = [
            fixture(status="retry", attempt_count=5),
            fixture(status="pending", attempt_count=6),
            fixture(status="failed"),
            fixture(status="completed"),
            fixture(job_type="managed_storage_cleanup"),
            fixture(tenant_id="tenant-b", status="processing"),
        ]
        self.assertEqual(self.policy(rows), (30, 300, 50, "peak_idle"))

    def test_offpeak_policy_preserves_batch_interval(self):
        self.assertEqual(self.policy([], peak=False), (80, 3600, 300, "offpeak_idle"))
        self.assertEqual(self.policy([fixture()], peak=False),
                         (50, 3600, 300, "offpeak_with_image_backlog"))

    def test_capacity_pressure_precedes_backlog(self):
        for used, priority, reason in (
            (800, 80, "capacity_pressure"), (949, 80, "capacity_pressure"),
            (950, 95, "critical_capacity"), (1000, 95, "critical_capacity"),
        ):
            with self.subTest(used=used):
                session = Mock()
                with patch(
                    "app.modules.storage.managed_cleanup_scheduler.ManagedStorageRepository"
                ) as repo:
                    repo.return_value.staging_bytes_used.return_value = used
                    result = ManagedStorageCleanupScheduler(
                        None, settings(capacity=True)
                    )._policy(session, TENANT, NOW)
                self.assertEqual((result.priority, result.interval_seconds,
                                  result.batch_size, result.reason),
                                 (priority, 60, 300, reason))
                session.scalar.assert_not_called()
                session.commit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
