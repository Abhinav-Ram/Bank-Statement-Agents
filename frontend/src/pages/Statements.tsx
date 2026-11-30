import { Link, useNavigate } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type StatementItem } from "../api/client";
import { day, period, titleCase } from "../lib/format";

export function StatusBadge({ s }: { s: Pick<StatementItem, "job_status" | "status"> }) {
  const st = s.job_status ?? (s.status === "ok" ? "done" : s.status ?? "unknown");
  const cls: Record<string, string> = {
    done: "badge-success", paused: "badge-warning", running: "badge-info", queued: "badge-info",
    failed: "badge-error", duplicate: "badge-ghost", awaiting_review: "badge-warning",
  };
  const label: Record<string, string> = { paused: "needs review", awaiting_review: "needs review" };
  return <span className={`badge badge-sm whitespace-nowrap ${cls[st] ?? "badge-ghost"}`}>{label[st] ?? st}</span>;
}

export default function StatementsPage() {
  const nav = useNavigate();
  const qc = useQueryClient();
  const { data, isLoading, error } = useQuery({
    queryKey: ["statements"], queryFn: () => api<StatementItem[]>("/statements"),
    refetchInterval: (q) => (q.state.data?.some((s) => ["queued", "running"].includes(s.job_status ?? "")) ? 3000 : false),
  });
  const del = useMutation({
    mutationFn: (id: string) => api(`/statements/${id}`, { method: "DELETE" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["statements"] }),
  });

  return (
    <div className="card bg-base-100 shadow-sm">
      <div className="card-body">
        <div className="flex items-center justify-between gap-2">
          <h2 className="card-title">Statements</h2>
          <Link to="/" className="btn btn-primary btn-sm">Upload</Link>
        </div>
        {isLoading && <span className="loading loading-dots" />}
        {error && <div className="alert alert-error">{String(error)}</div>}
        {data && !data.length && (
          <div className="py-10 text-center opacity-60">Nothing yet. Upload a statement or try an example.</div>
        )}
        {!!data?.length && (
          <div className="overflow-x-auto">
            <table className="table table-zebra">
              <thead>
                <tr><th>Statement</th><th>Status</th><th className="hidden sm:table-cell">Period</th>
                  <th className="hidden md:table-cell">Account</th><th className="text-right">Rows</th><th /></tr>
              </thead>
              <tbody>
                {data.map((s) => (
                  <tr key={s.id} className="hover:bg-base-200 cursor-pointer" onClick={() => nav(`/statements/${s.id}`)}>
                    <td className="max-w-[14rem]">
                      <div className="font-medium truncate">{titleCase(s.bank) || s.file_name}</div>
                      <div className="text-xs opacity-60 truncate">
                        {s.file_name} · {s.source_type ?? "…"} · added {day(s.created_at)}
                      </div>
                    </td>
                    <td><StatusBadge s={s} /></td>
                    <td className="hidden sm:table-cell text-sm">{period(s.period_start, s.period_end)}</td>
                    <td className="hidden md:table-cell text-sm">{s.account_masked ? `••${s.account_masked}` : "—"}</td>
                    <td className="text-right tabular">{s.transactions ?? "—"}</td>
                    <td className="text-right" onClick={(e) => e.stopPropagation()}>
                      <button className="btn btn-ghost btn-xs" title="Delete"
                              disabled={["queued", "running"].includes(s.job_status ?? "") || del.isPending}
                              onClick={() => confirm(`Delete ${s.file_name}? This removes its transactions too.`) && del.mutate(s.id)}>
                        ✕
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
