// Live pipeline progress for one statement (SSE from GET /statements/{id}/events).
// The server ends the stream with an `end` event once the newest event is terminal
// (paused/done/duplicate/failed); we close the EventSource there (otherwise the browser would
// reconnect forever). `restart()` reopens it after
// the last seen event, e.g. after a resume.
import { useCallback, useEffect, useRef, useState } from "react";
import { API, type JobEvent } from "../api/client";

const KINDS = ["queued", "running", "resumed", "node", "paused", "done", "duplicate", "failed"];
export const TERMINAL = new Set(["paused", "done", "duplicate", "failed"]);

export function useJobEvents(stmtId: string | null) {
  const [events, setEvents] = useState<JobEvent[]>([]);
  const [open, setOpen] = useState(false);
  const lastId = useRef(0);
  const es = useRef<EventSource | null>(null);

  const connect = useCallback((id: string, after: number) => {
    es.current?.close();
    const src = new EventSource(`${API}/statements/${id}/events?after=${after}`);
    es.current = src;
    setOpen(true);
    for (const kind of KINDS) {
      src.addEventListener(kind, (e) => {
        const me = e as MessageEvent;
        const eid = Number(me.lastEventId);
        if (eid <= lastId.current) return;
        lastId.current = eid;
        setEvents((prev) => [...prev, { id: eid, kind, data: JSON.parse(me.data) }]);
      });
    }
    // The server sends `end` when its newest event is terminal (paused/done/…). Closing on the
    // first terminal event instead would stop a replay at an earlier pause.
    src.addEventListener("end", () => {
      src.close();
      setOpen(false);
    });
    src.onerror = () => {
      // network hiccup: the browser retries with Last-Event-ID; nothing to do
    };
  }, []);

  useEffect(() => {
    lastId.current = 0;
    setEvents([]);
    if (stmtId) connect(stmtId, 0);
    return () => es.current?.close();
  }, [stmtId, connect]);

  const restart = useCallback(() => {
    if (stmtId) connect(stmtId, lastId.current);
  }, [stmtId, connect]);

  const last = [...events].reverse().find((e) => e.kind !== "node");
  const status = last?.kind ?? (stmtId ? "connecting" : "idle");
  return { events, status, open, restart };
}

// Pipeline stages as the person sees them (node names → step).
export const STAGES: { key: string; label: string; nodes: string[] }[] = [
  { key: "read", label: "Read", nodes: ["parse"] },
  { key: "details", label: "Details", nodes: ["extract_metadata", "repair_ambiguous"] },
  { key: "check", label: "Check", nodes: ["validate", "retry"] },
  { key: "review", label: "Review", nodes: ["human_review"] },
  { key: "save", label: "Save", nodes: ["finalize", "persist"] },
  { key: "categorize", label: "Categorise", nodes: ["categorize"] },
  { key: "anomaly", label: "Anomalies", nodes: ["anomaly"] },
  { key: "summarize", label: "Summary", nodes: ["summarize"] },
  { key: "index", label: "Index", nodes: ["index"] },
];

export function stageState(events: JobEvent[]) {
  const seen = new Set(events.filter((e) => e.kind === "node").map((e) => e.data.node));
  const paused = events.some((e) => e.kind === "paused");
  return STAGES.map((s) => ({
    ...s,
    done: s.nodes.some((n) => seen.has(n)) || (s.key === "review" && paused),
  }));
}
