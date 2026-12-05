"""Exercise the actual WorkerRuntime loop with mock listener and clock.

No database, provider calls, sockets, filesystem fixtures, or real waiting.
Run normally in the existing reviewed CAM interpreter with offline settings.
The explicit --source-only mode executes just the checked-out config and
run_forever method with standard-library dependencies and mocked boundaries.
It is not a substitute for importing the complete production runtime.
"""
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch
import logging
import sys
import unittest


def source_only_runtime():
    import ast
    from dataclasses import dataclass
    from pathlib import Path
    import runpy
    from types import ModuleType
    import zlib

    processing = Path(__file__).resolve().parents[1] / "apps/api/app/modules/processing"
    runtime_path = processing / "runtime.py"
    tree = ast.parse(runtime_path.read_text(), filename=str(runtime_path))
    config = next(n for n in tree.body
                  if isinstance(n, ast.ClassDef) and n.name == "WorkerRuntimeConfig")
    worker = next(n for n in tree.body
                  if isinstance(n, ast.ClassDef) and n.name == "WorkerRuntime")
    run = next(n for n in worker.body
               if isinstance(n, ast.FunctionDef) and n.name == "run_forever")
    roles_tree = ast.parse((processing / "worker_roles.py").read_text())
    roles = next(n.value for n in roles_tree.body if isinstance(n, ast.Assign)
                 and any(isinstance(t, ast.Name) and t.id == "WORKER_ROLES"
                         for t in n.targets))
    module = ModuleType("_cam_source_only_worker_runtime")
    sys.modules[module.__name__] = module
    module.__dict__.update(
        dataclass=dataclass, logging=logging, zlib=zlib,
        WORKER_ROLES=ast.literal_eval(roles), QueueWakeListener=None,
        wait_after_empty_claim=runpy.run_path(str(processing / "idle_wake.py"))[
            "wait_after_empty_claim"],
    )
    exec(compile(ast.Module(body=[config, run], type_ignores=[]),
                 str(runtime_path), "exec"), module.__dict__)
    module.WorkerRuntime = NS(run_forever=module.run_forever)
    return module


if "--source-only" in sys.argv:
    sys.argv.remove("--source-only")
    print("SOURCE_ONLY: exact config and run_forever; full runtime import NOT_RUN",
          file=sys.stderr)
    runtime_module = source_only_runtime()
else:
    from app.modules.processing import runtime as runtime_module


class Clock:
    def __init__(self):
        self.now = 0.0


class Event:
    def __init__(self, clock):
        self.clock = clock
        self.flag = False
        self.waits = []
        self.clears = 0

    def set(self):
        self.flag = True

    def is_set(self):
        return self.flag

    def wait(self, timeout):
        self.waits.append(timeout)
        if self.flag:
            return True
        self.clock.now += timeout
        return False

    def clear(self):
        self.clears += 1
        self.flag = False


class RuntimeIdleWakeTest(unittest.TestCase):
    def exercise(self, *, role="video-heavy", connected=True, notify=True,
                 outcomes=(False, False, False), stop_after=3, startup_failure=False,
                 wake=True):
        clock = Clock()
        shutdown, event = Event(clock), Event(clock)
        listener = Mock(connected=connected)
        if startup_failure:
            listener.start.side_effect = RuntimeError("offline")
        claim_times = []
        outcomes = iter(outcomes)
        config = runtime_module.WorkerRuntimeConfig(
            worker_id="cam-wake-runtime-check", worker_role=role, enabled=True,
            allowed_job_types=("video_analyze",) if role=="video-heavy" else ("asset_analyze",),
            notify_enabled=notify, idle_poll_seconds=2.0,
        )

        def claim():
            claim_times.append(clock.now)
            if len(claim_times)>stop_after:
                shutdown.set()
                return True
            if wake:
                event.set()
            return next(outcomes)

        worker = NS(config=config, dependencies=NS(settings=NS(
            DATABASE_URL="postgresql://offline@127.0.0.1:1/offline_no_database")),
            shutdown_requested=shutdown, _queue_wake=event, _notify_listener=None,
            _get_active=Mock(return_value=None), _claim_and_start=Mock(side_effect=claim),
            start=Mock(), _drain=Mock(), close=Mock(), _log=Mock(),
            logger=logging.getLogger("test.cam.wake"))
        with patch.object(runtime_module, "QueueWakeListener", return_value=listener) as factory, \
             patch.object(runtime_module.zlib, "crc32", return_value=0):
            runtime_module.WorkerRuntime.run_forever(worker)
        worker.start.assert_called_once()
        worker._drain.assert_called_once()
        worker.close.assert_called_once()
        return NS(times=claim_times, shutdown=shutdown, event=event, listener=listener,
                  factory=factory, worker=worker)

    def test_connected_continuous_wakes_keep_two_second_floor(self):
        r = self.exercise()
        self.assertEqual(r.times, [0,2,4,6])
        self.assertEqual(r.event.clears,3)
        r.factory.assert_called_once()
        r.listener.start.assert_called_once()

    def test_connected_no_wakeup_preserves_dedicated_idle_deadline(self):
        r = self.exercise(wake=False)
        self.assertEqual(r.times,[0,2,6,41])
        self.assertEqual(r.event.clears,3)

    def test_interactive_no_wakeup_preserves_shorter_idle_deadline(self):
        r = self.exercise(role="image",wake=False)
        self.assertEqual(r.times,[0,2,6,19])

    def test_disconnected_listener_uses_existing_backoff(self):
        r = self.exercise(connected=False)
        self.assertEqual(r.times,[0,2,6,14])
        self.assertEqual(r.event.waits,[])

    def test_disabled_listener_uses_existing_backoff(self):
        r = self.exercise(notify=False)
        self.assertEqual(r.times,[0,2,6,14])
        r.factory.assert_not_called()

    def test_failed_listener_start_uses_existing_backoff(self):
        r = self.exercise(startup_failure=True)
        self.assertEqual(r.times,[0,2,6,14])
        self.assertIsNone(r.worker._notify_listener)
        r.worker._log.assert_called_once_with(
            logging.WARNING,"worker_claim_notify_startup_fallback",
            error_code="RuntimeError")

    def test_claim_success_skips_idle_delay_and_resets_streak(self):
        r = self.exercise(outcomes=(False,True,False),wake=False)
        self.assertEqual(r.times,[0,2,2,4])

    def test_connected_listener_accepts_exact_role_types(self):
        r=self.exercise()
        self.assertEqual(r.factory.call_args.kwargs["accepted_job_types"],("video_analyze",))
        self.assertIs(r.factory.call_args.kwargs["wake_event"],r.event)


if __name__=="__main__":
    unittest.main()
