"""Ask questions about the ingested statements (terminal stand-in for the Phase 5 chat).

    uv run python scripts/ask.py "How much did I spend on groceries in January?"
    uv run python scripts/ask.py                 # interactive chat (remembers earlier turns)
    uv run python scripts/ask.py --mode rag_only "..."   # sql_only | rag_only | routed

No Groq calls by default (rule router + template answer). --allow-groq uses the LLM router and
answer (2–3 calls per question). Never use Groq with unmasked real statements.
"""

import argparse
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import get_settings
from app.graphs.query import ask, build_query_graph


def show(out: dict) -> None:
    print(f"\n[{out['path']}] {out['answer']}")
    for c in out["citations"][:8]:
        print(f"   ↳ #{c['transaction_id']} {c['date']} {c['amount']} {c['direction']} · "
              f"{c['description'][:60]}")
    tools = ", ".join(r["tool"] for r in out["tool_results"]) or "—"
    print(f"   (plan: {out['plan_source']}, answer: {out['answer_source']}, tools: {tools}, "
          f"retrieved: {len(out['hits'])}, LLM calls: {out['llm_calls']})")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("question", nargs="*")
    ap.add_argument("--mode", default="routed", choices=["routed", "sql_only", "rag_only"])
    ap.add_argument("--allow-groq", action="store_true")
    args = ap.parse_args()
    get_settings().llm_disabled = not args.allow_groq
    if args.question:
        show(ask(build_query_graph(), " ".join(args.question), mode=args.mode))
        return
    from app.graphs.ingestion import postgres_checkpointer
    with postgres_checkpointer() as saver:
        g, thread = build_query_graph(saver), f"chat_{uuid.uuid4().hex[:8]}"
        print("Ask about your statements (empty line to quit).")
        while q := input("\n> ").strip():
            show(ask(g, q, thread_id=thread, mode=args.mode))


if __name__ == "__main__":
    main()
