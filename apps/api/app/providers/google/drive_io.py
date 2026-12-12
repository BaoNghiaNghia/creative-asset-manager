"""Shared, bounded Drive write admission on a single CAM host."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import random
import stat
import time
import uuid
from contextlib import asynccontextmanager
from functools import wraps
from pathlib import Path

import fcntl
import httpx

from app.domain.providers.contracts import StorageProviderError

MAX_SLOTS = 6
INITIAL_SLOTS = 3
WAIT_SECONDS = 30.0
MAX_WAITERS = 256


def directory():
    if os.getenv("CAM_DRIVE_IO_ENABLED", "1") == "0":
        return None
    root = os.getenv("CAM_DRIVE_IO_STATE_DIRECTORY")
    if not root:
        state = os.getenv("STATE_DIRECTORY")
        if not state:
            return None
        root = str(Path(state.split(":")[0]) / "drive-io-v2")
    path = Path(root)
    try:
        if not path.is_absolute() or path.is_symlink():
            raise OSError("invalid state directory")
        path.mkdir(mode=0o700, exist_ok=True)
        st = path.stat()
        if st.st_uid != os.geteuid() or not stat.S_ISDIR(st.st_mode) or st.st_mode & 0o077:
            raise OSError("insecure state directory")
    except OSError as exc:
        raise StorageProviderError("Drive admission state unavailable", retryable=True,
                                   code="drive_admission_unavailable") from exc
    return path


def _try_lock(path):
    try:
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    except OSError as exc:
        raise StorageProviderError("Drive admission lock unavailable", retryable=True, code="drive_admission_unavailable") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o077:
            raise OSError("insecure lock")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            return None
        return fd
    except OSError as exc:
        os.close(fd)
        raise StorageProviderError("Drive admission lock unavailable", retryable=True, code="drive_admission_unavailable") from exc
    except BaseException:
        os.close(fd)
        raise


async def _lock_until(path, deadline):
    while True:
        fd = _try_lock(path)
        if fd is not None:
            return fd
        if time.monotonic() >= deadline:
            raise StorageProviderError("Drive admission busy; retry same bytes",
                                       retryable=True, code="drive_admission_busy")
        await asyncio.sleep(random.uniform(0.04, 0.12))


@asynccontextmanager
async def identity_lock(namespace, identity):
    root = directory()
    if root is None:
        yield
        return
    stripe = int(hashlib.sha256(identity.encode()).hexdigest()[:8], 16) % 256
    fd = await _lock_until(root / f"{namespace}-{stripe}.lock",
                           time.monotonic() + WAIT_SECONDS)
    try:
        yield
    finally:
        os.close(fd)


def _state(root):
    s = dict(limit=INITIAL_SLOTS, until=0.0, successes=0, ok=0,
             transient=0, permanent=0, changed=0.0)
    try:
        raw = json.loads((root / "health.json").read_text())
        if isinstance(raw, dict):
            s.update({k: raw[k] for k in s if isinstance(raw.get(k), (int, float))})
    except (FileNotFoundError, ValueError):
        pass
    s["limit"] = max(1, min(MAX_SLOTS, int(s["limit"])))
    return s


async def record(outcome):
    root = directory()
    if root is None:
        return
    fd = await _lock_until(root / "health.lock", time.monotonic() + 3)
    try:
        s = _state(root)
        now = time.time()
        if outcome == "transient":
            s["transient"] += 1
            s["successes"] = 0
            if now >= s["until"]:
                s["limit"] = max(1, s["limit"] // 2)
                s["until"] = now + random.uniform(2, 5)
                s["changed"] = now
        elif outcome == "ok":
            s["ok"] += 1
            s["successes"] += 1
            if s["successes"] >= 30 and now - s["changed"] >= 60:
                s["limit"] = min(MAX_SLOTS, s["limit"] + 1)
                s["successes"] = 0
                s["changed"] = now
        else:
            s["permanent"] += 1
        temp = root / f".health-{os.getpid()}.tmp"
        temp.write_text(json.dumps(s, separators=(",", ":")))
        os.chmod(temp, 0o600)
        os.replace(temp, root / "health.json")
    finally:
        os.close(fd)


def _queue_tickets(root):
    return sorted(root.glob("wait-*.lock"))


def _live_tickets(root, own=None):
    live = []
    for path in _queue_tickets(root):
        if path == own:
            live.append(path)
            continue
        probe = _try_lock(path)
        if probe is None:
            live.append(path)
        else:
            # A cancelled/crashed waiter left no live lock. No job data here.
            try:
                path.unlink(missing_ok=True)
            finally:
                os.close(probe)
    return live


def _available_slots(root):
    free = []
    for index in range(MAX_SLOTS):
        probe = _try_lock(root / f"upload-{index}.lock")
        if probe is not None:
            free.append((index, probe))
    return free


@asynccontextmanager
async def upload_slot(*, large=False):
    root = directory()
    if root is None:
        yield
        return
    deadline = time.monotonic() + WAIT_SECONDS
    ticket = None
    ticket_fd = fd = lane_fd = None
    try:
        gate = await _lock_until(root / "admission.lock", deadline)
        try:
            if len(_live_tickets(root)) >= MAX_WAITERS:
                raise StorageProviderError("Drive admission queue full; retry same bytes",
                                           retryable=True, code="drive_admission_busy")
            lane = "large" if large else "small"
            ticket = root / f"wait-{time.monotonic_ns():020d}-{uuid.uuid4().hex}-{lane}.lock"
            ticket_fd = _try_lock(ticket)
            if ticket_fd is None:
                raise StorageProviderError("Drive admission ticket unavailable", retryable=True)
        finally:
            os.close(gate)
        while fd is None:
            gate = await _lock_until(root / "admission.lock", deadline)
            try:
                waiting = _live_tickets(root, ticket)
                s = _state(root)
                # Keep one slot available for short writes when limit > 1.
                # Eligible tickets retain FIFO order, including global FIFO
                # when adaptive throttling reduces capacity to one.
                active_large = sum(_held(root / f"large-{i}.lock") for i in range(MAX_SLOTS))
                def eligible(path, limit):
                    return (not path.name.endswith("-large.lock") or
                            active_large < max(1, limit - 1))
                first = next((path for path in waiting if eligible(path, s["limit"])), None)
                if first == ticket and time.time() >= s["until"]:
                    free = _available_slots(root)
                    try:
                        latest = _state(root)
                        if (MAX_SLOTS-len(free) < latest["limit"] and free and
                                eligible(ticket, latest["limit"]) and time.time() >= latest["until"]):
                            index, candidate_fd = free[0]
                            if large:
                                lane_fd = _try_lock(root / f"large-{index}.lock")
                            if not large or lane_fd is not None:
                                _, fd = free.pop(0)
                                ticket.unlink(missing_ok=True)
                    finally:
                        for _, unused in free:
                            os.close(unused)
            finally:
                os.close(gate)
            if fd is None:
                if time.monotonic() >= deadline:
                    raise StorageProviderError("Drive writers busy; retry same bytes",
                                               retryable=True, code="drive_admission_busy")
                await asyncio.sleep(random.uniform(0.06, 0.15))
        yield
    finally:
        if ticket is not None:
            ticket.unlink(missing_ok=True)
        if ticket_fd is not None:
            os.close(ticket_fd)
        if lane_fd is not None:
            os.close(lane_fd)
        if fd is not None:
            os.close(fd)


def _held(path):
    # Read-only diagnostics; do not create files or expose identities.
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            return False
        except BlockingIOError:
            return True
    finally:
        os.close(fd)


_journal_health_cache = {}


def journal_health(root):
    """Bounded aggregate diagnostics; never return file IDs, hashes or sessions."""
    now = time.monotonic()
    cached = _journal_health_cache.get(str(root))
    if cached and now - cached[0] < 30:
        return cached[1]
    result = {"journalPending": 0, "journalVerified": 0,
              "journalMaxStripe": 0, "journalUnreadable": 0}
    for index in range(256):
        try:
            data = _read_journal(root / f"asset-{index}.json")
            result["journalMaxStripe"] = max(result["journalMaxStripe"], len(data))
            for entry in data.values():
                if not isinstance(entry, dict):
                    result["journalUnreadable"] += 1
                elif entry.get("verified") is True:
                    result["journalVerified"] += 1
                else:
                    result["journalPending"] += 1
        except StorageProviderError:
            result["journalUnreadable"] += 1
    _journal_health_cache.clear()
    _journal_health_cache[str(root)] = (now, result)
    return result


def health():
    root = directory()
    if root is None:
        return {"enabled": False}
    s = _state(root)
    return {**s, **journal_health(root), "enabled": True,
            "active": sum(_held(root / f"upload-{i}.lock") for i in range(MAX_SLOTS)),
            "waiting": sum(_held(path) for path in _queue_tickets(root)),
            "cooldownSeconds": max(0, int(s["until"] - time.time() + 0.999)),
            "activeLarge": sum(_held(root / f"large-{i}.lock") for i in range(MAX_SLOTS)),
            "waitingLarge": sum(_held(path) for path in _queue_tickets(root) if path.name.endswith("-large.lock")),
            "scope": "cam-host", "queuePolicy": "fifo-two-lanes"}


class _BorrowedTransport(httpx.AsyncBaseTransport):
    def __init__(self, transport):
        self.transport = transport

    async def handle_async_request(self, request):
        return await self.transport.handle_async_request(request)

    async def aclose(self):
        pass


_pools = {}


def start_pool():
    loop = asyncio.get_running_loop()
    if loop not in _pools:
        _pools[loop] = httpx.AsyncHTTPTransport(
            limits=httpx.Limits(max_connections=24, max_keepalive_connections=12,
                               keepalive_expiry=30))


async def close_pool():
    pool = _pools.pop(asyncio.get_running_loop(), None)
    if pool is not None:
        await pool.aclose()


def transport():
    try:
        pool = _pools.get(asyncio.get_running_loop())
    except RuntimeError:
        return None
    return _BorrowedTransport(pool) if pool is not None else None

async def note(outcome):
    """Metrics must not turn a committed Drive write into a failed write."""
    try:
        await record(outcome)
    except (OSError, StorageProviderError, ValueError):
        logging.getLogger(__name__).warning("Drive health update unavailable")


async def backoff(attempt, response=None):
    delay = min(8.0, 0.5 * (2 ** attempt)) * random.uniform(0.8, 1.4)
    if response is not None:
        try:
            delay = max(delay, min(15.0, float(response.headers.get("Retry-After", "0"))))
        except ValueError:
            pass
    await note("transient")
    await asyncio.sleep(delay)


def retryable_response(response):
    if response.status_code in {408, 425, 429, 500, 502, 503, 504}:
        return True
    if response.status_code == 403:
        try:
            reasons = {e.get("reason") for e in response.json().get("error", {}).get("errors", []) if isinstance(e, dict)}
            return bool(reasons & {"rateLimitExceeded", "userRateLimitExceeded", "backendError"})
        except (ValueError, TypeError, AttributeError):
            pass
    return False


async def get(client, url, **kwargs):
    """Only retry reads; never blindly replay an ambiguous mutation."""
    try:
        enabled = directory() is not None
    except StorageProviderError:
        enabled = False  # Never make a safe read depend on writable admission state.
    if not enabled:
        return await client.get(url, **kwargs)
    for attempt in range(3):
        try:
            response = await client.get(url, **kwargs)
        except (httpx.TimeoutException, httpx.NetworkError):
            if attempt == 2:
                raise
            await backoff(attempt)
            continue
        if not retryable_response(response) or attempt == 2:
            return response
        await backoff(attempt, response)
        await response.aclose()


def write_admission(namespace, key, *, large=None):
    """Serialize an immutable identity and acquire a shared writer slot."""
    def decorate(fn):
        @wraps(fn)
        async def wrapped(self, *args, **kwargs):
            if directory() is None:
                return await fn(self, *args, **kwargs)
            async with identity_lock(namespace, key(self, *args, **kwargs)):
                async with upload_slot(large=bool(large and large(self, *args, **kwargs))):
                    try:
                        result = await fn(self, *args, **kwargs)
                    except StorageProviderError as exc:
                        if exc.code not in {"drive_admission_busy", "drive_admission_unavailable",
                                             "managed_storage_refresh_busy", "managed_storage_connection_changed",
                                             "managed_storage_refresh_lost", "drive_identity_journal_full"}:
                            await note("transient" if exc.retryable else "permanent")
                        raise
                    except (httpx.TimeoutException, httpx.NetworkError):
                        await note("transient")
                        raise
                    await note("ok")
                    return result
        return wrapped
    return decorate

def asset_identity(root, tenant, asset):
    return json.dumps([root, tenant, asset], separators=(",", ":"))


def _journal_path(root, identity):
    digest = hashlib.sha256(identity.encode()).hexdigest()
    return root / f"asset-{int(digest[:8], 16) % 256}.json", digest


def _read_journal(path):
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    except (ValueError, OSError) as exc:
        raise StorageProviderError("Drive identity journal unavailable", retryable=True,
                                   code="drive_identity_journal") from exc
    if not isinstance(data, dict):
        raise StorageProviderError("Drive identity journal invalid", retryable=False,
                                   code="drive_identity_journal")
    return data


def journal_entry(identity, sha):
    """Caller owns the asset stripe lock; no plaintext tokens, URLs or media."""
    root = directory()
    path, key = _journal_path(root, identity)
    entry = _read_journal(path).get(key)
    if entry is not None and (not isinstance(entry, dict) or entry.get("sha") != sha):
        raise StorageProviderError("Drive asset identity has conflicting content",
                                   retryable=False, code="drive_identity_conflict")
    return entry


def pending_reconcile_candidates(identity, *, limit=2):
    """Inspect the caller-locked stripe only when it approaches capacity.

    Unknown or incomplete entries are preserved, never evicted. The caller
    must verify the exact provider-calculated SHA and recomputed identity.
    """
    root = directory()
    path, current = _journal_path(root, identity)
    data = _read_journal(path)
    if len(data) < 96:
        return []
    candidates = [(key, entry) for key, entry in data.items()
                  if key != current and isinstance(entry, dict)
                  and entry.get("verified") is not True
                  and isinstance(entry.get("updated"), (int, float))
                  and time.time() - entry["updated"] > 600]
    def priority(pair):
        checked = pair[1].get("reconcile_checked_at")
        return (checked if isinstance(checked, (int, float)) else 0,
                pair[1]["updated"], pair[0])

    selected = sorted(candidates, key=priority)[:max(0, min(limit, 4))]
    if selected:
        # Persist only an attempt timestamp under the existing stripe lock.
        # Unreachable records must not starve the rest of the stripe.
        now = time.time()
        for _, entry in selected:
            entry["reconcile_checked_at"] = now
        _write_journal(root, path, data)
    return selected


def journal_save(identity, sha, file_id, *, verified=False, encrypted_session=None):
    root = directory()
    path, key = _journal_path(root, identity)
    data = _read_journal(path)
    now = time.time()
    # Never evict unresolved identities. Completed entries can age out after
    # an exact Drive verification and a consistency window.
    data = {k: v for k, v in data.items()
            if not (isinstance(v, dict) and v.get("verified") is True
                    and now - v.get("updated", now) > 86400)}
    old = data.get(key)
    if old and (old.get("sha") != sha or old.get("id") != file_id):
        raise StorageProviderError("Drive generated ID conflict", retryable=False,
                                   code="drive_identity_conflict")
    if key not in data and len(data) >= 128:
        raise StorageProviderError("Drive identity journal full; reconcile pending files",
                                   retryable=True, code="drive_identity_journal_full")
    data[key] = {"id": file_id, "sha": sha, "verified": verified, "updated": now,
                 **({"session": encrypted_session} if encrypted_session and not verified else {})}
    _write_journal(root, path, data)


def _write_journal(root, path, data):
    temp = path.with_suffix(f".{os.getpid()}.tmp")
    fd = os.open(temp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w") as out:
            json.dump(data, out, separators=(",", ":"))
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, path)
        dir_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError as exc:
        raise StorageProviderError("Drive identity journal could not be saved",
                                   retryable=True, code="drive_identity_journal") from exc
