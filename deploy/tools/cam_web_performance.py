"""Scoped CAM split-read deployment. No job, secret, port exposure or account changes."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
from urllib.request import Request, build_opener, ProxyHandler

ROOT = Path(__file__).resolve().parents[2]
CURRENT = Path("/opt/creative-asset-manager/current")
SITE = Path("/etc/nginx/sites-enabled/creative-asset-manager.conf")
UNITS = Path("/etc/systemd/system")
PRIMARY = "creative-asset-manager-api.service"
WEB = "creative-asset-manager-web.service"
BACKUP = Path("/etc/nginx/cam-before-split-reads.conf.bak")
OLD = """upstream creative_asset_manager_api {
    server 127.0.0.1:8000;
    keepalive 16;
}"""
NEW = """upstream creative_asset_manager_api {
    server 127.0.0.1:8000 max_fails=0;
    server 127.0.0.1:8012 backup;
    keepalive 16;
}

upstream cam_interactive_reads {
    server 127.0.0.1:8012 max_fails=0;
    server 127.0.0.1:8000 backup;
    keepalive 12;
}

map "$request_method:$uri" $cam_backend {
    default creative_asset_manager_api;
    ~^GET:/api/v1/(auth/identity|etsy-spy/(listings|summary|listing-images|video-ugc|image-agents/designs)|amazon-spy/listings|admin/ai-operations)(/|$) cam_interactive_reads;
}"""
ASSETS = """    location /assets/ {
        try_files $uri =404;"""
FAST_ASSETS = """    location /assets/ {
        gzip on;
        gzip_types application/javascript text/javascript text/css application/wasm;
        gzip_min_length 1024;
        gzip_comp_level 5;
        gzip_vary on;
        try_files $uri =404;"""
API = """    location /api/ {
        proxy_pass http://creative_asset_manager_api;"""
SPLIT = """    location /api/ {
        proxy_pass http://$cam_backend;
        proxy_next_upstream error;
        proxy_next_upstream_tries 2;"""


def transform(original):
    for before, after in ((OLD, NEW), (ASSETS, FAST_ASSETS), (API, SPLIT)):
        if original.count(before) != 1:
            raise ValueError("Unknown CAM site layout, no changes applied")
        original = original.replace(before, after, 1)
    return original


def run(*args):
    subprocess.run(args, check=True)


def atomic(path, data, mode):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        out.write(data.encode())
        os.fchmod(out.fileno(), mode)
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name, path)


def healthy(port, revision):
    client = build_opener(ProxyHandler({}))
    def check(path):
        req = Request(f"http://127.0.0.1:{port}/{path}", headers={"Host":"creative-assets.ddns.net"})
        with client.open(req, timeout=5) as r:
            return json.load(r)
    for _ in range(32):
        try:
            if check("version")["commit"] == revision and check("ready")["status"] == "ready":
                return
        except (OSError, ValueError, KeyError):
            pass
        time.sleep(1)
    raise RuntimeError(f"Listener {port} did not report the expected healthy release")


def prepare_web():
    # Inherit the reviewed service sandbox and its existing environment drop-ins
    # by reference. No production values are printed, copied or rewritten.
    source = UNITS / PRIMARY
    unit = UNITS / WEB
    config = source.read_text().replace("Description=Creative Asset Manager API",
                                        "Description=CAM interactive HTTP reads")
    if source.stat().st_uid or source.stat().st_mode & 0o022 or "User=creative-assets\n" not in config:
        raise ValueError("Unexpected API service ownership or identity")
    if unit.exists() and unit.read_text() != config:
        raise ValueError("Another web service definition exists")
    overrides = UNITS / (WEB + ".d")
    overrides.mkdir(mode=0o755, exist_ok=True)
    if overrides.is_symlink() or overrides.stat().st_uid or overrides.stat().st_mode & 0o022:
        raise ValueError("Unsafe service directory")
    last = "zzzz-cam-web-only.conf"
    for item in sorted((UNITS / (PRIMARY + ".d")).glob("*.conf")):
        if item.name >= last or item.stat().st_uid or item.stat().st_mode & 0o022:
            raise ValueError("Invalid service override")
        dest = overrides / item.name
        if not dest.is_symlink():
            dest.symlink_to(item)
        if dest.resolve() != item.resolve():
            raise ValueError("Unexpected web override")
    override = """[Service]
ExecStart=
ExecStart=/usr/bin/env DATABASE_POOL_SIZE=6 DATABASE_MAX_OVERFLOW=4 /opt/creative-asset-manager/current/apps/api/.venv/bin/python -m uvicorn app.http_only:app --host 127.0.0.1 --port 8012 --no-proxy-headers
MemoryHigh=900M
MemoryMax=1280M
"""
    atomic(overrides / last, override, 0o644)
    atomic(unit, config, 0o644)
    run("systemctl", "daemon-reload")
    run("systemctl", "restart", WEB)


def activate(site, old, new):
    mode = site.stat().st_mode & 0o777
    if site.read_text() != old:
        raise RuntimeError("Concurrent nginx change")
    atomic(site, new, mode)
    try:
        run("nginx", "-t")
        run("systemctl", "reload", "nginx")
    except Exception:
        atomic(site, old, mode)
        run("nginx", "-t")
        run("systemctl", "reload", "nginx")
        raise


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("check", "activate", "rollback"))
    args = parser.parse_args()
    site = SITE.resolve(strict=True)
    if site.parent not in (SITE.parent,Path("/etc/nginx/sites-available")) or site.stat().st_uid:
        raise ValueError("Unexpected nginx site")
    old = site.read_text()
    if args.action == "rollback":
        previous = BACKUP.read_text()
        if old != transform(previous):
            raise ValueError("Refusing to overwrite a changed site")
        activate(site, old, previous)
        run("systemctl", "disable", "--now", WEB)
        return
    new = transform(old)
    run("nginx", "-t")
    if args.action == "check":
        print("Site matches CAM production layout")
        return
    revision = (CURRENT / ".cam-release").read_text().strip()
    if revision != subprocess.check_output(["git","rev-parse","HEAD"], cwd=ROOT,text=True).strip():
        raise ValueError("Unexpected release")
    if not (CURRENT / "apps/api/app/http_only.py").is_file():
        raise ValueError("Missing isolated entrypoint")
    if BACKUP.exists() and BACKUP.read_text() != old:
        raise ValueError("Conflicting site backup")
    if not BACKUP.exists():
        atomic(BACKUP,old,0o600)
    prepare_web()
    healthy(8012, revision)
    run("systemctl","enable",WEB)
    activate(site, old, new)
    print("CAM HTTP reader verified, gzip and connection failover active",revision,flush=True)


if __name__ == "__main__":
    main()
