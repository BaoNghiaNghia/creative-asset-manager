"""Independent registry tests: atomic updates, validated snapshots, bounded history."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi import HTTPException

from app.modules.image_orchestrator import shared_image_policy as sp


@pytest.fixture
def tenant(monkeypatch,tmp_path):
    monkeypatch.setenv("STATE_DIRECTORY",str(tmp_path))
    return "shared-image-policy-fixture"


def patch(revision,**changes):
    return sp.Update(expectedRevision=revision,scope="all_image_workers",
                     userRequested=True,changes=changes)


def test_concurrent_updates_only_one_revision_wins(tenant):
    start=Barrier(2)
    def write(worker,req):
        start.wait(timeout=5)
        try:
            return ("ok",sp.update(tenant,worker,req))
        except HTTPException as e:
            return (e.status_code,e.detail)
    with ThreadPoolExecutor(max_workers=2) as pool:
        a=pool.submit(write,"muse-image-01",patch(1,designSizeMultiplier=1.7))
        b=pool.submit(write,"muse-image-02",patch(1,backgroundStyle="minimal_editorial"))
        results=[a.result(timeout=10),b.result(timeout=10)]
    assert {x[0] for x in results}=={"ok",409}
    current=sp.registry(tenant)["active"]
    assert current["revision"]==2
    # Refresh the rejected writer, merge its intended field only.
    if results[0][0]=="ok":
        result=sp.update(tenant,"muse-image-02",patch(2,backgroundStyle="minimal_editorial"))
    else:
        result=sp.update(tenant,"muse-image-01",patch(2,designSizeMultiplier=1.7))
    active=result["active"]
    assert active["revision"]==3
    assert active["settings"]["designSizeMultiplier"]==1.7
    assert active["settings"]["backgroundStyle"]=="minimal_editorial"


def test_history_is_bounded_and_rollback_publishes_new_revision(tenant):
    for revision in range(1,sp.MAX_HISTORY+4):
        sp.update(tenant,"muse-image-01",patch(revision,collarGapMm=150+(revision%2)))
    state=sp.registry(tenant)
    current=state["active"]["revision"]
    assert len(state["history"])==sp.MAX_HISTORY
    with pytest.raises(HTTPException) as exc:
        sp.rollback(tenant,sp.Rollback(expectedRevision=current,rollbackRevision=1))
    assert exc.value.status_code==404
    previous=next(x for x in state["history"] if x["settings"]!=state["active"]["settings"])
    result=sp.rollback(tenant,sp.Rollback(expectedRevision=current,rollbackRevision=previous["revision"]))
    assert result["active"]["revision"]==current+1
    assert result["active"]["settings"]==previous["settings"]


def test_ack_is_exact_and_independent_for_each_worker(tenant):
    state=sp.registry(tenant);a=state["active"]
    assert not sp.synchronized(state,"muse-image-01")
    body=sp.Ack(revision=a["revision"],sha256=a["sha256"],runnerVersion="runner-v1")
    first=sp.ack(tenant,"muse-image-01",body)
    assert sp.ack(tenant,"muse-image-01",body)==first
    state=sp.registry(tenant)
    assert sp.synchronized(state,"muse-image-01") and not sp.synchronized(state,"muse-image-02")
    sp.update(tenant,"muse-image-02",patch(1,localRoleRetryLimit=4))
    with pytest.raises(HTTPException) as exc:
        sp.ack(tenant,"muse-image-01",body)
    assert exc.value.status_code==409
    assert sp.registry(tenant)["acks"]=={}


def test_retry_limit_supports_seven_total_attempts(tenant):
    from pydantic import ValidationError
    original=sp.registry(tenant)["active"]
    result=sp.update(tenant,"muse-image-01",patch(original["revision"],localRoleRetryLimit=6))
    active=result["active"]
    assert active["settings"]["localRoleRetryLimit"]==6
    assert sp.validate_snapshot(tenant,original)==original
    assert sp.validate_snapshot(tenant,active)==active
    assert sp.registry(tenant)["active"]==active
    with pytest.raises(ValidationError):
        patch(active["revision"],localRoleRetryLimit=7)
