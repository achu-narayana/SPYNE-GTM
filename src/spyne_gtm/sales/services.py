"""Everything the GTM layer needs, built once per command. No browser or crawler is loaded."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

# Imported for their tables, which must be registered before the schema is created.
import spyne_gtm.crm.compai
import spyne_gtm.crm.local
import spyne_gtm.llm.quota
import spyne_gtm.monitor.store
import spyne_gtm.sales.groups  # noqa: F401
from spyne_gtm.core.compliance import ComplianceGuard
from spyne_gtm.core.config import AppConfig
from spyne_gtm.core.storage import Database, Storage
from spyne_gtm.crm.base import CrmAdapter, CrmPolicy
from spyne_gtm.crm.compai import CompAiCrm
from spyne_gtm.crm.local import LocalCrm
from spyne_gtm.sales.scoring import ScoringRules, load_scoring_rules
from spyne_gtm.sales.store import LeadStore


@dataclass
class GtmServices:
    config: AppConfig
    database: Database
    guard: ComplianceGuard
    storage: Storage
    leads: LeadStore
    rules: ScoringRules
    crm: CrmAdapter


def make_guard(config: AppConfig) -> ComplianceGuard:
    return ComplianceGuard(config.settings.compliance, config.sources)


@asynccontextmanager
async def gtm_services(config: AppConfig, *, local_crm: bool = False) -> AsyncIterator[GtmServices]:
    guard = make_guard(config)
    async with Database(config.settings.database_url) as database:
        storage = Storage(database, guard)
        policy = CrmPolicy(guard, demo_mode=True)
        secrets = config.secrets
        crm: CrmAdapter
        if not local_crm and secrets.crm_base_url and secrets.crm_api_key:
            crm = CompAiCrm(secrets.crm_base_url, secrets.crm_api_key, database, policy)
        else:
            crm = LocalCrm(database, policy)
        try:
            yield GtmServices(
                config,
                database,
                guard,
                storage,
                LeadStore(database, storage),
                load_scoring_rules(config),
                crm,
            )
        finally:
            if isinstance(crm, CompAiCrm):
                await crm.aclose()
