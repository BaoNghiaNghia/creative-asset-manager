"""Exact Extension receipt color recovery. Agent-reported plan, not pixel or SMS certification."""
from __future__ import annotations

import re
from .sms_mockup_sync import catalog, resolve_color, metadata, CONTRACT, SHA

SCHEMA = "CAM_EXTENSION_COLOR_EVIDENCE_V1"
WIRE_SCHEMA = "cam-listing-image-color-v1"
JOB = re.compile(r"sg-[a-f0-9]{40}\Z")
ROLE_NAMES = {1: {"on_body_hero", "folded_main"}, 2: {"ink_macro"},
              3: {"worn_print_closeup"}, 4: {"folded_editorial", "on_body_base"},
              **{i: {"on_body_colorway"} for i in range(5, 13)},
              13: {"multi_color_infographic"}}


def claim(payload, *, sku, slot, image_sha, design_sha, source_sha, source_job, expected_slots):
    """The existing flat wire schema is only a declaration of the planned color."""
    if (payload.get("image_metadata_schema") != WIRE_SCHEMA or
            not isinstance(source_job, str) or not JOB.fullmatch(source_job) or
            expected_slots not in (10, 13) or type(slot) is not int or
            not 1 <= slot <= expected_slots or
            payload.get("image_role") not in ({"multi_color_infographic"} if expected_slots == 10 and slot == 3 else ROLE_NAMES[slot]) or
            not all(isinstance(s, str) and SHA.fullmatch(s) for s in (image_sha, design_sha, source_sha))):
        raise ValueError("extension_color_identity_invalid")
    if sku not in catalog()["garments"] or payload.get("sms_product_id") != catalog()["garments"][sku]["product_id"]:
        raise ValueError("extension_sms_product_mismatch")
    role_contract = payload.get("role_contract")
    if role_contract is not None:
        if role_contract != CONTRACT or expected_slots != 13:
            raise ValueError("extension_color_contract_invalid")
        if (slot == 1 and payload["image_role"] != "on_body_hero") or (slot == 4 and payload["image_role"] != "folded_editorial"):
            raise ValueError("extension_color_role_mismatch")
    if slot == 13 or (expected_slots == 10 and slot == 3):
        if (payload.get("color_name") is not None or payload.get("color_hex") is not None
                or payload.get("color_match_status") != "not_applicable_multi_color"):
            raise ValueError("extension_infographic_color_invalid")
        c = {"name": None, "hex": None}
    else:
        if (payload.get("color_source") != "sms_product_information_snapshot" or
                payload.get("color_match_status") != "catalog_matched_not_pixel_verified"):
            raise ValueError("extension_color_evidence_invalid")
        c = resolve_color(sku, payload.get("color_name"))
        if (not c["hex"] or not isinstance(payload.get("color_hex"), str) or
                c["hex"].casefold() != payload["color_hex"].casefold()):
            raise ValueError("extension_color_hex_mismatch")
    evidence = {"schema": SCHEMA, "garment_code": sku, "slot": slot,
                "expected_slots": expected_slots, "source_job_id": source_job,
                "output_sha256": image_sha, "design_sha256": design_sha,
                "source_sha256": source_sha, "role_contract": role_contract,
                "image_role": payload["image_role"], "color_name": c["name"],
                "color_hex": c["hex"], "color_source": "extension_reported"}
    # Only an explicitly identified current V13 contract gets canonical V13
    # metadata. Old 10/13 packs are still shown but not silently promoted.
    if role_contract == CONTRACT:
        return {**metadata(sku=sku, slot=slot, design_sha=design_sha,
                          image_sha=image_sha, color_name=c["name"], source="generation_plan"),
                "extension_plan": evidence}
    return {"extension_plan": evidence}


def row_plan(row):
    raw = getattr(row, "sms_color_metadata", None)
    if not isinstance(raw, dict):
        return None
    evidence = raw.get("extension_plan")
    if not isinstance(evidence, dict) or evidence.get("schema") != SCHEMA:
        return None
    if any(evidence.get(k) != getattr(row, attr, None) for k, attr in (
        ("garment_code", "garment_code"), ("slot", "slot"), ("source_job_id", "source_job_id"),
        ("output_sha256", "output_sha256"), ("design_sha256", "design_sha256"),
        ("source_sha256", "source_sha256"))):
        return None
    if not JOB.fullmatch(str(evidence.get("source_job_id") or "")):
        return None
    if row.slot == 13 or (row.slot == 3 and evidence.get("expected_slots") == 10):
        return None
    try:
        c = resolve_color(row.garment_code, evidence.get("color_name"))
        if (not c.get("hex") or str(evidence.get("color_hex", "")).casefold() != c["hex"].casefold()
                or evidence.get("color_source") != "extension_reported"):
            return None
        return evidence
    except (ValueError, TypeError):
        return None


def merge(row, incoming):
    """Never overwrite the original plan, independently confirmed color, or provenance."""
    from .sms_color_v3 import base_metadata
    old = getattr(row, "sms_color_metadata", None) or {}
    if not isinstance(old, dict):
        raise ValueError("extension_color_existing_metadata_invalid")
    current = base_metadata(old)
    proposed = base_metadata(incoming)
    if current and proposed:
        for key in ("schema", "role_contract", "role", "slot", "garment_code",
                    "output_sha256", "design_sha256", "color_name"):
            if current.get(key) != proposed.get(key):
                raise ValueError("extension_color_existing_plan_conflict")
    if current and current.get("color_name") != incoming["extension_plan"]["color_name"]:
        raise ValueError("extension_color_existing_plan_conflict")
    prior = old.get("extension_plan")
    if prior and prior != incoming["extension_plan"]:
        # An earlier flat declaration can gain an explicitly identified
        # current role contract, but neither identity nor shade can change.
        upgrade = (isinstance(prior, dict) and prior.get("role_contract") is None
                   and incoming["extension_plan"].get("role_contract") == CONTRACT
                   and {**prior, "role_contract": CONTRACT} == incoming["extension_plan"])
        if not upgrade:
            raise ValueError("extension_color_existing_evidence_conflict")
    out = {**old, **({} if current else (proposed or {})),
           "extension_plan": incoming["extension_plan"]}
    return out
