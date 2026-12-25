from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import secrets
from time import monotonic
from typing import Any, Sequence
from uuid import uuid4

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.modules.mcp.model import (
    McpApiCredentialModel,
    McpIdempotencyRecordModel,
    McpRateLimitWindowModel,
)

TOKEN_PREFIX = "cam_mcp_"
DEFAULT_IDEMPOTENCY_TTL_DAYS = 7
DEFAULT_RATE_WINDOW_TTL_HOURS = 2
_PRUNE_INTERVAL_SECONDS = 300.0
_last_global_prune_monotonic: float | None = None
_UNSET = object()


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def hash_mcp_api_key(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def mint_mcp_api_key() -> tuple[str, str, str]:
    short_id = secrets.token_hex(5)
    secret_part = secrets.token_urlsafe(32)
    key_prefix = f"{TOKEN_PREFIX}{short_id}"
    raw_token = f"{key_prefix}_{secret_part}"
    return raw_token, key_prefix, hash_mcp_api_key(raw_token)


def _reset_prune_throttle() -> None:
    global _last_global_prune_monotonic
    _last_global_prune_monotonic = None


def prune_stale_mcp_records(
    session: Session,
    *,
    now: datetime | None = None,
    idempotency_ttl_days: int = DEFAULT_IDEMPOTENCY_TTL_DAYS,
    rate_window_ttl_hours: int = DEFAULT_RATE_WINDOW_TTL_HOURS,
) -> dict[str, int]:
    current = _as_utc(now or datetime.now(timezone.utc))
    idem_cutoff = current - timedelta(days=max(1, int(idempotency_ttl_days)))
    window_cutoff = current.replace(second=0, microsecond=0) - timedelta(
        hours=max(1, int(rate_window_ttl_hours))
    )
    idem_res = session.execute(
        delete(McpIdempotencyRecordModel).where(
            McpIdempotencyRecordModel.created_at < idem_cutoff,
        )
    )
    win_res = session.execute(
        delete(McpRateLimitWindowModel).where(
            McpRateLimitWindowModel.window_start < window_cutoff,
        )
    )
    return {
        "pruned_idempotency_records": max(0, int(idem_res.rowcount or 0)),
        "pruned_rate_limit_windows": max(0, int(win_res.rowcount or 0)),
    }


class McpCredentialRepository:
    def __init__(self, session: Session):
        self.session = session

    def create_credential(
        self,
        *,
        tenant_id: str,
        user_id: str,
        membership_id: str,
        name: str,
        allowed_permissions: list[str],
        allow_mutations: bool = False,
        rate_limit_per_minute: int = 60,
        expires_at: datetime | None = None,
        created_by_user_id: str | None = None,
    ) -> tuple[McpApiCredentialModel, str]:
        normalized_name = (name or "").strip()[:120]
        if not normalized_name:
            raise ValueError("credential name must not be empty")
        if rate_limit_per_minute < 1 or rate_limit_per_minute > 1200:
            raise ValueError("rate_limit_per_minute must be between 1 and 1200")
        unique_permissions = sorted({str(p).strip() for p in allowed_permissions if str(p).strip()})
        if not unique_permissions:
            raise ValueError("at least one allowed permission is required")

        raw_token, key_prefix, secret_hash = mint_mcp_api_key()
        record = McpApiCredentialModel(
            tenant_id=tenant_id,
            user_id=user_id,
            membership_id=membership_id,
            name=normalized_name,
            key_prefix=key_prefix,
            secret_hash=secret_hash,
            allowed_permissions=unique_permissions,
            allow_mutations=bool(allow_mutations),
            rate_limit_per_minute=int(rate_limit_per_minute),
            status="active",
            expires_at=_as_utc(expires_at) if expires_at is not None else None,
            created_by_user_id=created_by_user_id,
        )
        self.session.add(record)
        self.session.flush()
        return record, raw_token

    def lookup_active_by_token(
        self,
        raw_token: str,
        *,
        now: datetime | None = None,
    ) -> McpApiCredentialModel | None:
        token = (raw_token or "").strip()
        if not token.startswith(TOKEN_PREFIX) or len(token) < 32 or len(token) > 256:
            return None
        current = _as_utc(now or datetime.now(timezone.utc))
        digest = hash_mcp_api_key(token)
        record = self.session.scalar(
            select(McpApiCredentialModel).where(McpApiCredentialModel.secret_hash == digest)
        )
        if record is None or record.status != "active" or record.revoked_at is not None:
            return None
        if record.expires_at is not None and _as_utc(record.expires_at) <= current:
            return None
        return record

    def consume_rate_limit(
        self,
        credential: McpApiCredentialModel,
        *,
        now: datetime | None = None,
    ) -> tuple[bool, int, int]:
        current = _as_utc(now or datetime.now(timezone.utc))
        window_start = current.replace(second=0, microsecond=0)
        next_window = window_start + timedelta(minutes=1)
        retry_after = max(1, int((next_window - current).total_seconds()))

        dialect = self.session.get_bind().dialect.name
        table = McpRateLimitWindowModel.__table__
        insert_fn = pg_insert if dialect == "postgresql" else sqlite_insert if dialect == "sqlite" else None
        if insert_fn is not None:
            stmt = insert_fn(table).values(
                id=str(uuid4()),
                credential_id=credential.id,
                window_start=window_start,
                request_count=1,
            )
            stmt = stmt.on_conflict_do_update(
                index_elements=[table.c.credential_id, table.c.window_start],
                set_={"request_count": table.c.request_count + 1},
            )
            self.session.execute(stmt)
            count = int(
                self.session.scalar(
                    select(McpRateLimitWindowModel.request_count).where(
                        McpRateLimitWindowModel.credential_id == credential.id,
                        McpRateLimitWindowModel.window_start == window_start,
                    )
                )
                or 1
            )
        else:
            row = self.session.scalar(
                select(McpRateLimitWindowModel).where(
                    McpRateLimitWindowModel.credential_id == credential.id,
                    McpRateLimitWindowModel.window_start == window_start,
                )
            )
            if row is None:
                row = McpRateLimitWindowModel(
                    credential_id=credential.id,
                    window_start=window_start,
                    request_count=1,
                )
                self.session.add(row)
                self.session.flush()
            else:
                row.request_count += 1
                self.session.flush()
            count = int(row.request_count)

        global _last_global_prune_monotonic
        mono_now = monotonic()
        if (
            _last_global_prune_monotonic is None
            or (mono_now - _last_global_prune_monotonic) >= _PRUNE_INTERVAL_SECONDS
        ):
            _last_global_prune_monotonic = mono_now
            prune_stale_mcp_records(self.session, now=current)
        else:
            cutoff = window_start - timedelta(hours=DEFAULT_RATE_WINDOW_TTL_HOURS)
            self.session.execute(
                delete(McpRateLimitWindowModel).where(
                    McpRateLimitWindowModel.credential_id == credential.id,
                    McpRateLimitWindowModel.window_start < cutoff,
                )
            )

        limit = max(1, int(credential.rate_limit_per_minute))
        allowed = count <= limit
        remaining = max(0, limit - count)
        if allowed and (
            credential.last_used_at is None
            or (_as_utc(credential.last_used_at) + timedelta(seconds=30)) <= current
        ):
            credential.last_used_at = current
        self.session.flush()
        return allowed, remaining, retry_after

    def get_credential(
        self,
        *,
        credential_id: str,
        tenant_id: str,
    ) -> McpApiCredentialModel | None:
        return self.session.scalar(
            select(McpApiCredentialModel).where(
                McpApiCredentialModel.tenant_id == tenant_id,
                McpApiCredentialModel.id == credential_id,
            )
        )

    def count_active_credentials(
        self,
        *,
        tenant_id: str,
        user_id: str,
        now: datetime | None = None,
    ) -> int:
        current = _as_utc(now or datetime.now(timezone.utc))
        stmt = select(func.count(McpApiCredentialModel.id)).where(
            McpApiCredentialModel.tenant_id == tenant_id,
            McpApiCredentialModel.user_id == user_id,
            McpApiCredentialModel.status == "active",
            McpApiCredentialModel.revoked_at.is_(None),
            (McpApiCredentialModel.expires_at.is_(None)) | (McpApiCredentialModel.expires_at > current),
        )
        return int(self.session.scalar(stmt) or 0)

    def list_credentials(
        self,
        *,
        tenant_id: str | None = None,
        user_id: str | None = None,
    ) -> list[McpApiCredentialModel]:
        stmt = select(McpApiCredentialModel)
        if tenant_id:
            stmt = stmt.where(McpApiCredentialModel.tenant_id == tenant_id)
        if user_id:
            stmt = stmt.where(McpApiCredentialModel.user_id == user_id)
        stmt = stmt.order_by(McpApiCredentialModel.created_at.desc(), McpApiCredentialModel.id.desc())
        return list(self.session.scalars(stmt))

    def update_credential(
        self,
        *,
        credential_id: str,
        tenant_id: str,
        name: str | None = None,
        allowed_permissions: list[str] | None = None,
        allow_mutations: bool | None = None,
        rate_limit_per_minute: int | None = None,
        expires_at: Any = _UNSET,
    ) -> McpApiCredentialModel:
        record = self.get_credential(credential_id=credential_id, tenant_id=tenant_id)
        if record is None:
            raise LookupError("MCP credential not found")
        if name is not None:
            normalized_name = name.strip()[:120]
            if not normalized_name:
                raise ValueError("credential name must not be empty")
            record.name = normalized_name
        if allowed_permissions is not None:
            unique_permissions = sorted(
                {str(p).strip() for p in allowed_permissions if str(p).strip()}
            )
            if not unique_permissions:
                raise ValueError("at least one allowed permission is required")
            record.allowed_permissions = unique_permissions
        if allow_mutations is not None:
            record.allow_mutations = bool(allow_mutations)
        if rate_limit_per_minute is not None:
            if rate_limit_per_minute < 1 or rate_limit_per_minute > 1200:
                raise ValueError("rate_limit_per_minute must be between 1 and 1200")
            record.rate_limit_per_minute = int(rate_limit_per_minute)
        if expires_at is not _UNSET:
            record.expires_at = _as_utc(expires_at) if expires_at is not None else None
        self.session.flush()
        return record

    def get_usage_counts(
        self,
        credential_ids: Sequence[str],
        *,
        now: datetime | None = None,
    ) -> dict[str, dict[str, int]]:
        unique_ids = [str(cid) for cid in dict.fromkeys(credential_ids) if cid]
        if not unique_ids:
            return {}
        current = _as_utc(now or datetime.now(timezone.utc))
        current_window = current.replace(second=0, microsecond=0)
        hour_cutoff = current_window - timedelta(minutes=59)
        rows = self.session.execute(
            select(
                McpRateLimitWindowModel.credential_id,
                McpRateLimitWindowModel.window_start,
                McpRateLimitWindowModel.request_count,
            ).where(
                McpRateLimitWindowModel.credential_id.in_(unique_ids),
                McpRateLimitWindowModel.window_start >= hour_cutoff,
            )
        ).all()
        out: dict[str, dict[str, int]] = {
            cid: {"requests_last_hour": 0, "requests_current_minute": 0}
            for cid in unique_ids
        }
        for cid, win_start, req_count in rows:
            bucket = out.get(str(cid))
            if bucket is None:
                continue
            cnt = max(0, int(req_count or 0))
            bucket["requests_last_hour"] += cnt
            if win_start is not None and _as_utc(win_start) == current_window:
                bucket["requests_current_minute"] += cnt
        return out

    def revoke_credential(
        self,
        *,
        credential_id: str,
        tenant_id: str | None = None,
        now: datetime | None = None,
    ) -> McpApiCredentialModel:
        stmt = select(McpApiCredentialModel).where(McpApiCredentialModel.id == credential_id)
        if tenant_id:
            stmt = stmt.where(McpApiCredentialModel.tenant_id == tenant_id)
        record = self.session.scalar(stmt)
        if record is None:
            raise LookupError("MCP credential not found")
        if record.status != "revoked":
            record.status = "revoked"
            record.revoked_at = _as_utc(now or datetime.now(timezone.utc))
            self.session.flush()
        return record

    def prune_stale_records(
        self,
        *,
        now: datetime | None = None,
        idempotency_ttl_days: int = DEFAULT_IDEMPOTENCY_TTL_DAYS,
        rate_window_ttl_hours: int = DEFAULT_RATE_WINDOW_TTL_HOURS,
    ) -> dict[str, int]:
        return prune_stale_mcp_records(
            self.session,
            now=now,
            idempotency_ttl_days=idempotency_ttl_days,
            rate_window_ttl_hours=rate_window_ttl_hours,
        )
