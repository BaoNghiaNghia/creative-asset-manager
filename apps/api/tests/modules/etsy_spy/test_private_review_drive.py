import asyncio
import hashlib
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from app.modules.etsy_spy import private_review_drive as drive
from app.modules.etsy_spy import internal_review as ir
from app.operations import drive_review_migration as migrate

RAW = b"\x89PNG\r\n\x1a\nabc"
SHA = hashlib.sha256(RAW).hexdigest()


@pytest.mark.parametrize("bad", ["public","other","trash","wrong_id","editor","none","ok"])
def test_owner(monkeypatch,bad):
    monkeypatch.setenv("CAM_ETSY_IMAGEGEN_DRIVE_OWNER_EMAIL","owner@example.org")
    p = dict(type="user",role="owner",emailAddress="owner@example.org")
    row = dict(id="folder", ownedByMe=True, trashed=False, permissions=[p])
    if bad=="public":row["permissions"].append(dict(type="anyone",role="reader"))
    if bad=="other":p["emailAddress"]="other@example.org"
    if bad=="editor":p["role"]="writer"
    if bad=="none":row["permissions"]=[]
    if bad=="trash":row["trashed"]=True
    if bad=="wrong_id":row["id"]="wrong"
    if bad=="ok":
        drive.owner_only(row,"folder")
    else:
        with pytest.raises(HTTPException):drive.owner_only(row,"folder")


@pytest.mark.parametrize("bad", ["tenant","identity","key","size","checksum","ok"])
def test_integrity(monkeypatch,bad):
    async def read(**kw):
        return RAW + (b"!" if bad=="checksum" else b"")
    monkeypatch.setattr(drive.drive,"read_design_from_drive",read)
    ref = dict(sha=SHA,asset=drive.asset("a",SHA),remote="1234567890123",size=len(RAW))
    if bad=="size":ref["size"]+=1
    if bad=="identity":ref["sha"]="b"*64
    task = drive.read("other" if bad=="tenant" else drive.TENANT,
                      "other" if bad=="key" else "a",SHA,ref)
    if bad=="ok":assert asyncio.run(task)==RAW
    else:
        with pytest.raises(HTTPException):asyncio.run(task)


def test_no_local_fallback(monkeypatch):
    async def put(*a):raise HTTPException(503,"Drive unavailable")
    monkeypatch.setattr(drive,"put",put)
    monkeypatch.setattr(ir,"prepare",lambda *a:(drive.TENANT,"who","listing",{"output_sha256":SHA},"key",None,RAW))
    monkeypatch.setattr(ir,"_persist",lambda *a:pytest.fail("disk"))
    db=SimpleNamespace(scalar=lambda *a:None,rollback=lambda:None)
    with pytest.raises(HTTPException) as err:
        asyncio.run(ir.receive_managed(db,SimpleNamespace(tenant_id=drive.TENANT),{}))
    assert err.value.status_code==503


def test_stale_or_linked_file(tmp_path):
    p=tmp_path/"a.png"
    p.write_bytes(RAW)
    before=migrate.snapshot(p)
    assert migrate.same(p,before,RAW)
    p.write_bytes(RAW+b"x")
    assert not migrate.same(p,before,RAW)
    link=tmp_path/"link"
    link.symlink_to(p)
    assert not migrate.snapshot(link)
    link.unlink()
    link.hardlink_to(p)
    assert not migrate.snapshot(link) and not migrate.snapshot(p)
