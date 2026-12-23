"""Operator console. No video creation, reference upload or CAM queue mutations."""
import argparse
from datetime import datetime, timezone
import getpass
import os
from pathlib import Path
import sys
import time
import warnings

API = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(API))
from app.modules.muse_bridge import jenca_control as control, jenca_story as story
from app.modules.muse_bridge.jenca_mcp import Rejected, request, catalog_price
from app.modules.muse_bridge.jenca_video import MODEL, configured, contract


def production():
    # Use the same checked parser as the native backend release process.
    import pwd
    if os.geteuid() != pwd.getpwnam("creative-assets").pw_uid:
        raise SystemExit("Run as the CAM service account (creative-assets).")
    sys.path.insert(0, str(API.parents[1] / "deploy" / "tools"))
    from production_env import parse_environment_file, validate_file_security
    path = Path("/etc/creative-asset-manager/production.env")
    validate_file_security(path, 0)
    values = parse_environment_file(path)
    env = {k: values[k] for k in (
        "CAM_MUSE_TENANT_ID", "CREATIVE_AI_CREDENTIAL_ENCRYPTION_KEY",
        "CAM_JENCA_PAID_ENABLED", "JENCA_API_KEY") if k in values}
    env["STATE_DIRECTORY"] = control.STATE_ROOT
    return env


def prompt():
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise SystemExit("An interactive SSH terminal is required. Do not pipe the key.")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass("Jenca API key (hidden): ").strip()


def summary(result):
    balance, prices = result
    print("MCP OK | available:", balance, "credits")
    for ratio, cost in prices.items():
        print(MODEL, ratio, story.DURATION, story.RESOLUTION, cost, "credits/video")


def setup(env):
    if env.get("CAM_JENCA_PAID_ENABLED", "").lower() == "true":
        raise SystemExit("Paid routing already enabled. No credential changed.")
    control.directory(env)
    control.protection(env)
    result = control.enroll(env, prompt())
    summary(result)
    print("SAVED | encrypted | paid rendering OFF | no job created")
    print("The CAM monitor will read this key within one minute.")


def status(env):
    path = control.directory(env) / "status.json"
    if not path.exists():
        raise SystemExit("No monitor heartbeat yet.")
    data = control.read_private(path)
    age = max(0, int(time.time()) - data["heartbeat"])
    stamp = datetime.fromtimestamp(data["checked"], timezone.utc).isoformat()
    print("Monitor:", data["status"], "| heartbeat age:", age, "s | checked:", stamp)
    print("Profile:", data.get("profile", "legacy"))
    if age > 180:
        raise SystemExit("Monitor heartbeat stale. Check the CAM API service.")
    from app.operations import jenca_batch as batch, jenca_auto as auto
    folder = control.directory(env)
    if folder.joinpath(auto.APPROVAL).exists():
        print("Automation grant: present | scope validated by the worker")
    try:
        result = control.read_private(folder.joinpath(batch.STATUS))
    except FileNotFoundError:
        return
    print("Batch:", result.get("state"), "| age:", int(time.time()) - result["at"], "s")
    for k in ("listing", "job", "starts", "issues", "quote", "error", "phase", "candidates"):
        if result.get(k) is not None:
            print(k, result[k])
    if "nextCheck" in result:
        print("Next check:", datetime.fromtimestamp(result["nextCheck"], timezone.utc).isoformat())


def check():
    print("Preferred order:", " -> ".join(contract()["order"]))
    print("Paid routing enabled:", configured())
    key = os.environ.get("JENCA_API_KEY")
    if key:
        summary(control.inspect_key(key))
        return
    cost = catalog_price(request, MODEL, story.ASPECT)
    print("catalog", MODEL, "i2v", story.DURATION, story.RESOLUTION, story.ASPECT, cost, "credits per output")
    try:
        request("POST", "/mcp", {"Content-Type": "application/json",
                                  "Accept": "application/json, text/event-stream"},
                b'{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}', 65536)
    except Rejected as exc:
        if exc.status != 401:
            raise
        print("MCP reachable (401). Authenticated checks skipped.")
        return
    raise ValueError("Unexpected anonymous response")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--setup", action="store_true", help="Test a new key and store only on success.")
    group.add_argument("--status", action="store_true", help="Show local monitor state.")
    group.add_argument("--test", action="store_true", help="Test the stored key without any generation.")
    args = parser.parse_args()
    if args.setup:
        setup(production())
    elif args.status:
        status(production())
    elif args.test:
        key = control.read_key(production())
        if not key:
            raise SystemExit("No key installed. Use --setup in an interactive SSH terminal.")
        summary(control.inspect_key(key))
    else:
        check()


if __name__ == "__main__":
    try:
        main()
    except Rejected as exc:
        raise SystemExit("Jenca rejected the check (HTTP %s). No credential changed." % exc.status) from None
    except Exception as error:
        raise SystemExit("Jenca check failed: " + type(error).__name__ + ". No video created.") from None
