"""DB-free provider/atomic-reservation contract; no real HTTP requests."""
import asyncio
from datetime import datetime, timedelta, timezone
import os
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

if os.environ.get("DATABASE_URL") != "postgresql+psycopg://offline@127.0.0.1:1/offline_no_database":
    raise RuntimeError("Standalone contract requires explicitly offline DATABASE_URL")

import httpx
from sqlalchemy.engine import Engine
from zoneinfo import ZoneInfo

with patch.object(Engine, "connect", side_effect=AssertionError("DB I/O forbidden")), \
     patch.object(Engine, "raw_connection", side_effect=AssertionError("DB I/O forbidden")):
    from app.domain.providers.contracts import AiMetadataAnalysisInput
    from app.modules.ai_governance.gemini_quota import GeminiProjectQuotaRepository, GeminiQuotaDecision
    from app.modules.ai_operations.credentials import CreativeGeminiCredential
    from app.providers.ai.creative_gemini import RuntimeCreativeGeminiProvider
    from app.providers.ai.gemini import (
        GeminiAiMetadataProvider, GeminiModelLimit, GeminiModelUnavailable,
        GeminiPoolTemporarilyUnavailable,
    )


class DatabaseFreeTest(unittest.TestCase):
    def setUp(self):
        self.connect = self.enterContext(patch.object(
            Engine, "connect", side_effect=AssertionError("DB I/O forbidden")
        ))
        self.raw_connection = self.enterContext(patch.object(
            Engine, "raw_connection", side_effect=AssertionError("DB I/O forbidden")
        ))
        self.now = datetime(2040, 1, 1, 12, tzinfo=timezone.utc)
        self.day = self.now.astimezone(ZoneInfo("America/Los_Angeles")).date()
        self.reset = GeminiProjectQuotaRepository._next_reset(self.now)
        self.session = MagicMock()
        self.session.bind.dialect.name = "postgresql"
        self.repo = GeminiProjectQuotaRepository(self.session)

    def tearDown(self):
        self.connect.assert_not_called()
        self.raw_connection.assert_not_called()

    def state(self, used, blocked=None, day=None):
        return SimpleNamespace(
            quota_day=day if day is not None else self.day,
            reserved_requests=used,
            blocked_until=blocked,
        )

    def denied_reservation(self, state, rpd=10):
        self.session.execute.return_value.scalar_one_or_none.return_value = None
        self.session.scalar.return_value = state
        return self.repo._reserve_capacity(
            quota_scope="synthetic-scope", model="gemini-a", rpd=rpd, now=self.now
        )

    def test_short_block_has_its_real_deadline_in_read_and_atomic_denial(self):
        deadline = self.now + timedelta(seconds=30)
        state = self.state(2, deadline)
        self.session.get.return_value = state
        read = self.repo.check_request_availability(
            quota_scope="synthetic-scope", model="gemini-a", rpd=10, now=self.now
        )
        self.assertEqual(read, GeminiQuotaDecision(False, "blocked", deadline, 2))
        self.session.execute.assert_not_called()
        self.assertEqual(self.denied_reservation(state), read)
        self.session.execute.assert_called_once()
        self.session.scalar.assert_called_once()
        self.session.commit.assert_not_called()

    def test_daily_cap_and_provider_rpd_block_never_shortened(self):
        short = self.now + timedelta(seconds=30)
        late = self.reset + timedelta(hours=2)
        for state, expected in (
            (self.state(10, short), self.reset),
            (self.state(10, late), late),
            (self.state(1, late), late),
        ):
            with self.subTest(used=state.reserved_requests, deadline=expected):
                result = self.denied_reservation(state)
                self.assertFalse(result.allowed)
                self.assertEqual(result.reason, "rpd_exhausted")
                self.assertEqual(result.available_at, expected)

    def test_cooldown_crossing_midnight_and_expired_old_day(self):
        future = self.now + timedelta(seconds=45)
        old_day = self.day - timedelta(days=1)
        state = self.state(99, future, old_day)
        read = self.repo._availability(state, self.day, 10, self.now)
        self.assertEqual(read, GeminiQuotaDecision(False, "blocked", future, 0))
        self.assertEqual(self.denied_reservation(state), read)
        expired = self.state(99, self.now, old_day)
        self.assertEqual(self.repo._availability(expired, self.day, 10, self.now),
                         GeminiQuotaDecision(True, reserved_requests=0))

    def test_denied_model_reservation_rolls_back_project_increment(self):
        deadline = self.now + timedelta(seconds=30)
        denied = GeminiQuotaDecision(False, "blocked", deadline, 2)
        with patch.object(self.repo, "_reserve_project_capacity",
                          return_value=GeminiQuotaDecision(True, reserved_requests=4)) as project, \
             patch.object(self.repo, "_reserve_capacity", return_value=denied) as model:
            self.assertEqual(self.repo.reserve_request(
                quota_scope="synthetic-scope", model="gemini-a", rpd=10,
                project_rpd=100, now=self.now
            ), denied)
            project.assert_called_once()
            model.assert_called_once()
            self.session.rollback.assert_called_once()
            self.session.commit.assert_not_called()

    def test_blocked_project_short_circuits_model_reservation(self):
        deadline = self.now + timedelta(seconds=30)
        self.session.get.return_value = self.state(2, deadline, self.day - timedelta(days=1))
        with patch.object(self.repo, "_reserve_capacity") as model:
            result = self.repo.reserve_request(
                quota_scope="synthetic-scope", model="gemini-a", rpd=10,
                project_rpd=100, now=self.now
            )
            self.assertEqual(result.reason, "project_rpd_exhausted")
            self.assertEqual(result.available_at, deadline)
            model.assert_not_called()

    def test_delegate_cache_isolates_tenant_and_reuses_same_tenant(self):
        settings = SimpleNamespace(
            GEMINI_MODEL="gemini-a",
            GEMINI_PROJECT_QUOTA_SCOPE="synthetic-scope",
            gemini_project_daily_request_limit=100,
            GEMINI_TIMEOUT_SECONDS=10,
            gemini_model_pool=("gemini-a",),
            gemini_model_limits={"gemini-a": GeminiModelLimit(10, 100000, 100)},
            GEMINI_MODEL_COOLDOWN_SECONDS=60,
        )
        factory = Mock(side_effect=lambda *args, **kwargs: object())
        sessions = Mock(side_effect=AssertionError("DB access forbidden"))
        runtime = RuntimeCreativeGeminiProvider(settings, sessions, provider_factory=factory)
        credential = CreativeGeminiCredential("synthetic-only", "a" * 64, "synthetic", "only")
        first = runtime._delegate_for("tenant-a", credential)
        self.assertIs(first, runtime._delegate_for("tenant-a", credential))
        second = runtime._delegate_for("tenant-b", credential)
        self.assertIsNot(first, second)
        self.assertEqual(factory.call_count, 2)
        scopes = [call.kwargs["quota_coordinator"].quota_scope for call in factory.call_args_list]
        self.assertEqual(scopes, ["synthetic-scope:tenant-a:" + "a" * 64,
                                  "synthetic-scope:tenant-b:" + "a" * 64])
        sessions.assert_not_called()


class FakeSharedQuota:
    """Only an in-memory test double; independent of SQL repository tests."""
    def __init__(self):
        self.blocked = {}
        self.reservations = []
        self.blocks = []

    def reserve_request(self, *, model, rpd, now):
        deadline = self.blocked.get(model)
        if deadline is not None and deadline > now:
            return GeminiModelUnavailable(model, "blocked", deadline)
        self.reservations.append(model)
        return None

    def block_until(self, *, model, retry_at):
        self.blocked[model] = max(self.blocked.get(model, retry_at), retry_at)
        self.blocks.append((model, retry_at))


class ProviderFallbackTest(DatabaseFreeTest):
    # Inherit the DB guards, but do not repeat repository cases.
    def input(self):
        return AiMetadataAnalysisInput(
            tenant_id="tenant-a", asset_id="synthetic", prompt="describe",
            image_bytes=b"synthetic-image", image_mime_type="image/png",
            metadata_profile="test", metadata_profile_version="1",
        )

    def test_fallback_success_persists_cooldown_before_other_worker_starts(self):
        for status in (429, 503):
            with self.subTest(status=status):
                quota = FakeSharedQuota()
                seen = []
                now = self.now
                async def response(request):
                    model = request.url.path.split("/")[-1].split(":")[0]
                    seen.append(model)
                    if model == "gemini-a":
                        return httpx.Response(status, headers={"retry-after": "30"},
                                              json={"error": {"message": "requests per minute"}})
                    return httpx.Response(200, json={"candidates": [
                        {"content": {"parts": [{"text": '{"subject":"cat"}'}]}}
                    ]})

                def provider():
                    return GeminiAiMetadataProvider(
                        "synthetic-only", model="gemini-a",
                        model_pool=("gemini-a", "gemini-b"),
                        model_limits={m: GeminiModelLimit(10, 100000, 100) for m in ("gemini-a", "gemini-b")},
                        clock=lambda: 0.0, now=lambda: now,
                        quota_coordinator=quota, transport=httpx.MockTransport(response),
                    )

                async def run():
                    first = await provider().analyze_single(self.input())
                    second = await provider().analyze_single(self.input())
                    self.assertEqual(first.model, "gemini-b")
                    self.assertEqual(second.model, "gemini-b")
                asyncio.run(run())
                self.assertEqual(seen, ["gemini-a", "gemini-b", "gemini-b"])
                self.assertEqual(quota.reservations, seen)
                self.assertEqual(quota.blocks, [("gemini-a", now + timedelta(seconds=30))])

    def test_local_rpm_skip_does_not_create_shared_cooldown(self):
        quota = FakeSharedQuota()
        calls = []
        async def response(request):
            calls.append(request.url.path)
            return httpx.Response(200, json={"candidates": [
                {"content": {"parts": [{"text": '{"subject":"cat"}'}]}}
            ]})
        runtime = GeminiAiMetadataProvider(
            "synthetic-only", model="gemini-a",
            model_limits={"gemini-a": GeminiModelLimit(1, 100000, 100)},
            clock=lambda: 0.0, now=lambda: self.now,
            quota_coordinator=quota, transport=httpx.MockTransport(response),
        )
        async def run():
            await runtime.analyze_single(self.input())
            with self.assertRaises(GeminiPoolTemporarilyUnavailable) as raised:
                await runtime.analyze_single(self.input())
            self.assertEqual(raised.exception.attempted_models, ())
            self.assertEqual(raised.exception.reasons_by_model["gemini-a"].reason, "rpm_exhausted")
        asyncio.run(run())
        self.assertEqual(len(calls), 1)
        self.assertEqual(quota.blocks, [])


# Avoid inherited duplicate repository tests: use a suite of the six
# repository/cache cases plus the two actual provider cases.
if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(DatabaseFreeTest)
    for name in (
        "test_fallback_success_persists_cooldown_before_other_worker_starts",
        "test_local_rpm_skip_does_not_create_shared_cooldown",
    ):
        suite.addTest(ProviderFallbackTest(name))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(not result.wasSuccessful())
