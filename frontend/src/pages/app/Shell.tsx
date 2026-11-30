import { Outlet } from "react-router-dom";
import { api } from "../../api";
import { AppNav } from "../../components/Nav";
import { useData } from "../../hooks";
import "./app.css";

export default function Shell() {
  const waiting = useData(() => api.drafts("awaiting_approval"));
  const alerts = useData(api.alerts);
  const health = useData(api.health);
  const badge = {
    Approvals: waiting.data?.length ?? 0,
    Alerts: alerts.data?.filter((a) => !a.read).length ?? 0,
  };
  return (
    <div className="app-page">
      <AppNav badge={badge} />
      {health.error ? (
        <div className="container banner bad">
          The API is not reachable. Start it with <code>gtm serve</code> in the project folder.
        </div>
      ) : health.data ? (
        <div className="container banner">
          <span className="pill">CRM: {health.data.crm}</span>
          <span className="pill">Models: {health.data.models.length ? health.data.models.map((m) => m.split("_")[0]).join(", ") : "template only"}</span>
          <span className={`pill ${health.data.tracing ? "blue" : ""}`}>Tracing {health.data.tracing ? "on" : "off"}</span>
          <span className={`pill ${health.data.crawler_contact_set ? "green" : "amber"}`}>Crawler contact {health.data.crawler_contact_set ? "set" : "missing"}</span>
          <span className="pill red">Demo: no real email is sent</span>
        </div>
      ) : null}
      <main className="container app-main">
        <Outlet />
      </main>
    </div>
  );
}

export function PageHead({ title, children }: { title: string; children?: React.ReactNode }) {
  return (
    <div className="page-head">
      <h2>{title}</h2>
      <div className="page-actions">{children}</div>
    </div>
  );
}

export function Empty({ children }: { children: React.ReactNode }) {
  return <div className="empty">{children}</div>;
}
