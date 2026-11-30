// Ask questions about your statements. POST /chat streams: thread → route → act → answer.
// The thread (chat memory on the server) and the transcript are kept in this browser.
import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { API, api, type Health } from "../api/client";
import { day } from "../lib/format";

type Citation = { transaction_id: number; date: string | null; description: string; amount: string; direction: string };
type Answer = {
  answer: string; citations: Citation[]; path: string; plan_source: string; answer_source: string;
  intent?: string | null;
  tools: { tool: string; args: Record<string, unknown>; summary: string }[];
  sources: { kind: string; text: string; transaction_id: number | null }[]; llm_calls: number;
};
type Msg = { role: "user"; text: string } | { role: "bot"; steps: string[]; a?: Answer; error?: string };

const EXAMPLES = [
  "How much did I spend on groceries in January?",
  "What are my top merchants?",
  "Which subscriptions am I paying for?",
  "Any unusual charges?",
  "How did my spending change month to month?",
  "Find my Amazon purchases",
];

const PATH: Record<string, { label: string; cls: string; tip: string }> = {
  sql: { label: "SQL tool", cls: "badge-primary", tip: "Answered by a database query: exact numbers" },
  retrieval: { label: "Retrieval", cls: "badge-secondary", tip: "Answered by searching your transactions by meaning" },
  hybrid: { label: "Hybrid", cls: "badge-accent", tip: "Both: a database query and a search by meaning" },
};

function load<T>(k: string, d: T): T {
  try { const v = localStorage.getItem(k); return v ? JSON.parse(v) : d; } catch { return d; }
}
function save(k: string, v: unknown) { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* ignore */ } }

async function* sse(resp: Response) {
  const reader = resp.body!.getReader();
  const dec = new TextDecoder();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    let i;
    while ((i = buf.indexOf("\n\n")) >= 0) {
      const block = buf.slice(0, i);
      buf = buf.slice(i + 2);
      const ev = /^event: (.*)$/m.exec(block)?.[1];
      const data = /^data: (.*)$/m.exec(block)?.[1];
      if (ev && data) yield { ev, data: JSON.parse(data) };
    }
  }
}

function BotMessage({ m }: { m: Extract<Msg, { role: "bot" }> }) {
  const a = m.a;
  return (
    <div className="chat chat-start">
      <div className="chat-bubble bg-base-100 text-base-content shadow-sm max-w-[min(42rem,90%)]">
        {!a && !m.error && (
          <div className="flex items-center gap-2 text-sm opacity-70">
            <span className="loading loading-dots loading-sm" /> {m.steps[m.steps.length - 1] ?? "Thinking…"}
          </div>
        )}
        {m.error && <div className="text-error text-sm">{m.error}</div>}
        {a && (
          <div className="space-y-2">
            <div className="flex flex-wrap gap-1">
              {PATH[a.path] && (
                <span className="tooltip" data-tip={PATH[a.path].tip}>
                  <span className={`badge badge-sm ${PATH[a.path].cls}`}>{PATH[a.path].label}</span>
                </span>
              )}
              <span className="badge badge-sm badge-ghost">
                {a.answer_source.startsWith("llm") ? "LLM answer · numbers checked" : "template answer"}
              </span>
            </div>
            <p className="whitespace-pre-wrap leading-relaxed">{a.answer.replace(/\s*\[\d+\]/g, "")}</p>
            {!!a.citations.length && (
              <div>
                <div className="text-xs opacity-60 mb-1">Based on</div>
                <div className="flex flex-wrap gap-1">
                  {a.citations.slice(0, 12).map((c) => (
                    <div key={c.transaction_id} className="tooltip" data-tip={c.description}>
                      <span className="badge badge-outline badge-sm tabular">
                        {day(c.date)} · {c.direction === "credit" ? "+" : "−"}{c.amount}
                      </span>
                    </div>
                  ))}
                  {a.citations.length > 12 && <span className="badge badge-ghost badge-sm">+{a.citations.length - 12} more</span>}
                </div>
              </div>
            )}
            <details className="collapse collapse-arrow bg-base-200 text-sm">
              <summary className="collapse-title py-2 min-h-0 text-xs">How I answered</summary>
              <div className="collapse-content text-xs space-y-2">
                <div>Plan by the {a.plan_source === "llm" ? "LLM" : "rule router"} · {a.llm_calls} LLM call(s)</div>
                {a.intent && <div>Understood as: <i>{a.intent}</i></div>}
                {a.tools.map((t, i) => (
                  <div key={i}><code className="font-semibold">{t.tool}</code> {JSON.stringify(t.args)}<div className="opacity-70">{t.summary}</div></div>
                ))}
                {!!a.sources.length && (
                  <div>
                    <div className="font-semibold">Retrieved</div>
                    <ul className="list-disc ml-4">{a.sources.slice(0, 6).map((s, i) => <li key={i} className="opacity-80">{s.text}</li>)}</ul>
                  </div>
                )}
              </div>
            </details>
          </div>
        )}
      </div>
    </div>
  );
}

export default function ChatPage() {
  const { data: health } = useQuery({ queryKey: ["health"], queryFn: () => api<Health>("/health") });
  const [msgs, setMsgs] = useState<Msg[]>(() => load("chat.msgs", []));
  const [thread, setThread] = useState<string | null>(() => load("chat.thread", null));
  const [q, setQ] = useState("");
  const [mode, setMode] = useState("routed");
  const [cloud, setCloud] = useState<boolean | null>(null);
  const [busy, setBusy] = useState(false);
  const end = useRef<HTMLDivElement>(null);
  const useCloud = cloud ?? health?.cloud_llm_default ?? true;

  useEffect(() => { save("chat.msgs", msgs.slice(-40)); end.current?.scrollIntoView({ behavior: "smooth" }); }, [msgs]);
  useEffect(() => save("chat.thread", thread), [thread]);

  const patchLast = (f: (m: Extract<Msg, { role: "bot" }>) => Msg) =>
    setMsgs((prev) => [...prev.slice(0, -1), f(prev[prev.length - 1] as Extract<Msg, { role: "bot" }>)]);

  async function ask(question: string) {
    if (!question.trim() || busy) return;
    setQ("");
    setBusy(true);
    setMsgs((p) => [...p, { role: "user", text: question }, { role: "bot", steps: ["Planning…"] }]);
    try {
      const resp = await fetch(`${API}/chat`, {
        method: "POST", headers: { "content-type": "application/json" },
        body: JSON.stringify({ question, thread_id: thread, mode, use_cloud_llm: useCloud }),
      });
      if (!resp.ok) throw new Error((await resp.json()).detail?.[0]?.msg ?? `HTTP ${resp.status}`);
      for await (const { ev, data } of sse(resp)) {
        if (ev === "thread") setThread(data.thread_id);
        if (ev === "route") patchLast((m) => ({ ...m, steps: [...m.steps, `Plan: ${PATH[data.path]?.label ?? data.path}${data.tools?.length ? ` (${data.tools.join(", ")})` : ""} — looking it up…`] }));
        if (ev === "act") patchLast((m) => ({ ...m, steps: [...m.steps, "Writing the answer…"] }));
        if (ev === "answer") patchLast((m) => ({ ...m, a: data }));
        if (ev === "error") patchLast((m) => ({ ...m, error: data.error }));
      }
    } catch (e) {
      patchLast((m) => ({ ...m, error: e instanceof Error ? e.message : String(e) }));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="grid grid-cols-1 gap-6 lg:grid-cols-4">
      <aside className="lg:col-span-1 space-y-4 order-2 lg:order-1 min-w-0">
        <div className="card bg-base-100 shadow-sm"><div className="card-body gap-3 p-4">
          <h3 className="font-semibold">Settings</h3>
          <label className="text-sm">How to answer
            <select className="select select-sm w-full mt-1" value={mode} onChange={(e) => setMode(e.target.value)}>
              <option value="routed">Let the agent decide</option>
              <option value="sql_only">SQL tools only</option>
              <option value="rag_only">Retrieval only</option>
            </select>
          </label>
          <label className="flex cursor-pointer items-center justify-between gap-2 text-sm"
                 title="On: your question and the matching transactions are sent to Groq. Off: answers are built on this Mac.">
            Cloud LLM (Groq)
            <input type="checkbox" className="toggle toggle-sm toggle-primary" checked={useCloud} onChange={(e) => setCloud(e.target.checked)} />
          </label>
          <button className="btn btn-sm btn-ghost border-base-300" onClick={() => { setMsgs([]); setThread(null); }}>New chat</button>
        </div></div>
        <div className="card bg-base-100 shadow-sm"><div className="card-body gap-2 p-4">
          <h3 className="font-semibold">Try asking</h3>
          {EXAMPLES.map((e) => (
            <button key={e} className="btn btn-xs btn-ghost justify-start text-left h-auto py-1 font-normal" disabled={busy} onClick={() => ask(e)}>{e}</button>
          ))}
        </div></div>
      </aside>
      <section className="lg:col-span-3 order-1 lg:order-2 card bg-base-100 shadow-sm min-w-0">
        <div className="card-body p-4 gap-3">
          <div className="min-h-[50vh] max-h-[65vh] overflow-y-auto bg-base-200 rounded-box p-3">
            {!msgs.length && (
              <div className="h-full flex flex-col items-center justify-center text-center opacity-60 py-16 gap-1">
                <div className="text-3xl">💬</div>
                <div>Ask about your statements — totals, merchants, “that payment to the plumber”.</div>
                <div className="text-xs">Answers cite the transactions they're based on.</div>
              </div>
            )}
            {msgs.map((m, i) => m.role === "user"
              ? <div key={i} className="chat chat-end"><div className="chat-bubble chat-bubble-primary">{m.text}</div></div>
              : <BotMessage key={i} m={m} />)}
            <div ref={end} />
          </div>
          <form className="join w-full" onSubmit={(e) => { e.preventDefault(); ask(q); }}>
            <input className="input join-item w-full" placeholder="Ask a question…" value={q}
                   onChange={(e) => setQ(e.target.value)} disabled={busy} maxLength={500} />
            <button className="btn btn-primary join-item" disabled={busy || !q.trim()}>
              {busy ? <span className="loading loading-spinner loading-sm" /> : "Ask"}
            </button>
          </form>
        </div>
      </section>
    </div>
  );
}
