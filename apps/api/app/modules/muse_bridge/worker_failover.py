"""Server-owned Muse account cooldown and failover routing.

A provider HTTP 429 is reported by the affected, authenticated Muse worker.
Only that worker is paused. Failover never assigns a job to an unverified
runtime and never steals an active video lease. No extra database is created.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import fcntl
import json
import math
import os
from pathlib import Path
import stat
import tempfile
from typing import Mapping
import hashlib
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool

MANUAL_WORKERS = frozenset(f"muse-{prefix}{n:02d}" for prefix in ("", "image-") for n in range(1, 5))
MANUAL_SCHEMA = "CAM_MUSE_MANUAL_ADMISSION_V1"


class ManualWorkerChange(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: StrictBool
    expectedRevision: int = Field(ge=0)


def _manual_path(tenant):
    root = os.environ.get("STATE_DIRECTORY")
    parent = Path(root) if root else registration_file(os.environ).parent
    return parent / "muse-image-policy" / hashlib.sha256(tenant.encode()).hexdigest() / "worker-control.json"


def _read_manual(tenant, path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return {"schema": MANUAL_SCHEMA, "tenantId": tenant, "revision": 0, "paused": []}
    from app.modules.image_orchestrator.shared_image_policy import check_dir
    with os.fdopen(fd, "rb") as stream:
        check_dir(path.parent.parent)
        check_dir(path.parent)
        m = os.fstat(stream.fileno())
        if not stat.S_ISREG(m.st_mode) or m.st_uid != os.geteuid() or m.st_mode & 0o077 or m.st_size > 8192:
            raise ValueError("invalid worker control file")
        value = json.loads(stream.read(8193))
    if (not isinstance(value, dict) or set(value) != {"schema", "tenantId", "revision", "paused"}
            or value["schema"] != MANUAL_SCHEMA or value["tenantId"] != tenant
            or type(value["revision"]) is not int or value["revision"] < 0
            or not isinstance(value["paused"], list)
            or any(not isinstance(x, str) or x not in MANUAL_WORKERS for x in value["paused"])
            or value["paused"] != sorted(set(value["paused"]))):
        raise ValueError("invalid worker control state")
    return value


def manual_worker_state(tenant):
    try:
        return _read_manual(tenant, _manual_path(tenant))
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise HTTPException(503, "muse_worker_control_unavailable") from exc


def manual_worker_allowed(tenant, worker):
    # This is only an admission override. It cannot authorize an account,
    # waive cooldown, or release an existing business/account lease.
    return ("muse-01" if worker == "legacy" else worker) not in manual_worker_state(tenant)["paused"]


def manual_worker_public(value):
    return {"revision": value["revision"],
            "enabled": {w: w not in value["paused"] for w in sorted(MANUAL_WORKERS)}}


def change_manual_worker(tenant, worker, body):
    from app.modules.image_orchestrator import shared_image_policy as sp
    if worker not in MANUAL_WORKERS:
        raise HTTPException(404, "muse_worker_unknown")
    try:
        path = sp.directory(tenant) / "worker-control.json"
        fd = os.open(path.parent / ".worker-control.lock",
                     os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            m = os.fstat(fd)
            if not stat.S_ISREG(m.st_mode) or m.st_uid != os.geteuid() or m.st_mode & 0o077:
                raise ValueError("invalid worker control lock")
            fcntl.flock(fd, fcntl.LOCK_EX)
            value = _read_manual(tenant, path)
            if body.expectedRevision != value["revision"]:
                raise HTTPException(409, "muse_worker_control_revision_changed")
            paused = set(value["paused"])
            if body.enabled:
                paused.discard(worker)
            else:
                paused.add(worker)
            if sorted(paused) != value["paused"]:
                value["paused"] = sorted(paused)
                value["revision"] += 1
                sp.write(path, value)
            return manual_worker_public(value)
        finally:
            os.close(fd)
    except HTTPException:
        raise
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise HTTPException(503, "muse_worker_control_unavailable") from exc


from .worker_accounts import (
    WORKER_IDS, SUPPORTED_POLICY_WORKER_IDS, WorkerAccountConfigError, registration_file,
    worker_execution_readiness, load_roster,
)

MIN_BACKOFF_SECONDS = 60
MAX_BACKOFF_SECONDS = 86400
STATE_SCHEMA = "CAM_MUSE_ACCOUNT_COOLDOWN_V1"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _validate_directory(directory: Path) -> Path:
    try:
        info = directory.lstat()
    except OSError as exc:
        raise WorkerAccountConfigError("Muse cooldown state directory unavailable") from exc
    if (not stat.S_ISDIR(info.st_mode) or directory.is_symlink()
            or stat.S_IMODE(info.st_mode) != 0o700
            or (info.st_uid != os.geteuid() and os.geteuid() != 0)):
        raise WorkerAccountConfigError("Muse cooldown directory permissions invalid")
    return directory


def _legacy_directory(env: Mapping[str, str]) -> Path:
    return registration_file(env).parent / "muse-worker-state"


def _directory(env: Mapping[str, str], *, create: bool = True) -> Path:
    # systemd already provisions a writable, persistent StateDirectory for
    # CAM. Keep the registration/configuration tree read-only. Standalone
    # tools may explicitly select the same state directory; tests and legacy
    # installations without systemd retain their existing directory.
    explicit = env.get("CAM_MUSE_COOLDOWN_STATE_DIR")
    root = env.get("STATE_DIRECTORY")
    if not explicit and not root:
        return _validate_directory(_legacy_directory(env))
    selected = Path(explicit) if explicit else Path(root) / "muse-worker-state"
    if not selected.is_absolute() or ":" in str(selected) or ".." in selected.parts:
        raise WorkerAccountConfigError("Invalid Muse persistent state directory")
    try:
        parent = selected.parent.lstat()
        if (not stat.S_ISDIR(parent.st_mode) or selected.parent.is_symlink()
                or (parent.st_uid != os.geteuid() and os.geteuid() != 0)):
            raise WorkerAccountConfigError("Muse persistent state root invalid")
        if create:
            selected.mkdir(mode=0o700, exist_ok=True)
    except OSError as exc:
        raise WorkerAccountConfigError("Muse persistent state directory unavailable") from exc
    return _validate_directory(selected)


def _state_file(directory: Path, worker_id: str) -> Path:
    if worker_id not in SUPPORTED_POLICY_WORKER_IDS:
        raise WorkerAccountConfigError("Unknown Muse worker for cooldown")
    return directory / (worker_id + ".json")


def _load_file(file: Path, worker_id: str) -> dict:
    try:
        info = file.lstat()
    except FileNotFoundError:
        return {"schema": STATE_SCHEMA, "workerId": worker_id,
                "cooldownUntilUtc": None, "reason": None}
    except OSError as exc:
        raise WorkerAccountConfigError("Muse cooldown state unreadable") from exc
    if (not stat.S_ISREG(info.st_mode) or file.is_symlink()
            or info.st_size > 4096 or stat.S_IMODE(info.st_mode) != 0o600
            or (info.st_uid != os.geteuid() and os.geteuid() != 0)):
        raise WorkerAccountConfigError("Muse cooldown state file invalid")
    try:
        record = json.loads(file.read_text(encoding="utf-8"))
        if (not isinstance(record, dict)
                or record.get("schema") != STATE_SCHEMA
                or record.get("workerId") != worker_id):
            raise ValueError("bad worker identity")
        until = record.get("cooldownUntilUtc")
        if until is not None:
            if (not isinstance(until, str) or record.get("reason") not in
                    ("provider_rate_limit", "video_daily_budget_exhausted")):
                raise ValueError("invalid cooldown record")
            parsed = datetime.fromisoformat(until.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                raise ValueError("timezone missing")
        general = record.get("providerRateLimitUntilUtc")
        if general is not None:
            if not isinstance(general, str) or until is None:
                raise ValueError("invalid general cooldown")
            deadline = datetime.fromisoformat(general.replace("Z", "+00:00"))
            if deadline.tzinfo is None or deadline > parsed:
                raise ValueError("invalid general cooldown deadline")
        return record
    except (TypeError, ValueError, UnicodeError, OSError) as exc:
        raise WorkerAccountConfigError("Muse cooldown state corrupt") from exc


def _until(record: dict) -> datetime | None:
    raw = record.get("cooldownUntilUtc")
    return datetime.fromisoformat(raw.replace("Z", "+00:00")) if raw else None


def _general_until(record: dict) -> datetime | None:
    raw = record.get("providerRateLimitUntilUtc")
    explicit = datetime.fromisoformat(raw.replace("Z", "+00:00")) if raw else None
    implicit = _until(record) if record.get("reason") == "provider_rate_limit" else None
    return max((d for d in (explicit, implicit) if d is not None), default=None)


def _current_record(env, directory, worker_id):
    """Preserve legacy cooldowns across the storage-location upgrade.

    The old state directory is read-only; never overwrite or remove it.
    Choose the later recorded deadline rather than resetting an active hold.
    """
    primary = _load_file(_state_file(directory, worker_id), worker_id)
    legacy = _legacy_directory(env)
    if legacy == directory:
        return primary
    try:
        legacy.lstat()
    except FileNotFoundError:
        return primary
    except OSError as exc:
        raise WorkerAccountConfigError("Legacy Muse cooldown unavailable") from exc
    previous = _load_file(_state_file(_validate_directory(legacy), worker_id), worker_id)
    old_until, new_until = _until(previous), _until(primary)
    selected = previous if old_until and (not new_until or old_until > new_until) else primary
    general = max((d for d in (_general_until(previous), _general_until(primary))
                   if d is not None), default=None)
    return {**selected, "providerRateLimitUntilUtc": general.isoformat()} if general else selected


def cooldown_status(env: Mapping[str, str], worker_id: str,
                    *, now: datetime | None = None, read_only: bool = False) -> dict:
    if worker_id == "legacy":
        return {"workerId": worker_id, "cooldownActive": False,
                "cooldownUntilUtc": None, "secondsRemaining": 0}
    current = now or _now()
    if current.tzinfo is None:
        raise ValueError("UTC timestamp required")
    directory = _directory(env, create=not read_only)
    record = _current_record(env, directory, worker_id)
    until = _until(record)
    seconds = max(0, math.ceil((until - current).total_seconds())) if until else 0
    return {
        "workerId": worker_id,
        "cooldownActive": seconds > 0,
        "cooldownUntilUtc": until.isoformat() if until else None,
        "secondsRemaining": seconds,
        "reason": ("provider_rate_limit" if (_general_until(record) or current) > current
                   else record.get("reason")) if seconds else None,
    }


def report_provider_cooldown(
    env: Mapping[str, str], worker_id: str, *, provider_status: int,
    retry_after_seconds: int, reason: str = "provider_rate_limit",
    now: datetime | None = None, cooldown_until: datetime | None = None,
) -> dict:
    if (worker_id not in SUPPORTED_POLICY_WORKER_IDS or provider_status != 429
            or type(retry_after_seconds) is not int
            or not MIN_BACKOFF_SECONDS <= retry_after_seconds <= MAX_BACKOFF_SECONDS
            or reason not in {"provider_rate_limit", "video_daily_budget_exhausted"}):
        raise ValueError("A valid per-worker provider HTTP 429 and Retry-After are required")
    if worker_id not in WORKER_IDS and worker_id not in (load_roster(env) or {}):
        raise WorkerAccountConfigError("Gateway worker is not admitted")
    current = now or _now()
    if current.tzinfo is None:
        raise ValueError("Timezone-aware timestamp required")
    if cooldown_until is not None:
        if (cooldown_until.tzinfo is None or
                cooldown_until > current + timedelta(seconds=MAX_BACKOFF_SECONDS)):
            raise ValueError("Invalid absolute provider cooldown deadline")
        if cooldown_until <= current:
            # A delayed replay must not reopen or extend an expired hold.
            return cooldown_status(env, worker_id, now=current)
    until = cooldown_until or current + timedelta(seconds=retry_after_seconds)
    directory = _directory(env)
    lock_path = directory / ".lock"
    try:
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
                    or (info.st_uid != os.geteuid() and os.geteuid() != 0)):
                raise WorkerAccountConfigError("Muse cooldown lock invalid")
            fcntl.flock(fd, fcntl.LOCK_EX)
            path = _state_file(directory, worker_id)
            prior = _current_record(env, directory, worker_id)
            existing = _until(prior)
            general = _general_until(prior)
            if reason == "provider_rate_limit":
                general = max(until, general or until)
            replay_relative_daily = (
                cooldown_until is None and existing is not None and existing > current
                and reason == prior.get("reason") == "video_daily_budget_exhausted")
            if existing and (existing >= until or replay_relative_daily):
                # Do not turn a cron replay of the daily 429 into a sliding
                # cooldown. A genuine later provider deadline must be explicit.
                # Keep the longer already recorded hold and its reason.
                until = existing
                reason = prior.get("reason") or reason
            data = {
                "schema": STATE_SCHEMA,
                "workerId": worker_id,
                "cooldownUntilUtc": until.isoformat(),
                "reason": reason,
                "providerStatus": 429,
                "updatedAtUtc": current.isoformat(),
                **({"providerRateLimitUntilUtc": general.isoformat()} if general else {}),
            }
            temp = None
            try:
                write_fd, temp = tempfile.mkstemp(prefix="." + worker_id + "-",
                                                suffix=".partial", dir=str(directory))
                with os.fdopen(write_fd, "w", encoding="utf-8") as stream:
                    os.fchmod(stream.fileno(), 0o600)
                    json.dump(data, stream, sort_keys=True)
                    stream.write("\n")
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temp, path)
                sync_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(sync_fd)
                finally:
                    os.close(sync_fd)
            finally:
                if temp is not None and os.path.exists(temp):
                    os.unlink(temp)
        finally:
            os.close(fd)
    except OSError as exc:
        # The API converts this to 503; never pretend a failed write was saved.
        raise WorkerAccountConfigError("Muse cooldown persistence unavailable") from exc
    return cooldown_status(env, worker_id, now=current)


def worker_driven_enabled(env: Mapping[str, str]) -> bool:
    # Rollback switch for the independently verified account pool.
    return env.get("CAM_MUSE_VIDEO_WORKER_DRIVEN_ENABLED", "true").strip().lower() == "true"


def routing_allows_worker(route: dict, worker_id: str) -> bool:
    # Callers must still enforce their own authenticated readiness and cooldown.
    if worker_id == "legacy":
        return True  # legacy callers retain the pre-gateway compatibility path
    if worker_id not in WORKER_IDS:
        return (worker_id in route.get("registeredWorkers", ())
                and (route.get("dispatchMode") == "worker_driven"
                     or route.get("preferredWorker") == worker_id))
    return (route.get("dispatchMode") == "worker_driven"
            or worker_id == "muse-01"
            or route.get("preferredWorker") == worker_id)


def failover_status(env: Mapping[str, str],
                    *, now: datetime | None = None) -> dict:
    current = now or _now()
    roster = load_roster(env)
    workers = tuple(roster) if roster else WORKER_IDS
    cooldowns = {w: cooldown_status(env, w, now=current) for w in workers}
    ready = {w: bool(worker_execution_readiness(env, w)["ready"]) for w in workers}
    eligible = [w for w in workers if ready[w] and not cooldowns[w]["cooldownActive"]]
    selected = eligible[0] if eligible else None
    parallel = worker_driven_enabled(env)
    route = ("PRIMARY_READY" if selected == "muse-01" else
             "FAILOVER_TO_" + selected.upper().replace("-", "_") if selected else
             "WAITING_FOR_AVAILABLE_RENDERER")
    if not parallel:
        eligible = [selected] if selected else []
    return {
        # Preserve legacy projection; additional identities are visible only
        # after exact protected registry admission.
        "mode": route,
        "parallelReady": parallel and len(eligible) >= 2,
        "dispatchMode": "worker_driven" if parallel else "primary_standby",
        "preferredWorker": selected,
        "eligibleWorkers": eligible,
        "registeredWorkers": list(workers),
        "muse01Cooldown": cooldowns["muse-01"]["cooldownActive"],
        "muse02Cooldown": cooldowns["muse-02"]["cooldownActive"],
        "muse02Executable": ready["muse-02"],
        "noDuplicateTakeover": True,
    }
