// Typed client for the Python API (src/spyne_gtm/api/app.py). Same-origin in development
// through the Vite proxy.

export type Tier = "A" | "B" | "C" | "D" | null;

export interface LeadRow {
  domain: string; name: string; stage: string; tier: Tier; score: number | null;
  city: string | null; region: string | null; vendors: string[]; group: string | null;
  real: boolean; photos: number | null; inventory: number | null;
  has_email: boolean; has_phone: boolean; has_linkedin: boolean; email_ready: boolean;
}

export interface PreparedEmail {
  domain: string; subject: string; body: string;
  sentences: { text: string; sources: { id: string; fact: string; url?: string }[] }[];
  writer: string; status: string; fact_check: string[]; critic: string | null;
  strategy: string; framework: string; why: string; written_at: number;
}
export interface EmailRow extends PreparedEmail { name: string; tier: Tier; score: number | null; real: boolean; to: string | null }

export interface Evidence { id: string; kind: string; fact: string; value: string; source_url: string; flags: string[] }
export interface Reason { rule: string; points: number; evidence_ids: string[] }

export interface LeadDetail {
  domain: string; name: string; stage: string; tier: Tier; score: number | null; real: boolean;
  phone: string | null; emails: string[]; website: string; socials: Record<string, string>;
  careers_url: string | null; inventory_urls: string[]; company_type: string | null; sources: string[];
  sending: { allowed: boolean; to: string | null; note: string };
  prepared_email: PreparedEmail | null;
  locations: { address: string | null; city: string | null; region: string | null; postal_code: string | null; country: string | null }[];
  tech: { name: string; category: string }[];
  photo_audit: {
    avg_photos_per_vdp: number | null; has_360: boolean | null; has_video: boolean | null;
    median_image_width: number | null; median_image_height: number | null;
    vdps_sampled: number | null; vdps_with_photos: number | null; sample_vdp_urls: string[];
    sample_photo_urls: string[];
  } | null;
  strategy: {
    first_email: { key: string; name: string; motion: string; framework: string; why: string; opener_ids: string[]; value_claims: string[]; cta_claim: string | null; cta: string };
    sequence: { step: number; day: number; motion: string; name: string; goal: string }[];
  };
  inventory: number | null;
  scoring: { score: number; tier: Tier; coverage: number; disqualified: string | null; reasons: Reason[]; flags: string[] } | null;
  evidence: Evidence[]; persona: string | null; group: string | null;
  signals: { type: string; text: string; url: string; date: string | null }[];
  posts: { title: string; url: string; signals: string[] }[];
  alerts: { title: string; kind: string; read: boolean }[];
  drafts: { id: number; status: string; kind: string; subject: string }[];
}

export interface DraftRow { id: number; domain: string; kind: string; step: number; status: string; writer: string; subject: string }
export interface DraftDetail extends DraftRow {
  body: string;
  sentences: { text: string; is_courtesy: boolean; evidence_ids: string[]; claim_id: string | null; sources: { id: string; fact: string; url: string | null }[] }[];
  fact_check: string[]; critic: { verdict: string; problems: string[]; model: string | null } | null;
  strategy: { motion: string; name: string; goal: string; playbook: string | null; framework: string | null; why: string | null } | null;
}

export interface Summary {
  leads_by_stage: Record<string, number>; leads_by_tier: Record<string, number>;
  drafts_by_status: Record<string, number>; drafts_by_writer: Record<string, number>;
  emails_written: number; replies_by_label: Record<string, number>; gate_refusals: Record<string, number>;
  suppressed: number; autonomy: { level: number; eligible: boolean; missing: string[] };
  kill_switch: string | null; model_mode: string; crm: string; tracing: boolean;
}

export interface Health { ok: boolean; crawler_contact_set: boolean; live_audits: boolean; models: string[]; crm: string; tracing: boolean; delivery: string; test_inboxes: number }
export interface AutomationSettings { enabled: boolean; tiers: ("A" | "B" | "C")[]; daily_limit: number; followups: boolean }
export interface AutomationState {
  settings: AutomationSettings;
  last_run: { at: number; trigger: string; seconds: number; first_emails: Record<string, number>; followups: number; waiting_for_approval: number; research: string } | null;
  next_due: number | null; running_job: string | null; research: boolean; followup_days: number[];
  sender: { name: string; company: string };
}
export interface CampaignRun { domain: string; status: string; draft_id: number | null; detail: string }
export interface Reply { id: number; domain: string | null; label: string; by: string; confidence: number; text: string; flags: string[] }
export interface Alert { id: number; domain: string; kind: string; title: string; detail: string; read: boolean; at: number }
export interface Controls {
  kill_switch: string | null;
  autonomy: { level: number; eligible: boolean; missing: string[]; stats: Record<string, number> };
  experiment: { ready: boolean; reason: string; winner: string | null; variants: { variant: string; subject: string; sent: number; positive: number; rate: number }[] } | null;
  limits: { per_day: number; per_domain_days: number };
  sender: { name: string; company: string };
}
export interface Job {
  id: string; status: "running" | "done" | "failed"; target: string; elapsed: number; pages_read: number;
  steps: string[]; error: string | null;
  result: { status: string; pages: number; tier: Tier; score: number | null; reasons: Reason[]; evidence: string[] } | null;
}
export interface Analytics {
  kpis: { leads: number; tier_a: number; real_sites: number; emails_written: number; positive_reply_rate: number | null; unedited_approval_rate: number | null; bounce_rate: number | null; model_requests: number };
  funnel: { stage: string; count: number }[];
  tiers: { tier: string; count: number }[];
  score_bins: { range: string; count: number }[];
  replies: { label: string; count: number }[];
  emails_per_day: { day: string; outbound: number; followup: number; reply: number }[];
  models: { model: string; requests: number; tokens: number; failed: number }[];
  gate: { check: string; count: number }[];
  writers: { writer: string; count: number }[];
}
export interface GraphData {
  nodes: { id: string; label: string; group: string; tier?: string; score?: number; new?: boolean; details?: Record<string, unknown> }[];
  edges: { from: string; to: string; label: string }[];
  stats: { companies: number; tiers: Record<string, number>; posts: number; unread_alerts: number };
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, {
    ...init,
    headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
  });
  if (!response.ok) {
    let message = `${response.status}`;
    try { message = (await response.json()).detail ?? message; } catch { /* not JSON */ }
    throw new Error(message);
  }
  return response.json() as Promise<T>;
}

const post = <T,>(path: string, body: unknown) => request<T>(path, { method: "POST", body: JSON.stringify(body) });

export interface Session { required: boolean; signed_in: boolean }

export const api = {
  session: () => request<Session>("/api/session"),
  login: (password: string) => post<{ signed_in: boolean }>("/api/login", { password }),
  logout: () => post<{ signed_in: boolean }>("/api/logout", {}),
  health: () => request<Health>("/api/health"),
  summary: () => request<Summary>("/api/summary"),
  leads: () => request<LeadRow[]>("/api/leads"),
  lead: (domain: string) => request<LeadDetail>(`/api/leads/${encodeURIComponent(domain)}`),
  drafts: (status?: string) => request<DraftRow[]>(`/api/drafts${status ? `?status=${status}` : ""}`),
  draft: (id: number) => request<DraftDetail>(`/api/drafts/${id}`),
  decide: (id: number, body: { decision: "approved" | "rejected" | "edited"; reason?: string; factual?: boolean; content?: unknown }) =>
    post<{ status: string; detail: string; draft_id: number | null }>(`/api/drafts/${id}/decision`, body),
  campaign: (body: { tiers: string[]; limit: number; model: "auto" | "fake" | "none"; domains?: string[] }) =>
    post<CampaignRun[]>("/api/campaign", body),
  emails: () => request<EmailRow[]>("/api/emails"),
  testSend: (domain: string) => post<{ delivered: boolean; detail: string; inboxes: number; dealer_mailbox: string | null }>(`/api/leads/${encodeURIComponent(domain)}/test-send`, {}),
  automation: () => request<AutomationState>("/api/automation"),
  saveAutomation: (settings: AutomationSettings) => post<{ settings: AutomationSettings }>("/api/automation", settings),
  runAutomation: () => post<{ job: string }>("/api/automation/run", {}),
  replies: () => request<Reply[]>("/api/replies"),
  alerts: () => request<Alert[]>("/api/alerts"),
  readAlerts: () => post<{ marked: number }>("/api/alerts/read", {}),
  graph: () => request<GraphData>("/api/graph"),
  analytics: () => request<Analytics>("/api/analytics"),
  controls: () => request<Controls>("/api/controls"),
  kill: (on: boolean) => post<{ kill_switch: boolean }>("/api/kill", { on }),
  audit: (url: string) => post<{ job: string; domain: string }>("/api/audit", { url }),
  job: (id: string) => request<Job>(`/api/jobs/${id}`),
};
