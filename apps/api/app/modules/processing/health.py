from __future__ import annotations

import json
import math
import threading
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


POLL_LATENCY_WINDOW = 256


def _latency_summary(samples: deque[float], total: int) -> dict[str, int | float | None]:
    ordered = sorted(samples)
    n = len(ordered)
    return {
        "total": total,
        "samples": n,
        "p50_ms": round(ordered[math.ceil(n * 0.50) - 1], 2) if n else None,
        "p95_ms": round(ordered[math.ceil(n * 0.95) - 1], 2) if n else None,
        "max_ms": round(ordered[-1], 2) if n else None,
    }


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True, slots=True)
class WorkerHealthSnapshot:
    live: bool
    ready: bool
    draining: bool
    worker_id: str
    active_jobs: int
    database_available: bool
    last_poll_at: str | None
    last_successful_claim_at: str | None
    poll_latency: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {
            "live": self.live,
            "ready": self.ready,
            "draining": self.draining,
            "worker_id": self.worker_id,
            "active_jobs": self.active_jobs,
            "database_available": self.database_available,
            "last_poll_at": self.last_poll_at,
            "last_successful_claim_at": self.last_successful_claim_at,
            "poll_latency": self.poll_latency,
        }


class WorkerHealthState:
    def __init__(self, worker_id: str):
        self.worker_id = worker_id
        self._lock = threading.Lock()
        self._live = True
        self._startup_complete = False
        self._enabled = False
        self._draining = False
        self._database_available = False
        self._active_jobs = 0
        self._last_poll_at: str | None = None
        self._last_successful_claim_at: str | None = None
        self._poll_latency = {key: deque(maxlen=POLL_LATENCY_WINDOW) for key in ("claimed", "empty", "error")}
        self._poll_totals = dict.fromkeys(self._poll_latency, 0)

    def startup_complete(self, *, enabled: bool, database_available: bool = True) -> None:
        with self._lock:
            self._startup_complete = True
            self._enabled = enabled
            self._database_available = database_available

    def set_database_available(self, available: bool) -> None:
        with self._lock:
            self._database_available = available

    def record_poll(self, *, claimed: bool, duration_ms: float | None = None) -> None:
        now = _utc_iso()
        with self._lock:
            self._last_poll_at = now
            if claimed:
                self._last_successful_claim_at = now
            self._record_poll_latency("claimed" if claimed else "empty", duration_ms)

    def record_poll_error(self, *, duration_ms: float) -> None:
        with self._lock:
            self._record_poll_latency("error", duration_ms)

    def _record_poll_latency(self, outcome: str, duration_ms: float | None) -> None:
        # Called under _lock; no SQL, job identifiers or payloads are retained.
        if duration_ms is None or not math.isfinite(duration_ms) or duration_ms < 0:
            return
        self._poll_totals[outcome] += 1
        self._poll_latency[outcome].append(duration_ms)

    def set_active_jobs(self, count: int) -> None:
        with self._lock:
            self._active_jobs = max(0, count)

    def start_draining(self) -> None:
        with self._lock:
            self._draining = True

    def stop(self) -> None:
        with self._lock:
            self._live = False
            self._draining = True

    def snapshot(self) -> WorkerHealthSnapshot:
        with self._lock:
            ready = (
                self._live
                and self._startup_complete
                and self._enabled
                and self._database_available
                and not self._draining
            )
            return WorkerHealthSnapshot(
                live=self._live,
                ready=ready,
                draining=self._draining,
                worker_id=self.worker_id,
                active_jobs=self._active_jobs,
                database_available=self._database_available,
                last_poll_at=self._last_poll_at,
                last_successful_claim_at=self._last_successful_claim_at,
                poll_latency={
                    "window_per_outcome": POLL_LATENCY_WINDOW,
                    **{key: _latency_summary(samples, self._poll_totals[key])
                       for key, samples in self._poll_latency.items()},
                },
            )


class WorkerHealthServer:
    def __init__(self, state: WorkerHealthState, host: str, port: int):
        self.state = state
        self._server = ThreadingHTTPServer((host, port), self._handler_type())
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name="worker-health",
            daemon=True,
        )

    def _handler_type(self):
        state = self.state

        class HealthHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                snapshot = state.snapshot()
                if self.path == "/live":
                    status = 200 if snapshot.live else 503
                    body = {"live": snapshot.live}
                elif self.path == "/ready":
                    status = 200 if snapshot.ready else 503
                    body = {"ready": snapshot.ready, "draining": snapshot.draining}
                elif self.path == "/health":
                    status = 200
                    body = snapshot.as_dict()
                else:
                    status = 404
                    body = {"detail": "Not found"}
                encoded = json.dumps(body, separators=(",", ":")).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

            def log_message(self, _format: str, *_args: object) -> None:
                return

        return HealthHandler

    @property
    def address(self) -> tuple[str, int]:
        host, port = self._server.server_address[:2]
        return str(host), int(port)

    def start(self) -> None:
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2)
