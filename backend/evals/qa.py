"""Golden Q&A eval: SQL-only vs RAG-only vs routed hybrid, on a dedicated eval account.

    uv run python -m evals.qa                 # rule router + template answer, no Groq (default)
    uv run python -m evals.qa --rebuild       # regenerate + re-ingest the eval account first

Corpus: one synthetic personal account, 6 months (Jan–Jun 2025), generated deterministically
(seed 4242) into data/qa/, ingested through the real pipeline (skip review, metadata from ground
truth, no LLM) into its own database `bank_agents_eval`, indexed with the real local embedder.
Expected answers come from the generator's ground truth, never from our pipeline.

Scoring (evidence = what the path found: tool results + retrieved chunks):
  aggregate  : every expected amount appears in the evidence (exact paise)
  retrieval  : recall of the expected transactions among the evidence; pass at recall ≥ 0.5
The answer text (template here; LLM in Phase 4b) is checked for the expected amount too.
"""

from __future__ import annotations

import argparse
import json
import re
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path

import psycopg

from app.config import get_settings

SEED, MONTHS, LAYOUT = 4242, 6, "northwind"
EVAL_DB = "bank_agents_eval"


def _paise(v) -> int:
    return round((v or 0) * 100)


# ------------------------------------------------------------------ corpus
def build_corpus(rebuild: bool) -> tuple[str, dict]:
    from app.synthetic.generator import generate_statement
    from app.synthetic.render import BANKS, render

    s = get_settings()
    out = s.data_dir / "qa"
    out.mkdir(parents=True, exist_ok=True)
    pdf, js = out / "eval_account.pdf", out / "eval_account.json"
    if rebuild or not pdf.exists():
        stmt = generate_statement("eval_account", LAYOUT, BANKS[LAYOUT], SEED, months=MONTHS)
        pdf.write_bytes(render(stmt))
        js.write_text(json.dumps(stmt.to_ground_truth(), indent=1))
    return str(pdf), json.loads(js.read_text())


def eval_db_url() -> str:
    base = get_settings().database_url
    with psycopg.connect(base.rsplit("/", 1)[0] + "/postgres", autocommit=True) as c:
        if not c.execute("SELECT 1 FROM pg_database WHERE datname=%s", (EVAL_DB,)).fetchone():
            c.execute(f"CREATE DATABASE {EVAL_DB}")
    return base.rsplit("/", 1)[0] + "/" + EVAL_DB


def ingest(pdf: str, truth: dict, rebuild: bool) -> dict[int, int]:
    """Ingest once (or on --rebuild); return db transaction id → statement row idx."""
    from app.db import connect, migrate
    from app.graphs.ingestion import build_graph, start_ingestion
    from app.schemas.statement import StatementMeta

    with connect() as conn:
        migrate(conn)
        have = conn.execute("SELECT count(*) AS n FROM chunks").fetchone()["n"]
        if rebuild or not have:
            conn.execute("TRUNCATE statements, merchant_cache CASCADE")
            conn.commit()
    if rebuild or not have:
        meta = StatementMeta(bank_name=truth["bank"], account_holder=truth["holder"],
                             account_masked=truth["account_masked"],
                             period_start=truth["period_start"], period_end=truth["period_end"],
                             opening_balance=_paise(truth["opening_balance"]),
                             closing_balance=_paise(truth["closing_balance"]))
        out = start_ingestion(build_graph(), pdf, review_mode="skip",
                              meta_override=meta.model_dump())
        if out["state"]["status"] != "ok":
            raise SystemExit(f"eval account did not ingest cleanly: {out['state']['status']}")
        # The same statement downloaded again (different file bytes) must not double-count:
        # every aggregate question below fails if it does.
        import pymupdf
        again = str(Path(pdf).with_name("eval_account_download2.pdf"))
        doc = pymupdf.open(pdf)
        doc.set_metadata({"title": "downloaded again"})
        doc.save(again)
        out2 = start_ingestion(build_graph(), again, review_mode="skip",
                               meta_override=meta.model_dump())
        if not out2["state"].get("dedupe", {}).get("replaced"):
            raise SystemExit("second download was not recognised as the same statement")
    with connect() as conn:
        ids = {r["id"]: r["idx"] for r in conn.execute(
            "SELECT id, idx FROM transactions WHERE duplicate_of IS NULL")}
    if len(ids) != len(truth["transactions"]):
        raise SystemExit(f"parsed {len(ids)} rows, truth has {len(truth['transactions'])}")
    return ids


# ------------------------------------------------------------------ golden questions
MONTH = {m: date(2025, m, 1).strftime("%B %Y") for m in range(1, 13)}


def golden(truth: dict) -> list[dict]:
    T = truth["transactions"]
    for i, t in enumerate(T):
        t["_i"] = i
    by = defaultdict(list)
    for t in T:
        by[t["category"]].append(t)

    def month(t):
        return int(t["date"][5:7])

    def spend(cat=None, m=None):
        return sum(_paise(t["debit"]) for t in T if (cat is None or t["category"] == cat)
                   and (m is None or month(t) == m) and t["debit"])

    def credit(cat=None, m=None):
        return sum(_paise(t["credit"]) for t in T if (cat is None or t["category"] == cat)
                   and (m is None or month(t) == m) and t["credit"])

    def idx(pred):
        return [t["_i"] for t in T if pred(t)]

    def balance_on(d: str):
        return _paise([t for t in T if t["date"] <= d][-1]["balance"])

    anoms = defaultdict(list)
    for a in truth["anomalies"]:
        anoms[a["type"]] += a["txn_idx"]
    qs: list[dict] = []

    def agg(q, *amounts):
        qs.append({"q": q, "tag": "aggregate", "amounts": list(amounts)})

    def ret(q, ids, **kw):
        if ids:
            qs.append({"q": q, "tag": "retrieval", "idx": ids, **kw,
                       "merchant_of": {str(i): T[i]["merchant"] for i in ids}})

    agg("How much did I spend on groceries in January 2025?", spend("Groceries", 1))
    agg("How much did I spend on dining in February 2025?", spend("Dining", 2))
    agg("What did I spend on transport and fuel in March 2025?", spend("Transport/Fuel", 3))
    agg("How much did I spend in total in April 2025?", spend(None, 4))
    agg("What was my total income in May 2025?", credit(None, 5))
    agg("How much salary did I receive?", credit("Salary"))
    agg("How much rent did I pay?", spend("Housing"))
    agg("How much do my subscriptions cost in total?", spend("Subscriptions"))
    agg("How much cash did I withdraw?", spend("Cash Withdrawal"))
    agg("How much did I pay in bank charges?", spend("Fees/Charges"))
    agg("What was my balance on 15 March 2025?", balance_on("2025-03-15"))
    agg("What was my balance on 30 June 2025?", balance_on("2025-06-30"))

    ret("that transfer to the plumber", idx(lambda t: "PLUMBER" in t["description"]
                                            and t["debit"]))
    ret("the payment to the electrician", idx(lambda t: "ELECTRICIAN" in t["description"]
                                              and t["debit"]))
    ret("what did I pay the maid?", idx(lambda t: "MAID" in t["description"] and t["debit"]))
    ret("Which streaming services am I subscribed to?",
        idx(lambda t: t["merchant"] in ("Netflix", "Spotify", "YouTube Premium", "Hotstar")))
    ret("Find my Amazon purchases", idx(lambda t: t["merchant"] == "Amazon" and t["debit"]))
    ret("Any unusual charges?", sorted({i for v in anoms.values() for i in v}))
    ret("Was I charged twice for anything?", anoms["duplicate_charge"])
    ret("Is there a new recurring payment I should know about?", anoms["new_recurring"])
    ret("When did I pay my electricity bill?", idx(lambda t: t["merchant"] == "BESCOM"))
    ret("show my metro rides", idx(lambda t: t["merchant"] == "Namma Metro"))
    ret("food delivery orders", idx(lambda t: t["merchant"] in ("Swiggy", "Zomato")))
    ret("money friends paid me back", idx(lambda t: "REFUND SPLIT" in t["description"]))
    big = max((t for t in T if t["debit"] and t["category"] == "Shopping"),
              key=lambda t: t["debit"])
    ret(f"what was the ₹{big['debit']:,.2f} payment for?", [big["_i"]])
    qs.append({"q": "How did my spending change after January?", "tag": "retrieval",
               "amounts": [spend(None, m) for m in (2, 3)]})
    for k, q in enumerate(qs, 1):
        q["id"] = f"q{k:02d}"

    # Held-out: written after the first run, never used to tune the router. Reported separately.
    held: list[dict] = []

    def h_agg(q, amount):
        if amount:
            held.append({"q": q, "tag": "aggregate", "amounts": [amount], "heldout": True})

    def h_ret(q, ids):
        if ids:
            held.append({"q": q, "tag": "retrieval", "idx": ids, "heldout": True,
                         "merchant_of": {str(i): T[i]["merchant"] for i in ids}})

    h_agg("What's my total spending on food delivery and restaurants in March 2025?",
          spend("Dining", 3))
    h_agg("How much went to insurance premiums?", spend("Insurance"))
    h_agg("Total EMI paid so far?", spend("EMI/Loans"))
    h_agg("How much interest did the bank pay me?", credit("Interest"))
    h_ret("Show me payments to Ramesh", idx(lambda t: "RAMESH" in t["description"]
                                            and t["debit"]))
    h_ret("Did Netflix charge me?", idx(lambda t: t["merchant"] == "Netflix"))
    h_ret("list the petrol pump payments", idx(lambda t: t["merchant"] == "Indian Oil"))
    h_ret("Which charge looks like a double payment?", anoms["duplicate_charge"])
    h_ret("what did I buy at Croma?", idx(lambda t: t["merchant"] == "Croma"))
    h_ret("my Uber rides in May 2025", idx(lambda t: t["merchant"] == "Uber"
                                           and t["date"].startswith("2025-05")))
    for k, q in enumerate(held, 1):
        q["id"] = f"h{k:02d}"
    return qs + held


# ------------------------------------------------------------------ scoring
_RS = re.compile(r"₹(-?[\d,]+\.\d{2})")
LIST_SIZE = 5  # more expected rows than this → a "which ones" question


def evidence(out: dict, id2idx: dict[int, int]) -> tuple[set[int], set[int]]:
    nums, ids = set(), set()
    for r in out["tool_results"] or []:
        nums |= set(r["numbers"])
        ids |= set(r["transaction_ids"])
        nums |= {round(float(x.replace(",", "")) * 100) for x in _RS.findall(r["summary"])}
    for h in out["hits"] or []:
        nums |= {round(float(x.replace(",", "")) * 100) for x in _RS.findall(h["text"])}
        if h.get("transaction_id"):
            ids.add(h["transaction_id"])
    return nums, {id2idx[i] for i in ids if i in id2idx}


def score(q: dict, out: dict, id2idx: dict[int, int]) -> dict:
    nums, found = evidence(out, id2idx)
    res: dict = {"path": out["path"]}
    if q.get("amounts"):
        res["amounts_found"] = all(a in nums for a in q["amounts"])
        res["answer_has_amount"] = all(amount_in_text(a, out["answer"]) for a in q["amounts"])
    if q.get("idx"):
        want = set(q["idx"])
        res["recall"] = round(len(want & found) / len(want), 3)
        res["precision"] = round(len(want & found) / len(found), 3) if found else 0.0
        cited = {id2idx[c["transaction_id"]] for c in out["citations"]
                 if c["transaction_id"] in id2idx}
        res["cited_recall"] = round(len(want & cited) / len(want), 3)
    res["pass"] = (res.get("amounts_found", True) and res.get("recall", 1.0) >= 0.5)
    # what the person reads: the answer states the amount / cites the right transactions
    if q.get("idx") and len(q["idx"]) > LIST_SIZE:
        # "which ones" questions (many matching rows): a right answer names every expected
        # merchant (in the text or through a citation) and cites mostly right rows; it need not
        # cite every payment. Cited precision guards against citing everything.
        want, mof = set(q["idx"]), q["merchant_of"]
        cited = {id2idx[c["transaction_id"]] for c in out["citations"]
                 if c["transaction_id"] in id2idx}
        named = {mof[str(i)] for i in cited & want}
        text = out["answer"].lower()
        expected = set(mof.values())
        covered = {m for m in expected if m in named or m.lower() in text}
        res["merchant_coverage"] = round(len(covered) / len(expected), 3)
        res["cited_precision"] = round(len(cited & want) / len(cited), 3) if cited else 0.0
        res["answer_pass"] = res["merchant_coverage"] == 1.0 and res["cited_precision"] >= 0.8
    else:
        res["answer_pass"] = (res.get("answer_has_amount", True)
                              and res.get("cited_recall", 1.0) >= 0.5)
    res["plan_source"], res["answer_source"] = out.get("plan_source"), out.get("answer_source")
    res["plan_source_llm"] = out.get("plan_source") == "llm"
    res["llm_calls"] = out.get("llm_calls", 0)
    return res


def amount_in_text(paise: int, text: str) -> bool:
    """'₹1,07,888.58', '107888.58', '₹35,000' (for ₹35,000.00) all count; sign ignored."""
    from app.agents.query import numbers
    want = f"{abs(paise) / 100:.2f}"
    found = numbers(text)
    return want in found or (paise % 100 == 0 and str(abs(paise) // 100) in found)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rebuild", action="store_true")
    ap.add_argument("--modes", default="sql_only,rag_only,routed")
    ap.add_argument("--show", action="store_true", help="print each answer")
    ap.add_argument("--only", default=None, help="comma-separated question ids (smoke runs)")
    ap.add_argument("--llm", action="store_true",
                    help="LLM router + answer (Groq; cached in data/cache/llm). Default modes: "
                         "routed only")
    args = ap.parse_args()
    s = get_settings()
    s.llm_cache_dir = s.data_dir / "cache" / "llm"
    s.database_url = eval_db_url()
    s.llm_disabled = True  # the corpus is ingested without the LLM
    pdf, truth = build_corpus(args.rebuild)
    id2idx = ingest(pdf, truth, args.rebuild)
    s.llm_disabled = not args.llm
    if args.llm and args.modes == "sql_only,rag_only,routed":
        args.modes = "routed"
    qs = golden(truth)
    (s.data_dir / "qa" / "golden.json").write_text(json.dumps(qs, indent=1))
    if args.only:
        qs = [q for q in qs if q["id"] in args.only.split(",")]

    from app.graphs.query import ask, build_query_graph
    g = build_query_graph()
    modes = args.modes.split(",")
    table = defaultdict(lambda: defaultdict(list))
    detail = []
    for q in qs:
        row = {"id": q["id"], "q": q["q"], "tag": q["tag"]}
        for m in modes:
            out = ask(g, q["q"], mode=m)
            r = score(q, out, id2idx)
            row[m] = r
            table[m]["heldout" if q.get("heldout") else q["tag"]].append(r)
            if args.show and m == "routed":
                print(f"\n{q['id']} {q['q']}\n  [{out['path']}] {out['answer'][:300]}")
        detail.append(row)

    def rate(rs, key="pass"):
        return round(sum(bool(r.get(key)) for r in rs) / len(rs), 3) if rs else None

    def mean(rs, key):
        v = [r[key] for r in rs if key in r]
        return round(sum(v) / len(v), 3) if v else None

    summary = {m: {"answer_pass": rate(table[m]["aggregate"] + table[m]["retrieval"],
                                       "answer_pass"),
                   "heldout_answer_pass": rate(table[m]["heldout"], "answer_pass"),
                   "plan_from_llm": rate(table[m]["aggregate"] + table[m]["retrieval"]
                                         + table[m]["heldout"], "plan_source_llm"),
                   "aggregate_pass": rate(table[m]["aggregate"]),
                   "retrieval_pass": rate(table[m]["retrieval"]),
                   "retrieval_mean_recall": mean(table[m]["retrieval"], "recall"),
                   "retrieval_mean_precision": mean(table[m]["retrieval"], "precision"),
                   "overall_pass": rate(table[m]["aggregate"] + table[m]["retrieval"]),
                   "heldout_pass": rate(table[m]["heldout"]),
                   "routed_paths": dict(sorted(
                       defaultdict(int, {p: sum(r["path"] == p for r in
                                                table[m]["aggregate"] + table[m]["retrieval"])
                                         for p in ("sql", "retrieval", "hybrid")}).items()))}
               for m in modes}
    res = {"corpus": {"transactions": len(truth["transactions"]), "months": MONTHS,
                      "seed": SEED},
           "questions": len(qs), "llm": args.llm, "model": s.chat_model if args.llm else None,
           "summary": summary, "detail": detail, "llm_network_calls": _calls()}
    main_qs = [q for q in qs if not q.get("heldout")]
    print(f"\n{len(main_qs)} golden questions "
          f"({sum(q['tag'] == 'aggregate' for q in main_qs)} aggregate, "
          f"{sum(q['tag'] == 'retrieval' for q in main_qs)} retrieval-first) + "
          f"{len(qs) - len(main_qs)} held-out, {len(truth['transactions'])} transactions")
    print(f"{'mode':10} {'aggregate':>10} {'retrieval':>10} {'recall':>8} {'precision':>10} "
          f"{'overall':>8} {'held-out':>9}")
    for m in modes:
        x = summary[m]
        def f(v, w):
            return f"{'—' if v is None else v:>{w}}"
        print(f"{m:10} {f(x['aggregate_pass'], 10)} {f(x['retrieval_pass'], 10)} "
              f"{f(x['retrieval_mean_recall'], 8)} {f(x['retrieval_mean_precision'], 10)} "
              f"{f(x['overall_pass'], 8)} {f(x['heldout_pass'], 9)}")
        print(f"{'':10} answer states the right amount / cites the right rows: "
              f"{x['answer_pass']} (held-out {x['heldout_answer_pass']}); "
              f"plan from LLM: {x['plan_from_llm']}")
    fails = [(d["id"], d["q"]) for d in detail if "routed" in d and not d["routed"]["pass"]]
    if fails:
        print("routed failures:", *(f"{i} {q}" for i, q in fails), sep="\n  ")
    path = s.data_dir / "evals" / (f"{datetime.now():%Y%m%d_%H%M%S}_qa"
                                   + ("_llm" if args.llm else "") + ".json")
    path.write_text(json.dumps(res, indent=1, default=str))
    print(f"→ data/evals/{path.name}")


def _calls() -> dict:
    from app.llm.client import LLMClient
    return {"network": LLMClient.network_calls, "truncated": LLMClient.truncated,
            "rate_limits": LLMClient.rate_limits}


if __name__ == "__main__":
    main()
