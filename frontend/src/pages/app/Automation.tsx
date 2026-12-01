import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api, type AutomationSettings, type Job } from "../../api";
import { useData } from "../../hooks";
import { Empty, PageHead } from "./Shell";

const STEPS = [
  ["Pick dealers", "The top-scoring dealers in your chosen tiers that have not been contacted. One showroom per dealer group."],
  ["Research", "Each dealer's own evidence: photos per car, photo size, 360 and video, stock, hiring posts, website platform."],
  ["Choose a strategy", "Code picks the playbook from the evidence: a hiring post or growth (trigger), an existing vendor (work alongside it), missing 360 or video, or few or small photos (problem, agitate, solve)."],
  ["Write", "An AI writer (Groq, with Gemini as backup) writes it: opens on that trigger, says why it matters, offers the fix, and ends with a value-first offer (a free sample of their own listing) instead of asking for a meeting."],
  ["Check", "A fact check rejects any number or claim without a source; a second AI critic blocks weak or pushy emails."],
  ["Approve", "You approve, edit or reject it in Approvals. Auto-send unlocks only after 30 good decisions."],
  ["Send and nurture", "The safety gate sends it (demo: invented dealers only). Day 3: a new insight and a free checklist (inbound nurture). Day 7: a polite close with a self-serve booking link. Interested replies get the booking link."],
] as const;

function when(seconds: number) {
  return new Date(seconds * 1000).toLocaleString();
}

export default function Automation() {
  const state = useData(api.automation);
  const [form, setForm] = useState<AutomationSettings | null>(null);
  const [saved, setSaved] = useState<string | null>(null);
  const [job, setJob] = useState<Job | null>(null);
  const [error, setError] = useState<string | null>(null);
  const timer = useRef<number | null>(null);

  useEffect(() => { if (state.data && !form) setForm(state.data.settings); }, [state.data, form]);
  useEffect(() => () => { if (timer.current) window.clearInterval(timer.current); }, []);

  if (state.error) return <Empty>{state.error}</Empty>;
  const s = state.data;
  if (!s || !form) return <Empty>Loading…</Empty>;

  async function save(next: AutomationSettings) {
    setForm(next);
    setSaved(null);
    try {
      await api.saveAutomation(next);
      setSaved(next.enabled ? "Saved. The autopilot runs once a day while the server is awake." : "Saved. The autopilot is off.");
      state.reload();
    } catch (e) {
      setSaved((e as Error).message);
    }
  }

  async function runNow() {
    setError(null);
    try {
      const { job: id } = await api.runAutomation();
      const poll = async () => {
        const current = await api.job(id);
        setJob(current);
        if (current.status !== "running") {
          if (timer.current) window.clearInterval(timer.current);
          state.reload();
        }
      };
      await poll();
      timer.current = window.setInterval(poll, 3000);
    } catch (e) {
      setError((e as Error).message);
    }
  }

  const toggleTier = (t: "A" | "B" | "C") => {
    const tiers = form.tiers.includes(t) ? form.tiers.filter((x) => x !== t) : [...form.tiers, t];
    if (tiers.length) save({ ...form, tiers });
  };
  const running = job?.status === "running" || Boolean(s.running_job);

  return (
    <>
      <PageHead title="Email automation" />
      <p className="muted" style={{ maxWidth: 760, marginTop: 0 }}>
        The autopilot writes a personalised first email for each top dealer every day, then follow-ups on days {s.followup_days.join(" and ")}.
        Every email waits for your approval. Sender: {s.sender.name}, {s.sender.company} (a labelled demo preview: not sent by Spyne, test copies only to your inboxes).
      </p>

      <div className="grid-3">
        <div className={`kpi ${form.enabled ? "green" : "grey"}`}>
          <span className="l">Autopilot</span>
          <span className="v">{form.enabled ? "On" : "Off"}</span>
          <div className="switch">
            <button className={`toggle ${form.enabled ? "on" : ""}`} aria-pressed={form.enabled} aria-label="Autopilot on or off"
              onClick={() => save({ ...form, enabled: !form.enabled })} />
            <span>{form.enabled ? (s.next_due ? `Next run after ${when(s.next_due)}` : "First run within 5 minutes") : "Switch on to run daily"}</span>
          </div>
        </div>
        <div className="kpi lavender">
          <span className="l">Who gets an email</span>
          <div className="filters" style={{ marginTop: 6 }}>
            {(["A", "B", "C"] as const).map((t) => <button key={t} className={form.tiers.includes(t) ? "on" : ""} onClick={() => toggleTier(t)}>Tier {t}</button>)}
          </div>
          <label style={{ marginTop: 8 }}>Up to{" "}
            <input type="number" min={1} max={30} value={form.daily_limit} style={{ width: 70 }}
              onChange={(e) => setForm({ ...form, daily_limit: Math.max(1, Math.min(30, Number(e.target.value) || 1)) })}
              onBlur={() => save(form)} /> dealers a day
          </label>
        </div>
        <div className="kpi grey">
          <span className="l">Follow-ups</span>
          <div className="switch">
            <button className={`toggle ${form.followups ? "on" : ""}`} aria-pressed={form.followups} aria-label="Follow-ups on or off"
              onClick={() => save({ ...form, followups: !form.followups })} />
            <span>{form.followups ? `On: days ${s.followup_days.join(" and ")} after the first email, if no reply` : "Off"}</span>
          </div>
          <span className="small">New dealer research: {s.research ? "on" : "off on this server (no browser)"}</span>
        </div>
      </div>
      {saved ? <p className="notice ok" role="status">{saved}</p> : null}

      <div className="grid-2" style={{ marginTop: 20 }}>
        <div className="box">
          <h3>How each email is made</h3>
          <ol className="steps">
            {STEPS.map(([title, text]) => <li key={title}><b>{title}.</b> {text}</li>)}
          </ol>
          <p className="notice" style={{ marginTop: 12 }}>Demo safety: real dealers' emails are written and checked but never sent; only invented .test dealers pass the safety gate, into the outbox.</p>
        </div>
        <div className="box">
          <h3>Run it now</h3>
          <p className="muted" style={{ marginTop: 0 }}>Runs the same routine immediately with the settings above. It takes about 10–30 seconds per dealer.</p>
          <div className="decision">
            <button className="btn blue" disabled={running} onClick={runNow}>{running ? "Running…" : "Run autopilot now"}</button>
            <Link className="btn light" to="/app/approvals">Review drafts</Link>
          </div>
          {error ? <p className="notice bad">{error}</p> : null}
          {job ? (
            <div style={{ marginTop: 12 }}>
              <ol className="evidence">{job.steps.map((step, i) => <li key={i}>{step}</li>)}</ol>
              {job.error ? <p className="notice bad">{job.error}</p> : null}
            </div>
          ) : null}
          <h3 style={{ marginTop: 18 }}>Last run</h3>
          {s.last_run ? (
            <dl className="kv">
              <dt>When</dt><dd>{when(s.last_run.at)} ({s.last_run.trigger === "schedule" ? "scheduled" : "run by hand"}, {s.last_run.seconds}s)</dd>
              <dt>First emails</dt><dd>{Object.entries(s.last_run.first_emails).map(([k, v]) => `${v} ${k.replace(/_/g, " ")}`).join(", ") || "none needed"}</dd>
              <dt>Follow-ups</dt><dd>{s.last_run.followups}</dd>
              <dt>Waiting for you</dt><dd>{s.last_run.waiting_for_approval} drafts</dd>
            </dl>
          ) : <p className="muted">Not run yet.</p>}
        </div>
      </div>
    </>
  );
}
