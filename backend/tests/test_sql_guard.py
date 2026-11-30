"""Free-form SQL guardrails: validator (no DB) and read-only execution (DB)."""

import psycopg
import pytest

from app.tools.sql_guard import SQLRejected, run_readonly, validate_sql

OK = [
    "SELECT sum(debit) FROM transactions WHERE date >= '2025-01-01'",
    ("select c.name, sum(t.debit) from transactions t join categories c on c.id = t.category_id "
    "group by 1 order by 2 desc"),
    ("WITH m AS (SELECT date_trunc('month', date) AS m, sum(debit) AS d FROM transactions GROUP BY 1)"
    " SELECT * FROM m"),
    "SELECT merchant FROM transactions UNION SELECT name FROM categories",
    "SELECT * FROM transactions WHERE description ILIKE '%amzn%' LIMIT 5;",
]

BAD = {
    "write": "DELETE FROM transactions",
    "update": "UPDATE transactions SET debit = 0",
    "insert": "INSERT INTO categories (head, name) VALUES ('Income', 'x')",
    "ddl": "DROP TABLE transactions",
    "two statements": "SELECT 1 FROM transactions; DELETE FROM transactions",
    "select into": "SELECT * INTO evil FROM transactions",
    "unlisted table": "SELECT * FROM merchant_cache",
    "catalog": "SELECT * FROM pg_catalog.pg_user",
    "information_schema": "SELECT * FROM information_schema.tables",
    "chunks not allowed": "SELECT text FROM chunks",
    "sleep": "SELECT pg_sleep(10) FROM transactions",
    "read file": "SELECT pg_read_file('/etc/passwd')",
    "set_config": "SELECT set_config('role', 'bank', false)",
    "dblink": "SELECT * FROM dblink('host=x', 'select 1') AS t(a int)",
    "lock": "SELECT * FROM transactions FOR UPDATE",
    "cte write": "WITH d AS (DELETE FROM transactions RETURNING *) SELECT * FROM d",
    "empty": "   ",
    "copy": "COPY transactions TO '/tmp/x'",
    "set role": "SET ROLE bank",
}


@pytest.mark.parametrize("sql", OK)
def test_plain_selects_pass_and_get_a_limit(sql):
    out = validate_sql(sql, limit=50)
    assert out.strip().upper().startswith("SELECT * FROM (") and out.rstrip().endswith("LIMIT 50")


@pytest.mark.parametrize("name", list(BAD))
def test_everything_else_is_rejected(name):
    with pytest.raises(SQLRejected):
        validate_sql(BAD[name])


# ---------------------------------------------------------------- execution (needs Postgres)
def _db():
    from app.config import get_settings
    try:
        with psycopg.connect(get_settings().database_url, connect_timeout=2):
            return True
    except psycopg.Error:
        return False


needs_db = pytest.mark.skipif(not _db(), reason="needs local Postgres")


@needs_db
def test_read_only_role_blocks_writes_even_without_the_validator():
    """Defense in depth: bypass validate_sql and the database itself still refuses."""
    from app.db import connect, migrate
    with connect() as c:
        migrate(c)
    with pytest.raises(psycopg.Error):
        run_readonly("DELETE FROM transactions", validate=False)
    with pytest.raises(psycopg.Error):
        run_readonly("SELECT * FROM merchant_cache", validate=False)


@needs_db
def test_read_only_select_runs():
    from app.db import connect, migrate
    with connect() as c:
        migrate(c)
    rows = run_readonly("SELECT count(*) AS n FROM transactions")
    assert "n" in rows[0]


@needs_db
def test_like_patterns_with_percent_signs_run():
    """LLM-written SQL often uses ILIKE '%word%'; % must not be read as a placeholder."""
    from app.db import connect, migrate
    with connect() as c:
        migrate(c)
    rows = run_readonly("SELECT count(*) AS n FROM statements s WHERE s.bank ILIKE '%northwind%'")
    assert "n" in rows[0]


@needs_db
def test_statement_timeout_stops_slow_queries():
    with pytest.raises(psycopg.Error):
        run_readonly("SELECT count(*) FROM transactions a, transactions b, transactions c, "
                     "transactions d", timeout_ms=200)


def test_free_sql_money_is_shown_in_rupees_not_paise():
    from datetime import date
    from decimal import Decimal

    from app.tools.sql_guard import display_rows
    out = display_rows([{"id": 7, "statement_id": "st_x", "date": date(2025, 1, 15),
                         "debit": 2500000, "credit": 0, "balance": -37267,
                         "total_spent": Decimal(1234567), "avg_amount": Decimal("10050.5"),
                         "n": 3, "merchant": "CROMA"}])[0]
    assert out["debit"] == "₹25,000.00" and out["balance"] == "-₹372.67"
    assert out["total_spent"] == "₹12,345.67" and out["avg_amount"] == "₹100.51"
    assert out["id"] == "7" and out["n"] == "3" and out["date"] == "15 Jan 2025"
    assert "2500000" not in str(out)  # the raw paise never reach the LLM


def test_columns_the_query_already_divided_by_100_are_not_divided_again():
    from app.tools.sql_guard import display_rows, rupee_columns
    sql = "SELECT t.debit/100.0 AS amount, t.debit FROM transactions t"
    cols = rupee_columns(sql)
    assert cols == {"amount"}
    out = display_rows([{"amount": 18.0, "debit": 1800}], cols)[0]
    assert out["amount"] == "₹18.00" and out["debit"] == "₹18.00"
