"""Local credential enrollment and read-only monitoring. No queue or render calls."""
from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
import re
import stat
import tempfile
import time

from app.modules.auth_persistence.encryption import TokenCipher
from . import jenca_mcp as mcp, jenca_story

STATE_ROOT = "/var/lib/creative-asset-manager"
KEY_FILE = "connection.enc"
PERIOD = 3600
MODEL = "xai/grok-imagine-video-1.5-lite"
LOG = logging.getLogger("uvicorn.error")


def directory(env):
    root = Path(env["STATE_DIRECTORY"])
    if not root.is_absolute() or ":" in str(root) or root.resolve() != root:
        raise ValueError("invalid_state_root")
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise ValueError("unsafe_state_root")
    path = root / "jenca-video"
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise ValueError("unsafe_state_directory")
    return path


def write_private(path, data):
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".new-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(data, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
        parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
    finally:
        Path(tmp).unlink(missing_ok=True)


def read_private(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "r", encoding="utf-8") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077 or not 0 < info.st_size <= 8192):
            raise ValueError("unsafe_state_file")
        return json.load(stream)


def protection(env):
    tenant = env["CAM_MUSE_TENANT_ID"].strip()
    if not tenant:
        raise ValueError("missing_tenant")
    cipher = TokenCipher.from_config("v1:" + env["CREATIVE_AI_CREDENTIAL_ENCRYPTION_KEY"].strip(), "v1")
    return cipher, "cam:jenca:video:v1:" + tenant


def read_key(env):
    # Existing explicit credentials are retained for non-systemd deployments.
    if "STATE_DIRECTORY" in env:
        try:
            stored = read_private(directory(env) / KEY_FILE)
        except FileNotFoundError:
            pass
        else:
            cipher, aad = protection(env)
            return cipher.decrypt(stored["value"], key_version=stored["version"], aad=aad)
    return env.get("JENCA_API_KEY", "").strip()


def render_key():
    try:
        return read_key(os.environ)
    except Exception:
        return None


def inspect_key(key, *, client_factory=mcp.Jenca):
    # Only read the tools, wallet and quotes. No media upload, create or CAM claim.
    client = client_factory(key)
    client.connect()
    balance = client.balance()
    try:
        price = client.quote(MODEL, jenca_story.ASPECT)[1]
    except mcp.Unavailable:
        price = mcp.extended_catalog_price(client._http, mcp.VEO_LITE_8S, duration="8s")
    prices = {jenca_story.ASPECT: price}
    return balance, prices


def enroll(env, key, *, probe=inspect_key):
    if env.get("CAM_JENCA_PAID_ENABLED", "").lower() == "true":
        raise ValueError("paid_mode_active")
    if not re.fullmatch(r"jenca_sk_[A-Za-z0-9_-]{16,240}", key):
        raise ValueError("bad_key_format")
    folder = directory(env)
    cipher, aad = protection(env)
    result = probe(key)
    sealed = cipher.encrypt(key, aad=aad)
    write_private(folder / KEY_FILE, {"version": sealed.key_version, "value": sealed.ciphertext})
    return result


def check_once(env, *, now=None, probe=inspect_key):
    # A single systemd API instance runs the loop. The lock also covers overlap
    # on restart. Cache only non-sensitive state, never wallet balance or links.
    import fcntl
    folder = directory(env)
    fd = os.open(folder / "probe.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return "busy"
        now = int(time.time() if now is None else now)
        state = folder / "status.json"
        try:
            old = read_private(state)
        except (FileNotFoundError, json.JSONDecodeError):
            old = {}
        try:
            generation = (folder / KEY_FILE).lstat().st_mtime_ns
        except FileNotFoundError:
            generation = 0
        if (old.get("profile") == jenca_story.VERSION and generation == old.get("generation")
                and now < old.get("nextCheck", 0)
                and old.get("heartbeat", now) <= now):
            report = dict(old, heartbeat=now)
        else:
            delay = PERIOD
            try:
                key = read_key(env)
                if key:
                    probe(key)
                    status = "connected"
                else:
                    status = "waiting_for_key"
            except mcp.Rejected as exc:
                status = "authentication_failed" if exc.status == 401 else "provider_unavailable"
                delay = max(300, exc.delay)
            except Exception:
                status, delay = "check_failed", 300
            report = dict(status=status, heartbeat=now, generation=generation,
                          checked=now, nextCheck=now + delay)
        report["profile"] = jenca_story.VERSION
        write_private(state, report)
        return report["status"]
    finally:
        os.close(fd)


def monitor_enabled():
    return (os.getenv("STATE_DIRECTORY") == STATE_ROOT
            and os.getenv("CAM_JENCA_MONITOR", "true").lower() == "true")


async def monitor():
    previous = None
    while True:
        try:
            state = await asyncio.to_thread(check_once, os.environ)
        except Exception:
            state = "state_unavailable"
        if previous != state:
            LOG.info("Jenca connection monitor state=%s", state)
            previous = state
        await asyncio.sleep(60)
