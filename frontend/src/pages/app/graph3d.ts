// 3D force graph (three.js). Loaded only when the 3D view opens.
import ForceGraph3D from "3d-force-graph";
import * as THREE from "three";
import type { GraphData } from "../../api";

type GraphNode = GraphData["nodes"][number];
interface Node3D extends GraphNode { x?: number; y?: number; z?: number }

interface Options {
  colorOf: (n: GraphNode) => string;
  esc: (v: unknown) => string;
  onPick: (n: GraphNode | null) => void;
  spin: boolean;
}

/** Mounts the 3D graph in `el` and returns a cleanup function. */
export function mount3d(el: HTMLElement, data: GraphData, options: Options): () => void {
  const nodes: Node3D[] = data.nodes.map((n) => ({ ...n }));
  const links = data.edges.map((e) => ({ source: e.from, target: e.to, label: e.label }));
  const rings: { mesh: THREE.Mesh; phase: number }[] = [];
  let fitted = false;
  let distance = 420;
  let center = { x: 0, y: 0, z: 0 };

  const graph = new ForceGraph3D(el, { controlType: "orbit" })
    .width(el.clientWidth)
    .height(el.clientHeight)
    .backgroundColor("#0f1720")
    .showNavInfo(false)
    .graphData({ nodes, links })
    .nodeId("id")
    .nodeVal((n) => {
      const node = n as Node3D;
      if (node.group === "company") return 4 + (node.score ?? 0) / 8;
      return node.group === "post" ? 1 : 2.5;
    })
    .nodeColor((n) => options.colorOf(n as Node3D))
    .nodeOpacity(0.95)
    .nodeResolution(18)
    .nodeLabel((n) => {
      const node = n as Node3D;
      const extra = node.group === "company" ? `<br/>Tier ${options.esc(node.tier)} · score ${options.esc(node.score)}` : "";
      return `<div class="g3-tip"><b>${options.esc(node.label)}</b><br/>${options.esc(node.group.replace(/_/g, " "))}${extra}</div>`;
    })
    .nodeThreeObjectExtend(true)
    .nodeThreeObject((n) => {
      const node = n as Node3D;
      if (!node.new) return new THREE.Object3D();
      // A pulsing ring marks companies with new website posts.
      const radius = node.group === "company" ? 9 : 4;
      const mesh = new THREE.Mesh(
        new THREE.RingGeometry(radius, radius + 1.4, 40),
        new THREE.MeshBasicMaterial({ color: "#ff5a66", transparent: true, opacity: 0.9, side: THREE.DoubleSide }),
      );
      rings.push({ mesh, phase: Math.random() * Math.PI * 2 });
      return mesh;
    })
    .linkColor(() => "rgba(160, 185, 230, 0.55)")
    .linkWidth(0.6)
    .linkDirectionalParticles(options.spin ? 2 : 0)
    .linkDirectionalParticleWidth(1.2)
    .linkDirectionalParticleSpeed(0.006)
    .linkDirectionalParticleColor(() => "#8fb0ff")
    .onNodeClick((n) => {
      const node = n as Node3D;
      options.onPick(data.nodes.find((x) => x.id === node.id) ?? null);
      const distance = 90;
      const ratio = 1 + distance / Math.hypot(node.x ?? 1, node.y ?? 1, node.z ?? 1);
      graph.cameraPosition(
        { x: (node.x ?? 0) * ratio, y: (node.y ?? 0) * ratio, z: (node.z ?? 0) * ratio },
        { x: node.x ?? 0, y: node.y ?? 0, z: node.z ?? 0 },
        1200,
      );
    })
    .onBackgroundClick(() => options.onPick(null))
    .cooldownTicks(120)
    .onEngineStop(() => {
      if (fitted) return;
      fitted = true;
      const box = graph.getGraphBbox();
      if (box) {
        center = { x: (box.x[0] + box.x[1]) / 2, y: (box.y[0] + box.y[1]) / 2, z: (box.z[0] + box.z[1]) / 2 };
        const span = Math.max(box.x[1] - box.x[0], box.y[1] - box.y[0], box.z[1] - box.z[0]);
        distance = span * 1.25 + 60;
      }
      graph.cameraPosition({ x: center.x, y: center.y, z: center.z + distance }, center, 800);
    });

  graph.d3Force("charge")?.strength(-90);

  // Slow orbit and ring pulse. Orbiting pauses while the user interacts.
  let angle = 0;
  let paused = false;
  let frame = 0;
  const pause = () => { paused = true; };
  const resume = () => { paused = false; };
  el.addEventListener("pointerdown", pause);
  el.addEventListener("pointerup", resume);
  el.addEventListener("wheel", pause, { passive: true });
  const camera = graph.camera();
  const tick = () => {
    const t = performance.now() / 1000;
    for (const ring of rings) {
      const s = 1 + 0.25 * Math.sin(t * 2.4 + ring.phase);
      ring.mesh.scale.set(s, s, s);
      ring.mesh.lookAt(camera.position);
    }
    if (options.spin && !paused && fitted) {
      angle += 0.0016;
      graph.cameraPosition(
        {
          x: center.x + distance * Math.sin(angle),
          y: center.y + distance * 0.15 * Math.sin(angle * 0.7),
          z: center.z + distance * Math.cos(angle),
        },
        center,
      );
    }
    frame = requestAnimationFrame(tick);
  };
  frame = requestAnimationFrame(tick);

  const resize = new ResizeObserver(() => graph.width(el.clientWidth).height(el.clientHeight));
  resize.observe(el);

  return () => {
    cancelAnimationFrame(frame);
    resize.disconnect();
    el.removeEventListener("pointerdown", pause);
    el.removeEventListener("pointerup", resume);
    el.removeEventListener("wheel", pause);
    graph._destructor();
  };
}
