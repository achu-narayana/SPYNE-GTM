# Scraping layer (manual)

Back to the [project README](../README.md).

## Spyne GTM Scraper

Collects public business information about car dealerships, dealer groups and marketplaces:
websites, inventory and photo quality, technology used, and buying signals.

**Status:** all five build phases are written and tested on invented local sites and recorded
replies. **It has not been run against real dealer websites**, and the Docker image has not been
built. Read [docs/LIMITATIONS.md](LIMITATIONS.md) before relying on results.

**New: agent layer (demo).** ICP scoring, multi-agent email drafting with LangGraph, a safety
gate, approvals, earned auto-send, reply handling, CRM sync, evals and tracing now sit on top of
the scraper. It runs on invented dealers and writes `.eml` files only; it cannot send real
email. See **[docs/GTM_AGENTS.md](GTM_AGENTS.md)**. Quick start:
`.venv\Scripts\python scripts\demo_gtm.py`.

**Platform UI.** The frontend lives in [frontend/](../frontend/README.md) (React, separate from the
Python backend). Start the API with `.venv\Scripts\gtm serve`, then run `npm run dev` in
`frontend/`.

## Contents

- [Setup](#setup)
- [Commands](#commands)
- [What a site audit returns](#what-a-site-audit-returns)
- [Platform collection](#platform-collection)
- [Fallback, retries and blocking](#fallback-retries-and-blocking)
- [Configuration reference](#configuration-reference)
- [Adding a collector](#adding-a-collector)
- [Adding a CSS extraction schema](#adding-a-css-extraction-schema)
- [Privacy and outreach law](#privacy-and-outreach-law)
- [Development](#development)

## Setup

Needs Python 3.11 or newer and [uv](https://docs.astral.sh/uv/). Developed on Windows 11 with
Python 3.13.

```powershell
uv venv .venv --python 3.13
uv pip install --python .venv -e ".[dev]"
.venv\Scripts\crawl4ai-setup          # installs the browsers
```

On macOS and Linux the programs are in `.venv/bin/`. Then:

1. **Set a contact.** Replace `CONTACT-NOT-SET` in `user_agent`
   ([config/settings.yaml](../config/settings.yaml)) with a URL or business mailbox. The website
   commands refuse to run without it.
2. **Secrets (optional).** Copy `.env.example` to `.env`. `ANTHROPIC_API_KEY` enables LLM
   extraction, which is billed by usage and capped by `llm.max_spend_usd_per_run`.
3. **Agent Reach (optional, for search and platforms).** Install from GitHub only, following its
   [install guide](https://github.com/Panniantong/Agent-Reach/blob/main/docs/install.md):

   ```powershell
   uv tool install https://github.com/Panniantong/Agent-Reach/releases/latest/download/agent-reach.zip
   agent-reach setup
   ```

   The PyPI package named `agent-reach` is a different project. Do not install it. This project
   was tested with 1.6.1. `gtm channels` shows what works.

### Docker

```bash
docker build -f docker/Dockerfile -t spyne-gtm .
docker run --rm -v "$PWD/data:/app/data" -v "$PWD/out:/app/out" --env-file .env spyne-gtm channels
```

Add `--build-arg WITH_AGENT_REACH=true` for search and platform collection. Mounted folders
must be writable by user 10001.

## Commands

Activate the environment, or call `.venv\Scripts\gtm`. Run from the project root, or pass
`--config-dir`. Results are JSON on standard output and logs go to standard error. Exit codes:
0 success, 1 the work did not succeed, 2 wrong usage or configuration.

```bash
gtm discover --query "used car dealer Austin" --limit 20
gtm discover                                   # queries built from config/icp.yaml
gtm audit-site https://dealer.example
gtm contacts https://dealer.example
gtm signals --source reddit --query "car listing photos" --since 7d
gtm jobs --source linkedin --keywords "automotive photographer" --location Texas --allow-high-risk
gtm run --pipeline dealer_site_audit --input dealers.csv --concurrency 10
gtm channels
gtm export --format csv --out ./out
gtm purge
```

`--allow-high-risk` is required for LinkedIn, Facebook, Instagram and X, whose terms restrict
automated access. Using it is your decision and your responsibility.

### Batches

`gtm run` reads a CSV file with a header row:

| Pipeline | Columns |
|---|---|
| `dealer_site_audit`, `contact_discovery` | `url`, `website` or `domain` |
| `dealer_discovery` | `query` |
| `signal_monitor` | `query`; optional `source` (default `search`), `since`, `location` |

Running the same file again continues an interrupted run: jobs that succeeded, were blocked or
were skipped are not repeated, and failed ones are retried. Use `--fresh` to repeat everything,
for example in a scheduled signal monitor. Run one `gtm` process per database.

Each job crawls up to `crawl.concurrency` pages at once, so `--concurrency 10` can mean 50
browser pages. Requests to any one host stay rate limited.

### Demo

```bash
python scripts/demo_audit.py                     # three invented sites on this machine
python scripts/demo_audit.py URL URL URL         # real sites; needs the contact set
```

## What a site audit returns

A company record with name, address, business phone, generic mailboxes, social pages,
inventory count and page URLs, careers and team pages, technology hits with their evidence, and
a photo audit: average photos per vehicle page, 360 view and video detection, and median image
size over a sample. Named people come from public team pages, with their titles only. Hiring
signals come from careers pages.

Values that could not be determined are null. `false` for 360 or video means "not detected in
the sampled pages". `confidence` is a rough completeness score, not a probability.

## Platform collection

Platform jobs go through Agent Reach, read-only. By default no browser and no login are used.

| Source | Available by default | Notes |
|---|---|---|
| Web search | search | Exa's free allowance is small |
| GitHub | search, read | anonymous API, 60 requests an hour |
| YouTube | search, read, subtitle | |
| Reddit | search, read | public index; `subreddit` needs a login |
| LinkedIn | jobs, read (with `--allow-high-risk`) | no company or people pages |
| Facebook | search (with `--allow-high-risk`) | experimental |
| X, Instagram | disabled | no usable public route in testing |

- Web search and the public Reddit, LinkedIn, Facebook and X routes share Exa's allowance. A
  rate limit pauses them for an hour, for every tool on the machine that uses Agent Reach.
- Reading a Reddit or LinkedIn page follows that site's robots.txt, which may refuse it.

To use a logged-in route, first run Agent Reach under a separate OS user or container whose
only browser holds a **burner** account: it can otherwise copy the login from your own Chrome.
Then add and log in to the channel with Agent Reach itself, list it in
`agent_reach.burner_channels`, and pass `--allow-high-risk`. This project never logs in or
handles passwords. The logged-in route is untested.

## Fallback, retries and blocking

Web pages are fetched with Crawl4AI. Incomplete pages get a second pass in Playwright. Rate
limits and server errors are retried with backoff, honouring `Retry-After`. Refusals (401, 403,
challenge pages) are reported as `blocked` and not worked around. Repeated failures open a
circuit breaker for that host. Every step is logged with its reason.

`stealth.domains` is empty. List a domain there only if you have permission to crawl it that
way.

## Configuration reference

All files are in [config/](../config/). Unknown keys are rejected.

### settings.yaml

| Key | Meaning |
|---|---|
| `user_agent` | how the crawler identifies itself; must contain a contact |
| `database_url` | SQLite by default; `postgresql+asyncpg://...` with the `postgres` extra |
| `logging.level`, `logging.json` | log detail and format |
| `llm.*` | enable, model (`provider/model`), token and spend limits, prices per model |
| `proxy.enabled` | use `GTM_PROXY_URL`; off by default |
| `cache.url_ttl_seconds`, `cache.llm_ttl_seconds` | how long results are reused |
| `retention_days.*` | how long each record kind is kept |
| `retention_days.purge_on_start` | delete expired records when a command starts |
| `crawl.concurrency`, `max_depth`, `max_pages_per_domain`, `vdp_sample_size` | size of a crawl |
| `crawl.page_timeout_ms`, `scroll_delay_seconds`, `scroll_max_steps`, `settle_seconds` | patience per page |
| `crawl.profile_dir` | persistent browser profile for the first-pass browser |
| `playwright.*` | enable the fallback and set its waits |
| `stealth.domains` | domains crawled with stealth patches |
| `agent_reach.timeout_seconds`, `burner_channels` | platform calls |
| `compliance.domain_blocklist`, `domain_allowlist` | where requests may go |
| `compliance.do_not_contact_file` | suppression list: one email, domain or `name:Full Name` per line |
| `compliance.generic_mailboxes` | mailbox names that count as business addresses |

### Other files

| File | Content |
|---|---|
| `sources.yaml` | per source: `enabled`, `tos_risk`, `respect_robots`, `experimental` |
| `rate_limits.yaml` | requests per minute, burst, jitter, retries, backoff, circuit breaker; overrides per source and domain |
| `icp.yaml` | entity search terms, regions, signal phrases, competitors, photo vendors |
| `fingerprints.yaml` | technology detection patterns |

Environment variables (or `.env`): `ANTHROPIC_API_KEY`, `GTM_CONFIG_DIR`, `GTM_USER_AGENT`,
`GTM_DATABASE_URL`, `GTM_LLM_PROVIDER`, `GTM_LOG_LEVEL`, `GTM_PROXY_URL`.

## Adding a collector

**A browser collector** subclasses `PageCollector`
([page_base.py](../src/spyne_gtm/collectors/page_base.py)) and implements `_load_many`. For each
URL it must call `_wait_turn` before the request (this applies the rate limiter and circuit
breaker), block requests to private addresses with `block_private_requests`, and pass the
response to `_judge`. Checks, cache and logging come from the base class.

**A platform or API collector** subclasses `BaseCollector`
([base.py](../src/spyne_gtm/core/base.py)):

```python
class ExampleCollector(BaseCollector):
    name = "example"

    def supports(self, job: ScrapeJob) -> bool:
        return job.source_type is SourceType.GITHUB

    async def collect(self, job: ScrapeJob) -> CollectionResult:
        # Report expected failures as outcomes instead of raising.
        return CollectionResult(outcome=CollectOutcome.OK)
```

Register it in the list of platform collectors in
[runtime.py](../src/spyne_gtm/pipelines/runtime.py). The router takes the first healthy collector
that supports the job, after applying compliance and rate limits. A new source also needs a
`SourceType`, a rule in `sources.yaml` and, for a platform, its domains in `PLATFORM_DOMAINS`
([compliance.py](../src/spyne_gtm/core/compliance.py)). Keep collectors read-only, and test them
with recorded replies.

## Adding a CSS extraction schema

Create `src/spyne_gtm/extractors/css_schemas/<platform>.json`:

```json
{
  "name": "platform_inventory",
  "page_types": ["inventory"],
  "detect": ["text that appears only in this platform's page source"],
  "verified_on": "https://the-real-page-you-checked.example/inventory",
  "schema": {
    "name": "vehicles",
    "baseSelector": ".vehicle-card",
    "fields": [{ "name": "url", "selector": "a", "type": "attribute", "attribute": "href" }]
  }
}
```

`schema` uses Crawl4AI's `JsonCssExtractionStrategy` format. Write selectors from a page you
fetched, set `verified_on`, and save a trimmed copy as a test fixture. Schemas are tried in
file-name order; the first that matches and returns items wins. The audit uses the `url` field
to find vehicle pages when the crawl found none.

[fingerprints.yaml](../config/fingerprints.yaml) ships unverified. Confirm each pattern on a real
page, then set `verified: true`.

## Privacy and outreach law

This is a summary for planning, not legal advice. Have counsel review it before any outreach.

**What the tool limits.** In structured records it keeps business data only: generic mailboxes
such as `sales@`, business phone numbers, and names with titles from public team pages. It does
not store personal emails or phones there. Raw page text is stored as fetched, so it can contain
personal data, and is deleted after `retention_days.raw_documents`.

- **GDPR (EU and UK).** A named person's name and title are personal data even when public. You
  need a lawful basis (usually documented legitimate interests), must tell people you hold data
  obtained from elsewhere (Article 14), and must honour access, erasure and objection requests.
  Objection to direct marketing is absolute. UK PECR and national e-privacy rules add consent
  requirements for some electronic marketing.
- **India DPDP Act 2023.** It excludes personal data that the person themselves made publicly
  available, or that is published under a legal duty. A company listing its staff is not clearly
  within that exclusion, so do not assume it applies. Otherwise processing generally needs
  consent or a listed legitimate use, and the 2025 Rules phase in obligations. Confirm the dates
  that apply to you.
- **CAN-SPAM (US).** It governs sending, including business-to-business mail: accurate headers
  and subject lines, identification as an advertisement, a postal address, a working opt-out
  honoured within 10 business days. It restricts address harvesting from sites that prohibit it.
  CASL (Canada) and some US state privacy laws are stricter.

For the outreach stage: load opt-outs into the do-not-contact list (or replace the
`DoNotContact` hook with your CRM), record where each contact came from (`provenance`), and
delete data you no longer need.

## Deploying (free: Render + Vercel)

The website goes on Vercel and the API on Render. Vercel forwards `/api/*` to Render
([frontend/vercel.json](../frontend/vercel.json)), so the browser sees one site and the sign-in
cookie works.

1. **Render:** New, then Blueprint, then pick this repository. It reads
   [render.yaml](../render.yaml). Enter `GTM_APP_PASSWORD` (required), `GROQ_API_KEY` and
   `GEMINI_API_KEY` when asked. Check the service address is
   `https://spyne-gtm-api.onrender.com`; if Render chose another, put it in
   `frontend/vercel.json`.
2. **Vercel:** Add New, then Project, then import this repository and set the Root Directory
   to `frontend`. Deploy.

The hosted copy loads real dealers from `data_public/dealers.jsonl` (public business data
from their own websites, company mailboxes only; refresh it with
`python scripts/export_public_leads.py` after new audits) and the invented `.test` dealers.
The safety gate never sends to real dealers; their emails stay as previews.

Limits of the free plans: the API sleeps after 15 minutes idle (the first visit takes about
a minute), its data resets to the demo dealers on each restart or deploy, and live website
audits are off (no browser in 512 MB). No email is sent from the hosted copy.

## Development

```powershell
.venv\Scripts\pytest                      # everything except live tests
.venv\Scripts\pytest -m "not browser"     # fast: no Chromium (about a minute)
.venv\Scripts\ruff check .
.venv\Scripts\mypy
```

Tests use no external network. Browser tests drive a local Chromium against local servers and
take several minutes. Live smoke tests are opt-in: set `GTM_LIVE_TESTS=1` and run
`pytest -m live`.

[docs/ARCHITECTURE.md](ARCHITECTURE.md) explains the design and the upstream behaviour it
works around.
