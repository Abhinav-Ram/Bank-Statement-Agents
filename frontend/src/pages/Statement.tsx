import { useEffect } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type ReviewRequest, type StatementDetail } from "../api/client";
import { period, titleCase } from "../lib/format";
import { useJobEvents } from "../lib/useJobEvents";
import { EventLog, StageSteps, StatusBanner } from "../components/Progress";
import { StatusBadge } from "./Statements";
import Overview from "./Overview";
import Transactions from "./Transactions";
import Review from "./Review";

const TABS = [
  { key: "overview", label: "Overview" },
  { key: "transactions", label: "Transactions" },
  { key: "review", label: "Review" },
  { key: "timeline", label: "Agent timeline" },
];

export default function StatementPage() {
  const { id = "" } = useParams();
  const [params, setParams] = useSearchParams();
  const qc = useQueryClient();
  const { data: d, error } = useQuery({ queryKey: ["statement", id], queryFn: () => api<StatementDetail>(`/statements/${id}`) });
  const { events, status, restart } = useJobEvents(id);
  const jobStatus = d?.job?.status;
  const paused = status === "paused" || (status === "connecting" && jobStatus === "paused");
  const saved = !!d?.statement;
  const tab = params.get("tab") ?? (paused ? "review" : saved ? "overview" : "timeline");

  const review = useQuery({
    queryKey: ["review", id], enabled: paused,
    queryFn: () => api<ReviewRequest>(`/statements/${id}/review`),
  });

  useEffect(() => {  // a run ended: refresh everything shown
    if (["paused", "done", "duplicate", "failed"].includes(status)) {
      for (const k of ["statement", "review", "insights", "txns"]) qc.invalidateQueries({ queryKey: [k, id] });
      qc.invalidateQueries({ queryKey: ["statements"] });
    }
  }, [status, id, qc]);

  if (error) return <div className="alert alert-error">{(error as Error).message}</div>;
  if (!d) return <span className="loading loading-dots" />;
  const st = d.statement;
  const running = ["queued", "running", "resumed", "connecting"].includes(status) && jobStatus !== "done" && jobStatus !== "paused";

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start gap-3">
        <div className="flex-1 min-w-0">
          <div className="text-sm breadcrumbs py-0"><ul><li><Link to="/statements">Statements</Link></li><li>{d.job?.file_name ?? st?.file_name}</li></ul></div>
          <h1 className="text-2xl font-semibold truncate">{titleCase(st?.bank) || d.job?.file_name || id}</h1>
          <div className="text-sm opacity-70">
            {st ? <>{period(st.period_start, st.period_end)} · {st.account_masked ? `a/c ••${st.account_masked} · ` : ""}
              {st.source_type} · {d.counts.rows} rows{d.counts.duplicate_rows ? ` (${d.counts.duplicate_rows} already stored)` : ""}
              {d.counts.corrected ? ` · ${d.counts.corrected} corrected by you` : ""}</> : "Not saved yet"}
          </div>
        </div>
        <StatusBadge s={{ job_status: d.job?.status ?? null, status: st?.status ?? null }} />
      </div>

      {(running || (paused && tab !== "review")) && (
        <div className="card bg-base-100 shadow-sm"><div className="card-body gap-3 py-4">
          <StageSteps events={events} />
          <StatusBanner id={id} events={events} status={status} />
        </div></div>
      )}

      <div role="tablist" className="tabs tabs-border">
        {TABS.filter((t) => t.key !== "review" || paused || review.data).map((t) => (
          <button key={t.key} role="tab" className={`tab ${tab === t.key ? "tab-active" : ""}`}
                  disabled={!saved && (t.key === "overview" || t.key === "transactions")}
                  onClick={() => setParams({ tab: t.key })}>
            {t.label}{t.key === "review" && paused && <span className="badge badge-warning badge-xs ml-1">!</span>}
          </button>
        ))}
      </div>

      {tab === "overview" && saved && <Overview id={id} />}
      {tab === "transactions" && saved && <Transactions id={id} />}
      {tab === "review" && (
        paused ? (review.data ? <Review key={review.dataUpdatedAt} stmtId={id} request={review.data}
                                        onSubmitted={() => { restart(); setParams({ tab: "timeline" }); }} />
                              : <span className="loading loading-dots" />)
               : <div className="alert alert-success alert-soft">Nothing waiting for review.</div>
      )}
      {tab === "timeline" && (
        <div className="card bg-base-100 shadow-sm"><div className="card-body">
          <h3 className="card-title text-base">What the agents did</h3>
          <p className="text-sm opacity-70">Every step of the last runs, with timings — retries, review rounds and LLM use included.</p>
          {events.length ? <EventLog events={events} /> : <p className="text-sm opacity-60">No recorded run for this statement (saved before the API existed).</p>}
        </div></div>
      )}
    </div>
  );
}
