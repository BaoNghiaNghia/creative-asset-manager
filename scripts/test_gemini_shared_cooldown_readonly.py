"""DB-free contract for credential-scoped provider cooldown persistence."""
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

if os.environ.get("DATABASE_URL") != "postgresql+psycopg://offline@127.0.0.1:1/offline_no_database":
    raise RuntimeError("Standalone contract requires explicitly offline DATABASE_URL")

from sqlalchemy.engine import Engine

with patch.object(Engine, "connect", side_effect=AssertionError("DB I/O forbidden")), \
     patch.object(Engine, "raw_connection", side_effect=AssertionError("DB I/O forbidden")):
    from app.modules.ai_metadata.service import AiAnalysisService
    from app.modules.ai_operations.gemini_failover import rate_limit_provider_key
    from app.providers.ai.gemini import GeminiModelUnavailable, GeminiPoolTemporarilyUnavailable


class SharedCooldownContract(unittest.TestCase):
    def setUp(self):
        self.connect = self.enterContext(patch.object(
            Engine, "connect", side_effect=AssertionError("DB I/O forbidden")
        ))
        self.raw_connection = self.enterContext(patch.object(
            Engine, "raw_connection", side_effect=AssertionError("DB I/O forbidden")
        ))
        self.repo_factory = self.enterContext(patch(
            "app.modules.ai_metadata.service.AiModelRateLimitRepository"
        ))
        self.repo = self.repo_factory.return_value
        self.session = MagicMock()
        context = MagicMock()
        context.__enter__.return_value = self.session
        self.service = AiAnalysisService.__new__(AiAnalysisService)
        self.service.session_factory = Mock(return_value=context)
        self.service._log_rate_limit = Mock()
        self.service.settings = SimpleNamespace(
            gemini_model_pool=("gemini-a", "gemini-b", "gemini-c", "gemini-d"),
            gemini_model_limits={name: SimpleNamespace(rpm=12) for name in (
                "gemini-a", "gemini-b", "gemini-c", "gemini-d"
            )},
            AI_JOB_MIN_INTERVAL_SECONDS=1.0,
            ai_model_rpm=Mock(side_effect=lambda provider, model: {
                ("gemini", "gemini-a"): 6,
                ("openai", "gpt-a"): 3,
            }.get((provider, model))),
        )
        self.now = datetime.now(timezone.utc)
        self.a = self.now + timedelta(seconds=30)
        self.b = self.now + timedelta(seconds=75)
        self.c = self.now + timedelta(seconds=10)

    def tearDown(self):
        self.connect.assert_not_called()
        self.raw_connection.assert_not_called()

    def pool(self, attempted, reasons):
        return GeminiPoolTemporarilyUnavailable(
            attempted_models=attempted,
            reasons_by_model=reasons,
            earliest_retry_at=self.c,
        )

    def persisted(self):
        return [
            (c.kwargs["tenant_id"], c.kwargs["provider"], c.kwargs["model"], c.kwargs["retry_at"])
            for c in self.repo.block_until.call_args_list
        ]

    def test_backup_pool_keeps_each_actual_model_deadline(self):
        error = self.pool(
            ["gemini-b", "gemini-a", "gemini-a", "gemini-d", "not-configured"],
            {
                "gemini-a": GeminiModelUnavailable("gemini-a", "rpm_exhausted", self.a),
                "gemini-b": GeminiModelUnavailable("gemini-b", "cooldown", self.b),
                "gemini-c": GeminiModelUnavailable("gemini-c", "rpm_exhausted", self.c),
                "gemini-d": GeminiModelUnavailable("gemini-d", "in_flight", self.c),
                "not-configured": GeminiModelUnavailable("not-configured", "cooldown", self.b),
            },
        )
        self.service._defer_gemini_pool_until(
            tenant_id="tenant-a", credential_provider="gemini_backup_2", error=error, retry_count=0
        )
        self.assertEqual(self.persisted(), [
            ("tenant-a", "gemini_backup_2", "gemini-a", self.a),
            ("tenant-a", "gemini_backup_2", "gemini-b", self.b),
        ])
        self.service.session_factory.assert_called_once_with()
        self.repo_factory.assert_called_once_with(self.session)
        self.session.commit.assert_called_once_with()
        logs = self.service._log_rate_limit.call_args_list
        self.assertEqual([c.kwargs["rpm"] for c in logs], [6, 12])
        self.assertEqual([c.kwargs["next_execution_at"] for c in logs], [self.a, self.b])

    def test_local_only_skip_never_persists(self):
        error = self.pool([], {
            "gemini-a": GeminiModelUnavailable("gemini-a", "rpm_exhausted", self.a)
        })
        self.service._defer_gemini_pool_until(
            tenant_id="tenant-a", credential_provider="gemini", error=error, retry_count=0
        )
        self.service.session_factory.assert_not_called()
        self.repo.block_until.assert_not_called()
        self.service._log_rate_limit.assert_not_called()

    def test_expired_naive_and_mismatched_entries_are_not_persisted(self):
        error = self.pool(["gemini-a", "gemini-b", "gemini-c"], {
            "gemini-a": GeminiModelUnavailable("gemini-a", "cooldown", self.now - timedelta(seconds=1)),
            "gemini-b": GeminiModelUnavailable("gemini-b", "rpm_exhausted", self.b.replace(tzinfo=None)),
            "gemini-c": GeminiModelUnavailable("gemini-d", "cooldown", self.c),
        })
        self.service._defer_gemini_pool_until(
            tenant_id="tenant-a", credential_provider="gemini_backup_2", error=error, retry_count=0
        )
        self.service.session_factory.assert_not_called()

    def test_direct_429_uses_shared_pool_rpm_and_credential_key(self):
        self.service._defer_model_until(
            tenant_id="tenant-b", provider="gemini_backup_3", model="gemini-b",
            retry_at=self.b, retry_count=2, reason_code="ai_provider_rate_limited",
            provider_http_status=429,
        )
        self.assertEqual(self.persisted(), [
            ("tenant-b", "gemini_backup_3", "gemini-b", self.b),
        ])
        log = self.service._log_rate_limit.call_args.kwargs
        self.assertEqual(log["rpm"], 12)
        self.assertEqual(log["provider_http_status"], 429)
        self.assertEqual(log["event"], "provider_rate_limited")
        self.session.commit.assert_called_once_with()

    def test_non_gemini_existing_explicit_rate_contract(self):
        self.service._defer_model_until(
            tenant_id="tenant-a", provider="openai", model="gpt-a",
            retry_at=self.a, retry_count=0, reason_code="ai_provider_rate_limited"
        )
        self.assertEqual(self.persisted(), [("tenant-a", "openai", "gpt-a", self.a)])
        self.assertEqual(self.service._log_rate_limit.call_args.kwargs["rpm"], 3)
        self.session.commit.assert_called_once_with()
        self.service._defer_model_until(
            tenant_id="tenant-a", provider="openai", model="unconfigured",
            retry_at=self.b, retry_count=0, reason_code="ai_provider_rate_limited"
        )
        self.session.commit.assert_called_once_with()


class StrictCredentialGateContract(unittest.TestCase):
    def setUp(self):
        self.connect = self.enterContext(patch.object(
            Engine, "connect", side_effect=AssertionError("DB I/O forbidden")
        ))
        self.raw_connection = self.enterContext(patch.object(
            Engine, "raw_connection", side_effect=AssertionError("DB I/O forbidden")
        ))
        self.credentials = self.enterContext(patch(
            "app.modules.ai_operations.gemini_failover.CreativeAiCredentialRepository"
        )).return_value
        self.limiter = self.enterContext(patch(
            "app.modules.ai_governance.rate_limit.AiModelRateLimitRepository"
        )).return_value
        self.quota = self.enterContext(patch(
            "app.modules.ai_operations.gemini_failover.GeminiProjectQuotaRepository"
        )).return_value
        self.now = datetime(2040, 1, 1, tzinfo=timezone.utc)
        self.session = MagicMock()
        self.session.scalars.return_value = []
        self.credentials.list_active_backup_providers.return_value = ("gemini_backup_1",)
        self.credentials.get_metadata.return_value = SimpleNamespace(
            status="active", secret_fingerprint="primary-fingerprint"
        )
        self.credentials.list_backup_metadata.return_value = [SimpleNamespace(
            status="active", provider="gemini_backup_1", secret_fingerprint="backup-fingerprint"
        )]
        self.settings = SimpleNamespace(
            GEMINI_API_KEY="",
            GEMINI_PROJECT_QUOTA_SCOPE="synthetic",
            gemini_model_limits={"gemini-a": SimpleNamespace(rpd=100)},
            gemini_project_daily_request_limit=200,
        )

    def tearDown(self):
        self.connect.assert_not_called()
        self.raw_connection.assert_not_called()
        self.limiter.reserve_start.assert_not_called()

    def choose(self, strict=True, provider="gemini"):
        return rate_limit_provider_key(
            self.session, self.settings, "tenant-a", provider,
            model="gemini-a", rpm=10, minimum_interval_seconds=1,
            now=self.now, require_available=strict,
        )

    def test_all_local_slots_blocked_skips_quota_reads(self):
        self.limiter.next_start.return_value = SimpleNamespace(allowed=False)
        self.assertIsNone(self.choose())
        self.quota.check_request_availability.assert_not_called()
        self.session.scalars.assert_not_called()

    def test_all_shared_quota_slots_blocked_returns_none_but_legacy_selects(self):
        self.limiter.next_start.return_value = SimpleNamespace(allowed=True)
        self.quota.check_request_availability.return_value = SimpleNamespace(allowed=False)
        self.assertIsNone(self.choose())
        self.assertEqual(self.quota.check_request_availability.call_count, 2)
        self.session.scalars.assert_not_called()
        self.assertEqual(self.choose(strict=False), "gemini")

    def test_healthy_backup_selected_and_local_skip_not_probed(self):
        self.limiter.next_start.side_effect = lambda **kwargs: SimpleNamespace(
            allowed=kwargs["provider"] == "gemini_backup_1"
        )
        self.quota.check_request_availability.return_value = SimpleNamespace(allowed=True)
        self.assertEqual(self.choose(), "gemini_backup_1")
        self.quota.check_request_availability.assert_called_once_with(
            quota_scope="synthetic:tenant-a:backup-fingerprint",
            model="gemini-a", rpd=100, project_rpd=200, now=self.now,
        )

    def test_primary_only_respects_quota(self):
        self.credentials.list_active_backup_providers.return_value = ()
        self.credentials.list_backup_metadata.return_value = []
        self.limiter.next_start.return_value = SimpleNamespace(allowed=True)
        self.quota.check_request_availability.return_value = SimpleNamespace(allowed=False)
        self.assertIsNone(self.choose())
        self.quota.check_request_availability.assert_called_once_with(
            quota_scope="synthetic:tenant-a:primary-fingerprint",
            model="gemini-a", rpd=100, project_rpd=200, now=self.now,
        )
        self.assertEqual(self.choose(strict=False), "gemini")

    def test_duplicate_secret_does_not_bypass_primary_local_gate(self):
        self.credentials.list_backup_metadata.return_value[0].secret_fingerprint = "primary-fingerprint"
        self.limiter.next_start.return_value = SimpleNamespace(allowed=False)
        self.assertIsNone(self.choose())
        self.limiter.next_start.assert_called_once()
        self.quota.check_request_availability.assert_not_called()

    def test_non_gemini_is_unchanged(self):
        self.assertEqual(self.choose(provider="openai"), "openai")
        self.limiter.next_start.assert_not_called()
        self.quota.check_request_availability.assert_not_called()


if __name__ == "__main__":
    unittest.main()
