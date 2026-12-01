import { useEffect, useState } from "react";
import { Outlet } from "react-router-dom";
import { api } from "../../api";
import { AppNav } from "../../components/Nav";
import { useData } from "../../hooks";
import Login from "./Login";
import "./app.css";

export default function Shell() {
  const session = useData(api.session);
  if (session.data && !session.data.signed_in) return <Login onDone={() => window.location.reload()} />;
  if (!session.data && !session.error) return null;
  return <SignedIn requiresLogin={Boolean(session.data?.required)} />;
}

function SignedIn({ requiresLogin }: { requiresLogin: boolean }) {
  const waiting = useData(() => api.drafts("awaiting_approval"));
  const alerts = useData(api.alerts);
  const health = useData(api.health);
  const [showStatus, setShowStatus] = useState(() => {
    try { return window.localStorage.getItem("gtm-show-status") === "1"; } catch { return false; }
  });
  useEffect(() => {
    try { window.localStorage.setItem("gtm-show-status", showStatus ? "1" : "0"); } catch { /* storage blocked */ }
  }, [showStatus]);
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
          <label className="switch small" style={{ cursor: "pointer" }}>
            <button className={`toggle ${showStatus ? "on" : ""}`} aria-pressed={showStatus} aria-label="Show status labels"
              onClick={() => setShowStatus(!showStatus)} />
            <span>Status</span>
          </label>
          {showStatus ? (
            <>
              <span className="pill">CRM: {health.data.crm}</span>
              <span className="pill">Models: {health.data.models.length ? health.data.models.map((m) => m.split("_")[0]).join(", ") : "template only"}</span>
              <span className={`pill ${health.data.tracing ? "blue" : ""}`}>Tracing {health.data.tracing ? "on" : "off"}</span>
              {health.data.live_audits ? (
                <span className={`pill ${health.data.crawler_contact_set ? "green" : "amber"}`}>Crawler contact {health.data.crawler_contact_set ? "set" : "missing"}</span>
              ) : (
                <span className="pill">Live audits: off on this server</span>
              )}
              <span className="pill red">Demo: no real email to dealers</span>
            </>
          ) : null}
          {requiresLogin ? <button className="btn ghost" style={{ marginLeft: "auto" }} onClick={() => api.logout().then(() => window.location.reload())}>Sign out</button> : null}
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
