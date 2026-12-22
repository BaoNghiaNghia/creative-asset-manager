from copy import deepcopy
from types import SimpleNamespace as Photo

import pytest

from app.operations import picked_main_refresh as op


def setup_photos():
    photos = [Photo(slot=n, created_at=n, output_sha256=str(n) * 64) for n in range(1, 11)]
    photos[0].created_at = 3
    photos[2].created_at = 11
    data = dict(state="complete", stock_main=True, anchor_version=op.policy.VERSION,
                anchor_shades=list(op.policy.AVAILABLE), render_policy=op.pf.SKILL_ONLY,
                qa={str(i.slot): i.output_sha256 for i in photos},
                visual_passes={"1": photos[0].output_sha256})
    for n in (4, 5, 6, 7, 8, 9, 10, 3):
        data["slot"] = n
        op.policy.bind(data)
    return data, photos


def test_only_old_detail_can_be_rejected():
    data, photos = setup_photos()
    before = deepcopy(data)
    assert op.stale_detail(data, photos, "2" * 64) == [2]
    assert before == data
    for mismatch in ("", "1" * 64, "2" * 12):
        with pytest.raises(ValueError):
            op.stale_detail(data, photos, mismatch)
    with pytest.raises(ValueError):
        op.stale_detail(data, photos[1:], "2" * 64)
    photos[1].created_at = 4
    with pytest.raises(ValueError):
        op.stale_detail(data, photos, "2" * 64)


@pytest.mark.parametrize("change", [dict(state="review"), dict(stock_main=None),
                                    dict(anchor_version=None), dict(panel_inputs={}),
                                    dict(visual_passes={}), dict(render_policy=None),
                                    dict(anchor_shades=["Brick"])])
def test_reject_unproven_anchors(change):
    data, photos = setup_photos()
    with pytest.raises(ValueError):
        op.stale_detail({**data, **change}, photos, "2" * 64)


def test_reference_and_card_after_detail_replacement():
    data, photos = setup_photos()
    del data["qa"]["2"]
    data["slot"] = 2
    op.policy.bind(data)
    assert data["main_inputs"]["2"] == data["qa"]["1"]
    assert op.policy.ready(data)
    with pytest.raises(ValueError):
        op.stale_detail(data, photos, "2" * 64)


def test_exclusive_scope():
    for scope, primary, detail, expedite in [
        (set(), False, None, True), ({"1", "2"}, False, "2" * 64, False),
        ({"1"}, True, "2" * 64, False), ({"1"}, False, "2" * 64, True),
        ({"1"}, True, None, True), (set(), False, "2" * 64, False),
    ]:
        with pytest.raises(ValueError, match="invalid selection"):
            op.inspect(None, "tenant", scope, primary, detail=detail, expedite=expedite)


def test_priority_only_for_unclaimed_waiting_main():
    d = dict(state="available", pack="v2", slot=1, saved={}, qa={}, retry_at=0,
             anchor_version=op.policy.VERSION, render_policy=op.pf.SKILL_ONLY,
             anchor_shades=list(op.policy.AVAILABLE),
             renewal=dict(children=["sent"], fingerprint="check", priority=0))
    archive = dict(replacement="v2", fingerprint="check", target=d["anchor_shades"],
                   children=["sent"], redo=list(range(1, 11)))
    before = deepcopy(d)
    updated = op.prioritize_waiting(d, archive)
    assert d == before
    assert updated == {**before, "renewal": {**before["renewal"], "priority": -2}}
    for change in (updated, dict(reason="unconfirmed"), dict(saved={"1": True}),
                   dict(state="started"), dict(child="sent"), dict(retry_at=123), dict(slot=2)):
        with pytest.raises(ValueError):
            op.prioritize_waiting({**d, **change}, archive)
    for change in (dict(children=[]), dict(fingerprint="new"), dict(replacement="old"),
                   dict(target=[]), dict(redo=[2])):
        with pytest.raises(ValueError):
            op.prioritize_waiting(d, {**archive, **change})
