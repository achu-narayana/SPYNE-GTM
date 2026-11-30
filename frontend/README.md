# Spyne GTM platform: frontend

React and TypeScript (Vite). It talks only to the Python backend's API, `gtm serve`. All backend
code (scraping, agents, safety gate, CRM, API) lives in the Python project one folder up; this
folder holds only the frontend.

## Run it

**One address (normal use):** double-click `scripts/start_platform.cmd` in the project folder, or
run `.venv\Scripts\gtm serve --open`. The backend serves both the API (`/api/...`) and this
frontend at http://127.0.0.1:8000. The start script builds the frontend first if its source changed.

**While editing the frontend** (live reload), run both:

```
# 1. Backend API, from the project folder (listens on 127.0.0.1:8000 only)
.venv\Scripts\gtm serve

# 2. Frontend, from this folder
npm install
npm run dev            # http://127.0.0.1:5173
```

The dev server forwards `/api` to the backend. For a production build, run `npm run build`; it
writes static files to `dist/`.

## Pages

| Path | What it is |
|---|---|
| `/` | Landing page for our workflow. It includes a **live audit**: enter a dealer website and the backend crawls it (robots.txt and rate limits apply) and shows progress, then a score. |
| `/app` | Pipeline: tier-A count, drafts waiting, a stage funnel, replies, auto-send status, and a button to draft emails for top leads |
| `/app/leads` | Lead table with filters. Clicking a lead shows why it scored as it did, with evidence and source links. |
| `/app/approvals` | Each draft with its cited sources, the fact check and the critic. Approve, edit, reject, or reject as untrue. Approved drafts still pass the safety gate. |
| `/app/replies`, `/app/alerts` | Sorted replies (with flags), and website-post and tier-change alerts |
| `/app/analytics` | Headline rates (positive replies, unedited approvals, bounces), the funnel, the ICP score distribution, tiers, replies by type, emails per day, safety-gate decisions, model usage and drafts by writer. Every chart has hover values and a table view. |
| `/app/graph` | Knowledge graph in **3D** (three.js, via 3d-force-graph): a slow orbit, particles flowing along links, pulsing rings on companies with new posts, and click to fly to a node. A **2D** view is also available. Motion stops when the system asks for reduced motion, or with the Pause button. Loaded on demand. |
| `/app/controls` | Kill switch, earned auto-send, sending limits, subject-line test |

## Design

The layout, type scale, colours and motion follow the Twain site (twain.ai, an Awwwards
honourable mention):
- **Colours:** #FCFCFC background, #16181D and #061A28 ink, #275FCE blue
- **Panels:** pastel green, lavender, grey and pink
- **Headings:** large slab serif at 84 and 60 px
- **Motion:** words that darken as you scroll, tilted cards, and a "try it" box with tabs

Twain's own fonts (Graphik and Produkt) are licensed, so this uses the free **Inter** and
**Roboto Slab** from Google Fonts. No code, text, images or logos were copied. The paper plane
and glass bars are original CSS and SVG, not WebGL.

The design tokens are in `src/styles/global.css`.
