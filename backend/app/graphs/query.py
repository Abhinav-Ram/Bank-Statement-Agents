"""Graph B: question → route → act (SQL tools and/or hybrid retrieval) → answer.

    route  : LLM plan (path, tool calls, retrieval query + filters); rule plan without an LLM
    act    : run validated tools / free-form SQL (read-only) and hybrid retrieval
    answer : grounded answer citing transaction ids (LLM + checks, or template)

Chat memory: `history` lives in the checkpointed state (thread id = chat id), so follow-ups
see earlier turns. mode: routed (default) | sql_only | rag_only (eval ablations).
"""

from __future__ import annotations

import logging
import time
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from app.agents.query import (
    Plan,
    evidence_text,
    force_mode,
    llm_answer,
    llm_plan,
    rule_plan,
    template_answer,
)
from app.config import get_settings
from app.llm.client import LLMClient

log = logging.getLogger(__name__)


class QueryState(TypedDict, total=False):
    question: str
    mode: str  # routed | sql_only | rag_only
    cloud_llm: bool  # False: rule router + template answer, nothing sent to Groq
    history: list[dict]  # [{q, a}] previous turns (persisted by the checkpointer)
    plan: dict
    plan_source: str  # llm | rules
    tool_results: list[dict]
    hits: list[dict]
    answer: str
    answer_source: str  # llm | llm_regenerated | template
    citations: list[dict]
    path: str  # sql | retrieval | hybrid (the badge in the UI)
    events: list[dict]
    llm_calls: int


def _llm(state: QueryState | None = None) -> LLMClient | None:
    """None when the LLM is off globally or for this request (cloud_llm=False)."""
    s = get_settings()
    if s.llm_disabled or (state is not None and state.get("cloud_llm") is False):
        return None
    return LLMClient(s)


def _event(state: QueryState, node: str, t0: float, **info: Any) -> list[dict]:
    return [*state.get("events", []), {"node": node, "ms": round((time.perf_counter() - t0) * 1000),
                                       **info}]


def _statements(conn) -> list[dict]:
    """Saved statements as the router should know them: bank, account (last 4), period."""
    return conn.execute(
        """SELECT DISTINCT bank, account_masked, period_start, period_end FROM statements
           WHERE bank IS NOT NULL ORDER BY bank, period_start""").fetchall()


def _span(conn) -> tuple[str, list[int]]:
    r = conn.execute("SELECT min(date) AS a, max(date) AS b FROM transactions").fetchone()
    if not r or not r["a"]:
        return "no data yet", []
    return (f"{r['a']:%d %b %Y} to {r['b']:%d %b %Y}",
            list(range(r["a"].year, r["b"].year + 1)))


def route(state: QueryState) -> QueryState:
    from app.db import connect

    t0 = time.perf_counter()
    with connect() as conn:
        span, years = _span(conn)
        stmts = _statements(conn)
    banks = sorted({r["bank"] for r in stmts})
    stmt_text = "; ".join(
        f"{r['bank']} · ••{(r['account_masked'] or '?')[-4:]} · "
        f"{r['period_start'] or '?'} to {r['period_end'] or '?'}" for r in stmts) or "none"
    llm, source, err = _llm(state), "rules", None
    plan: Plan | None = None
    if llm is not None and state.get("mode", "routed") == "routed":
        try:
            plan, source = llm_plan(llm, state["question"], state.get("history", []), span,
                                    stmt_text, banks), "llm"
        except Exception as e:  # noqa: BLE001 - fall back to rules, never fail the question
            err = f"{type(e).__name__}: {e}"[:200]
    if plan is None:
        plan = rule_plan(state["question"], years, banks)
    plan = force_mode(plan, state.get("mode", "routed"), state["question"])
    return {"plan": plan.model_dump(mode="json"), "plan_source": source, "path": plan.path,
            "llm_calls": (llm.usage["calls"] if llm else 0),
            "events": _event({}, "route", t0, path=plan.path, source=source, error=err,
                             tools=[c.name for c in plan.tool_calls])}


THIN_WORD_SEARCH = 3  # fewer rows than this from a word search → also search by meaning


def act(state: QueryState) -> QueryState:
    from app.agents.query import ToolCall
    from app.db import connect
    from app.retrieval.embed import get_embedder
    from app.retrieval.hybrid import RetrievalFilters, search
    from app.tools.sql_guard import display_rows, run_readonly, rupee_columns
    from app.tools.sql_tools import run_tool

    t0 = time.perf_counter()
    plan = Plan.model_validate(state["plan"])
    results, hits, errors = [], [], []
    with connect() as conn:
        for call in plan.tool_calls:
            call = ToolCall.model_validate(call)
            try:
                if call.name == "free_sql":
                    rows = run_readonly(call.sql or "", limit=50)
                    ints = [v for r in rows for v in r.values() if isinstance(v, int)]
                    results.append({"tool": "free_sql", "args": {"sql": call.sql},
                                    "rows": display_rows(rows, rupee_columns(call.sql or "")),
                                    "transaction_ids": [r["id"] for r in rows
                                                        if isinstance(r.get("id"), int)],
                                    "numbers": ints,
                                    # the query itself is evidence: its filters (bank,
                                    # dates, …) say what the rows are
                                    "summary": (f"Read-only query over the user's statements: "
                                                f"{' '.join((call.sql or '').split())} → "
                                                f"{len(rows)} row(s).")})
                else:
                    results.append(run_tool(conn, call.name, call.args()).model_dump(mode="json"))
            except Exception as e:  # noqa: BLE001 - report, keep other evidence
                errors.append(f"{call.name}: {type(e).__name__}: {str(e)[:150]}")
                conn.rollback()
        # Safety net: a word search (search_transactions with text) that found little — e.g.
        # "food delivery", which narrations never print — also gets the meaning-based search on
        # the question. Local and cheap (embedding + Postgres), no extra LLM call.
        thin = any(r["tool"] == "search_transactions" and r["args"].get("text")
                   and len(r["transaction_ids"]) < THIN_WORD_SEARCH for r in results)
        search_q = plan.search_query or (state["question"] if thin else None)
        if search_q:
            stmt_ids = None
            if plan.bank:  # search only that bank's statements
                stmt_ids = [r["id"] for r in conn.execute(
                    "SELECT id FROM statements WHERE bank ILIKE '%%' || %s || '%%'",
                    (plan.bank,))] or None
            f = RetrievalFilters(date_from=plan.date_from, date_to=plan.date_to,
                                 category=plan.category, kinds=plan.kinds,
                                 statement_ids=stmt_ids)
            hits = [h.model_dump(mode="json") for h in
                    search(conn, search_q, get_embedder(), f, k=8)]
    return {"tool_results": results, "hits": hits,
            "events": [*state.get("events", []),
                       _event({}, "act", t0, tools=len(results), hits=len(hits),
                              fallback_search=(thin and not plan.search_query) or None,
                              errors=errors or None)[0]]}


def answer(state: QueryState) -> QueryState:
    from app.db import connect

    t0 = time.perf_counter()
    results, hits = state.get("tool_results", []), state.get("hits", [])
    allowed = ({i for r in results for i in r["transaction_ids"]}
               | {h["transaction_id"] for h in hits if h.get("transaction_id")})
    llm, err = _llm(state), None
    text, cited, source = None, [], "template"
    if llm is not None and (results or hits):
        try:
            text, cited, source = llm_answer(llm, state["question"], evidence_text(results, hits),
                                             state.get("history", []), allowed)
        except Exception as e:  # noqa: BLE001 - template answer instead
            err = f"{type(e).__name__}: {e}"[:200]
    if text is None:
        text, cited = template_answer(results, hits)
    from app.services.review import normalise_rupees
    text = normalise_rupees(text)  # one ₹ style everywhere (checks already passed)
    if not cited:  # e.g. a total: still show the transactions behind it
        cited = [i for r in results for i in r["transaction_ids"]][:10]
    citations = []
    if cited:
        with connect() as conn:
            rows = {r["id"]: r for r in conn.execute(
                "SELECT id, date, description, merchant, debit, credit FROM transactions "
                "WHERE id = ANY(%s)", (cited,))}
        from app.services.review import inr
        citations = [{"transaction_id": i, "date": rows[i]["date"].isoformat()
                      if rows[i]["date"] else None, "description": rows[i]["description"],
                      "amount": inr(rows[i]["debit"] or rows[i]["credit"]),
                      "direction": "debit" if rows[i]["debit"] else "credit"}
                     for i in cited if i in rows]
    calls = state.get("llm_calls", 0) + (llm.usage["calls"] if llm else 0)
    return {"answer": text, "answer_source": source, "citations": citations, "llm_calls": calls,
            "history": [*state.get("history", []), {"q": state["question"], "a": text}][-10:],
            "events": [*state.get("events", []),
                       _event({}, "answer", t0, source=source, cited=len(citations),
                              error=err)[0]]}


def build_query_graph(checkpointer=None):
    g = StateGraph(QueryState)
    g.add_node("route", route)
    g.add_node("act", act)
    g.add_node("answer", answer)
    g.add_edge(START, "route")
    g.add_edge("route", "act")
    g.add_edge("act", "answer")
    g.add_edge("answer", END)
    return g.compile(checkpointer=checkpointer)


def ask(graph, question: str, thread_id: str | None = None, mode: str = "routed",
        cloud_llm: bool | None = None) -> dict:
    """One question. With a checkpointer and a thread id, earlier turns are remembered."""
    cfg = {"configurable": {"thread_id": thread_id}} if thread_id else {}
    cfg |= {"run_name": "chat", "tags": [t for t in (thread_id,) if t]}
    init = {"question": question, "mode": mode, "events": [], "llm_calls": 0}
    if cloud_llm is not None:
        init["cloud_llm"] = cloud_llm
    out = graph.invoke(init, cfg)
    return {k: out.get(k) for k in ("answer", "citations", "path", "plan", "plan_source",
                                    "answer_source", "tool_results", "hits", "events",
                                    "llm_calls")}
