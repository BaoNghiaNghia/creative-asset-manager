"""Jenca candidate playback is private and independent of final UGC delivery."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.modules.etsy_spy import router as spy
from app.modules.muse_bridge.ui import video_ugc_view
from app.modules.muse_bridge import jenca_story
from app.modules.muse_bridge.jenca_control import MODEL


LISTING = "4421186722"
URI = "/api/v1/etsy-spy/video-ugc/" + LISTING + "/jenca/preview"


@pytest.fixture()
def review(monkeypatch):
    app = FastAPI()
    app.include_router(spy.router)
    sha, source, art = "d"*64, "a"*64, "b"*64
    candidate = dict(listing=LISTING, artwork=art, state="operator_review",
                     profile=jenca_story.VERSION, model=MODEL, sha256=source, id="123",
                     candidateReview=dict(status="hold", reviewedSha256=source),
                     editedPreview=dict(previewOnly=True, storageVerified=True,
                         storage_provider="google_drive_managed", qaStatus="pending_review",
                         aspectRatio="9:16", contentType="video/mp4", sourceSha256=source,
                         sha256=sha, storageRevision=sha[:32], width=720, height=1280,
                         relativeFolder=f"listing_{LISTING}/design_{art[:16]}_front/video_ugc"))
    job = SimpleNamespace(tenant_id="tenant", listing_key=LISTING, artwork_sha256=art,
                          output_receipts={"jencaVideoV1": {"9:16": candidate}}, status="pending", source_state="ready_for_muse", attempts=0)
    def get(model, key):
        if key == ("tenant", LISTING):
            return job if model is spy.CamMuseJob else True

    principal = SimpleNamespace(active_tenant_id="tenant")
    app.dependency_overrides[spy.get_db] = lambda: SimpleNamespace(get=get)
    player = AsyncMock(return_value=spy.Response(content=b"preview", media_type="video/mp4"))
    real_player = spy._play_stored_ugc
    async def check_playback(*args, **kwargs):
        if kwargs.get("preview"):
            return await player(*args, **kwargs)
        return await real_player(*args, **kwargs)
    monkeypatch.setattr(spy, "_play_stored_ugc", check_playback)
    with TestClient(app) as client:
        yield client, app, candidate, job, principal, player


def test_preview_is_manager_only_and_never_becomes_final(review):
    client, app, item, job, user, player = review
    assert client.get(URI).status_code == 401
    app.dependency_overrides[spy.READ] = lambda: user
    assert client.get(URI).status_code in (401, 403)
    app.dependency_overrides[spy.MANAGE] = lambda: user
    before = deepcopy(job.output_receipts)
    assert client.get(URI.replace("jenca/preview", "vertical")).status_code == 404
    player.assert_not_called()
    assert client.get(URI).content == b"preview"
    assert player.await_args.kwargs["video"] is item["editedPreview"]
    assert player.await_args.kwargs["preview"] is True
    assert job.output_receipts == before
    assert video_ugc_view(job)["count"] == 0


def test_held_preview_refuses_wrong_tenant_unverified_or_stale_content(review):
    client, app, item, job, user, player = review
    app.dependency_overrides[spy.READ] = lambda: user
    app.dependency_overrides[spy.MANAGE] = lambda: user
    user.active_tenant_id = "other"
    assert client.get(URI).status_code == 404
    user.active_tenant_id = "tenant"
    for field, invalid in (("state","operator_refused"), ("listing","999999"),
                           ("artwork","c"*64), ("candidateReview",{}),
                           ("editedPreview",None)):
        old = item[field]
        item[field] = invalid
        assert client.get(URI).status_code == 404
        item[field] = old
    p = item["editedPreview"]
    for field, invalid in (("storageVerified", False), ("sourceSha256","e"*64),
                           ("relativeFolder","other"), ("previewOnly",False),
                           ("storageRevision","f"*32), ("qaStatus","approved")):
        old = p[field]
        p[field] = invalid
        assert client.get(URI).status_code == 404
        p[field] = old
    player.assert_not_called()
