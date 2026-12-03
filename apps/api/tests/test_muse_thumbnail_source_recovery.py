"""Same-byte thumbnail overrides are not new artwork; fail closed otherwise."""
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.modules.muse_bridge import latest_artwork as v

URL = "https://i.etsystatic.com/source.jpg"
SHA = "a" * 64
SOURCE_SHA = "b" * 64
ASSET = "c" * 24


def row(payload, status="completed"):
    return SimpleNamespace(id=str(uuid4()), status=status,
                           cancellation_requested=False, payload_json=payload)


def fixture():
    master = {"id": ASSET, "variant": 1, "position": "front",
              "method": "imagegen", "artwork_kind": "native_master_v2",
              "source_sha256": SOURCE_SHA, "output_sha256": SHA}
    saved = row({"source": {"url": URL}, "design_assets": [master]})
    retry = row({"source": {"url": URL}, "retry": {
        "source_job_id": saved.id, "asset_id": ASSET,
        "output_sha256": SHA, "position": "front", "variant": 1},
        "result": {"status": "needs_ai", "reason": "imagegen_extension_queued",
                   "source_sha256": "d" * 64, "output_sha256": None}})
    override = row({"source": {"url": URL}, "thumbnail_override_url": URL,
        "retry": {"kind": "thumbnail_override"},
        "result": {"status": "needs_ai", "reason": "imagegen_extension_queued",
                   "source_sha256": SOURCE_SHA, "output_sha256": None}})
    return override, retry, saved


def test_exact_bytes_override_restores_previous_approved_master():
    override, retry, saved = fixture()
    chosen = v.choose([override, retry, saved])
    assert chosen.state == "saved"
    assert chosen.job_id == saved.id and chosen.digest == SHA
    assert chosen.asset_id == ASSET
    assert v.choose([override, saved]).digest == SHA


@pytest.mark.parametrize("change", ["different_bytes", "different_url", "missing_override",
    "pending", "different_asset", "unknown", "back", "ambiguous", "invalid_result",
    "older_pending", "older_override_mismatch", "new_non_front", "malformed_asset"])
def test_thumbnail_recovery_does_not_weaken_existing_fences(change):
    override, retry, saved = fixture()
    if change == "different_bytes":
        override.payload_json["result"]["source_sha256"] = "e" * 64
    elif change == "different_url":
        override.payload_json["source"]["url"] = "https://i.etsystatic.com/other.jpg"
        override.payload_json["thumbnail_override_url"] = override.payload_json["source"]["url"]
    elif change == "missing_override":
        del override.payload_json["thumbnail_override_url"]
    elif change == "pending":
        override.status = "pending"
    elif change == "different_asset":
        retry.payload_json["retry"]["asset_id"] = "e" * 24
    elif change in ("unknown", "back"):
        saved.payload_json["design_assets"][0]["position"] = change
    elif change == "ambiguous":
        other = deepcopy(saved.payload_json["design_assets"][0])
        other.update(id="e"*24, output_sha256="e"*64, variant=2)
        saved.payload_json["design_assets"].append(other)
    elif change == "invalid_result":
        override.payload_json["result"]["reason"] = "unknown"
    elif change == "older_pending":
        retry.status = "processing"
    elif change == "older_override_mismatch":
        retry.payload_json = deepcopy(override.payload_json)
        retry.payload_json["result"]["source_sha256"] = "e"*64
    elif change == "new_non_front":
        override.payload_json["design_assets"] = [{**saved.payload_json["design_assets"][0],
                                                     "position": "back"}]
    elif change == "malformed_asset":
        saved.payload_json["design_assets"][0]["output_sha256"] = "invalid"
    assert v.choose([override, retry, saved]).state != "saved"


def test_new_native_master_remains_authoritative():
    override, retry, saved = fixture()
    override.payload_json["design_assets"] = [{**saved.payload_json["design_assets"][0],
                                                "output_sha256": "e"*64}]
    assert v.choose([override, retry, saved]).digest == "e"*64
