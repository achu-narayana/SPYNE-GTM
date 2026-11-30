"""Keeps calls inside free-tier limits, across restarts.

Every attempt is recorded before it is sent, because providers count failed calls too.
One process per database.
"""

from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy import Boolean, Float, Integer, String, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from spyne_gtm.core.models import utcnow
from spyne_gtm.core.storage import Base, Database
from spyne_gtm.llm.settings import Limits

MINUTE = 60.0
DAY = 86400.0


class UsageRow(Base):
    __tablename__ = "llm_usage"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    bucket: Mapped[str] = mapped_column(String(255), index=True)
    provider: Mapped[str] = mapped_column(String(64))
    model: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[float] = mapped_column(Float, index=True)
    tokens: Mapped[int] = mapped_column(Integer)
    ok: Mapped[bool] = mapped_column(Boolean, default=False)


class CooldownRow(Base):
    __tablename__ = "llm_cooldowns"
    bucket: Mapped[str] = mapped_column(String(255), primary_key=True)
    until: Mapped[float] = mapped_column(Float)


@dataclass(frozen=True)
class Reservation:
    id: int


@dataclass(frozen=True)
class Refused:
    reason: str
    #: Seconds until a retry could work.
    retry_after: float


@dataclass(frozen=True)
class Usage:
    provider: str
    model: str
    requests: int
    tokens: int
    failed: int


def bucket_for(provider: str, model: str, *, shared: bool) -> str:
    return provider if shared else f"{provider}:{model}"


class QuotaTracker:
    def __init__(
        self, database: Database, *, clock: Callable[[], float] = lambda: utcnow().timestamp()
    ) -> None:
        self._db = database
        self._clock = clock

    async def reserve(
        self, provider: str, model: str, *, limits: Limits, tokens: int, shared: bool
    ) -> Reservation | Refused:
        bucket = bucket_for(provider, model, shared=shared)
        now = self._clock()
        async with self._db.write() as session:
            cooldown = await session.get(CooldownRow, bucket)
            if cooldown is not None and cooldown.until > now:
                return Refused("cooling down", cooldown.until - now)
            for window, max_requests, max_tokens, name in (
                (MINUTE, limits.requests_per_minute, limits.tokens_per_minute, "minute"),
                (DAY, limits.requests_per_day, limits.tokens_per_day, "day"),
            ):
                refused = await self._check(
                    session, bucket, now, window, max_requests, max_tokens, tokens, name
                )
                if refused is not None:
                    return refused
            row = UsageRow(
                bucket=bucket,
                provider=provider,
                model=model,
                created_at=now,
                tokens=tokens,
                ok=False,
            )
            session.add(row)
            await session.flush()
            return Reservation(row.id)

    @staticmethod
    async def _check(
        session: AsyncSession,
        bucket: str,
        now: float,
        window: float,
        max_requests: int | None,
        max_tokens: int | None,
        tokens: int,
        name: str,
    ) -> Refused | None:
        if max_requests is None and max_tokens is None:
            return None
        query = select(
            func.count(), func.coalesce(func.sum(UsageRow.tokens), 0), func.min(UsageRow.created_at)
        ).where(UsageRow.bucket == bucket, UsageRow.created_at > now - window)
        count, used, oldest = (await session.execute(query)).one()
        if max_tokens is not None and tokens > max_tokens:
            return Refused(f"one request is larger than the token limit per {name}", window)
        retry_after = max(0.0, (oldest or now) + window - now)
        if max_requests is not None and count >= max_requests:
            return Refused(f"request limit per {name} reached", retry_after)
        if max_tokens is not None and used + tokens > max_tokens:
            return Refused(f"token limit per {name} reached", retry_after)
        return None

    async def settle(
        self, reservation: Reservation, *, ok: bool, tokens: int | None = None
    ) -> None:
        async with self._db.write() as session:
            row = await session.get(UsageRow, reservation.id)
            if row is not None:
                row.ok = ok
                if tokens is not None:
                    row.tokens = tokens

    async def cool_down(self, provider: str, model: str, seconds: float, *, shared: bool) -> None:
        bucket = bucket_for(provider, model, shared=shared)
        async with self._db.write() as session:
            await session.merge(CooldownRow(bucket=bucket, until=self._clock() + seconds))

    async def usage_last_day(self) -> list[Usage]:
        query = (
            select(
                UsageRow.provider,
                UsageRow.model,
                func.count(),
                func.coalesce(func.sum(UsageRow.tokens), 0),
                func.sum(func.iif(UsageRow.ok, 0, 1)),
            )
            .where(UsageRow.created_at > self._clock() - DAY)
            .group_by(UsageRow.provider, UsageRow.model)
            .order_by(UsageRow.provider, UsageRow.model)
        )
        async with self._db.read() as session:
            rows = (await session.execute(query)).all()
        return [Usage(p, m, int(n), int(t), int(f)) for p, m, n, t, f in rows]
