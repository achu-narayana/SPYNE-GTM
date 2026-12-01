<p align="center">
  <img src="docs/assets/banner.svg" alt="Spyne GTM: the agentic go-to-market engine for car dealerships" width="100%">
</p>

<p align="center">
  <a href="https://spyne-gtm.vercel.app"><img alt="Live demo" src="https://img.shields.io/badge/live%20demo-spyne--gtm.vercel.app-275FCE?style=for-the-badge&logo=vercel&logoColor=white"></a>
  <img alt="Tests" src="https://img.shields.io/badge/tests-608%20passing-1F9D61?style=for-the-badge">
  <img alt="Cost" src="https://img.shields.io/badge/running%20cost-%240-061A28?style=for-the-badge">
</p>

<p align="center">
  <img alt="Python" src="https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white">
  <img alt="LangGraph" src="https://img.shields.io/badge/LangGraph-1.2-1C3C3C?logo=langchain&logoColor=white">
  <img alt="LangChain" src="https://img.shields.io/badge/LangChain-1.8-1C3C3C?logo=langchain&logoColor=white">
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-0.165-009688?logo=fastapi&logoColor=white">
  <img alt="React" src="https://img.shields.io/badge/React-19-61DAFB?logo=react&logoColor=black">
  <img alt="Vite" src="https://img.shields.io/badge/Vite-8-646CFF?logo=vite&logoColor=white">
  <img alt="Playwright" src="https://img.shields.io/badge/Playwright-Crawl4AI-2EAD33?logo=playwright&logoColor=white">
  <img alt="Groq" src="https://img.shields.io/badge/Groq-gpt--oss%20·%20Qwen-F55036">
  <img alt="Gemini" src="https://img.shields.io/badge/Gemini-Flash%20Lite-8E75B2?logo=googlegemini&logoColor=white">
  <img alt="Langfuse" src="https://img.shields.io/badge/Langfuse-tracing-0A0A0A">
</p>

<p align="center">
  <b>Find dealers → audit their vehicle photos → score the fit → write a personal email → fact-check it → a human approves.</b><br>
  Built on free tiers and open models. Every claim in every email links back to its source.
</p>

## 🎬 Watch the demo

<p align="center">
  <a href="https://github.com/achu-narayana/SPYNE-GTM/releases/download/demo-video/spyne-gtm-demo.mp4"><img src="docs/assets/demo-preview.gif" alt="12-second preview: the title, an AI writing a cited email, and the fact check striking out an invented number" width="80%"></a>
</p>

<p align="center">
  <a href="https://github.com/achu-narayana/SPYNE-GTM/releases/download/demo-video/spyne-gtm-demo.mp4"><img src="docs/assets/demo-poster.jpg" alt="Play the 2-minute demo video" width="80%"></a><br>
  <sub><b><a href="https://github.com/achu-narayana/SPYNE-GTM/releases/download/demo-video/spyne-gtm-demo.mp4">▶ Play the 2-minute video</a></b> (MP4, 8 MB) · <a href="https://github.com/achu-narayana/SPYNE-GTM/releases/tag/demo-video">release page</a> · the dealer shown is an invented demo dealer run through the real pipeline</sub>
</p>

---

> [!IMPORTANT]
> **A portfolio demo, not a Spyne product.** It was built for a job interview. Spyne did not write,
> approve or send any of these emails, and every message says so. **No email is ever sent to a
> dealer:** test copies go only to the author's own allow-listed inboxes.

## Contents

- [Watch the demo](#-watch-the-demo)
- [In 30 seconds](#-in-30-seconds)
- [By the numbers](#-by-the-numbers)
- [How it works](#-how-it-works)
- [The agent graph](#-the-agent-graph)
- [Anatomy of an email](#-anatomy-of-an-email)
- [Outbound and inbound strategy](#-outbound-and-inbound-strategy)
- [The safety gate](#-the-safety-gate)
- [Architecture](#-architecture)
- [The platform](#-the-platform)
- [Quick start](#-quick-start)
- [Deploy for free](#-deploy-for-free)
- [Project layout](#-project-layout)
- [Responsible by design](#-responsible-by-design)
- [Honest limits](#-honest-limits)

## ⚡ In 30 seconds

| 🔎 **Find and understand** | ✍️ **Reach out** | 🛡️ **Stay safe** |
|---|---|---|
| Crawls dealer websites politely (robots.txt, rate limits, a contact in the User-Agent) with Crawl4AI, Playwright and Agent Reach. | Picks a sales strategy from each dealer's own evidence and writes a short, specific email with free open models. | A fact check rejects any number or claim without a source; a second model critiques tone. |
| Measures photos per car, photo size, 360 views, video, stock, hiring posts, website platform and imagery vendor. | Follows up on day 3 with something useful and on day 7 with a polite close and a booking link. | Nothing sends without approval; auto-send must be *earned* from 30+ good human decisions. |
| Scores each dealer against an ICP rubric and explains every point. | Sorts replies (interested, question, unsubscribe, bounce…) and updates the CRM. | A kill switch, suppression lists, daily limits and test-only delivery are enforced in code. |

## 📊 By the numbers

| | |
|---:|---|
| **121** | real US dealers audited from their public websites |
| **143** | personalised emails, one per dealer, all passing the fact check |
| **124** | of them written by free AI models (gpt-oss-120b, Qwen, Gemini); the other 19 by a grounded template |
| **66** | dealers with links to the actual photos on their vehicle pages |
| **6** | outreach playbooks chosen automatically from evidence |
| **608** | automated tests passing |
| **$0** | monthly running cost (free tiers only) |
| **0** | emails sent to dealers |

## 🧭 How it works

```mermaid
flowchart TB
    classDef data fill:#E7EFFF,stroke:#275FCE,color:#061A28
    classDef ai fill:#061A28,stroke:#061A28,color:#FFFFFF
    classDef human fill:#FFF3DC,stroke:#C98A12,color:#3A2A05
    classDef safe fill:#E3F6EC,stroke:#1F9D61,color:#0B3B24

    subgraph U["1 · Understand the dealer"]
        direction LR
        A["🔎 Discover<br/>Exa web search"]:::data --> B["🕷️ Audit website<br/>Crawl4AI · Playwright"]:::data
        B --> C["🧾 Evidence<br/>photos · 360 · video<br/>stock · hiring"]:::data
        C --> D["🎯 ICP score<br/>rules, explained"]:::data
    end
    subgraph W["2 · Write the email"]
        direction LR
        E["🧠 Strategy<br/>6 playbooks"]:::ai --> F["✍️ Writer<br/>gpt-oss · Qwen · Gemini"]:::ai
        F --> G{"✅ Fact<br/>check"}:::safe
        G -- "fails: retry" --> F
        G --> H["🧐 Critic"]:::ai
    end
    subgraph R["3 · Reach out, safely"]
        direction LR
        I["🙋 Human<br/>approval"]:::human --> J["🛡️ Safety<br/>gate"]:::safe
        J --> K["📬 Outbox /<br/>test inboxes"]:::safe
        K --> L["💬 Replies sorted<br/>CRM updated"]:::data
        L -. "no reply" .-> M["🔁 Day 3 nurture<br/>Day 7 close"]:::ai
    end
    U --> W --> R
```

## 🕸️ The agent graph

Each email is a [LangGraph](https://github.com/langchain-ai/langgraph) run with a SQLite
checkpoint, so it can pause for a human and resume exactly once.

```mermaid
stateDiagram-v2
    direction LR
    [*] --> research
    research --> write: scored, not ruled out
    research --> [*]: tier D or disqualified
    write --> ground
    ground --> critic: every fact cited
    ground --> write: retry once with the problems
    ground --> save: still failing → grounded template
    critic --> write: revise
    critic --> save: pass
    save --> approval: awaiting approval
    approval --> send: approved (content hash bound)
    approval --> crm: rejected
    send --> crm
    crm --> [*]
```

No agent has tools. Models only return validated data (Pydantic), and ordinary code does every
action. Web text is wrapped as data and checked for prompt-injection, so a dealer page that says
*"ignore previous instructions"* changes nothing.

## ✉️ Anatomy of an email

<p align="center">
  <img src="docs/assets/email-anatomy.svg" alt="A real draft for Long Motors with each sentence tagged by its source" width="100%">
</p>

Every factual sentence cites an evidence id (measured on the dealer's own site, with the URL kept)
or a claim id (a statement taken from spyne.ai). Greetings and questions state no facts. The fact
check refuses invented numbers: *"More than **9,000** dealerships use Spyne"* fails, because the
source says 3,600.

## 🎯 Outbound and inbound strategy

The strategy is chosen by code, so a person can see **why** an email says what it says.

| Playbook | Trigger in the evidence | The email |
|---|---|---|
| 🧑‍💼 **Trigger: hiring post** | Hiring a vehicle photographer or similar | Opens on the job post; offers a way to scale photo work |
| 📈 **Trigger: growth** | Expansion news | More stock means more cars to photograph |
| 🤝 **Works alongside a vendor** | Already uses an imagery tool | Acknowledges it, adds what it lacks, never criticises it |
| 🔄 **Gap: no 360 or video** | Missing on vehicle pages | Problem → why it matters → fix (PAS) |
| 🖼️ **Gap: few or small photos** | Under 20 photos or under 1000 px | Same PAS shape, about photo quality |
| 👀 **Observation** | Nothing stronger | One specific, checkable fact |

```mermaid
flowchart LR
    classDef out fill:#275FCE,stroke:#275FCE,color:#FFFFFF
    classDef in fill:#1F9D61,stroke:#1F9D61,color:#FFFFFF
    D0["Day 0 · Outbound<br/>trigger → value → social proof<br/>→ demo on their own car"]:::out --> D3["Day 3 · Inbound nurture<br/>a new insight + free dealer tools"]:::in
    D3 --> D7["Day 7 · Inbound close<br/>polite last note + self-serve booking link"]:::in
    D0 -. "any reply stops the sequence" .-> R(("💬"))
```

## 🛡️ The safety gate

The only route to sending. It fails closed, and every check is code, not a prompt.

```mermaid
flowchart LR
    classDef c fill:#FFFFFF,stroke:#C9D8FB,color:#061A28
    classDef ok fill:#E3F6EC,stroke:#1F9D61,color:#0B3B24
    classDef no fill:#FBE1E3,stroke:#C0392B,color:#5A0E12
    S(["✍️ Approved<br/>draft"]) --> GATE
    subgraph GATE["🛡️ Safety gate: every check is code, fails closed"]
        direction TB
        K1["1 · Kill switch off"]:::c --> K2["2 · Reserved test domain"]:::c --> K3["3 · Company mailbox,<br/>never a person"]:::c --> K4["4 · Not suppressed or<br/>do-not-contact"]:::c
        K5["5 · Approval matches the<br/>exact content hash"]:::c --> K6["6 · Fact check passed"]:::c --> K7["7 · CAN-SPAM footer,<br/>opt-out, disclaimer"]:::c --> K8["8 · Daily and<br/>per-company limits"]:::c
        K4 --> K5
    end
    GATE -- "all pass" --> OK(["📬 Outbox /<br/>test inboxes"]):::ok
    GATE -. "any check fails" .-> X(["⛔ Refused<br/>and logged"]):::no
```

**Earned autonomy:** auto-send stays locked until a person has made 30+ decisions with 90%+
approved unedited, no factual rejections, low bounce and unsubscribe rates, and the evals pass.
A breach locks it again.

## 🏗️ Architecture

```mermaid
flowchart LR
    classDef edge fill:#061A28,stroke:#061A28,color:#FFFFFF
    classDef svc fill:#E7EFFF,stroke:#275FCE,color:#061A28
    classDef ext fill:#F4F6F8,stroke:#9AA3AF,color:#16181D

    U(("👤 Browser")) --> V["Vercel<br/>React 19 + Vite"]:::edge
    V -- "/api/* (same origin)" --> R["Render<br/>FastAPI + LangGraph"]:::edge
    R --> DB[("SQLite<br/>leads · drafts · checkpoints")]:::svc
    R --> LR["LLM router<br/>quotas · cache · fallback"]:::svc
    LR --> G1["Groq<br/>gpt-oss-120b · Qwen"]:::ext
    LR --> G2["Gemini<br/>Flash Lite"]:::ext
    LR --> G3["OpenRouter<br/>:free models"]:::ext
    R --> X1["Exa<br/>discovery"]:::ext
    R --> X2["Pinecone<br/>claims memory"]:::ext
    R --> X3["Langfuse<br/>traces"]:::ext
    R --> X4["Comp AI CRM<br/>open source"]:::ext
    C["Crawler<br/>Crawl4AI · Playwright · Agent Reach"]:::svc --> DB
```

| Layer | Tools |
|---|---|
| **Collection** | Crawl4AI, Playwright, Agent Reach (read-only), robots.txt, per-site rate limits, circuit breakers |
| **Agents** | LangGraph 1.2 (checkpoints, `interrupt()` for approvals), LangChain, Pydantic-validated outputs |
| **Models** | Groq (gpt-oss-120b, gpt-oss-20b, Qwen), Gemini Flash Lite, OpenRouter `:free`; paid models refused in code |
| **Memory and research** | Pinecone integrated inference with a local BM25 fallback, Exa search |
| **Observability** | Langfuse traces with secret redaction, offline evals (ICP, grounding, replies, injection) |
| **Platform** | FastAPI, password sign-in (HMAC session cookie), React 19, Vite 8, 3d-force-graph |
| **CRM** | [Comp AI CRM](https://github.com/trycompai/crm) over REST, or a built-in local CRM |

## 🖥️ The platform

| Page | What you can do |
|---|---|
| **Overview** | Pipeline at a glance; draft emails for the top leads in one click |
| **Leads** | Every dealer: score and why, location with a map link, contacts (email, phone, LinkedIn…), photo previews, evidence with source links |
| **Emails** | All 143 personalised emails with their strategy; send a test copy to your own inboxes |
| **Approvals** | Approve, edit or reject drafts; see the fact check and the critic |
| **Automation** | Switch the daily autopilot on, choose tiers and a daily limit, run it now |
| **Replies / Alerts** | Sorted replies; new posts found on dealer websites |
| **Analytics** | Funnel, tiers, score spread, model usage and gate refusals |
| **Graph** | An interactive 3D knowledge graph of dealers, groups, vendors and signals |
| **Controls** | Kill switch, earned autonomy, limits and the subject-line A/B test |

The live demo is at **[spyne-gtm.vercel.app](https://spyne-gtm.vercel.app)**; the platform pages
need a password (ask the author).

## 🚀 Quick start

```powershell
# 1. Python backend (Windows shown; use .venv/bin on macOS or Linux)
uv venv --python 3.13
uv pip install -e ".[agents,api,dev]"
copy .env.example .env          # add free keys: GROQ_API_KEY, GEMINI_API_KEY, ...

# 2. Load the dealers and score them
.venv\Scripts\gtm leads load data_public\dealers.jsonl
.venv\Scripts\gtm leads load data_synthetic\leads.jsonl
.venv\Scripts\gtm leads score

# 3. Run the platform (API + built website on one address)
cd frontend; npm install; npm run build; cd ..
.venv\Scripts\gtm serve --open
```

<details>
<summary><b>More commands</b></summary>

```powershell
.venv\Scripts\python scripts\demo_gtm.py              # the whole loop on invented dealers, offline
.venv\Scripts\gtm campaign run --tiers A,B --limit 5    # draft first emails
.venv\Scripts\gtm daily run                            # the daily autopilot, with a digest
.venv\Scripts\gtm eval run                             # offline evals (ICP, grounding, replies, injection)
.venv\Scripts\python scripts\prepare_emails.py         # a personalised email for every dealer
.venv\Scripts\python scripts\collect_photo_links.py    # photo links from audited vehicle pages
.venv\Scripts\pytest                                   # 608 tests
```

</details>

## ☁️ Deploy for free

| | Service | Config |
|---|---|---|
| 🌐 Website | **Vercel** (Hobby) | [`frontend/vercel.json`](frontend/vercel.json): builds Vite, forwards `/api/*` to Render |
| ⚙️ API | **Render** (free web service) | [`render.yaml`](render.yaml): Blueprint; set `GTM_APP_PASSWORD` and model keys in the dashboard |

The browser sees one site, so the sign-in cookie stays `HttpOnly; SameSite=strict; Secure`.
The free API sleeps after 15 idle minutes and resets to the shipped data on restart.

## 🗂️ Project layout

```text
src/spyne_gtm/
├── collectors/     Crawl4AI, Playwright and Agent Reach clients, the crawl frontier
├── extractors/     vehicle pages (photos, 360, video), inventory, tech fingerprints
├── pipelines/      dealer discovery and site audits
├── sales/          leads, evidence, ICP scoring, dealer groups, personas
├── agents/         LangGraph graph, writer, critic, strategy, replies, follow-ups, autopilot
├── outreach/       fact check, safety gate, composing, delivery, autonomy, experiments
├── llm/            the free-model router with quotas, cache and fallbacks
├── crm/            local CRM and the Comp AI CRM client
├── monitor/        website watch and the knowledge graph
└── api/            FastAPI app and password sign-in
frontend/           React platform (separate from the backend)
data_public/        121 real dealers (public business data) and their 143 emails
data_synthetic/     25 invented .test dealers for offline demos and tests
docs/               architecture, agents, security, limitations, the scraper manual
```

## 🤝 Responsible by design

- **Public business data only:** company mailboxes such as `info@`/`sales@`, never a person's
  address; no scraping behind logins; read-only social collection.
- **Polite crawling:** robots.txt on by default, a contact in the User-Agent, per-site rate limits
  with jitter, backoff on 429/5xx and a circuit breaker per domain.
- **Compliance hooks:** domain block and allow lists, do-not-contact list, data-retention TTL, and
  high-risk sources (LinkedIn, Instagram, Facebook, X) behind an explicit flag.
- **Secrets stay in `.env`** and are redacted from logs and traces.
- **No real outreach:** reserved test domains, test-only delivery, a "not sent by Spyne" footer.

More in [docs/AGENT_SECURITY.md](docs/AGENT_SECURITY.md) and [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## 🔍 Honest limits

- Photo links exist for 66 of 121 real dealers. Most of the rest load their inventory with a
  JavaScript widget the crawler does not follow; about 11 block crawlers.
- Some dealers expose little data, so their emails are generic; edit those before use.
- Free model quotas run out; the system then falls back to other free models or the grounded template.
- ICP weights are a reasoned rubric, not trained on real sales outcomes.

See [docs/LIMITATIONS.md](docs/LIMITATIONS.md). The full scraping manual (setup, every command,
configuration, adding collectors) is in **[docs/SCRAPER.md](docs/SCRAPER.md)**.

---

<p align="center">
  Built by <b>Archana Surawi</b> as an interview project.<br>
  <sub>Not affiliated with or endorsed by Spyne. Product statements are quoted from spyne.ai for the demo.</sub>
</p>
