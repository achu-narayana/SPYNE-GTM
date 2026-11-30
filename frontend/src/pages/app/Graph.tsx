import { useEffect, useRef, useState } from "react";
import { api, type GraphData } from "../../api";
import "../../components/charts.css";
import { Empty, PageHead } from "./Shell";

type GraphNode = GraphData["nodes"][number];

const TIER: Record<string, string> = { A: "#4fa157", B: "#275fce", C: "#c9871a", D: "#9aa3ad", "-": "#9aa3ad" };
const HUB: Record<string, string> = {
  state: "#b9c3cc", platform: "#8fa9e8", vendor: "#e7a06b", signal: "#7bc29a", dealer_group: "#b495e8", post: "#9aa3ad",
};
const SHAPE_2D: Record<string, string> = { state: "box", platform: "diamond", vendor: "star", signal: "triangle", dealer_group: "hexagon", post: "dot" };

const esc = (value: unknown) => String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]!);
const reducedMotion = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;

function colorOf(n: GraphNode) {
  if (n.group === "company") return TIER[n.tier ?? "-"];
  if (n.group === "post" && n.new) return "#c8333f";
  return HUB[n.group] ?? "#b9c3cc";
}

export default function Graph() {
  const holder = useRef<HTMLDivElement | null>(null);
  const [data, setData] = useState<GraphData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [picked, setPicked] = useState<GraphNode | null>(null);
  const [mode, setMode] = useState<"3d" | "2d">("3d");
  const [spinning, setSpinning] = useState(!reducedMotion());

  useEffect(() => { api.graph().then(setData).catch((e: Error) => setError(e.message)); }, []);

  useEffect(() => {
    if (!data || !holder.current) return;
    const el = holder.current;
    let cleanup = () => {};
    let cancelled = false;
    if (mode === "3d") {
      import("./graph3d").then(({ mount3d }) => {
        if (!cancelled) cleanup = mount3d(el, data, { colorOf, esc, onPick: setPicked, spin: spinning });
      });
    } else {
      import("vis-network/standalone").then(({ DataSet, Network }) => {
        if (cancelled) return;
        const nodes = new DataSet(data.nodes.map((n) => ({
          id: n.id, label: n.label, shape: n.group === "company" ? "dot" : SHAPE_2D[n.group] ?? "box",
          size: n.group === "company" ? 12 + (n.score ?? 0) / 5 : n.group === "post" ? 6 : 14,
          color: { background: colorOf(n), border: n.new ? "#c8333f" : colorOf(n) }, borderWidth: n.new ? 4 : 1,
          font: { color: n.group === "company" ? "#16181d" : "#51585d", size: n.group === "company" ? 13 : 11, face: "Inter" },
        })));
        const edges = new DataSet(data.edges.map((e, i) => ({ id: i, from: e.from, to: e.to, color: { color: "#dfe3ea", highlight: "#275fce" } })));
        const network = new Network(el, { nodes, edges }, {
          physics: { solver: "forceAtlas2Based", stabilization: { iterations: 200 }, forceAtlas2Based: { gravitationalConstant: -60, springLength: 110, avoidOverlap: 0.6 } },
          interaction: { hover: true },
        });
        network.on("click", (params: { nodes: string[] }) => setPicked(data.nodes.find((n) => n.id === params.nodes[0]) ?? null));
        cleanup = () => network.destroy();
      });
    }
    return () => { cancelled = true; cleanup(); el.innerHTML = ""; };
  }, [data, mode, spinning]);

  if (error) return <Empty>{error}</Empty>;
  const d = picked?.details as Record<string, unknown> | undefined;
  return (
    <>
      <PageHead title="Knowledge graph">
        {data ? <span className="muted">{data.stats.companies} companies · {data.stats.posts} posts · {data.stats.unread_alerts} new alerts</span> : null}
        <div className="filters">
          <button className={mode === "3d" ? "on" : ""} onClick={() => setMode("3d")}>3D</button>
          <button className={mode === "2d" ? "on" : ""} onClick={() => setMode("2d")}>2D</button>
          {mode === "3d" ? <button className={spinning ? "on" : ""} onClick={() => setSpinning(!spinning)}>{spinning ? "Pause motion" : "Play motion"}</button> : null}
        </div>
      </PageHead>
      <div className="grid-2">
        <div className={`graph-wrap ${mode === "3d" ? "dark" : ""}`} ref={holder} role="img" aria-label="Leads and what is known about them" />
        <div className="box sticky">
          <div className="legend" style={{ marginBottom: 12 }}>
            {(["A", "B", "C", "D"] as const).map((t) => <span key={t}><i style={{ background: TIER[t] }} />Tier {t}</span>)}
            <span><i style={{ background: HUB.dealer_group }} />Dealer group</span>
            <span><i style={{ background: HUB.platform }} />Platform</span>
            <span><i style={{ background: HUB.vendor }} />Imagery vendor</span>
            <span><i style={{ background: HUB.signal }} />Signal</span>
            <span><i style={{ background: "#c8333f" }} />New post</span>
          </div>
          {picked ? (
            <>
              <h3>{picked.label}</h3>
              <p className="muted">{picked.group.replace(/_/g, " ")}{picked.tier ? ` · tier ${picked.tier}` : ""}{picked.score !== undefined ? ` · score ${picked.score}` : ""}</p>
              {d && Array.isArray(d.reasons) ? (
                <ul className="reasons">{(d.reasons as { rule: string; points: number }[]).map((r) => <li key={r.rule}><span>{r.rule}</span><b className="mono">{r.points > 0 ? "+" : ""}{r.points}</b></li>)}</ul>
              ) : null}
              {d && Array.isArray(d.evidence) ? <ol className="evidence" style={{ marginTop: 12 }}>{(d.evidence as string[]).slice(0, 6).map((e) => <li key={e}>{e}</li>)}</ol> : null}
              {d && typeof d.url === "string" ? <p><a className="muted" href={d.url} target="_blank" rel="noopener noreferrer">Open post</a></p> : null}
            </>
          ) : <p className="muted">{mode === "3d" ? "Drag to orbit, scroll to zoom, click a node to fly to it." : "Click a company, group, platform or post."} Red marks companies with new website posts.</p>}
        </div>
      </div>
    </>
  );
}
