"""Does the LLM planner pick the right tool for differently worded questions?

    uv run python -m evals.route_probe        # 8 Groq calls (one plan per phrasing)

Each phrasing has an expected tool. Prints the chosen tool(s) and the score, and saves the
result to data/evals/<ts>_route_probe.json. Uses the main database's statements (bank names).
"""

from __future__ import annotations

import json
from datetime import datetime

from app.agents import query as Q
from app.config import get_settings
from app.db import connect
from app.graphs.query import _span, _statements
from app.llm.client import LLMClient

PROBES = [
    ("list all the salary transactions in metropolitan bank", "search_transactions"),
    ("search transactions in metropolitan bank by category salary", "search_transactions"),
    ("show my salary credits in metropolitan bank", "search_transactions"),
    ("which salary payments did I receive at metropolitan?", "search_transactions"),
    ("give me each salary transaction from metropolitan bank", "search_transactions"),
    ("how much salary did I get in metropolitan bank?", "spend_by_category"),
    ("total salary received in metropolitan bank", "spend_by_category"),
    ("what was my biggest salary credit in metropolitan?", "search_transactions"),
]


def main() -> None:
    s = get_settings()
    with connect() as conn:
        span, _ = _span(conn)
        stmts = _statements(conn)
    stmt_text = "; ".join(f"{r['bank']} · ••{r['account_masked'] or '?'} · "
                          f"{r['period_start']} to {r['period_end']}" for r in stmts)
    llm = LLMClient(s)
    rows, ok = [], 0
    for q, want in PROBES:
        p = Q.llm_plan(llm, q, [], span, stmt_text)
        tools = [c.name for c in p.tool_calls]
        hit = want in tools
        ok += hit
        rows.append({"q": q, "want": want, "got": tools, "intent": getattr(p, "intent", None),
                     "ok": hit})
        print(f"{'✓' if hit else '✗'} {q!r} -> {tools}"
              + (f"   intent: {p.intent!r}" if getattr(p, "intent", None) else ""))
    print(f"\nright tool: {ok}/{len(PROBES)}   (Groq calls: {LLMClient.network_calls})")
    out = s.data_dir / "evals" / f"{datetime.now():%Y%m%d_%H%M%S}_route_probe.json"
    out.write_text(json.dumps({"score": ok, "of": len(PROBES), "detail": rows}, indent=1))


if __name__ == "__main__":
    main()
