import { useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api, type LeadDetail, type PreparedEmail } from "../../api";
import { useData } from "../../hooks";
import { Empty, PageHead } from "./Shell";

const TIERS = ["All", "A", "B", "C", "D"] as const;
const TIER_MEANING: Record<string, string> = {
  A: "best fit: contact first",
  B: "good fit",
  C: "possible fit",
  D: "poor fit or ruled out",
};
const SOCIAL_NAMES: Record<string, string> = {
  linkedin: "LinkedIn", facebook: "Facebook", instagram: "Instagram", youtube: "YouTube",
  twitter: "X (Twitter)", x: "X", tiktok: "TikTok", pinterest: "Pinterest", yelp: "Yelp",
};

export default function Leads() {
  const leads = useData(api.leads);
  const [params, setParams] = useSearchParams();
  const [tier, setTier] = useState<(typeof TIERS)[number]>("All");
  const [query, setQuery] = useState("");
  const [realOnly, setRealOnly] = useState(false);
  const [emailOnly, setEmailOnly] = useState(false);
  const selected = params.get("domain");
  const [detail, setDetail] = useState<LeadDetail | null>(null);
  const [version, setVersion] = useState(0);

  useEffect(() => {
    if (!selected) { setDetail(null); return; }
    api.lead(selected).then(setDetail).catch(() => setDetail(null));
  }, [selected, version]);

  const rows = useMemo(() => (leads.data ?? [])
    .filter((l) => tier === "All" || l.tier === tier)
    .filter((l) => !realOnly || l.real)
    .filter((l) => !emailOnly || l.has_email)
    .filter((l) => `${l.name} ${l.domain} ${l.city ?? ""}`.toLowerCase().includes(query.toLowerCase()))
    .sort((a, b) => (b.score ?? -1) - (a.score ?? -1)), [leads.data, tier, query, realOnly, emailOnly]);

  return (
    <>
      <PageHead title="Leads">
        <input style={{ width: 240 }} placeholder="Search dealer, website or city" value={query} onChange={(e) => setQuery(e.target.value)} />
        <div className="filters">
          {TIERS.map((t) => <button key={t} className={tier === t ? "on" : ""} onClick={() => setTier(t)}>{t === "All" ? "All tiers" : `Tier ${t}`}</button>)}
          <button className={realOnly ? "on" : ""} onClick={() => setRealOnly(!realOnly)}>Real dealers only</button>
          <button className={emailOnly ? "on" : ""} onClick={() => setEmailOnly(!emailOnly)}>Has email</button>
        </div>
      </PageHead>
      {leads.error ? <Empty>{leads.error}</Empty> : null}
      <p className="muted small" style={{ margin: "0 0 12px" }}>{rows.length} dealers. Real dealers come from their own public websites; others are invented demo dealers (.test).</p>
      <div className="grid-2">
        <div className="box" style={{ padding: 8 }}>
          <table>
            <thead><tr><th>Score</th><th>Dealer</th><th>Photos per car</th><th>Contact</th><th>Email ready</th><th>Cars in stock</th></tr></thead>
            <tbody>
              {rows.map((l) => (
                <tr key={l.domain} className={`clickable ${selected === l.domain ? "selected" : ""}`} onClick={() => setParams({ domain: l.domain })}>
                  <td><span className={`tier ${l.tier}`}>{l.tier ?? "-"}</span> <span className="mono">{l.score ?? "-"}</span></td>
                  <td>
                    <b style={{ fontWeight: 500 }}>{l.name}</b>{l.real ? <span className="pill blue" style={{ marginLeft: 8 }}>real</span> : <span className="pill" style={{ marginLeft: 8 }}>demo</span>}
                    <div className="muted" style={{ fontSize: 12 }}>{[l.city, l.region].filter(Boolean).join(", ") || l.domain}{l.group ? ` · ${l.group}` : ""}</div>
                  </td>
                  <td className="mono">{l.photos != null ? Math.round(l.photos) : "-"}</td>
                  <td className="contact-icons">
                    <span className={l.has_email ? "on" : ""} title={l.has_email ? "Company email found" : "No email on the website"}>Email</span>
                    <span className={l.has_phone ? "on" : ""} title={l.has_phone ? "Phone found" : "No phone found"}>Phone</span>
                    <span className={l.has_linkedin ? "on" : ""} title={l.has_linkedin ? "LinkedIn page found" : "No LinkedIn link on the website"}>in</span>
                  </td>
                  <td>{l.email_ready ? <span className="pill green">ready</span> : <span className="muted">-</span>}</td>
                  <td className="mono">{l.inventory ?? "-"}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {!rows.length && !leads.loading ? <Empty>No leads match.</Empty> : null}
        </div>
        <div className="sticky">{detail ? <LeadPanel lead={detail} onDrafted={() => setVersion((v) => v + 1)} /> : <Empty>Choose a dealer to see the company, its photos, how to contact it and why it scored as it did.</Empty>}</div>
      </div>
    </>
  );
}

export function PreparedEmailBox({ mail, domain, to }: { mail: PreparedEmail; domain: string; to: string | null }) {
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null);
  useEffect(() => setNote(null), [domain]);

  async function send() {
    setBusy(true);
    setNote(null);
    try {
      const r = await api.testSend(domain);
      setNote({ ok: r.delivered, text: r.delivered ? `Test copy sent to your ${r.inboxes} inboxes. Nothing was sent to the dealer.` : r.detail });
    } catch (e) {
      setNote({ ok: false, text: (e as Error).message });
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="lead-section">
      <h3>Personalised email from Spyne</h3>
      <div className="mail">
        <div className="mail-head">
          <div><span className="muted">From</span> Archana, Spyne <span className="pill">demo</span></div>
          <div><span className="muted">To</span> {to ?? "no public company email (would go through the website contact form)"}</div>
          <div><span className="muted">Subject</span> <b>{mail.subject}</b></div>
        </div>
        {mail.sentences.map((s, i) => (
          <p key={i} className={s.sources.length ? "fact" : ""} title={s.sources.map((x) => `${x.id}: ${x.fact}`).join(" | ")}>
            {s.text}{s.sources.length ? <sup className="mono"> {s.sources.map((x) => x.id).join(",")}</sup> : null}
          </p>
        ))}
        <p className="muted small" style={{ marginBottom: 0 }}>DEMO: written by an interview prototype, not sent by Spyne.</p>
      </div>
      <p className="small" style={{ margin: "8px 0" }}>
        <span className="pill blue">{mail.strategy}</span> <span className="muted">{mail.framework}</span><br />
        <span className="muted">Writer: {mail.writer} · Fact check: {mail.fact_check.length ? mail.fact_check.join("; ") : "passed"} · Critic: {mail.critic ?? "not reviewed"}</span>
      </p>
      <div className="decision">
        <button className="btn blue" disabled={busy} onClick={send}>{busy ? "Sending…" : "Send test copy to my inboxes"}</button>
      </div>
      {note ? <p className={`notice ${note.ok ? "ok" : "bad"}`} role="status">{note.text}</p> : null}
    </section>
  );
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (<section className="lead-section"><h3>{title}</h3>{children}</section>);
}

function ExtLink({ href, children, real }: { href: string; children: React.ReactNode; real: boolean }) {
  if (!real) return <span className="muted" title="Invented demo dealer: there is no live page">{children}</span>;
  return <a href={href} target="_blank" rel="noopener noreferrer">{children}</a>;
}

function yesNo(value: boolean | null | undefined) {
  return value == null ? "not checked" : value ? "yes" : "no";
}

function LeadPanel({ lead, onDrafted }: { lead: LeadDetail; onDrafted: () => void }) {
  const loc = lead.locations[0];
  const place = loc ? [loc.address, loc.city, loc.region, loc.postal_code, loc.country].filter(Boolean).join(", ") : "";
  const maps = `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent([lead.name, loc?.city, loc?.region].filter(Boolean).join(" "))}`;
  const audit = lead.photo_audit;
  const socials = Object.entries(lead.socials);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ ok: boolean; text: string; draft?: number | null } | null>(null);
  const canDraft = lead.stage === "scored";

  useEffect(() => setMessage(null), [lead.domain]);

  async function draft() {
    setBusy(true);
    setMessage(null);
    try {
      const [run] = await api.campaign({ tiers: ["A", "B", "C"], limit: 1, model: "auto", domains: [lead.domain] });
      const ok = run?.status === "awaiting_approval" || run?.status === "sent";
      setMessage({ ok, draft: run?.draft_id, text: ok ? "Personalised email written. It is waiting for your approval." : `Not written: ${run?.detail || run?.status || "no result"}` });
      onDrafted();
    } catch (e) {
      setMessage({ ok: false, text: (e as Error).message });
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="box lead-panel">
      <div style={{ display: "flex", alignItems: "center", gap: 12, marginBottom: 6 }}>
        <span className={`tier ${lead.tier}`}>{lead.tier ?? "-"}</span>
        <div className="row-main"><b>{lead.name}</b><span className="muted">{lead.real ? "Real dealer, from its public website" : "Invented demo dealer"}</span></div>
        <span className="pill" style={{ marginLeft: "auto" }}>{lead.stage.replace(/_/g, " ")}</span>
      </div>

      <Section title="Score">
        <div className="score-line">
          <span className="score-big">{lead.score ?? "-"}</span>
          <span>Tier {lead.tier ?? "-"}: {TIER_MEANING[lead.tier ?? ""] ?? "not scored yet"}<br />
            <span className="muted small">Based on {lead.scoring ? Math.round(lead.scoring.coverage * 100) : 0}% of the checks (the rest had no data, which never counts against a dealer).</span></span>
        </div>
        {lead.scoring?.disqualified ? <p className="notice bad">Ruled out: {lead.scoring.disqualified}</p> : null}
        <ul className="reasons" style={{ marginTop: 10 }}>
          {(lead.scoring?.reasons ?? []).map((r) => <li key={r.rule}><span>{r.rule}</span><b className="mono">{r.points > 0 ? "+" : ""}{r.points}</b></li>)}
          {!lead.scoring?.reasons.length ? <li><span className="muted">No points yet: the website has not been audited.</span></li> : null}
        </ul>
      </Section>

      <Section title="Dealer company">
        <dl className="kv">
          <dt>Name</dt><dd>{lead.name}</dd>
          <dt>Type</dt><dd>{lead.company_type ?? "car dealer"}{lead.group ? ` · part of ${lead.group}` : ""}</dd>
          <dt>Website</dt><dd><ExtLink href={lead.website} real={lead.real}>{lead.domain}</ExtLink></dd>
          {lead.tech.length ? (<><dt>Website runs on</dt><dd>{lead.tech.map((t) => t.name).join(", ")}</dd></>) : null}
          {lead.persona ? (<><dt>Who to write to</dt><dd>{lead.persona}</dd></>) : null}
        </dl>
      </Section>

      <Section title="Location">
        {place ? (
          <p style={{ margin: 0 }}>{place} · <ExtLink href={maps} real={lead.real}>Open in Google Maps</ExtLink></p>
        ) : <p className="muted" style={{ margin: 0 }}>No address found on the website.</p>}
      </Section>

      <Section title="How to contact">
        <dl className="kv">
          <dt>Email</dt>
          <dd>{lead.emails.length ? lead.emails.map((e, i) => <span key={e}>{i ? ", " : ""}{lead.real ? <a href={`mailto:${e}`}>{e}</a> : e}</span>) : <span className="muted">No company email on the website (it uses a contact form)</span>}</dd>
          <dt>Phone</dt><dd>{lead.phone ? (lead.real ? <a href={`tel:${lead.phone.replace(/[^\d+]/g, "")}`}>{lead.phone}</a> : lead.phone) : <span className="muted">Not found</span>}</dd>
          <dt>Website</dt><dd><ExtLink href={lead.website} real={lead.real}>{lead.website}</ExtLink></dd>
          <dt>LinkedIn</dt><dd>{lead.socials.linkedin ? <ExtLink href={lead.socials.linkedin} real={lead.real}>Company page</ExtLink> : <span className="muted">No LinkedIn link on the website</span>}</dd>
          {socials.filter(([k]) => k !== "linkedin").length ? (<><dt>Other pages</dt><dd>{socials.filter(([k]) => k !== "linkedin").map(([k, url], i) => <span key={k}>{i ? " · " : ""}<ExtLink href={url} real={lead.real}>{SOCIAL_NAMES[k] ?? k}</ExtLink></span>)}</dd></>) : null}
          {lead.careers_url ? (<><dt>Careers page</dt><dd><ExtLink href={lead.careers_url} real={lead.real}>Jobs</ExtLink></dd></>) : null}
        </dl>
        <p className="muted small" style={{ margin: 0 }}>Only company mailboxes are kept (info@, sales@...), never a person's address.</p>
      </Section>

      <Section title="Photos on its vehicle pages">
        {audit ? (
          <dl className="kv">
            <dt>Photos per car</dt><dd>{audit.avg_photos_per_vdp != null ? `${Math.round(audit.avg_photos_per_vdp)} on average` : "not measured"}{audit.vdps_sampled ? ` (from ${audit.vdps_sampled} vehicle pages checked)` : ""}</dd>
            <dt>Photo size</dt><dd>{audit.median_image_width ? `${audit.median_image_width}${audit.median_image_height ? ` × ${audit.median_image_height}` : ""} pixels (typical)` : "not measured"}{audit.median_image_width && audit.median_image_width < 1000 ? " · below 1000 px, looks soft on large screens" : ""}</dd>
            <dt>360° spin view</dt><dd>{yesNo(audit.has_360)}</dd>
            <dt>Video</dt><dd>{yesNo(audit.has_video)}</dd>
            <dt>Cars in stock</dt><dd>{lead.inventory ?? "not found"}{lead.inventory_urls[0] ? <> · <ExtLink href={lead.inventory_urls[0]} real={lead.real}>inventory page</ExtLink></> : null}</dd>
            {audit.sample_vdp_urls.length ? (<><dt>Vehicle pages checked</dt><dd>{audit.sample_vdp_urls.slice(0, 3).map((u, i) => <span key={u}>{i ? " · " : ""}<ExtLink href={u} real={lead.real}>car {i + 1}</ExtLink></span>)}</dd></>) : null}
          </dl>
          ) : null}
        {audit && lead.real ? (
          audit.sample_photo_urls.length ? (
            <>
              <p className="small" style={{ margin: "4px 0 8px" }}>Photos on its site ({audit.sample_photo_urls.length}), each opens the original image:</p>
              <div className="photo-grid">
                {audit.sample_photo_urls.map((u, i) => (
                  <a key={u} href={u} target="_blank" rel="noopener noreferrer" title={u}>
                    <img src={u} alt={`Vehicle photo ${i + 1} from ${lead.domain}`} loading="lazy" referrerPolicy="no-referrer"
                      onError={(e) => { (e.currentTarget as HTMLImageElement).style.display = "none"; }} />
                    <span>Photo {i + 1}</span>
                  </a>
                ))}
              </div>
            </>
          ) : <p className="muted small">No photo links: this site loads its gallery with JavaScript, so open a vehicle page above to see them.</p>
        ) : null}
        {!audit ? <p className="muted" style={{ margin: 0 }}>The vehicle pages have not been audited yet.</p> : null}
      </Section>

      {lead.prepared_email ? <PreparedEmailBox mail={lead.prepared_email} domain={lead.domain} to={lead.sending.to} /> : null}

      <Section title={lead.prepared_email ? "Write a new email now" : "Personalised email"}>
        <p style={{ margin: "0 0 8px" }}>Written from this dealer's own evidence above, checked by the fact check and a critic, then sent to you for approval.</p>
        <div className="strategy">
          <div><span className="pill blue">Outbound</span> <b>{lead.strategy.first_email.name}</b> <span className="muted">· {lead.strategy.first_email.framework}</span></div>
          <p className="small" style={{ margin: "6px 0 0" }}>{lead.strategy.first_email.why}</p>
          <ol className="sequence">
            {lead.strategy.sequence.map((s) => (
              <li key={s.step}><span className={`pill ${s.motion === "inbound" ? "green" : "blue"}`}>{s.motion}</span> Day {s.day}: <b>{s.name}</b> <span className="muted">· {s.goal}</span></li>
            ))}
          </ol>
        </div>
        <dl className="kv"><dt>Would go to</dt><dd>{lead.sending.to ?? <span className="muted">no company email, so it cannot be sent</span>}</dd></dl>
        <p className={`notice ${lead.sending.allowed ? "ok" : ""}`} style={{ marginTop: 0 }}>{lead.sending.note}</p>
        <div className="decision">
          <button className="btn blue" disabled={busy || !canDraft} onClick={draft}>{busy ? "Writing…" : "Write personalised email"}</button>
          <Link className="btn light" to="/app/automation">Automate this</Link>
        </div>
        {!canDraft ? <p className="muted small">{lead.stage === "disqualified" ? "This dealer is ruled out, so no email is written." : `Already ${lead.stage.replace(/_/g, " ")}: see its drafts below.`}</p> : null}
        {message ? <p className={`notice ${message.ok ? "ok" : "bad"}`} role="status">{message.text} {message.draft ? <Link to={`/app/approvals?draft=${message.draft}`}>Open draft</Link> : null}</p> : null}
        {lead.drafts.length ? (<ul className="evidence" style={{ marginTop: 10 }}>{lead.drafts.map((d) => <li key={d.id}><Link to={`/app/approvals?draft=${d.id}`}>#{d.id} {d.subject}</Link> <span className="muted">· {d.kind} · {d.status.replace(/_/g, " ")}</span></li>)}</ul>) : null}
      </Section>

      <Section title="Evidence (with sources)">
        <ol className="evidence">
          {lead.evidence.map((e) => <li key={e.id}>{e.fact} {lead.real ? <a href={e.source_url} target="_blank" rel="noopener noreferrer">source ↗</a> : <span className="muted small">(demo, no live page)</span>}</li>)}
        </ol>
      </Section>

      {lead.posts.length ? (<Section title="Website posts"><ul className="evidence">{lead.posts.map((p) => <li key={p.url}><ExtLink href={p.url} real={lead.real}>{p.title}</ExtLink>{p.signals.length ? <span className="pill green" style={{ marginLeft: 6 }}>{p.signals.join(", ")}</span> : null}</li>)}</ul></Section>) : null}
    </div>
  );
}
