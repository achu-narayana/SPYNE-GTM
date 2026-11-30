# Spyne GTM Scraper: Architecture and Upstream Findings

Status: all five phases are written and tested on local sites and recorded replies. Phases 2
and 5 are not accepted: no real dealer site has been audited and the Docker image has not been
built. See [LIMITATIONS.md](LIMITATIONS.md).
Findings checked on 2026-11-29 on Windows 11, Python 3.13.3.

## 1. Summary

- Both foundations install and run. Crawl4AI 0.9.6 passed `crawl4ai-doctor`. Agent Reach 1.6.0 answers on its public routes.
- Public web, GitHub, YouTube, Reddit search, LinkedIn jobs and Facebook search returned data without a login. X/Twitter and Instagram returned nothing usable.
- Agent Reach can copy a login from the operator's own Chrome the first time a login channel is used. The service must prevent this (section 3.4).
- Crawl4AI's robots.txt handling and block detection are not strict enough to rely on alone. The service adds its own layer.
- No dealer website has been crawled yet, and LLM extraction has not been run (no `ANTHROPIC_API_KEY` set).

## 2. Verification status

| Item | How it was checked |
|---|---|
| Versions | Installed: Crawl4AI 0.9.6, Playwright 1.65.2, patchright 1.64.4, Pydantic 2.14.4. Agent Reach from the GitHub release zip (confirmed from uv metadata), upgraded from 1.6.0 to 1.6.1 on 2026-11-29. |
| Crawl4AI API | Signatures read from the installed package; selected behaviour run against a local test server. |
| Agent Reach | `channels` and `doctor` run; public actions run live, one or two calls each. |
| Docs read | Agent Reach: `llms.txt`, `docs/install.md`, English README, troubleshooting, CloakBrowser note, skill and references, key runtime source. Crawl4AI: README and 0.9.6 changelog, parts of the anti-bot, multi-URL and deep-crawl docs, relevant source. |
| Not checked | Real dealer sites, LLM extraction, proxies, logged-in actions as intentional tests, Docker (daemon not running), load or scale. |

A single successful call shows a route can work. It says nothing about reliability or volume limits.

## 3. Agent Reach

Findings below were gathered on 1.6.0. After the upgrade to 1.6.1, only `web read`, `web search`,
public `linkedin jobs` and `doctor` were re-run (all worked).

- `agent-reach update` failed on Windows ("Access is denied" on its own `Scripts` folder) and left
  the package uninstalled. `uv tool install --force <release zip>` followed by
  `agent-reach update --sync-only` repaired it.
- The sync removed the `opencli` and `cloakbrowser` tools, added private `ffmpeg` and `bili-cli`,
  and rewrote the skill copies for the AI tools on the machine.

### 3.1 Interface

- `agent-reach channels` lists declared channels and actions as JSON. `agent-reach doctor` (offline) gives per-channel status. `agent-reach check <channel>` tests live.
- Calls take the form `agent-reach <channel> <action> [args] [--limit N] [--timeout S] [--backend public-web]`.
- Every call prints one JSON object: `{schema_version, ok, channel, action, backend, items, meta, error}`. Items carry `title, url, author, published_at, text, raw`. A failed call exits 1 and still prints the JSON.
- Error codes: `NEED_SETUP`, `NEED_LOGIN`, `UPSTREAM_BROKEN`, `TIMEOUT`, `RATE_LIMITED`, `PLATFORM_BLOCKED`, `NOT_FOUND`, `BAD_INPUT`, `BUSY`.

### 3.2 Channels relevant to this project

"Doctor" is the local setup state. "Live result" is what happened in this environment.

| Channel | Actions | Doctor | Live result | Planned use |
|---|---|---|---|---|
| web | search, read | unverified (default) | search (Exa) and read (Jina) OK | discovery, news, fallback read |
| github | search, read | unverified (default) | OK, through the local `gh` login | vendor and tech research |
| youtube | search, read, subtitle, transcribe | needs_setup (ffmpeg missing) | search and read OK; subtitle returned 429 | video signals |
| reddit | search, read, subreddit | not_added | public search and read OK; subreddit failed (no public route) | pain-point signals |
| linkedin | jobs, read | not_added | public jobs search and job read OK | hiring signals |
| facebook | search, profile | not_added | public search OK; profile not tested | experimental |
| twitter | search, profile, tweets, thread | not_added | public search: no usable content | experimental, disabled |
| instagram | search, profile, posts | not_added | search failed (HTTP 404, asks for login) | experimental, disabled |

Other channels (Bilibili, Xiaohongshu, Boss, V2EX, Xueqiu, Xiaoyuzhou) are out of scope.

### 3.3 Differences from the task description

| Assumption | What 1.6.0 does |
|---|---|
| Capability map from `agent-reach channels` | `channels` lists what is declared. Health comes from `doctor` and `check`. The map combines all three. |
| LinkedIn company pages | No company or people action. Only job search and job read. |
| Instagram and Facebook post search | Instagram search finds users only. No comment actions for Facebook, Instagram or YouTube. |
| `--since 7d` | No date parameter. Filtering is client-side, and `published_at` is often empty (YouTube search, LinkedIn). Undated items are kept and marked `date_unknown`. |
| Skill reference files | The installed skill folder still holds older reference files (for example `doctor --json`, `mcporter` LinkedIn calls) that upstream no longer ships. `channels` output is the source of truth. |
| `llms.txt` install URL | It pins v1.6.0. `docs/install.md` uses `releases/latest`, which this project follows. |

### 3.4 Limits and risks

1. **Login copying.** If the operator's Chrome is connected to the OpenCLI extension, the first site-backend call copies that site's cookies into Reach's browser, even for a channel `doctor` reports as `not_added`. This happened during research: `instagram search` copied 11 cookies. The copied login is usually a main account.
   - The wrapper adds `--backend public-web` to every call that has a public route.
   - Actions with no public route are refused unless the channel is high-risk-enabled **and** configured as using a burner account.
   - For logged-in use, run Reach under a separate OS user or container whose only connected browser is the burner profile.
2. **Public routes are third-party indexes.** Search goes to Exa's hosted endpoint and page reads to Jina Reader. Queries and URLs leave the machine. Results may be stale or partial and are marked `completeness_verified: false`.
3. **Relevance is loose.** The Reddit query "dealership vehicle photos listing" returned a car-enthusiast photo post. A web search for dealers returned a directory page. Signals need keyword and classifier filtering.
4. **Rate limits are long.** A rate limit pauses the whole channel for one hour, for every caller on the machine. One YouTube subtitle call triggered it. In Phase 4, Exa's free allowance ran out after one successful search; the pause on the `web` channel then also refused public LinkedIn and web searches. Web search and every public search route share that allowance. Exa offers a free account with its own allowance (not set up; it needs the owner's decision).
5. **Browser throughput is small.** Two calls per site, four in total, at least 10 s between searches on a site, and a 120 s queue before `BUSY`.
6. **Windows encoding.** Output contains non-Latin text. The wrapper sets `PYTHONUTF8=1` and decodes UTF-8.

## 4. Crawl4AI 0.9.6

### 4.1 Confirmed on a local test server

`wait_for` CSS conditions; `remove_consent_popups` (removed a OneTrust-style banner); `JsonCssExtractionStrategy`; network request capture; `check_robots_txt` denial; BFS deep crawl with link following and state callbacks; `arun_many` with `SemaphoreDispatcher`; page-context hooks; `session_id`; image listing in `result.media` once the page had loaded.

### 4.2 Present in the API, not yet exercised

`BestFirstCrawlingStrategy`, URL and domain filters, `AsyncUrlSeeder` and `DomainMapper` (sitemap discovery), `VirtualScrollConfig`, `LLMExtractionStrategy`, persistent profiles, proxies, `UndetectedAdapter` and stealth options, `process_iframes`, `flatten_shadow_dom`.

### 4.3 Behaviour the design must work around

| Finding | Design response |
|---|---|
| `check_robots_txt` is off by default. When on, it allows the URL on any non-200 or fetch error (a 500 was confirmed), uses a 2 s timeout, caches 7 days, and fetches with a different User-Agent. | Own robots gate (Protego) before every collector, following RFC 9309: 4xx allows, 5xx or unreachable defers the job. Honour `Crawl-delay`. |
| `scan_full_page` with `scroll_delay=0.4` returned 5 of 20 lazy items; `1.0` returned all 20 (local page, three runs each). | Own script: scroll and press "load more" until the page stops growing, with a step cap. Costs about 2 s per page at a 1 s delay (local test). |
| When Playwright returns no response object, the library reports `status_code=200`. Seen for a page the server answered with 403. | Read the status from the browser's navigation responses; a page with no observed response is an error, never a success. |
| Deep-crawl strategies count only successful pages against `max_pages` and discover no links on pages marked unsuccessful (source reading). | Own best-first frontier over `arun_many`; `max_pages` counts every URL attempted. |
| `SemaphoreDispatcher` calls the rate limiter before taking a slot, so a 429 did not stop queued requests. | A dispatcher subclass takes a slot first. |
| Small, valid pages can come back `success=False` ("minimal_text" block heuristic). | Classify results ourselves using status, block markers and expected selectors. Treat the library flag as one input. |
| `arun_many` defaults to a memory-adaptive dispatcher that retries 429 and 503. | Pass our own dispatcher whose limiter delegates to ours and never retries. `max_retries` stays 0. |
| Default LLM provider is `openai/gpt-6-luna`. | Set the provider explicitly from env. |
| The bundled LiteLLM drops the JSON-mode flag for current Claude models (checked offline). | Do not assume schema-valid output. Validate with Pydantic, retry once, then record the failure. Send no `temperature`; set `max_tokens` explicitly. |
| Defaults include a Linux Chrome User-Agent and `ignore_https_errors=True`. | Set the configured User-Agent; turn certificate errors back on. |

## 5. Architecture

### 5.1 Layout

The task's tree is used with `d:\SPYNE-GTM` as the project root. One change: modules live under `src/spyne_gtm/` so imports are namespaced (`spyne_gtm.core`). `compliance.py` and a `robots.py` gate sit in `core/`.

### 5.2 Flow

```
CLI / pipeline
  -> JobQueue (asyncio; Protocol allows Redis/Celery later)
  -> Router
       1. compliance gate: blocklist, allowlist, tos_risk, --allow-high-risk
       2. cache lookup (URL + params, TTL)
       3. robots gate (direct web fetches)
       4. per-domain token bucket + jitter, circuit breaker
       5. collector chain
  -> RawDocument (with fallback_trail)
  -> extractors -> Company / Contact / Signal
  -> storage (SQLAlchemy) -> JSONL / CSV export
```

### 5.3 Routing and fallback

| Source | Chain |
|---|---|
| Platform URL or query | Agent Reach on a named backend (section 5.4). No automatic switch to another backend. |
| Generic web | Crawl4AI -> Playwright (longer waits, wheel scrolling, "load more", network capture) |
| Search and discovery | Agent Reach `web search`. Sitemap seeding is not built |

| Outcome | Action |
|---|---|
| Empty content, missing selector, unmet wait | next collector; stays `incomplete` if both fail to complete it |
| 429 or 5xx | retry the same collector with backoff, honour `Retry-After`, count toward the circuit breaker; never switch collector |
| No response (timeout, dropped connection) | retry, then the next collector |
| CAPTCHA, anti-bot challenge, 401, 403 | mark `blocked` and stop; no escalation |
| robots disallow, compliance deny | mark `skipped`; never fall back |

Each step logs collector, reason and duration under the job's trace ID.

**Stealth.** Off by default. The scraper identifies itself with the configured User-Agent, does not solve CAPTCHAs and does not rotate identities to get past a block. Stealth settings are a per-domain opt-in for sites you have permission to crawl. Opted-in domains go straight to Playwright with stealth patches, so a refusal is never followed by a disguised retry. The User-Agent stays the configured one.

**Backoff and circuit breaker** (`core/ratelimit.py`, per host, in memory for one process). Each consecutive failure pauses the host for an exponentially longer time. A short `Retry-After` is waited out; one longer than `backoff_max_seconds` opens the circuit for that long. Five consecutive failures, or two consecutive refusals (401, 403, challenge page), open the circuit. After the cooldown one probe request decides whether it closes.

### 5.4 Agent Reach collector

`collectors/agent_reach_client.py` runs the command; `collectors/agent_reach_collector.py` holds
the table of read actions and maps replies to documents.

| Mode | Backend | Actions | Condition |
|---|---|---|---|
| direct | `exa`, `github-api`, `yt-dlp` | web search; GitHub search and read; YouTube search, read, subtitle | source enabled |
| public | `public-web` | Reddit search and read; LinkedIn jobs and read; Facebook search; X search | source enabled; high-risk sources need `--allow-high-risk` |
| site | `opencli` (browser) | listings and profiles, or any public action with `site: true` | `--allow-high-risk`, channel in `burner_channels`, channel added in Agent Reach |

- `asyncio.create_subprocess_exec` with an argument list, never a shell. Batch-file launchers are
  refused. Arguments starting with `-` or holding control characters are rejected.
- Every call carries `--backend`. Only `channels`, `doctor` and the actions above are ever run.
- GitHub uses the anonymous API, not the local `gh` login, so private repositories cannot be
  read. The anonymous limit is 60 requests per hour.
- The child process gets no API keys, GitHub tokens or `GTM_` variables.
- `youtube transcribe` (paid quota) and `web read` (would bypass robots.txt and blocks) are not
  offered.
- Public page reads obey the target's robots.txt unless `respect_robots` is off for that source.
- Capability map from `channels` and `doctor` (both offline). An action that is missing, has lost
  its public route, or reports `NEED_SETUP` is disabled with a reason.
- Rate limits are stored in the database with their retry time. Web search and public routes share
  one pause. Only `TIMEOUT` and `UPSTREAM_BROKEN` retry, with backoff, up to the source's cap.
- Results pointing at blocked, high-risk or private addresses are dropped, as are LinkedIn
  personal profiles. Authors and raw upstream data are not kept.
- Tests use replies recorded from 1.6.1 (names replaced) and check `schema_version`.

Known limits: no successful `public-web` reply has been recorded (the allowance was exhausted), so
that path is tested with synthetic replies; the site mode has never run; a burner profile cannot
be verified by this service; dates are often missing, so `since` keeps undated items.

### 5.5 Dealer site audit

1. Discover pages from the sitemap (not built yet), then a bounded best-first crawl (depth and page caps) for inventory, VDP, about, team and careers pages.
2. Prefer structured sources: JSON-LD, then captured inventory JSON responses, then platform CSS schemas, then LLM extraction.
3. Photo audit on a configurable VDP sample: count gallery images from DOM and network data, filter placeholders and icons, record image dimensions, and detect 360 and video embeds.
4. Tech stack: a YAML fingerprint file matched against HTML, script hosts and image CDNs. Each hit stores its evidence.

CSS schemas for dealer platforms are written only from pages actually fetched. So far there is
one generic schema.org microdata schema, and every technology fingerprint is marked unverified.

### 5.5.1 What Phase 2 implements

| Module | Role |
|---|---|
| `collectors/crawl4ai_collector.py` | batches, sessions, bounded site crawl, URL cache |
| `collectors/gate.py`, `core/robots.py`, `core/netguard.py` | compliance, robots.txt and public-address checks before a fetch; browser requests to private addresses are aborted |
| `core/ratelimit.py` | token bucket and jitter |
| `collectors/classify.py` | outcome per page: ok, incomplete, blocked, rate limited, error |
| `extractors/` | JSON-LD, business contacts, tech stack, photo audit, inventory count, CSS schemas, LLM fallback |

Known limits: requests already in flight (up to `concurrency`) complete after a 429; WebSocket connections are not covered by the private-address guard; redirect hops are checked after the browser has followed them, and their content is discarded if refused; address checks do not defeat DNS rebinding; page-type and inventory rules assume English-language sites; galleries that load only on click are under-counted.

### 5.5.2 What Phase 3 implements

| Module | Role |
|---|---|
| `core/router.py` | chain selection, retries, fallback, trail per URL, platform jobs |
| `core/ratelimit.py` | backoff, `Retry-After`, circuit breaker |
| `collectors/page_base.py` | checks, pacing, cache and result judging shared by both browser collectors |
| `collectors/playwright_collector.py` | fallback browser, opt-in stealth |
| `collectors/frontier.py` | bounded crawl over any fetcher, including the router |

Known limits: breaker state is not saved between processes; pages in one batch are retried after the whole batch returns; the Playwright fallback does not use the persistent profile or sessions; the time in a trail step is the batch's time.

### 5.5.3 What Phase 5 implements

| Module | Role |
|---|---|
| `core/queue.py` | `JobQueue` protocol and the local queue; job ids derived from the work, so a repeated run resumes |
| `pipelines/runtime.py` | builds the components from configuration |
| `pipelines/dealer_site_audit.py` | crawl, extract, optional LLM gap filling, store |
| `pipelines/contact_discovery.py`, `dealer_discovery.py`, `signal_monitor.py` | the other pipelines |
| `pipelines/batch.py` | CSV input to resumable jobs |
| `collectors/search_collector.py`, `extractors/signals.py` | search jobs; keyword signals |
| `cli.py` | the `gtm` command: JSON on stdout, logs on stderr |

The website commands refuse to run while the User-Agent has no contact. Expired records are
purged when a command starts (`retention_days.purge_on_start`).

A fault found in this phase: module loggers bound at import time ignored the logging
configuration, so logs went to standard output without redaction. Fixed and covered by a test.

### 5.6 Data, cache and cost

- The task's schemas, plus on every record: `source_url`, `collector`, `fetched_at`, `confidence`. Unknown values stay null; "not detected" is distinct from "absent".
- SQLite by default, Postgres through the same SQLAlchemy models. Job status is stored, so interrupted runs resume.
- LLM results are cached by hash of content, schema, prompt version and model. A per-run spend cap stops LLM calls.

Illustrative LLM cost per 1,000 pages, assuming 8k input and 1.5k output tokens per page, excluding thinking tokens and retries:

| Model | Price per 1M tokens (in / out) | Estimate |
|---|---|---|
| `claude-opus-5-5` | $4.00 / $20.00 | about $62 |
| `claude-haiku-5-5` (prompts up to 100K) | $0.10 / $0.50 | about $1.55 |

Haiku 5.5 extraction quality on dealer pages is untested.

### 5.7 Compliance

| Source | `tos_risk` | Default |
|---|---|---|
| Dealer websites | low, robots enforced | on |
| Web search, GitHub | low | on |
| YouTube, Reddit | medium (proposed) | on, public routes only |
| LinkedIn, Facebook, Instagram, X | high | off; needs `--allow-high-risk`, public routes included |

Business contact data only. In structured records, generic mailboxes are kept and individual emails and phone numbers are removed before storage. Raw page content is not rewritten and is limited by retention. Named contacts come from public team pages. Retention TTL, domain lists and a do-not-contact hook live in `compliance.py`.

### 5.8 Agent layer (added 2026-11-30)

The GTM agents (ICP scoring, LangGraph drafting with approvals, safety gate, replies, CRM,
autonomy, evals, tracing) sit on top of the stored `Company` and `Signal` records. See
[GTM_AGENTS.md](GTM_AGENTS.md) for the design and [AGENT_SECURITY.md](AGENT_SECURITY.md) for the
controls. New packages: `agents` extra in `pyproject.toml` (LangGraph, LangChain core and
OpenAI adapter, Langfuse, rank-bm25).

## 6. Dependencies

No new paid service. The Claude API is the only usage-billed component and only runs when a key is set.

| Purpose | Packages |
|---|---|
| Core (installed with Crawl4AI) | crawl4ai, playwright, pydantic, LiteLLM fork |
| Added | beautifulsoup4, lxml, httpx, playwright-stealth (already installed with Crawl4AI), typer, structlog, pydantic-settings, sqlalchemy, aiosqlite, protego; hatchling at build time |
| Optional extra | asyncpg (Postgres) |
| Development | pytest, pytest-asyncio, ruff, mypy |

Exa and Jina are free third-party services reached through Agent Reach. Their volume limits are unknown.

## 7. Phases and exit criteria

| Phase | Delivers | Done when |
|---|---|---|
| 1 | scaffold, config, models, storage | schema and storage tests, ruff and mypy pass |
| 2 | Crawl4AI collector, extractors, robots gate, basic rate limiter | fixtures pass (done); three real dealer sites audited and results hand-checked (open) |
| 3 | backoff, circuit breaker, Playwright fallback, router | routing and limiter tests; blocked and fallback cases demonstrated (done, local site only) |
| 4 | Agent Reach collector, channel health | envelope contract tests (done); opt-in live smoke test (done: capability map, GitHub and YouTube search) |
| 5 | pipelines, CLI, tests, Docker, remaining docs, demo | full test run (done), demo runs end to end (done, invented sites), image builds (open: Docker not running) |

## 8. Open inputs

- Three or more sample dealer websites for Phase 2.
- Competitor and photo-vendor names for `icp.yaml` and tech-stack fingerprints.
- Target geographies, and the contact address or URL to put in the User-Agent.
