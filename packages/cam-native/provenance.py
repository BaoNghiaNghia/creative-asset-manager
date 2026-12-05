#!/usr/bin/env python3
"""Record/verify a native kernel build receipt for an immutable CAM release.

A receipt describes artifact identity, not a signature or activation decision.
Record only after the native build and its parity suite have passed.
Old releases without this script are handled by the deploy wrapper.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

FILES = (
    "packages/cam-native/build.sh",
    "packages/cam-native/src/lib.rs",
    "packages/cam-native/test_parity.py",
    "apps/api/app/modules/etsy_spy/native_color.py",
    "apps/api/app/modules/etsy_spy/_cam_native.so",
)
MANIFEST = ".cam-native-provenance.json"
SCHEMA = "cam-native-provenance-v1"

def require(ok, message):
    if not ok:
        raise ValueError(message)

def digest(root, name):
    path = root / name
    require(path.is_file() and not path.is_symlink() and
            path.resolve().is_relative_to(root), "artifact_missing_or_unsafe:" + name)
    h = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
            size += len(block)
    require(size > 0, "empty_artifact:" + name)
    return {"sha256": h.hexdigest(), "bytes": size}

def artifacts(root):
    result = {name: digest(root, name) for name in FILES}
    with (root / FILES[-1]).open("rb") as stream:
        require(stream.read(4) == b"\x7fELF", "invalid_native_elf")
    return result

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("record", "verify"))
    parser.add_argument("--release-root", required=True, type=Path)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--compiler", default="rustc")
    args = parser.parse_args()
    root = args.release_root.resolve(strict=True)
    require(root.is_dir() and re.fullmatch(r"[0-9a-f]{40}", args.commit), "invalid_release")
    path = root / MANIFEST
    if args.action == "record":
        # The deployment script writes the marker only after final validation.
        require(root.name.startswith("." + args.commit + ".new.") and
                not (root / ".cam-release-ready").exists(),
                "record_requires_unfinalized_release")
        require(not path.exists() and not path.is_symlink(), "receipt_already_present")
        compiler = subprocess.check_output([args.compiler, "-vV"], text=True, timeout=10).strip()
        require(compiler.startswith("rustc "), "invalid_compiler_identity")
        receipt = {"schema": SCHEMA, "commit": args.commit, "compiler": compiler,
                   "artifacts": artifacts(root)}
        fd, tmp = tempfile.mkstemp(prefix=".cam-native-receipt-", dir=root)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                json.dump(receipt, out, sort_keys=True, indent=2)
                out.write("\n")
                out.flush()
                os.fsync(out.fileno())
                os.fchmod(out.fileno(), 0o644)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
    else:
        require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 65536,
                "receipt_missing_or_unsafe")
        receipt = json.loads(path.read_text(encoding="utf-8"))
        require(receipt.get("schema") == SCHEMA and receipt.get("commit") == args.commit
                and isinstance(receipt.get("compiler"), str)
                and receipt["compiler"].startswith("rustc "), "receipt_identity_mismatch")
        require(receipt.get("artifacts") == artifacts(root), "artifact_digest_mismatch")
    print(json.dumps({"event": "native_provenance_" + args.action,
                      "commit": args.commit, "native_sha256": receipt["artifacts"][FILES[-1]]["sha256"]},
                     sort_keys=True))

if __name__ == "__main__":
    main()
