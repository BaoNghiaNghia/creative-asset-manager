"""DB-free contract for credential-scoped provider cooldown persistence."""
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch
from zoneinfo import ZoneInfo

if os.environ.get("DATABASE_URL") != "postgresql+psycopg://offline@127.0.0.1:1/offline_no_database":
    raise RuntimeError("Standalone contract requires explicitly offline DATABASE_URL")

from sqlalchemy.engine import Engine

with patch.object(Engine, "connect", side_effect=AssertionError("DB I/O forbidden")), \
     patch.object(Engine, "raw_connection", side_effect=AssertionError("DB I/O forbidden")):
    from app.modules.ai_metadata.service import AiAnalysisService
    from app.modules.ai_operations.gemini_failover import rate_limit_provider_key
    from app.modules.ai_governance.rate_limit import AiModelRateLimitRepository
    from app.modules.ai_governance.gemini_quota import GeminiProjectQuotaRepository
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
        self.allowed = {"gemini": True, "gemini_backup_1": True}
        self.last_started = {}
        self.quota_allowed = True
        self.limiter.next_start.side_effect = lambda **kwargs: SimpleNamespace(
            allowed=self.allowed[kwargs["provider"]]
        )
        self.limiter.next_start_many.side_effect = lambda **kwargs: {
            provider: (SimpleNamespace(allowed=self.allowed[provider]),
                       self.last_started.get(provider))
            for provider in kwargs["providers"]
        }
        self.quota.check_request_availability.side_effect = lambda **kwargs: SimpleNamespace(
            allowed=self.quota_allowed
        )
        self.quota.check_request_availability_many.side_effect = lambda **kwargs: {
            scope: SimpleNamespace(allowed=self.quota_allowed)
            for scope in kwargs["quota_scopes"]
        }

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
        self.allowed = dict.fromkeys(self.allowed, False)
        self.assertIsNone(self.choose())
        self.limiter.next_start_many.assert_called_once()
        self.limiter.next_start.assert_not_called()
        self.quota.check_request_availability_many.assert_not_called()
        self.quota.check_request_availability.assert_not_called()
        self.session.scalars.assert_not_called()

    def test_all_shared_quota_slots_blocked_returns_none_but_legacy_selects(self):
        self.quota_allowed = False
        self.assertIsNone(self.choose())
        self.quota.check_request_availability_many.assert_called_once()
        self.assertEqual(len(self.quota.check_request_availability_many.call_args.kwargs["quota_scopes"]), 2)
        self.quota.check_request_availability.assert_not_called()
        self.session.scalars.assert_not_called()
        self.assertEqual(self.choose(strict=False), "gemini")
        self.assertEqual(self.quota.check_request_availability.call_count, 2)

    def test_healthy_backup_selected_and_local_skip_not_probed(self):
        self.allowed["gemini"] = False
        self.assertEqual(self.choose(), "gemini_backup_1")
        self.quota.check_request_availability_many.assert_called_once_with(
            quota_scopes=("synthetic:tenant-a:backup-fingerprint",),
            model="gemini-a", rpd=100, project_rpd=200, now=self.now,
        )
        self.session.scalars.assert_not_called()

    def test_primary_only_respects_quota(self):
        self.credentials.list_active_backup_providers.return_value = ()
        self.credentials.list_backup_metadata.return_value = []
        self.quota_allowed = False
        self.assertIsNone(self.choose())
        self.quota.check_request_availability_many.assert_called_once_with(
            quota_scopes=("synthetic:tenant-a:primary-fingerprint",),
            model="gemini-a", rpd=100, project_rpd=200, now=self.now,
        )
        self.assertEqual(self.choose(strict=False), "gemini")

    def test_duplicate_secret_does_not_bypass_primary_local_gate(self):
        self.credentials.list_backup_metadata.return_value[0].secret_fingerprint = "primary-fingerprint"
        self.allowed["gemini"] = False
        self.assertIsNone(self.choose())
        self.limiter.next_start_many.assert_called_once()
        self.assertEqual(self.limiter.next_start_many.call_args.kwargs["providers"], ("gemini",))
        self.quota.check_request_availability_many.assert_not_called()

    def test_non_gemini_is_unchanged(self):
        self.assertEqual(self.choose(provider="openai"), "openai")
        self.limiter.next_start.assert_not_called()
        self.limiter.next_start_many.assert_not_called()
        self.quota.check_request_availability.assert_not_called()
        self.quota.check_request_availability_many.assert_not_called()

    def test_batch_ranking_preserves_lru_and_primary_tie_break(self):
        self.last_started = {"gemini": self.now, "gemini_backup_1": self.now - timedelta(seconds=1)}
        self.assertEqual(self.choose(), "gemini_backup_1")
        self.last_started["gemini_backup_1"] = self.now
        self.assertEqual(self.choose(), "gemini")
        self.session.scalars.assert_not_called()


class BatchAvailabilityContract(unittest.TestCase):
    def setUp(self):
        self.connect = self.enterContext(patch.object(
            Engine, "connect", side_effect=AssertionError("DB I/O forbidden")
        ))
        self.raw_connection = self.enterContext(patch.object(
            Engine, "raw_connection", side_effect=AssertionError("DB I/O forbidden")
        ))
        self.now = datetime(2040, 1, 1, 12, tzinfo=timezone.utc)
        self.day = self.now.astimezone(ZoneInfo("America/Los_Angeles")).date()

    def tearDown(self):
        self.connect.assert_not_called()
        self.raw_connection.assert_not_called()

    def test_rate_snapshot_matches_all_13_individual_decisions(self):
        providers = ("gemini",) + tuple(f"gemini_backup_{i}" for i in range(1, 13))
        states = {}
        for i, provider in enumerate(providers):
            if i % 4 == 0:
                continue
            states[provider] = SimpleNamespace(
                provider=provider,
                next_eligible_at=self.now + timedelta(seconds=(15 if i % 4 == 1 else -5)),
                blocked_until=self.now + timedelta(seconds=30) if i % 4 == 2 else None,
                last_started_at=self.now - timedelta(seconds=i),
            )
        batch_session = MagicMock()
        batch_session.scalars.return_value = list(states.values())
        batch = AiModelRateLimitRepository(batch_session).next_start_many(
            tenant_id="tenant-a", providers=providers, model="gemini-a",
            rpm=12, minimum_interval_seconds=1, now=self.now,
        )
        batch_session.scalars.assert_called_once()
        batch_session.scalar.assert_not_called()
        batch_session.execute.assert_not_called()
        batch_session.commit.assert_not_called()
        legacy_session = MagicMock()
        legacy = AiModelRateLimitRepository(legacy_session)
        for provider in providers:
            with self.subTest(provider=provider):
                state = states.get(provider)
                legacy_session.scalar.return_value = state
                expected = legacy.next_start(
                    tenant_id="tenant-a", provider=provider, model="gemini-a",
                    rpm=12, minimum_interval_seconds=1, now=self.now,
                )
                self.assertEqual(batch[provider], (
                    expected, state.last_started_at if state is not None else None
                ))
        self.assertEqual(legacy_session.scalar.call_count, 13)

    def test_quota_snapshot_matches_all_13_individual_decisions(self):
        scopes = tuple(f"synthetic:tenant-a:fingerprint-{i}" for i in range(13))
        model = "gemini-a"
        total = "__project_total__"
        old = self.day - timedelta(days=1)
        future = self.now + timedelta(seconds=40)
        expired = self.now - timedelta(seconds=1)
        rows = {}
        def put(i, m, used, block=None, day=None):
            scope = scopes[i]
            rows[(scope, m)] = SimpleNamespace(
                quota_scope=scope, model=m, quota_day=day or self.day,
                reserved_requests=used, blocked_until=block,
            )
        put(1, model, 2); put(1, total, 5)
        put(2, model, 10); put(2, total, 11)
        put(3, model, 2, future)
        put(4, model, 99, future, old)
        put(5, model, 99, expired, old); put(5, total, 5)
        put(6, model, 2); put(6, total, 20)
        put(7, model, 2); put(7, total, 2, future, old)
        put(8, model, 2)
        put(9, model, 2); put(9, total, 99, expired, old)
        put(10, model, 2); put(10, total, 99, expired, old)
        put(11, model, 2); put(11, total, 19)
        put(12, model, 2); put(12, total, 4)
        fallback_totals = {scopes[8]: 20, scopes[9]: 21, scopes[10]: 7}
        batch_session = MagicMock()
        batch_session.scalars.return_value = list(rows.values())
        batch_session.execute.return_value.all.return_value = list(fallback_totals.items())
        actual = GeminiProjectQuotaRepository(batch_session).check_request_availability_many(
            quota_scopes=scopes, model=model, rpd=10, project_rpd=20, now=self.now
        )
        batch_session.scalars.assert_called_once()
        batch_session.execute.assert_called_once()
        batch_session.get.assert_not_called()
        batch_session.commit.assert_not_called()
        batch_session.rollback.assert_not_called()
        legacy_session = MagicMock()
        legacy_session.get.side_effect = lambda _, key: rows.get((key["quota_scope"], key["model"]))
        legacy = GeminiProjectQuotaRepository(legacy_session)
        for scope in scopes:
            with self.subTest(scope=scope):
                legacy_session.scalar.return_value = fallback_totals.get(scope, 0)
                expected = legacy.check_request_availability(
                    quota_scope=scope, model=model, rpd=10, project_rpd=20, now=self.now
                )
                self.assertEqual(actual[scope], expected)

    def test_empty_snapshots_do_not_query_and_duplicates_are_deduplicated(self):
        session = MagicMock()
        limiter = AiModelRateLimitRepository(session)
        quota = GeminiProjectQuotaRepository(session)
        self.assertEqual(limiter.next_start_many(
            tenant_id="tenant-a", providers=(), model="gemini-a",
            rpm=12, minimum_interval_seconds=1, now=self.now), {})
        self.assertEqual(quota.check_request_availability_many(
            quota_scopes=(), model="gemini-a", rpd=10, project_rpd=20, now=self.now), {})
        session.scalars.assert_not_called()
        session.execute.assert_not_called()
        session.scalars.return_value = []
        result = quota.check_request_availability_many(
            quota_scopes=("scope-a", "scope-a"), model="gemini-a", rpd=10,
            project_rpd=None, now=self.now,
        )
        self.assertEqual(list(result), ["scope-a"])
        self.assertTrue(result["scope-a"].allowed)
        session.scalars.assert_called_once()
        session.execute.assert_not_called()


if __name__ == "__main__":
    unittest.main()