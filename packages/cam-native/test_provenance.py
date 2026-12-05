#!/usr/bin/env python3
"""Database-free receipt contract using small, disposable file fixtures.

No Rust compiler is invoked, no native code is loaded and no production
release is written. The real compiler/parity gate remains in the deployer.
"""
import contextlib
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import provenance


COMMIT = "a" * 40
COMPILER = "rustc 1.90.0 (synthetic fixture)\nhost: x86_64-unknown-linux-gnu"


class NativeProvenanceContract(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory(prefix="cam-native-receipt-fixture-"))
        self.parent = Path(self.tmp)
        self.root = self.parent / ("." + COMMIT + ".new.fixture")
        self.root.mkdir()
        for name in provenance.FILES:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"\x7fELFsynthetic-not-loadable" if name == provenance.FILES[-1] else name.encode())
        self.compiler = self.enterContext(patch.object(
            provenance.subprocess, "check_output", return_value=COMPILER
        ))

    def invoke(self, action, *, commit=COMMIT):
        argv = ["provenance.py", action, "--release-root", str(self.root),
                "--commit", commit, "--compiler", "mock-rustc"]
        with patch.object(sys, "argv", argv), contextlib.redirect_stdout(io.StringIO()) as output:
            provenance.main()
        return json.loads(output.getvalue())

    @property
    def receipt(self):
        return self.root / provenance.MANIFEST

    def test_record_verify_and_atomic_release_promotion(self):
        event = self.invoke("record")
        self.assertEqual(event["event"], "native_provenance_record")
        self.compiler.assert_called_once_with(["mock-rustc", "-vV"], text=True, timeout=10)
        receipt = json.loads(self.receipt.read_text())
        self.assertEqual(receipt["schema"], provenance.SCHEMA)
        self.assertEqual(receipt["commit"], COMMIT)
        self.assertEqual(receipt["compiler"], COMPILER)
        self.assertEqual(set(receipt["artifacts"]), set(provenance.FILES))
        for name in provenance.FILES:
            data = (self.root / name).read_bytes()
            self.assertEqual(receipt["artifacts"][name], {
                "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data),
            })
        self.assertEqual(event["native_sha256"], receipt["artifacts"][provenance.FILES[-1]]["sha256"])
        self.assertEqual(list(self.root.glob(".cam-native-receipt-*")), [])
        (self.root / ".cam-release-ready").touch()
        promoted = self.parent / COMMIT
        self.root.rename(promoted)
        self.root = promoted
        self.assertEqual(self.invoke("verify")["native_sha256"], event["native_sha256"])
        self.compiler.assert_called_once()

    def test_tampered_binary_or_source_fails_verification(self):
        self.invoke("record")
        for name in (provenance.FILES[0], provenance.FILES[-1]):
            with self.subTest(name=name):
                path = self.root / name
                original = path.read_bytes()
                path.write_bytes(original + b"changed")
                try:
                    with self.assertRaisesRegex(ValueError, "artifact_digest_mismatch"):
                        self.invoke("verify")
                finally:
                    path.write_bytes(original)
        self.invoke("verify")

    def test_wrong_commit_or_schema_rejected(self):
        self.invoke("record")
        with self.assertRaisesRegex(ValueError, "receipt_identity_mismatch"):
            self.invoke("verify", commit="b" * 40)
        receipt = json.loads(self.receipt.read_text())
        receipt["schema"] = "invalid"
        self.receipt.write_text(json.dumps(receipt))
        with self.assertRaisesRegex(ValueError, "receipt_identity_mismatch"):
            self.invoke("verify")

    def test_record_refuses_finalized_or_wrong_release_name(self):
        (self.root / ".cam-release-ready").touch()
        with self.assertRaisesRegex(ValueError, "record_requires_unfinalized_release"):
            self.invoke("record")
        (self.root / ".cam-release-ready").unlink()
        promoted = self.parent / COMMIT
        self.root.rename(promoted)
        self.root = promoted
        with self.assertRaisesRegex(ValueError, "record_requires_unfinalized_release"):
            self.invoke("record")
        self.compiler.assert_not_called()
        self.assertFalse(self.receipt.exists())

    def test_existing_receipt_is_never_overwritten(self):
        self.invoke("record")
        original = self.receipt.read_bytes()
        with self.assertRaisesRegex(ValueError, "receipt_already_present"):
            self.invoke("record")
        self.assertEqual(self.receipt.read_bytes(), original)
        self.compiler.assert_called_once()

    def test_missing_empty_or_invalid_native_artifact_rejected(self):
        path = self.root / provenance.FILES[-1]
        path.unlink()
        with self.assertRaisesRegex(ValueError, "artifact_missing_or_unsafe"):
            self.invoke("record")
        path.write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "empty_artifact"):
            self.invoke("record")
        path.write_bytes(b"not-elf")
        with self.assertRaisesRegex(ValueError, "invalid_native_elf"):
            self.invoke("record")
        self.assertFalse(self.receipt.exists())

    def test_artifact_symlink_cannot_escape_release(self):
        path = self.root / provenance.FILES[-1]
        outside = self.parent / "outside.so"
        outside.write_bytes(path.read_bytes())
        path.unlink()
        path.symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "artifact_missing_or_unsafe"):
            self.invoke("record")
        self.assertFalse(self.receipt.exists())

    def test_missing_oversized_and_symlink_receipt_rejected(self):
        with self.assertRaisesRegex(ValueError, "receipt_missing_or_unsafe"):
            self.invoke("verify")
        self.receipt.write_bytes(b"x" * 65537)
        with self.assertRaisesRegex(ValueError, "receipt_missing_or_unsafe"):
            self.invoke("verify")
        self.receipt.unlink()
        outside = self.parent / "outside.json"
        outside.write_text("{}")
        self.receipt.symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "receipt_missing_or_unsafe"):
            self.invoke("verify")
        with self.assertRaisesRegex(ValueError, "receipt_already_present"):
            self.invoke("record")

    def test_invalid_compiler_identity_rejected(self):
        self.compiler.return_value = "not a rust compiler"
        with self.assertRaisesRegex(ValueError, "invalid_compiler_identity"):
            self.invoke("record")
        self.assertFalse(self.receipt.exists())

    def test_atomic_write_failure_leaves_no_partial_receipt(self):
        with patch.object(provenance.os, "replace", side_effect=OSError("synthetic replace failure")):
            with self.assertRaisesRegex(OSError, "synthetic replace failure"):
                self.invoke("record")
        self.assertFalse(self.receipt.exists())
        self.assertEqual(list(self.root.glob(".cam-native-receipt-*")), [])


if __name__ == "__main__":
    unittest.main()
