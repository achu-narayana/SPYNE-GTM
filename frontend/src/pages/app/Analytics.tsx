import { api } from "../../api";
import { ChartCard, HBars, StackedDays, StatTile, VBars } from "../../components/Charts";
import { useData } from "../../hooks";
import { Empty, PageHead } from "./Shell";

const pct = (v: number | null) => (v === null ? "-" : `${Math.round(v * 100)}%`);
const EMAIL_SERIES = [
  { key: "outbound", label: "First emails" },
  { key: "followup", label: "Follow-ups" },
  { key: "reply", label: "Replies to dealers" },
];

export default function Analytics() {
  const result = useData(api.analytics);
  const a = result.data;
  if (result.error) return <Empty>{result.error}</Empty>;
  if (!a) return <Empty>Loading…</Empty>;
  const k = a.kpis;

  return (
    <>
      <PageHead title="Analytics">
        <button className="btn light" onClick={result.reload}>Refresh</button>
      </PageHead>
      <div className="stat-row">
        <StatTile label="Leads" value={String(k.leads)} note={`${k.tier_a} tier A · ${k.real_sites} real sites`} />
        <StatTile label="Positive reply rate" value={pct(k.positive_reply_rate)} note="Interested or question, per first email" />
        <StatTile label="Approved without edits" value={pct(k.unedited_approval_rate)} note="Human decisions only" />
        <StatTile label="Bounce rate" value={pct(k.bounce_rate)} note={`${k.emails_written} emails written, none sent for real`} />
      </div>

      <div className="charts-grid">
        <ChartCard title="Funnel" note="Leads reaching each step" table={{ head: ["Step", "Leads"], rows: a.funnel.map((f) => [f.stage, f.count]) }}>
          <HBars data={a.funnel.map((f, i) => ({
            label: f.stage, value: f.count,
            note: i > 0 && a.funnel[i - 1].count ? `${Math.round((100 * f.count) / a.funnel[i - 1].count)}% of ${a.funnel[i - 1].stage.toLowerCase()}` : undefined,
          }))} />
        </ChartCard>
        <ChartCard title="ICP score distribution" note="Rules-based scores, 0 to 100" table={{ head: ["Score", "Leads"], rows: a.score_bins.map((b) => [b.range, b.count]) }}>
          <VBars data={a.score_bins.map((b) => ({ label: b.range.split("-")[0], value: b.count }))} />
        </ChartCard>
        <ChartCard title="Leads by tier" table={{ head: ["Tier", "Leads"], rows: a.tiers.map((t) => [t.tier, t.count]) }}>
          <HBars data={a.tiers.map((t) => ({ label: `Tier ${t.tier}`, value: t.count }))} />
        </ChartCard>
        <ChartCard title="Replies by type" note="Rules first, then a model; flagged replies count as other" table={{ head: ["Type", "Replies"], rows: a.replies.map((r) => [r.label, r.count]) }}>
          {a.replies.length ? <HBars data={a.replies.map((r) => ({ label: r.label.replace(/_/g, " "), value: r.count }))} /> : <p className="muted">No replies yet.</p>}
        </ChartCard>
        <ChartCard title="Emails written per day" note="To the .eml outbox; nothing reaches a real inbox" table={{ head: ["Day", ...EMAIL_SERIES.map((s) => s.label)], rows: a.emails_per_day.map((d) => [d.day, d.outbound, d.followup, d.reply]) }}>
          {a.emails_per_day.length ? <StackedDays days={a.emails_per_day} series={EMAIL_SERIES} /> : <p className="muted">No emails yet.</p>}
        </ChartCard>
        <ChartCard title="Safety gate decisions" note="Written, or the first check that refused" table={{ head: ["Result", "Count"], rows: a.gate.map((g) => [g.check, g.count]) }}>
          {a.gate.length ? <HBars data={a.gate.map((g) => ({ label: g.check.replace(/_/g, " "), value: g.count }))} /> : <p className="muted">No gate decisions yet.</p>}
        </ChartCard>
        <ChartCard title="Model usage" note="Tokens per model, all time (free tiers)" table={{ head: ["Model", "Requests", "Tokens", "Failed"], rows: a.models.map((m) => [m.model, m.requests, m.tokens, m.failed]) }}>
          {a.models.length ? <HBars data={a.models.map((m) => ({ label: m.model.split("/").slice(-1)[0], value: m.tokens, note: `${m.requests} requests, ${m.failed} failed` }))} format={(v) => v.toLocaleString()} /> : <p className="muted">No model calls yet.</p>}
        </ChartCard>
        <ChartCard title="Drafts by writer" table={{ head: ["Writer", "Drafts"], rows: a.writers.map((w) => [w.writer, w.count]) }}>
          {a.writers.length ? <HBars data={a.writers.map((w) => ({ label: w.writer.split("/").slice(-1)[0], value: w.count }))} /> : <p className="muted">No drafts yet.</p>}
        </ChartCard>
      </div>
    </>
  );
}
