"""Local fixtures only. Preserve tenant, master, receipt and variant identity."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from app.modules.etsy_spy import picked_colors as pc, picked_fleet as pf
from app.modules.etsy_spy import sms_color_v3 as colors, sms_mockup_incremental as inc
from app.modules.etsy_spy import sms_mockup_sync as sync
from app.modules.etsy_spy.garment_color_observation import _base

SHADES = ["Pepper", "Brick", "Moss", "Blue Jean", "Grey", "Bay", "Sandstone"]
MASTER = "b"*64
VIDEO = "f"*64
OPTS = dict(idea_id="11111111-1111-1111-1111-111111111111",
            target_id="22222222-2222-2222-2222-222222222222",
            shop=inc.SHOP, allow_low_resolution=True)


def fixture():
    rows = []
    plan = dict(pack="sp-"+"a"*40, design=MASTER, source="d"*64, placement="front",
                visual_policy=pf.VISUAL, state="complete", saved={}, qa={})
    palette = dict(shades=SHADES, plan_sha="c"*64,
        scope=pc.scope("tenant", "4575929577", plan["pack"], MASTER, plan["source"], "front"))
    plan[pc.KEY] = palette
    for i in range(1, 11):
        image = f"{i:064x}"
        child = f"sg-{i:040x}"
        row = SimpleNamespace(tenant_id="tenant", listing_key="4575929577",
            garment_code="C1717", pack_id=plan["pack"], slot=i, source_job_id=child,
            design_sha256=MASTER, source_sha256=plan["source"], placement="front",
            output_sha256=image, drive_file_id=f"verifiedOriginal{i:03}",
            drive_thumbnail_id=f"originalThumb{i:03}", native_width=1254, native_height=1254)
        row.sms_color_metadata = {pc.KEY: pc.evidence(row, palette)}
        row.garment_color_observation = dict(_base("C1717", i, image, image, "original"),
            status="review" if i!=3 else "not_applicable")
        rows.append(row)
        plan["saved"][str(i)] = ["runner", "token-hash", child, image]
        plan["qa"][str(i)] = image
    return rows, plan


def project(rows, plan, master=MASTER, video=VIDEO):
    return sync.project(rows, master, picked_plan=plan, video_sha=video)["packs"][0]


def links(rows):
    return {r.slot:dict(url="https://drive.google.com/uc?export=download&id="+r.drive_file_id,
        output_sha256=r.output_sha256, verified_original=True) for r in rows}


def snapshot(n=0, labels=None, choices=SHADES):
    return dict(files=[{"file":f"mockup_{s}.png", "position":s} for s in range(1,n+1)],
        colors=labels or {}, gallery=min(n,9) or None, color_choices=choices)


def test_current_ten_6_plus_4_exact_names_and_retry():
    rows, plan = fixture()
    pack = project(rows[::-1],plan)
    assert pack["verified_ten"] and not pack["full_v13"]
    assert pack["unique_color_count"] == 7 and pack["color_metadata_count"] == 10
    assert pack["photos"][2]["metadata"]["role"] == "infographic"
    assert not pack["ready_for_mockup_review"] and pack["preview_only_count"] == 10
    with pytest.raises(ValueError, match="low_resolution"):
        inc.plan_next(pack,None,snapshot(),links(rows),**dict(OPTS,allow_low_resolution=False))
    live = snapshot()
    state = None
    for end in (6,10):
        op, status = inc.plan_next(pack,state,live,links(rows),**OPTS)
        target = op["payload"]["targets"][0]
        assert len(target["image_urls"]) == (6 if end==6 else 4)
        assert all(url in target["image_urls"] for url in target["mockup_colors"])
        assert op["expected_count"] == end and op["warnings"] == []
        state = inc.reserve(status, op)
        with pytest.raises(ValueError, match="pending_sms"):
            inc.plan_next(pack,state,live,links(rows),**OPTS)
        live = snapshot(end, op["expected_colors"])
        state = inc.record(state, op["operation_id"],live,outcome="applied")
        assert not state["last_warnings"]
    assert live["colors"] == dict(zip(["1","5","6","7","8","9","10"],SHADES))
    assert live["gallery"] == 9
    assert inc.plan_next(pack,state,live,{},**OPTS)[0]["state"] == "nothing_to_send"
    live["files"][0]["file"] = "replaced.png"
    with pytest.raises(ValueError, match="identity_changed"):
        inc.plan_next(pack,state,live,{},**OPTS)


def test_exact_match_only_conflict_and_operator():
    rows, plan = fixture()
    rows[5].garment_color_observation.update(status="candidate",candidate_name="Grey",
        candidate_hex=sync.resolve_color("C1717","Grey")["hex"])
    pack = project(rows,plan)
    assert pack["observed_color_review_slots"] == [6]
    with pytest.raises(ValueError, match="observed_garment_color_requires_review"):
        inc.plan_next(pack,None,snapshot(),links(rows),**OPTS)
    colors.set_assignment(rows[5],"Moss")
    pack = project(rows,plan)
    assert pack["photos"][5]["metadata"]["color_source"] == "operator_verified"
    assert inc.plan_next(pack,None,snapshot(),links(rows),**OPTS)[0]["expected_colors"]["6"] == "Moss"
    with pytest.raises(ValueError, match="choices"):
        inc.plan_next(pack,None,snapshot(choices=[]),links(rows),**OPTS)
    with pytest.raises(ValueError, match="untracked"):
        inc.plan_next(pack,None,snapshot(1),links(rows),**OPTS)


def test_incomplete_history_stale_missing_identity_never_fall_back():
    rows, plan = fixture()
    cases = [project(rows,None),project(rows,plan,video=None),project(rows,plan,master="e"*64),
             project(rows[:9],plan),project(rows,dict(plan,qa={})),project(rows,dict(plan,state="review"))]
    for field,value in [("output_sha256","a"*64),("tenant_id","other"),("sms_color_metadata",{}),
                        ("drive_file_id",rows[0].drive_file_id),("source_job_id","other")]:
        changed = deepcopy(rows)
        setattr(changed[4],field,value)
        cases.append(project(changed,plan))
    for p in cases:
        assert not p["verified_ten"] and not inc.eligible(p)
        with pytest.raises(ValueError):
            inc.plan_next(p,None,snapshot(),links(rows),**OPTS)


def test_full_ten_and_exact_sha():
    rows, plan = fixture()
    for r in rows:
        r.native_width = r.native_height = 2000
    p = project(rows,plan)
    args = dict(shop=inc.SHOP,target_id=OPTS["target_id"])
    preview = sync.plan_chunks(p,links(rows),SHADES,**args)
    assert preview["ordered_slots"] == list(range(1,11))
    assert [c["expected_after_mockups"] for c in preview["chunks"]] == [6,10]
    assert preview["unique_colors"] == 7 and preview["gallery"] == 9
    bad = links(rows)
    bad[1]["output_sha256"]="9"*64
    with pytest.raises(ValueError, match="unverified"):
        inc.plan_next(p,None,snapshot(),bad,**OPTS)
    with pytest.raises(ValueError, match="unresolved"):
        sync.plan_chunks(p,links(rows),SHADES[1:],**args)

def test_missing_last_shade_stops_first_batch_and_legacy_is_rejected():
    rows, plan = fixture()
    pack = project(rows, plan)
    with pytest.raises(ValueError, match="target_color_choice_unresolved"):
        inc.plan_next(pack, None, snapshot(choices=SHADES[:-1]), links(rows), **OPTS)
    legacy = dict(pack, full_v13=True, ready_for_mockup_review=True)
    legacy.pop("verified_ten")
    assert not inc.eligible(legacy)
    with pytest.raises(ValueError, match="verified_ten_required"):
        sync.plan_chunks(legacy, links(rows), SHADES, target_id=OPTS["target_id"], shop=inc.SHOP)
    for row in rows:
        row.sms_color_metadata = {}
    assert sync.project(rows, MASTER)["packs"] == []


def test_partial_readback_and_cancel_retry_with_live_color_map():
    rows, plan = fixture()
    p = project(rows, plan)
    first, state = inc.plan_next(p,None,snapshot(),links(rows),**OPTS)
    pending = inc.reserve(state, first)
    with pytest.raises(ValueError, match="reconcile"):
        inc.record(pending, first["operation_id"], snapshot(1), outcome="not_applied")
    cancelled = inc.record(pending, first["operation_id"], snapshot(), outcome="not_applied")
    assert cancelled["pending"] is None
    current = snapshot(3, {"1":SHADES[0]})
    prefix = inc.record(pending, first["operation_id"], current, outcome="partially_applied")
    assert len(prefix["received"]) == 3 and "partial_append_reconciled" in prefix["last_warnings"]
    assert prefix["sms_image_bytes_verified"] is False
    op,_=inc.plan_next(p,prefix,current,links(rows),**OPTS)
    assert [r["slot"] for r in op["additions"]] == [4,5,6,7,8,9]
    with pytest.raises(ValueError,match="conflict"):
        inc.plan_next(p,prefix,snapshot(3,{"1":SHADES[2]}),links(rows),**OPTS)
    with pytest.raises(ValueError):
        inc.plan_next(p,prefix,snapshot(3,{"2":SHADES[0]}),links(rows),**OPTS)
    stale = snapshot(3)
    stale["files"][0]["file"] = "other"
    with pytest.raises(ValueError):
        inc.plan_next(p,prefix,stale,links(rows),**OPTS)
    plan,_=inc.plan_next(p,prefix,snapshot(3),links(rows),**OPTS)
    assert plan["payload"]["targets"][0]["mockup_colors"]["1"] == SHADES[0]
