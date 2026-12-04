"""Fail-closed, read-only Linux process audit for obsolete CAM releases."""
from __future__ import annotations

import errno
import os
from pathlib import Path
import re
import sys


GONE = {errno.ENOENT, errno.ESRCH, errno.ENOTDIR}
RELEASE_NAME = re.compile(r"^[a-f0-9]{40}$")


def references_release(value: str, release_name: str) -> bool:
    return bool(re.search(r"(?:^|/)releases/" + re.escape(release_name)
                          + r"(?=$|[^a-f0-9])", value))


def process_references(release_name: str, proc: Path = Path("/proc"),
                       own_pid: int | None = None) -> tuple[list[str], int]:
    """Return referencing PIDs and errors; never return process content."""
    if own_pid is None:
        own_pid = os.getpid()
    matches: list[str] = []
    errors = 0
    try:
        processes = list(proc.iterdir())
    except OSError:
        return [], 1
    for process in processes:
        if not process.name.isdigit():
            continue
        values: list[str] = []
        for name in ("cwd", "exe", "root"):
            try:
                values.append(os.readlink(process / name))
            except OSError as exc:
                if exc.errno not in GONE:
                    errors += 1
        for name in ("cmdline", "maps"):
            # This audit's own argv necessarily names the target. Its cwd,
            # executable, mappings and open descriptors are still checked.
            if name == "cmdline" and process.name == str(own_pid):
                continue
            try:
                values.append((process / name).read_bytes().decode("utf-8", "replace"))
            except OSError as exc:
                if exc.errno not in GONE:
                    errors += 1
        try:
            descriptors = list((process / "fd").iterdir())
        except OSError as exc:
            descriptors = []
            if exc.errno not in GONE:
                errors += 1
        for fd in descriptors:
            try:
                values.append(os.readlink(fd))
            except OSError as exc:
                if exc.errno not in GONE:
                    errors += 1
        if any(references_release(value, release_name) for value in values):
            matches.append(process.name)
    return matches, errors


def main() -> int:
    if len(sys.argv) != 2:
        return 2
    try:
        target = Path(sys.argv[1]).resolve(strict=True)
    except OSError:
        return 2
    if target.parent.name != "releases" or not RELEASE_NAME.fullmatch(target.name):
        return 2
    matches, errors = process_references(target.name)
    if matches or errors:
        print(f"PROTECT {target.name[:9]} process_refs={len(matches)} audit_errors={errors}")
        return 1
    print(f"VERIFIED unused {target.name[:9]} process_refs=0 audit_errors=0")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
