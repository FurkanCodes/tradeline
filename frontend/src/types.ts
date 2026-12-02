export type User = { id: number; email: string; name: string; role: "admin" | "member" | "token"; last_login_at?: string | null };
export type Me = { user: User; scopes: string[] };

export type Overview = {
  counts: Record<string, number>;
  spend_usd: number;
  activity: { at: string; system: string; actor: string; action: string }[];
  ai_ready: boolean;
  model: string;
};

export type Credential = {
  name: string;
  label: string;
  help: string;
  env: string;
  configured: boolean;
  source: "console" | "environment" | null;
  hint: string | null;
  updated_by?: string;
  updated_at?: string;
};
export type ConfigItem = { key: string; label: string; value: string; choices: string[] };

export type Attribute = { name: string; value: string; evidence: string };
export type Enrichment = {
  category: string | null;
  attributes: Attribute[];
  title: string;
  bullets: string[];
  description: string;
  ambiguities: string[];
  confidence: number;
};
export type Product = {
  id: number;
  job_id: string;
  supplier_sku: string;
  source: Record<string, unknown>;
  enrichment: Enrichment | null;
  status?: "approved" | "needs_review" | "rejected";
  issues: string[];
  updated_at: string;
};
export type CatalogJob = {
  id: string;
  created_at: string;
  created_by: string;
  source_name: string;
  status: "queued" | "running" | "done" | "failed";
  rows_total: number;
  rows_done: number;
  usage: { cost_usd?: number };
  error: string | null;
  by_status: Record<string, number>;
};

export type RfqRow = {
  id: string;
  received_at: string;
  sender: string;
  subject: string;
  status: string;
  error: string | null;
  quote_status: "draft" | "needs_review" | "approved" | null;
  total: string | null;
  currency: string | null;
  customer: string | null;
  line_count: number | null;
  flag_count: number | null;
};
export type Flag = { code: string; message: string; line_ref: string | null };
export type QuoteLine = {
  line_ref: string;
  raw_text: string;
  sku: string | null;
  description: string | null;
  match_method: "exact" | "agent" | null;
  match_confidence: number;
  match_reasoning: string;
  quantity_each: number | null;
  units: number | null;
  sell_uom: string | null;
  pack_qty: number | null;
  unit_price: string | null;
  line_total: string | null;
  stock: number | null;
  availability: string | null;
};
export type RfqDetail = {
  id: string;
  received_at: string;
  sender: string;
  subject: string;
  body: string;
  status: string;
  error: string | null;
  attachments: string[];
  quote: null | {
    status: "draft" | "needs_review" | "approved";
    customer: { name: string; domain: string; tier: string; discount_pct: string };
    lines: QuoteLine[];
    flags: Flag[];
    reply: { subject: string; body: string } | null;
    subtotal: string;
    discount: string;
    total: string;
    currency: string;
    usage: { cost_usd?: number };
    approved_by: string | null;
  };
};

export type LeadRow = {
  id: string;
  received_at: string;
  source: string;
  status: string;
  tier: "A" | "B" | "C" | "D" | null;
  email_domain: string;
  company: string;
  next_action: string | null;
};
export type Signal = { kind: string; detail: string; evidence: string; source: string };
export type LeadDetail = {
  id: string;
  received_at: string;
  status: string;
  tier: "A" | "B" | "C" | "D" | null;
  lead: { name: string; email: string; company: string; website: string; phone: string; message: string };
  scoring: null | {
    score: null | {
      company_summary: string;
      signals: Signal[];
      disqualifiers: { kind: string; evidence: string }[];
      tier: string;
      rationale: string;
      next_action: string;
    };
    model_tier: string | null;
    ungrounded_signals: Signal[];
  };
  enrichment: null | { domain: string | null; url: string | null; text: string; skipped: string | null };
  reply: null | { subject: string; body: string; violations: string[] };
  issues: string[];
  usage: { cost_usd?: number };
  error: string | null;
};

export type PendingAction = {
  id: string;
  created_at: string;
  expires_at?: string;
  requested_by: string;
  action: string;
  args: Record<string, unknown>;
  preview: string;
  status?: string;
  decided_by?: string | null;
  decided_at?: string | null;
};
