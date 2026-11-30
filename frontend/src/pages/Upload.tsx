import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiError, postJson, type Example, type Health } from "../api/client";
import { useJobEvents } from "../lib/useJobEvents";
import { EventLog, StageSteps, StatusBanner } from "../components/Progress";

type StartResp = { statement_id: string; status: string; cloud_llm: boolean };

export default function UploadPage() {
  const [params, setParams] = useSearchParams();
  const stmtId = params.get("id");
  const { data: health } = useQuery({ queryKey: ["health"], queryFn: () => api<Health>("/health") });
  const { data: examples } = useQuery({ queryKey: ["examples"], queryFn: () => api<Example[]>("/examples") });
  const [cloud, setCloud] = useState<boolean | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [drag, setDrag] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const qc = useQueryClient();
  const { events, status } = useJobEvents(stmtId);
  const useCloud = cloud ?? health?.cloud_llm_default ?? true;

  useEffect(() => {
    if (["paused", "done", "duplicate", "failed"].includes(status))
      qc.invalidateQueries({ queryKey: ["statements"] });
  }, [status, qc]);

  async function start(run: () => Promise<StartResp>) {
    setBusy(true);
    setError(null);
    try {
      const r = await run();
      setParams({ id: r.statement_id });
      document.getElementById("progress")?.scrollIntoView({ behavior: "smooth", block: "start" });
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        // already running or paused: follow that job instead
        const existing = e.body?.detail?.statement_id;
        setError(`${e.message} — showing its progress.`);
        if (existing) setParams({ id: existing });
      } else setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  const upload = () =>
    file &&
    start(() => {
      const fd = new FormData();
      fd.append("file", file);
      fd.append("use_cloud_llm", String(useCloud));
      return api<StartResp>("/statements", { method: "POST", body: fd });
    });

  return (
    <div className="grid grid-cols-1 gap-6 lg:grid-cols-5">
      {/* ------------------------------------------------ input */}
      <section className="lg:col-span-2 space-y-6 min-w-0">
        <div className="card bg-base-100 shadow-sm">
          <div className="card-body gap-4">
            <h2 className="card-title">Upload a statement</h2>
            <p className="text-sm opacity-70">
              Digital or scanned PDF. It's read, checked, categorised and summarised; anything
              that doesn't add up comes to you for review.
            </p>
            <div
              onDragOver={(e) => { e.preventDefault(); setDrag(true); }}
              onDragLeave={() => setDrag(false)}
              onDrop={(e) => {
                e.preventDefault();
                setDrag(false);
                const f = e.dataTransfer.files?.[0];
                if (f) setFile(f);
              }}
              onClick={() => inputRef.current?.click()}
              onKeyDown={(e) => e.key === "Enter" && inputRef.current?.click()}
              role="button" tabIndex={0}
              className={`border-2 border-dashed rounded-box p-6 text-center cursor-pointer transition ${
                drag ? "border-primary bg-primary/5" : "border-base-300 hover:border-primary/60"}`}
            >
              <div className="text-3xl">📄</div>
              <div className="mt-2 text-sm">
                {file ? <b className="break-all">{file.name}</b> : <>Drop a PDF here or <u>browse</u></>}
              </div>
              <input ref={inputRef} type="file" accept="application/pdf" className="hidden"
                     onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
            </div>
            <label className="flex cursor-pointer items-center justify-between gap-3">
              <span className="text-sm">
                Use the cloud LLM (Groq)
                <span className="block text-xs opacity-60">
                  On: statement text (names, descriptions) is sent to Groq — account and card
                  numbers are hidden first. Off: nothing leaves this Mac. Keep it off for your
                  own real statements.
                </span>
              </span>
              <input type="checkbox" className="toggle toggle-primary" checked={useCloud}
                     onChange={(e) => setCloud(e.target.checked)} />
            </label>
            <button className="btn btn-primary" disabled={!file || busy} onClick={upload}>
              {busy && <span className="loading loading-spinner loading-sm" />} Process statement
            </button>
          </div>
        </div>

        <div className="card bg-base-100 shadow-sm">
          <div className="card-body gap-3">
            <h2 className="card-title">Try an example</h2>
            <p className="text-sm opacity-70">Synthetic statements bundled with the app.</p>
            {!examples?.length && (
              <div className="text-sm opacity-60">
                No examples yet: run <code>uv run python scripts/make_examples.py</code>.
              </div>
            )}
            {examples?.map((ex) => (
              <div key={ex.name} className="border border-base-300 rounded-box p-3 flex gap-3 items-start">
                <div className="flex-1 min-w-0">
                  <div className="font-medium">{ex.title}</div>
                  <div className="text-xs opacity-70">{ex.description}</div>
                  <div className="text-xs mt-1"><span className="opacity-60">Expect:</span> {ex.expect}</div>
                </div>
                <button className="btn btn-sm btn-outline btn-primary" disabled={busy}
                        onClick={() => start(() => postJson<StartResp>(`/examples/${ex.name}`,
                                                                       { use_cloud_llm: useCloud }))}>
                  Try it
                </button>
              </div>
            ))}
          </div>
        </div>
      </section>

      {/* ------------------------------------------------ output */}
      <section id="progress" className="lg:col-span-3 min-w-0 scroll-mt-20">
        <div className="card bg-base-100 shadow-sm">
          <div className="card-body gap-4">
            <h2 className="card-title">Progress</h2>
            {error && <div role="alert" className="alert alert-error alert-soft"><span>{error}</span></div>}
            {!stmtId ? (
              <div className="text-sm opacity-60 py-10 text-center">
                Upload a statement or try an example — each step shows up here as it runs.
              </div>
            ) : (
              <>
                <StageSteps events={events} />
                <StatusBanner id={stmtId} events={events} status={status} />
                <details className="collapse collapse-arrow bg-base-200" open>
                  <summary className="collapse-title text-sm font-medium">What the agents did</summary>
                  <div className="collapse-content"><EventLog events={events} /></div>
                </details>
              </>
            )}
          </div>
        </div>
      </section>
    </div>
  );
}
