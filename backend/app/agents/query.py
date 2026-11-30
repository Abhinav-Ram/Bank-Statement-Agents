"""Query agent pieces: route a question to tools and/or retrieval, then answer from evidence.

route  : LLM picks the path (sql | retrieval | hybrid), tool calls with typed arguments and the
         retrieval query + filters. Without an LLM (or if it fails), keyword rules do the same.
answer : LLM writes the answer from the evidence only, citing transaction ids. Guardrails:
         cited ids must be in the evidence; every number in the answer must appear in the
         evidence (one regeneration, then a deterministic template answer).
"""

from __future__ import annotations

import calendar
import json
import re
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.llm.client import LLMClient
from app.schemas.taxonomy import ALL_CATEGORIES, ANOMALY_TYPES
from app.schemas.taxonomy import INCOME as INCOME_CATS
from app.tools.sql_tools import TOOLS

Path = Literal["sql", "retrieval", "hybrid"]
ToolName = Literal[(*TOOLS, "free_sql")]  # type: ignore[valid-type]


# ------------------------------------------------------------------ plan (LLM I/O schema)
class ToolCall(BaseModel):
    # Groq writes strict-JSON fields in alphabetical order, one token at a time. The tool is
    # named "a_tool" so it is written FIRST (decided from what the question asks), and the
    # filters after it serve that choice. As "name" it came last, after "category" etc. had
    # already been filled in, and the filled-in data decided the tool (Phase 5 finding).
    model_config = ConfigDict(populate_by_name=True)
    name: ToolName = Field(alias="a_tool")  # type: ignore[valid-type]
    category: Literal[tuple(ALL_CATEGORIES)] | None = None  # type: ignore[valid-type]
    text: str | None = Field(None, description="merchant / narration words to search for")
    date_from: str | None = Field(None, description="YYYY-MM-DD")
    date_to: str | None = Field(None, description="YYYY-MM-DD")
    on: str | None = Field(None, description="YYYY-MM-DD, balance_on only")
    min_amount: float | None = Field(None, description="rupees")
    max_amount: float | None = Field(None, description="rupees")
    direction: Literal["debit", "credit"] | None = None
    n: int | None = None
    limit: int | None = None
    sort: Literal["date", "largest"] | None = Field(None, description="search_transactions: "
                                                    "largest = biggest amounts first")
    bank: str | None = Field(None, description="limit to one bank: part of its name")
    account: str | None = Field(None, description="limit to one account: last 4 digits")
    type: Literal[tuple(ANOMALY_TYPES)] | None = None  # type: ignore[valid-type]
    sql: str | None = Field(None, description="free_sql only: one PostgreSQL SELECT")

    def args(self) -> dict:
        return {k: v for k, v in self.model_dump(exclude={"name", "sql"}).items()
                if v is not None}


class Plan(BaseModel):
    path: Path
    tool_calls: list[ToolCall] = Field(default_factory=list, max_length=3)
    search_query: str | None = Field(None, description="what to look for in the transactions")
    date_from: str | None = None
    date_to: str | None = None
    category: Literal[tuple(ALL_CATEGORIES)] | None = None  # type: ignore[valid-type]
    kinds: list[Literal["txn", "month_summary", "category_summary", "anomaly",
                        "narrative"]] | None = None
    bank: str | None = Field(None, description="limit the search to one bank (part of its name)")
    intent: str | None = None  # the LLM planner's reading of the question (shown to the user)


class LLMPlan(BaseModel):
    """What the LLM planner writes. Field names fix the generation order (Groq emits strict JSON
    alphabetically): a_intent → b_tool_calls (each starting with a_tool) → c_search_query →
    d_* filters. Decide what is asked first, then the tools, then the details."""
    model_config = ConfigDict(populate_by_name=True)
    intent: str = Field(alias="a_intent", description="what the user wants, in a few words, "
                        "judged from the question's wording")
    tool_calls: list[ToolCall] = Field(default_factory=list, alias="b_tool_calls",
                                       max_length=3)
    search_query: str | None = Field(None, alias="c_search_query",
                                     description="what to look for in the transactions")
    bank: str | None = Field(None, alias="d_bank",
                             description="limit the search to one bank (part of its name)")
    date_from: str | None = Field(None, alias="d_date_from", description="YYYY-MM-DD")
    date_to: str | None = Field(None, alias="d_date_to", description="YYYY-MM-DD")

    def to_plan(self) -> Plan:  # path is recomputed from content by normalise_plan
        return Plan(path="sql", tool_calls=self.tool_calls, search_query=self.search_query,
                    bank=self.bank, date_from=self.date_from, date_to=self.date_to,
                    intent=self.intent)


# ------------------------------------------------------------------ rule router
MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_name) if m}
MONTHS |= {m.lower(): i for i, m in enumerate(calendar.month_abbr) if m}
CATEGORY_WORDS: list[tuple[str, str]] = [
    (r"grocer", "Groceries"), (r"dining|restaurant|food deliver|eating out|swiggy|zomato",
                               "Dining"),
    (r"fuel|petrol|diesel|transport|travel|cab|uber|metro", "Transport/Fuel"),
    (r"shopping|clothes|amazon|flipkart|myntra", "Shopping"), (r"health|medic|pharma", "Health"),
    (r"utilit|electric|internet|broadband|phone bill|mobile bill", "Utilities"),
    (r"\brent\b|housing", "Housing"), (r"subscription|streaming", "Subscriptions"),
    (r"\bemi\b|loan", "EMI/Loans"), (r"insurance", "Insurance"), (r"educat|school|fees? for",
                                                                   "Education"),
    (r"cash withdraw|\batm\b", "Cash Withdrawal"), (r"bank charge|fees?\b|charges", "Fees/Charges"),
    (r"salary", "Salary"), (r"interest", "Interest"), (r"refund", "Refunds"),
]
AGG = re.compile(r"\b(how much|total|sum|spent|spend|earn|earned|received|income)\b")
TOP = re.compile(r"\b(top|biggest|largest|most)\b.*\b(merchant|where|shop|vendor|payee)s?\b|"
                 r"\bwhere did i spend (the )?most\b")
TREND = re.compile(r"\b(month|monthly|change|changed|trend|compare|compared|after|before|"
                   r"increase|decrease|went up|went down)\b")
ANOM = re.compile(r"\b(unusual|suspicious|anomal|odd|strange|flag|flagged|duplicate|twice|"
                  r"double)\w*")
SUBS = re.compile(r"\b(subscri\w*|streaming|recurring|auto-?debit|mandate)\b")
BAL = re.compile(r"\bbalance\b")
LARGEST = re.compile(r"\b(most expensive|largest|biggest|highest|costliest|priciest|"
                     r"maximum|max)\b.*\b(transactions?|payments?|purchases?|debits?|credits?|"
                     r"expenses?|spends?|charges?|transfers?|deposits?)\b")
GENERIC_BANK_WORDS = {"bank", "banking", "co", "operative", "cooperative", "corporation", "corp",
                      "national", "savings", "ltd", "limited", "of", "india", "the", "and",
                      "first", "city", "union", "federal", "credit", "trust"}


def bank_in_question(q: str, banks: list[str]) -> str | None:
    """'…in northwind bank' → 'northwind' when a saved statement's bank has that distinctive
    word (generic words like 'bank' or 'national' don't count)."""
    ql = q.lower()
    for b in banks:
        for w in re.findall(r"[a-z0-9]+", (b or "").lower()):
            if len(w) >= 4 and w not in GENERIC_BANK_WORDS and re.search(rf"\b{w}\b", ql):
                return w
    return None
DUP = re.compile(r"\b(twice|duplicate\w*|double\w*|charged again)\b")
NEW_REC = re.compile(r"\bnew\b.*\b(recurring|subscription|mandate|auto-?debit)|"
                     r"\b(recurring|subscription)\b.*\b(started|new)\b")
# Merchant names: a question naming one is a text search, not "everything in its category".
MERCHANT_WORDS = {"amazon", "amzn", "flipkart", "myntra", "swiggy", "zomato", "uber", "ola",
                  "netflix", "spotify", "hotstar", "bigbasket", "dmart", "zepto", "croma",
                  "apollo", "airtel", "jio", "bescom", "irctc", "paytm", "phonepe"}
INCOME = re.compile(r"\b(earn|earned|income|received|receive|credited|got paid|salary)\b")


def parse_period(q: str, years: list[int]) -> tuple[date | None, date | None]:
    """'January', 'Jan 2025', 'after January', 'in February 2024' → date range."""
    ql = q.lower()
    found = []
    for m in re.finditer(r"\b(" + "|".join(sorted(MONTHS, key=len, reverse=True))
                         + r")\b(?:\s+(\d{4}))?", ql):
        mon = MONTHS[m.group(1)]
        yr = int(m.group(2)) if m.group(2) else (max(years) if years else date.today().year)
        found.append((yr, mon, m.start()))
    if not found:
        return None, None
    yr, mon, pos = found[0]
    first, last = date(yr, mon, 1), date(yr, mon, calendar.monthrange(yr, mon)[1])
    before = ql[max(0, pos - 12):pos]
    if "after" in before or "since" in before:
        return (date(yr + (mon == 12), mon % 12 + 1, 1) if "after" in before else first), None
    if "before" in before or "until" in before:
        return None, (first if "before" in before else last)
    if len(found) > 1:
        y2, m2, _ = found[-1]
        return first, date(y2, m2, calendar.monthrange(y2, m2)[1])
    return first, last


def parse_day(q: str, years: list[int]) -> date | None:
    m = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(" + "|".join(MONTHS) + r")\w*(?:\s+(\d{4}))?",
                  q.lower())
    if not m:
        return None
    yr = int(m.group(3)) if m.group(3) else (max(years) if years else date.today().year)
    return date(yr, MONTHS[m.group(2)], int(m.group(1)))


def rule_plan(question: str, years: list[int], banks: list[str] | None = None) -> Plan:
    q = question.lower()
    bank = bank_in_question(q, banks or [])
    d0, d1 = parse_period(q, years)
    df, dt = (d0.isoformat() if d0 else None), (d1.isoformat() if d1 else None)
    cat = next((c for pat, c in CATEGORY_WORDS if re.search(pat, q)), None)
    calls: list[ToolCall] = []
    search = None
    kinds = None
    if LARGEST.search(q) and not TOP.search(q):
        income = bool(INCOME.search(q)) or bool(re.search(r"\b(credits?|deposits?)\b", q))
        calls.append(ToolCall(name="search_transactions", sort="largest", limit=5,
                              direction="credit" if income else "debit", category=cat,
                              date_from=df, date_to=dt))
    elif BAL.search(q):
        day = parse_day(q, years) or d1 or d0
        calls.append(ToolCall(name="balance_on", on=(day or date.today()).isoformat()))
    elif DUP.search(q) or NEW_REC.search(q):
        kind = "duplicate_charge" if DUP.search(q) else "new_recurring"
        calls.append(ToolCall(name="list_anomalies", type=kind, date_from=df, date_to=dt))
        search, kinds = question, ["anomaly"]
    elif ANOM.search(q):
        calls.append(ToolCall(name="list_anomalies", date_from=df, date_to=dt))
        search, kinds = question, ["anomaly"]
    elif SUBS.search(q):
        calls.append(ToolCall(name="spend_by_category", category="Subscriptions",
                              date_from=df, date_to=dt))
        search = question
    elif TOP.search(q):
        calls.append(ToolCall(name="top_merchants", n=5, category=cat, date_from=df, date_to=dt,
                              direction="credit" if INCOME.search(q) else "debit"))
    elif TREND.search(q) and not AGG.search(q.replace("spending", "")):
        calls.append(ToolCall(name="monthly_totals", category=cat))
        search, kinds = question, ["month_summary", "narrative"]
    elif AGG.search(q) and (cat or df):
        income = cat in INCOME_CATS or (INCOME.search(q) is not None and not cat)
        calls.append(ToolCall(name="spend_by_category", category=cat, date_from=df, date_to=dt,
                              direction="credit" if income else "debit"))
    else:  # find specific transactions: words from the question, both ways
        from app.retrieval.hybrid import content_words
        words = [w for w in content_words(q) if w not in MONTHS and w != bank
                 and w not in GENERIC_BANK_WORDS]
        named = [w for w in words if w in MERCHANT_WORDS]
        if named:  # "my Amazon purchases" → that merchant, not all Shopping
            calls.append(ToolCall(name="search_transactions", text=" ".join(named),
                                  date_from=df, date_to=dt))
            cat = None
        elif cat:  # "food delivery orders" → list the whole category; retrieval ranks within it
            calls.append(ToolCall(name="search_transactions", category=cat, date_from=df,
                                  date_to=dt, limit=50))
        elif words:
            calls.append(ToolCall(name="search_transactions", text=" ".join(words[:2]),
                                  date_from=df, date_to=dt))
        search = question
    if bank:
        calls = [c.model_copy(update={"bank": bank}) for c in calls]
    path: Path = "hybrid" if calls and search else ("sql" if calls else "retrieval")
    return Plan(path=path, tool_calls=calls, search_query=search, date_from=df, date_to=dt,
                bank=bank,
                category=None if search and cat in (None, "Subscriptions") else cat, kinds=kinds)


def force_mode(plan: Plan, mode: str, question: str) -> Plan:
    """Eval ablations: sql_only drops retrieval; rag_only drops tools."""
    if mode == "sql_only":
        calls = plan.tool_calls
        if not calls:
            from app.retrieval.hybrid import content_words
            calls = [ToolCall(name="search_transactions",
                              text=" ".join(content_words(question)[:2]) or None,
                              date_from=plan.date_from, date_to=plan.date_to)]
        return plan.model_copy(update={"path": "sql", "tool_calls": calls, "search_query": None})
    if mode == "rag_only":
        return plan.model_copy(update={"path": "retrieval", "tool_calls": [],
                                       "search_query": plan.search_query or question})
    return plan


ROUTE_SYSTEM = """You plan how to answer a question about the user's bank transactions (India, ₹).
Ways to answer: the SQL tools for totals/counts/balances/rankings, search for finding
specific or fuzzy transactions by meaning (e.g. "that transfer to the plumber", "streaming
services"), "hybrid" when both help (e.g. subscriptions, unusual charges, how spending changed).
Start with a_intent: one short sentence saying what the user wants (e.g. "list the salary
credits", "total spent on dining in March", "find duplicate charges"); then pick the tools that
serve it.
Tools (arguments are optional filters; amounts in rupees; dates YYYY-MM-DD):
{tools}
free_sql: only if no tool fits; one PostgreSQL SELECT over transactions(id, statement_id, date,
  description, merchant, debit, credit, balance [paise], category_id), categories(id, name),
  anomalies(transaction_id, type, explanation), statements(id, bank, period_start, period_end).
  Money columns are integer paise; leave them as paise (results are shown in ₹ for columns named
  debit/credit/balance or aliased with amount/total/sum/avg/max/min). Match bank names with ILIKE.
"Expensive", "spent", "paid" and "cost" mean debits; "received", "earned" and "income" mean
credits.
Categories: {cats}. Data covers {span}. Resolve month names without a year to that span.
Saved statements (bank · account · period): {stmts}.
Every tool takes bank (part of the bank name, e.g. "northwind") and account (last 4 digits):
set them when the question names a bank or account, and set d_bank for the search too.
search_transactions text matches words printed in the narration (merchant names, UPI
handles). For a concept that isn't printed (food delivery, streaming, fuel), name the merchants
(e.g. text "swiggy zomato") or use the category instead.
The biggest / most expensive single transactions: search_transactions with sort=largest,
direction=debit (credit for "received"), limit 5.
For retrieval set c_search_query (the words to look for) and, only if the question states a
period, d_date_from/d_date_to. search_transactions needs at least one criterion (text, category,
amount or date). Leave every filter and argument null unless the question states it. Use the
chat history to resolve follow-ups ("and in February?")."""


GENERIC_TOTAL = re.compile(r"\b(income|earn\w*|received|spend\w*|spent|expenses?|"
                           r"in total|total)\b")


def category_supported(category: str, question: str) -> bool:
    """Is a category the LLM put on a tool call backed by the question? A generic total
    ("total income in May", "how much did I spend") must not be narrowed to one category the
    question never mentions (Phase 4b: "income" became Salary only, missing freelance).
    Questions without a generic total word keep the LLM's choice ("money friends paid me back"
    → Transfers In)."""
    q = question.lower()
    if category.lower().split("/")[0] in q:
        return True
    if any(c == category and re.search(pat, q) for pat, c in CATEGORY_WORDS):
        return True
    return not GENERIC_TOTAL.search(q)


def scope_supported(bank: str | None, account: str | None, question: str,
                    banks: list[str]) -> tuple[str | None, str | None]:
    """Keep a bank / account filter from the LLM only if the question names it. The saved
    statements are listed in the prompt, and those fields sort first in each tool call, so the
    model tends to fill them in unasked, which would silently limit an answer to one bank."""
    q = question.lower()
    named = bank_in_question(q, banks)
    keep_bank = bank if bank and (named or bank.lower() in q) else None
    digits = re.sub(r"\D", "", account or "")[-4:]
    keep_acct = account if digits and re.search(rf"\b\d*{digits}\b", q) else None
    return keep_bank, keep_acct


def normalise_plan(plan: Plan, question: str, from_llm: bool = False,
                   banks: list[str] | None = None) -> Plan:
    """The path label must describe what will actually run: derived from the plan's content.
    A plan that would run nothing searches the question instead.
    From the LLM: a search_transactions call with no criteria (it would list arbitrary rows) is
    dropped, and retrieval keeps only date filters: a guessed category or chunk kind can hide
    exactly the rows asked for, while retrieval already ranks by meaning (Phase 4b finding:
    "that transfer to the plumber" was filtered to Refunds summaries)."""
    if from_llm:
        from app.retrieval.hybrid import numbers_in_query
        asked = set(numbers_in_query(question))  # amounts in the question, in paise
        calls = []
        for c in plan.tool_calls:
            for f in ("min_amount", "max_amount"):  # rupee fields given in paise by mistake
                v = getattr(c, f)
                if v is not None and round(v) in asked and v >= 100:
                    c = c.model_copy(update={f: v / 100})
            if c.category and not category_supported(c.category, question):
                c = c.model_copy(update={"category": None})
            b, a = scope_supported(c.bank, c.account, question, banks or [])
            calls.append(c.model_copy(update={"bank": b, "account": a}))
        plan = plan.model_copy(update={
            "tool_calls": calls,
            "bank": scope_supported(plan.bank, None, question, banks or [])[0]})

        def has_criteria(c: ToolCall) -> bool:
            return c.name != "search_transactions" or any(
                v is not None for v in (c.text, c.category, c.min_amount, c.max_amount,
                                        c.date_from, c.date_to, c.direction))
        plan = plan.model_copy(update={
            "tool_calls": [c for c in plan.tool_calls if has_criteria(c)],
            "category": None, "kinds": None})
    search = plan.search_query
    if plan.path in ("retrieval", "hybrid") and not search:
        search = question
    if not plan.tool_calls and not search:
        search = question
    path: Path = "hybrid" if plan.tool_calls and search else ("sql" if plan.tool_calls
                                                             else "retrieval")
    return plan.model_copy(update={"path": path, "search_query": search})


def llm_plan(llm: LLMClient, question: str, history: list[dict], span: str,
             statements: str = "none", banks: list[str] | None = None) -> Plan:
    tools = "\n".join(f"{n}: {desc}" for n, (_, _, desc) in TOOLS.items())
    sys = ROUTE_SYSTEM.format(tools=tools, cats=", ".join(ALL_CATEGORIES), span=span,
                              stmts=statements)
    msgs = [{"role": "system", "content": sys}]
    for h in history[-3:]:
        msgs += [{"role": "user", "content": h["q"]}, {"role": "assistant", "content": h["a"]}]
    msgs.append({"role": "user", "content": question})
    out = llm.chat_json(msgs, LLMPlan, max_tokens=400)
    return normalise_plan(out.to_plan(), question, from_llm=True, banks=banks)


# ------------------------------------------------------------------ answer
class LLMAnswer(BaseModel):
    answer: str
    cited_transaction_ids: list[int]


ANSWER_SYSTEM = """Answer the user's question about their bank transactions using ONLY the
evidence below. Copy ₹ amounts and dates exactly as written in the evidence; do not add, round
or compute new numbers (totals are already computed in the evidence). If the evidence doesn't
answer the question, say so briefly. Cite the transaction ids [id] you relied on. 1–4 sentences,
plain text."""

_NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")


def numbers(text: str) -> set[str]:
    out = set()
    for n in _NUM.findall(text):
        n = n.replace(",", "")
        out.add(n)
        if "." in n:
            out.add(n.rstrip("0").rstrip("."))
    return out


def evidence_text(tool_results: list[dict], hits: list[dict]) -> str:
    parts = []
    for r in tool_results:
        parts.append(f"TOOL {r['tool']}: {r['summary']}")
        for row in r["rows"][:15]:
            parts.append("  " + json.dumps(row, ensure_ascii=False, default=str))
    for h in hits:
        tid = f"[{h['transaction_id']}] " if h.get("transaction_id") else ""
        parts.append(f"FOUND {h['kind']}: {tid}{h['text']}")
    return "\n".join(parts)


def check_answer(text: str, cited: list[int], evidence: str, allowed_ids: set[int],
                 question: str) -> tuple[list[int], list[str]]:
    """(cited ids kept, numbers not supported by the evidence or the question)."""
    ok_nums = numbers(evidence) | numbers(question)
    bad = [n for n in numbers(text) if n not in ok_nums and not
           (n.isdigit() and int(n) < 32 and len(n) <= 2)]  # small counts / days are fine
    return [i for i in cited if i in allowed_ids], sorted(bad)


def template_answer(tool_results: list[dict], hits: list[dict]) -> tuple[str, list[int]]:
    lines, ids = [], []
    for r in tool_results:
        if hits and not r["transaction_ids"] and r["tool"] == "search_transactions":
            continue  # nothing by keyword, but retrieval found matches below
        lines.append(r["summary"])
        ids += r["transaction_ids"][:10]
    txn_hits = [h for h in hits if h.get("transaction_id")]
    other = [h for h in hits if not h.get("transaction_id")]
    if txn_hits:
        lines.append("Most relevant transactions: " + "; ".join(
            " · ".join(h["text"].split(" · ")[:3]) for h in txn_hits[:5]) + ".")
        ids += [h["transaction_id"] for h in txn_hits[:5]]
    if other and not tool_results:
        lines.append(other[0]["text"])
    if not lines:
        return "I couldn't find anything in your statements that answers this.", []
    return " ".join(lines), list(dict.fromkeys(ids))


def llm_answer(llm: LLMClient, question: str, evidence: str, history: list[dict],
               allowed_ids: set[int]) -> tuple[str, list[int], str]:
    """(answer, cited ids, source: llm | llm_regenerated). Raises if both tries fail checks."""
    msgs = [{"role": "system", "content": ANSWER_SYSTEM}]
    for h in history[-2:]:
        msgs += [{"role": "user", "content": h["q"]}, {"role": "assistant", "content": h["a"]}]
    msgs.append({"role": "user", "content": f"EVIDENCE:\n{evidence}\n\nQUESTION: {question}"})
    for attempt in range(2):
        out = llm.chat_json(msgs, LLMAnswer, max_tokens=450)
        cited, bad = check_answer(out.answer, out.cited_transaction_ids, evidence, allowed_ids,
                                  question)
        if not bad:
            return out.answer, cited, "llm" if attempt == 0 else "llm_regenerated"
        msgs.append({"role": "assistant", "content": out.model_dump_json()})
        msgs.append({"role": "user", "content":
                     f"These numbers are not in the evidence: {', '.join(bad)}. Rewrite using "
                     "only numbers that appear in the evidence."})
    raise ValueError(f"answer used numbers not in the evidence: {bad}")
