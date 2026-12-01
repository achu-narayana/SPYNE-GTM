import { Link, NavLink } from "react-router-dom";
import "./nav.css";

export function Logo() {
  return (
    <Link to="/" className="logo" aria-label="Spyne GTM home">
      <span className="logo-mark" aria-hidden>G<i /></span>
      <span className="logo-word">Spyne GTM</span>
    </Link>
  );
}

export function SiteNav() {
  return (
    <header className="nav">
      <div className="container nav-inner">
        <Logo />
        <nav className="nav-links" aria-label="Sections">
          <a href="/#research">Research</a>
          <a href="/#qualify">Qualification</a>
          <a href="/#write">Writing</a>
          <a href="/#safety">Safety</a>
          <a href="/#faq">FAQ</a>
        </nav>
        <div className="nav-actions">
          <Link to="/app" className="btn ghost">Open platform</Link>
          <Link to="/app/approvals" className="btn">Review drafts</Link>
        </div>
      </div>
    </header>
  );
}

const APP_TABS = [
  ["/app", "Overview"],
  ["/app/leads", "Leads"],
  ["/app/emails", "Emails"],
  ["/app/approvals", "Approvals"],
  ["/app/automation", "Automation"],
  ["/app/replies", "Replies"],
  ["/app/alerts", "Alerts"],
  ["/app/analytics", "Analytics"],
  ["/app/graph", "Graph"],
  ["/app/controls", "Controls"],
] as const;

export function AppNav({ badge }: { badge?: Record<string, number> }) {
  return (
    <header className="nav app">
      <div className="container nav-inner">
        <Logo />
        <nav className="app-tabs" aria-label="Platform">
          {APP_TABS.map(([to, label]) => (
            <NavLink key={to} to={to} end={to === "/app"} className={({ isActive }) => (isActive ? "active" : "")}>
              {label}
              {badge?.[label] ? <span className="count">{badge[label]}</span> : null}
            </NavLink>
          ))}
        </nav>
      </div>
    </header>
  );
}
