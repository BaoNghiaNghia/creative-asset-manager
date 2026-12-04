"""Database-free regression tests for preferred claim eligibility."""
from datetime import datetime, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from sqlalchemy.dialects import postgresql

from cam_pg_claim_plan_readonly import CaptureOnlySession
from app.core.config import Settings
from app.modules.processing.worker_roles import allowed_job_types_for_role
from app.modules.processing_policy.claim import TenantAwareJobClaimer

STAMP = datetime(2026, 12, 4, 5, 45, tzinfo=timezone.utc)
ALLOWED = allowed_job_types_for_role("image")


class CaptureClaims(CaptureOnlySession):
    def __init__(self, candidate=None):
        self.statements = []
        self.candidate = candidate

    def scalar(self, statement):
        self.statements.append(statement)
        return self.candidate.id if self.candidate is not None else None

    def get(self, model, candidate_id):
        return self.candidate


def compiled(statement):
    return " ".join(str(statement.compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True},
    )).split())


def settings():
    return Settings.model_construct(
        MANAGED_STORAGE_STAGING_MAX_BYTES=1024 * 1024,
        GOOGLE_MANAGED_STORAGE_ROOT_FOLDER_ID="__plan_only_placeholder__",
        MANAGED_STORAGE_CLEANUP_CRITICAL_PERCENT=90,
    )


def claim(claimer, preferred, allowed=ALLOWED):
    return claimer.claim(worker_id="capture-only", lease_seconds=60,
                         now=STAMP, allowed_job_types=allowed,
                         preferred_job_types=preferred, worker_role="image")


class PreferredClaimTest(unittest.TestCase):
    def assert_safety(self, query):
        self.assertIn("FOR UPDATE OF processing_jobs SKIP LOCKED", query)
        self.assertIn("tenant_processing_policies", query)
        self.assertIn("tenant_provider_policies", query)
        self.assertIn("processing_jobs.cancellation_requested IS false", query)
        self.assertIn("processing_jobs.attempt_count < processing_jobs.max_attempts", query)
        self.assertIn("ORDER BY", query)

    def test_download_pass_omits_storage_and_preserves_exact_fallback(self):
        session = CaptureClaims()
        claimer = TenantAwareJobClaimer(session, settings())
        self.assertIsNone(claim(claimer, ("source_asset_download",)))
        self.assertEqual(len(session.statements), 2)
        preferred, fallback = map(compiled, session.statements)
        self.assertIn("processing_jobs.job_type IN ('source_asset_download')", preferred)
        self.assertNotIn("asset_storage_objects", preferred)
        self.assertIn("asset_storage_objects", fallback)
        for query in (preferred, fallback):
            self.assert_safety(query)
        baseline = CaptureClaims()
        self.assertIsNone(claim(TenantAwareJobClaimer(baseline, settings()), ()))
        self.assertEqual([fallback], list(map(compiled, baseline.statements)))

    def test_storage_preference_retains_storage_guard(self):
        session = CaptureClaims()
        self.assertIsNone(claim(TenantAwareJobClaimer(session, settings()), ("asset_store",)))
        self.assertEqual(len(session.statements), 2)
        preferred = compiled(session.statements[0])
        self.assertIn("processing_jobs.job_type IN ('asset_store')", preferred)
        self.assertIn("asset_storage_objects", preferred)
        self.assert_safety(preferred)

    def test_disallowed_preference_cannot_be_claimed(self):
        session = CaptureClaims()
        self.assertIsNone(claim(TenantAwareJobClaimer(session, settings()), ("video_generate",)))
        self.assertEqual(len(session.statements), 1)
        self.assertIn("asset_storage_objects", compiled(session.statements[0]))

    def test_mixed_preference_intersects_allowlist(self):
        session = CaptureClaims()
        self.assertIsNone(claim(TenantAwareJobClaimer(session, settings()), ("source_asset_download", "video_generate", "source_asset_download")))
        self.assertEqual(len(session.statements), 2)
        self.assertIn("processing_jobs.job_type IN ('source_asset_download')", compiled(session.statements[0]))
        self.assertNotIn("asset_storage_objects", compiled(session.statements[0]))

    def test_preferred_candidate_does_not_trigger_fallback_on_reservation_failure(self):
        candidate = SimpleNamespace(id="job", job_type="source_asset_download",
                                    concurrency_accounted=False)
        session = CaptureClaims(candidate)
        claimer = TenantAwareJobClaimer(session, settings())
        with patch.object(claimer, "_reserve", return_value=False) as reserve:
            self.assertIsNone(claim(claimer, ("source_asset_download",)))
        reserve.assert_called_once_with(candidate, STAMP)
        self.assertEqual(len(session.statements), 1)

    def test_empty_allowlist_never_queries(self):
        session = CaptureClaims()
        self.assertIsNone(claim(TenantAwareJobClaimer(session, settings()), ("source_asset_download",), allowed=()))
        self.assertEqual(session.statements, [])


class ClaimJitScopeTest(unittest.TestCase):
    def test_jit_setting_is_local_and_limited_to_postgresql_image_claims(self):
        from app.modules.processing.repository import ProcessingRepository
        from app.modules.processing.service import ProcessingJobService
        for dialect, role, allowed, should_set in (
            ("postgresql", "image", ALLOWED, True),
            ("postgresql", " Image ", ALLOWED, True),
            ("postgresql", "visual", ("visual_index_sync",), False),
            ("postgresql", "video-heavy", ("video_analyze",), False),
            ("postgresql", "all", ALLOWED, False),
            ("sqlite", "image", ALLOWED, False),
            ("postgresql", "image", (), False),
        ):
            with self.subTest(dialect=dialect, role=role, allowed=bool(allowed)):
                session = Mock()
                session.get_bind.return_value = SimpleNamespace(
                    dialect=SimpleNamespace(name=dialect))
                repo = ProcessingRepository(session, settings())
                with patch.object(repo, "_repair_exhausted_queued_jobs"), \
                     patch.object(repo, "_terminalize_exhausted_jobs"), \
                     patch("app.modules.processing.repository.TenantAwareJobClaimer") as claimer:
                    claimer.return_value.claim.return_value = None
                    if should_set:
                        def check_setting(**kwargs):
                            session.execute.assert_called_once()
                            self.assertEqual(str(session.execute.call_args.args[0]), "SET LOCAL jit = off")
                            return None
                        claimer.return_value.claim.side_effect = check_setting
                    self.assertIsNone(ProcessingJobService(repo).claim_next(
                        worker_id="capture-only", lease_seconds=60, now=STAMP,
                        enforce_tenant_policy=True, allowed_job_types=allowed,
                        worker_role=role,
                    ))
                    if not should_set:
                        session.execute.assert_not_called()
                    claimer.return_value.claim.assert_called_once()
                    session.commit.assert_called_once()


if __name__ == "__main__":
    unittest.main()
