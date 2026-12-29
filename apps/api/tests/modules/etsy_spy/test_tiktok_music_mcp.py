from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings
from app.core.database import Base
from app.modules.auth_persistence.model import (
    AuthAuditEventModel,
    TenantMembershipModel,
    TenantModel,
    UserModel,
)
from app.modules.authorization.model import RoleModel
from app.modules.authorization.seed import seed_tenant_rbac
from app.modules.authorization.service import TenantAuthorizationService
from app.modules.etsy_spy import tiktok_music_mcp as tm
from app.modules.mcp.repository import McpCredentialRepository, _reset_prune_throttle
from app.modules.mcp.router import router as mcp_router
from app.modules.muse_bridge.model import CamMuseJob
from app.modules.muse_bridge.native_mp4 import inspect_native_mp4
from app.operations import jenca_inspection as vision


def _synthesize_mp3_bytes(tmp_path: Path, *, freq_hz: int = 440, duration_s: float = 11.0, silent: bool = False) -> bytes:
    out = tmp_path.joinpath(f"synth_{freq_hz}_{'silent' if silent else 'tone'}.mp3")
    src_filter = (
        f"anullsrc=channel_layout=stereo:sample_rate=44100:d={duration_s:.1f}"
        if silent
        else f"sine=frequency={freq_hz}:sample_rate=44100:duration={duration_s:.1f}"
    )
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-y",
            "-f",
            "lavfi",
            "-i",
            src_filter,
            "-metadata",
            "artist=UntrustedExternalTag",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "128k",
            str(out),
        ],
        check=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        timeout=30,
    )
    return out.read_bytes()


def _synthesize_8s_vertical_mp4(tmp_path: Path) -> bytes:
    out = tmp_path.joinpath("jenca_8s_street_walk.mp4")
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=720x1280:rate=24:duration=8.0",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=220:sample_rate=44100:duration=8.0",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-preset",
            "ultrafast",
            "-c:a",
            "aac",
            "-b:a",
            "96k",
            "-movflags",
            "+faststart",
            str(out),
        ],
        check=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        timeout=45,
    )
    return out.read_bytes()


def test_settings_validation_enforces_apify_mcp_https_and_bounds():
    default_cfg = Settings()
    assert default_cfg.TIKTOK_MUSIC_MCP_ENABLED is True

    ok = Settings(
        TIKTOK_MUSIC_MCP_ENABLED=True,
        TIKTOK_MUSIC_APIFY_TOKEN="apify_api_test_token_123",
    )
    assert ok.TIKTOK_MUSIC_MCP_ENABLED is True
    assert ok.TIKTOK_MUSIC_APIFY_TOKEN.get_secret_value() == "apify_api_test_token_123"

    for bad_kwargs in (
        {"TIKTOK_MUSIC_MCP_URL": "http://mcp.apify.com"},
        {"TIKTOK_MUSIC_MCP_URL": "https://evil.example.com/mcp"},
        {"TIKTOK_MUSIC_MCP_URL": "https://user:pass@mcp.apify.com"},
        {"TIKTOK_MUSIC_CACHE_TTL_SECONDS": 60},
        {"TIKTOK_MUSIC_MIN_POOL_TRACKS": 40, "TIKTOK_MUSIC_MAX_POOL_TRACKS": 20},
        {"TIKTOK_MUSIC_MAX_AUDIO_BYTES": 100},
        {"TIKTOK_MUSIC_SYNC_MAX_CHARGE_USD": 15.0},
    ):
        with pytest.raises(ValueError):
            Settings(**bad_kwargs)


def test_candidate_row_filtering_enforces_commercial_and_blocks_original_or_sfx():
    good_s_actors = {
        "country": "US",
        "position": 2,
        "musicId": "7412345678901234567",
        "musicTitle": "Sunny Street Indie Groove",
        "musicAuthor": "Studio Coast",
        "musicIsOriginal": False,
        "musicIsCommercial": True,
        "musicIsCopyrighted": False,
        "musicDurationSeconds": 32,
        "audioFileUrl": "https://api.apify.com/v2/key-value-stores/kvs1/records/track1.mp3",
        "categories": ["Outfit"],
        "videosInSample": 6,
        "samplePlays": 4200000,
    }
    parsed = tm.normalize_candidate_row(good_s_actors, source_actor=tm.PRIMARY_ACTOR, fallback_index=0)
    assert parsed is not None
    assert parsed["track_id"] == "7412345678901234567"
    assert parsed["commercial"] is True
    assert parsed["mood_bucket"] == "playful"

    # Reject non-commercial mainstream song
    assert tm.normalize_candidate_row({**good_s_actors, "musicIsCommercial": False}, source_actor=tm.PRIMARY_ACTOR) is None
    # Reject missing commercial flag when untrusted
    no_comm = {k: v for k, v in good_s_actors.items() if k != "musicIsCommercial"}
    assert tm.normalize_candidate_row(no_comm, source_actor=tm.PRIMARY_ACTOR, trusted_commercial_pre_filter=False) is None
    # Reject original creator voiceover
    assert tm.normalize_candidate_row({**good_s_actors, "musicIsOriginal": True}, source_actor=tm.PRIMARY_ACTOR) is None
    # Reject horror / speech / original-sound titles even if marked commercial
    for bad_title in (
        "original sound - daily vlog",
        "Sonido Original",
        "Horror suspense scream sound",
        "True Crime Podcast Voiceover",
    ):
        assert tm.normalize_candidate_row({**good_s_actors, "musicTitle": bad_title}, source_actor=tm.PRIMARY_ACTOR) is None
    # Reject short <8s sting
    assert tm.normalize_candidate_row({**good_s_actors, "musicDurationSeconds": 5.5}, source_actor=tm.PRIMARY_ACTOR) is None
    # Reject non-allowlisted audio host
    assert tm.normalize_candidate_row(
        {**good_s_actors, "audioFileUrl": "https://evil.example.org/malicious.mp3"},
        source_actor=tm.PRIMARY_ACTOR,
    ) is None


def test_ssrf_and_redirect_guards_on_audio_downloads():
    # Reject HTTP, unapproved domain, port 8080, credentials, private IP literal
    for bad_url in (
        "http://api.apify.com/v2/key-value-stores/a/records/b.mp3",
        "https://169.254.169.254/latest/meta-data/",
        "https://127.0.0.1/audio.mp3",
        "https://secret:token@api.apify.com/v2/audio.mp3",
        "https://api.apify.com:8443/v2/audio.mp3",
        "https://attacker.tiktokcdn.com.evil.test/track.mp3",
        "https://api.apify.com/v2/../etc/passwd",
    ):
        with pytest.raises(tm.MusicSyncError):
            tm.download_validated_audio(bad_url, max_bytes=1024 * 1024)

    # Redirect from approved host to internal metadata / unapproved host must be blocked
    seen_headers = []

    def fake_redirect_transport(method, host, path_q, headers, body, limit, **kw):
        seen_headers.append(headers)
        assert "Authorization" not in headers
        return 302, {"location": "https://169.254.169.254/latest/meta-data"}, b""

    with pytest.raises(tm.MusicSyncError) as exc_info:
        tm.download_validated_audio(
            "https://api.apify.com/v2/key-value-stores/kvs1/records/t.mp3",
            max_bytes=1024 * 1024,
            transport=fake_redirect_transport,
        )
    assert exc_info.value.code in ("audio_host_rejected", "ssrf_blocked")
    assert len(seen_headers) == 1

    # DNS resolution returning private/loopback IP must fail closed
    with patch.object(
        tm.socket,
        "getaddrinfo",
        return_value=[(tm.socket.AF_INET, tm.socket.SOCK_STREAM, 6, "", ("10.0.0.8", 443))],
    ):
        with pytest.raises(tm.MusicSyncError) as dns_exc:
            tm._resolve_pinned_target("sf16-ies-music-va.tiktokcdn.com", 443)
        assert dns_exc.value.code == "ssrf_blocked"


def test_apify_mcp_two_stage_sync_audio_normalization_and_8s_ffmpeg_muxing(tmp_path: Path, monkeypatch):
    state_root = tmp_path.joinpath("state")
    state_root.mkdir(mode=0o700)
    os.chmod(state_root, 0o700)
    monkeypatch.setenv("STATE_DIRECTORY", str(state_root))

    mp3_energetic = _synthesize_mp3_bytes(tmp_path, freq_hz=523, duration_s=12.0)
    mp3_playful = _synthesize_mp3_bytes(tmp_path, freq_hz=440, duration_s=12.0)
    mp3_warm = _synthesize_mp3_bytes(tmp_path, freq_hz=349, duration_s=12.0)
    mp3_chill = _synthesize_mp3_bytes(tmp_path, freq_hz=294, duration_s=12.0)
    mp3_silent = _synthesize_mp3_bytes(tmp_path, freq_hz=440, duration_s=10.0, silent=True)

    # Silent audio and garbage bytes must be rejected by normalize_audio_bytes_to_m4a
    with pytest.raises(tm.MusicSyncError) as silent_err:
        tm.normalize_audio_bytes_to_m4a(mp3_silent)
    assert silent_err.value.code == "silent_audio_rejected"

    with pytest.raises(tm.MusicSyncError):
        tm.normalize_audio_bytes_to_m4a(b"not-an-audio-file" * 200)

    audio_blobs = {
        "/v2/key-value-stores/s1/records/energetic.mp3": mp3_energetic,
        "/v2/key-value-stores/s1/records/silent.mp3": mp3_silent,
        "/obj/tos-useast/playful.mp3": mp3_playful,
        "/obj/tos-useast/warm.mp3": mp3_warm,
        "/obj/tos-useast/chill.mp3": mp3_chill,
    }

    mcp_calls = []

    def fake_mcp_transport(method, host, path_q, headers, body, limit, **kw):
        assert method == "POST" and host == "mcp.apify.com"
        assert headers["Authorization"] == "Bearer apify_secret_unit_token"
        msg = json.loads(body.decode("utf-8"))
        m = msg["method"]
        mcp_calls.append((m, msg.get("params", {}).get("name")))
        if m == "initialize":
            sse = (
                'event: message\ndata: '
                + json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {"protocolVersion": "2025-03-26", "capabilities": {}}})
                + "\n\n"
            )
            return 200, {"content-type": "text/event-stream", "mcp-session-id": "sess-apify-1"}, sse.encode("utf-8")
        if m == "notifications/initialized":
            assert headers.get("Mcp-Session-Id") == "sess-apify-1"
            return 202, {}, b""

        assert m == "tools/call"
        tname = msg["params"]["name"]
        targs = msg["params"]["arguments"]
        if tname == "call-actor":
            assert targs["callOptions"]["maxTotalChargeUsd"] == 0.35
            if targs["actor"] == tm.PRIMARY_ACTOR:
                assert targs["input"]["commercialOnly"] is True
                assert targs["input"]["excludeOriginalSounds"] is True
                res = {"runId": "run-primary-1", "status": "RUNNING"}
            else:
                assert targs["actor"] == tm.TOPUP_ACTOR
                assert targs["input"]["onlyCommercial"] is True
                assert targs["input"]["excludeOriginal"] is True
                res = {
                    "runId": "run-topup-1",
                    "status": "SUCCEEDED",
                    "storages": {"datasets": {"default": {"id": "ds-topup-1"}}},
                }
            return 200, {"content-type": "application/json"}, json.dumps(
                {"jsonrpc": "2.0", "id": msg["id"], "result": {"structuredContent": res}}
            ).encode("utf-8")

        if tname == "get-actor-run":
            assert targs["runId"] == "run-primary-1"
            res = {
                "runId": "run-primary-1",
                "status": "SUCCEEDED",
                "storages": {"datasets": {"default": {"id": "ds-primary-1"}}},
            }
            return 200, {"content-type": "application/json"}, json.dumps(
                {"jsonrpc": "2.0", "id": msg["id"], "result": {"structuredContent": res}}
            ).encode("utf-8")

        assert tname == "get-dataset-items"
        if targs.get("datasetId") == "ds-primary-1":
            rows = [
                {
                    "country": "US",
                    "position": 1,
                    "musicId": "7000000000000000001",
                    "musicTitle": "Upbeat Runway Strut",
                    "musicAuthor": "Neon Avenue",
                    "musicIsOriginal": False,
                    "musicIsCommercial": True,
                    "musicDurationSeconds": 28,
                    "audioFileUrl": "https://api.apify.com/v2/key-value-stores/s1/records/energetic.mp3",
                    "categories": ["Outfit"],
                },
                # Non-commercial track -> must be filtered out
                {
                    "country": "US",
                    "position": 2,
                    "musicId": "7000000000000000999",
                    "musicTitle": "Mainstream Pop Hit",
                    "musicAuthor": "Major Label",
                    "musicIsOriginal": False,
                    "musicIsCommercial": False,
                    "musicDurationSeconds": 30,
                    "audioFileUrl": "https://api.apify.com/v2/key-value-stores/s1/records/energetic.mp3",
                },
                # Silent broken audio -> must be rejected by ffprobe/volumedetect without failing sync
                {
                    "country": "US",
                    "position": 3,
                    "musicId": "7000000000000000888",
                    "musicTitle": "Dead Air Track",
                    "musicAuthor": "Muted Studio",
                    "musicIsOriginal": False,
                    "musicIsCommercial": True,
                    "musicDurationSeconds": 20,
                    "audioFileUrl": "https://api.apify.com/v2/key-value-stores/s1/records/silent.mp3",
                },
            ]
        else:
            rows = [
                {
                    "rowType": "sound",
                    "keyword": "indie pop aesthetic",
                    "soundId": "7000000000000000002",
                    "soundTitle": "Bouncy Boutique Indie",
                    "soundAuthor": "Velvet Sun",
                    "durationSeconds": 35,
                    "isOriginal": False,
                    "playUrl": "https://sf16-ies-music-va.tiktokcdn.com/obj/tos-useast/playful.mp3",
                    "videoCount": 18400,
                },
                {
                    "rowType": "sound",
                    "keyword": "warm acoustic aesthetic",
                    "soundId": "7000000000000000003",
                    "soundTitle": "Morning Sidewalk Acoustic",
                    "soundAuthor": "Golden Hour Trio",
                    "durationSeconds": 42,
                    "isOriginal": False,
                    "playUrl": "https://sf16-ies-music-va.tiktokcdn.com/obj/tos-useast/warm.mp3",
                    "videoCount": 25900,
                },
                {
                    "rowType": "sound",
                    "keyword": "chill lofi beat",
                    "soundId": "7000000000000000004",
                    "soundTitle": "Mellow Park Lofi",
                    "soundAuthor": "Cloud Loop",
                    "durationSeconds": 48,
                    "isOriginal": False,
                    "playUrl": "https://sf16-ies-music-va.tiktokcdn.com/obj/tos-useast/chill.mp3",
                    "videoCount": 64000,
                },
            ]
        return 200, {"content-type": "application/json"}, json.dumps(
            {"jsonrpc": "2.0", "id": msg["id"], "result": {"structuredContent": {"datasetId": targs.get("datasetId", ""), "items": rows}}}
        ).encode("utf-8")

    def fake_audio_transport(method, host, path_q, headers, body, limit, **kw):
        assert method == "GET" and "Authorization" not in headers
        blob = audio_blobs.get(path_q)
        if blob is None:
            return 404, {}, b""
        return 200, {"content-type": "audio/mpeg"}, blob

    fake_settings = SimpleNamespace(
        TIKTOK_MUSIC_MCP_ENABLED=True,
        TIKTOK_MUSIC_APIFY_TOKEN="apify_secret_unit_token",
        TIKTOK_MUSIC_MCP_URL=tm.DEFAULT_APIFY_MCP_URL,
        TIKTOK_MUSIC_CACHE_TTL_SECONDS=86400,
        TIKTOK_MUSIC_MIN_POOL_TRACKS=4,
        TIKTOK_MUSIC_MAX_POOL_TRACKS=12,
        TIKTOK_MUSIC_MAX_AUDIO_BYTES=10 * 1024 * 1024,
        TIKTOK_MUSIC_SYNC_MAX_CHARGE_USD=0.35,
        VIDEO_GENERATION_STAGING_ROOT=str(tmp_path),
    )
    monkeypatch.setattr(tm, "get_settings", lambda: fake_settings)

    sync1 = tm.sync_trending_music_pool(
        settings=fake_settings,
        mcp_transport=fake_mcp_transport,
        audio_transport=fake_audio_transport,
        now_fn=lambda: 1_800_000_000.0,
    )
    assert sync1["outcome"] == "synced"
    assert sync1["total_tracks"] == 4
    assert sync1["rejected_candidates"] == 1
    assert sync1["actors_queried"] == [tm.PRIMARY_ACTOR, tm.TOPUP_ACTOR]
    assert sync1["counts_by_mood_bucket"] == {"energetic": 1, "playful": 1, "warm": 1, "chill": 1}

    # Second call within 24h hits local cache with 0 new MCP requests
    before_calls = len(mcp_calls)
    sync2 = tm.sync_trending_music_pool(
        settings=fake_settings,
        mcp_transport=fake_mcp_transport,
        audio_transport=fake_audio_transport,
        now_fn=lambda: 1_800_003_600.0,
    )
    assert sync2["outcome"] == "cached" and sync2["total_tracks"] == 4
    assert len(mcp_calls) == before_calls

    # Failed forced refresh preserves existing 4 verified tracks and never leaks token
    def failing_mcp(*args, **kwargs):
        return 401, {}, b'{"error":"invalid token apify_secret_unit_token"}'

    with pytest.raises(tm.MusicSyncError) as fail_exc:
        tm.sync_trending_music_pool(
            settings=fake_settings,
            force_refresh=True,
            allow_backup=False,
            mcp_transport=failing_mcp,
            now_fn=lambda: 1_800_100_000.0,
        )
    assert fail_exc.value.code == "apify_auth_failed"
    assert "apify_secret_unit_token" not in str(fail_exc.value)
    snap = tm.query_pool_status(settings=fake_settings, now_fn=lambda: 1_800_100_010.0)
    assert snap["total_tracks"] == 4
    assert snap["last_failure_code"] == "apify_auth_failed"

    # Real 8s 720x1280 H.264 MP4 muxing: bit-exact determinism, mood routing, and audible QA
    raw_mp4 = _synthesize_8s_vertical_mp4(tmp_path)
    muxed_a1, meta_a1 = vision.prepare_auto_mp4_audio(
        raw_mp4,
        tenant="tenant-1",
        listing="1888999001",
        artwork="a" * 64,
        garment_code="C1717",
        story_mood="playful",
    )
    muxed_a2, meta_a2 = vision.prepare_auto_mp4_audio(
        raw_mp4,
        tenant="tenant-1",
        listing="1888999001",
        artwork="a" * 64,
        garment_code="C1717",
        story_mood="playful",
        pinned_music=meta_a1,
    )
    assert meta_a1["mode"] == "tiktok_commercial_pool"
    assert meta_a1["trackId"] == "7000000000000000002"
    assert meta_a1["moodBucket"] == "playful"
    assert sha256(muxed_a1).hexdigest() == sha256(muxed_a2).hexdigest()
    assert meta_a2 == meta_a1

    mp4_meta = inspect_native_mp4(muxed_a1)
    assert (mp4_meta["width"], mp4_meta["height"]) == (720, 1280)
    assert 7.8 <= mp4_meta["durationSeconds"] <= 8.2

    qa = vision.verify_mp4_media(muxed_a1, main_sha="b" * 64)
    assert qa["samples"] == 90
    assert qa["issues"] == []
    assert qa["warnings"] == []  # Real audible commercial music -> no 'silent' warning!

    # Different story_mood routes to its matching bucket track
    _, meta_chill = vision.prepare_auto_mp4_audio(
        raw_mp4,
        tenant="tenant-1",
        listing="1888999002",
        artwork="c" * 64,
        garment_code="G180",
        story_mood="nostalgic",
    )
    assert meta_chill["moodBucket"] == "chill"
    assert meta_chill["trackId"] == "7000000000000000004"

    # Legacy pre-music retry (pinned_music={"mode": "silent_aac"}) stays bit-exact silent AAC
    silent_1 = vision.sanitize_mp4_audio(raw_mp4)
    silent_2, silent_meta = vision.prepare_auto_mp4_audio(
        raw_mp4,
        tenant="tenant-1",
        listing="1888999001",
        artwork="a" * 64,
        pinned_music={"mode": "silent_aac"},
    )
    assert silent_meta == {"mode": "silent_aac"}
    assert sha256(silent_1).hexdigest() == sha256(silent_2).hexdigest()


def test_cam_mcp_tiktok_trending_music_rbac_preview_and_mutation_gate(tmp_path: Path, monkeypatch):
    _reset_prune_throttle()
    state_root = tmp_path.joinpath("mcp_state")
    state_root.mkdir(mode=0o700)
    os.chmod(state_root, 0o700)
    monkeypatch.setenv("STATE_DIRECTORY", str(state_root))

    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, class_=Session, expire_on_commit=False)

    try:
        with factory() as session:
            tenant = TenantModel(id="tenant-a", name="Tenant A", slug="tenant-a", status="active")
            admin = UserModel(id="admin-a", primary_email="admin@example.test", status="active")
            viewer = UserModel(id="viewer-a", primary_email="viewer@example.test", status="active")
            session.add_all([tenant, admin, viewer])
            session.flush()

            mem_admin = TenantMembershipModel(id="mem-admin", tenant_id="tenant-a", user_id="admin-a", status="active")
            mem_viewer = TenantMembershipModel(id="mem-viewer", tenant_id="tenant-a", user_id="viewer-a", status="active")
            session.add_all([mem_admin, mem_viewer])
            session.flush()

            seed_tenant_rbac(session, "tenant-a")
            admin_role = session.scalar(
                select(RoleModel).where(RoleModel.tenant_id == "tenant-a", RoleModel.role_key == "tenant_admin")
            )
            viewer_role = session.scalar(
                select(RoleModel).where(RoleModel.tenant_id == "tenant-a", RoleModel.role_key == "viewer")
            )
            authz = TenantAuthorizationService(session)
            authz.assign_role(tenant_id="tenant-a", membership_id="mem-admin", role_id=admin_role.id)
            authz.assign_role(tenant_id="tenant-a", membership_id="mem-viewer", role_id=viewer_role.id)

            session.add(
                CamMuseJob(
                    tenant_id="tenant-a",
                    listing_key="1888999000",
                    picked_at=datetime.now(timezone.utc),
                    title="Retro Summer Boardwalk Tee",
                    artwork_sha256="d" * 64,
                    source_state="ready_for_muse",
                    status="pending",
                    attempts=0,
                    output_receipts={"jencaVideoV1": {"9:16": {"direction": {"storyMood": "energetic"}}}},
                )
            )

            repo = McpCredentialRepository(session)
            _, admin_mut_token = repo.create_credential(
                tenant_id="tenant-a",
                user_id="admin-a",
                membership_id="mem-admin",
                name="Admin Music Sync Key",
                allowed_permissions=["etsy_spy.read", "etsy_spy.manage"],
                allow_mutations=True,
                rate_limit_per_minute=120,
            )
            _, readonly_etsy_token = repo.create_credential(
                tenant_id="tenant-a",
                user_id="admin-a",
                membership_id="mem-admin",
                name="Readonly Etsy Key",
                allowed_permissions=["etsy_spy.read"],
                allow_mutations=False,
                rate_limit_per_minute=120,
            )
            _, narrow_no_etsy_token = repo.create_credential(
                tenant_id="tenant-a",
                user_id="viewer-a",
                membership_id="mem-viewer",
                name="Assets Only Key",
                allowed_permissions=["assets.read"],
                allow_mutations=False,
                rate_limit_per_minute=120,
            )
            session.commit()

        settings = Settings(
            CAM_MCP_ENABLED=True,
            TIKTOK_MUSIC_MCP_ENABLED=True,
            TIKTOK_MUSIC_APIFY_TOKEN="apify_mcp_test_secret",
            PUBLIC_APP_URL="https://creative-assets.ddns.net",
            VIDEO_GENERATION_STAGING_ROOT=str(tmp_path),
        )
        api = FastAPI()
        api.state.settings = settings
        api.include_router(mcp_router)

        # Seed one verified track via mocked sync through CAM MCP mutation gate
        mp3_bytes = _synthesize_mp3_bytes(tmp_path, freq_hz=587, duration_s=11.0)
        orig_sync_pool = tm.sync_trending_music_pool

        def fake_sync_pool(*, countries=("US",), force_refresh=False, max_tracks=30):
            def _mcp_tx(method, host, path_q, headers, body, limit, **kw):
                msg = json.loads(body.decode("utf-8"))
                if msg["method"] == "initialize":
                    return 200, {"content-type": "application/json", "mcp-session-id": "s1"}, json.dumps(
                        {"jsonrpc": "2.0", "id": msg["id"], "result": {"protocolVersion": "2025-03-26"}}
                    ).encode("utf-8")
                if msg["method"] == "notifications/initialized":
                    return 202, {}, b""
                tname = msg["params"]["name"]
                if tname == "call-actor":
                    return 200, {"content-type": "application/json"}, json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": msg["id"],
                            "result": {
                                "structuredContent": {
                                    "runId": "r1",
                                    "status": "SUCCEEDED",
                                    "storages": {"datasets": {"default": {"id": "ds1"}}},
                                }
                            },
                        }
                    ).encode("utf-8")
                return 200, {"content-type": "application/json"}, json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": msg["id"],
                        "result": {
                            "structuredContent": {
                                "datasetId": "ds1",
                                "items": [
                                    {
                                        "country": countries[0],
                                        "position": 1,
                                        "musicId": "7555000111222333444",
                                        "musicTitle": "Upbeat Streetwear Pop",
                                        "musicAuthor": "Runway Club",
                                        "musicIsOriginal": False,
                                        "musicIsCommercial": True,
                                        "musicDurationSeconds": 25,
                                        "audioFileUrl": "https://api.apify.com/v2/key-value-stores/k/records/a.mp3",
                                        "categories": ["Outfit"],
                                    }
                                ],
                            }
                        },
                    }
                ).encode("utf-8")

            return orig_sync_pool(
                settings=SimpleNamespace(
                    TIKTOK_MUSIC_MCP_ENABLED=True,
                    TIKTOK_MUSIC_APIFY_TOKEN="apify_mcp_test_secret",
                    TIKTOK_MUSIC_MCP_URL=tm.DEFAULT_APIFY_MCP_URL,
                    TIKTOK_MUSIC_CACHE_TTL_SECONDS=86400,
                    TIKTOK_MUSIC_MIN_POOL_TRACKS=1,
                    TIKTOK_MUSIC_MAX_POOL_TRACKS=max_tracks,
                    TIKTOK_MUSIC_MAX_AUDIO_BYTES=10 * 1024 * 1024,
                    TIKTOK_MUSIC_SYNC_MAX_CHARGE_USD=0.35,
                    VIDEO_GENERATION_STAGING_ROOT=str(tmp_path),
                ),
                countries=countries,
                force_refresh=force_refresh,
                max_tracks=max_tracks,
                allow_backup=False,
                mcp_transport=_mcp_tx,
                audio_transport=lambda *a, **k: (200, {"content-type": "audio/mpeg"}, mp3_bytes),
            )

        with (
            TestClient(api) as client,
            patch("app.modules.mcp.router.get_settings", return_value=settings),
            patch("app.modules.mcp.auth.get_settings", return_value=settings),
            patch("app.modules.etsy_spy.tiktok_music_mcp.get_settings", return_value=settings),
            patch("app.modules.mcp.auth.SessionLocal", factory),
            patch("app.modules.mcp.tools.SessionLocal", factory),
            patch.object(tm, "sync_trending_music_pool", side_effect=fake_sync_pool),
        ):
            # 1. Credential without etsy_spy.read is denied
            denied = client.post(
                "/api/v1/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": 10,
                    "method": "tools/call",
                    "params": {"name": "cam_tiktok_trending_music", "arguments": {}},
                },
                headers={"Authorization": f"Bearer {narrow_no_etsy_token}"},
            ).json()["result"]
            assert denied["isError"] is True
            assert "etsy_spy.read" in json.dumps(denied)

            # 2. Read-only key cannot run sync_tiktok_trending_music mutation
            mut_denied = client.post(
                "/api/v1/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": 11,
                    "method": "tools/call",
                    "params": {
                        "name": "cam_etsy_spy_action",
                        "arguments": {"action": "sync_tiktok_trending_music"},
                    },
                },
                headers={"Authorization": f"Bearer {readonly_etsy_token}"},
            ).json()["result"]
            assert mut_denied["isError"] is True
            assert "mutations_disabled" in json.dumps(mut_denied)

            # 3. Admin mutation key dry_run preview + confirmed sync + idempotent replay + audit event
            preview_res = json.loads(
                client.post(
                    "/api/v1/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 12,
                        "method": "tools/call",
                        "params": {
                            "name": "cam_etsy_spy_action",
                            "arguments": {
                                "action": "sync_tiktok_trending_music",
                                "countries": ["US"],
                                "dry_run": True,
                            },
                        },
                    },
                    headers={"Authorization": f"Bearer {admin_mut_token}"},
                ).json()["result"]["content"][0]["text"]
            )
            assert preview_res["status"] == "preview_confirmation_required"

            commit_res = json.loads(
                client.post(
                    "/api/v1/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 13,
                        "method": "tools/call",
                        "params": {
                            "name": "cam_etsy_spy_action",
                            "arguments": {
                                "action": "sync_tiktok_trending_music",
                                "countries": ["US"],
                                "max_tracks": 10,
                                "idempotency_key": "sync-music-test-1",
                            },
                        },
                    },
                    headers={"Authorization": f"Bearer {admin_mut_token}"},
                ).json()["result"]["content"][0]["text"]
            )
            assert commit_res["status"] == "committed"
            assert commit_res["result"]["outcome"] == "synced"
            assert commit_res["result"]["total_tracks"] == 1

            replay_res = json.loads(
                client.post(
                    "/api/v1/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 130,
                        "method": "tools/call",
                        "params": {
                            "name": "cam_etsy_spy_action",
                            "arguments": {
                                "action": "sync_tiktok_trending_music",
                                "countries": ["US"],
                                "max_tracks": 10,
                                "idempotency_key": "sync-music-test-1",
                            },
                        },
                    },
                    headers={"Authorization": f"Bearer {admin_mut_token}"},
                ).json()["result"]["content"][0]["text"]
            )
            assert replay_res["status"] == "committed"
            assert replay_res["idempotent_replay"] is True

            # 4. Read-only query tool returns pool status + deterministic listing preview with zero secret leakage
            query_res = json.loads(
                client.post(
                    "/api/v1/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 14,
                        "method": "tools/call",
                        "params": {
                            "name": "cam_tiktok_trending_music",
                            "arguments": {"listing_key": "1888999000", "garment_code": "C1717"},
                        },
                    },
                    headers={"Authorization": f"Bearer {readonly_etsy_token}"},
                ).json()["result"]["content"][0]["text"]
            )
            serialized = json.dumps(query_res)
            assert "apify_mcp_test_secret" not in serialized
            assert str(state_root) not in serialized
            assert query_res["pool_status"] == "ready"
            assert query_res["total_tracks"] == 1
            assert query_res["selected_preview"]["listing_key"] == "1888999000"
            assert query_res["selected_preview"]["resolved_mood_bucket"] == "energetic"
            assert query_res["selected_preview"]["selected_track"]["track_id"] == "7555000111222333444"

            dataset_res = json.loads(
                client.post(
                    "/api/v1/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 15,
                        "method": "tools/call",
                        "params": {
                            "name": "cam_etsy_spy_query",
                            "arguments": {"dataset": "tiktok_trending_music"},
                        },
                    },
                    headers={"Authorization": f"Bearer {readonly_etsy_token}"},
                ).json()["result"]["content"][0]["text"]
            )
            assert dataset_res["dataset"] == "tiktok_trending_music"
            assert dataset_res["pool_status"] == "ready"
            assert dataset_res["total_tracks"] == 1

            with factory() as session:
                audits = session.scalars(
                    select(AuthAuditEventModel).where(AuthAuditEventModel.action == "mcp_etsy_spy_mutation")
                ).all()
                assert len(audits) == 1
                assert audits[0].detail_json["etsy_spy_action"] == "sync_tiktok_trending_music"
    finally:
        engine.dispose()


def test_five_tier_backup_cascade_always_finds_music_and_upgrades_cleanly(tmp_path: Path, monkeypatch):
    # Read-only status/selection on a non-existent pool directory must NEVER mkdir on disk
    uncreated_state = tmp_path.joinpath("readonly_probe_state")
    uncreated_state.mkdir(mode=0o700)
    os.chmod(uncreated_state, 0o700)
    ro_env = {"STATE_DIRECTORY": str(uncreated_state), "TESTING": "true"}
    ro_settings = SimpleNamespace(
        TIKTOK_MUSIC_MCP_ENABLED=True,
        TIKTOK_MUSIC_APIFY_TOKEN="",
        TIKTOK_MUSIC_MCP_URL=tm.DEFAULT_APIFY_MCP_URL,
        TIKTOK_MUSIC_CACHE_TTL_SECONDS=86400,
        TIKTOK_MUSIC_MIN_POOL_TRACKS=4,
        TIKTOK_MUSIC_MAX_POOL_TRACKS=12,
        TIKTOK_MUSIC_MAX_AUDIO_BYTES=10 * 1024 * 1024,
        TIKTOK_MUSIC_SYNC_MAX_CHARGE_USD=0.35,
        VIDEO_GENERATION_STAGING_ROOT=str(tmp_path),
        APP_ENV="test",
    )
    ro_snap = tm.query_pool_status(settings=ro_settings, env=ro_env)
    assert ro_snap["enabled"] is True
    assert ro_snap["pool_status"] == "empty"
    assert ro_snap["active_tier"] == "standby_auto_sync"
    assert not uncreated_state.joinpath("tiktok-music-pool").exists()
    assert (
        tm.select_cached_track(
            tenant_id="t1",
            listing_key="10001",
            artwork_sha256="a" * 64,
            settings=ro_settings,
            env=ro_env,
        )
        is None
    )
    assert not uncreated_state.joinpath("tiktok-music-pool").exists()

    mp3_a = _synthesize_mp3_bytes(tmp_path, freq_hz=523, duration_s=12.0)
    mp3_b = _synthesize_mp3_bytes(tmp_path, freq_hz=440, duration_s=12.0)
    mp3_c = _synthesize_mp3_bytes(tmp_path, freq_hz=349, duration_s=12.0)
    mp3_d = _synthesize_mp3_bytes(tmp_path, freq_hz=294, duration_s=12.0)
    raw_mp4 = _synthesize_8s_vertical_mp4(tmp_path)

    # Case D first: Cold empty disk + 100% total Internet outage -> Tier 5B Offline Emergency Harmonic Groove Synth!
    cold_state = tmp_path.joinpath("cold_blackout_state")
    cold_state.mkdir(mode=0o700)
    os.chmod(cold_state, 0o700)
    monkeypatch.setenv("STATE_DIRECTORY", str(cold_state))

    no_token_settings = SimpleNamespace(
        TIKTOK_MUSIC_MCP_ENABLED=True,
        TIKTOK_MUSIC_APIFY_TOKEN="",
        TIKTOK_MUSIC_MCP_URL=tm.DEFAULT_APIFY_MCP_URL,
        TIKTOK_MUSIC_CACHE_TTL_SECONDS=86400,
        TIKTOK_MUSIC_MIN_POOL_TRACKS=4,
        TIKTOK_MUSIC_MAX_POOL_TRACKS=8,
        TIKTOK_MUSIC_MAX_AUDIO_BYTES=10 * 1024 * 1024,
        TIKTOK_MUSIC_SYNC_MAX_CHARGE_USD=0.35,
        VIDEO_GENERATION_STAGING_ROOT=str(tmp_path),
        APP_ENV="production",
    )
    monkeypatch.setattr(tm, "get_settings", lambda: no_token_settings)

    def blackout_tx(*args, **kwargs):
        return 503, {}, b""

    em_sync = tm.sync_trending_music_pool(
        settings=no_token_settings,
        mcp_transport=blackout_tx,
        openverse_transport=blackout_tx,
        audio_transport=blackout_tx,
        now_fn=lambda: 1_900_000_000.0,
    )
    assert em_sync["outcome"] == "emergency_synthesized"
    assert em_sync["total_tracks"] == 4
    assert em_sync["counts_by_mood_bucket"] == {"energetic": 1, "playful": 1, "warm": 1, "chill": 1}

    em_snap = tm.query_pool_status(settings=no_token_settings, now_fn=lambda: 1_900_000_100.0)
    assert em_snap["active_tier"] == "emergency_synth"
    assert em_snap["cache_ttl_seconds"] == tm.EMERGENCY_CACHE_TTL_SECONDS

    # Verify Emergency Harmonic Groove muxes into real 8s 720x1280 MP4 and passes 90-frame QA with 0 silent warnings
    em_mp4, em_meta = vision.prepare_auto_mp4_audio(
        raw_mp4,
        tenant="tenant-em",
        listing="1999000111",
        artwork="e" * 64,
        garment_code="C1717",
        story_mood="warm",
    )
    assert em_meta["mode"] == "tiktok_commercial_pool"
    assert em_meta["sourceActor"] == tm.EMERGENCY_SYNTH_SOURCE
    em_qa = vision.verify_mp4_media(em_mp4, main_sha="f" * 64)
    assert em_qa["samples"] == 90
    assert em_qa["issues"] == []
    assert em_qa["warnings"] == []

    # Case A: Network recovers (still zero Apify token!) -> after 15m emergency TTL, auto-upgrades to Tier 3 Openverse CC0 + Tier 4A Curated CC0!
    def openverse_ok_tx(method, host, path_q, headers, body, limit, **kw):
        assert host == tm.OPENVERSE_API_HOST
        assert headers.get("User-Agent") == "CAM-TikTok-Music-Pool/1.0"
        items = [
            {
                "id": f"11111111-2222-3333-4444-{abs(hash(path_q)) % 10**12:012d}",
                "title": "Openverse Boutique Groove.wav",
                "creator": "Studio CC0",
                "license": "cc0",
                "duration": 24500,
                "url": "https://cdn.freesound.org/previews/999/999001_11111-hq.mp3",
                "foreign_landing_url": "https://freesound.org/s/999001/",
            },
            # Tuning test note must be rejected automatically
            {
                "id": "99999999-8888-7777-6666-555555555555",
                "title": "Open E and e tuning test",
                "creator": "Tech",
                "license": "cc0",
                "duration": 15000,
                "url": "https://cdn.freesound.org/previews/999/999002_11111-hq.mp3",
            },
        ]
        return 200, {"content-type": "application/json"}, json.dumps({"results": items}).encode("utf-8")

    def freesound_audio_tx(method, host, path_q, headers, body, limit, **kw):
        assert "Authorization" not in headers
        if host == "cdn.freesound.org":
            return 200, {"content-type": "audio/mpeg"}, mp3_a
        return 503, {}, b""

    cc0_sync = tm.sync_trending_music_pool(
        settings=no_token_settings,
        openverse_transport=openverse_ok_tx,
        audio_transport=freesound_audio_tx,
        now_fn=lambda: 1_900_001_000.0,  # > 900s emergency TTL -> auto-upgrades!
    )
    assert cc0_sync["outcome"] == "synced"
    assert cc0_sync["total_tracks"] >= 4
    assert tm.OPENVERSE_SOURCE in cc0_sync["actors_queried"]
    cc0_snap = tm.query_pool_status(settings=no_token_settings, now_fn=lambda: 1_900_001_010.0)
    assert cc0_snap["active_tier"] == "backup_commercial_cc0"
    assert cc0_snap["pool_status"] == "ready"
    assert all(cc0_snap["counts_by_mood_bucket"][b] >= 1 for b in tm.MOOD_BUCKETS)

    # Case B: Apify returns 401 + Openverse returns 429 + cdn.freesound.org returns 503 -> cascades to Tier 4B (incompetech.com second CDN)!
    multi_cdn_state = tmp_path.joinpath("multi_cdn_state")
    multi_cdn_state.mkdir(mode=0o700)
    os.chmod(multi_cdn_state, 0o700)
    monkeypatch.setenv("STATE_DIRECTORY", str(multi_cdn_state))

    expired_apify_settings = SimpleNamespace(
        TIKTOK_MUSIC_MCP_ENABLED=True,
        TIKTOK_MUSIC_APIFY_TOKEN="apify_expired_token_xyz",
        TIKTOK_MUSIC_MCP_URL=tm.DEFAULT_APIFY_MCP_URL,
        TIKTOK_MUSIC_CACHE_TTL_SECONDS=86400,
        TIKTOK_MUSIC_MIN_POOL_TRACKS=4,
        TIKTOK_MUSIC_MAX_POOL_TRACKS=8,
        TIKTOK_MUSIC_MAX_AUDIO_BYTES=10 * 1024 * 1024,
        TIKTOK_MUSIC_SYNC_MAX_CHARGE_USD=0.35,
        VIDEO_GENERATION_STAGING_ROOT=str(tmp_path),
        APP_ENV="production",
    )
    monkeypatch.setattr(tm, "get_settings", lambda: expired_apify_settings)

    def apify_401_tx(*args, **kwargs):
        return 401, {}, b'{"error":"invalid apify_expired_token_xyz"}'

    def openverse_429_tx(*args, **kwargs):
        return 429, {"retry-after": "60"}, b'{"detail":"throttled"}'

    def second_cdn_only_audio_tx(method, host, path_q, headers, body, limit, **kw):
        assert "Authorization" not in headers
        if host == "cdn.freesound.org":
            return 503, {}, b""
        if host == "incompetech.com":
            idx = abs(hash(path_q)) % 4
            return 200, {"content-type": "audio/mpeg"}, (mp3_a, mp3_b, mp3_c, mp3_d)[idx]
        return 404, {}, b""

    inc_sync = tm.sync_trending_music_pool(
        settings=expired_apify_settings,
        mcp_transport=apify_401_tx,
        openverse_transport=openverse_429_tx,
        audio_transport=second_cdn_only_audio_tx,
        now_fn=lambda: 1_900_010_000.0,
    )
    assert inc_sync["outcome"] == "synced"
    assert "apify_expired_token_xyz" not in json.dumps(inc_sync)
    assert inc_sync["tier_warnings"]["apify_primary"] == "apify_auth_failed"
    assert inc_sync["tier_warnings"]["openverse"] == "openverse_rate_limited"
    assert tm.CURATED_SECOND_CDN_SOURCE in inc_sync["actors_queried"]
    assert all(inc_sync["counts_by_mood_bucket"][b] >= 1 for b in tm.MOOD_BUCKETS)

    inc_snap = tm.query_pool_status(settings=expired_apify_settings, now_fn=lambda: 1_900_010_005.0)
    assert inc_snap["active_tier"] == "backup_multi_cdn"
    assert inc_snap["pool_status"] == "ready"

    # Case C: Total Internet outage AFTER studio tracks are cached -> Tier 5A stale_preserved keeps real studio tracks!
    stale_sync = tm.sync_trending_music_pool(
        settings=expired_apify_settings,
        force_refresh=True,
        mcp_transport=blackout_tx,
        openverse_transport=blackout_tx,
        audio_transport=blackout_tx,
        now_fn=lambda: 1_900_200_000.0,
    )
    assert stale_sync["outcome"] == "stale_preserved"
    assert stale_sync["total_tracks"] == inc_sync["total_tracks"]

    # Case E: On-demand auto-sync inside prepare_auto_mp4_audio when Jenca collect() runs on an empty live pool
    ondemand_state = tmp_path.joinpath("ondemand_collect_state")
    ondemand_state.mkdir(mode=0o700)
    os.chmod(ondemand_state, 0o700)
    monkeypatch.setenv("STATE_DIRECTORY", str(ondemand_state))
    monkeypatch.setattr(tm, "get_settings", lambda: no_token_settings)

    def fast_live_auto_sync(*, settings=None, env=None, allow_in_tests=False, now_fn=tm.time.time):
        tm.sync_trending_music_pool(
            settings=no_token_settings,
            openverse_transport=openverse_ok_tx,
            audio_transport=freesound_audio_tx,
            max_tracks=4,
        )
        return True

    with patch.object(tm, "maybe_auto_sync_pool", side_effect=fast_live_auto_sync) as mocked_auto:
        od_mp4, od_meta = vision.prepare_auto_mp4_audio(
            raw_mp4,
            tenant="tenant-od",
            listing="1999000222",
            artwork="b" * 64,
            garment_code="C1717",
            story_mood="playful",
        )
        assert mocked_auto.call_count == 1
        assert od_meta["mode"] == "tiktok_commercial_pool"
        assert len(od_mp4) > 10000
