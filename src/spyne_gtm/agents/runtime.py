"""Everything the agent graphs need, built once per command."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

# Imported for its tables.
import spyne_gtm.outreach.experiments
import spyne_gtm.outreach.store
import spyne_gtm.outreach.transport  # noqa: F401
from spyne_gtm.core.cache import ContentCache
from spyne_gtm.core.config import AppConfig
from spyne_gtm.llm.fake import fake_client, fake_routes
from spyne_gtm.llm.quota import QuotaTracker
from spyne_gtm.llm.router import LLMRouter
from spyne_gtm.llm.settings import load_llm_routes
from spyne_gtm.memory.store import LocalStore, PineconeError, PineconeStore, VectorStore
from spyne_gtm.observability.tracing import Tracer, make_tracer
from spyne_gtm.outreach.autonomy import Autonomy
from spyne_gtm.outreach.safety import SafetyGate
from spyne_gtm.outreach.settings import GtmSettings, load_gtm_settings
from spyne_gtm.outreach.store import OutreachStore
from spyne_gtm.outreach.transport import Delivery, FileOnly, SmtpTestDelivery
from spyne_gtm.sales.services import GtmServices, gtm_services


@dataclass
class AgentRuntime:
    gtm: GtmServices
    settings: GtmSettings
    outreach: OutreachStore
    gate: SafetyGate
    autonomy: Autonomy
    router: LLMRouter | None
    checkpointer: AsyncSqliteSaver
    tracer: Tracer
    model_mode: str
    memory: VectorStore
    #: CRM writes that failed this run. The CRM is a copy, so failures never stop the flow,
    #: but they are counted and reported.
    crm_errors: int = 0

    @property
    def run_config(self) -> RunnableConfig:
        return self.tracer.run_config()


def checkpoint_path(config: AppConfig) -> Path:
    url = config.settings.database_url
    if url.startswith("sqlite+aiosqlite:///") and ":memory:" not in url:
        database = Path(url.removeprefix("sqlite+aiosqlite:///"))
        return database.with_name(database.stem + "-checkpoints.db")
    return Path(config.root) / "data" / "checkpoints.db"


@asynccontextmanager
async def agent_runtime(
    config: AppConfig,
    *,
    model_mode: str = "auto",
    local_crm: bool = False,
    count_synthetic: bool = True,
    max_llm_calls: int | None = None,
) -> AsyncIterator[AgentRuntime]:
    """``model_mode``: "auto" uses keyed providers, "fake" the offline model, "none" templates."""
    settings = load_gtm_settings(config)
    tracer = make_tracer(config)
    async with gtm_services(config, local_crm=local_crm) as gtm:
        outreach = OutreachStore(gtm.database)
        router: LLMRouter | None = None
        if model_mode in {"auto", "fake"}:
            routes = load_llm_routes(config)
            kwargs = {}
            if model_mode == "fake":
                routes = fake_routes(routes)
                kwargs["client_factory"] = fake_client
            router = LLMRouter(
                routes,
                config.secrets,
                QuotaTracker(gtm.database),
                ContentCache(gtm.database),
                run_config=tracer.run_config(),
                max_calls=max_llm_calls or settings.budget.max_llm_calls_per_run,
                **kwargs,  # type: ignore[arg-type]
            )
            if not any(router.usable(task) for task in routes.routes):
                router = None
        memory = await _memory(config, settings)
        path = checkpoint_path(config)
        path.parent.mkdir(parents=True, exist_ok=True)
        async with AsyncSqliteSaver.from_conn_string(str(path)) as saver:
            try:
                yield AgentRuntime(
                    gtm=gtm,
                    settings=settings,
                    outreach=outreach,
                    gate=SafetyGate(settings, outreach, gtm.guard, make_delivery(config)),
                    autonomy=Autonomy(settings.autonomy, outreach, count_synthetic=count_synthetic),
                    router=router,
                    checkpointer=saver,
                    tracer=tracer,
                    model_mode=model_mode if router is not None else "template",
                    memory=memory,
                )
            finally:
                tracer.flush()
                if isinstance(memory, PineconeStore):
                    await memory.aclose()


async def _memory(config: AppConfig, settings: GtmSettings) -> VectorStore:
    """Pinecone when a key is set, else local keyword search. Claims are indexed each run."""
    key = config.secrets.pinecone_api_key
    if key is not None:
        store = PineconeStore(key)
        try:
            await store.upsert("claims", settings.claims)
            return store
        except PineconeError as exc:
            await store.aclose()
            from spyne_gtm.core.log import get_logger

            get_logger(__name__).warning("memory.pinecone_unavailable", error=str(exc))
    local = LocalStore()
    await local.upsert("claims", settings.claims)
    return local


def make_delivery(config: AppConfig) -> Delivery:
    """File-only unless GTM_DELIVERY_MODE=smtp_test and the SMTP settings are complete."""
    s = config.secrets
    if (s.delivery_mode or "file").strip().lower() != "smtp_test":
        return FileOnly()
    if not (s.smtp_user and s.smtp_password and s.test_inbox):
        raise ValueError(
            "GTM_DELIVERY_MODE=smtp_test needs GTM_SMTP_USER, GTM_SMTP_PASSWORD and GTM_TEST_INBOX"
        )
    return SmtpTestDelivery(
        host=s.smtp_host or "smtp.gmail.com",
        port=s.smtp_port or 587,
        user=s.smtp_user,
        # Google shows app passwords in groups of four; the spaces are not part of it.
        password=s.smtp_password.get_secret_value().replace(" ", ""),
        test_inboxes=s.test_inbox.split(","),
    )
