"""V7 private candidate-byte staging contract, pure validation only.

A route must derive the expected scope from a server-authorized, current
V7 attempt and verify its live lease before calling this module. This module
does not authenticate workers, allocate claims, store files, approve QA,
issue storage receipts or open the production gate. It establishes exact
candidate byte identity before independent origin verification and QA.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
from PIL import Image, ImageChops
from . import policy as p, v7_output as v7

PROTOCOL = "CAM_MUSE_IMAGE_V7_BINARY_STAGE_V1"
PNG_CAP = 32 * 1024**2
EVIDENCE_CAP = 512 * 1024
TOTAL_CAP = 128 * 1024**2
SCOPE_FIELDS = frozenset({
    "listingId", "packId", "commandId", "v7ClaimId", "epoch", "role",
    "attemptId", "artworkSha256", "placementLockSha256",
    "creativePlanSha256", "bundleSha256", "method",
})
SHA_FIELDS = frozenset({
    "packId", "artworkSha256", "placementLockSha256",
    "creativePlanSha256", "bundleSha256",
})
HEADERS = {
    "claim": "X-CAM-V7-Claim-Id",
    "lease": "X-CAM-V7-Lease-Id",
    "epoch": "X-CAM-V7-Epoch",
    "role": "X-CAM-V7-Role",
    "attempt": "X-CAM-V7-Attempt-Id",
    "artwork": "X-CAM-V7-Artwork-Sha256",
    "placement": "X-CAM-V7-Placement-Lock-Sha256",
    "stage": "X-CAM-V7-Stage-Sha256",
    "artifact": "X-CAM-V7-Artifact-Sha256",
}

def digest(raw):
    return hashlib.sha256(raw).hexdigest()

def validate_scope(scope):
    p.require(isinstance(scope, dict) and set(scope) == SCOPE_FIELDS,
              "v7_stage_scope_invalid")
    p.require(isinstance(scope["listingId"], str)
              and re.fullmatch(r"[0-9]{5,20}", scope["listingId"]) is not None
              and all(p.valid_sha(scope[n]) for n in SHA_FIELDS)
              and all(isinstance(scope[n], str) and p._ID.fullmatch(scope[n])
                      for n in ("commandId", "v7ClaimId", "attemptId"))
              and type(scope["epoch"]) is int and scope["epoch"] >= 1
              and type(scope["role"]) is int and 1 <= scope["role"] <= 13,
              "v7_stage_scope_invalid")
    p.require(scope["method"] in v7.allowed_methods(scope["role"]),
              "v7_stage_role_method_invalid")

def _artifact_names(method, crop):
    names = {"output.png"}
    if method == v7.NATIVE:
        names.update(("provider-receipt.json", "prompt.txt"))
    elif method == v7.HYBRID:
        names.update(("blank.png", "safe-mask.png", "provider-receipt.json",
                      "geometry.json", "composition-receipt.json"))
        if crop is not None:
            names.add("full-composite.png")
    elif method == v7.INFOGRAPHIC:
        names.add("layout.json")
    return names

def _descriptor(desc, name):
    p.require(isinstance(desc, dict) and set(desc) == {"sha256", "bytes", "contentType"}
              and p.valid_sha(desc["sha256"]) and type(desc["bytes"]) is int,
              "v7_stage_artifact_descriptor_invalid")
    kind = ("image/png" if name.endswith(".png") else
            "application/json" if name.endswith(".json") else "text/plain")
    cap = PNG_CAP if kind == "image/png" else EVIDENCE_CAP
    p.require(desc["contentType"] == kind and 1 <= desc["bytes"] <= cap,
              "v7_stage_artifact_descriptor_invalid")

def validate_manifest(manifest, authorized_scope):
    """Return canonical manifest SHA; never infer or self-authorize a scope."""
    validate_scope(authorized_scope)
    p.require(isinstance(manifest, dict) and set(manifest) == {
        "protocol", "scope", "candidateReceiptSha256", "outputDimensions",
        "blankNativeDimensions", "crop", "artifacts"
    } and manifest["protocol"] == PROTOCOL, "v7_stage_manifest_invalid")
    scope = manifest["scope"]
    validate_scope(scope)
    p.require(scope == authorized_scope, "v7_stage_scope_mismatch")
    p.require(p.valid_sha(manifest["candidateReceiptSha256"]),
              "v7_stage_candidate_sha_invalid")
    dims = manifest["outputDimensions"]
    p.require(v7._square(dims) and v7.valid_output_dimensions(
        scope["method"], scope["role"], *dims), "v7_stage_output_dimensions_invalid")
    crop = manifest["crop"]
    blank = manifest["blankNativeDimensions"]
    if scope["method"] == v7.HYBRID:
        p.require(v7._square(blank) and v7.NATIVE_MIN <= blank[0] <= v7.MAX_OUTPUT,
                  "v7_stage_blank_dimensions_invalid")
        if crop is None:
            p.require(dims == blank, "v7_stage_full_composite_dimensions_invalid")
        else:
            p.require(scope["role"] == 3 and v7._crop_valid(crop, blank[0], dims[0]),
                      "v7_stage_crop_invalid")
    else:
        p.require(blank is None and crop is None, "v7_stage_crop_invalid")
    artifacts = manifest["artifacts"]
    p.require(isinstance(artifacts, dict)
              and set(artifacts) == _artifact_names(scope["method"], crop),
              "v7_stage_artifacts_incomplete")
    for name, desc in artifacts.items():
        _descriptor(desc, name)
    p.require(sum(x["bytes"] for x in artifacts.values()) <= TOTAL_CAP,
              "v7_stage_total_bytes_exceeded")
    return p.canonical_sha(manifest)

def _strict_pairs(pairs):
    out = {}
    for key, value in pairs:
        p.require(key not in out, "v7_stage_duplicate_json_key")
        out[key] = value
    return out

def _reject_json_constant(value):
    raise p.Conflict("v7_stage_nonfinite_json")

def _check_json(raw):
    try:
        obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_strict_pairs,
                         parse_constant=_reject_json_constant)
        p.require(isinstance(obj, dict), "v7_stage_evidence_not_object")
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise p.Conflict("v7_stage_evidence_json_invalid") from exc

def _check_mask(raw, dimensions):
    try:
        with Image.open(io.BytesIO(raw)) as im:
            p.require(im.format == "PNG" and im.mode in ("1", "L")
                      and getattr(im, "n_frames", 1) == 1
                      and list(im.size) == dimensions, "v7_stage_mask_invalid")
            im.verify()
        with Image.open(io.BytesIO(raw)) as im:
            im.load()
            p.require(im.getexif().get(274, 1) == 1,
                      "v7_stage_mask_invalid")
            histogram = im.convert("L").histogram()
            p.require(histogram[0] > 0 and histogram[255] > 0
                      and sum(histogram[1:255]) == 0, "v7_stage_mask_not_binary")
    except p.Conflict:
        raise
    except (OSError, ValueError, TypeError, Image.DecompressionBombError) as exc:
        raise p.Conflict("v7_stage_mask_invalid") from exc

def verify_artifact(manifest, authorized_scope, name, raw, *, content_type, claimed_sha):
    """Validate a single bounded body against the immutable stage manifest."""
    stage_sha = validate_manifest(manifest, authorized_scope)
    p.require(isinstance(name, str) and name in manifest["artifacts"],
              "v7_stage_artifact_not_declared")
    desc = manifest["artifacts"][name]
    p.require(isinstance(raw, bytes) and len(raw) == desc["bytes"]
              and content_type == desc["contentType"]
              and claimed_sha == desc["sha256"] == digest(raw),
              "v7_stage_artifact_bytes_mismatch")
    if name == "safe-mask.png":
        _check_mask(raw, manifest["blankNativeDimensions"])
    elif name.endswith(".png"):
        dims = (manifest["outputDimensions"] if name == "output.png"
                else manifest["blankNativeDimensions"])
        v7.verify_exact_png(raw, claimed_sha, *dims)
    elif name.endswith(".json"):
        _check_json(raw)
    else:
        try:
            txt = raw.decode("utf-8")
            p.require(bool(txt.strip()) and "\x00" not in txt, "v7_stage_prompt_invalid")
        except UnicodeError as exc:
            raise p.Conflict("v7_stage_prompt_invalid") from exc
    return {"stageSha256": stage_sha, "artifact": name, "sha256": desc["sha256"],
            "bytes": len(raw), "byteIdentityVerified": True,
            "providerOriginVerified": False, "qaApproved": False,
            "storageVerified": False}

def verify_complete_stage(manifest, authorized_scope, files):
    stage_sha = validate_manifest(manifest, authorized_scope)
    p.require(isinstance(files, dict) and set(files) == set(manifest["artifacts"]),
              "v7_stage_artifacts_incomplete")
    receipts = {}
    for name, desc in manifest["artifacts"].items():
        receipts[name] = verify_artifact(manifest, authorized_scope, name, files[name],
            content_type=desc["contentType"], claimed_sha=desc["sha256"])
    if manifest["crop"] is not None:
        full = v7.verify_exact_png(files["full-composite.png"],
            manifest["artifacts"]["full-composite.png"]["sha256"],
            *manifest["blankNativeDimensions"])
        out = v7.verify_exact_png(files["output.png"],
            manifest["artifacts"]["output.png"]["sha256"],
            *manifest["outputDimensions"])
        p.require(ImageChops.difference(full.crop(tuple(manifest["crop"])), out)
                  .getbbox() is None, "v7_stage_crop_pixels_mismatch")
    body = {"protocol": PROTOCOL, "stageSha256": stage_sha,
        "candidateReceiptSha256": manifest["candidateReceiptSha256"],
        "outputSha256": manifest["artifacts"]["output.png"]["sha256"],
        "artifacts": receipts, "allDeclaredBytesVerified": True,
        "cropPixelEqualityVerified": manifest["crop"] is not None,
        "providerOriginVerified": False, "compositionOriginVerified": False,
        "qaApproved": False, "storageVerified": False,
        "publicationAuthorized": False, "claimAuthorized": False}
    return {**body, "stageEvidenceSha256": p.canonical_sha(body)}

def contract():
    body = {
        "protocol": PROTOCOL,
        "status": "PREPARED_VALIDATOR_ONLY",
        "routePrefix": "/api/v1/muse-bridge/jobs/{listingId}",
        "routes": {
            "create": {"method": "POST", "path": "/v7-stage", "contentType": "application/json"},
            "artifact": {"method": "PUT", "path": "/v7-stage/{stageId}/{artifact}",
                         "contentType": "manifest-declared"},
            "qa": {"method": "POST", "path": "/v7-qa-record", "contentType": "application/json"},
            "commit": {"method": "POST", "path": "/v7-upload", "contentType": "application/json"},
        },
        "headers": dict(HEADERS),
        "pngMaxBytes": PNG_CAP, "evidenceMaxBytes": EVIDENCE_CAP,
        "stageMaxBytes": TOTAL_CAP,
        "sameAttemptImmutable": True, "privateStageRequiredBeforeQa": True,
        "commitFromExactStagedBytes": True,
        "workerAssessmentIsNotTrustedOriginEvidence": True,
        "routeAdapterImplemented": False, "rendererAllowed": False,
        "storageAuthorization": False, "fullAutoAllowed": False,
    }
    return {**body, "binaryStageContractSha256": p.canonical_sha(body)}
