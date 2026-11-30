"""Background ingestion jobs: one worker thread, progress events in Postgres, Postgres checkpoints.

A job is one uploaded file (id = statement id = LangGraph thread id). The worker streams the
ingestion graph node by node and writes an event per node; a terminal event closes each run:
paused (review needed) · done · duplicate · failed. Resuming a paused job starts a new run on
the same thread. Events and checkpoints live in Postgres, so a page reload or an API restart
loses nothing that matters (a run interrupted mid-way is marked failed; re-upload it).
"""

from __future__ import annotations

import json
import logging
import traceback
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from app.config import get_settings
from app.db import connect

log = logging.getLogger(__name__)
TERMINAL = {"paused", "done", "duplicate", "failed"}


class Runtime:
    """Process-wide state: connection pool, checkpointer, compiled graphs, the worker."""

    def __init__(self, inline: bool = False):
        from langgraph.checkpoint.postgres import PostgresSaver

        from app.graphs.ingestion import build_graph
        from app.graphs.query import build_query_graph

        self.pool = ConnectionPool(get_settings().database_url, min_size=1, max_size=6,
                                   kwargs={"autocommit": True, "prepare_threshold": 0,
                                           "row_factory": dict_row}, open=True)
        self.saver = PostgresSaver(self.pool)
        self.saver.setup()
        self.ingest = build_graph(checkpointer=self.saver)
        self.query = build_query_graph(checkpointer=self.saver)
        self.inline = inline  # tests: run jobs in the calling thread
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ingest")

    def close(self) -> None:
        self.worker.shutdown(wait=False, cancel_futures=True)
        self.pool.close()

    def submit(self, fn, *args) -> None:
        if self.inline:
            fn(*args)
        else:
            self.worker.submit(fn, *args)


# ------------------------------------------------------------------ events / job rows
def emit(stmt_id: str, kind: str, data: dict | None = None, *, status: str | None = None,
         stage: str | None = None, error: str | None = None) -> int:
    with connect() as conn:
        eid = conn.execute(
            "INSERT INTO ingest_events (statement_id, kind, data) VALUES (%s, %s, %s) RETURNING id",
            (stmt_id, kind, Jsonb(json.loads(json.dumps(data or {}, default=str))))
        ).fetchone()["id"]
        sets, vals = ["updated_at = now()"], []
        for col, v in (("status", status), ("stage", stage), ("error", error)):
            if v is not None:
                sets.append(f"{col} = %s")
                vals.append(v)
        conn.execute(f"UPDATE jobs SET {', '.join(sets)} WHERE statement_id = %s",
                     (*vals, stmt_id))
        conn.commit()
    return eid


def events_after(stmt_id: str, after: int) -> list[dict]:
    with connect() as conn:
        return conn.execute(
            "SELECT id, kind, data, ts FROM ingest_events WHERE statement_id = %s AND id > %s "
            "ORDER BY id", (stmt_id, after)).fetchall()


def get_job(stmt_id: str) -> dict | None:
    with connect() as conn:
        return conn.execute("SELECT * FROM jobs WHERE statement_id = %s", (stmt_id,)).fetchone()


# ------------------------------------------------------------------ running the graph
def _cfg(stmt_id: str, run_name: str) -> dict:
    return {"configurable": {"thread_id": stmt_id}, "run_name": run_name,
            "tags": [stmt_id, run_name]}


def run(rt: Runtime, stmt_id: str, inp: Any, run_name: str) -> None:
    """Stream one run of the ingestion graph, writing an event per node and a terminal event."""
    from app.graphs.ingestion import _snapshot

    emit(stmt_id, "running" if run_name == "ingest" else "resumed", {"run": run_name},
         status="running")
    try:
        for chunk in rt.ingest.stream(inp, _cfg(stmt_id, run_name), stream_mode="updates"):
            for node, upd in chunk.items():
                if node.startswith("__"):
                    continue
                evs = (upd or {}).get("events") or []
                info = dict(evs[-1]) if evs and evs[-1].get("node") == node else {"node": node}
                emit(stmt_id, "node", info, stage=node)
        snap = _snapshot(rt.ingest, stmt_id)
        if snap["interrupt"]:
            req = snap["interrupt"]
            emit(stmt_id, "paused", {"headline": req.get("headline"),
                                     "issues": len(req.get("issues", [])),
                                     "error": req.get("previous_answer_error")},
                 status="paused", stage="human_review")
            return
        st = snap["state"]
        if st.get("status") == "duplicate":
            emit(stmt_id, "duplicate", {"duplicate_of": st.get("duplicate_of")},
                 status="duplicate")
        elif st.get("status") == "needs_ocr":
            emit(stmt_id, "failed", {"error": "scanned pages but no OCR engine available"},
                 status="failed", error="needs_ocr")
        else:
            emit(stmt_id, "done", {"status": st.get("status"),
                                   "dedupe": st.get("dedupe"),
                                   "llm_calls": st.get("llm_calls"), "tokens": st.get("tokens")},
                 status="done")
    except Exception as e:  # noqa: BLE001 - every failure must reach the UI as an event
        log.error("job %s failed: %s", stmt_id, traceback.format_exc())
        emit(stmt_id, "failed", {"error": f"{type(e).__name__}: {e}"[:400]}, status="failed",
             error=f"{type(e).__name__}: {e}"[:400])


def start(rt: Runtime, stmt_id: str, pdf: str, file_name: str, cloud_llm: bool) -> None:
    rt.saver.delete_thread(stmt_id)  # a fresh run of this file
    with connect() as conn:
        conn.execute("DELETE FROM ingest_events WHERE statement_id = %s", (stmt_id,))
        conn.execute(
            """INSERT INTO jobs (statement_id, file_name, file_path, status, cloud_llm)
               VALUES (%s, %s, %s, 'queued', %s)
               ON CONFLICT (statement_id) DO UPDATE SET file_name = EXCLUDED.file_name,
                   file_path = EXCLUDED.file_path, status = 'queued', stage = NULL,
                   error = NULL, cloud_llm = EXCLUDED.cloud_llm, updated_at = now()""",
            (stmt_id, file_name, pdf, cloud_llm))
        conn.commit()
    emit(stmt_id, "queued", {"file_name": file_name, "cloud_llm": cloud_llm})
    init = {"pdf": pdf, "stmt_id": stmt_id, "stages": "full", "review_mode": "interrupt",
            "cloud_llm": cloud_llm}
    rt.submit(run, rt, stmt_id, init, "ingest")


def resume(rt: Runtime, stmt_id: str, answer: dict) -> None:
    from langgraph.types import Command

    with connect() as conn:
        conn.execute("UPDATE jobs SET status = 'queued', updated_at = now() "
                     "WHERE statement_id = %s", (stmt_id,))
        conn.commit()
    rt.submit(run, rt, stmt_id, Command(resume=answer), "resume")


def recover(rt: Runtime) -> None:
    """At startup: jobs left queued/running by a previous process. A saved pause is still
    paused; anything else was cut off mid-run."""
    from app.graphs.ingestion import _snapshot

    with connect() as conn:
        stale = conn.execute("SELECT statement_id FROM jobs WHERE status IN ('queued', 'running')"
                             ).fetchall()
    for r in stale:
        sid = r["statement_id"]
        if _snapshot(rt.ingest, sid)["interrupt"]:
            emit(sid, "paused", {"recovered": True}, status="paused")
        else:
            emit(sid, "failed", {"error": "interrupted by an API restart; upload the file again"},
                 status="failed", error="interrupted by restart")
