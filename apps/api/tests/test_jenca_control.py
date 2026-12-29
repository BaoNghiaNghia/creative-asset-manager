"""Non-billable integration and local credential isolation tests."""
import base64
import json
import os
import secrets
from unittest.mock import Mock

import pytest

from app.modules.muse_bridge import jenca_control as control, jenca_video as video
from scripts import check_jenca_video as console


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.delenv("JENCA_API_KEY", raising=False)
    monkeypatch.delenv("CAM_JENCA_PAID_ENABLED", raising=False)
    monkeypatch.delenv("CAM_JENCA_MODE", raising=False)
    settings = dict(STATE_DIRECTORY=str(tmp_path.resolve()), CAM_MUSE_TENANT_ID="fixture",
                    CREATIVE_AI_CREDENTIAL_ENCRYPTION_KEY=base64.urlsafe_b64encode(os.urandom(32)).decode())
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    return settings


@pytest.fixture()
def token():
    return "jenca_" + "sk_" + secrets.token_hex(20)


def ok(key):
    return 131, {"9:16": 480}


def test_probe_uses_only_free_tools(token):
    client = Mock(spec_set=["connect", "balance", "quote"])
    client.balance.return_value = 131
    client.quote.return_value = ({}, 480)
    assert control.inspect_key(token, client_factory=lambda k: client) == ok(token)
    assert [m[0] for m in client.method_calls] == ["connect", "balance", "quote"]
    assert [m.args for m in client.quote.call_args_list] == [(control.MODEL, "9:16")]


def test_probe_falls_back_to_extended_veo_catalog_when_legacy_slug_retired(token):
    catalog = {
        "models": [
            {
                "id": control.mcp.VEO_LITE_8S,
                "type": "video",
                "is_active": 1,
                "is_maintenance": 0,
                "caps": {
                    "modes": ["t2v", "i2v"],
                    "durations": ["4s", "6s", "8s"],
                    "resolutions": ["720p"],
                    "aspectRatios": ["9:16", "16:9"],
                    "maxRefs": 3,
                    "livePricing": True,
                },
            }
        ],
        "pricing": [
            {
                "service_type": "video",
                "model": control.mcp.VEO_LITE_8S,
                "duration": "8s",
                "resolution": "720p",
                "sell_price": 621,
            }
        ],
    }
    client = Mock(spec_set=["connect", "balance", "quote", "_http"])
    client.balance.return_value = 1500
    client.quote.side_effect = control.mcp.Unavailable()
    client._http.return_value = ({}, json.dumps(catalog).encode("utf-8"))
    assert control.inspect_key(token, client_factory=lambda k: client) == (1500, {"9:16": 621})


def test_no_key_means_no_network(env):
    probe = Mock()
    assert control.check_once(env, now=1000, probe=probe) == "waiting_for_key"
    assert control.check_once(env, now=1060, probe=probe) == "waiting_for_key"
    probe.assert_not_called()
    assert video.contract()["order"] == ["jenca", "muse"]
    assert not video.configured()


def test_only_install_after_success(env, token):
    control.enroll(env, token, probe=ok)
    folder = control.directory(env)
    path = folder / control.KEY_FILE
    assert folder.stat().st_mode & 0o777 == 0o700
    assert path.stat().st_mode & 0o777 == 0o600
    assert token not in path.read_text()
    assert control.read_key(env) == token
    assert video.render_key() == token and not video.configured()
    probe = Mock(side_effect=control.mcp.Rejected(status=401))
    with pytest.raises(control.mcp.Rejected):
        control.enroll(env, token + "x", probe=probe)
    assert control.read_key(env) == token
    with pytest.raises(Exception):
        control.read_key(dict(env, CAM_MUSE_TENANT_ID="other"))
    path.chmod(0o644)
    assert video.render_key() is None


def test_refuse_unsafe_setup(env, token):
    probe = Mock()
    with pytest.raises(ValueError, match="paid_mode_active"):
        control.enroll(dict(env, CAM_JENCA_PAID_ENABLED="true"), token, probe=probe)
    with pytest.raises(ValueError, match="bad_key_format"):
        control.enroll(env, "invalid", probe=probe)
    probe.assert_not_called()
    assert not (control.directory(env) / control.KEY_FILE).exists()


def test_monitor_detects_new_key_without_restart(env, token):
    probe = Mock(side_effect=ok)
    control.check_once(env, now=1000, probe=probe)
    control.enroll(env, token, probe=ok)
    for now in (1060, 1120, 4659):
        assert control.check_once(env, now=now, probe=probe) == "connected"
    probe.assert_called_once_with(token)
    assert control.check_once(env, now=4660, probe=probe) == "connected"
    assert probe.call_count == 2
    path = control.directory(env) / "status.json"
    assert set(json.loads(path.read_text())) == {"status", "heartbeat", "checked", "generation", "nextCheck", "profile"}
    assert token not in path.read_text()


@pytest.mark.parametrize("error,state,delay", [
    (control.mcp.Rejected(status=401), "authentication_failed", 300),
    (control.mcp.Rejected(status=429, delay=900), "provider_unavailable", 900),
    (OSError(), "check_failed", 300),
])
def test_degraded_monitor_never_falls_back_to_render(env, token, error, state, delay):
    control.enroll(env, token, probe=ok)
    probe = Mock(side_effect=error)
    assert control.check_once(env, now=1000, probe=probe) == state
    assert control.check_once(env, now=1000 + delay - 1, probe=probe) == state
    probe.assert_called_once_with(token)
    assert control.read_key(env) == token


def test_console_no_echo(env, token, monkeypatch, capsys):
    monkeypatch.setattr(console.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(console.sys.stderr, "isatty", lambda: True)
    monkeypatch.setattr(console.getpass, "getpass", lambda text: token)
    enroll = control.enroll
    monkeypatch.setattr(control, "enroll", lambda e, k: enroll(e, k, probe=ok))
    monkeypatch.setattr(console, "production", lambda: env)
    monkeypatch.setattr(control, "inspect_key", ok)
    for flag in ("--setup", "--test"):
        monkeypatch.setattr(console.sys, "argv", ["check", flag])
        console.main()
    control.check_once(env, probe=ok)
    console.status(env)
    stdout, stderr = capsys.readouterr()
    assert token not in stdout + stderr
    assert stdout.count("9:16 15s 720p 480 credits/video") == 2 and "16:9" not in stdout
    assert stdout.count("MCP OK") == 2 and "SAVED" in stdout and "connected" in stdout
    assert not video.configured()


def test_monitor_refreshes_legacy_profile_immediately(env, token):
    control.enroll(env, token, probe=ok)
    path = control.directory(env) / "status.json"
    control.check_once(env, now=1000, probe=ok)
    state = control.read_private(path)
    state.pop("profile")
    control.write_private(path, state)
    probe = Mock(side_effect=ok)
    assert control.check_once(env, now=1001, probe=probe) == "connected"
    probe.assert_called_once_with(token)
    assert control.read_private(path)["profile"] == video.contract()["version"]


def test_console_rejects_non_interactive(monkeypatch):
    monkeypatch.setattr(console.sys.stdin, "isatty", lambda: False)
    with pytest.raises(SystemExit, match="interactive"):
        console.prompt()


def test_console_check_content_free_verdicts(env, token, tmp_path, monkeypatch, capsys):
    control.enroll(env, token, probe=ok)
    img = tmp_path / "sample.png"
    img.write_bytes(b"png-bytes")
    calls = []

    def fake_check(self, *, prompt=None, image=None, mime="image/png", raise_on_reject=True):
        calls.append((prompt, image, mime, raise_on_reject))
        if prompt == "safe cup":
            return {"allowed": True, "source": None, "category": None}
        return {"allowed": False, "source": "image", "category": "identity_document"}

    monkeypatch.setattr(console.Jenca, "check_content", fake_check)
    console.check_content_cli(token, prompt_text="safe cup", image_path=str(img))
    console.check_content_cli(token, image_path=str(img))
    out, err = capsys.readouterr()
    assert token not in out + err and "safe cup" not in out + err
    assert "CONTENT OK | allowed: True" in out
    assert "CONTENT REJECTED | allowed: False | source: image | category: identity_document" in out
    assert calls == [
        ("safe cup", b"png-bytes", "image/png", False),
        (None, b"png-bytes", "image/png", False),
    ]
