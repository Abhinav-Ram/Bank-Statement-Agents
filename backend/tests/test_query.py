"""Phase 3: retrieval index, hybrid search, query agent guardrails and graph B (no network)."""

import json
from datetime import date

import psycopg
import pytest

from app.agents.query import (
    LLMAnswer,
    Plan,
    ToolCall,
    check_answer,
    force_mode,
    llm_answer,
    parse_period,
    rule_plan,
    template_answer,
)
from app.config import get_settings
from app.datasets.truth import iter_dataset
from app.retrieval.hybrid import content_words, numbers_in_query, rrf


# ---------------------------------------------------------------- pure logic
def test_periods_resolve_to_the_data_years():
    assert parse_period("groceries in January", [2025]) == (date(2025, 1, 1), date(2025, 1, 31))
    assert parse_period("spend in feb 2024", [2025]) == (date(2024, 2, 1), date(2024, 2, 29))
    assert parse_period("how did spending change after January?", [2025]) == (date(2025, 2, 1),
                                                                              None)
    assert parse_period("from January to March", [2025]) == (date(2025, 1, 1), date(2025, 3, 31))
    assert parse_period("what did I buy", [2025]) == (None, None)


@pytest.mark.parametrize("q,path,tool", [
    ("How much did I spend on groceries in January?", "sql", "spend_by_category"),
    ("What were my top merchants?", "sql", "top_merchants"),
    ("What was my balance on 15 Jan 2025?", "sql", "balance_on"),
    ("Which subscriptions am I paying for?", "hybrid", "spend_by_category"),
    ("Any unusual charges?", "hybrid", "list_anomalies"),
    ("How did my spending change after January?", "hybrid", "monthly_totals"),
    ("that transfer to the plumber", "hybrid", "search_transactions"),
])
def test_rule_router_picks_a_sensible_path(q, path, tool):
    p = rule_plan(q, [2025])
    assert p.path == path and p.tool_calls[0].name == tool


def test_forced_modes_for_the_comparison():
    p = rule_plan("that transfer to the plumber", [2025])
    assert force_mode(p, "rag_only", "q").tool_calls == []
    s = force_mode(rule_plan("Any unusual charges?", [2025]), "sql_only", "q")
    assert s.search_query is None and s.path == "sql"
    s2 = force_mode(Plan(path="retrieval", search_query="netflix"), "sql_only", "netflix please")
    assert s2.tool_calls[0].name == "search_transactions"  # SQL-only still tries something


def test_rrf_rewards_agreement_and_early_ranks():
    fused = rrf({"vector": [1, 2, 3], "fulltext": [3, 1], "trigram": [4]})
    order = sorted(fused, key=lambda i: -fused[i][0])
    assert order[:2] == [1, 3] and fused[3][1] == {"vector": 3, "fulltext": 1}


def test_query_words_and_amounts():
    assert content_words("How much did I pay the plumber in January?") == ["plumber", "january"]
    assert numbers_in_query("a payment of ₹2,500 in 2025") == [250000]


def test_answer_check_drops_unknown_ids_and_invented_numbers():
    ev = "TOOL spend_by_category: Spent on Groceries: ₹15,822.97 (20 transactions)."
    cited, bad = check_answer("You spent ₹15,822.97 on groceries.", [5, 99], ev, {5}, "q")
    assert cited == [5] and bad == []
    _, bad = check_answer("You spent ₹16,000 on groceries.", [], ev, set(), "q")
    assert bad == ["16000"]


class FakeLLM:
    def __init__(self, answers):
        self.answers, self.usage = list(answers), {"calls": 0}

    def chat_json(self, messages, schema, **_):
        self.usage["calls"] += 1
        return schema.model_validate(self.answers.pop(0))


def test_answer_with_invented_number_is_regenerated_then_rejected():
    ev = "TOOL x: Spent ₹100.00. [7]"
    ok = FakeLLM([{"answer": "₹999 spent", "cited_transaction_ids": [7]},
                  {"answer": "You spent ₹100.00.", "cited_transaction_ids": [7, 8]}])
    _, cited, src = llm_answer(ok, "how much", ev, [], {7})
    assert src == "llm_regenerated" and cited == [7]
    bad = FakeLLM([{"answer": "₹999", "cited_transaction_ids": []}] * 2)
    with pytest.raises(ValueError):
        llm_answer(bad, "how much", ev, [], set())


def test_template_answer_without_llm():
    tr = [{"tool": "spend_by_category", "summary": "Spent ₹5.00.", "transaction_ids": [1],
           "rows": []}]
    hits = [{"transaction_id": 2, "kind": "txn", "text": "05 Jan 2025 · debit ₹5.00 · Shop · x"}]
    text, ids = template_answer(tr, hits)
    assert "Spent ₹5.00." in text and ids == [1, 2]
    assert template_answer([], [])[1] == []


def test_plan_schema_is_strict_compatible():
    from app.llm.client import strict_json_schema
    for m in (Plan, LLMAnswer, ToolCall):
        assert strict_json_schema(m)["additionalProperties"] is False


# ---------------------------------------------------------------- DB: index + graph B
TEST_DB = "bank_agents_test"


def _url():
    base = get_settings().database_url
    try:
        with psycopg.connect(base.rsplit("/", 1)[0] + "/postgres", autocommit=True,
                             connect_timeout=2) as c:
            if not c.execute("SELECT 1 FROM pg_database WHERE datname=%s", (TEST_DB,)).fetchone():
                c.execute(f"CREATE DATABASE {TEST_DB}")
    except psycopg.Error:
        return None
    return base.rsplit("/", 1)[0] + "/" + TEST_DB


URL = _url()
SYN = iter_dataset("synthetic", get_settings().data_dir)
needs_db = pytest.mark.skipif(not URL or not SYN, reason="needs local Postgres + synthetic data")


@pytest.fixture
def loaded(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "database_url", URL)
    monkeypatch.setattr(s, "llm_disabled", True)
    from app.db import connect, migrate
    from app.graphs.ingestion import build_graph, start_ingestion
    with connect() as conn:
        migrate(conn)
        conn.execute("TRUNCATE statements, merchant_cache CASCADE")
        conn.commit()
    tr = next(t for t in SYN if t.id.startswith("northwind_03"))  # 3 months, has a plumber
    out = start_ingestion(build_graph(), str(tr.pdf), review_mode="skip",
                          meta_override=tr.meta.model_dump())
    return out["stmt_id"], json.loads(tr.pdf.with_suffix(".json").read_text())


@needs_db
def test_ingestion_indexes_every_transaction_and_reindex_replaces(loaded):
    from app.db import connect
    from app.retrieval.chunks import index_statement
    from app.retrieval.embed import get_embedder
    stmt_id, truth = loaded
    with connect() as conn:
        n = conn.execute("SELECT count(*) AS n FROM chunks WHERE statement_id=%s AND kind='txn'",
                         (stmt_id,)).fetchone()["n"]
        assert n == len(truth["transactions"])
        before = conn.execute("SELECT count(*) AS n FROM chunks").fetchone()["n"]
        index_statement(conn, stmt_id, get_embedder())
        assert conn.execute("SELECT count(*) AS n FROM chunks").fetchone()["n"] == before


@needs_db
def test_sql_path_answers_an_aggregate_exactly(loaded):
    from app.graphs.query import ask, build_query_graph
    _, truth = loaded
    exp = round(sum(t["debit"] for t in truth["transactions"]
                    if t["category"] == "Groceries" and t["date"].startswith("2025-01")) * 100)
    out = ask(build_query_graph(), "How much did I spend on groceries in January 2025?")
    assert out["path"] == "sql"
    assert out["tool_results"][0]["numbers"][0] == exp


@needs_db
def test_retrieval_finds_the_plumber_and_cites_it(loaded):
    from app.db import connect
    from app.graphs.query import ask, build_query_graph
    _, truth = loaded
    want = [t["description"] for t in truth["transactions"] if "PLUMBER" in t["description"]]
    assert want
    out = ask(build_query_graph(), "that transfer to the plumber", mode="rag_only")
    with connect() as conn:
        descs = {r["description"] for r in conn.execute(
            "SELECT description FROM transactions WHERE id = ANY(%s)",
            ([c["transaction_id"] for c in out["citations"]],))}
    assert set(want) & descs


@needs_db
def test_chat_memory_keeps_earlier_turns(loaded):
    from langgraph.checkpoint.memory import InMemorySaver

    from app.graphs.query import ask, build_query_graph
    g = build_query_graph(InMemorySaver())
    ask(g, "How much did I spend on dining?", thread_id="t1")
    ask(g, "And on groceries?", thread_id="t1")
    hist = g.get_state({"configurable": {"thread_id": "t1"}}).values["history"]
    assert [h["q"] for h in hist] == ["How much did I spend on dining?", "And on groceries?"]


def test_llm_plan_path_is_derived_from_what_will_run():
    from app.agents.query import llm_plan
    llm = FakeLLM([{"a_intent": "find the plumber transfer", "b_tool_calls": [
        {"a_tool": "search_transactions", "text": "plumber"}], "c_search_query": None}])
    p = llm_plan(llm, "that transfer to the plumber", [], "Jan–Jun 2025")
    assert p.path == "sql" and p.search_query is None  # a tool only: no search was asked for
    with_search = llm_plan(FakeLLM([{"a_intent": "find it", "b_tool_calls": [
        {"a_tool": "search_transactions", "text": "plumber"}], "c_search_query": "plumber"}]),
        "that transfer to the plumber", [], "x")
    assert with_search.path == "hybrid"
    p2 = llm_plan(FakeLLM([{"a_intent": "netflix", "b_tool_calls": []}]), "netflix?", [], "x")
    assert p2.path == "retrieval" and p2.search_query == "netflix?"  # never runs nothing


@needs_db
def test_aggregate_answer_still_cites_the_rows_behind_the_total(loaded):
    from app.graphs.query import ask, build_query_graph
    out = ask(build_query_graph(), "How much did I spend on groceries?")
    assert out["citations"]


def test_llm_plan_cannot_hide_rows_with_guessed_filters():
    from app.agents.query import llm_plan
    llm = FakeLLM([{"a_intent": "find the plumber transfer",
                    "b_tool_calls": [{"a_tool": "search_transactions"}],
                    "c_search_query": "transfer to the plumber", "category": "Refunds",
                    "kinds": ["category_summary"]}])
    p = llm_plan(llm, "that transfer to the plumber", [], "2025")
    assert p.tool_calls == [] and p.category is None and p.kinds is None
    assert p.path == "retrieval" and p.search_query == "transfer to the plumber"


@pytest.mark.parametrize("cat,q,ok", [
    ("Salary", "What was my total income in May 2025?", False),
    ("Groceries", "How much did I spend in total in April 2025?", False),
    ("Salary", "How much salary did I receive?", True),
    ("Dining", "food delivery orders", True),
    ("Transfers In", "money friends paid me back", True),
])
def test_llm_cannot_narrow_a_generic_total_to_an_unmentioned_category(cat, q, ok):
    from app.agents.query import category_supported
    assert category_supported(cat, q) is ok


def test_closing_marker_is_read_from_the_printed_cf_row():
    from app.parsing.digital import closing_marker
    assert closing_marker("Statement ends\nC/F 372.67 Dr") == -37267
    assert closing_marker("Balance Carried Forward: 1,23,456.78 Cr") == 12345678
    assert closing_marker("no marker here") is None


BANKS = ["Northwind Bank", "SUMMIT CO-OPERATIVE BANK", "Progressive National Bank"]


@pytest.mark.parametrize("q,bank", [
    ("most expensive transaction in northwind bank", "northwind"),
    ("how much did I spend at summit?", "summit"),
    ("biggest payment in my national bank account", None),  # "national" alone is generic
    ("most expensive transaction", None),
])
def test_rule_router_spots_a_bank_by_its_distinctive_word(q, bank):
    from app.agents.query import bank_in_question
    assert bank_in_question(q, BANKS) == bank


def test_most_expensive_single_transaction_routes_to_largest_first_search():
    p = rule_plan("most expensive transaction in northwind bank", [2025], BANKS)
    (c,) = p.tool_calls
    assert c.name == "search_transactions" and c.sort == "largest"
    assert c.direction == "debit" and c.bank == "northwind" and p.bank == "northwind"
    # "top merchants" still means merchants, not single transactions
    assert rule_plan("biggest merchants", [2025]).tool_calls[0].name == "top_merchants"


@needs_db
def test_bank_filter_and_largest_first(loaded):
    from app.db import connect
    from app.tools.sql_tools import run_tool
    _, truth = loaded
    biggest = max(round((t["debit"] or 0) * 100) for t in truth["transactions"])
    with connect() as conn:
        r = run_tool(conn, "search_transactions", {"bank": "northwind", "sort": "largest",
                                                   "direction": "debit", "limit": 3})
        assert r.numbers[0] == biggest and "in Northwind statements" in r.summary
        assert run_tool(conn, "search_transactions", {"bank": "nosuchbank"}).rows == []
        assert run_tool(conn, "spend_by_category", {"bank": "nosuchbank"}).numbers == [0, 0]


@needs_db
def test_question_naming_a_bank_is_answered_from_that_bank_only(loaded):
    from app.graphs.query import ask, build_query_graph
    _, truth = loaded
    biggest = max(round((t["debit"] or 0) * 100) for t in truth["transactions"])
    out = ask(build_query_graph(), "most expensive transaction in northwind bank")
    assert out["path"] in ("sql", "hybrid")
    assert out["tool_results"][0]["numbers"][0] == biggest


@needs_db
def test_category_total_without_direction_reports_paid_out_and_received_separately(loaded):
    """'salary transactions' with no direction used to sum debits only and answer ₹0."""
    from app.db import connect
    from app.tools.sql_tools import run_tool
    _, truth = loaded
    salary = sum(round((t["credit"] or 0) * 100) for t in truth["transactions"]
                 if t["category"] == "Salary")
    with connect() as conn:
        both = run_tool(conn, "spend_by_category", {"category": "Salary"})
        assert both.numbers == [salary] and "Received (paid in) on Salary" in both.summary
        assert "Spent (paid out) on Salary" in both.summary and both.transaction_ids
        out = run_tool(conn, "spend_by_category", {"category": "Salary", "direction": "debit"})
        assert out.numbers == [] and "₹0.00" in out.summary  # the old behaviour, now explicit
        grocery = run_tool(conn, "spend_by_category", {"category": "Groceries"})
        assert grocery.numbers and "paid out" in grocery.summary


def test_planner_output_is_written_decision_first():
    """Groq writes strict JSON alphabetically: the intent and the tool must sort before every
    filter, so the question's wording picks the tool, not the data pulled from it."""
    from app.agents.query import LLMPlan
    from app.llm.client import strict_json_schema
    sch = strict_json_schema(LLMPlan)
    top = sorted(sch["properties"])
    assert top[0] == "a_intent" and top[1] == "b_tool_calls"
    call = sorted(sch["$defs"]["ToolCall"]["properties"])
    assert call[0] == "a_tool"
    p = LLMPlan.model_validate({"a_intent": "list salary rows", "b_tool_calls": [
        {"a_tool": "search_transactions", "category": "Salary"}]}).to_plan()
    assert p.tool_calls[0].name == "search_transactions" and p.intent == "list salary rows"



@pytest.mark.parametrize("q,bank,acct,keep", [
    ("How much did I spend on groceries in January?", "northwind", "7930", (None, None)),
    ("most expensive transaction in northwind bank", "northwind", None, ("northwind", None)),
    ("salary into my account ending 7930", None, "7930", (None, "7930")),
])
def test_llm_bank_and_account_filters_are_kept_only_when_asked(q, bank, acct, keep):
    from app.agents.query import scope_supported
    assert scope_supported(bank, acct, q, BANKS + ["Northwind Bank"]) == keep


def test_unasked_scope_is_dropped_from_an_llm_plan():
    from app.agents.query import llm_plan
    llm = FakeLLM([{"a_intent": "total", "b_tool_calls": [
        {"a_tool": "spend_by_category", "category": "Groceries", "bank": "northwind",
         "account": "7930"}], "d_bank": "northwind"}])
    p = llm_plan(llm, "How much did I spend on groceries?", [], "x", "", ["Northwind Bank"])
    c = p.tool_calls[0]
    assert c.bank is None and c.account is None and p.bank is None


def test_amount_given_in_paise_by_the_llm_is_corrected_to_rupees():
    from app.agents.query import llm_plan
    llm = FakeLLM([{"a_intent": "find the payment", "b_tool_calls": [
        {"a_tool": "search_transactions", "min_amount": 2500000.0, "max_amount": 2500000.0}]}])
    p = llm_plan(llm, "what was the ₹25,000.00 payment for?", [], "x")
    assert p.tool_calls[0].min_amount == 25000.0 and p.tool_calls[0].max_amount == 25000.0



@needs_db
def test_thin_word_search_gets_the_meaning_search_as_a_safety_net(loaded, monkeypatch):
    """'food delivery' isn't printed in narrations: the word search finds little, so the
    meaning-based search runs on the question too (no extra LLM call)."""
    from app.graphs import query as G
    plan = {"path": "sql", "tool_calls": [{"name": "search_transactions",
                                           "text": "food delivery"}], "search_query": None}
    out = G.act({"question": "food delivery orders", "plan": plan, "events": []})
    ev = out["events"][-1]
    assert out["hits"] and ev.get("fallback_search") is True
    # a word search that finds plenty doesn't trigger it
    plan2 = {"path": "sql", "tool_calls": [{"name": "search_transactions", "category":
                                            "Groceries", "text": "upi"}], "search_query": None}
    out2 = G.act({"question": "upi grocery payments", "plan": plan2, "events": []})
    assert not out2["hits"] and not out2["events"][-1].get("fallback_search")
