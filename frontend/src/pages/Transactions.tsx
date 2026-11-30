import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, CATEGORIES, postJson, type Txn } from "../api/client";
import { anomalyLabel, day, titleCase } from "../lib/format";

const PAGE = 50;

export default function Transactions({ id }: { id: string }) {
  const [offset, setOffset] = useState(0);
  const [q, setQ] = useState("");
  const [toast, setToast] = useState<string | null>(null);
  const qc = useQueryClient();
  const { data, isLoading } = useQuery({
    queryKey: ["txns", id, offset],
    queryFn: () => api<{ total: number; rows: Txn[] }>(`/statements/${id}/transactions?limit=${PAGE}&offset=${offset}`),
  });
  const fix = useMutation({
    mutationFn: ({ txn, category }: { txn: Txn; category: string }) =>
      postJson<{ merchant: string; rows_updated: number }>(`/transactions/${txn.id}`, { category }, "PATCH"),
    onSuccess: (r, v) => {
      const n = r.rows_updated;
      setToast(`${titleCase(r.merchant || v.txn.description)} → ${v.category} on ${n} row${n === 1 ? "" : "s"}. Remembered for future statements.`);
      setTimeout(() => setToast(null), 3500);
      qc.invalidateQueries({ queryKey: ["txns", id] });
      qc.invalidateQueries({ queryKey: ["insights", id] });
    },
  });
  const rows = useMemo(() => {
    const s = q.trim().toLowerCase();
    return (data?.rows ?? []).filter((t) => !s || `${t.description} ${t.merchant} ${t.category}`.toLowerCase().includes(s));
  }, [data, q]);

  return (
    <div className="card bg-base-100 shadow-sm">
      <div className="card-body gap-3">
        <div className="flex flex-wrap items-center gap-2 justify-between">
          <h3 className="card-title text-base">Transactions {data && <span className="opacity-50 font-normal">({data.total})</span>}</h3>
          <input className="input input-sm w-full sm:w-64" placeholder="Filter this page…" value={q}
                 onChange={(e) => setQ(e.target.value)} />
        </div>
        {isLoading && <span className="loading loading-dots" />}
        <div className="overflow-x-auto">
          <table className="table table-sm table-pin-rows">
            <thead>
              <tr><th>Date</th><th>Description</th><th className="text-right">Debit</th>
                <th className="text-right">Credit</th><th className="text-right hidden md:table-cell">Balance</th><th>Category</th></tr>
            </thead>
            <tbody>
              {rows.map((t) => (
                <tr key={t.id} className={t.anomalies.length ? "bg-warning/10" : ""}>
                  <td className="whitespace-nowrap text-xs">{day(t.date)}</td>
                  <td className="max-w-[18rem]">
                    <div className="truncate" title={t.description}>{titleCase(t.merchant) || t.description}</div>
                    <div className="text-xs opacity-60 truncate">{t.description}</div>
                    <div className="flex gap-1 mt-0.5 flex-wrap">
                      {t.anomalies.map((a) => (
                        <span key={a.type} className="badge badge-warning badge-xs" title={a.explanation ?? ""}>⚑ {anomalyLabel[a.type] ?? a.type}</span>
                      ))}
                      {t.user_corrected && <span className="badge badge-info badge-xs">corrected by you</span>}
                    </div>
                  </td>
                  <td className="text-right tabular whitespace-nowrap">{t.debit?.text ?? ""}</td>
                  <td className="text-right tabular whitespace-nowrap text-success">{t.credit?.text ?? ""}</td>
                  <td className="text-right tabular whitespace-nowrap hidden md:table-cell opacity-70">{t.balance?.text ?? ""}</td>
                  <td>
                    <select className="select select-xs w-36" value={t.category ?? ""} disabled={fix.isPending}
                            title={t.category_source ? `from ${t.category_source}` : ""}
                            onChange={(e) => fix.mutate({ txn: t, category: e.target.value })}>
                      {Object.entries(CATEGORIES).map(([head, cats]) => (
                        <optgroup key={head} label={head}>
                          {cats.map((c) => <option key={c}>{c}</option>)}
                        </optgroup>
                      ))}
                    </select>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {data && data.total > PAGE && (
          <div className="join self-center">
            <button className="join-item btn btn-sm" disabled={offset === 0} onClick={() => setOffset(offset - PAGE)}>«</button>
            <span className="join-item btn btn-sm btn-ghost no-animation tabular">
              {offset + 1}–{Math.min(offset + PAGE, data.total)} of {data.total}
            </span>
            <button className="join-item btn btn-sm" disabled={offset + PAGE >= data.total} onClick={() => setOffset(offset + PAGE)}>»</button>
          </div>
        )}
        {toast && <div className="toast toast-end"><div className="alert alert-success text-sm">{toast}</div></div>}
      </div>
    </div>
  );
}
