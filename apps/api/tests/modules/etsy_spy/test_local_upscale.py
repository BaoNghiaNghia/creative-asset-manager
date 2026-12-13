"""Offline contract tests. No Drive or provider access."""
import io
from types import SimpleNamespace
import pytest
from PIL import Image
from app.modules.etsy_spy import local_upscale as local
from app.modules.etsy_spy.design_artifacts import project_design_assets

EVIDENCE = dict(original_sha256="a"*64, source_width=992, source_height=467,
                output_width=1600, output_height=753, method="alpha_aware_lanczos",
                source_review_required=True)


def png(mode="RGBA", size=(1600, 753)):
    out = io.BytesIO()
    Image.new(mode, size).save(out, "PNG")
    return out.getvalue()


def test_strict_local_receipt():
    assert local.validate(EVIDENCE, "b"*64, png()) == EVIDENCE
    mapped = {"artwork_kind":local.KIND, local.KIND:EVIDENCE}
    assert local.same_evidence(mapped, EVIDENCE)
    assert not local.same_evidence(mapped, {**EVIDENCE, "source_review_required":False})
    assert not local.same_evidence(mapped, None)
    assert not local.same_evidence({"artwork_kind":"native_master_v2"}, EVIDENCE)
    assert local.same_evidence({}, None)


@pytest.mark.parametrize("change", [
    {"source_width":1001}, {"source_height":63}, {"source_width":True},
    {"original_sha256":"b"*64}, {"original_sha256":"x"*64}, {"source_review_required":1},
    {"method":"redraw"}, {"output_height":754}, {"output_width":1599}, {"approved":True},
])
def test_invalid_evidence(change):
    with pytest.raises(ValueError):
        local.validate({**EVIDENCE, **change}, "b"*64)


@pytest.mark.parametrize("data", [b"", png("RGB"), png(size=(1600, 756))])
def test_bad_png(data):
    with pytest.raises(ValueError):
        local.validate(EVIDENCE, "b"*64, data)


def test_projection():
    mapped = dict(artwork_kind=local.KIND, local_upscale_v1=EVIDENCE, id="b"*24,
                  position="front", variant=1, method="imagegen", output_sha256="b"*64)
    job = SimpleNamespace(id="job", entity_id="listing", payload_json={"design_assets":[mapped]})
    item, = project_design_assets(job)
    assert item["artwork_kind"] == local.KIND and item["manual_qa_required"]
    assert item[local.KIND]["source_review_required"] and not item["print_ready"]
    assert "native_width" not in item
    mapped[local.KIND] = {}
    assert project_design_assets(job) == []
