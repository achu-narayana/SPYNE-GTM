# Limitations

State on 2026-11-30. "Tested" means executed on Windows 11 with Python 3.13.3, against invented
local sites, recorded replies or a few live calls.

## Never run

| Item | Consequence |
|---|---|
| Real dealer websites | Accuracy of every extractor is unknown. This is the largest gap. |
| Docker image build | The Dockerfile may need fixes. |
| LLM extraction against the API | Tested with a stand-in only. Cost and quality are unmeasured. |
| Logged-in (burner) platform routes | Behaviour unknown. |
| Successful public Reddit or LinkedIn reply through this code | Tested with invented replies; the search allowance was exhausted. |
| Proxy, persistent browser profile | Only configuration parsing was tested. |
| Postgres | SQLite only. |
| Linux, macOS, Python 3.11 and 3.12 | Declared supported, not tested. |
| Load and long runs | Memory use and throughput are unmeasured. |

## Accuracy

- Page types, inventory counts and signal phrases assume **English** sites.
- Pages are recognised from their URL and link text. Unusual site structures are missed. There is
  no sitemap discovery.
- Photo counts under-count galleries that load only on click, and can include unrelated pictures.
  The audit samples at most `vdp_sample_size` vehicle pages per site.
- 360 and video detection looks for known players, URLs and labels. "Not detected" is not proof
  of absence.
- Inventory count comes from structured data, captured responses or page text, in that order. The
  page-text method can pick up an unrelated number.
- **Technology fingerprints are unverified** (written from general knowledge). There are no
  dealer-platform CSS schemas, only a generic schema.org one.
- `competitors` and `photo_vendors` in `icp.yaml` are empty, so no competitor mentions are found
  until you fill them.
- Signals are keyword matches. Expect false positives. Only LinkedIn job titles attribute a
  signal to a company name; other platform signals have no company.
- Discovery results include directories and articles. Candidates have confidence 0.2 until audited.
- `confidence` values are fixed heuristics, not measured probabilities.

## Platforms

- Agent Reach is a third-party tool that changes quickly. A new version can disable actions.
- Exa's free search allowance ran out after one search in testing (earlier calls may have
  counted). The pause affects web search and all public search routes for an hour.
- LinkedIn company pages are unavailable. LinkedIn and Reddit page reads may be refused by
  robots.txt.
- Dates are often missing, so `--since` keeps undated items (`published_at` null).
- Agent Reach can copy a login from the operator's own Chrome on site-backend calls. This service
  only uses those after explicit configuration, but cannot verify that a profile holds a burner
  account.
- Terms of service of LinkedIn, Facebook, Instagram and X restrict automated access, including
  through public routes. That is why they need `--allow-high-risk`.

## Reliability and security

- Circuit breaker state is per process. Only platform rate-limit pauses are saved.
- One `gtm` process per database: starting a batch resets jobs another process is running.
- A resumed batch skips finished jobs; scheduled monitoring needs `--fresh`.
- Pages in one batch are retried after the whole batch returns. Requests already in flight finish
  after a rate limit.
- The private-address guard does not cover WebSocket connections and does not defeat DNS
  rebinding. Do not run the crawler on a network with sensitive internal services.
- Redirect targets are checked after the browser has followed them; refused content is discarded.
- The Playwright fallback uses no persistent profile or session.
- Stored raw page text can contain personal data until retention removes it.
- Do-not-contact rules apply to contacts. They do not remove names from raw page text.

## Agent layer (GTM demo)

| Item | State |
|---|---|
| Free model providers (Groq, OpenRouter, Gemini) | Run live on 2026-11-30: evals passed with Groq gpt-oss-20b, and the demo drafted with gpt-oss-120b, Qwen and Gemini Flash-Lite. gpt-oss needs `reasoning_effort: low`. OpenRouter free models were often busy (HTTP 429). Gemini's plan can't be read from its replies, so keep billing off on the Google project. |
| Langfuse, Pinecone, Exa | Langfuse and Exa run live (traces and a search). Pinecone has no key, so local BM25 search is used; Pinecone is tested only against a fake server. |
| Comp AI CRM | Run live in a GitHub codespace: lead sync, a full demo run, read-back of fields and deals. The codespace stops after 30 idle minutes and is deleted after 3 days stopped. |
| vLLM, Unsloth | Not run (no GPU). A config entry and a Colab notebook are provided. |
| Real email | Only test-inbox delivery (`smtp_test`) through the operator's own Gmail, to allow-listed addresses. Tested with fake SMTP and IMAP servers; a live Gmail run needs the user's app password. No sending to dealers, and no SPF, DKIM or DMARC. |
| Evals | Self-written labels: regression checks, not accuracy. The offline model's perfect reply score is circular, because its keywords and the labels were written together. |
| ICP weights | Assumptions, not fitted to sales data. |
| Writer quality | Only the template and the stand-in model were run, so a real model's drafts are unmeasured. The fact check limits what any writer can claim. |
| Autonomy | Thresholds are demo defaults. Synthetic history counts toward them (`count_synthetic=True`), which a real system must turn off. |
| Concurrency | One process per database; LangGraph checkpoints are in a second SQLite file beside it. |
| Website watch | Run only against the local demo server. Real sites need a contact in `user_agent`. Posts are found from feeds or news pages linked on the home page, so sites without them are missed. Signal detection is English keyword matching. |
| Knowledge graph | One static HTML page per build. It needs internet access for the vis-network script, and it is rebuilt by command, not live. |
| Not built | Web approval page, follow-up sequences, spike alerts. Hidden-HTML separation exists only in the watch parser, not the site audit. |
| Real dealer audits (Austin, TX) | 17 found by search, 16 audited, 1 blocked (bot protection), 1 refused us (403). Only Long Motors was checked by hand against the live site. Doubtful: Andre's Motors and Texas Auto Center (1 photo per car, likely galleries that load on click), and Cars4U (3 in stock). Their tiers are not reliable. |
| Competitor fingerprints | Written from general knowledge. Only Glo3D has been seen on a real site (Texas Auto Center). |
| Dealer groups | Heuristic (shared phone or outside email domain). Shared call centres can link unrelated dealers, and groups without a shared contact are missed. |
| Subject test | Positive-reply rates on synthetic replies mean nothing; a winner needs real sends. |
| Follow-ups and booking | Template text only; the booking link is a placeholder address. |
| Daily schedule | The scheduler script is provided, not registered. |
