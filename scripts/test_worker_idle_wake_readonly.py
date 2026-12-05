"""Deterministic wake coalescing checks: no database, threads or extra deps."""
import ast
import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Exercise this standalone stdlib helper without importing the repository
# package, whose __init__ requires the full SQLAlchemy runtime.
spec = importlib.util.spec_from_file_location(
    "cam_idle_wake_unit", ROOT / "apps/api/app/modules/processing/idle_wake.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
wait_after_empty_claim = module.wait_after_empty_claim


class FakeClock:
    def __init__(self):
        self.elapsed = 0.0


class FakeEvent:
    def __init__(self, clock, at=None):
        self.clock = clock
        self.at = at
        self.waits = []
        self.clears = 0

    def wait(self, timeout):
        self.waits.append(timeout)
        if self.at is not None and self.at <= self.clock.elapsed + timeout:
            self.clock.elapsed = max(self.clock.elapsed, self.at)
            return True
        self.clock.elapsed += timeout
        return False

    def clear(self):
        self.clears += 1
        self.at = None


class IdleWakeTest(unittest.TestCase):
    def invoke(self, at=None, stop=None, delay=35, floor=2):
        clock = FakeClock()
        shutdown, wake = FakeEvent(clock, stop), FakeEvent(clock, at)
        wait_after_empty_claim(shutdown, wake, delay_seconds=delay, minimum_seconds=floor)
        return clock, shutdown, wake

    def test_already_set_hint_waits_minimum(self):
        clock, _, wake = self.invoke(at=0)
        self.assertEqual(clock.elapsed, 2)
        self.assertEqual(wake.clears, 1)

    def test_hint_during_floor_is_coalesced(self):
        clock, _, wake = self.invoke(at=0.1)
        self.assertEqual(clock.elapsed, 2)
        self.assertEqual(wake.clears, 1)

    def test_late_hint_wakes_immediately(self):
        clock, _, _ = self.invoke(at=4)
        self.assertEqual(clock.elapsed, 4)

    def test_no_hint_keeps_existing_deadline(self):
        clock, _, _ = self.invoke()
        self.assertEqual(clock.elapsed, 35)

    def test_floor_cannot_extend_deadline(self):
        clock, _, wake = self.invoke(at=0, delay=1, floor=2)
        self.assertEqual(clock.elapsed, 1)
        self.assertEqual(wake.waits, [])

    def test_shutdown_interrupts_floor(self):
        clock, _, wake = self.invoke(at=0, stop=0.5)
        self.assertEqual(clock.elapsed, 0.5)
        self.assertEqual(wake.waits, [])
        self.assertEqual(wake.clears, 0)

    def test_shutdown_already_set(self):
        clock, _, wake = self.invoke(stop=0)
        self.assertEqual(clock.elapsed, 0)
        self.assertEqual(wake.waits, [])

    def test_zero_timeout(self):
        clock, _, _ = self.invoke(delay=0, floor=0)
        self.assertEqual(clock.elapsed, 0)

    def test_invalid_intervals(self):
        for delay, floor in [(-1, 2), (2, -1)]:
            with self.assertRaises(ValueError):
                self.invoke(delay=delay, floor=floor)

    def test_continuous_hint_rate_bound(self):
        clock = FakeClock()
        shutdown, wake = FakeEvent(clock), FakeEvent(clock)
        for _ in range(60):
            wake.at = clock.elapsed
            wait_after_empty_claim(shutdown, wake, delay_seconds=35, minimum_seconds=2)
        self.assertEqual(clock.elapsed, 120)
        self.assertEqual(wake.clears, 60)

    def test_runtime_wires_floor_to_empty_notification_path(self):
        tree = ast.parse((ROOT/"apps/api/app/modules/processing/runtime.py").read_text())
        run = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name=="run_forever")
        claim = next(n for n in ast.walk(run) if isinstance(n, ast.If)
                     and ast.unparse(n.test)=="self._claim_and_start()")
        calls = [n for n in ast.walk(ast.Module(body=claim.orelse, type_ignores=[]))
                 if isinstance(n, ast.Call) and ast.unparse(n.func)=="wait_after_empty_claim"]
        self.assertEqual(len(calls), 1)
        self.assertEqual({k.arg:ast.unparse(k.value) for k in calls[0].keywords},
                         {"delay_seconds":"delay + idle_skew", "minimum_seconds":"self.config.idle_poll_seconds"})
        self.assertFalse(any(isinstance(n, ast.Call) and ast.unparse(n.func)=="wait_after_empty_claim"
                             for n in ast.walk(ast.Module(body=claim.body,type_ignores=[]))))


if __name__ == "__main__":
    unittest.main()
