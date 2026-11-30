import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, type DraftDetail, type LeadDetail, type LeadRow, type Summary } from "../api";
import { AuditBox } from "../components/AuditBox";
import { CyclingWord, GlassStack, PaperPlane, Reveal, ScrollText, StatCard, initials } from "../components/Decor";
import { SiteNav } from "../components/Nav";
import { useData } from "../hooks";
import "./landing.css";

const STACK = ["Crawl4AI", "Playwright", "Agent Reach", "LangGraph", "Groq", "Gemini", "Langfuse", "Comp AI CRM", "Exa"];

export default function Landing() {
  const summary = useData(api.summary);
  const leads = useData(api.leads);
  const ranked = (leads.data ?? []).filter((l) => l.score !== null).sort((a, b) => (b.score ?? 0) - (a.score ?? 0));
  const top = ranked[0];
  const [topDetail, setTopDetail] = useState<LeadDetail | null>(null);
  const [draft, setDraft] = useState<DraftDetail | null>(null);

  useEffect(() => {
    if (top) api.lead(top.domain).then(setTopDetail).catch(() => setTopDetail(null));
  }, [top?.domain]);
  useEffect(() => {
    api.drafts().then((rows) => {
      const pick = rows.find((r) => r.kind === "outbound" && r.status === "sent") ?? rows.find((r) => r.kind === "outbound");
      if (pick) api.draft(pick.id).then(setDraft).catch(() => undefined);
    }).catch(() => undefined);
  }, []);

  return (
    <div className="landing">
      <SiteNav />
      <Hero />
      <StackStrip />
      <Stats summary={summary.data} leads={leads.data} />
      <Problem />
      <Research leads={ranked.slice(0, 4)} />
      <Qualification lead={topDetail} others={ranked.slice(1, 4)} disqualified={(leads.data ?? []).filter((l) => l.stage === "disqualified").slice(0, 2)} />
      <Writing draft={draft} />
      <Safety summary={summary.data} />
      <Replies summary={summary.data} />
      <Workflow />
      <Faq />
      <Footer />
    </div>
  );
}

function Hero() {
  return (
    <section className="hero container">
      <div className="hero-copy">
        <h1>
          Dealers<br />worth{" "}
          <span className="hero-last">
            <CyclingWord words={["calling", "emailing", "winning"]} />
            <PaperPlane className="hero-plane" />
          </span>
        </h1>
        <AuditBox />
      </div>
      <div className="hero-art"><GlassStack /></div>
    </section>
  );
}

function StackStrip() {
  return (
    <div className="container stack-strip" aria-label="Built on">
      {STACK.map((name) => <span key={name}>{name}</span>)}
    </div>
  );
}

function Stats({ summary, leads }: { summary: Summary | null; leads: LeadRow[] | null }) {
  const tierA = summary?.leads_by_tier?.A ?? 0;
  const real = (leads ?? []).filter((l) => l.real).length;
  return (
    <section className="stats container">
      <Reveal delay={0}><StatCard tone="green" tag="ICP fit" tilt={-1.5} value={`${tierA} tier-A dealers`} note="Scored by rules, every point cites evidence" /></Reveal>
      <Reveal delay={120}><StatCard tone="lavender" tag="Message quality" value="Cites itself" note="No sentence goes out without a source" /></Reveal>
      <Reveal delay={240}><StatCard tone="grey" tag="Research" tilt={1.5} value={real ? `${real} real sites` : "Live sites"} note="Audited with Crawl4AI and Playwright" /></Reveal>
    </section>
  );
}

function Problem() {
  return (
    <section className="container">
      <div className="panel grey problem">
        <h2>To a car shopper, the photo is the showroom</h2>
        <div>
          <PaperPlane className="problem-plane" />
          <ScrollText
            paragraphs={[
              "A shopper never sees the dealer's lot, the DMS or the marketing plan. They see a vehicle page with a dozen phone photos against a wall.",
              "Those photos are the whole showroom. If they look tired, the car looks tired, and the shopper scrolls on.",
              "Selling better photos means knowing which dealers need them. Researching each site by hand doesn't scale, so what goes out is a template with the dealership name swapped.",
            ]}
            highlight="Both get ignored."
          />
        </div>
      </div>
    </section>
  );
}

function SourcePill({ kind }: { kind: string }) {
  const label: Record<string, string> = { hiring: "Hiring post", expansion: "Expansion", photos_per_vehicle: "Photo audit", has_360: "360 check", has_video: "Video check", inventory_count: "Inventory", photo_vendor: "Imagery vendor", platform: "Website platform", image_width: "Image size", location: "Location", company_type: "Company type", pain_point: "Pain point" };
  return <span className="chip">{label[kind] ?? kind}</span>;
}

function Research({ leads }: { leads: LeadRow[] }) {
  const rows = leads.length ? leads : null;
  return (
    <section id="research" className="container">
      <div className="panel grey feature">
        <div className="feature-copy">
          <Reveal><h2>Deep research</h2></Reveal>
          <Reveal delay={100}>
            <p className="lead-text">
              Crawls each dealer's own site: inventory, photos per vehicle, 360 and video, website platform and imagery
              vendors. Adds signals from YouTube, Reddit, GitHub and job posts, and watches news pages for new posts.
              Every fact keeps its source link.
            </p>
          </Reveal>
        </div>
        <div className="feature-ui">
          {(rows ?? []).map((lead, i) => (
            <Reveal key={lead.domain} delay={i * 90}>
              <div className="row-card">
                <span className="avatar">{initials(lead.name)}</span>
                <div className="row-main">
                  <b>{lead.name}</b>
                  <span className="muted">{[lead.city, lead.region].filter(Boolean).join(", ") || lead.domain}</span>
                </div>
                <span className="chip">
                  {lead.photos !== null ? `${lead.photos} photos per car` : lead.inventory !== null ? `${lead.inventory} vehicles listed` : "Audit pending"}
                </span>
              </div>
            </Reveal>
          ))}
          {!rows ? <p className="muted">Start the API (gtm serve) to see live leads here.</p> : null}
        </div>
      </div>
    </section>
  );
}

function Qualification({ lead, others, disqualified }: { lead: LeadDetail | null; others: LeadRow[]; disqualified: LeadRow[] }) {
  return (
    <section id="qualify" className="container">
      <div className="panel pink feature">
        <div className="feature-copy">
          <Reveal><h2>Qualification</h2></Reveal>
          <Reveal delay={100}>
            <p className="lead-text">
              Rules, not guesses. Few photos, no 360, no video, small images, stock size and hiring for photo roles add
              points. Marketplaces, vendors, non-US dealers and existing customers are ruled out. Unknown never counts as no.
            </p>
          </Reveal>
        </div>
        <div className="feature-ui">
          {lead ? (
            <Reveal>
              <div className="card why">
                <div className="why-head">
                  <span className="avatar">{initials(lead.name)}</span>
                  <div className="row-main"><b>{lead.name}</b><span className="muted">{lead.domain}</span></div>
                  <span className="pill blue">Tier {lead.tier} · {lead.score}</span>
                </div>
                <h4>Why this score</h4>
                <ul>
                  {(lead.scoring?.reasons ?? []).map((r) => (
                    <li key={r.rule}>
                      {r.rule} <span className="muted">+{r.points}</span>
                      <div>
                        {r.evidence_ids.map((id) => {
                          const e = lead.evidence.find((x) => x.id === id);
                          return e ? <span key={id} className="chip" title={e.fact}><SourcePill kind={e.kind} /> {e.value}</span> : null;
                        })}
                      </div>
                    </li>
                  ))}
                </ul>
                {lead.persona ? <p className="muted">Addressed to {lead.persona}</p> : null}
              </div>
            </Reveal>
          ) : null}
          {others.map((o) => (
            <div key={o.domain} className="row-card compact">
              <span className="avatar">{initials(o.name)}</span>
              <div className="row-main"><b>{o.name}</b><span className="muted">{o.domain}</span></div>
              <span className={`tier ${o.tier}`}>{o.tier}</span>
            </div>
          ))}
          {disqualified.map((o) => (
            <div key={o.domain} className="row-card compact">
              <span className="avatar">{initials(o.name)}</span>
              <div className="row-main"><b>{o.name}</b><span className="muted">{o.domain}</span></div>
              <span className="pill red">Ruled out</span>
            </div>
          ))}
        </div>
      </div>
    </section>
  );
}

function Writing({ draft }: { draft: DraftDetail | null }) {
  return (
    <section id="write" className="container">
      <div className="panel lavender feature">
        <div className="feature-copy">
          <Reveal><h2>Writing that cites itself</h2></Reveal>
          <Reveal delay={100}>
            <p className="lead-text">
              Free open models on Groq, Gemini and OpenRouter write from evidence and approved claims only. A fact check
              rejects any number, link or claim without a source; a second model critiques. Then a person approves.
            </p>
          </Reveal>
        </div>
        <div className="feature-ui">
          <Reveal>
            <div className="card email">
              <div className="email-head">
                <span className="muted">Subject</span>
                <b>{draft?.subject ?? "An idea for your vehicle photos"}</b>
                <span className="pill green">Fact check passed</span>
              </div>
              {(draft?.sentences ?? []).map((s, i) => (
                <p key={i} className={s.is_courtesy ? "courtesy" : "fact"}>
                  {s.text}
                  {s.sources.map((src) => <span key={src.id} className="cite" title={src.fact}>{src.id}</span>)}
                </p>
              ))}
              {!draft ? <p className="muted">Drafts appear here once a campaign has run.</p> : null}
              {draft?.critic ? <p className="muted small">Critic: {draft.critic.verdict}{draft.critic.model ? ` · ${draft.critic.model}` : ""} · Writer: {draft.writer}</p> : null}
            </div>
          </Reveal>
        </div>
      </div>
    </section>
  );
}

const GATES = [
  "Kill switch is off",
  "Recipient is a reserved test domain",
  "Company's general mailbox only",
  "Not suppressed or on the do-not-contact list",
  "Approved, and the draft hasn't changed since",
  "Fact check passed",
  "CAN-SPAM footer and unsubscribe header present",
  "Daily and per-company limits respected",
];

function Safety({ summary }: { summary: Summary | null }) {
  return (
    <section id="safety" className="container">
      <div className="panel green feature">
        <div className="feature-copy">
          <Reveal><h2>A gate, not a send button</h2></Reveal>
          <Reveal delay={100}>
            <p className="lead-text">
              Every email passes eight checks in a fixed order, and the gate fails closed. Auto-send is earned from
              measured quality and drops back on any breach. In this demo, emails become .eml files: nothing reaches a real inbox.
            </p>
          </Reveal>
        </div>
        <div className="feature-ui">
          <div className="card gates">
            {GATES.map((g, i) => (
              <Reveal key={g} delay={i * 70}><div className="gate"><span className="check">✓</span>{g}</div></Reveal>
            ))}
            <p className="muted small">
              {summary ? `${summary.emails_written} emails written to the outbox · auto-send level ${summary.autonomy.level}` : ""}
            </p>
          </div>
        </div>
      </div>
    </section>
  );
}

function Replies({ summary }: { summary: Summary | null }) {
  const labels = Object.entries(summary?.replies_by_label ?? {});
  return (
    <section className="container">
      <div className="panel grey feature">
        <div className="feature-copy">
          <Reveal><h2>Replies, CRM and follow-ups</h2></Reveal>
          <Reveal delay={100}>
            <p className="lead-text">
              Unsubscribes, bounces and out-of-office replies are handled by rules first. A model sorts the rest. Replies
              that try to instruct the AI go to a person. The CRM gets the stage, the deal and a task, and follow-ups stop on any reply.
            </p>
          </Reveal>
        </div>
        <div className="feature-ui">
          {labels.map(([label, count], i) => (
            <Reveal key={label} delay={i * 70}>
              <div className="row-card compact">
                <span className="avatar">{count}</span>
                <div className="row-main"><b>{label.replace(/_/g, " ")}</b></div>
                <span className={`pill ${label === "interested" ? "green" : label === "unsubscribe" || label === "bounce" ? "red" : ""}`}>
                  {label === "unsubscribe" ? "suppressed" : label === "interested" ? "booking link sent" : "sorted"}
                </span>
              </div>
            </Reveal>
          ))}
          {!labels.length ? <p className="muted">Replies appear here after the inbox is processed.</p> : null}
        </div>
      </div>
    </section>
  );
}

const STEPS = [
  ["Find", "Web search for dealers in a city"],
  ["Audit", "Crawl their sites: photos, 360, video, stock"],
  ["Score", "ICP rules with evidence"],
  ["Watch", "New posts raise alerts"],
  ["Write", "Free models, grounded drafts"],
  ["Approve", "A person, then the safety gate"],
  ["Reply", "Rules, model, CRM, follow-ups"],
];

function Workflow() {
  return (
    <section className="container workflow">
      <Reveal><h2>One loop, every morning</h2></Reveal>
      <div className="steps">
        {STEPS.map(([name, text], i) => (
          <Reveal key={name} delay={i * 80}>
            <div className="step"><span className="step-n">{String(i + 1).padStart(2, "0")}</span><b>{name}</b><span className="muted">{text}</span></div>
          </Reveal>
        ))}
      </div>
      <p className="muted">Run it with <code>gtm daily run</code>; the digest lists what is waiting for you.</p>
    </section>
  );
}

const FAQ = [
  ["Does it send real email?", "No. This build writes .eml files to an outbox and only to reserved test domains. Real dealers are researched and scored, never contacted."],
  ["Which models does it use?", "Free tiers only: Groq (gpt-oss, Qwen), Gemini Flash-Lite and OpenRouter free models, with fallback and quota tracking. Paid OpenRouter models are refused by code."],
  ["Can a website or reply trick the AI?", "Text from websites and replies is cleaned, fenced as data and checked for instruction-like phrases. Models have no tools; code performs every action, and scores come only from rules."],
  ["Where does the data go?", "Into a local database. The CRM (Comp AI CRM) holds a copy and accepts only test domains in demo mode. Langfuse receives traces with emails and keys masked."],
];

function Faq() {
  const [open, setOpen] = useState<number | null>(0);
  return (
    <section id="faq" className="container faq">
      <h2>Questions</h2>
      <div>
        {FAQ.map(([q, a], i) => (
          <div key={q} className={`faq-item ${open === i ? "open" : ""}`}>
            <button onClick={() => setOpen(open === i ? null : i)} aria-expanded={open === i}>
              {q}<span>{open === i ? "−" : "+"}</span>
            </button>
            {open === i ? <p className="lead-text">{a}</p> : null}
          </div>
        ))}
      </div>
    </section>
  );
}

function Footer() {
  return (
    <footer className="footer">
      <div className="container footer-inner">
        <div>
          <h2>Dealers worth calling</h2>
          <Link to="/app" className="btn blue">Open the platform</Link>
        </div>
        <div className="footer-cols">
          <div><b>Platform</b><Link to="/app/leads">Leads</Link><Link to="/app/approvals">Approvals</Link><Link to="/app/graph">Graph</Link></div>
          <div><b>Safety</b><a href="#safety">The gate</a><a href="#faq">FAQ</a></div>
        </div>
      </div>
      <div className="container footer-note muted">Interview demo. Invented dealers use .test domains; no email reaches a real inbox.</div>
    </footer>
  );
}
