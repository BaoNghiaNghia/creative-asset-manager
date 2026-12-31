"""No provider access. Use a local wrapper and child that share an advisory lock."""
import asyncio
import fcntl
import os
import subprocess
import sys
import time
from unittest.mock import AsyncMock, patch

import pytest

from app.operations import jenca_batch as batch, jenca_supervisor as service
from app.operations.jenca_codex import run_codex


def test_timeout_stops_wrapper_and_child(tmp_path):
    # The wrapper passes its locked descriptor to the child. If only the
    # wrapper dies the lock stays busy until the child's 15s watchdog expires.
    wrapper = """
import fcntl, os, subprocess, sys, time
f = open('child.lock', 'w')
fcntl.flock(f, fcntl.LOCK_EX)
child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(15)'],
                         pass_fds=(f.fileno(),))
with open('started', 'w') as out:
    out.write(str(os.getpgrp()))
time.sleep(15)
"""
    with pytest.raises(subprocess.TimeoutExpired) as error:
        run_codex([sys.executable, "-c", wrapper], env={}, cwd=tmp_path, timeout=1.5)
    assert error.value.cmd == "codex"
    assert int(tmp_path.joinpath("started").read_text()) != os.getpgrp()
    with tmp_path.joinpath("child.lock").open("r") as f:
        until = time.monotonic() + 2
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= until:
                    pytest.fail("Codex child survived")
                time.sleep(0.025)


def test_passes_only_explicit_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("CAM_TEST_SENTINEL", "private")
    result = run_codex([sys.executable, "-c",
        "import sys,os;sys.exit(7 if 'CAM_TEST_SENTINEL' not in os.environ else 2)"],
        env={}, cwd=tmp_path, timeout=5)
    assert result.returncode == 7
    assert result.stdout is result.stderr is None


def test_monitor_disabled_cannot_launch():
    with patch.object(batch.control, "monitor_enabled", return_value=False), \
            patch.object(batch, "supervise", new_callable=AsyncMock) as start:
        asyncio.run(service.serve())
        start.assert_not_awaited()


def test_one_supervisor_only(tmp_path):
    with patch.object(batch.control, "monitor_enabled", return_value=True), \
            patch.object(batch, "folder", return_value=tmp_path), \
            patch.object(batch, "supervise", new_callable=AsyncMock) as start:
        with tmp_path.joinpath("supervisor.lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with pytest.raises(BlockingIOError):
                asyncio.run(service.serve())
            start.assert_not_awaited()
        asyncio.run(service.serve())
        start.assert_awaited_once()


def test_drain_does_not_terminate_or_restart_running_step(tmp_path):
    async def check():
        stop = asyncio.Event()
        async def finish():
            stop.set()
            return 0
        child = AsyncMock()
        child.wait.side_effect = finish
        tmp_path.joinpath(batch.APPROVAL).touch()
        with patch.object(batch, "folder", return_value=tmp_path), \
                patch.object(batch.asyncio, "create_subprocess_exec", return_value=child) as spawn:
            await asyncio.wait_for(batch.supervise(stop), 2)
            spawn.assert_awaited_once()
            child.terminate.assert_not_called()
    asyncio.run(check())


def test_no_grant_no_child(tmp_path):
    async def check():
        stop = asyncio.Event()
        with patch.object(batch, "folder", return_value=tmp_path), \
                patch.object(batch.asyncio, "create_subprocess_exec") as spawn:
            asyncio.get_running_loop().call_soon(stop.set)
            await asyncio.wait_for(batch.supervise(stop), 2)
            spawn.assert_not_called()
    asyncio.run(check())


def test_api_keeps_only_connection_monitor():
    from app import main
    from fastapi.testclient import TestClient
    with patch.object(main, "init_database"), patch.object(main, "dispose_database"), \
            patch.object(main.SHADOW_SEARCH, "start"), \
            patch.object(main.SHADOW_SEARCH, "shutdown", new_callable=AsyncMock), \
            patch.object(main, "_periodic_etsy_system_logs", new_callable=AsyncMock), \
            patch.object(batch.control, "monitor_enabled", return_value=True), \
            patch.object(batch.control, "monitor", new_callable=AsyncMock) as monitor, \
            patch.object(batch, "supervise", new_callable=AsyncMock) as start:
        with TestClient(main.create_app()) as client:
            assert client.get("/live").status_code == 200
        monitor.assert_awaited_once()
        start.assert_not_called()
