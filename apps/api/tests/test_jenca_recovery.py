"""All transports and wallets are offline fixtures."""
from hashlib import sha256
import os
from unittest.mock import Mock, patch

import pytest
from app.modules.muse_bridge import jenca_mcp as mcp
from app.operations import jenca_frames as frames


def server(price=688, charge=688):
    api = mcp.Jenca("fixture")
    api.connect = Mock()
    api.balance = Mock(return_value=900)

    def transport(method, path, headers, body, limit, **kw):
        if path == "/v1/check-content":
            return {}, b'{"allowed":true}'
        return {}, b'{"url":"/media/fixture"}'

    api._http = Mock(side_effect=transport)
    api.schemas = {name: {"properties": dict.fromkeys(fields), "required": fields}
                   for name, fields in zip(mcp.EXT_TOOLS, (["model", "inputs"], ["model", "inputs", "expectedCost"]))}
    api.call = Mock(side_effect=[dict(cost=price, charge=charge), {"job": {"jobId": "42"}}])
    return api


def prepare(api):
    return api.prepare(mcp.SERVER2, "9:16", 688, b"image", "image/png", "example")


def test_quote_and_single_paid_call_share_exact_inputs():
    api = server()
    args, amount = prepare(api)
    expected = dict(model=mcp.SERVER2, inputs=dict(mode="i2v", seconds="15", resolution="720p",
                    aspect_ratio="9:16", prompt="example", image_url=mcp.BASE + "/media/fixture"))
    assert api.balance.call_count == 2 and amount == 688
    api.call.assert_called_once_with("quote_extended_job", expected)
    assert args == dict(expected, expectedCost=688)
    assert api.create(args) == "42"
    assert api.call.call_count == 2
    api.call.assert_called_with("create_extended_job", args)


@pytest.mark.parametrize("price,charge,reason", [(689, 689, "price_above_cap"), (688, 689, "provider_wait"),
    (0, 0, "provider_wait"), (None, 688, "provider_wait"), ("688", 688, "provider_wait"),
    (True, 1, "provider_wait"), (688, None, "provider_wait")])
def test_bad_quote_never_submits(price, charge, reason):
    api = server(price, charge)
    with pytest.raises(mcp.PreflightHold) as err:
        prepare(api)
    assert err.value.reason == reason
    assert api.call.call_count == 1


def test_no_upload_if_tool_or_funds_missing_and_recheck_wallet():
    api = server()
    api.schemas["create_extended_job"]["properties"].pop("expectedCost")
    with pytest.raises(mcp.PreflightHold):
        prepare(api)
    api._http.assert_not_called()
    api = server()
    api.balance.side_effect = [687, 900, 687]
    with pytest.raises(mcp.PreflightHold):
        prepare(api)
    api._http.assert_not_called()
    with pytest.raises(mcp.PreflightHold):
        prepare(api)
    assert api.call.call_count == 1


def test_rejects_price_or_input_drift():
    api = server()
    args, _ = prepare(api)
    for bad in (dict(args, expectedCost=689), dict(args, expectedCost=False),
                dict(args, inputs=dict(args["inputs"], aspect_ratio="16:9")),
                dict(args, inputs=dict(args["inputs"], seconds="15s")),
                dict(args, inputs=dict(args["inputs"], image_url="https://invalid.example/media/a"))):
        with pytest.raises(mcp.Refusal):
            api.create(bad)
    assert api.call.call_count == 1


def test_ambiguous_extended_post_is_not_replayed():
    api = server()
    args, _ = prepare(api)
    api.call = Mock(side_effect=mcp.Unavailable)
    with pytest.raises(mcp.Unavailable):
        api.create(args)
    api.call.assert_called_once_with("create_extended_job", args)


def test_private_cache_is_bounded_isolated_and_checks_bytes(tmp_path, monkeypatch):
    args = ["t", "listing", "art", "pack", "main", "source", "opening"]
    key = frames.identity(*args)
    data = b"approved"
    digest = sha256(data).hexdigest()
    frames.save(tmp_path, key, digest, data)
    path, = tmp_path.iterdir()
    assert path.stat().st_mode & 0o777 == 0o600
    assert frames.load(tmp_path, key, digest) == data
    assert frames.load(tmp_path, key, "wrong") is None
    for i in range(len(args)):
        other = args.copy()
        other[i] += "2"
        assert frames.load(tmp_path, frames.identity(*other)) is None
    path.write_bytes(b"corrupt")
    assert frames.load(tmp_path, key) is None
    frames.save(tmp_path, key, digest, data)
    os.utime(path, (1, 1))
    assert frames.load(tmp_path, key) is None
    monkeypatch.setattr(frames, "KEEP", 2)
    for i in range(4):
        frames.save(tmp_path, frames.identity(*args[:-1], str(i)), digest, data)
    assert len(list(tmp_path.iterdir())) == 2
    assert not path.exists()


def test_legacy_recovery_requires_exact_approved_pixels():
    old = dict(model="xai/grok-imagine-video", hero=sha256(b"approved").hexdigest())
    with patch.object(mcp, "request", return_value=({}, b"approved")) as fetch:
        assert frames.recover(old, {"params": {"referenceImages": ["https://invalid.example/media/a"]}}) is None
        fetch.assert_not_called()
        ref = {"params": {"referenceImages": ["/media/one"]}}
        assert frames.recover(old, ref) == b"approved"
        fetch.assert_called_once_with("GET", "/media/one", {}, None, mcp.MAX_REFERENCE)
        assert frames.recover(dict(old, hero="changed"), ref) is None


def test_preflight_reports_only_phase_and_not_provider_text():
    api = server()
    for error, phase in [(mcp.Unavailable("timeout"), "extended_quote_timeout"),
                         (mcp.Refusal("private text"), "extended_quote_refused")]:
        api.call.side_effect = error
        with pytest.raises(mcp.PreflightHold) as err:
            prepare(api)
        assert err.value.phase == phase and err.value.reason == "provider_wait"


def test_extended_requests_receive_more_time_but_no_extra_calls():
    with patch.object(mcp, "request", side_effect=mcp.Unavailable) as http:
        api = mcp.Jenca("fixture", transport=http)
        for tool in ("quote_extended_job", "create_extended_job", "get_wallet"):
            with pytest.raises(mcp.Unavailable):
                api.rpc("tools/call", {"name": tool})
            assert http.call_args.kwargs.get("timeout", 15) == (15 if tool == "get_wallet" else 60)
        assert http.call_count == 3



def test_content_check_runs_before_upload_and_blocks_extended_server2():
    api = server()
    args, amount = prepare(api)
    assert [c.args[1] for c in api._http.call_args_list] == ["/v1/check-content", "/v1/media/upload"]
    assert amount == 688 and args["expectedCost"] == 688

    rejected_api = server()
    rejected_api._http = Mock(return_value=({}, b'{"allowed":false,"source":"image","category":"identity_document"}'))
    with pytest.raises(mcp.ContentRejected) as err:
        prepare(rejected_api)
    assert (err.value.source, err.value.category) == ("image", "identity_document")
    assert [c.args[1] for c in rejected_api._http.call_args_list] == ["/v1/check-content"]
    rejected_api.call.assert_not_called()

    for failure, phase in [
        (mcp.Unavailable(), "content_check_unavailable"),
        (mcp.Unavailable("timeout"), "content_check_timeout"),
    ]:
        down_api = server()
        down_api._http = Mock(side_effect=failure)
        with pytest.raises(mcp.PreflightHold) as hold:
            prepare(down_api)
        assert hold.value.reason == "provider_wait" and hold.value.phase == phase
        assert [c.args[1] for c in down_api._http.call_args_list] == ["/v1/check-content"]
        down_api.call.assert_not_called()


def test_veo_lite_8s_and_grok_15_full_extended_contracts():
    assert mcp.VEO_LITE_8S == "model-4b61eb44-9c99-4e6a-bba2-c2eff81be7e6"
    assert mcp.GROK_15_FULL == "model-8dd23ffc-a210-4392-b275-e771fa8a7d14"

    assert mcp.VEO_LITE_8S_CAP == 621 and mcp.GROK_15_FULL_CAP == 688 and mcp.SERVER2_CAP == 688
    veo_api = server(price=621, charge=621)
    veo_args, veo_amount = veo_api.prepare(mcp.VEO_LITE_8S, "9:16", 621, b"image", "image/png", "street walk")
    expected_veo = dict(
        model=mcp.VEO_LITE_8S,
        inputs=dict(
            duration="8",
            resolution="720p",
            aspect_ratio="9:16",
            prompt="street walk",
            image_url=mcp.BASE + "/media/fixture",
        ),
    )
    assert [c.args[1] for c in veo_api._http.call_args_list] == ["/v1/check-content", "/v1/media/upload"]
    veo_api.call.assert_called_once_with("quote_extended_job", expected_veo)
    assert veo_amount == 621 and veo_args == dict(expected_veo, expectedCost=621)
    assert "mode" not in veo_args["inputs"] and "seconds" not in veo_args["inputs"]
    assert veo_api.create(veo_args) == "42"
    for drifted in (
        dict(veo_args, expectedCost=622),
        dict(veo_args, inputs=dict(veo_args["inputs"], duration="15")),
        dict(veo_args, inputs=dict(veo_args["inputs"], mode="i2v")),
    ):
        with pytest.raises(mcp.Refusal):
            veo_api.create(drifted)

    over_veo = server(price=622, charge=622)
    with pytest.raises(mcp.PreflightHold) as veo_hold:
        over_veo.prepare(mcp.VEO_LITE_8S, "9:16", 688, b"image", "image/png", "street walk")
    assert veo_hold.value.reason == "price_above_cap"

    from app.operations import jenca_batch as batch
    assert batch.remaining({"state": "price_above_cap", "quote": 621, "at": 1000, "nextCheck": 1600}, 1100) == 0
    assert batch.remaining({"state": "price_above_cap", "quote": 622, "at": 1000, "nextCheck": 1600}, 1100) == 500

    grok_api = server(price=688, charge=688)
    grok_args, grok_amount = grok_api.prepare(mcp.GROK_15_FULL, "9:16", 688, b"image", "image/png", "street walk")
    expected_grok = dict(
        model=mcp.GROK_15_FULL,
        inputs=dict(
            mode="i2v",
            seconds="8",
            resolution="720p",
            aspect_ratio="9:16",
            prompt="street walk",
            image_url=mcp.BASE + "/media/fixture",
        ),
    )
    grok_api.call.assert_called_once_with("quote_extended_job", expected_grok)
    assert grok_amount == 688 and grok_args == dict(expected_grok, expectedCost=688)
    assert grok_api.create(grok_args) == "42"
    with pytest.raises(mcp.Refusal):
        grok_api.create(dict(grok_args, inputs=dict(grok_args["inputs"], seconds="15")))

    digest = sha256(b"approved-frame").hexdigest()
    remote_ext = {"params": {"inputs": {"image_url": mcp.BASE + "/media/opening-veo"}}}
    with patch.object(mcp, "request", return_value=({}, b"approved-frame")) as fetch:
        for ext_model in (mcp.VEO_LITE_8S, mcp.GROK_15_FULL, mcp.SERVER2):
            assert frames.recover({"model": ext_model, "hero": digest}, remote_ext) == b"approved-frame"
        assert fetch.call_count == 3


def test_muse_backup_uses_native_720p_start_frame_and_pins_quoted_cost():
    from app.operations import jenca_auto as auto

    assert auto.PRIMARY == mcp.VEO_LITE_8S and auto.BACKUP == mcp.MUSE_2_8S
    assert auto.BACKUP == "model-dd462a63-1dcb-466f-a3a0-a82a214db2ac"
    assert mcp.GROK_15_FULL in auto.MODELS and mcp.GROK_15_FULL not in auto.SUBMIT_MODELS
    api = server(price=279, charge=279)
    args, cost = api.prepare(auto.BACKUP, "9:16", 279, b"image", "image/png", "walk")
    expected = dict(model=auto.BACKUP, inputs=dict(
        mode="i2v", duration="8", aspect_ratio="9:16", audio="none", upscale4k="goc",
        prompt="walk", image_url=mcp.BASE + "/media/fixture"))
    api.call.assert_called_once_with("quote_extended_job", expected)
    assert cost == 279 and args == dict(expected, expectedCost=279)
    for bad in (dict(args, expectedCost=280), dict(args, inputs=dict(args["inputs"], audio="sound")),
                dict(args, inputs=dict(args["inputs"], mode="ref")),
                dict(args, inputs=dict(args["inputs"], resolution="720p"))):
        with pytest.raises(mcp.Refusal):
            api.create(bad)
    assert api.create(args) == "42"
    assert api.call.call_count == 2
    api.call.assert_called_with("create_extended_job", args)


def test_muse_price_above_cap_honors_backoff_even_below_veo_cap():
    from app.operations import jenca_batch as batch

    api = server(price=280, charge=280)
    with pytest.raises(mcp.PreflightHold) as error:
        api.prepare(mcp.MUSE_2_8S, "9:16", 621, b"image", "image/png", "walk")
    assert error.value.reason == "price_above_cap"
    assert api.call.call_count == 1
    status = dict(state="price_above_cap", model=mcp.MUSE_2_8S, quote=280, at=1000, nextCheck=1600)
    assert batch.remaining(status, 1100) == 500
