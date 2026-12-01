# GTM agent layer (demo)

State on 2026-12-01. This is a **demo built for an interview**. It runs on 121 real dealers
(public business data) and 25 invented `.test` dealers. **It never emails a dealer**: emails
are written as `.eml` files or, for testing, sent only to the allow-listed inboxes in
`GTM_TEST_INBOX`.

The emails are a **labelled Spyne-branded preview** (`sender.brand_preview` in
`config/gtm.yaml`). Spyne did not write or send them; every message carries the footer
"DEMO: written by an interview prototype, not sent by Spyne". Product statements come only
from Spyne's own website (claims C1 to C8), and the fact check refuses numbers or claims
without a source. Set `brand_preview: false` and a fictional sender to remove the branding.

Personalised emails for every dealer are prepared with `python scripts/prepare_emails.py`
(saved to `data_public/emails.jsonl` and shown on the Emails page and each lead).

## What it does

```
leads (data_synthetic/leads.jsonl, or the scraper's records)
  -> evidence      facts with source links            (code)
  -> ICP score     rules in config/scoring.yaml       (code, no model)
  -> CRM sync      Comp AI CRM or a local table       (code)
  -> LangGraph, one thread per lead:
       research -> writer -> fact check -> critic -> save
                     ^  (one rewrite)  |       |
                     +-----------------+-------+
       -> auto-send check (earned autonomy) or pause for a person (interrupt)
       -> safety gate -> .eml outbox -> CRM note
  -> replies: rules (unsubscribe, bounce, auto-reply) then a model label
       -> suppression, lead stage, CRM deal, reply draft (always needs a person)
  -> report and evals
```

### Agents

| Agent | Model? | File |
|---|---|---|
| Supervisor (graph edges) | no | [agents/graph.py](../src/spyne_gtm/agents/graph.py) |
| Research / evidence | no | [sales/evidence.py](../src/spyne_gtm/sales/evidence.py) |
| ICP scorer | no | [sales/scoring.py](../src/spyne_gtm/sales/scoring.py) |
| Writer | yes, template fallback | [agents/writer.py](../src/spyne_gtm/agents/writer.py) |
| Fact check | no | [outreach/grounding.py](../src/spyne_gtm/outreach/grounding.py) |
| Critic | yes | [agents/critic.py](../src/spyne_gtm/agents/critic.py) |
| Safety gate | no | [outreach/safety.py](../src/spyne_gtm/outreach/safety.py) |
| Reply handler | rules, then model | [agents/replies.py](../src/spyne_gtm/agents/replies.py) |
| Autonomy | no | [outreach/autonomy.py](../src/spyne_gtm/outreach/autonomy.py) |
| CRM sync | no | [crm/](../src/spyne_gtm/crm/) |

**No agent has tools.** Models return JSON that must pass a Pydantic schema, and ordinary code
performs every action. Text from websites and replies is cleaned, fenced as data and checked
for instruction-like phrases. A flagged reply goes to a person; flagged lead text can't change
a score. See [AGENT_SECURITY.md](AGENT_SECURITY.md).

### Safety gate (every check must pass; it fails closed)
Kill switch, then:
- Recipient domain is a reserved test domain (a constant in code)
- Recipient is the company's general mailbox
- Not suppressed, not on the do-not-contact list
- An approval exists for this exact draft hash (or auto-send was earned)
- Not already sent
- Fact check passed
- CAN-SPAM footer and `List-Unsubscribe` present
- Daily and per-company limits respected

The kill switch is checked once more before the `.eml` is written. Every decision is logged
with a hash of the draft, never its text.

### Earned autonomy
Level 0 (default): a person approves every draft. Level 1 needs `gtm autonomy unlock`, which is
refused unless all of these hold:
- at least 30 human decisions
- at least 90% of drafts approved without edits
- no factual rejections
- bounce rate at most 2%
- unsubscribe rate at most 5%
- the last eval run passed

At level 1, only tier-A drafts that passed the fact check and critic go out automatically, and
20% are still sent to a person. A breach drops back to level 0 at once. Reply drafts are never
automatic.

## Test email delivery (real sending, to your own inbox only)

`GTM_DELIVERY_MODE=smtp_test` sends each approved email through SMTP (Gmail with an app
password) **only to the addresses in `GTM_TEST_INBOX`**.
- **Which emails can go out:** the safety gate runs first, unchanged, so only test-domain
  leads pass. Real dealers are still refused.
- **What changes on delivery:** the To line becomes your test inbox, the subject starts
  `[TEST to sales@<dealer>]`, and the original recipient is kept in `X-GTM-Intended-Recipient`.
  The `.eml` file in the outbox keeps the dealer's address.
- **Delivery is recorded** (table `deliveries`). An SMTP failure shows on the approval, and the
  server's error text is not stored.
- **Replies:** `gtm inbox fetch` reads the mailbox read-only over IMAP. It copies only replies
  to our emails, matched by `In-Reply-To` or the `[TEST to ...]` subject tag, then processes
  them as usual. Nothing in the mailbox is marked, moved or deleted.

Settings in `.env`: `GTM_DELIVERY_MODE`, `GTM_SMTP_USER`, `GTM_SMTP_PASSWORD` (an app password,
not your Google password), `GTM_TEST_INBOX`, and optionally `GTM_SMTP_HOST`, `GTM_SMTP_PORT`
and `GTM_IMAP_HOST`.

## Daily autopilot and sales features

| Feature | What it does | Command |
|---|---|---|
| **Daily autopilot** | Finds dealers, audits new ones, rescores, groups, watches sites, syncs the CRM, drafts first emails and due follow-ups, then writes `data/digests/<date>.md` (and posts it to the webhook if set). Steps can be skipped. | `gtm daily run [--skip-discover --skip-audit --skip-watch --skip-campaign]` |
| Schedule it | Registers a Windows scheduled task (you run it, once) | `powershell -File scripts\schedule_daily.ps1 -Time 08:00` |
| **Competitors** | Fingerprints for imagery vendors (Impel/SpinCar, Glo3D, EVOX, Dealer Image Pro, HomeNet, Carcutter, Flick Fusion, LESA; unchecked). With a vendor, the email says "works alongside <vendor>" (claim C5); without, it is a first-time pitch. A dealer already using **Spyne** is an existing customer and is disqualified from cold outreach. | automatic |
| **Role tailoring** | Public staff titles choose the team the email addresses: inventory first, then marketing, then leadership. No personal names; still the general mailbox. | automatic |
| **Follow-ups** | Step 2 after 3 days, step 3 after 7 (from `followups.days`). Only while the lead has had no reply. Always need approval, and are threaded under the first email. | `gtm followups run` |
| **Meetings** | "Interested" reply drafts include the configured booking link (a link added by code; the fact check allows only that one). Booking moves the lead to *meeting*, the CRM deal to *demo booked*, and adds a task. | `gtm meetings book DOMAIN --when 2026-12-03T15:00` |
| **Dealer groups** | Showrooms sharing a phone number, or an email domain that isn't their own site, form a group. A group is pitched once, through its highest-scoring showroom. Groups are shown in the graph. | `gtm groups list` |
| **Subject A/B test** | Each company always gets the same subject variant. Positive replies are counted per variant. A winner is kept only after 30 sends per variant and a 5-point lead. | `gtm experiments status \| promote` |
| **Training data** | Eval replies plus model- or person-labelled replies (redacted; flagged ones left out). Upload the file in the Unsloth notebook. | `gtm training export` |

## Website watch and knowledge graph

**Watch** ([monitor/watch.py](../src/spyne_gtm/monitor/watch.py)) checks each active lead's
site for new posts. It looks for an RSS/Atom feed or a news, blog or events page.
- **First check:** existing posts are recorded silently.
- **Each new post** after that is checked for buying signals with the scraper's keyword
  rules:
  - A match is saved as a signal, and the lead is rescored.
  - An alert is raised, and a second alert if the ICP tier changes.
- **Where alerts go:** the graph, the CRM as a note (plus a follow-up task for hiring,
  expansion or funding posts), and an optional webhook (`GTM_ALERT_WEBHOOK_URL`: Slack,
  Teams or Discord incoming webhook).
- **Post text is untrusted:** hidden HTML is dropped, text is cleaned, and instruction-like
  posts are flagged. A post can only change a score through the same keyword rules used
  everywhere else.

**Fetching rules** ([monitor/fetch.py](../src/spyne_gtm/monitor/fetch.py)):
- compliance guard (blocklist, allowlist)
- `robots.txt`
- a pause between requests to the same site
- a 1 MB cap and at most 3 redirects
- public addresses only

Real websites are refused until `user_agent` carries a contact. The invented `.test` dealers
are served by [scripts/demo_news_server.py](../scripts/demo_news_server.py) and reached
through `GTM_DEMO_WEB`. One of them disallows `/news` in `robots.txt`, and the watcher skips
that page.

**Knowledge graph** ([monitor/graph.py](../src/spyne_gtm/monitor/graph.py)) writes one HTML
page (vis-network 9.1.9 from unpkg).
- **Nodes:** companies (colour = tier, size = score, red ring = new post), states, website
  platforms, imagery vendors, signal types and posts.
- **Controls:** filter by tier, stage and node type, plus a search box.
- **Clicking a company** shows its score reasons, evidence, posts and alerts. The alert list
  focuses the company it belongs to.

```
gtm watch run [--domain D] [--local-crm]      one round (first round = baseline)
gtm watch loop --interval 3600 --graph data/graph/leads.html
gtm watch alerts [--unread] [--mark-read]
gtm graph build [--out data/graph/leads.html] [--open]
.venv\Scripts\python scripts\demo_watch.py --open     # full demo, about 50 s
```

Tested:
- the watcher, against the local demo server
- the graph, opened in headless Chromium with no script errors; clicking a company showed
  its details

Not tested:
- real dealer sites (the contact placeholder blocks them)
- a real webhook

## Models (free tiers)

Routes are in [config/llm.yaml](../config/llm.yaml), tried in order with quota tracking, a cache
and one repair attempt for bad JSON:

| Task | 1st | 2nd | 3rd | 4th |
|---|---|---|---|---|
| write | Groq gpt-oss-120b | Groq qwen3.8-27b | Gemini Flash-Lite | OpenRouter Gemma 4 31B (free) |
| critique, classify | Groq gpt-oss-20b | Gemini Flash-Lite | OpenRouter Gemma 4 26B (free) | |

- Calls go through LangChain's `ChatOpenAI` (all providers speak the OpenAI format), and LangSmith
  is forced off.
- Every attempt, failed ones included, counts against the per-minute and per-day limits, kept
  in the database.
- A run stops at `budget.max_llm_calls_per_run` (120).
- Without keys, or when every provider is exhausted, the template writer is used and a person
  must approve.
- `--model fake` runs an offline stand-in through the same router, for demos and tests.

**vLLM:** a `vllm` provider entry exists (`GTM_VLLM_BASE_URL`), disabled. It has not been run,
because there's no GPU here.
**Unsloth:** [notebooks/reply_classifier_unsloth.ipynb](../notebooks/reply_classifier_unsloth.ipynb)
fine-tunes a small open model for reply labels on synthetic data in free Colab. Written, not run.

## Other services

| Service | Use | Without a key | Tested live? |
|---|---|---|---|
| Comp AI CRM (Codespaces) | Companies, ICP fields, deals, notes, tasks | Local CRM table | **Yes**: sync, demo run, read-back |
| Langfuse Cloud | Traces of model calls and graph steps; eval scores | No tracing | No (no key) |
| Pinecone | Picks the 3 most relevant product claims per lead (integrated embeddings) | Local BM25 | No (fake server only) |
| Exa | `gtm exa search` for discovery; results are only printed | Command refuses | No (fake server only) |
| Groq, OpenRouter, Gemini | Writer, critic, reply labels | Template / rules | No (no keys yet) |

CRM setup and restart steps: [deploy/codespaces/README.md](../deploy/codespaces/README.md).

## Commands

```
gtm leads load | score | list | show <domain>
gtm crm check | sync                       [--local-crm]
gtm campaign run [--tiers A,B] [--limit N] [--model auto|fake|none] [--local-crm]
gtm approvals list | show ID | approve ID | reject ID [--factual] | edit ID --file draft.json
gtm inbox simulate [folder] | ingest [folder]
gtm suppress add VALUE | list
gtm kill on | off                          (a data/KILL file also stops sending)
gtm autonomy status | unlock | lock
gtm eval run [--model ...]
gtm llm check | usage
gtm exa search "query"
gtm report
gtm autopilot run [--inbox folder]         (load, score, sync, draft, send what is allowed,
                                            process replies, report)
```

`GTM_DATABASE_URL`, `GTM_OUTBOX_DIR` and `GTM_KILL_FILE` redirect a run to another folder.

## Demo

```
.venv\Scripts\python scripts\demo_gtm.py                # offline, local CRM (about 10 s)
.venv\Scripts\python scripts\demo_gtm.py --live-crm     # also writes to the Comp AI CRM
.venv\Scripts\python scripts\demo_gtm.py --model auto   # free providers from .env
```

It runs in a fresh folder. In order, it:
1. loads and scores the leads
2. runs the evals
3. drafts 8 emails
4. approves 7 and rejects 1 (a simulated reviewer)
5. writes the `.eml` files
6. invents replies and processes them
7. approves the 2 reply drafts
8. tries to unlock auto-send, which is refused with reasons
9. turns on the kill switch, and the campaign stops
10. prints the report

## Keys (all free; put them in `.env`, never in chat; add no card)
`GROQ_API_KEY`, `OPENROUTER_API_KEY`, `GEMINI_API_KEY`, `LANGFUSE_PUBLIC_KEY` and
`LANGFUSE_SECRET_KEY` (plus `LANGFUSE_HOST` if not EU cloud), `PINECONE_API_KEY`, `EXA_API_KEY`.
`CRM_BASE_URL` and `CRM_API_KEY` are already set.

## Open-source projects used
- [trycompai/crm](https://github.com/trycompai/crm) (MIT): the CRM. Its own research agent is
  not used.
- [mukul975/Anthropic-Cybersecurity-Skills](https://github.com/mukul975/Anthropic-Cybersecurity-Skills)
  (Apache-2.0): 4 defensive guides behind the security checklist.
- [walkinglabs/awesome-harness-engineering](https://github.com/walkinglabs/awesome-harness-engineering)
  (CC0): design rules.
- [vercel-labs/agent-browser](https://github.com/vercel-labs/agent-browser) and
  [thedotmack/claude-mem](https://github.com/thedotmack/claude-mem): reviewed, **not installed**.
  agent-browser is optional for checking CRM screens. claude-mem changes the coding assistant's
  setup and needs your go-ahead.

## Not built
- Web approval page (approvals are on the command line).
- Sending to real dealers. Only test-inbox delivery exists. Deliverability (SPF, DKIM, DMARC) for
  a real sending domain is not set up.
