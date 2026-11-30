import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api, type Job } from "../api";
import "./audit.css";

/** "Try it": runs a real website audit through the backend and shows its progress live. */
export function AuditBox() {
  const [tab, setTab] = useState<"audit" | "demo">("audit");
  const [url, setUrl] = useState("");
  const [job, setJob] = useState<Job | null>(null);
  const [error, setError] = useState<string | null>(null);
  const timer = useRef<number | null>(null);

  useEffect(() => () => { if (timer.current) window.clearInterval(timer.current); }, []);

  async function start(event: React.FormEvent) {
    event.preventDefault();
    setError(null);
    setJob(null);
    try {
      const { job: id } = await api.audit(url.trim());
      const poll = async () => {
        const state = await api.job(id);
        setJob(state);
        if (state.status !== "running" && timer.current) window.clearInterval(timer.current);
      };
      await poll();
      timer.current = window.setInterval(poll, 2000);
    } catch (e) {
      const message = (e as Error).message;
      setError(message === "sign in required" ? "Sign in on the platform page to run a live audit." : message);
    }
  }

  return (
    <div className="audit-box">
      <div className="audit-tabs" role="tablist">
        <button role="tab" aria-selected={tab === "audit"} className={tab === "audit" ? "on" : ""} onClick={() => setTab("audit")}>
          Audit a dealer site <span className="pill blue">Live</span>
        </button>
        <button role="tab" aria-selected={tab === "demo"} className={tab === "demo" ? "on" : ""} onClick={() => setTab("demo")}>
          Open the platform
        </button>
      </div>
      {tab === "audit" ? (
        <form className="audit-input" onSubmit={start}>
          <svg viewBox="0 0 24 24" aria-hidden><circle cx="12" cy="12" r="9" fill="none" stroke="currentColor" strokeWidth="1.6" /><path d="M3 12h18M12 3c3 3.5 3 14.5 0 18M12 3c-3 3.5-3 14.5 0 18" fill="none" stroke="currentColor" strokeWidth="1.4" /></svg>
          <input value={url} onChange={(e) => setUrl(e.target.value)} placeholder="A dealer's website, e.g. longmotors.com" aria-label="Dealer website" />
          <button className="btn blue" disabled={!url.trim() || job?.status === "running"} aria-label="Run audit">↵</button>
        </form>
      ) : (
        <div className="audit-input demo">
          <span>Leads, drafts waiting for approval, replies, alerts and the graph.</span>
          <Link className="btn blue" to="/app">Open →</Link>
        </div>
      )}
      {error ? <p className="audit-error">{error}</p> : null}
      {job ? <AuditProgress job={job} /> : null}
    </div>
  );
}

function AuditProgress({ job }: { job: Job }) {
  return (
    <div className="audit-progress">
      <div className="audit-head">
        <span className={`dot ${job.status}`} />
        <b>{job.target}</b>
        <span className="muted">{job.elapsed}s · {job.status === "running" ? `${job.pages_read} pages read` : job.status}</span>
      </div>
      <ol>
        {job.steps.map((step, i) => (
          <li key={i} className={i === job.steps.length - 1 && job.status === "running" ? "now" : "done"}>{step}</li>
        ))}
      </ol>
      {job.error ? <p className="audit-error">{job.error}</p> : null}
      {job.result ? (
        <div className="audit-result">
          <span className={`tier ${job.result.tier}`}>{job.result.tier ?? "-"}</span>
          <div>
            <b>Score {job.result.score ?? "-"}</b> · {job.result.pages} pages · {job.result.status}
            <ul>
              {job.result.reasons.map((r) => <li key={r.rule}>{r.rule}: {r.points > 0 ? "+" : ""}{r.points}</li>)}
            </ul>
          </div>
          <Link className="btn light" to={`/app/leads?domain=${encodeURIComponent(job.target)}`}>View lead</Link>
        </div>
      ) : null}
    </div>
  );
}
