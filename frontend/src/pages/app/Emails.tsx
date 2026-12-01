import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { api, type EmailRow } from "../../api";
import { useData } from "../../hooks";
import { PreparedEmailBox } from "./Leads";
import { Empty, PageHead } from "./Shell";

/** Every dealer's personalised email, written ahead of time from its own evidence. */
export default function Emails() {
  const emails = useData(api.emails);
  const [query, setQuery] = useState("");
  const [strategy, setStrategy] = useState("All");
  const [selected, setSelected] = useState<string | null>(null);

  const strategies = useMemo(() => ["All", ...new Set((emails.data ?? []).map((m) => m.strategy))], [emails.data]);
  const rows = useMemo(() => (emails.data ?? [])
    .filter((m) => strategy === "All" || m.strategy === strategy)
    .filter((m) => `${m.name} ${m.domain} ${m.subject}`.toLowerCase().includes(query.toLowerCase())), [emails.data, strategy, query]);
  const current: EmailRow | undefined = rows.find((m) => m.domain === selected) ?? rows[0];
  const models = (emails.data ?? []).filter((m) => !m.writer.startsWith("template")).length;

  return (
    <>
      <PageHead title="Emails">
        <input style={{ width: 240 }} placeholder="Search dealer or subject" value={query} onChange={(e) => setQuery(e.target.value)} />
        <div className="filters">
          {strategies.map((s) => <button key={s} className={strategy === s ? "on" : ""} onClick={() => setStrategy(s)}>{s === "All" ? "All strategies" : s}</button>)}
        </div>
      </PageHead>
      {emails.error ? <Empty>{emails.error}</Empty> : null}
      <p className="muted small" style={{ margin: "0 0 12px" }}>
        {emails.data ? `${emails.data.length} personalised emails, ${models} written by an AI model and the rest by the strategy template. ` : ""}
        Each one uses only that dealer's evidence and statements from Spyne's website. Nothing is sent to dealers; test copies go to your own inboxes.
      </p>
      <div className="grid-2">
        <div className="list">
          {rows.map((m) => (
            <button key={m.domain} className={`list-item ${current?.domain === m.domain ? "on" : ""}`} onClick={() => setSelected(m.domain)}>
              <span className={`tier ${m.tier}`}>{m.tier ?? "-"}</span>
              <span className="grow"><b style={{ fontWeight: 500 }}>{m.subject}</b><span>{m.name} · {m.strategy}</span></span>
              <span className="pill">{m.real ? "real" : "demo"}</span>
            </button>
          ))}
          {emails.data && !rows.length ? <Empty>No emails match.</Empty> : null}
        </div>
        <div className="sticky">
          {current ? (
            <div className="box lead-panel">
              <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                <b>{current.name}</b>
                <Link className="btn light" style={{ marginLeft: "auto" }} to={`/app/leads?domain=${encodeURIComponent(current.domain)}`}>Open lead</Link>
              </div>
              <p className="small muted" style={{ margin: "6px 0 0" }}>{current.why}</p>
              <PreparedEmailBox mail={current} domain={current.domain} to={current.to} />
            </div>
          ) : <Empty>{emails.loading ? "Loading…" : "No prepared emails yet."}</Empty>}
        </div>
      </div>
    </>
  );
}
