"""Small private cache of approved stills. Never an authorization to submit."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import time

from app.modules.muse_bridge import jenca_mcp as mcp

TTL = 7 * 86400
KEEP = 32
NAME = re.compile(r"jenca-frame-([a-f0-9]{64})-([a-f0-9]{64})\.png")


def identity(tenant, listing, art, pack, main, source, opening):
    fields = [tenant, listing, art, str(pack), main, source, opening]
    return sha256(json.dumps(fields).encode()).hexdigest()


def _entries(folder):
    for path in folder.glob("jenca-frame-*.png"):
        match = NAME.fullmatch(path.name)
        if not match:
            continue
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if (stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                and not info.st_mode & 0o077 and info.st_nlink == 1):
            yield info.st_mtime, path, *match.groups()


def load(folder, key, expected=None):
    for when, path, stamp, digest in sorted(_entries(folder), reverse=True):
        if stamp != key or (expected is not None and digest != expected) or time.time() - when > TTL:
            continue
        try:
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
                data = stream.read(mcp.MAX_REFERENCE + 1)
            if 0 < len(data) <= mcp.MAX_REFERENCE and sha256(data).hexdigest() == digest:
                return data
        except OSError:
            continue


def save(folder, key, digest, data):
    if (not re.fullmatch("[a-f0-9]{64}", key) or not 0 < len(data) <= mcp.MAX_REFERENCE
            or sha256(data).hexdigest() != digest):
        raise ValueError("opening_digest")
    target = folder / f"jenca-frame-{key}-{digest}.png"
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".opening-")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, target)
    finally:
        Path(tmp).unlink(missing_ok=True)
    for index, (stamp, path, _, _) in enumerate(sorted(_entries(folder), reverse=True)):
        if index >= KEEP or time.time() - stamp > TTL:
            path.unlink(missing_ok=True)


def recover(old, remote):
    """Pre-cache jobs only. Caller verified a full refund and unchanged inputs."""
    try:
        params = remote.get("params") or {}
        if old["model"] in mcp.EXTENDED_MODELS:
            ref = params["inputs"]["image_url"]
        else:
            refs = params["referenceImages"]
            if not isinstance(refs, list) or len(refs) != 1:
                return
            ref = refs[0]
        data = mcp.request("GET", mcp.media_path(ref), {}, None, mcp.MAX_REFERENCE)[1]
        if sha256(data).hexdigest() == old["hero"]:
            return data
    except (mcp.Unavailable, mcp.Rejected, mcp.Refusal, KeyError, TypeError, ValueError, OSError):
        return
