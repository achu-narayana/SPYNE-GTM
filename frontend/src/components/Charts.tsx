import { useState } from "react";
import "./charts.css";

/* Small SVG chart kit following the data-viz method: one axis, thin marks with rounded data
   ends on a baseline, 2px surface gaps, recessive grid, hover tooltips, a legend for 2+ series,
   and a table view for every chart. Colours are fixed per series, never by rank. */

export const SERIES = ["var(--series-1)", "var(--series-2)", "var(--series-3)"] as const;

interface Tip { x: number; y: number; text: string }

function useTip() {
  const [tip, setTip] = useState<Tip | null>(null);
  const show = (event: React.MouseEvent, text: string) => {
    const box = (event.currentTarget as Element).closest(".chart")!.getBoundingClientRect();
    setTip({ x: event.clientX - box.left, y: event.clientY - box.top, text });
  };
  return { tip, show, hide: () => setTip(null) };
}

function TipBox({ tip }: { tip: Tip | null }) {
  return tip ? <div className="chart-tip" style={{ left: tip.x + 12, top: tip.y - 8 }}>{tip.text}</div> : null;
}

export function ChartCard({ title, note, table, children }: {
  title: string; note?: string; table: { head: string[]; rows: (string | number)[][] }; children: React.ReactNode;
}) {
  const [asTable, setAsTable] = useState(false);
  return (
    <div className="chart-card">
      <div className="chart-head">
        <div><h3>{title}</h3>{note ? <p className="muted small">{note}</p> : null}</div>
        <button className="btn ghost" onClick={() => setAsTable(!asTable)}>{asTable ? "Chart" : "Table"}</button>
      </div>
      {asTable ? (
        <table>
          <thead><tr>{table.head.map((h) => <th key={h}>{h}</th>)}</tr></thead>
          <tbody>{table.rows.map((r, i) => <tr key={i}>{r.map((c, j) => <td key={j} className={typeof c === "number" ? "mono" : ""}>{c}</td>)}</tr>)}</tbody>
        </table>
      ) : children}
    </div>
  );
}

/** Horizontal bars for one series: label column, bar, value label at the end. */
export function HBars({ data, format = (v) => String(v) }: { data: { label: string; value: number; note?: string }[]; format?: (v: number) => string }) {
  const { tip, show, hide } = useTip();
  const max = Math.max(1, ...data.map((d) => d.value));
  const row = 30;
  const labelW = 150;
  const width = 560;
  const barW = width - labelW - 60;
  return (
    <div className="chart">
      <svg viewBox={`0 0 ${width} ${data.length * row}`} role="img" aria-label="Bar chart">
        {data.map((d, i) => {
          const w = Math.max(d.value > 0 ? 4 : 0, (barW * d.value) / max);
          const y = i * row;
          return (
            <g key={d.label} onMouseMove={(e) => show(e, `${d.label}: ${format(d.value)}${d.note ? ` (${d.note})` : ""}`)} onMouseLeave={hide}>
              <rect x={0} y={y} width={width} height={row} fill="transparent" />
              <text x={labelW - 10} y={y + row / 2 + 4} textAnchor="end" className="axis-label">{d.label}</text>
              <rect x={labelW} y={y + 8} width={barW} height={14} rx={4} className="track" />
              {w > 0 ? <path d={roundedEnd(labelW, y + 8, w, 14)} fill="var(--series-1)" /> : null}
              <text x={labelW + w + 8} y={y + row / 2 + 4} className="value-label">{format(d.value)}</text>
            </g>
          );
        })}
      </svg>
      <TipBox tip={tip} />
    </div>
  );
}

/** Vertical bars for one series (a histogram), baseline at the bottom. */
export function VBars({ data }: { data: { label: string; value: number }[] }) {
  const { tip, show, hide } = useTip();
  const max = Math.max(1, ...data.map((d) => d.value));
  const width = 560;
  const height = 200;
  const plot = height - 28;
  const slot = width / data.length;
  const barW = Math.min(36, slot - 2);
  return (
    <div className="chart">
      <svg viewBox={`0 0 ${width} ${height}`} role="img" aria-label="Histogram">
        {[0.5, 1].map((f) => <line key={f} x1={0} x2={width} y1={plot - plot * f} y2={plot - plot * f} className="grid" />)}
        <line x1={0} x2={width} y1={plot} y2={plot} className="baseline" />
        {data.map((d, i) => {
          const h = d.value ? Math.max(4, ((plot - 16) * d.value) / max) : 0;
          const x = i * slot + (slot - barW) / 2;
          return (
            <g key={d.label} onMouseMove={(e) => show(e, `Score ${d.label}: ${d.value} leads`)} onMouseLeave={hide}>
              <rect x={i * slot} y={0} width={slot} height={height} fill="transparent" />
              {h ? <path d={roundedTop(x, plot - h, barW, h)} fill="var(--series-1)" /> : null}
              <text x={i * slot + slot / 2} y={height - 8} textAnchor="middle" className="axis-label">{d.label}</text>
            </g>
          );
        })}
      </svg>
      <TipBox tip={tip} />
    </div>
  );
}

/** Stacked vertical bars by day, up to three series in fixed slots, with a legend. */
export function StackedDays({ days, series }: { days: Record<string, number | string>[]; series: { key: string; label: string }[] }) {
  const { tip, show, hide } = useTip();
  const totals = days.map((d) => series.reduce((sum, s) => sum + Number(d[s.key] ?? 0), 0));
  const max = Math.max(1, ...totals);
  const width = 560;
  const height = 200;
  const plot = height - 28;
  const slot = width / Math.max(days.length, 6);
  const barW = Math.min(40, slot - 6);
  return (
    <div className="chart">
      <div className="legend">
        {series.map((s, i) => <span key={s.key}><i style={{ background: SERIES[i] }} />{s.label}</span>)}
      </div>
      <svg viewBox={`0 0 ${width} ${height}`} role="img" aria-label="Emails written per day">
        <line x1={0} x2={width} y1={plot} y2={plot} className="baseline" />
        {days.map((d, i) => {
          let top = plot;
          const x = i * slot + (slot - barW) / 2;
          const parts = series.map((s, si) => {
            const value = Number(d[s.key] ?? 0);
            const h = ((plot - 16) * value) / max;
            if (!value) return null;
            top -= h;
            // The top segment gets the rounded end; segments are separated by a 2px gap.
            return <rect key={s.key} x={x} y={top + 1} width={barW} height={Math.max(2, h - 2)} rx={si === series.length - 1 ? 4 : 1} fill={SERIES[si]} />;
          });
          const text = `${d.day}: ` + series.map((s) => `${s.label} ${d[s.key] ?? 0}`).join(", ");
          return (
            <g key={String(d.day)} onMouseMove={(e) => show(e, text)} onMouseLeave={hide}>
              <rect x={i * slot} y={0} width={slot} height={height} fill="transparent" />
              {parts}
              <text x={i * slot + slot / 2} y={height - 8} textAnchor="middle" className="axis-label">{String(d.day).slice(5)}</text>
            </g>
          );
        })}
      </svg>
      <TipBox tip={tip} />
    </div>
  );
}

function roundedEnd(x: number, y: number, w: number, h: number) {
  const r = Math.min(4, w / 2, h / 2);
  return `M${x},${y} H${x + w - r} Q${x + w},${y} ${x + w},${y + r} V${y + h - r} Q${x + w},${y + h} ${x + w - r},${y + h} H${x} Z`;
}

function roundedTop(x: number, y: number, w: number, h: number) {
  const r = Math.min(4, w / 2, h);
  return `M${x},${y + h} V${y + r} Q${x},${y} ${x + r},${y} H${x + w - r} Q${x + w},${y} ${x + w},${y + r} V${y + h} Z`;
}

export function StatTile({ label, value, note }: { label: string; value: string; note?: string }) {
  return (
    <div className="stat-tile">
      <span className="stat-label">{label}</span>
      <span className="stat-number">{value}</span>
      {note ? <span className="muted small">{note}</span> : null}
    </div>
  );
}
