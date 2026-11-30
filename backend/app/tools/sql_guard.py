"""Free-form SQL fallback: validate, then run read-only.

Used only when no pre-built tool fits a question. Three independent layers:
1. validate_sql: parse (sqlglot, Postgres dialect) and allow exactly one SELECT (CTEs and set
   operations included) over allowlisted tables, no write/DDL/lock/INTO anywhere in the tree,
   no dangerous functions; wrap it in an outer LIMIT.
   `transactions` is rewritten to the `transactions_unique` view (duplicates across statements
   excluded), which is also the only form of it the read-only role can read.
2. run_readonly: a fresh connection, a READ ONLY transaction, SET LOCAL ROLE bank_ro (SELECT on
   the allowlisted tables only, see schema.sql) and a statement_timeout.
3. The caller only ever sees rows; nothing is committed.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

import psycopg
import sqlglot
from psycopg.rows import dict_row
from sqlglot import exp

from app.config import get_settings

ALLOWED_TABLES = {"transactions", "categories", "statements", "anomalies", "summaries"}
DENY_FUNC_PREFIXES = ("pg_", "dblink", "lo_", "set_config", "current_setting", "query_to_xml",
                      "table_to_xml", "cursor_to_xml", "schema_to_xml", "database_to_xml",
                      "txid_", "inet_", "has_", "version")
WRITE_NODES = tuple(t for t in (
    getattr(exp, n, None) for n in (
        "Insert", "Update", "Delete", "Merge", "Create", "Drop", "Alter", "AlterTable",
        "TruncateTable", "Command", "Into", "Lock", "Copy", "Set", "Grant", "Use", "Transaction",
        "Commit", "Rollback", "Pragma", "LoadData"))
    if t is not None)
READ_ROOTS = (exp.Select, exp.Union, exp.Intersect, exp.Except)


class SQLRejected(ValueError):
    pass


def validate_sql(sql: str, limit: int = 200) -> str:
    """Return a safe, LIMITed query or raise SQLRejected with a reason."""
    text = (sql or "").strip().rstrip(";").strip()
    if not text:
        raise SQLRejected("empty query")
    try:
        trees = [t for t in sqlglot.parse(text, read="postgres") if t is not None]
    except sqlglot.errors.ParseError as e:
        raise SQLRejected(f"could not parse: {str(e).splitlines()[0][:120]}") from e
    if len(trees) != 1:
        raise SQLRejected("exactly one statement is allowed")
    tree = trees[0]
    if not isinstance(tree, READ_ROOTS):
        raise SQLRejected(f"only SELECT is allowed, got {type(tree).__name__}")
    for node in tree.walk():
        if isinstance(node, WRITE_NODES):
            raise SQLRejected(f"{type(node).__name__} is not allowed")
    cte_names = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    for t in tree.find_all(exp.Table):
        name = t.name.lower()
        schema = (t.db or "").lower()
        if schema and schema != "public":
            raise SQLRejected(f"schema {schema!r} is not allowed")
        if name in cte_names and not schema:
            continue
        if name not in ALLOWED_TABLES:
            raise SQLRejected(f"table {name!r} is not allowed")
    for f in tree.find_all(exp.Func):
        fname = (f.name if isinstance(f, exp.Anonymous) else f.sql_name()).lower()
        if fname.startswith(DENY_FUNC_PREFIXES):
            raise SQLRejected(f"function {fname!r} is not allowed")
    for t in tree.find_all(exp.Table):  # table-valued functions, e.g. dblink(...) AS t
        if isinstance(t.this, exp.Func):
            raise SQLRejected("table functions are not allowed")
    for t in list(tree.find_all(exp.Table)):  # read originals only (no double counting)
        if t.name.lower() == "transactions" and t.name.lower() not in cte_names:
            alias = t.alias or "transactions"
            t.set("this", exp.to_identifier("transactions_unique"))
            t.set("alias", exp.TableAlias(this=exp.to_identifier(alias)))
    inner = tree.sql(dialect="postgres")
    return f"SELECT * FROM ({inner}) AS q LIMIT {int(limit)}"


def run_readonly(sql: str, params: dict | None = None, *, limit: int = 200,
                 timeout_ms: int = 3000, validate: bool = True) -> list[dict]:
    """Run a validated SELECT as bank_ro in a READ ONLY transaction. `validate=False` exists
    only so tests can prove the database layer refuses on its own."""
    q = validate_sql(sql, limit) if validate else sql
    with psycopg.connect(get_settings().database_url, autocommit=True,
                         row_factory=dict_row) as conn, conn.transaction():
        conn.execute("SET TRANSACTION READ ONLY")
        conn.execute("SET LOCAL ROLE bank_ro")
        conn.execute(f"SET LOCAL statement_timeout = {int(timeout_ms)}")
        # no params → no placeholder parsing, so LIKE '%x%' in the SQL stays literal
        return (conn.execute(q, params) if params else conn.execute(q)).fetchall()


# Money is stored as integer paise. Free-form results go to the LLM, so money columns are shown
# in rupees first (as every pre-built tool does): otherwise "debit 2500000" reads as ₹25 lakh
# instead of ₹25,000.00, and the answer's number check can't catch it (the raw number IS in
# the evidence). A column counts as money by name: debit/credit/balance, or an alias containing
# amount, total, sum, spend, income, expense, net, avg/average, max, min, value.
MONEY_COL = re.compile(r"debit|credit|balance|amount|total|sum|spend|spent|income|expense|"
                       r"\bnet\b|^net|avg|average|max|min|value", re.IGNORECASE)


def rupee_columns(sql: str) -> set[str]:
    """Output columns the query already converted to rupees (an expression divided by 100),
    so display_rows doesn't divide them again."""
    try:
        tree = sqlglot.parse_one(sql.strip().rstrip(";"), read="postgres")
    except sqlglot.errors.ParseError:
        return set()
    out = set()
    for proj in getattr(tree, "expressions", []):
        for d in proj.find_all(exp.Div):
            if isinstance(d.expression, exp.Literal) and d.expression.this in ("100", "100.0"):
                out.add(proj.alias_or_name.lower())
    return out


def display_rows(rows: list[dict], already_rupees: set[str] | None = None) -> list[dict]:
    from app.services.review import inr

    already_rupees = already_rupees or set()
    out = []
    for r in rows:
        d = {}
        for k, v in r.items():
            money = MONEY_COL.search(k) and k != "id" and not k.endswith("_id")
            if isinstance(v, bool) or v is None:
                d[k] = v
            elif money and isinstance(v, int | Decimal | float):
                paise = Decimal(str(v)) * (100 if k.lower() in already_rupees else 1)
                d[k] = inr(int(paise.quantize(Decimal(1), ROUND_HALF_UP)))
            elif isinstance(v, date):
                d[k] = v.strftime("%d %b %Y")
            elif isinstance(v, Decimal):
                d[k] = str(int(v)) if v == int(v) else str(v)
            else:
                d[k] = str(v)
        out.append(d)
    return out
