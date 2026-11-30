"""POST /chat (SSE: route → act → answer) and GET /evals."""

from __future__ import annotations

import json
import uuid
from typing import Literal

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.config import get_settings

router = APIRouter()


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    thread_id: str | None = Field(None, description="keep the same id for follow-up questions")
    mode: Literal["routed", "sql_only", "rag_only"] = "routed"
    use_cloud_llm: bool | None = None  # default: CLOUD_LLM_DEFAULT


def _sse(kind: str, data: dict) -> str:
    return f"event: {kind}\ndata: {json.dumps(data, default=str)}\n\n"


@router.post("/chat")
def chat(req: ChatRequest, request: Request) -> StreamingResponse:
    rt = request.app.state.rt
    thread = req.thread_id or f"chat_{uuid.uuid4().hex[:10]}"
    cloud = get_settings().cloud_llm_default if req.use_cloud_llm is None else req.use_cloud_llm

    def gen():  # sync generator: Starlette runs it in a worker thread
        yield _sse("thread", {"thread_id": thread, "cloud_llm": cloud})
        cfg = {"configurable": {"thread_id": thread}, "run_name": "chat", "tags": [thread]}
        init = {"question": req.question, "mode": req.mode, "events": [], "llm_calls": 0,
                "cloud_llm": cloud}
        final: dict = {}
        try:
            for chunk in rt.query.stream(init, cfg, stream_mode="updates"):
                for node, upd in chunk.items():
                    upd = upd or {}
                    final |= upd
                    if node == "route":
                        yield _sse("route", {"path": upd.get("path"),
                                             "plan_source": upd.get("plan_source"),
                                             "tools": [c["name"] for c in
                                                       upd.get("plan", {}).get("tool_calls", [])],
                                             "search": upd.get("plan", {}).get("search_query")})
                    elif node == "act":
                        yield _sse("act", {"tool_results": len(upd.get("tool_results", [])),
                                           "hits": len(upd.get("hits", []))})
        except Exception as e:  # noqa: BLE001 - report on the stream, never a broken response
            yield _sse("error", {"error": f"{type(e).__name__}: {e}"[:300]})
            return
        yield _sse("answer", {
            "thread_id": thread, "answer": final.get("answer"),
            "citations": final.get("citations", []), "path": final.get("path"),
            "plan_source": final.get("plan_source"), "answer_source": final.get("answer_source"),
            "intent": (final.get("plan") or {}).get("intent"),
            "tools": [{"tool": r["tool"], "args": r["args"], "summary": r["summary"]}
                      for r in final.get("tool_results", [])],
            "sources": [{"kind": h["kind"], "text": h["text"],
                         "transaction_id": h.get("transaction_id"), "ranks": h.get("ranks")}
                        for h in final.get("hits", [])],
            "llm_calls": final.get("llm_calls", 0),
            "timeline": final.get("events", [])})

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/evals")
def evals() -> dict:
    """Latest result file per eval kind (data/evals/<timestamp>_<kind>[...].json)."""
    d = get_settings().data_dir / "evals"
    latest: dict[str, tuple[str, dict]] = {}
    for f in sorted(d.glob("*.json")) if d.exists() else []:
        kind = f.stem.split("_", 2)[2] if f.stem.count("_") >= 2 else f.stem
        group = ("qa" if kind == "qa" else "qa_llm" if kind == "qa_llm"
                 else "phase2" if kind == "phase2"
                 else "bakeoff" if kind.startswith("bakeoff") else
                 "extraction_pipeline" if kind.startswith("pipeline")
                 else "extraction_parser" if kind.startswith("parser") else kind)
        try:
            data = json.loads(f.read_text())
        except ValueError:
            continue
        if group.endswith("_smoke"):
            continue
        if group.startswith("qa"):
            data = {k: data[k] for k in ("corpus", "questions", "llm", "model", "summary")
                    if k in data}
        if group.startswith("extraction"):
            data = {k: v for k, v in data.items() if k != "statements"}
        latest[group] = (f.name, data)
    return {k: {"file": name, "result": data} for k, (name, data) in sorted(latest.items())}
