// API client: thin fetch helpers + types. Review/chat types come from the generated OpenAPI
// schema (npm run gen:api); endpoints that return plain dicts are typed here.
import type { components } from "./schema";

export type ReviewRequest = components["schemas"]["ReviewRequest"];
export type ReviewAnswer = components["schemas"]["ReviewAnswer"];
export type Issue = components["schemas"]["Issue"];
export type RowView = components["schemas"]["RowView"];
export type RowEdit = components["schemas"]["RowEdit"];
export type MetaEdit = components["schemas"]["MetaEdit"];
export type Suggestion = components["schemas"]["Suggestion"];
export type Location = components["schemas"]["Location"];
export type Money = { paise: number; text: string };

export const API = "/api";

export class ApiError extends Error {
  constructor(public status: number, message: string, public body: any = null) {
    super(message);
  }
}

function detail(body: unknown): string {
  if (body && typeof body === "object" && "detail" in body) {
    const d = (body as { detail: unknown }).detail;
    if (typeof d === "string") return d;
    if (d && typeof d === "object" && "message" in d) return String((d as { message: unknown }).message);
    if (Array.isArray(d)) return d.map((x) => x?.msg ?? JSON.stringify(x)).join("; ");
  }
  return "Request failed";
}

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const r = await fetch(API + path, init);
  const text = await r.text();
  const body = text ? JSON.parse(text) : null;
  if (!r.ok) throw new ApiError(r.status, detail(body), body);
  return body as T;
}

export const postJson = <T,>(path: string, data: unknown, method = "POST") =>
  api<T>(path, { method, headers: { "content-type": "application/json" }, body: JSON.stringify(data) });

// ---------------------------------------------------------------- response types
export type Health = {
  status: string; chat_model: string; cloud_llm_default: boolean; ocr_engine: string;
  embed_model: string; db: { ok: boolean; error?: string }; llm: { ok: boolean; error?: string };
};

export type JobStatus = "queued" | "running" | "paused" | "done" | "failed" | "duplicate";

export type StatementItem = {
  id: string; file_name: string; job_status: JobStatus | null; stage: string | null;
  status: string | null; bank: string | null; account_masked: string | null;
  period_start: string | null; period_end: string | null; source_type: string | null;
  opening_balance: Money | null; closing_balance: Money | null; created_at: string;
  transactions: number | null;
};

export type StatementDetail = {
  id: string;
  job: { status: JobStatus; stage: string | null; cloud_llm: boolean; error: string | null;
         file_name: string } | null;
  statement: (Omit<StatementItem, "job_status" | "stage" | "transactions"> & {
    reconciliation: Record<string, unknown> | null; dedupe: Record<string, unknown> | null;
    account_holder: string | null }) | null;
  counts: { rows: number; duplicate_rows: number; corrected: number };
};

export type Txn = {
  id: number; idx: number; page: number | null; date: string | null; description: string;
  merchant: string | null; debit: Money | null; credit: Money | null; balance: Money | null;
  category: string | null; category_confidence: number | null; category_source: string | null;
  source: string; user_corrected: boolean; duplicate_of: number | null;
  anomalies: { type: string; explanation: string | null }[];
};

export type Insights = {
  statement_id: string; period: string; narrative: string; narrative_source: string;
  fact_sheet: {
    totals: { income: number; expense: number; net: number; transactions: number };
    monthly: { month: string; income: number; expense: number; net: number;
               expense_change_pct?: number }[];
    by_category: { category: string; head: string; total: number; count: number; share_pct: number }[];
    top_merchants: { merchant: string; total: number; count: number }[];
    opening_balance: number | null; closing_balance: number | null;
  };
  anomalies: { type: string; score: number; explanation: string | null; transaction_id: number;
               date: string; description: string; amount: Money }[];
};

export type Example = { name: string; title: string; description: string; expect: string; order: number };

export type JobEvent = { id: number; kind: string; data: Record<string, any> };

export const CATEGORIES = {
  Income: ["Salary", "Business/Freelance", "Interest", "Refunds", "Transfers In", "Other Income"],
  Expense: ["Housing", "Utilities", "Groceries", "Dining", "Transport/Fuel", "Shopping", "Health",
            "Education", "EMI/Loans", "Insurance", "Subscriptions", "Cash Withdrawal",
            "Fees/Charges", "Transfers Out", "Other Expense"],
};
