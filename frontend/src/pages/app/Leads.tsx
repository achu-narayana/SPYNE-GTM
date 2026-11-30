import { useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { api, type LeadDetail } from "../../api";
import { useData } from "../../hooks";
import { Empty, PageHead } from "./Shell";

const TIERS = ["All", "A", "B", "C", "D"] as const;

export default function Leads() {
  const leads = useData(api.leads);
  const [params, setParams] = useSearchParams();
  const [tier, setTier] = useState<(typeof TIERS)[number]>("All");
  const [query, setQuery] = useState("");
  const [realOnly, setRealOnly] = useState(false);
  const selected = params.get("domain");
  const [detail, setDetail] = useState<LeadDetail | null>(null);

  useEffect(() => {
    if (!selected) { setDetail(null); return; }
    api.lead(selected).then(setDetail).catch(() => setDetail(null));
  }, [selected]);

  const rows = useMemo(() => (leads.data ?? [])
    .filter((l) => tier === "All" || l.tier === tier)
    .filter((l) => !realOnly || l.real)
    .filter((l) => `${l.name} ${l.domain}`.toLowerCase().includes(query.toLowerCase()))
    .sort((a, b) => (b.score ?? -1) - (a.score ?? -1)), [leads.data, tier, query, realOnly]);

  return (
    <>
      <PageHead title="Leads">
        <input style={{ width: 240 }} placeholder="Search dealers" value={query} onChange={(e) => setQuery(e.target.value)} />
        <div className="filters">
          {TIERS.map((t) => <button key={t} className={tier === t ? "on" : ""} onClick={() => setTier(t)}>{t === "All" ? "All tiers" : `Tier ${t}`}</button>)}
          <button className={realOnly ? "on" : ""} onClick={() => setRealOnly(!realOnly)}>Real sites only</button>
        </div>
      </PageHead>
      {leads.error ? <Empty>{leads.error}</Empty> : null}
      <div className="grid-2">
        <div className="box" style={{ padding: 8 }}>
          <table>
            <thead><tr><th>Tier</th><th>Dealer</th><th>Score</th><th>Stage</th><th>Photos/car</th><th>Stock</th></tr></thead>
            <tbody>
              {rows.map((l) => (
                <tr key={l.domain} className={`clickable ${selected === l.domain ? "selected" : ""}`} onClick={() => setParams({ domain: l.domain })}>
                  <td><span className={`tier ${l.tier}`}>{l.tier ?? "-"}</span></td>
                  <td>
                    <b style={{ fontWeight: 500 }}>{l.name}</b>{l.real ? <span className="pill blue" style={{ marginLeft: 8 }}>real</span> : null}
                    <div className="muted" style={{ fontSize: 12 }}>{l.domain}{l.group ? ` · ${l.group}` : ""}{l.vendors.length ? ` · uses ${l.vendors.join(", ")}` : ""}</div>
                  </td>
                  <td className="mono">{l.score ?? "-"}</td>
                  <td>{l.stage.replace(/_/g, " ")}</td>
                  <td className="mono">{l.photos ?? "-"}</td>
                  <td className="mono">{l.inventory ?? "-"}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {!rows.length && !leads.loading ? <Empty>No leads match.</Empty> : null}
        </div>
        <div className="sticky">{detail ? <LeadPanel lead={detail} /> : <Empty>Choose a dealer to see why it scored as it did.</Empty>}</div>
      </div>
    </>
  );
}

function LeadPanel({ lead }: { lead: LeadDetail }) {
  const loc = lead.locations[0];
  return (
    <div className="box">
      <div style={{ display: "flex", alignItems: "center", gap: 12, marginBottom: 14 }}>
        <span className={`tier ${lead.tier}`}>{lead.tier ?? "-"}</span>
        <div className="row-main"><b>{lead.name}</b><span className="muted">{lead.domain}</span></div>
        <span className="pill" style={{ marginLeft: "auto" }}>{lead.stage.replace(/_/g, " ")}</span>
      </div>
      <dl className="kv">
        <dt>Score</dt><dd>{lead.score ?? "-"} (coverage {lead.scoring ? Math.round(lead.scoring.coverage * 100) : 0}%)</dd>
        {loc ? (<><dt>Location</dt><dd>{[loc.city, loc.region, loc.country].filter(Boolean).join(", ")}</dd></>) : null}
        {lead.phone ? (<><dt>Phone</dt><dd>{lead.phone}</dd></>) : null}
        {lead.emails.length ? (<><dt>Mailbox</dt><dd>{lead.emails.join(", ")}</dd></>) : null}
        {lead.persona ? (<><dt>Audience</dt><dd>{lead.persona}</dd></>) : null}
        {lead.group ? (<><dt>Group</dt><dd>{lead.group}</dd></>) : null}
        {lead.tech.length ? (<><dt>Technology</dt><dd>{lead.tech.map((t) => t.name).join(", ")}</dd></>) : null}
      </dl>
      {lead.scoring?.disqualified ? <p className="notice bad">Ruled out: {lead.scoring.disqualified}</p> : null}
      {lead.scoring?.flags.length ? <p className="notice bad">Flagged text: {lead.scoring.flags.join("; ")}</p> : null}
      <h3 style={{ marginTop: 16 }}>Why this score</h3>
      <ul className="reasons">
        {(lead.scoring?.reasons ?? []).map((r) => <li key={r.rule}><span>{r.rule}</span><b className="mono">{r.points > 0 ? "+" : ""}{r.points}</b></li>)}
        {!lead.scoring?.reasons.length ? <li><span className="muted">No points yet: audit the site to collect evidence.</span></li> : null}
      </ul>
      <h3 style={{ marginTop: 16 }}>Evidence</h3>
      <ol className="evidence">
        {lead.evidence.map((e) => <li key={e.id}>{e.fact} <a href={e.source_url} target="_blank" rel="noopener noreferrer">source</a></li>)}
      </ol>
      {lead.posts.length ? (<><h3 style={{ marginTop: 16 }}>Website posts</h3><ul className="evidence">{lead.posts.map((p) => <li key={p.url}>{p.title}{p.signals.length ? <span className="pill green" style={{ marginLeft: 6 }}>{p.signals.join(", ")}</span> : null}</li>)}</ul></>) : null}
      {lead.drafts.length ? (<><h3 style={{ marginTop: 16 }}>Drafts</h3><ul className="evidence">{lead.drafts.map((d) => <li key={d.id}>#{d.id} {d.kind} · {d.status} · {d.subject}</li>)}</ul></>) : null}
    </div>
  );
}
