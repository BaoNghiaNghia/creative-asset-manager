"""In-memory guards for worker poll telemetry; no database or services."""
import unittest

from app.modules.processing.health import POLL_LATENCY_WINDOW, WorkerHealthState


class WorkerPollLatencyTest(unittest.TestCase):
    def test_empty_windows(self):
        state = WorkerHealthState("worker")
        metrics = state.snapshot().as_dict()["poll_latency"]
        self.assertEqual(metrics["window_per_outcome"], POLL_LATENCY_WINDOW)
        for key in ("claimed", "empty", "error"):
            self.assertEqual(metrics[key], {
                "total": 0, "samples": 0, "p50_ms": None,
                "p95_ms": None, "max_ms": None,
            })

    def test_outcomes_and_percentiles(self):
        state = WorkerHealthState("worker")
        state.startup_complete(enabled=True)
        for n in range(1, 101):
            state.record_poll(claimed=True, duration_ms=n)
        for n in (10, 20, 30, 40):
            state.record_poll(claimed=False, duration_ms=n)
        before = state.snapshot()
        state.record_poll_error(duration_ms=900)
        after = state.snapshot()
        self.assertEqual(after.last_poll_at, before.last_poll_at)
        self.assertEqual(after.last_successful_claim_at, before.last_successful_claim_at)
        self.assertTrue(after.ready)
        self.assertEqual(after.poll_latency["claimed"]["p50_ms"], 50)
        self.assertEqual(after.poll_latency["claimed"]["p95_ms"], 95)
        self.assertEqual(after.poll_latency["empty"]["p95_ms"], 40)
        self.assertEqual(after.poll_latency["error"]["p95_ms"], 900)

    def test_bounded_window_and_invalid_values(self):
        state = WorkerHealthState("worker")
        for n in range(POLL_LATENCY_WINDOW + 20):
            state.record_poll(claimed=False, duration_ms=n)
        for n in (-1, float("inf"), float("nan"), None):
            state.record_poll(claimed=False, duration_ms=n)
        metrics = state.snapshot().poll_latency["empty"]
        self.assertEqual(metrics["total"], POLL_LATENCY_WINDOW + 20)
        self.assertEqual(metrics["samples"], POLL_LATENCY_WINDOW)
        self.assertEqual(metrics["max_ms"], POLL_LATENCY_WINDOW + 19)
        self.assertEqual(metrics["p50_ms"], 147)
        self.assertEqual(metrics["p95_ms"], 263)

    def test_runtime_records_real_elapsed_time_for_each_outcome(self):
        from contextlib import nullcontext
        from threading import Event, Lock
        from types import SimpleNamespace
        from unittest.mock import Mock, patch

        from app.modules.processing.model import ProcessingJobModel  # noqa: F401
        from app.modules.processing.runtime import WorkerRuntime

        for outcome in ("empty", "claimed", "error"):
            with self.subTest(outcome=outcome):
                health = WorkerHealthState("worker")
                health.startup_complete(enabled=True)
                worker = SimpleNamespace(
                    shutdown_requested=Event(), health=health,
                    dependencies=SimpleNamespace(
                        session_factory=lambda: nullcontext(object()), settings=None,
                    ),
                    config=SimpleNamespace(
                        worker_id="worker", worker_role="image",
                        allowed_job_types=("asset_store",), borrowed_job_types=(),
                        source_download_fairness_every=5, lease_seconds=60,
                        enforce_tenant_policy=True,
                    ),
                    _claims_since_source_download=0, _active_lock=Lock(),
                    _snapshot=Mock(return_value=SimpleNamespace(id="job")),
                    _log=Mock(), _job_log=Mock(),
                )
                with (
                    patch("app.modules.processing.runtime.ProcessingRepository"),
                    patch("app.modules.processing.runtime.ProcessingJobService") as service,
                    patch("app.modules.processing.runtime._ActiveExecution"),
                    patch("app.modules.processing.runtime.time.monotonic", side_effect=(10.0, 10.25)),
                ):
                    claim = service.return_value.claim_next
                    if outcome == "error":
                        claim.side_effect = RuntimeError("simulated")
                    else:
                        claim.return_value = SimpleNamespace(job_type="asset_store") if outcome == "claimed" else None
                    result = WorkerRuntime._claim_and_start(worker)
                self.assertEqual(result, outcome == "claimed")
                metrics = health.snapshot().poll_latency
                self.assertEqual(metrics[outcome]["samples"], 1)
                self.assertEqual(metrics[outcome]["p95_ms"], 250)
                self.assertEqual(sum(metrics[key]["total"] for key in ("empty", "claimed", "error")), 1)


if __name__ == "__main__":
    unittest.main()
