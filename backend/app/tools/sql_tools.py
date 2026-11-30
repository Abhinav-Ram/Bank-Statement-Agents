"""Pre-built query tools: the primary path for aggregate questions.

Every tool takes a validated Pydantic argument model (amounts in rupees as people say them,
dates ISO) and runs fixed, parameterised SQL. It returns a ToolResult: display rows with ₹ text,
the transaction ids behind the answer (for citations) and the numbers it produced (for the
answer's number check). Numbers are computed here, never by the LLM.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Literal

import psycopg
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.taxonomy import ALL_CATEGORIES, ANOMALY_TYPES
from app.services.review import inr

MAX_IDS = 50


class Filters(BaseModel):
    model_config = ConfigDict(extra="ignore")
    date_from: date | None = None
    date_to: date | None = None
    statement_ids: list[str] | None = None
    bank: str | None = None  # part of the bank name as printed, e.g. "northwind"
    account: str | None = None  # last 4 digits of the account

    @field_validator("date_from", "date_to", "bank", "account", mode="before")
    @classmethod
    def _blank(cls, v):
        return None if v in ("", None) else v


def _where(f: Filters, alias: str = "t") -> tuple[str, dict]:
    sql, p = [f"{alias}.duplicate_of IS NULL"], {}  # never count a transaction twice
    if f.date_from:
        sql.append(f"{alias}.date >= %(date_from)s")
        p["date_from"] = f.date_from
    if f.date_to:
        sql.append(f"{alias}.date <= %(date_to)s")
        p["date_to"] = f.date_to
    if f.statement_ids:
        sql.append(f"{alias}.statement_id = ANY(%(stmts)s)")
        p["stmts"] = f.statement_ids
    if f.bank:  # loose match: "northwind" finds "Northwind Bank"
        sql.append(f"{alias}.statement_id IN (SELECT id FROM statements "
                   "WHERE bank ILIKE '%%' || %(bank)s || '%%')")
        p["bank"] = f.bank.strip()
    if f.account:
        sql.append(f"{alias}.statement_id IN (SELECT id FROM statements "
                   "WHERE right(account_masked, 4) = right(%(acct)s, 4))")  # '7930' = 'XXXX7930'
        p["acct"] = "".join(ch for ch in f.account if ch.isdigit()) or f.account
    return " AND ".join(sql), p


Category = Literal[tuple(ALL_CATEGORIES)]  # type: ignore[valid-type]


class SpendByCategory(Filters):
    # None: report money out and money in separately (never added together), so a question
    # that doesn't say which side ("salary transactions") can't silently look at the wrong one
    direction: Literal["debit", "credit"] | None = None
    category: Category | None = None


class TopMerchants(Filters):
    n: int = Field(5, ge=1, le=25)
    direction: Literal["debit", "credit"] = "debit"
    category: Category | None = None


class MonthlyTotals(Filters):
    category: Category | None = None


class SearchTransactions(Filters):
    text: str | None = None  # merchant / narration words, matched loosely (trigram + ILIKE)
    min_amount: float | None = None  # rupees
    max_amount: float | None = None
    category: Category | None = None
    direction: Literal["debit", "credit"] | None = None
    sort: Literal["date", "largest"] = "date"  # largest: biggest amounts first
    limit: int = Field(20, ge=1, le=100)


class ListAnomalies(Filters):
    type: Literal[tuple(ANOMALY_TYPES)] | None = None  # type: ignore[valid-type]


class BalanceOn(Filters):
    on: date


class ToolResult(BaseModel):
    tool: str
    args: dict
    rows: list[dict]  # display rows (₹ text)
    transaction_ids: list[int]
    numbers: list[int]  # paise values produced (answer number check)
    summary: str  # one-line plain-English result, used by the template answer


def _rows_txn(conn, where: str, p: dict, extra: str = "", order: str = "t.date, t.idx",
              limit: int = MAX_IDS) -> list[dict]:
    return conn.execute(
        f"""SELECT t.id, t.date, t.description, t.merchant, t.debit, t.credit, t.balance,
                   c.name AS category
            FROM transactions t LEFT JOIN categories c ON c.id = t.category_id
            WHERE {where} {extra} ORDER BY {order} LIMIT {int(limit)}""", p).fetchall()


def _txn_row(t: dict) -> dict:
    return {"transaction_id": t["id"], "date": t["date"].isoformat() if t["date"] else None,
            "description": t["description"], "merchant": t["merchant"],
            "category": t.get("category"), "debit": inr(t["debit"]) if t["debit"] else None,
            "credit": inr(t["credit"]) if t["credit"] else None}


def _period(f: Filters) -> str:
    """The scope of a result in words (dates, bank, account): part of the evidence, so the
    answer can say what the numbers cover."""
    if f.date_from and f.date_to:
        out = f" from {f.date_from:%d %b %Y} to {f.date_to:%d %b %Y}"
    elif f.date_from:
        out = f" since {f.date_from:%d %b %Y}"
    elif f.date_to:
        out = f" up to {f.date_to:%d %b %Y}"
    else:
        out = ""
    if f.bank:
        out += f" in {f.bank.strip().title()} statements"
    if f.account:
        out += f" for account ending {f.account[-4:]}"
    return out


def _category_side(conn, a: SpendByCategory, col: str) -> tuple[list[dict], list[int], list[int],
                                                                  str]:
    """One side (debit = paid out, credit = received): rows, ids, numbers, summary sentence."""
    where, p = _where(a)
    if a.category:
        where += " AND c.name = %(cat)s"
        p["cat"] = a.category
    rows = conn.execute(
        f"""SELECT c.name AS category, sum(t.{col})::bigint AS total, count(*) AS n
            FROM transactions t JOIN categories c ON c.id = t.category_id
            WHERE {where} AND t.{col} > 0 GROUP BY 1 ORDER BY 2 DESC""", p).fetchall()
    ids = [r["id"] for r in _rows_txn(conn, where + f" AND t.{col} > 0", p,
                                      order=f"t.{col} DESC")]
    what = "spent (paid out)" if col == "debit" else "received (paid in)"
    if a.category:
        tot = rows[0]["total"] if rows else 0
        n = rows[0]["n"] if rows else 0
        summary = (f"{what.capitalize()} on {a.category}{_period(a)}: {inr(tot)} "
                   f"({n} transaction{'s' if n != 1 else ''}).")
    else:
        grand = sum(r["total"] for r in rows)
        summary = (f"Total {what}{_period(a)}: {inr(grand)} "
                   f"({sum(r['n'] for r in rows)} transactions). By category: "
                   + ", ".join(f"{r['category']} {inr(r['total'])}" for r in rows[:6]) + ".")
    nums = [r["total"] for r in rows] + ([] if a.category else [sum(r["total"] for r in rows)])
    out = [{"category": r["category"], "side": "paid out" if col == "debit" else "received",
            "total": inr(r["total"]), "count": r["n"]} for r in rows]
    return out, ids, nums, summary


def spend_by_category(conn: psycopg.Connection, a: SpendByCategory) -> ToolResult:
    """Totals per category (or for one). With a direction: that side only. Without one: money
    out and money in as two separate figures, never summed together."""
    sides = [a.direction] if a.direction else ["debit", "credit"]
    rows, ids, nums, parts = [], [], [], []
    for col in sides:
        r, i, n, summ = _category_side(conn, a, col)
        rows += r
        ids += i
        nums += n
        parts.append(summ)
    return ToolResult(tool="spend_by_category", args=a.model_dump(mode="json", exclude_none=True),
                      rows=rows, transaction_ids=list(dict.fromkeys(ids))[:MAX_IDS],
                      numbers=nums, summary=" ".join(parts))


def top_merchants(conn: psycopg.Connection, a: TopMerchants) -> ToolResult:
    where, p = _where(a)
    col = a.direction
    if a.category:
        where += " AND c.name = %(cat)s"
        p["cat"] = a.category
    rows = conn.execute(
        f"""SELECT coalesce(t.merchant, 'UNKNOWN') AS merchant, sum(t.{col})::bigint AS total,
                   count(*) AS n, array_agg(t.id ORDER BY t.{col} DESC) AS ids
            FROM transactions t LEFT JOIN categories c ON c.id = t.category_id
            WHERE {where} AND t.{col} > 0 GROUP BY 1 ORDER BY 2 DESC LIMIT %(n)s""",
        p | {"n": a.n}).fetchall()
    ids = [i for r in rows for i in r["ids"]][:MAX_IDS]
    summary = (f"Top merchants by {'spend' if col == 'debit' else 'money received'}{_period(a)}: "
               + ", ".join(f"{r['merchant'].title()} {inr(r['total'])} ({r['n']}×)"
                           for r in rows) + ".")
    return ToolResult(tool="top_merchants", args=a.model_dump(mode="json", exclude_none=True),
                      rows=[{"merchant": r["merchant"].title(), "total": inr(r["total"]),
                             "count": r["n"]} for r in rows],
                      transaction_ids=ids, numbers=[r["total"] for r in rows], summary=summary)


def monthly_totals(conn: psycopg.Connection, a: MonthlyTotals) -> ToolResult:
    where, p = _where(a)
    if a.category:
        where += " AND c.name = %(cat)s"
        p["cat"] = a.category
    rows = conn.execute(
        f"""SELECT to_char(t.date, 'YYYY-MM') AS month, sum(t.credit)::bigint AS income,
                   sum(t.debit)::bigint AS spending, count(*) AS n
            FROM transactions t LEFT JOIN categories c ON c.id = t.category_id
            WHERE {where} AND t.date IS NOT NULL GROUP BY 1 ORDER BY 1""", p).fetchall()
    out, nums, prev = [], [], None
    for r in rows:
        row = {"month": date.fromisoformat(r["month"] + "-01").strftime("%b %Y"),
               "income": inr(r["income"]), "spending": inr(r["spending"]),
               "net": inr(r["income"] - r["spending"]), "count": r["n"]}
        nums += [r["income"], r["spending"], r["income"] - r["spending"]]
        if prev and prev["spending"]:
            pct = round((r["spending"] - prev["spending"]) / prev["spending"] * 100, 1)
            row["spending_change"] = f"{pct:+.1f}%"
        out.append(row)
        prev = r
    label = f" on {a.category}" if a.category else ""
    summary = (f"Monthly totals{label}{_period(a)}: "
               + "; ".join(f"{r['month']}: income {r['income']}, spending {r['spending']}"
                           + (f" ({r['spending_change']} vs previous month)"
                              if "spending_change" in r else "") for r in out) + ".")
    return ToolResult(tool="monthly_totals", args=a.model_dump(mode="json", exclude_none=True),
                      rows=out, transaction_ids=[], numbers=nums, summary=summary)


def search_transactions(conn: psycopg.Connection, a: SearchTransactions) -> ToolResult:
    where, p = _where(a)
    words = [w for w in re.findall(r"[A-Za-z0-9]+", a.text or "") if len(w) >= 3]
    if words:  # any word matches: substring, or fuzzy (messy narrations / small typos)
        where += (" AND EXISTS (SELECT 1 FROM unnest(%(words)s::text[]) w WHERE"
                  " t.description ILIKE '%%' || w || '%%' OR t.merchant ILIKE '%%' || w || '%%'"
                  " OR word_similarity(w, t.description || ' ' || coalesce(t.merchant, '')) > 0.6)")
        p["words"] = words
    if a.min_amount is not None:
        where += " AND greatest(t.debit, t.credit) >= %(lo)s"
        p["lo"] = round(a.min_amount * 100)
    if a.max_amount is not None:
        where += " AND greatest(t.debit, t.credit) <= %(hi)s"
        p["hi"] = round(a.max_amount * 100)
    if a.category:
        where += " AND c.name = %(cat)s"
        p["cat"] = a.category
    if a.direction:
        where += f" AND t.{a.direction} > 0"
    order = ("greatest(t.debit, t.credit) DESC, t.date" if a.sort == "largest"
             else "t.date, t.idx")
    rows = _rows_txn(conn, where, p, order=order, limit=a.limit)
    total = sum(r["debit"] or r["credit"] for r in rows)
    summary = (f"No matching transactions{_period(a)}." if not rows else
               f"{len(rows)} matching transaction{'s' if len(rows) != 1 else ''}{_period(a)}"
               + (", largest first" if a.sort == "largest" else "")
               + (f", totalling {inr(total)}" if rows and a.sort != "largest" else "") + ": "
               + "; ".join(f"{r['date']:%d %b %Y} {(r['merchant'] or r['description']).title()} "
                           f"{inr(r['debit'] or r['credit'])}" for r in rows[:8])
               + ("…" if len(rows) > 8 else "."))
    return ToolResult(tool="search_transactions", args=a.model_dump(mode="json", exclude_none=True),
                      rows=[_txn_row(r) for r in rows], transaction_ids=[r["id"] for r in rows],
                      numbers=[r["debit"] or r["credit"] for r in rows] + [total],
                      summary=summary)


def list_anomalies(conn: psycopg.Connection, a: ListAnomalies) -> ToolResult:
    where, p = _where(a)
    if a.type:
        where += " AND an.type = %(type)s"
        p["type"] = a.type
    rows = conn.execute(
        f"""SELECT an.type, an.explanation, t.id, t.date, t.description, t.merchant,
                   t.debit, t.credit
            FROM anomalies an JOIN transactions t ON t.id = an.transaction_id
            WHERE {where} ORDER BY t.date""", p).fetchall()
    summary = (f"{len(rows)} flagged item{'s' if len(rows) != 1 else ''}{_period(a)}: "
               + "; ".join(f"{r['date']:%d %b %Y} {r['type'].replace('_', ' ')}: "
                           f"{r['explanation']}" for r in rows[:8]))
    return ToolResult(tool="list_anomalies", args=a.model_dump(mode="json", exclude_none=True),
                      rows=[{**_txn_row(r), "type": r["type"], "explanation": r["explanation"]}
                            for r in rows],
                      transaction_ids=[r["id"] for r in rows],
                      numbers=[r["debit"] or r["credit"] for r in rows], summary=summary)


def balance_on(conn: psycopg.Connection, a: BalanceOn) -> ToolResult:
    where, p = _where(a)
    r = conn.execute(
        f"""SELECT t.id, t.date, t.balance FROM transactions t
            WHERE {where} AND t.date <= %(on)s AND t.balance IS NOT NULL
            ORDER BY t.date DESC, t.idx DESC LIMIT 1""", p | {"on": a.on}).fetchone()
    if not r:
        return ToolResult(tool="balance_on", args=a.model_dump(mode="json"), rows=[],
                          transaction_ids=[], numbers=[],
                          summary=f"No transactions on or before {a.on:%d %b %Y}.")
    summary = (f"Balance on {a.on:%d %b %Y}: {inr(r['balance'])} "
               f"(after the last transaction on {r['date']:%d %b %Y}).")
    return ToolResult(tool="balance_on", args=a.model_dump(mode="json", exclude_none=True),
                      rows=[{"date": r["date"].isoformat(), "balance": inr(r["balance"])}],
                      transaction_ids=[r["id"]], numbers=[r["balance"]], summary=summary)


TOOLS = {
    # The planner picks a tool from these lines (after stating the intent), so each says what
    # the tool returns and which questions it is for.
    "spend_by_category": (SpendByCategory, spend_by_category,
                          ("TOTALS (sums, counts) per category or for one category; use for "
                          "'how much / total' questions; no individual transactions")),
    "top_merchants": (TopMerchants, top_merchants,
                      "TOTALS per merchant, largest first; use for 'where do I spend most'"),
    "monthly_totals": (MonthlyTotals, monthly_totals,
                       ("TOTALS per month (income, spending, net, month-over-month change); use "
                       "for trends and 'how did spending change'")),
    "search_transactions": (SearchTransactions, search_transactions,
                            ("ROWS: individual transactions filtered by category, merchant words "
                            "in the description, amount range, dates, direction; sort by date or "
                            "largest; use to list, show or find transactions")),
    "list_anomalies": (ListAnomalies, list_anomalies,
                       ("ROWS flagged by the app's checks: duplicate charges (charged twice), "
                       "unusually large debits, new recurring payments/subscriptions, fee "
                       "spikes; use for unusual, suspicious, double or new-recurring questions")),
    "balance_on": (BalanceOn, balance_on, "the account balance on a date"),
}


def run_tool(conn: psycopg.Connection, name: str, args: dict) -> ToolResult:
    """Validate arguments with the tool's model (raises on bad input) and run it."""
    if name not in TOOLS:
        raise ValueError(f"unknown tool {name!r}")
    model, fn, _ = TOOLS[name]
    return fn(conn, model.model_validate({k: v for k, v in args.items() if v is not None}))
