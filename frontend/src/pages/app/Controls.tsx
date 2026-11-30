import { api } from "../../api";
import { useData } from "../../hooks";
import { Empty, PageHead } from "./Shell";

export default function Controls() {
  const controls = useData(api.controls);
  const c = controls.data;
  if (controls.error) return <Empty>{controls.error}</Empty>;
  if (!c) return <Empty>Loading…</Empty>;
  const killed = Boolean(c.kill_switch);
  return (
    <>
      <PageHead title="Controls" />
      <div className="grid-3">
        <div className={`kpi ${killed ? "pink" : "green"}`}>
          <span className="l">Kill switch</span>
          <span className="v">{killed ? "Stopped" : "Running"}</span>
          <div className="switch">
            <button className={`toggle ${killed ? "on" : ""}`} aria-pressed={killed} aria-label="Kill switch"
              onClick={() => api.kill(!killed).then(controls.reload)} />
            <span>{killed ? c.kill_switch : "Nothing stops sending except the gate"}</span>
          </div>
        </div>
        <div className="kpi lavender">
          <span className="l">Auto-send</span>
          <span className="v">Level {c.autonomy.level}</span>
          <span>{c.autonomy.eligible ? "Targets met. Unlock with gtm autonomy unlock." : "Earned, not switched on:"}</span>
          <ul className="evidence">{c.autonomy.missing.map((m) => <li key={m}>{m}</li>)}</ul>
        </div>
        <div className="kpi grey">
          <span className="l">Limits and sender</span>
          <span className="v">{c.limits.per_day}/day</span>
          <span>One first email per company per {c.limits.per_domain_days} days. Sender: {c.sender.name}, {c.sender.company}.</span>
        </div>
      </div>
      {c.experiment ? (
        <div className="box" style={{ marginTop: 20 }}>
          <h3>Subject-line test</h3>
          <p className="muted">{c.experiment.winner ? `Winner kept: ${c.experiment.winner}. ` : ""}{c.experiment.reason}</p>
          <table>
            <thead><tr><th>Variant</th><th>Subject</th><th>Sent</th><th>Positive replies</th><th>Rate</th></tr></thead>
            <tbody>
              {c.experiment.variants.map((v) => (
                <tr key={v.variant}><td>{v.variant}</td><td>{v.subject}</td><td className="mono">{v.sent}</td><td className="mono">{v.positive}</td><td className="mono">{(v.rate * 100).toFixed(0)}%</td></tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
    </>
  );
}
