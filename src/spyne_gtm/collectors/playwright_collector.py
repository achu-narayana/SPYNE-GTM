"""Direct Playwright collection: the patient second pass for incomplete pages.

Compared with the first pass it waits for the network to go quiet, scrolls with real
wheel events, and gives lazy content longer to arrive. Each page gets a fresh browser
context. It does not use the persistent profile.

Stealth patches are applied only to domains listed in ``stealth.domains``. Even then
the configured User-Agent is sent, so the crawler still identifies itself.
"""

import asyncio
from collections.abc import Sequence
from contextlib import suppress
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit

from bs4 import BeautifulSoup
from crawl4ai import DefaultMarkdownGenerator
from playwright.async_api import Browser, Playwright, ProxySettings, async_playwright
from playwright.async_api import Error as PlaywrightError
from playwright_stealth import Stealth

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
from spyne_gtm.core.log import get_logger
from spyne_gtm.core.models import FetchedPage, NetworkResponse, PageLink
from spyne_gtm.core.ratelimit import CircuitBreaker, DomainRateLimiter, parse_retry_after
from spyne_gtm.core.urls import domain_matches

NAME = "playwright"
_VIEWPORT_HEIGHT = 900
_WHEEL_PAUSE_MS = 150
_BODY_TIMEOUT_SECONDS = 5.0
log = get_logger(__name__)


def uses_stealth(config: AppConfig, url: str) -> bool:
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return False  # the gate refuses malformed URLs
    return any(domain_matches(host, domain.lower()) for domain in config.settings.stealth.domains)


def _proxy(config: AppConfig) -> ProxySettings | None:
    if not config.settings.proxy.enabled:
        return None
    if config.secrets.proxy_url is None:
        raise ValueError("proxy is enabled but GTM_PROXY_URL is not set")
    parts = urlsplit(config.secrets.proxy_url.get_secret_value())
    if not parts.hostname:
        raise ValueError("GTM_PROXY_URL must look like http://user:password@host:port")
    server = f"{parts.scheme}://{parts.hostname}" + (f":{parts.port}" if parts.port else "")
    proxy = ProxySettings(server=server)
    if parts.username:
        proxy["username"] = unquote(parts.username)
        proxy["password"] = unquote(parts.password or "")
    return proxy


class PlaywrightCollector(PageCollector):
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
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._start_lock = asyncio.Lock()
        self._slots = asyncio.Semaphore(config.settings.crawl.concurrency)

    async def _get_browser(self) -> Browser:
        async with self._start_lock:
            if self._browser is None or not self._browser.is_connected():
                if self._playwright is None:
                    self._playwright = await async_playwright().start()
                self._browser = await self._playwright.chromium.launch(
                    headless=True, args=self._browser_args, proxy=_proxy(self._config)
                )
            return self._browser

    async def close(self) -> None:
        browser, self._browser = self._browser, None
        playwright, self._playwright = self._playwright, None
        if browser is not None:
            await browser.close()
        if playwright is not None:
            await playwright.stop()

    async def _load_many(
        self,
        urls: list[str],
        options: FetchOptions,
        delays: dict[str, float],
        session_id: str | None,
    ) -> list[FetchedPage]:
        if session_id is not None:
            raise ValueError("the playwright collector does not support sessions")
        browser = await self._get_browser()  # a launch failure is not the hosts' fault
        return list(
            await asyncio.gather(*(self._one(browser, url, options, delays) for url in urls))
        )

    async def _one(
        self, browser: Browser, url: str, options: FetchOptions, delays: dict[str, float]
    ) -> FetchedPage:
        async with self._slots:
            try:
                await self._wait_turn(url, delays)
            except HostRefused as exc:
                return self._not_requested(url, exc.refusal)
            # Page scripts can stall calls that have no timeout of their own.
            deadline = self._config.settings.crawl.page_timeout_ms * 3 / 1000
            try:
                async with asyncio.timeout(deadline):
                    return await self._load(browser, url, options)
            except (PlaywrightError, TimeoutError) as exc:
                return await self._judge(
                    url,
                    options,
                    status=None,
                    html="",
                    final_url=url,
                    error=str(exc) or f"page did not finish within {deadline:.0f} s",
                )

    async def _load(self, browser: Browser, url: str, options: FetchOptions) -> FetchedPage:
        settings = self._config.settings
        context = await browser.new_context(
            user_agent=settings.user_agent,
            viewport={"width": 1366, "height": _VIEWPORT_HEIGHT},
            ignore_https_errors=False,
            service_workers="block",  # they would bypass the request guard
            accept_downloads=False,
        )
        readers: list[asyncio.Task[None]] = []
        try:
            if uses_stealth(self._config, url):
                log.info("stealth", url=url)
                stealth = Stealth(navigator_user_agent=False, sec_ch_ua=False)
                await stealth.apply_stealth_async(context)

            async def route(request_route: Any) -> None:
                await block_private_requests(self._gate.network, request_route)

            await context.route("**/*", route)
            page = await context.new_page()
            navigations: list[Any] = []
            network: list[NetworkResponse] = []

            def note(response: Any) -> None:
                request = response.request
                if request.is_navigation_request() and request.frame == page.main_frame:
                    navigations.append(response)
                if options.capture_network and len(network) < MAX_NETWORK_ENTRIES:
                    entry = NetworkResponse(
                        url=response.url,
                        status=response.status,
                        content_type=response.headers.get("content-type", ""),
                    )
                    network.append(entry)
                    if "json" in entry.content_type:
                        readers.append(asyncio.ensure_future(_read_body(response, entry)))

            page.on("response", note)
            error = ""
            try:
                await page.goto(
                    url, wait_until="domcontentloaded", timeout=settings.crawl.page_timeout_ms
                )
            except PlaywrightError as exc:
                error = str(exc)
            if navigations and navigations[-1].status < 400:
                error = await self._interact(page, options) or error

            status: int | None = None
            retry_after: float | None = None
            html = ""
            final_url = url
            if navigations:
                last = navigations[-1]
                status = last.status
                retry_after = parse_retry_after(last.headers.get("retry-after"))
                with suppress(PlaywrightError):
                    html = await page.content()
                if page.url.startswith(("http://", "https://")):
                    final_url = page.url
            result = await self._judge(
                url,
                options,
                status=status,
                html=html,
                final_url=final_url,
                error=error,
                retry_after=retry_after,
            )
            if readers:
                await asyncio.wait(readers, timeout=_BODY_TIMEOUT_SECONDS)
            if result.html:
                result.markdown = _markdown(result.html, final_url)
                result.links = _links(result.html, final_url)
                result.network = network
            return result
        finally:
            for reader in readers:
                reader.cancel()
            await context.close()

    async def _interact(self, page: Any, options: FetchOptions) -> str:
        """Wait, scroll and press "load more". Returns a wait failure, if any."""
        settings = self._config.settings
        await self._quiet_network(page)
        error = ""
        if options.wait_for:
            try:
                kind, _, condition = options.wait_for.partition(":")
                if kind == "js":
                    await page.wait_for_function(condition, timeout=settings.crawl.page_timeout_ms)
                else:
                    selector = condition if kind == "css" else options.wait_for
                    await page.wait_for_selector(
                        selector, state="attached", timeout=settings.crawl.page_timeout_ms
                    )
            except PlaywrightError as exc:
                error = f"wait condition failed: {exc}"
        await asyncio.sleep(settings.crawl.settle_seconds)
        try:
            if options.scroll:
                await self._wheel_through(page)
            script = interaction_script(
                scroll=options.scroll,
                load_more=options.load_more,
                delay_seconds=settings.playwright.scroll_delay_seconds,
                max_steps=settings.playwright.scroll_max_steps,
            )
            await page.evaluate(f"async () => {{ {script} }}")
        except PlaywrightError as exc:
            # Typically a click that navigated. The page is still worth reading.
            log.warning("interaction_failed", url=page.url, error=str(exc)[:300])
        await self._quiet_network(page)
        return error

    async def _quiet_network(self, page: Any) -> None:
        timeout = self._config.settings.playwright.network_idle_ms
        if timeout:  # Playwright treats 0 as "no limit"
            with suppress(PlaywrightError):  # pages that poll never go quiet
                await page.wait_for_load_state("networkidle", timeout=timeout)

    async def _wheel_through(self, page: Any) -> None:
        """Scroll a screen at a time so that content halfway down is seen too."""
        await page.mouse.move(600, _VIEWPORT_HEIGHT // 2)
        for _ in range(self._config.settings.playwright.scroll_max_steps):
            await page.mouse.wheel(0, _VIEWPORT_HEIGHT)
            await page.wait_for_timeout(_WHEEL_PAUSE_MS)
            if await page.evaluate(
                "() => window.innerHeight + window.scrollY "
                ">= document.documentElement.scrollHeight - 2"
            ):
                break


async def _read_body(response: Any, entry: NetworkResponse) -> None:
    try:
        body = await response.text()
    except (PlaywrightError, UnicodeDecodeError):
        return  # redirects and closed pages have no readable body
    if len(body) <= MAX_JSON_BODY:
        entry.body = body


def _markdown(html: str, base_url: str) -> str:
    generated = DefaultMarkdownGenerator().generate_markdown(
        html, base_url=base_url, citations=False
    )
    return str(generated.raw_markdown or "")


def _links(html: str, page_url: str) -> list[PageLink]:
    soup = BeautifulSoup(html, "lxml")
    base = soup.find("base", href=True)
    root = urljoin(page_url, str(base["href"])) if base else page_url
    found: dict[str, PageLink] = {}
    for anchor in soup.find_all("a", href=True):
        try:
            target = urljoin(root, str(anchor["href"]).strip())
        except ValueError:
            continue
        if target.startswith(("http://", "https://")):
            text = " ".join(anchor.get_text(" ").split())[:200]
            found.setdefault(target, PageLink(url=target, text=text))
    return list(found.values())
