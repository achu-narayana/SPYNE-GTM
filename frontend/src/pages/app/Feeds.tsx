import { api } from "../../api";
import { useData } from "../../hooks";
import { Empty, PageHead } from "./Shell";

const TONE: Record<string, string> = { interested: "green", question: "blue", unsubscribe: "red", bounce: "red", other: "amber" };

export function Replies() {
  const replies = useData(api.replies);
  return (
    <>
      <PageHead title="Replies" />
      <div className="list">
        {(replies.data ?? []).map((r) => (
          <div key={r.id} className="list-item" style={{ alignItems: "flex-start" }}>
            <span className={`pill ${TONE[r.label] ?? ""}`}>{r.label.replace(/_/g, " ")}</span>
            <span className="grow">
              <b style={{ fontWeight: 500 }}>{r.domain ?? "unmatched"}</b>
              <span style={{ whiteSpace: "normal" }}>{r.text || "(empty)"}</span>
              <span>Decided by {r.by}{r.flags.length ? ` · flagged: ${r.flags.join("; ")}` : ""}</span>
            </span>
          </div>
        ))}
        {replies.data && !replies.data.length ? <Empty>No replies yet. Process an inbox with <code>gtm inbox ingest</code>.</Empty> : null}
      </div>
    </>
  );
}

export function Alerts() {
  const alerts = useData(api.alerts);
  return (
    <>
      <PageHead title="Alerts">
        <button className="btn light" onClick={() => api.readAlerts().then(alerts.reload)}>Mark all read</button>
      </PageHead>
      <div className="list">
        {(alerts.data ?? []).map((a) => (
          <div key={a.id} className="list-item" style={{ alignItems: "flex-start" }}>
            <span className={`pill ${a.kind === "tier_change" ? "green" : "blue"}`}>{a.kind.replace(/_/g, " ")}</span>
            <span className="grow">
              <b style={{ fontWeight: 500 }}>{!a.read ? "● " : ""}{a.title}</b>
              <span>{a.domain} · {new Date(a.at * 1000).toLocaleString()}</span>
              <span style={{ whiteSpace: "pre-line" }}>{a.detail}</span>
            </span>
          </div>
        ))}
        {alerts.data && !alerts.data.length ? <Empty>No alerts yet. Run <code>gtm watch run</code> to check lead websites for new posts.</Empty> : null}
      </div>
    </>
  );
}
