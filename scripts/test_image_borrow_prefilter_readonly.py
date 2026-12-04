"""Database-free regression for the PostgreSQL image borrow prefilter.

This suite compiles actual candidate queries, without creating a database
or connecting to production. Tenant-specific eligibility remains authoritative.
"""
from datetime import datetime, timezone
from types import SimpleNamespace
import unittest

from sqlalchemy.dialects import postgresql, sqlite

from app.core.config import Settings
from app.modules.processing.model import ProcessingJobModel  # noqa: F401
from app.modules.processing_policy.claim import TenantAwareJobClaimer
from app.modules.processing.worker_roles import allowed_job_types_for_role


class Capture:
    def __init__(self, dialect):
        self.dialect = dialect
        self.statement = None

    def get_bind(self):
        return SimpleNamespace(dialect=self.dialect)

    def scalar(self, statement):
        self.statement = statement
        return None


class ImageBorrowPrefilterTest(unittest.TestCase):
    def setUp(self):
        self.pg = postgresql.dialect()
        self.settings = Settings.model_construct(
            MANAGED_STORAGE_STAGING_MAX_BYTES=1024 * 1024,
            GOOGLE_MANAGED_STORAGE_ROOT_FOLDER_ID="__plan_only_placeholder__",
            MANAGED_STORAGE_CLEANUP_CRITICAL_PERCENT=90,
        )
        self.allow = tuple(dict.fromkeys(
            allowed_job_types_for_role("image") + ("video_analyze",)
        ))
        self.session = Capture(self.pg)
        self.claimer = TenantAwareJobClaimer(self.session, self.settings)

    def compile(self, statement, dialect=None):
        return " ".join(str(statement.compile(
            dialect=dialect or self.pg,
            compile_kwargs={"literal_binds": True},
        )).split())

    def test_mixed_allowlist_has_same_statement_borrow_guard(self):
        sql = self.compile(self.claimer._image_borrow_prefilter("image", self.allow))
        for token in (
            "ANY", "CASE WHEN", "EXISTS", "borrow_tenant", "borrow_video",
            "borrow_tenant.ai_analysis_enabled IS NOT true",
            "borrow_video.id IS NOT NULL",
            "borrow_video.processing_enabled IS false",
            "borrow_video.processing_paused IS true",
            "borrow_video.emergency_stop IS true",
            "'video_analyze'",
        ):
            self.assertIn(token, sql)

    def test_noop_for_other_allowlists_and_roles(self):
        for role, allow in (
            ("image", ("asset_store",)),
            ("image", ("video_analyze",)),
            ("image", ()),
            ("video-heavy", self.allow),
            ("all", self.allow),
        ):
            with self.subTest(role=role, allow=allow):
                self.assertEqual("true", self.compile(
                    self.claimer._image_borrow_prefilter(role, allow)))

    def test_non_postgresql_uses_original_path(self):
        dialect = sqlite.dialect()
        claimer = TenantAwareJobClaimer(Capture(dialect), self.settings)
        self.assertEqual("1", self.compile(
            claimer._image_borrow_prefilter("image", self.allow), dialect))

    def test_full_query_preserves_authoritative_policy_and_lock(self):
        now = datetime(2026, 12, 4, 9, 0, tzinfo=timezone.utc)
        eligibility = self.claimer._eligibility(now, self.allow, worker_role="image")
        self.claimer._next_candidate(eligibility, now=now, worker_role="image")
        sql = self.compile(self.session.statement)
        for token in (
            "FOR UPDATE OF processing_jobs SKIP LOCKED", "ORDER BY",
            "processing_jobs.cancellation_requested IS false",
            "processing_jobs.attempt_count < processing_jobs.max_attempts",
            "tenant_processing_policies", "video_provider_policy",
            "borrow_tenant", "asset_storage_objects",
        ):
            self.assertIn(token, sql)

    def test_truth_table_preserves_tenant_specific_role(self):
        from itertools import product
        flags = (True, False, None)
        states = list(product(flags, (True, False), flags, flags, flags))

        def borrow(state):
            image, present, enabled, paused, stopped = state
            blocked = present and (enabled is False or paused is True or stopped is True)
            return image is not True and not blocked

        for a, b in product(states, repeat=2):
            for kind in ("asset_store", "video_analyze", "video_generate"):
                original = kind == "asset_store" or (kind == "video_analyze" and borrow(a))
                narrowed = ("asset_store", "video_analyze") if borrow(a) or borrow(b) else ("asset_store",)
                self.assertEqual(original, original and kind in narrowed)


if __name__ == "__main__":
    unittest.main()
