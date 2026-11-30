"""Duplicate statements must never double-count (same file twice, a scan of a saved PDF,
overlapping periods). Runs against the local test database; skips without Postgres."""

import psycopg
import pymupdf
import pytest

from app.config import get_settings
from app.datasets.truth import iter_dataset
from app.schemas.statement import Txn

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
pytestmark = pytest.mark.skipif(not URL or not SYN, reason="needs local Postgres + synthetic data")


@pytest.fixture
def db(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "database_url", URL)
    monkeypatch.setattr(s, "llm_disabled", True)
    from app.db import connect, migrate
    with connect() as conn:
        migrate(conn)
        conn.execute("TRUNCATE statements, merchant_cache CASCADE")
        conn.commit()
        yield conn


def three_month():
    return next(t for t in SYN if t.id.startswith("northwind_03"))


def copy_pdf(src, dst, title):
    """Same statement, different file bytes (as when a PDF is downloaded twice)."""
    doc = pymupdf.open(src)
    doc.set_metadata({"title": title})
    doc.save(dst)
    return str(dst)


def txns(rows):
    return [Txn(date=r["date"], description=r["description"], debit=r["debit"],
                credit=r["credit"], balance=r["balance"]) for r in rows]


def save(conn, path, meta, rows, source="digital"):
    from app.db.repo import save_statement, statement_id_for
    return save_statement(conn, statement_id_for(path), path, meta, rows, "ok", source,
                          {"ok": True})


def totals(conn):
    from app.tools.sql_tools import MonthlyTotals, monthly_totals
    return {r["month"]: r["spending"] for r in monthly_totals(conn, MonthlyTotals()).rows}


def test_same_statement_as_a_different_file_replaces_the_old_copy(db, tmp_path):
    tr = three_month()
    a = copy_pdf(tr.pdf, tmp_path / "a.pdf", "first download")
    b = copy_pdf(tr.pdf, tmp_path / "b.pdf", "second download")
    rows = txns(tr.rows)
    save(db, a, tr.meta, rows)
    once = totals(db)
    _, info = save(db, b, tr.meta, rows)
    assert info["replaced"] and info["duplicate_rows"] == 0
    assert db.execute("SELECT count(*) AS n FROM statements").fetchone()["n"] == 1
    assert totals(db) == once


def test_a_scan_of_a_saved_digital_statement_keeps_the_digital_one(db, tmp_path):
    tr = three_month()
    a = copy_pdf(tr.pdf, tmp_path / "a.pdf", "digital")
    b = copy_pdf(tr.pdf, tmp_path / "b.pdf", "scan")
    rows = txns(tr.rows)
    save(db, a, tr.meta, rows, "digital")
    scan_rows = [r.model_copy() for r in rows]
    scan_rows[5] = scan_rows[5].model_copy(update={"balance": 1})  # a few OCR slips still match
    ids, info = save(db, b, tr.meta, scan_rows, "scanned")
    assert ids == [] and info["duplicate_of"]
    st = db.execute("SELECT source_type, count(*) OVER () AS n FROM statements").fetchone()
    assert st["n"] == 1 and st["source_type"] == "digital"


def test_overlapping_periods_count_each_transaction_once(db, tmp_path):
    tr = three_month()
    rows = txns(tr.rows)
    jan_feb = [r for r in rows if r.date < "2025-03-01"]
    feb_mar = [r for r in rows if r.date >= "2025-02-01"]
    m1 = tr.meta.model_copy(update={"period_end": "2025-02-28"})
    m2 = tr.meta.model_copy(update={"period_start": "2025-02-01"})
    save(db, copy_pdf(tr.pdf, tmp_path / "a.pdf", "a"), m1, jan_feb)
    _, info = save(db, copy_pdf(tr.pdf, tmp_path / "b.pdf", "b"), m2, feb_mar)
    feb = [r for r in rows if r.date.startswith("2025-02")]
    assert info["duplicate_rows"] == len(feb) and not info["replaced"]
    from app.services.review import inr
    want = {m: inr(sum(r.debit for r in rows if r.date.startswith(k)))
            for m, k in (("Jan 2025", "2025-01"), ("Feb 2025", "2025-02"),
                         ("Mar 2025", "2025-03"))}
    assert totals(db) == want
    # free-form SQL sees the de-duplicated view too
    from app.tools.sql_guard import run_readonly
    assert run_readonly("SELECT count(*) AS n FROM transactions")[0]["n"] == len(rows)


def test_replacing_a_statement_keeps_overlaps_counted_once(db, tmp_path):
    tr = three_month()
    rows = txns(tr.rows)
    jan_feb = [r for r in rows if r.date < "2025-03-01"]
    feb_mar = [r for r in rows if r.date >= "2025-02-01"]
    m1 = tr.meta.model_copy(update={"period_end": "2025-02-28"})
    m2 = tr.meta.model_copy(update={"period_start": "2025-02-01"})
    save(db, copy_pdf(tr.pdf, tmp_path / "a.pdf", "a"), m1, jan_feb)
    save(db, copy_pdf(tr.pdf, tmp_path / "b.pdf", "b"), m2, feb_mar)
    before = totals(db)
    _, info = save(db, copy_pdf(tr.pdf, tmp_path / "a2.pdf", "a again"), m1, jan_feb)
    assert info["replaced"]
    assert totals(db) == before
    assert info["reindex"]  # the Feb–Mar statement's rows became the originals: re-index it


def test_different_accounts_are_never_merged(db, tmp_path):
    tr = three_month()
    rows = txns(tr.rows)
    save(db, copy_pdf(tr.pdf, tmp_path / "a.pdf", "a"), tr.meta, rows)
    other = tr.meta.model_copy(update={"account_masked": "0000"})
    _, info = save(db, copy_pdf(tr.pdf, tmp_path / "b.pdf", "b"), other, rows)
    assert info["duplicate_rows"] == 0 and not info["replaced"]


def test_pipeline_stops_cleanly_for_a_duplicate_scan(db, tmp_path, monkeypatch):
    """Graph level: a statement detected as a duplicate ends after persist (no categorise)."""
    from app.graphs.ingestion import build_graph, start_ingestion
    tr = three_month()
    start_ingestion(build_graph(), copy_pdf(tr.pdf, tmp_path / "a.pdf", "a"), review_mode="skip",
                    meta_override=tr.meta.model_dump())
    from app.db import repo
    real = repo.save_statement
    monkeypatch.setattr(repo, "save_statement",
                        lambda conn, sid, pdf, meta, rows, status, source, report:
                        real(conn, sid, pdf, meta, rows, status, "scanned", report))
    out = start_ingestion(build_graph(), copy_pdf(tr.pdf, tmp_path / "b.pdf", "b"),
                          review_mode="skip", meta_override=tr.meta.model_dump())
    st = out["state"]
    assert st["status"] == "duplicate" and st["duplicate_of"]
    assert [e["node"] for e in st["events"]][-1] == "persist"
