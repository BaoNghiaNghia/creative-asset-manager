"""DB-free and provider-free draft revision contract tests."""
import asyncio
import hashlib
import unittest
from dataclasses import replace

from app.modules.pipeline.revision_evidence import (
    ApprovedDigestEvidence, PinnedReadEvidence, RevisionEvidenceError,
    RevisionIdentity, RevisionReceipt, RevisionSnapshot, require_handoff_snapshot,
    verify_revision_stream,
)


def identity(**overrides):
    return RevisionIdentity(**{
        "tenant_id": "tenant-a", "external_source_id": "source-a",
        "source_asset_id": "source-asset-a", "external_asset_id": "file-a",
        "provider": "onedrive", "marker_kind": "graph_etag", "marker": '"revision-a"',
        **overrides,
    })


def snapshot(**overrides):
    return RevisionSnapshot(**{
        "identity": identity(), "size_bytes": 6, "opaque_checksum": "a" * 64,
        **overrides,
    })


DATA = b"abcdef"
HASH = hashlib.sha256(DATA).hexdigest()


async def stream(items):
    for item in items:
        yield item


class RevisionContractTest(unittest.TestCase):
    def verify(self, *, expected=None, before=None, after=None, items=(DATA,),
               authority=None, limit=20, status=200):
        expected = expected if expected is not None else snapshot()
        before = before if before is not None else expected
        after = after if after is not None else expected
        authority = authority if authority is not None else ApprovedDigestEvidence(expected.identity, HASH)

        async def read_after():
            return after

        return asyncio.run(verify_revision_stream(
            expected=expected, before=before, chunks=stream(items), read_after=read_after,
            authority=authority, max_bytes=limit, status_code=status,
        ))

    def test_key_is_deterministic_and_fits_origin_column(self):
        self.assertEqual(identity().origin_id, identity().origin_id)
        self.assertRegex(identity().origin_id, r"^[0-9a-f]{64}$")
        self.assertNotEqual(identity().origin_id, HASH)

    def test_each_identity_component_is_bound(self):
        for field, value in (
            ("tenant_id", "tenant-b"), ("external_source_id", "source-b"),
            ("source_asset_id", "source-asset-b"), ("external_asset_id", "file-b"),
            ("marker", '"revision-b"'), ("marker_kind", "graph_ctag"),
            ("provider", "sharepoint"),
        ):
            with self.subTest(field=field):
                self.assertNotEqual(identity(**{field: value}).origin_id, identity().origin_id)

    def test_delimiter_ambiguity_does_not_collide(self):
        self.assertNotEqual(
            identity(tenant_id="a:b", external_source_id="c").origin_id,
            identity(tenant_id="a", external_source_id="b:c").origin_id,
        )

    def test_opaque_markers_are_not_case_normalized(self):
        self.assertNotEqual(identity(marker="A").origin_id, identity(marker="a").origin_id)

    def test_reject_invalid_or_missing_identity(self):
        for field, value in (
            ("tenant_id", ""), ("external_source_id", " x"),
            ("source_asset_id", None), ("external_asset_id", "x" * 1025),
            ("marker", ""), ("marker", "a\nb"), ("marker", "x" * 1025),
            ("provider", "unsupported"), ("marker_kind", "sha256"),
            ("marker_kind", "drive_head_revision_id"),
        ):
            with self.subTest(field=field, value_type=type(value)), self.assertRaises(RevisionEvidenceError):
                identity(**{field: value})

    def test_repr_does_not_print_identity_or_checksum(self):
        self.assertNotIn("tenant-a", repr(snapshot()))
        self.assertNotIn("revision-a", repr(snapshot()))
        self.assertNotIn("a" * 64, repr(snapshot()))
        self.assertNotIn(HASH, repr(ApprovedDigestEvidence(identity(), HASH)))

    def test_size_must_be_known_positive_int(self):
        for value in (None, True, -1, 0, "6"):
            with self.subTest(value=value), self.assertRaises(RevisionEvidenceError):
                snapshot(size_bytes=value)

    def test_approved_digest_proves_real_byte_hash_not_opaque_marker(self):
        receipt = self.verify(items=(b"ab", b"", b"cdef"))
        self.assertEqual(receipt.content_sha256, HASH)
        self.assertEqual(receipt.size_bytes, 6)
        self.assertEqual(receipt.proof_kind, "approved_sha256")
        self.assertNotEqual(receipt.content_sha256, receipt.snapshot.opaque_checksum)

    def test_same_bytes_new_revision_has_new_scheduling_key(self):
        old = self.verify()
        new = self.verify(expected=snapshot(identity=identity(marker="new")))
        self.assertEqual(old.content_sha256, new.content_sha256)
        self.assertNotEqual(old.snapshot.identity.origin_id, new.snapshot.identity.origin_id)

    def test_pinned_provider_reads(self):
        for provider, kind in (("onedrive", "graph_version_id"),
                               ("sharepoint", "graph_version_id"),
                               ("google_drive", "drive_blob_revision_id")):
            with self.subTest(provider=provider):
                target = snapshot(identity=identity(provider=provider, marker_kind=kind, marker="1.0"))
                result = self.verify(expected=target, authority=PinnedReadEvidence(target.identity))
                self.assertEqual(result.proof_kind, "provider_bound_revision")
                self.assertEqual(result.content_sha256, HASH)

    def test_etag_ctag_and_head_revision_are_not_pinned_read_evidence(self):
        for provider, kind in (("onedrive", "graph_etag"), ("onedrive", "graph_ctag"),
                               ("google_drive", "drive_head_revision_id")):
            with self.subTest(kind=kind), self.assertRaises(RevisionEvidenceError):
                PinnedReadEvidence(identity(provider=provider, marker_kind=kind))

    def test_opaque_hex64_does_not_automatically_authorize_read(self):
        with self.assertRaisesRegex(RevisionEvidenceError, "trusted byte-read"):
            self.verify(authority=snapshot().opaque_checksum)

    def test_reject_untyped_digest(self):
        for invalid in ("A" * 64, "a" * 40, "x" * 64, None):
            with self.subTest(invalid=invalid), self.assertRaises(RevisionEvidenceError):
                ApprovedDigestEvidence(identity(), invalid)

    def test_mismatched_approved_digest_rejected(self):
        with self.assertRaisesRegex(RevisionEvidenceError, "SHA-256 mismatch"):
            self.verify(items=(b"abcdeg",))

    def test_read_authority_cannot_cross_tenant_source_or_revision(self):
        for changes in ({"tenant_id": "tenant-b"}, {"source_asset_id": "other"}, {"marker": "other"}):
            with self.subTest(changes=changes), self.assertRaisesRegex(RevisionEvidenceError, "read identity"):
                self.verify(authority=ApprovedDigestEvidence(identity(**changes), HASH))

    def test_before_or_after_drift_rejected(self):
        for altered in (
            snapshot(identity=identity(marker="new")), snapshot(size_bytes=7),
            snapshot(opaque_checksum="different"), snapshot(active=False),
            snapshot(identity=identity(tenant_id="tenant-b")),
        ):
            with self.subTest(phase="before"), self.assertRaises(RevisionEvidenceError):
                self.verify(before=altered)
            with self.subTest(phase="after"), self.assertRaises(RevisionEvidenceError):
                self.verify(after=altered)

    def test_inactive_expected_snapshot_rejected(self):
        with self.assertRaises(RevisionEvidenceError):
            self.verify(expected=snapshot(active=False))

    def test_partial_response_rejected(self):
        for status in (206, 304, 404, 500):
            with self.subTest(status=status), self.assertRaisesRegex(RevisionEvidenceError, "complete"):
                self.verify(status=status)

    def test_over_limit_short_and_invalid_stream(self):
        for items, limit in (((DATA,), 5), ((b"abcdefg",), 20), ((b"abc",), 20),
                             (("",), 20), ((), 20)):
            with self.subTest(items=items, limit=limit), self.assertRaises(RevisionEvidenceError):
                self.verify(items=items, limit=limit)

    def test_metadata_recheck_failure_produces_no_receipt(self):
        async def unavailable():
            raise TimeoutError("metadata unavailable")
        with self.assertRaises(TimeoutError):
            asyncio.run(verify_revision_stream(
                expected=snapshot(), before=snapshot(), chunks=stream((DATA,)),
                read_after=unavailable, authority=ApprovedDigestEvidence(identity(), HASH),
                max_bytes=20, status_code=200,
            ))

    def test_handoff_requires_same_snapshot_and_previous_link(self):
        receipt = self.verify()
        require_handoff_snapshot(receipt, snapshot(), expected_previous_asset_id="old",
                                 current_asset_id="old")
        with self.assertRaises(RevisionEvidenceError):
            require_handoff_snapshot(receipt, snapshot(identity=identity(marker="new")),
                                     expected_previous_asset_id="old", current_asset_id="old")
        with self.assertRaisesRegex(RevisionEvidenceError, "link changed"):
            require_handoff_snapshot(receipt, snapshot(), expected_previous_asset_id="old",
                                     current_asset_id="other")

    def test_handoff_rejects_malformed_receipt(self):
        receipt = self.verify()
        for invalid in (replace(receipt, size_bytes=7), replace(receipt, content_sha256="x"),
                        replace(receipt, proof_kind="opaque_checksum"),
                        replace(receipt, proof_kind="provider_bound_revision")):
            with self.subTest(proof=invalid.proof_kind), self.assertRaises(RevisionEvidenceError):
                require_handoff_snapshot(invalid, snapshot(), expected_previous_asset_id=None,
                                         current_asset_id=None)


if __name__ == "__main__":
    unittest.main(verbosity=2)
