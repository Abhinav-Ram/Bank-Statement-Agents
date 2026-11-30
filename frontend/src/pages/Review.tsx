// The review screen: one card per issue (ReviewRequest from the API), a decision per card, then
// one ReviewAnswer. Edits are typed in rupees; the pipeline re-checks everything.
import { useMemo, useState } from "react";
import { postJson, type Issue, type MetaEdit, type ReviewAnswer, type ReviewRequest,
         type RowEdit, type RowView } from "../api/client";
import PageCrop from "../components/PageCrop";

type Decision =
  | { type: "suggestion"; id: string }
  | { type: "keep" }
  | { type: "edit"; values: Record<string, string> };

const FIELD_LABEL: Record<string, string> = {
  date: "Date", description: "Description", debit: "Debit (₹)", credit: "Credit (₹)",
  balance: "Balance (₹)", opening_balance: "Opening balance (₹)", closing_balance: "Closing balance (₹)",
};

function ContextRows({ rows }: { rows: RowView[] }) {
  return (
    <div className="overflow-x-auto">
      <table className="table table-xs">
        <thead><tr><th>Row</th><th>Date</th><th>Description</th><th className="text-right">Debit</th>
          <th className="text-right">Credit</th><th className="text-right">Balance</th></tr></thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.idx} className={r.role === "flagged" ? "bg-warning/15 font-semibold" : "opacity-70"}>
              <td className="tabular">{r.role === "flagged" ? "→ " : ""}{r.row_number}</td>
              <td className="whitespace-nowrap">{r.date_text ?? "?"}</td>
              <td className="max-w-[14rem] truncate" title={r.description}>{r.description}</td>
              <td className="text-right tabular">{r.debit?.text ?? ""}</td>
              <td className="text-right tabular">{r.credit?.text ?? ""}</td>
              <td className="text-right tabular">{r.balance?.text ?? "?"}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {rows.filter((r) => r.role === "flagged").map((r) => (
        <div key={r.idx} className="text-xs opacity-60 mt-1">{r.read_by}</div>
      ))}
    </div>
  );
}

function IssueCard({ stmtId, issue, n, total, decision, onDecide }: {
  stmtId: string; issue: Issue; n: number; total: number; decision?: Decision;
  onDecide: (d: Decision | undefined) => void;
}) {
  const flagged = issue.context?.find((r) => r.role === "flagged");
  const editing = decision?.type === "edit";
  const kept = decision?.type === "keep";
  const followOn = issue.title.includes("follows from");
  const current = (f: string): string => {
    const v = flagged ? (flagged as any)[f] : null;
    return v && typeof v === "object" ? v.text : v ?? "";
  };
  return (
    <div className={`card bg-base-100 shadow-sm border ${decision ? "border-success/50" : "border-base-300"}`}>
      <div className="card-body gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-xs opacity-50 tabular">{n}/{total}</span>
          <h3 className="font-semibold">{issue.title}</h3>
          <span className={`badge badge-sm ${issue.severity === "fix" ? "badge-warning" : "badge-info badge-soft"}`}>
            {issue.severity === "fix" ? "likely wrong" : "confirm"}
          </span>
          {issue.origin && (
            <span className="badge badge-ghost badge-sm">
              {issue.origin === "statement" ? "printed on the statement" : issue.origin === "details" ? "statement details" : "our reading"}
            </span>
          )}
          {decision && <span className="badge badge-success badge-sm ml-auto">✓ decided</span>}
        </div>
        <p className="text-sm">{issue.explanation}</p>
        {issue.location && <PageCrop stmtId={stmtId} loc={issue.location} />}
        {!!issue.context?.length && <ContextRows rows={issue.context} />}

        <div className="flex flex-wrap gap-2">
          {issue.suggestions?.map((s) => {
            const on = decision?.type === "suggestion" && decision.id === s.id;
            return (
              <button key={s.id} title={s.why}
                      className={`btn btn-sm ${on ? "btn-primary" : "btn-outline btn-primary"}`}
                      onClick={() => onDecide(on ? undefined : { type: "suggestion", id: s.id })}>
                {s.likely && !on && <span className="badge badge-xs badge-primary">likely</span>}
                {s.label}
              </button>
            );
          })}
          <button className={`btn btn-sm ${kept ? "btn-neutral" : "btn-ghost border-base-300"}`}
                  onClick={() => onDecide(kept ? undefined : { type: "keep" })}>
            {followOn ? "No change needed" : "Keep as printed"}
          </button>
          {!!issue.editable?.length && (
            <button className={`btn btn-sm ${editing ? "btn-secondary" : "btn-ghost border-base-300"}`}
                    onClick={() => onDecide(editing ? undefined : { type: "edit", values: {} })}>
              Edit values
            </button>
          )}
        </div>
        {issue.suggestions?.map((s) =>
          decision?.type === "suggestion" && decision.id === s.id ? (
            <div key={s.id} className="text-xs opacity-70">Why: {s.why}</div>
          ) : null)}
        {editing && (
          <div className="grid gap-2 sm:grid-cols-2 bg-base-200 rounded-box p-3">
            {issue.editable!.map((f) => (
              <label key={f} className="floating-label">
                <span>{FIELD_LABEL[f] ?? f}</span>
                <input className="input input-sm w-full" placeholder={`${FIELD_LABEL[f] ?? f} · now ${current(f) || "—"}`}
                       value={(decision as any).values[f] ?? ""}
                       onChange={(e) => onDecide({ type: "edit", values: { ...(decision as any).values, [f]: e.target.value } })} />
              </label>
            ))}
            <div className="text-xs opacity-60 sm:col-span-2">
              Leave a field empty to keep it. Amounts in rupees, e.g. 1,234.50 — “500 Dr” for an overdrawn balance.
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

export function buildAnswer(req: ReviewRequest, decisions: Record<string, Decision>): ReviewAnswer {
  const rows: RowEdit[] = [];
  const meta: Record<string, string | number> = {};
  const keep: string[] = [];
  let edits = 0;
  for (const issue of req.issues) {
    const d = decisions[issue.id];
    if (!d) continue;
    if (d.type === "keep") keep.push(issue.id);
    if (d.type === "suggestion") {
      const s = issue.suggestions?.find((x) => x.id === d.id);
      if (s?.rows?.length) { rows.push(...s.rows); edits++; }
      if (s?.meta) {
        for (const [k, v] of Object.entries(s.meta)) if (v != null) meta[k] = v as string | number;
        edits++;
      }
    }
    if (d.type === "edit") {
      const vals = Object.fromEntries(Object.entries(d.values).filter(([, v]) => v.trim() !== ""));
      if (!Object.keys(vals).length) continue;
      edits++;
      if (issue.row_idx != null) rows.push({ idx: issue.row_idx, ...vals } as RowEdit);
      else Object.assign(meta, vals);
    }
  }
  const allKept = req.issues.every((i) => decisions[i.id]?.type === "keep");
  if (!edits && allKept) return { action: "accept" } as ReviewAnswer;
  return { action: "correct", rows, keep, ...(Object.keys(meta).length ? { meta: meta as MetaEdit } : {}) } as ReviewAnswer;
}

export default function Review({ stmtId, request, onSubmitted }: {
  stmtId: string; request: ReviewRequest; onSubmitted: () => void;
}) {
  const [decisions, setDecisions] = useState<Record<string, Decision>>({});
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const undecided = request.issues.filter((i) => !decisions[i.id]).length;
  const answer = useMemo(() => buildAnswer(request, decisions), [request, decisions]);

  async function submit() {
    setBusy(true);
    setErr(null);
    try {
      await postJson(`/statements/${stmtId}/resume`, { ...answer, note: note || undefined });
      onSubmitted();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-4">
      {request.previous_answer_error && (
        <div role="alert" className="alert alert-error"><span>{request.previous_answer_error}</span></div>
      )}
      <div role="alert" className="alert alert-warning alert-soft items-start">
        <div>
          <div className="font-semibold">{request.headline}</div>
          <div className="text-sm opacity-80">{request.instructions}</div>
        </div>
      </div>
      <div className="flex flex-wrap gap-2">
        {request.checks.map((c) => (
          <div key={c.key} className="tooltip" data-tip={c.detail}>
            <span className={`badge ${c.status === "pass" ? "badge-success" : c.status === "fail" ? "badge-error" : "badge-ghost"} badge-soft`}>
              {c.status === "pass" ? "✓" : c.status === "fail" ? "✗" : "?"} {c.label}
            </span>
          </div>
        ))}
      </div>

      {request.issues.map((issue, i) => (
        <IssueCard key={issue.id} stmtId={stmtId} issue={issue} n={i + 1} total={request.issues.length}
                   decision={decisions[issue.id]}
                   onDecide={(d) => setDecisions((prev) => {
                     const next = { ...prev };
                     if (d) next[issue.id] = d; else delete next[issue.id];
                     return next;
                   })} />
      ))}

      <div className="card bg-base-100 shadow-sm sticky bottom-2 z-20 border border-base-300">
        <div className="card-body py-3 gap-2 sm:flex-row sm:items-center">
          <div className="text-sm flex-1">
            {undecided ? <><b>{undecided}</b> card{undecided > 1 ? "s" : ""} not decided — they'll be asked again after the re-check.</>
              : <>All cards decided. Your answer is re-checked before saving.</>}
          </div>
          <input className="input input-sm sm:w-56" placeholder="Note (optional)" value={note}
                 onChange={(e) => setNote(e.target.value)} />
          {undecided > 0 && (
            <button className="btn btn-sm btn-ghost border-base-300"
                    onClick={() => setDecisions((prev) => {
                      const next = { ...prev };
                      for (const i of request.issues) if (!next[i.id]) next[i.id] = { type: "keep" };
                      return next;
                    })}>
              Keep all remaining
            </button>
          )}
          <button className="btn btn-sm btn-primary" disabled={busy || undecided === request.issues.length} onClick={submit}>
            {busy && <span className="loading loading-spinner loading-xs" />}
            {answer.action === "accept" ? "Save as printed" : "Apply & re-check"}
          </button>
        </div>
        {err && <div className="alert alert-error mx-4 mb-3 text-sm">{err}</div>}
      </div>
    </div>
  );
}
