"""Statement endpoints: upload, list, detail, progress stream (SSE), review/resume, rows, pages,
insights, delete; plus PATCH /transactions/{id} for category corrections."""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from typing import Annotated, Literal

import pymupdf
from fastapi import APIRouter, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel

from app.api import jobs
from app.config import get_settings
from app.db import connect
from app.schemas.taxonomy import ALL_CATEGORIES
from app.services.review import ReviewAnswer, ReviewRequest, inr, normalise_rupees

router = APIRouter()


def _rt(request: Request) -> jobs.Runtime:
    return request.app.state.rt


def _job_or_404(stmt_id: str) -> dict:
    job = jobs.get_job(stmt_id)
    if not job:
        raise HTTPException(404, f"no statement or upload with id {stmt_id}")
    return job


def _money(p: int | None) -> dict | None:
    return None if p is None else {"paise": p, "text": inr(p)}


# ------------------------------------------------------------------ upload / list / detail
@router.post("/statements", status_code=202)
async def upload(request: Request, file: Annotated[UploadFile, File()],
                 use_cloud_llm: Annotated[bool | None, Form()] = None) -> dict:
    data = await file.read()
    return start_upload(request, data, Path(file.filename or "statement.pdf").name, use_cloud_llm)


def start_upload(request: Request, data: bytes, name: str, use_cloud_llm: bool | None) -> dict:
    """Shared by real uploads and the bundled examples: validate, store, queue."""
    s = get_settings()
    if len(data) > s.max_upload_mb * 1024 * 1024:
        raise HTTPException(413, f"file is larger than {s.max_upload_mb} MB")
    if not data.startswith(b"%PDF-"):
        raise HTTPException(415, "not a PDF")
    sha = hashlib.sha256(data).hexdigest()
    stmt_id = "st_" + sha[:16]  # same rule as app.db.repo.statement_id_for
    up = s.data_dir / "uploads"
    up.mkdir(parents=True, exist_ok=True)
    path = up / f"{sha[:16]}.pdf"
    path.write_bytes(data)
    job = jobs.get_job(stmt_id)
    if job and job["status"] in ("queued", "running", "paused"):
        raise HTTPException(409, {"message": f"this file is already {job['status']}",
                                  "statement_id": stmt_id, "status": job["status"]})
    cloud = s.cloud_llm_default if use_cloud_llm is None else use_cloud_llm
    jobs.start(_rt(request), stmt_id, str(path), name, cloud)
    return {"statement_id": stmt_id, "status": "queued", "cloud_llm": cloud,
            "events": f"/statements/{stmt_id}/events"}


@router.get("/statements")
def list_statements() -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            """SELECT coalesce(s.id, j.statement_id) AS id, coalesce(j.file_name, s.file_name)
                      AS file_name, j.status AS job_status, j.stage, s.status, s.bank,
                      s.account_masked, s.period_start, s.period_end, s.source_type,
                      s.opening_balance, s.closing_balance,
                      coalesce(s.created_at, j.created_at) AS created_at,
                      (SELECT count(*) FROM transactions t WHERE t.statement_id = s.id
                         AND t.duplicate_of IS NULL) AS transactions
               FROM statements s FULL OUTER JOIN jobs j ON j.statement_id = s.id
               ORDER BY created_at DESC""").fetchall()
    for r in rows:
        r["opening_balance"] = _money(r["opening_balance"])
        r["closing_balance"] = _money(r["closing_balance"])
    return rows


@router.get("/statements/{stmt_id}")
def statement_detail(stmt_id: str) -> dict:
    with connect() as conn:
        st = conn.execute("SELECT * FROM statements WHERE id = %s", (stmt_id,)).fetchone()
        job = conn.execute("SELECT * FROM jobs WHERE statement_id = %s", (stmt_id,)).fetchone()
        if not st and not job:
            raise HTTPException(404, f"no statement or upload with id {stmt_id}")
        counts = conn.execute(
            """SELECT count(*) AS rows, count(*) FILTER (WHERE duplicate_of IS NOT NULL)
                      AS duplicate_rows, count(*) FILTER (WHERE user_corrected) AS corrected
               FROM transactions WHERE statement_id = %s""", (stmt_id,)).fetchone()
    if st and job:
        st["file_name"] = job["file_name"]  # the name the person uploaded, not the stored copy
    out = {"id": stmt_id, "job": job, "statement": st, "counts": counts}
    if st:
        st.pop("file_sha256", None)
        for k in ("opening_balance", "closing_balance"):
            st[k] = _money(st[k])
    if job:
        job.pop("file_path", None)
    return out


# ------------------------------------------------------------------ progress (SSE)
def _sse(eid: int, kind: str, data: dict) -> str:
    return f"id: {eid}\nevent: {kind}\ndata: {json.dumps(data, default=str)}\n\n"


@router.get("/statements/{stmt_id}/events")
async def events(stmt_id: str, request: Request,
                 last_event_id: str | None = Header(None, alias="Last-Event-ID"),
                 after: int = Query(0, description="replay events after this id")) -> Response:
    _job_or_404(stmt_id)
    start = int(last_event_id) if last_event_id and last_event_id.isdigit() else after

    async def gen():
        last, idle = start, 0.0
        while True:
            evs = await asyncio.to_thread(jobs.events_after, stmt_id, last)
            for e in evs:
                last = e["id"]
                yield _sse(e["id"], e["kind"], {**e["data"], "ts": e["ts"]})
            # stop only when the NEWEST event is terminal: a replay must pass an earlier pause
            # and reach the resume and the final state
            if evs and evs[-1]["kind"] in jobs.TERMINAL:
                yield f"event: end\ndata: {{\"last\": \"{evs[-1]['kind']}\"}}\n\n"
                return
            if await request.is_disconnected():
                return
            await asyncio.sleep(0.3)
            idle += 0.3
            if idle >= 15:  # keep proxies from closing an idle stream
                idle = 0.0
                yield ": keep-alive\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ------------------------------------------------------------------ review / resume
@router.get("/statements/{stmt_id}/review", response_model=ReviewRequest)
def get_review(stmt_id: str, request: Request) -> dict:
    from app.graphs.ingestion import _snapshot

    job = _job_or_404(stmt_id)
    snap = _snapshot(_rt(request).ingest, stmt_id) if job["status"] == "paused" else None
    if not snap or not snap["interrupt"]:
        raise HTTPException(409, f"statement is {job['status']}, not waiting for review")
    return snap["interrupt"]


@router.post("/statements/{stmt_id}/resume", status_code=202)
def resume(stmt_id: str, answer: ReviewAnswer, request: Request) -> dict:
    job = _job_or_404(stmt_id)
    if job["status"] != "paused":
        raise HTTPException(409, f"statement is {job['status']}, not waiting for review")
    jobs.resume(_rt(request), stmt_id, answer.model_dump(mode="json", exclude_none=True))
    return {"statement_id": stmt_id, "status": "queued",
            "events": f"/statements/{stmt_id}/events"}


# ------------------------------------------------------------------ rows / pages / insights
@router.get("/statements/{stmt_id}/transactions")
def transactions(stmt_id: str, limit: int = Query(200, ge=1, le=1000),
                 offset: int = Query(0, ge=0), include_duplicates: bool = False) -> dict:
    dup = "" if include_duplicates else "AND t.duplicate_of IS NULL"
    with connect() as conn:
        if not conn.execute("SELECT 1 FROM statements WHERE id = %s", (stmt_id,)).fetchone():
            raise HTTPException(404, "statement not saved (yet)")
        rows = conn.execute(
            f"""SELECT t.id, t.idx, t.page, t.date, t.description, t.merchant, t.debit, t.credit,
                       t.balance, c.name AS category, t.category_confidence, t.category_source,
                       t.source, t.user_corrected, t.duplicate_of,
                       coalesce(json_agg(json_build_object('type', a.type,
                                'explanation', a.explanation)) FILTER (WHERE a.id IS NOT NULL),
                                '[]') AS anomalies
                FROM transactions t LEFT JOIN categories c ON c.id = t.category_id
                LEFT JOIN anomalies a ON a.transaction_id = t.id
                WHERE t.statement_id = %s {dup}
                GROUP BY t.id, c.name ORDER BY t.idx LIMIT %s OFFSET %s""",
            (stmt_id, limit, offset)).fetchall()
        total = conn.execute(f"SELECT count(*) AS n FROM transactions t WHERE statement_id = %s "
                             f"{dup}", (stmt_id,)).fetchone()["n"]
    for r in rows:
        for k in ("debit", "credit", "balance"):
            r[k] = _money(r[k]) if r[k] or k == "balance" else None
    return {"total": total, "limit": limit, "offset": offset, "rows": rows}


@router.get("/statements/{stmt_id}/pages/{n}")
def page_png(stmt_id: str, n: int, zoom: float = Query(1.5, ge=0.5, le=4)) -> Response:
    job = _job_or_404(stmt_id)
    try:
        doc = pymupdf.open(job["file_path"])
    except Exception as e:
        raise HTTPException(410, "the uploaded file is no longer available") from e
    if not 1 <= n <= doc.page_count:
        raise HTTPException(404, f"page {n} not found (1–{doc.page_count})")
    png = doc[n - 1].get_pixmap(matrix=pymupdf.Matrix(zoom, zoom)).tobytes("png")
    return Response(png, media_type="image/png",
                    headers={"X-Page-Count": str(doc.page_count),
                             "Cache-Control": "max-age=3600"})


@router.get("/statements/{stmt_id}/insights")
def insights(stmt_id: str) -> dict:
    with connect() as conn:
        s = conn.execute("SELECT * FROM summaries WHERE statement_id = %s", (stmt_id,)).fetchone()
        if not s:
            raise HTTPException(404, "no insights for this statement (not saved yet?)")
        anoms = conn.execute(
            """SELECT a.type, a.score, a.explanation, t.id AS transaction_id, t.date,
                      t.description, t.debit, t.credit
               FROM anomalies a JOIN transactions t ON t.id = a.transaction_id
               WHERE a.statement_id = %s AND t.duplicate_of IS NULL ORDER BY t.date""",
            (stmt_id,)).fetchall()
    for a in anoms:
        a["amount"] = _money(a.pop("debit") or a.pop("credit", 0))
        a["explanation"] = normalise_rupees(a["explanation"] or "")
        a.pop("credit", None)
    return {"statement_id": stmt_id, "period": s["period"], "fact_sheet": s["fact_sheet"],
            "narrative": normalise_rupees(s["narrative"] or ""),
            "narrative_source": s["narrative_source"],
            "anomalies": anoms}


@router.delete("/statements/{stmt_id}")
def delete_statement(stmt_id: str, request: Request) -> dict:
    from app.db.repo import _delete_statements

    rt = _rt(request)
    with connect() as conn:
        job = conn.execute("SELECT * FROM jobs WHERE statement_id = %s", (stmt_id,)).fetchone()
        st = conn.execute("SELECT 1 FROM statements WHERE id = %s", (stmt_id,)).fetchone()
        if not job and not st:
            raise HTTPException(404, f"no statement or upload with id {stmt_id}")
        if job and job["status"] in ("queued", "running"):
            raise HTTPException(409, "statement is still being processed")
        reindex = _delete_statements(conn, [stmt_id])
        conn.execute("DELETE FROM jobs WHERE statement_id = %s", (stmt_id,))
        conn.execute("DELETE FROM ingest_events WHERE statement_id = %s", (stmt_id,))
        conn.commit()
    rt.saver.delete_thread(stmt_id)
    if job:
        Path(job["file_path"]).unlink(missing_ok=True)
    if reindex:
        rt.submit(_reindex, reindex)
    return {"deleted": stmt_id, "reindexed": reindex}


def _reindex(stmt_ids: list[str]) -> None:
    from app.retrieval.chunks import index_statement
    from app.retrieval.embed import get_embedder

    with connect() as conn:
        for sid in stmt_ids:
            index_statement(conn, sid, get_embedder())


# ------------------------------------------------------------------ corrections
class CategoryFix(BaseModel):
    category: Literal[tuple(ALL_CATEGORIES)]  # type: ignore[valid-type]


@router.patch("/transactions/{txn_id}")
def patch_transaction(txn_id: int, fix: CategoryFix, request: Request) -> dict:
    """Correct a category. Applies to every row of the same merchant (direction permitting) and is
    remembered for future statements; rows corrected one by one are left alone."""
    from app.db.repo import correct_category

    with connect() as conn:
        if not conn.execute("SELECT 1 FROM transactions WHERE id = %s", (txn_id,)).fetchone():
            raise HTTPException(404, f"no transaction {txn_id}")
        out = correct_category(conn, txn_id, fix.category)
    _rt(request).submit(_reindex, out["statements"])  # search sees the new category
    return {"transaction_id": txn_id, "category": fix.category, "merchant": out["merchant"],
            "rows_updated": out["rows_updated"], "statements": out["statements"],
            "note": "applied to this merchant's rows and remembered for future statements"}
