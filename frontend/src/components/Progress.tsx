import { Link } from "react-router-dom";
import type { JobEvent } from "../api/client";
import { stageState } from "../lib/useJobEvents";

const NODE_LABEL: Record<string, string> = {
  parse: "Read the PDF", extract_metadata: "Read statement details", repair_ambiguous: "Repair unclear rows",
  validate: "Check the balances", retry: "Re-read rows that don't add up", human_review: "Your review",
  finalize: "Finalise", persist: "Save", categorize: "Categorise", anomaly: "Flag anomalies",
  summarize: "Write the summary", index: "Index for questions",
};

function detail(d: Record<string, any>): string {
  const bits: string[] = [];
  if (d.rows != null && d.node !== "repair_ambiguous") bits.push(`${d.rows} rows`);
  if (d.source) bits.push(typeof d.source === "string" ? d.source : "");
  if (d.ambiguous) bits.push(`${d.ambiguous} unclear`);
  if (d.node === "validate") bits.push(d.ok ? "adds up" : `${d.breaks} row(s) don't add up`);
  if (d.duplicate_rows) bits.push(`${d.duplicate_rows} already stored`);
  if (d.replaced?.length) bits.push("replaced an older copy");
  if (d.sources) bits.push(Object.entries(d.sources).map(([k, v]) => `${v} by ${k}`).join(", "));
  if (d.found != null) bits.push(`${d.found} found`);
  if (d.chunks) bits.push(`${Object.values(d.chunks as Record<string, number>).reduce((a, b) => a + b, 0)} chunks`);
  if (d.corrected != null) bits.push(`${d.corrected} corrected`);
  if (d.accepted) bits.push("kept as printed");
  if (d.error) bits.push(`⚠ ${d.error}`);
  return bits.filter(Boolean).join(" · ");
}

export function StageSteps({ events }: { events: JobEvent[] }) {
  const stages = stageState(events);
  const failed = events.some((e) => e.kind === "failed");
  const done = stages.filter((s) => s.done).length;
  const current = [...stages].reverse().find((s) => s.done);
  return (
    <>
      {/* wide screens: every stage */}
      <ul className="steps w-full text-xs hidden xl:grid">
        {stages.map((s) => (
          <li key={s.key} className={`step ${s.done ? (failed ? "step-error" : "step-primary") : ""}`}>
            {s.label}
          </li>
        ))}
      </ul>
      {/* narrower: compact bar + the current stage */}
      <div className="xl:hidden space-y-1">
        <div className="flex justify-between text-xs">
          <span className="font-medium">{current ? current.label : "Starting"}</span>
          <span className="opacity-60 tabular">step {done} of {stages.length}</span>
        </div>
        <progress className={`progress w-full ${failed ? "progress-error" : "progress-primary"}`}
                  value={done} max={stages.length} />
      </div>
    </>
  );
}

export function EventLog({ events }: { events: JobEvent[] }) {
  const nodes = events.filter((e) => e.kind === "node");
  if (!nodes.length) return null;
  return (
    <ul className="timeline timeline-vertical timeline-compact text-sm">
      {nodes.map((e, i) => (
        <li key={e.id}>
          {i > 0 && <hr className="bg-primary/40" />}
          <div className="timeline-middle">
            <span className={`status ${e.data.error ? "status-warning" : "status-primary"}`} />
          </div>
          <div className="timeline-end mb-2 ml-1">
            <span className="font-medium">{NODE_LABEL[e.data.node] ?? e.data.node}</span>
            <span className="opacity-60 tabular"> · {e.data.ms ?? 0} ms</span>
            <div className="text-xs opacity-70">{detail(e.data)}</div>
          </div>
          {i < nodes.length - 1 && <hr className="bg-primary/40" />}
        </li>
      ))}
    </ul>
  );
}

export function StatusBanner({ id, events, status }: { id: string; events: JobEvent[]; status: string }) {
  const last = [...events].reverse().find((e) => e.kind === status);
  if (status === "paused")
    return (
      <div role="alert" className="alert alert-warning">
        <span><b>Needs your review.</b> {last?.data.headline}</span>
        <Link className="btn btn-sm" to={`/statements/${id}?tab=review`}>Review now</Link>
      </div>
    );
  if (status === "done")
    return (
      <div role="alert" className="alert alert-success">
        <span>
          <b>Done.</b> Saved and analysed
          {last?.data.llm_calls ? ` · ${last.data.llm_calls} LLM call(s)` : " · no LLM calls"}.
        </span>
        <div className="flex gap-2">
          <Link className="btn btn-sm" to={`/statements/${id}`}>Overview</Link>
          <Link className="btn btn-sm btn-primary" to="/chat">Ask a question</Link>
        </div>
      </div>
    );
  if (status === "duplicate")
    return (
      <div role="alert" className="alert alert-info">
        <span>This is a scan of a statement already saved digitally; the digital copy is kept.</span>
        <Link className="btn btn-sm" to={`/statements/${last?.data.duplicate_of}`}>Open it</Link>
      </div>
    );
  if (status === "failed")
    return <div role="alert" className="alert alert-error"><span><b>Failed.</b> {last?.data.error}</span></div>;
  return (
    <div className="flex items-center gap-2 text-sm opacity-80">
      <span className="loading loading-spinner loading-sm" /> Working… ({status})
    </div>
  );
}
