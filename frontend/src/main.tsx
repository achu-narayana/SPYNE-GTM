import { StrictMode, Suspense, lazy } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, Route, Routes } from "react-router-dom";
import "./styles/global.css";
import Landing from "./pages/Landing";
import Approvals from "./pages/app/Approvals";
import Automation from "./pages/app/Automation";
import Emails from "./pages/app/Emails";
import Controls from "./pages/app/Controls";
import { Alerts, Replies } from "./pages/app/Feeds";
import Leads from "./pages/app/Leads";
import Overview from "./pages/app/Overview";
import Shell from "./pages/app/Shell";

// The graph library is large, so its page loads on demand.
const Graph = lazy(() => import("./pages/app/Graph"));
const Analytics = lazy(() => import("./pages/app/Analytics"));

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <BrowserRouter>
      <Routes>
        <Route path="/" element={<Landing />} />
        <Route path="/app" element={<Shell />}>
          <Route index element={<Overview />} />
          <Route path="leads" element={<Leads />} />
          <Route path="approvals" element={<Approvals />} />
          <Route path="automation" element={<Automation />} />
          <Route path="emails" element={<Emails />} />
          <Route path="replies" element={<Replies />} />
          <Route path="alerts" element={<Alerts />} />
          <Route path="analytics" element={<Suspense fallback={null}><Analytics /></Suspense>} />
          <Route path="graph" element={<Suspense fallback={null}><Graph /></Suspense>} />
          <Route path="controls" element={<Controls />} />
        </Route>
      </Routes>
    </BrowserRouter>
  </StrictMode>,
);
