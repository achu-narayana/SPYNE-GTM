"""Web collection with Crawl4AI: concurrent batches, interaction and network capture."""

import asyncio
import os
import weakref
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urldefrag

from crawl4ai import (
    AsyncWebCrawler,
    BrowserConfig,
    CacheMode,
    CrawlerRunConfig,
    ProxyConfig,
    RateLimiter,
    SemaphoreDispatcher,
)

from spyne_gtm.collectors.gate import FetchGate
from spyne_gtm.collectors.page_base import (
    MAX_JSON_BODY,
    MAX_NETWORK_ENTRIES,
    FetchOptions,
    HostRefused,
    PageCollector,
    block_private_requests,
)
from spyne_gtm.collectors.scripts import interaction_script
from spyne_gtm.core.cache import ContentCache
from spyne_gtm.core.config import AppConfig
from spyne_gtm.core.models import FetchedPage, NetworkResponse, PageLink
from spyne_gtm.core.ratelimit import (
    CircuitBreaker,
    DomainRateLimiter,
    Refusal,
    parse_retry_after,
)
from spyne_gtm.core.urls import normalize_url

NAME = "crawl4ai"
MAX_REMEMBERED_STATUSES = 5000


@dataclass
class _Batch:
    """What one ``arun_many`` call learned while it ran."""

    delays: dict[str, float]
    refused: dict[str, Refusal] = field(default_factory=dict)
    reported: set[str] = field(default_factory=set)


class _PacedLimiter(RateLimiter):  # type: ignore[misc]
    """Routes Crawl4AI's dispatcher through our pacing and circuit breaker."""

    def __init__(self, collector: "Crawl4AICollector", batch: _Batch) -> None:
        super().__init__(max_retries=0)  # retries belong to the router
        self._collector = collector
        self._batch = batch

    async def wait_if_needed(self, url: str) -> None:
        try:
            await self._collector._wait_turn(url, self._batch.delays)
        except HostRefused as exc:
            self._batch.refused[url] = exc.refusal
            raise

    def update_delay(self, url: str, status_code: int) -> bool:
        # Called as each response arrives, so queued requests see its effect.
        seen = self._collector._observed_status(url)
        if seen is not None and seen >= 400:
            status_code = seen  # the library can report 200 for a refused page
        if status_code >= 400:
            self._collector._report_status(
                url, status_code, self._collector._observed_retry_after(url)
            )
            self._batch.reported.add(url)
        return True


class _PacedDispatcher(SemaphoreDispatcher):  # type: ignore[misc]
    """Takes a slot before pacing, so the breaker check sees earlier responses.

    The library calls the rate limiter before acquiring its own semaphore, which would
    let every queued URL pass the check before the first response arrives.
    """

    def __init__(self, concurrency: int, limiter: RateLimiter) -> None:
        super().__init__(
            semaphore_count=concurrency, max_session_permit=concurrency, rate_limiter=limiter
        )
        self._slots = asyncio.Semaphore(concurrency)

    async def crawl_url(self, *args: Any, **kwargs: Any) -> Any:
        async with self._slots:
            return await super().crawl_url(*args, **kwargs)


def _status_key(url: str) -> str:
    try:
        return normalize_url(urldefrag(url).url)
    except ValueError:
        return url


def _proxy(config: AppConfig) -> ProxyConfig | None:
    if not config.settings.proxy.enabled:
        return None
    if config.secrets.proxy_url is None:
        raise ValueError("proxy is enabled but GTM_PROXY_URL is not set")
    return ProxyConfig.from_string(config.secrets.proxy_url.get_secret_value())


class Crawl4AICollector(PageCollector):
    name = NAME

    def __init__(
        self,
        config: AppConfig,
        gate: FetchGate,
        limiter: DomainRateLimiter,
        breaker: CircuitBreaker,
        cache: ContentCache | None = None,
        *,
        browser_args: Sequence[str] = (),
    ) -> None:
        super().__init__(config, gate, limiter, breaker, cache)
        self._browser_args = list(browser_args)
        self._crawler: AsyncWebCrawler | None = None
        self._start_lock = asyncio.Lock()
        self._guards: weakref.WeakKeyDictionary[Any, asyncio.Task[None]] = (
            weakref.WeakKeyDictionary()
        )
        #: Top-level navigations as the browser received them: status and Retry-After.
        self._statuses: dict[str, int] = {}
        self._retry_after: dict[str, str] = {}

    # -- browser --------------------------------------------------------

    async def _get_crawler(self) -> AsyncWebCrawler:
        async with self._start_lock:
            if self._crawler is None:
                os.environ.setdefault("CRAWL4AI_NO_CLOUD_NOTICE", "1")
                profile = self._config.settings.crawl.profile_dir
                browser = BrowserConfig(
                    headless=True,
                    verbose=False,
                    user_agent=self._config.settings.user_agent,
                    ignore_https_errors=False,
                    proxy_config=_proxy(self._config),
                    use_persistent_context=profile is not None,
                    user_data_dir=None if profile is None else str(profile),
                    extra_args=self._browser_args,
                )
                crawler = AsyncWebCrawler(config=browser)
                crawler.crawler_strategy.set_hook("on_page_context_created", self._guard_page)
                await crawler.start()
                self._crawler = crawler
            return self._crawler

    async def _guard_page(self, page: Any, context: Any = None, **_: Any) -> Any:
        """Abort browser requests to private addresses (links, scripts, images, XHR)."""
        if context is not None:
            # Pages that start together must all wait until the guard is in place.
            if context not in self._guards:
                self._guards[context] = asyncio.ensure_future(self._install_guard(context))
            await self._guards[context]
        return page

    async def _install_guard(self, context: Any) -> None:
        context.on("response", self._note_response)
        await context.route("**/*", self._route)

    def _note_response(self, response: Any) -> None:
        try:
            request = response.request
            if not request.is_navigation_request() or request.frame.parent_frame is not None:
                return
        except Exception:  # service worker requests have no frame
            return
        if len(self._statuses) >= MAX_REMEMBERED_STATUSES:
            oldest = next(iter(self._statuses))
            self._forget(oldest)
        key = _status_key(response.url)
        self._forget(key)
        self._statuses[key] = response.status
        if header := response.headers.get("retry-after"):
            self._retry_after[key] = header

    def _forget(self, key: str) -> None:
        self._statuses.pop(key, None)
        self._retry_after.pop(key, None)

    def _observed_status(self, url: str) -> int | None:
        return self._statuses.get(_status_key(url))

    def _observed_retry_after(self, url: str) -> float | None:
        return parse_retry_after(self._retry_after.get(_status_key(url)))

    async def _route(self, route: Any) -> None:
        await block_private_requests(self._gate.network, route)

    async def close(self) -> None:
        if self._crawler is not None:
            crawler, self._crawler = self._crawler, None
            await crawler.close()

    def _run_config(self, options: FetchOptions, session_id: str | None) -> CrawlerRunConfig:
        crawl = self._config.settings.crawl
        return CrawlerRunConfig(
            cache_mode=CacheMode.BYPASS,
            wait_until="domcontentloaded",
            page_timeout=crawl.page_timeout_ms,
            wait_for=options.wait_for,
            delay_before_return_html=crawl.settle_seconds,
            js_code=interaction_script(
                scroll=options.scroll,
                load_more=options.load_more,
                delay_seconds=crawl.scroll_delay_seconds,
                max_steps=crawl.scroll_max_steps,
            ),
            remove_consent_popups=True,
            capture_network_requests=options.capture_network,
            check_robots_txt=False,  # enforced by FetchGate
            max_retries=0,  # retries belong to one layer, outside the library
            session_id=session_id,
            verbose=False,
        )

    # -- loading --------------------------------------------------------

    async def _load_many(
        self,
        urls: list[str],
        options: FetchOptions,
        delays: dict[str, float],
        session_id: str | None,
    ) -> list[FetchedPage]:
        crawler = await self._get_crawler()
        run_config = self._run_config(options, session_id)
        batch = _Batch(delays)
        limiter = _PacedLimiter(self, batch)
        for url in urls:
            self._forget(_status_key(url))
        results: list[Any] = []
        if session_id is None:
            dispatcher = _PacedDispatcher(self._config.settings.crawl.concurrency, limiter)
            results = list(await crawler.arun_many(urls, config=run_config, dispatcher=dispatcher))
        else:
            for url in urls:
                try:
                    await limiter.wait_if_needed(url)
                    result = await crawler.arun(url, config=run_config)
                except Exception as exc:  # the library raises assorted browser errors
                    results.append(_Failure(url, str(exc)))
                    continue
                if result.status_code:
                    limiter.update_delay(url, result.status_code)
                results.append(result)

        by_url = {result.url: result for result in results}
        return [await self._to_page(url, by_url.get(url), options, batch) for url in urls]

    async def _to_page(
        self, url: str, result: Any, options: FetchOptions, batch: _Batch
    ) -> FetchedPage:
        if refusal := batch.refused.get(url):
            return self._not_requested(url, refusal)
        status = getattr(result, "status_code", None)
        final_url = getattr(result, "redirected_url", None) or url
        if not final_url.startswith(("http://", "https://")):
            final_url = url
        observed = self._observed_status(final_url)
        if observed is not None:
            status = observed
        elif status is not None and not getattr(result, "response_headers", None):
            status = None  # without a response the library invents status 200
        elif status is not None and 300 <= status < 400:
            # After a redirect the library's first status is the 3xx.
            status = getattr(result, "redirected_status_code", None)
        error = getattr(result, "error_message", "") or ""
        if result is None:
            error = "crawler returned no result"
        page = await self._judge(
            url,
            options,
            status=status,
            html=getattr(result, "html", "") or "",
            final_url=final_url,
            error=error,
            retry_after=self._observed_retry_after(final_url),
            reported=url in batch.reported,
        )
        if page.html:
            markdown = getattr(result, "markdown", None)
            page.markdown = str(getattr(markdown, "raw_markdown", "") or "")
            page.links = _links(getattr(result, "links", None))
            page.network = _network(getattr(result, "network_requests", None))
        return page


@dataclass
class _Failure:
    url: str
    error_message: str


def _links(links: Any) -> list[PageLink]:
    found: dict[str, PageLink] = {}
    for group in ("internal", "external"):
        for item in (links or {}).get(group, []):
            if href := item.get("href"):
                found.setdefault(href, PageLink(url=href, text=(item.get("text") or "")[:200]))
    return list(found.values())


def _network(events: Any) -> list[NetworkResponse]:
    responses: list[NetworkResponse] = []
    for event in events or []:
        if event.get("event_type") != "response":
            continue
        headers = {str(k).lower(): v for k, v in (event.get("headers") or {}).items()}
        content_type = str(headers.get("content-type", ""))
        body = (event.get("body") or {}).get("text")
        keep = "json" in content_type and isinstance(body, str) and len(body) <= MAX_JSON_BODY
        responses.append(
            NetworkResponse(
                url=event.get("url", ""),
                status=event.get("status"),
                content_type=content_type,
                body=body if keep else None,
            )
        )
        if len(responses) >= MAX_NETWORK_ENTRIES:
            break
    return responses
