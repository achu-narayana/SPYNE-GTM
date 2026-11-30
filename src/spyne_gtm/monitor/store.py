"""Tables for watched sources, seen posts and alerts."""

import json

from sqlalchemy import Boolean, Float, Integer, String, Text, select
from sqlalchemy.orm import Mapped, mapped_column

from spyne_gtm.core.models import utcnow
from spyne_gtm.core.storage import Base, Database


class WatchStateRow(Base):
    __tablename__ = "watch_state"
    domain: Mapped[str] = mapped_column(String(255), primary_key=True)
    sources_json: Mapped[str] = mapped_column(Text, default="[]")
    discovered_at: Mapped[float] = mapped_column(Float, default=0)
    last_checked: Mapped[float] = mapped_column(Float, default=0)
    status: Mapped[str] = mapped_column(String(32), default="new")
    detail: Mapped[str] = mapped_column(Text, default="")


class PostRow(Base):
    __tablename__ = "posts"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    domain: Mapped[str] = mapped_column(String(255), index=True)
    url: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text)
    summary: Mapped[str] = mapped_column(Text, default="")
    published_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    first_seen: Mapped[float] = mapped_column(Float, index=True)
    #: True for posts that existed at the first check; they never raise alerts.
    baseline: Mapped[bool] = mapped_column(Boolean, default=False)
    signals_json: Mapped[str] = mapped_column(Text, default="[]")
    flags_json: Mapped[str] = mapped_column(Text, default="[]")


class AlertRow(Base):
    __tablename__ = "alerts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    at: Mapped[float] = mapped_column(Float, index=True)
    domain: Mapped[str] = mapped_column(String(255), index=True)
    #: new_post, tier_change
    kind: Mapped[str] = mapped_column(String(24))
    title: Mapped[str] = mapped_column(Text)
    detail: Mapped[str] = mapped_column(Text, default="")
    post_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    delivered_json: Mapped[str] = mapped_column(Text, default="[]")
    read: Mapped[bool] = mapped_column(Boolean, default=False)


class WatchStore:
    def __init__(self, database: Database) -> None:
        self.db = database

    async def state(self, domain: str) -> WatchStateRow | None:
        async with self.db.read() as session:
            return await session.get(WatchStateRow, domain)

    async def save_state(self, row: WatchStateRow) -> None:
        async with self.db.write() as session:
            await session.merge(row)

    async def known_post_ids(self, domain: str) -> set[str]:
        async with self.db.read() as session:
            query = select(PostRow.id).where(PostRow.domain == domain)
            return set((await session.execute(query)).scalars())

    async def add_post(self, row: PostRow) -> None:
        async with self.db.write() as session:
            session.add(row)

    async def posts(self, domain: str | None = None) -> list[PostRow]:
        query = select(PostRow).order_by(PostRow.first_seen.desc())
        if domain is not None:
            query = query.where(PostRow.domain == domain)
        async with self.db.read() as session:
            return list((await session.execute(query)).scalars())

    async def add_alert(
        self, domain: str, kind: str, title: str, detail: str, post_id: str | None = None
    ) -> AlertRow:
        row = AlertRow(
            at=utcnow().timestamp(),
            domain=domain,
            kind=kind,
            title=title[:300],
            detail=detail[:1000],
            post_id=post_id,
        )
        async with self.db.write() as session:
            session.add(row)
            await session.flush()
        return row

    async def mark_delivered(self, alert_id: int, channels: list[str]) -> None:
        async with self.db.write() as session:
            row = await session.get(AlertRow, alert_id)
            if row is not None:
                row.delivered_json = json.dumps(channels)

    async def alerts(self, *, unread: bool = False, limit: int = 200) -> list[AlertRow]:
        query = select(AlertRow).order_by(AlertRow.id.desc()).limit(limit)
        if unread:
            query = query.where(AlertRow.read.is_(False))
        async with self.db.read() as session:
            return list((await session.execute(query)).scalars())

    async def mark_read(self) -> int:
        async with self.db.write() as session:
            rows = list(
                (await session.execute(select(AlertRow).where(AlertRow.read.is_(False)))).scalars()
            )
            for row in rows:
                row.read = True
            return len(rows)
