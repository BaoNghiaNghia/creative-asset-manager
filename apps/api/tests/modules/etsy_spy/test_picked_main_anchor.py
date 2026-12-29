from types import SimpleNamespace as Row
import pytest
from app.modules.etsy_spy import picked_main_anchor as a


def test_seven_names_and_rebuild_scope():
    names = list(a.AVAILABLE)
    photos = [Row(slot=n, created_at=n) for n in range(1,11)]
    photos[2].created_at=20
    assert a.changes(photos, names) == (names, [])
    names[1]="Brick"
    assert not a.valid(names)
    assert a.changes(photos, names) == (list(a.AVAILABLE), [3,5])
    photos[0].created_at=8
    assert a.changes(photos, names)[1] == [3,4,5,6,7]
    photos[0].created_at=12
    assert a.changes(photos,names)[1] == [3,4,5,6,7,8,9,10]
    names[1],names[0]=names[0],names[1]
    with pytest.raises(ValueError):
        a.changes(photos,names)
    assert a.changes(photos,names,replace_primary=True)[1] == list(range(1,11))
    with pytest.raises(ValueError):
        a.grant({"anchor_shades":names})


def test_exact_main_and_invalidation():
    d=dict(qa={str(n):str(n) for n in range(1,11)},visual_passes={"1":"1"})
    for slot in [2,4,5,6,7,8,9,10,3]:
        d["slot"]=slot
        a.bind(d)
    assert a.ready(d)
    for slot in ("1","4","5","6","7"):
        assert not a.ready(dict(d,qa={**d["qa"], slot:"changed"}))
    assert not a.ready(dict(d,main_inputs={**d["main_inputs"],"10":"prior"}))
    with pytest.raises(ValueError):
        a.bind(dict(slot=8,qa={"1":"new"}, visual_passes={"1":"old"}))


def test_revision_requires_exact_batch():
    from app.operations.picked_main_refresh import apply
    with pytest.raises(ValueError,match="changed scope"):
        apply(None,"tenant",{}, "invalid", set())


def test_strict_merchant_override_and_missing_image():
    with pytest.raises(ValueError):
        a.changes([],list(a.AVAILABLE))
    assert a.valid(list(a.AVAILABLE))
    assert not a.valid([a.AVAILABLE[0]]*7)
    assert a.grant({"anchor_shades":list(a.AVAILABLE)})["choices"] == list(a.C1717_AVAILABLE)
