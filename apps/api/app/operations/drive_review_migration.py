"""Migrate private review bytes without changing review, approval, or gallery state."""
import argparse
import asyncio
from collections import Counter
import hashlib
import stat

from sqlalchemy import text
from app.core.database import SessionLocal
from app.modules.etsy_spy import internal_review as ir, image_agent as ia
from app.modules.etsy_spy import private_png_locations as locations, private_review_drive as storage

T = storage.TENANT


def snapshot(path):
    if path.parent.is_symlink() or not path.is_file() or path.is_symlink():
        return None
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= ir.LIMIT:
        return None
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def same(path, before, raw):
    return before and snapshot(path) == before and path.read_bytes() == raw and snapshot(path) == before


def verify(db, identity, key, sha):
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SET LOCAL lock_timeout='2s'"))
        db.execute(text("SELECT pg_advisory_xact_lock(78090124471192)"))
    current = db.scalar(ir._query(T).where(ir.Job.id == identity).with_for_update())
    storage.require(current and current.idempotency_key == key and current.payload_json["output_sha256"] == sha)


async def transfer(row, mode):
    identity, key, sha, ref = row
    path = ia._storage_path(T, identity)
    if mode == "restore":
        storage.require(ref and not path.exists() and not path.is_symlink())
        raw = await storage.read(T, key, sha, ref)
        with SessionLocal() as db:
            verify(db, identity, key, sha)
            storage.require(locations.lookup(db,T,identity,sha) == (key,ref))
            ir._persist(T, identity, raw)
            storage.require(same(path, snapshot(path), raw))
            db.rollback()
        return len(raw)
    before = snapshot(path)
    storage.require(before)
    raw = path.read_bytes()
    storage.require(hashlib.sha256(raw).hexdigest() == sha and same(path, before, raw))
    if not ref:
        ref = await storage.put(T, key, sha, raw)
    else:
        storage.require(await storage.read(T, key, sha, ref) == raw)
    with SessionLocal() as db:
        verify(db, identity, key, sha)
        storage.require(same(path, before, raw))
        locations.attach(db, T, identity, key, sha, ref)
        db.commit()
    if mode == "move":
        with SessionLocal() as db:
            verify(db, identity, key, sha)
            storage.require(locations.lookup(db,T,identity,sha) == (key,ref))
            storage.require(same(path, before, raw))
            path.unlink()
            db.rollback()
    return len(raw)


def plan(mode):
    with SessionLocal() as db:
        q = ir._query(T).order_by(ir.Job.created_at, ir.Job.id)
        rows = []
        for job in db.scalars(q):
            local = ia._storage_path(T, job.id).is_file()
            if local == (mode == "restore"):
                continue
            ptr = locations.pointer(db, T, job.id)
            if mode == "restore" and not ptr:
                continue
            rows.append((job.id, job.idempotency_key, job.payload_json["output_sha256"],
                         ptr.payload_json if ptr else None))
        return rows


async def run(mode, limit=None, workers=2):
    rows = plan(mode)
    print("eligible", len(rows), "pointers", sum(bool(row[3]) for row in rows), flush=True)
    if mode == "check":
        return
    count = Counter()
    async def one(row):
        try:
            size = await transfer(row, mode)
            count["bytes"] += size
            count["ok"] += 1
        except Exception as exc:
            count[type(exc).__name__ + str(getattr(exc, "status_code", ""))] += 1
    rows = rows[:limit]
    failures = 0
    for i in range(0, len(rows), workers):
        prior = count["ok"]
        await asyncio.gather(*(one(row) for row in rows[i:i+workers]))
        failures = 0 if prior != count["ok"] else failures + 1
        if i % 12 == 0 or failures:
            print(i, dict(count), flush=True)
        if failures >= 3:
            break
    print("finished", dict(count), ia.storage_capacity(), flush=True)
    if count["ok"] != len(rows):
        raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("check","copy","move","restore"), default="check")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--workers", type=int, choices=(1,2,3), default=2)
    args = parser.parse_args()
    asyncio.run(run(args.mode, args.limit, args.workers))
