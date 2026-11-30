"""Dealer groups: showrooms that belong together, so a group is pitched once.

Two companies are linked when they publish the same phone number, or a mailbox on the
same email domain that is not their own website (e.g. two sites both listing
sales@lakesidegroup.com). Links are joined transitively. This is a heuristic: shared call
centres can link unrelated dealers, so groups are shown to people, not hidden.
"""

import re
from collections import defaultdict
from collections.abc import Iterable

from sqlalchemy import Float, String, delete, select
from sqlalchemy.orm import Mapped, mapped_column

from spyne_gtm.core.models import Company, content_hash, utcnow
from spyne_gtm.core.storage import Base, Database
from spyne_gtm.core.urls import domain_matches

_GROUP_WORDS = re.compile(
    r"\b(group|automotive|auto group|motor group|family of dealerships)\b", re.IGNORECASE
)


class GroupRow(Base):
    __tablename__ = "dealer_groups"
    domain: Mapped[str] = mapped_column(String(255), primary_key=True)
    group_id: Mapped[str] = mapped_column(String(16), index=True)
    group_name: Mapped[str] = mapped_column(String(200))
    reason: Mapped[str] = mapped_column(String(200))
    updated_at: Mapped[float] = mapped_column(Float)


def _phone_key(phone: str | None) -> str | None:
    digits = re.sub(r"\D", "", phone or "")
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return digits if len(digits) == 10 else None


def find_groups(companies: Iterable[Company]) -> dict[str, tuple[str, str, str]]:
    """domain -> (group id, group name, reason) for companies in a group of two or more."""
    items = {c.domain: c for c in companies}
    parent = {d: d for d in items}

    def root(d: str) -> str:
        while parent[d] != d:
            parent[d] = parent[parent[d]]
            d = parent[d]
        return d

    reasons: dict[str, set[str]] = defaultdict(set)
    keys: dict[str, list[str]] = defaultdict(list)
    for domain, company in items.items():
        if (phone := _phone_key(company.phone)) is not None:
            keys[f"phone:{phone}"].append(domain)
        for email in company.emails:
            mail_domain = email.rpartition("@")[2].lower()
            if mail_domain and not domain_matches(mail_domain, domain):
                keys[f"email domain {mail_domain}"].append(domain)
    for key, domains in keys.items():
        for other in domains[1:]:
            parent[root(other)] = root(domains[0])
        if len(domains) > 1:
            for domain in domains:
                reasons[domain].add("same phone" if key.startswith("phone:") else key)
    members: dict[str, list[str]] = defaultdict(list)
    for domain in items:
        members[root(domain)].append(domain)
    result = {}
    for group in members.values():
        if len(group) < 2:
            continue
        group.sort()
        named = [items[d].name for d in group if _GROUP_WORDS.search(items[d].name)]
        name = (named[0] if named else f"{items[group[0]].name} group")[:200]
        group_id = content_hash("|".join(group))[:12]
        for domain in group:
            result[domain] = (group_id, name, ", ".join(sorted(reasons[domain])))
    return result


class GroupStore:
    def __init__(self, database: Database) -> None:
        self.db = database

    async def rebuild(self, companies: Iterable[Company]) -> int:
        groups = find_groups(companies)
        now = utcnow().timestamp()
        async with self.db.write() as session:
            await session.execute(delete(GroupRow))
            for domain, (group_id, name, reason) in groups.items():
                session.add(
                    GroupRow(
                        domain=domain,
                        group_id=group_id,
                        group_name=name,
                        reason=reason,
                        updated_at=now,
                    )
                )
        return len({g for g, _, _ in groups.values()})

    async def all(self) -> dict[str, GroupRow]:
        async with self.db.read() as session:
            return {r.domain: r for r in (await session.execute(select(GroupRow))).scalars()}

    async def siblings(self, domain: str) -> list[str]:
        rows = await self.all()
        row = rows.get(domain)
        if row is None:
            return []
        return sorted(d for d, r in rows.items() if r.group_id == row.group_id and d != domain)
