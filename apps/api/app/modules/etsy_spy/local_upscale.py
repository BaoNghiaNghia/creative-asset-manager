"""Bounded provenance for local, review-only CAM derivatives."""
import re
import struct

KIND = "local_upscale_v1"
KEYS = {"original_sha256", "source_width", "source_height", "method",
        "source_review_required", "output_width", "output_height"}


def validate(value, digest, png=None):
    if (not isinstance(value, dict) or set(value) != KEYS
            or value["method"] != "alpha_aware_lanczos"
            or type(value["source_review_required"]) is not bool
            or not isinstance(value["original_sha256"], str)
            or not re.fullmatch("[a-f0-9]{64}", value["original_sha256"])
            or value["original_sha256"] == digest):
        raise ValueError("invalid derivative evidence")
    source = (value["source_width"], value["source_height"])
    output = (value["output_width"], value["output_height"])
    if (any(type(n) is not int or not 64 <= n <= 1000 for n in source)
            or any(type(n) is not int or not 256 <= n <= 1600 for n in output)
            or output != tuple(round(n * 1600 / max(source)) for n in source)):
        raise ValueError("invalid derivative geometry")
    if png is not None and (not 57 <= len(png) <= 20 * 1024 * 1024
            or png[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
            or struct.unpack(">II", png[16:24]) != output
            or png[24:26] != b"\x08\x06"):
        raise ValueError("invalid derivative PNG header")
    return {key: value[key] for key in sorted(KEYS)}


def same_evidence(mapped, evidence):
    if mapped.get("artwork_kind") == KIND:
        return evidence is not None and mapped.get(KIND) == evidence
    return evidence is None
