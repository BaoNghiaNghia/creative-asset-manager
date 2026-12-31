"""Manage only the private process group of one Jenca Codex invocation."""
import os
import signal
import subprocess


def run_codex(argv, *, env, cwd, timeout):
    # The configured CLI can be a Node wrapper around the native executable.
    # subprocess.run(timeout=...) kills only the wrapper, leaking the editor.
    with subprocess.Popen(
        argv, cwd=cwd, env=env, start_new_session=True,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    ) as process:
        try:
            code = process.wait(timeout=timeout)
        except BaseException as exc:
            # wait(timeout) has not reaped the leader. Never signal a shared
            # group or locate a process by name (other accounts may be active).
            if process.returncode is None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()
            if isinstance(exc, subprocess.TimeoutExpired):
                raise subprocess.TimeoutExpired("codex", timeout) from None
            raise
    return subprocess.CompletedProcess("codex", code)
