import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../../api";
import { useData } from "../../hooks";
import { Empty, PageHead } from "./Shell";

const STAGES = ["scored", "awaiting_approval", "sent", "replied", "interested", "meeting", "not_interested", "unsubscribed", "bounced", "drafted", "disqualified"];

export default function Overview() {
  const summary = useData(api.summary);
  const [running, setRunning] = useState(false);
  const [message, setMessage] = useState<string | null>(null);

  async function runCampaign() {
    setRunning(true);
    setMessage(null);
    try {
      const runs = await api.campaign({ tiers: ["A", "B"], limit: 5, model: "auto" });
      const waiting = runs.filter((r) => r.status === "awaiting_approval").length;
      setMessage(`${runs.length} leads processed, ${waiting} drafts waiting for approval.`);
      summary.reload();
    } catch (e) {
      setMessage((e as Error).message);
    } finally {
      setRunning(false);
    }
  }

  const s = summary.data;
  if (summary.error) return <Empty>{summary.error}</Empty>;
  if (!s) return <Empty>Loading…</Empty>;
  const stageMax = Math.max(1, ...Object.values(s.leads_by_stage));
  const waiting = s.drafts_by_status.awaiting_approval ?? 0;
  const replies = Object.values(s.replies_by_label).reduce((a, b) => a + b, 0);

  return (
    <>
      <PageHead title="Pipeline">
        <button className="btn blue" onClick={runCampaign} disabled={running}>{running ? "Drafting…" : "Draft for top leads"}</button>
        <Link className="btn light" to="/app/approvals">Review {waiting} drafts</Link>
      </PageHead>
      {message ? <p className="notice">{message}</p> : null}
      <div className="grid-3" style={{ marginBottom: 20 }}>
        <div className="kpi green"><span className="v">{s.leads_by_tier.A ?? 0}</span><span className="l">tier-A dealers</span></div>
        <div className="kpi lavender"><span className="v">{waiting}</span><span className="l">drafts waiting for you</span></div>
        <div className="kpi grey"><span className="v">{s.emails_written}</span><span className="l">emails written to the outbox (not sent)</span></div>
      </div>
      <div className="grid-2">
        <div className="box">
          <h3>Leads by stage</h3>
          <div className="funnel">
            {STAGES.filter((st) => s.leads_by_stage[st]).map((st) => (
              <div key={st} className="funnel-row">
                <span>{st.replace(/_/g, " ")}</span>
                <span className="funnel-bar"><i style={{ width: `${(100 * s.leads_by_stage[st]) / stageMax}%` }} /></span>
                <span className="mono">{s.leads_by_stage[st]}</span>
              </div>
            ))}
          </div>
        </div>
        <div className="box soft">
          <h3>Replies ({replies})</h3>
          {Object.entries(s.replies_by_label).map(([k, v]) => (
            <div key={k} className="funnel-row"><span>{k.replace(/_/g, " ")}</span><span /><span className="mono">{v}</span></div>
          ))}
          <h3 style={{ marginTop: 20 }}>Auto-send</h3>
          <p>Level {s.autonomy.level}. {s.autonomy.eligible ? "Eligible to unlock." : "Locked:"}</p>
          <ul className="evidence">{s.autonomy.missing.map((m) => <li key={m}>{m}</li>)}</ul>
          <p className="muted small">Writers: {Object.entries(s.drafts_by_writer).map(([w, n]) => `${w} (${n})`).join(", ") || "none yet"}</p>
          {Object.keys(s.gate_refusals).length ? <p className="muted small">Gate refusals: {JSON.stringify(s.gate_refusals)}</p> : null}
        </div>
      </div>
    </>
  );
}
