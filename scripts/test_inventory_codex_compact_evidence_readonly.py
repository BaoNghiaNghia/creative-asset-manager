"""Offline compact evidence contract; no workbook, DB, provider or CLI calls."""
import copy
import hashlib
import json
from unittest.mock import Mock

import pytest

from app.modules.inventory.ai import codex_cli_gateway as wd
from app.modules.inventory.ai.gateway import InventoryAiGatewayError


def cells(n):
    return [
        {"sheet": "Synthetic stock", "cell": f"A{i+1}",
         "raw_value": [None, False, 0, 17.5, "Nguyen lieu", "=untrusted text"][i % 6],
         "formula": "=B1+C1" if i % 3 == 0 else None,
         "evidence_hash": hashlib.sha256(str(i).encode()).hexdigest()}
        for i in range(n)
    ]


def history(name="read_range", n=12):
    response = {"sheet": "Synthetic stock", "cells": cells(n)}
    if name == "read_range":
        response["range"] = "'Synthetic stock'!A1:A" + str(n)
    return [{"role": "user", "parts": [{"text": "Synthetic evidence only"}]},
            {"role": "model", "parts": [{"functionCall": {"name": name, "args": {}}}]},
            {"role": "user", "parts": [{"functionResponse": {"name": name, "response": response}}]}]


def result(h):
    return h[-1]["parts"][0]["functionResponse"]["response"]


def decode(response):
    assert response["cell_encoding"] == "sheet-shared-columnar-v1"
    out = {k: v for k, v in response.items()
           if k not in ("cell_encoding", "cell_columns", "cell_rows")}
    out["cells"] = [{"sheet": response["sheet"], **dict(zip(response["cell_columns"], row, strict=True))}
                    for row in response["cell_rows"]]
    return out


@pytest.mark.parametrize("name", ["read_range", "read_cells"])
def test_lossless_roundtrip_and_input_unchanged(name):
    raw = history(name)
    before = copy.deepcopy(raw)
    compact = wd._compact_evidence_history(raw)
    assert raw == before
    assert compact[:2] == before[:2]
    assert decode(result(compact)) == result(before)
    assert json.dumps(decode(result(compact)), sort_keys=True, ensure_ascii=False) == json.dumps(
        result(before), sort_keys=True, ensure_ascii=False)


@pytest.mark.parametrize("kind", ["unknown_tool", "mixed_sheet", "extra_cell_field",
                                  "extra_response_field", "error_response", "model_role",
                                  "small", "invalid_formula", "missing_hash"])
def test_unknown_shape_preserved(kind):
    raw = history(n=3 if kind == "small" else 12)
    r = result(raw)
    if kind == "unknown_tool":
        raw[-1]["parts"][0]["functionResponse"]["name"] = "other"
    elif kind == "mixed_sheet":
        r["cells"][0]["sheet"] = "Another sheet"
    elif kind == "extra_cell_field":
        r["cells"][0]["extra"] = "must retain"
    elif kind == "extra_response_field":
        r["extra"] = "must retain"
    elif kind == "error_response":
        raw[-1]["parts"][0]["functionResponse"]["response"] = {"accepted": False, "error": "limit"}
    elif kind == "model_role":
        raw[-1]["role"] = "model"
    elif kind == "invalid_formula":
        r["cells"][0]["formula"] = 12
    elif kind == "missing_hash":
        del r["cells"][0]["evidence_hash"]
    before = copy.deepcopy(raw)
    assert wd._compact_evidence_history(raw) == before
    assert raw == before


def test_large_synthetic_history_fits_existing_limit_without_data_loss(monkeypatch):
    raw = history(n=3500)
    compact = wd._compact_evidence_history(raw)
    limit = wd.MAX_PROMPT_BYTES // 2
    size = lambda v: len(wd._safe_json(v, size_limit=10_000_000).encode("utf-8"))
    old, new = size(raw), size(compact)
    print(f"synthetic evidence: cells=3500 original_bytes={old} compact_bytes={new} limit={limit}")
    assert old > limit >= new
    assert new < old * 0.75
    assert decode(result(compact)) == result(raw)
    with pytest.raises(InventoryAiGatewayError, match="inventory_codex_context_too_large"):
        wd._safe_json(raw, size_limit=limit)
    client = wd.RuntimeInventoryCodexGateway(wd.CodexCliConfig("/fixture", "/fixture/bin"))
    fake = Mock(return_value={"calls": [{"name": "get_workbook_metadata", "arguments_json": "{}"}], "reason": "fixture"})
    monkeypatch.setattr(client, "_invoke", fake)
    output = client.generate_tool_turn(tenant_id="fixture", contents=raw,
        function_declarations=[{"name": "get_workbook_metadata", "parameters": {"type": "object"}}],
        provider="codex_cli", model=wd.DEFAULT_MODEL)
    assert output.calls[0].name == "get_workbook_metadata"
    prompt = fake.call_args.args[0]
    assert "cell_encoding=sheet-shared-columnar-v1" in prompt
    encoded = json.loads(prompt.split("PRIOR_TURNS_JSON:\n", 1)[1])
    assert decode(result(encoded)) == result(raw)
    assert len(prompt.encode("utf-8")) <= wd.MAX_PROMPT_BYTES


def test_oversize_compact_history_still_fails_before_cli(monkeypatch):
    raw = history(n=10000)
    client = wd.RuntimeInventoryCodexGateway(wd.CodexCliConfig("/fixture", "/fixture/bin"))
    fake = Mock()
    monkeypatch.setattr(client, "_invoke", fake)
    with pytest.raises(InventoryAiGatewayError, match="inventory_codex_context_too_large"):
        client.generate_tool_turn(tenant_id="fixture", contents=raw,
            function_declarations=[{"name": "get_workbook_metadata", "parameters": {"type": "object"}}],
            provider="codex_cli", model=wd.DEFAULT_MODEL)
    fake.assert_not_called()
