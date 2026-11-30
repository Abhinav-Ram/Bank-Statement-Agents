import { useQuery } from "@tanstack/react-query";
import { Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { api, type Insights } from "../api/client";
import { anomalyLabel, day, monthLabel, rupees, rupeesShort, titleCase } from "../lib/format";
import { CHART, useTheme } from "../lib/theme";

function Stat({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="stat">
      <div className="stat-title">{label}</div>
      <div className="stat-value text-2xl tabular">{value}</div>
      {hint && <div className="stat-desc">{hint}</div>}
    </div>
  );
}

function TipBox({ active, payload, label }: any) {
  if (!active || !payload?.length) return null;
  return (
    <div className="bg-base-100 border border-base-300 rounded-box px-3 py-2 text-xs shadow">
      <div className="font-medium mb-1">{label}</div>
      {payload.map((p: any) => (
        <div key={p.dataKey} className="flex items-center gap-2 tabular">
          <span className="inline-block w-2.5 h-2.5 rounded-sm" style={{ background: p.color }} />
          <span className="opacity-70">{p.name}</span> <span className="ml-auto">{rupees(p.value)}</span>
        </div>
      ))}
    </div>
  );
}

export default function Overview({ id }: { id: string }) {
  const theme = useTheme();
  const c = CHART[theme];
  const { data, error, isLoading } = useQuery({ queryKey: ["insights", id],
                                                 queryFn: () => api<Insights>(`/statements/${id}/insights`) });
  if (isLoading) return <span className="loading loading-dots" />;
  if (error) return <div className="alert">No insights yet: {String((error as Error).message)}</div>;
  if (!data) return null;
  const fs = data.fact_sheet;
  const spend = fs.by_category.filter((x) => x.head === "Expense").sort((a, b) => b.total - a.total);
  const top = spend.slice(0, 8);
  const rest = spend.slice(8).reduce((s, x) => s + x.total, 0);
  const catData = [...top.map((x) => ({ name: x.category, total: x.total })),
                   ...(rest > 0 ? [{ name: "Other", total: rest }] : [])];
  const months = fs.monthly.map((m) => ({ month: monthLabel(m.month), Income: m.income, Spending: m.expense }));

  return (
    <div className="space-y-6">
      <div className="stats stats-vertical sm:stats-horizontal shadow-sm bg-base-100 w-full">
        <Stat label="Income" value={rupees(fs.totals.income)} />
        <Stat label="Spending" value={rupees(fs.totals.expense)} />
        <Stat label="Net" value={rupees(fs.totals.net)} hint={fs.totals.net >= 0 ? "saved" : "overspent"} />
        <Stat label="Transactions" value={String(fs.totals.transactions)}
              hint={fs.closing_balance != null ? `closing ${rupees(fs.closing_balance)}` : undefined} />
      </div>

      <div className="card bg-base-100 shadow-sm">
        <div className="card-body">
          <div className="flex items-center gap-2">
            <h3 className="card-title text-base">Summary</h3>
            <span className={`badge badge-sm ${data.narrative_source.startsWith("llm") ? "badge-primary badge-soft" : "badge-ghost"}`}>
              {data.narrative_source.startsWith("llm") ? "written by the LLM · numbers checked" : "template"}
            </span>
          </div>
          <p className="leading-relaxed">{data.narrative}</p>
        </div>
      </div>

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        <div className="card bg-base-100 shadow-sm">
          <div className="card-body">
            <h3 className="card-title text-base">Spending by category</h3>
            <div style={{ height: Math.max(180, catData.length * 34) }}>
              <ResponsiveContainer>
                <BarChart data={catData} layout="vertical" margin={{ left: 8, right: 16 }} barCategoryGap={6}>
                  <CartesianGrid horizontal={false} stroke={c.grid} />
                  <XAxis type="number" tickFormatter={(v) => rupeesShort(v)} stroke={c.axis} fontSize={11} />
                  <YAxis type="category" dataKey="name" width={110} stroke={c.axis} fontSize={12} />
                  <Tooltip content={<TipBox />} cursor={{ fill: c.grid, opacity: 0.4 }} />
                  <Bar dataKey="total" name="Spent" fill={c.s1} radius={[0, 4, 4, 0]} />
                </BarChart>
              </ResponsiveContainer>
            </div>
          </div>
        </div>
        <div className="card bg-base-100 shadow-sm">
          <div className="card-body">
            <h3 className="card-title text-base">Income and spending by month</h3>
            <div style={{ height: 260 }}>
              <ResponsiveContainer>
                <BarChart data={months} margin={{ left: 8, right: 8 }} barGap={2}>
                  <CartesianGrid vertical={false} stroke={c.grid} />
                  <XAxis dataKey="month" stroke={c.axis} fontSize={12} />
                  <YAxis tickFormatter={(v) => rupeesShort(v)} stroke={c.axis} fontSize={11} width={80} />
                  <Tooltip content={<TipBox />} cursor={{ fill: c.grid, opacity: 0.4 }} />
                  <Legend wrapperStyle={{ fontSize: 12 }} />
                  <Bar dataKey="Income" fill={c.s1} radius={[4, 4, 0, 0]} />
                  <Bar dataKey="Spending" fill={c.s2} radius={[4, 4, 0, 0]} />
                </BarChart>
              </ResponsiveContainer>
            </div>
          </div>
        </div>
      </div>

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        <div className="card bg-base-100 shadow-sm">
          <div className="card-body">
            <h3 className="card-title text-base">Flagged for a closer look</h3>
            {!data.anomalies.length && <p className="text-sm opacity-60">Nothing unusual.</p>}
            <ul className="space-y-3">
              {data.anomalies.map((a) => (
                <li key={`${a.transaction_id}-${a.type}`} className="flex gap-3 items-start">
                  <span className="badge badge-warning badge-sm mt-0.5 whitespace-nowrap">⚑ {anomalyLabel[a.type] ?? a.type}</span>
                  <div className="text-sm">
                    <div>{a.explanation}</div>
                    <div className="text-xs opacity-60">{day(a.date)} · {a.description} · {a.amount.text}</div>
                  </div>
                </li>
              ))}
            </ul>
          </div>
        </div>
        <div className="card bg-base-100 shadow-sm">
          <div className="card-body">
            <h3 className="card-title text-base">Top merchants</h3>
            <table className="table table-sm">
              <tbody>
                {fs.top_merchants.slice(0, 8).map((m) => (
                  <tr key={m.merchant}>
                    <td>{titleCase(m.merchant)}</td>
                    <td className="text-right opacity-60">{m.count}×</td>
                    <td className="text-right tabular">{rupees(m.total)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </div>
  );
}
