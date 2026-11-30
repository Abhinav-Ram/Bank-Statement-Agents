// Evaluation results (GET /evals: the latest result file per eval kind).
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import { pct } from "../lib/format";

type Evals = Record<string, { file: string; result: any }>;

const MODE_LABEL: Record<string, string> = { sql_only: "SQL only", rag_only: "Retrieval only", routed: "Routed (hybrid)" };

function When({ file }: { file?: string }) {
  if (!file) return null;
  const m = /^(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})/.exec(file);
  return <span className="text-xs opacity-50">{m ? `${m[3]}/${m[2]}/${m[1]} ${m[4]}:${m[5]}` : file}</span>;
}

function QA({ off, llm }: { off?: any; llm?: any }) {
  const modes = Object.keys(off?.summary ?? {});
  return (
    <div className="space-y-6">
      <p className="text-sm opacity-70">
        {off?.questions} questions on a 6-month synthetic account with known answers ({off?.corpus?.transactions} transactions).
        Aggregate questions need exact numbers; retrieval-first ones need the right transactions found.
        Held-out questions were never used for tuning.
      </p>
      <div className="overflow-x-auto">
        <table className="table">
          <thead><tr><th>Mode (offline: rules + template)</th><th className="text-right">Aggregate</th><th className="text-right">Retrieval-first</th>
            <th className="text-right">Recall</th><th className="text-right">Overall</th><th className="text-right">Held-out</th></tr></thead>
          <tbody>
            {modes.map((m) => {
              const s = off.summary[m];
              return (
                <tr key={m} className={m === "routed" ? "font-semibold" : ""}>
                  <td>{MODE_LABEL[m] ?? m}</td><td className="text-right">{pct(s.aggregate_pass)}</td>
                  <td className="text-right">{pct(s.retrieval_pass)}</td><td className="text-right">{s.retrieval_mean_recall}</td>
                  <td className="text-right">{pct(s.overall_pass)}</td><td className="text-right">{pct(s.heldout_pass)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {llm && (
        <div className="stats stats-vertical sm:stats-horizontal bg-base-200 w-full">
          <div className="stat"><div className="stat-title">With {llm.model}: right evidence</div>
            <div className="stat-value text-2xl">{pct(llm.summary.routed.overall_pass)}</div>
            <div className="stat-desc">held-out {pct(llm.summary.routed.heldout_pass)}</div></div>
          <div className="stat"><div className="stat-title">Answer is right</div>
            <div className="stat-value text-2xl">{pct(llm.summary.routed.answer_pass)}</div>
            <div className="stat-desc">held-out {pct(llm.summary.routed.heldout_answer_pass)}</div></div>
          <div className="stat"><div className="stat-title">Plans made by the LLM</div>
            <div className="stat-value text-2xl">{pct(llm.summary.routed.plan_from_llm)}</div>
            <div className="stat-desc">recall {llm.summary.routed.retrieval_mean_recall}</div></div>
        </div>
      )}
    </div>
  );
}

function Extraction({ parser, pipeline }: { parser?: any; pipeline?: any }) {
  const rows = (r: any) => Object.entries(r?.aggregate ?? {}) as [string, any][];
  const table = (title: string, r: any, meta: boolean) => r && (
    <div className="space-y-2">
      <h4 className="font-semibold">{title} {r.model && <span className="badge badge-ghost badge-sm">{r.model}</span>}</h4>
      <div className="overflow-x-auto"><table className="table table-sm">
        <thead><tr><th>Dataset</th><th className="text-right">Statements</th><th className="text-right">Row recall</th>
          <th className="text-right">Exact rows</th><th className="text-right">Balance field</th>{meta && <th className="text-right">Details read right</th>}</tr></thead>
        <tbody>{rows(r).map(([ds, a]) => (
          <tr key={ds}><td>{ds}</td><td className="text-right">{a.statements}</td><td className="text-right">{pct(a.row_recall)}</td>
            <td className="text-right">{pct(a.row_exact)}</td><td className="text-right">{pct(a.field_acc?.balance)}</td>
            {meta && <td className="text-right">{a.meta_acc ? pct(Object.values(a.meta_acc as Record<string, number>).reduce((x, y) => x + y, 0) / Object.keys(a.meta_acc).length) : "—"}</td>}</tr>
        ))}</tbody>
      </table></div>
    </div>
  );
  return <div className="space-y-6">{table("Parser only (no LLM)", parser, false)}{table("Full pipeline", pipeline, true)}</div>;
}

function Categories({ rules, llm, llmOnly }: { rules?: any; llm?: any; llmOnly?: any }) {
  const rows: [string, any][] = [["Rules only", rules], ["Rules + LLM for leftovers", llm], ["LLM only (rules off)", llmOnly]];
  return (
    <div className="overflow-x-auto"><table className="table">
      <thead><tr><th>Mode</th><th className="text-right">Accuracy</th><th className="text-right">Transactions</th><th>Most common mix-up</th></tr></thead>
      <tbody>{rows.filter(([, r]) => r).map(([n, r]) => (
        <tr key={n}><td>{n}</td><td className="text-right">{pct(r.category_accuracy)}</td><td className="text-right">{r.transactions}</td>
          <td className="text-sm opacity-70">{r.top_confusions?.[0] ? `${r.top_confusions[0].truth} → ${r.top_confusions[0].pred} (${r.top_confusions[0].n})` : "—"}</td></tr>
      ))}</tbody>
    </table>
    {rules?.anomaly && <p className="text-sm mt-3">Anomaly detection (rules): precision {pct(rules.anomaly.precision)}, seeded anomalies missed: {rules.anomaly.missed_seeded}.</p>}
    </div>
  );
}

export default function EvalsPage() {
  const { data, isLoading, error } = useQuery({ queryKey: ["evals"], queryFn: () => api<Evals>("/evals") });
  const [tab, setTab] = useState("qa");
  if (isLoading) return <span className="loading loading-dots" />;
  if (error) return <div className="alert alert-error">{(error as Error).message}</div>;
  const r = (k: string) => data?.[k]?.result;
  const tabs = [["qa", "Q&A: SQL vs RAG vs hybrid"], ["extraction", "Extraction"], ["categories", "Categories & anomalies"]];
  return (
    <div className="card bg-base-100 shadow-sm"><div className="card-body gap-4">
      <div className="flex flex-wrap items-baseline gap-2 justify-between">
        <h2 className="card-title">Evaluation</h2>
        <When file={data?.[tab === "qa" ? "qa" : tab === "extraction" ? "extraction_pipeline" : "phase2"]?.file} />
      </div>
      <div role="tablist" className="tabs tabs-border">
        {tabs.map(([k, l]) => <button key={k} role="tab" className={`tab ${tab === k ? "tab-active" : ""}`} onClick={() => setTab(k)}>{l}</button>)}
      </div>
      {tab === "qa" && <QA off={r("qa")} llm={r("qa_llm")} />}
      {tab === "extraction" && <Extraction parser={r("extraction_parser")} pipeline={r("extraction_pipeline")} />}
      {tab === "categories" && <Categories rules={r("phase2")} llm={r("phase2_llm")} llmOnly={r("phase2_llm_only")} />}
      <p className="text-xs opacity-50">Regenerate with <code>uv run python -m evals.qa</code>, <code>evals.extraction</code>, <code>evals.phase2</code>, or the Groq run <code>evals.suite_4b</code>.</p>
    </div></div>
  );
}
