import { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { api, type DraftDetail } from "../../api";
import { useData } from "../../hooks";
import { Empty, PageHead } from "./Shell";

const STATUSES = ["awaiting_approval", "sent", "rejected", "all"] as const;

export default function Approvals() {
  const [params] = useSearchParams();
  const wanted = Number(params.get("draft")) || null;
  const [status, setStatus] = useState<(typeof STATUSES)[number]>(wanted ? "all" : "awaiting_approval");
  const drafts = useData(() => api.drafts(status === "all" ? undefined : status), [status]);
  const [selected, setSelected] = useState<number | null>(wanted);
  const [draft, setDraft] = useState<DraftDetail | null>(null);
  const [notice, setNotice] = useState<{ ok: boolean; text: string } | null>(null);

  useEffect(() => {
    const first = (wanted && drafts.data?.some((d) => d.id === wanted) ? wanted : drafts.data?.[0]?.id) ?? null;
    setSelected((current) => (drafts.data?.some((d) => d.id === current) ? current : first));
  }, [drafts.data]);
  useEffect(() => {
    if (selected === null) { setDraft(null); return; }
    api.draft(selected).then(setDraft).catch(() => setDraft(null));
  }, [selected]);

  return (
    <>
      <PageHead title="Approvals">
        <div className="filters">
          {STATUSES.map((s) => <button key={s} className={status === s ? "on" : ""} onClick={() => setStatus(s)}>{s.replace(/_/g, " ")}</button>)}
        </div>
      </PageHead>
      {notice ? <p className={`notice ${notice.ok ? "ok" : "bad"}`} role="status" style={{ marginBottom: 16 }}>{notice.text}</p> : null}
      <div className="grid-2">
        <div className="list">
          {(drafts.data ?? []).map((d) => (
            <button key={d.id} className={`list-item ${selected === d.id ? "on" : ""}`} onClick={() => { setSelected(d.id); setNotice(null); }}>
              <span className="pill">{d.kind}{d.step > 1 ? ` ${d.step}` : ""}</span>
              <span className="grow"><b style={{ fontWeight: 500 }}>{d.subject}</b><span>{d.domain} · {d.writer}</span></span>
              <span className="pill">{d.status.replace(/_/g, " ")}</span>
            </button>
          ))}
          {drafts.data && !drafts.data.length ? <Empty>Nothing here. Run a campaign from the Overview.</Empty> : null}
        </div>
        <div className="sticky">
          {draft ? <DraftPanel draft={draft} onDone={(n) => { setNotice(n); drafts.reload(); }} /> : <Empty>Select a draft.</Empty>}
        </div>
      </div>
    </>
  );
}

function DraftPanel({ draft, onDone }: { draft: DraftDetail; onDone: (n: { ok: boolean; text: string }) => void }) {
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const waiting = draft.status === "awaiting_approval";

  useEffect(() => {
    setEditing(false);
    setText(JSON.stringify({ subject: draft.subject, sentences: draft.sentences.map(({ text: t, is_courtesy, evidence_ids, claim_id }) => ({ text: t, is_courtesy, evidence_ids, claim_id })) }, null, 2));
  }, [draft.id]);

  async function act(decision: "approved" | "rejected" | "edited", factual = false) {
    setBusy(true);
    try {
      const content = decision === "edited" ? JSON.parse(text) : undefined;
      const result = await api.decide(draft.id, { decision, reason, factual, content });
      const preview = result.status === "refused:demo_domain";
      const ok = result.status === "sent" || preview || (decision === "rejected" && result.status === "rejected");
      const outcome = result.status === "sent"
        ? "Passed the safety gate and written to the outbox."
        : preview
          ? "Approved. This is a real dealer, so the demo keeps the email as a preview and sends nothing."
          : `Result: ${result.status}${result.detail ? ` (${result.detail})` : ""}`;
      onDone({ ok, text: outcome });
    } catch (e) {
      onDone({ ok: false, text: (e as Error).message });
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="box">
      <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 6 }}>
        <span className="muted">To</span><b>{draft.domain}</b>
        <span className="pill" style={{ marginLeft: "auto" }}>{draft.status.replace(/_/g, " ")}</span>
      </div>
      <h3>{draft.subject}</h3>
      {draft.strategy ? (
        <p className="small" style={{ margin: "0 0 10px" }}>
          <span className={`pill ${draft.strategy.motion === "inbound" ? "green" : "blue"}`}>{draft.strategy.motion}</span>{" "}
          <b>{draft.strategy.playbook ?? draft.strategy.name}</b>{draft.strategy.framework ? <span className="muted"> · {draft.strategy.framework}</span> : <span className="muted"> · {draft.strategy.goal}</span>}
          {draft.strategy.why ? <><br /><span className="muted">{draft.strategy.why}</span></> : null}
        </p>
      ) : null}
      {editing ? (
        <textarea className="editor" value={text} onChange={(e) => setText(e.target.value)} aria-label="Edit draft as JSON" />
      ) : (
        draft.sentences.map((s, i) => (
          <div key={i} className={`sentence ${s.is_courtesy ? "" : "fact"}`}>
            {s.text}
            {s.sources.length ? <div className="srcs">{s.sources.map((src) => <span key={src.id} className="chip" title={src.url ?? "approved claim"}><b>{src.id}</b> {src.fact}</span>)}</div> : null}
          </div>
        ))
      )}
      <p className={`notice ${draft.fact_check.length ? "bad" : "ok"}`}>
        {draft.fact_check.length ? `Fact check: ${draft.fact_check.join("; ")}` : "Fact check passed: every fact cites evidence or an approved claim."}
      </p>
      {draft.critic ? <p className="notice">Critic ({draft.critic.model ?? "none"}): {draft.critic.verdict}{draft.critic.problems.length ? ` – ${draft.critic.problems.join("; ")}` : ""}</p> : null}
      <p className="muted small">Writer: {draft.writer}. A CAN-SPAM footer and unsubscribe header are added by code when it is written.</p>
      {waiting ? (
        <>
          <input style={{ marginTop: 12 }} placeholder="Reason (for rejections or edits)" value={reason} onChange={(e) => setReason(e.target.value)} />
          <div className="decision">
            {editing ? (
              <>
                <button className="btn blue" disabled={busy} onClick={() => act("edited")}>Save edit and send</button>
                <button className="btn light" onClick={() => setEditing(false)}>Cancel</button>
              </>
            ) : (
              <>
                <button className="btn blue" disabled={busy} onClick={() => act("approved")}>Approve</button>
                <button className="btn light" disabled={busy} onClick={() => setEditing(true)}>Edit</button>
                <button className="btn light" disabled={busy} onClick={() => act("rejected")}>Reject</button>
                <button className="btn light" disabled={busy} onClick={() => act("rejected", true)}>Reject: untrue</button>
              </>
            )}
          </div>
        </>
      ) : null}
    </div>
  );
}
