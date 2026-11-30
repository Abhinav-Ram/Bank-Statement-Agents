"""Phase 4 API end to end (offline: test DB, LLM off unless a test says otherwise, fake embedder,
jobs run inline so each request finishes its run before returning)."""

import json
import sys

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.datasets.truth import iter_dataset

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
def client(monkeypatch, tmp_path):
    s = get_settings()
    monkeypatch.setattr(s, "database_url", URL)
    monkeypatch.setattr(s, "llm_disabled", True)
    monkeypatch.setattr(s, "data_dir", tmp_path)
    from app.db import connect, migrate
    with connect() as conn:
        migrate(conn)
        conn.execute("TRUNCATE statements, merchant_cache, jobs, ingest_events CASCADE")
        conn.commit()
    from app.main import app
    app.state.inline_jobs = True
    with TestClient(app) as c:
        yield c


def typo_pdf(tmp_path):
    """A digital statement with one debit printed with two digits swapped (needs review)."""
    sys.path.insert(0, "scripts")
    from make_review_cases import replace_cell, swap_digits

    from app.parsing.digital import parse_pdf
    tr = next(t for t in SYN if t.id.startswith("summit_01"))
    rows = parse_pdf(tr.pdf).rows
    i = next(k for k in range(8, len(rows)) if rows[k].debit and rows[k].page == 1)
    old = rows[i].raw["debit"]
    out = tmp_path / "typo_statement.pdf"
    replace_cell(tr.pdf, out, rows[i].page, rows[i].bbox, old, swap_digits(old))
    return out, i, old


def upload(c, path, **form):
    with open(path, "rb") as f:
        return c.post("/statements", files={"file": (path.name, f, "application/pdf")},
                      data={k: str(v).lower() for k, v in form.items()})


def sse(c, url, headers=None):
    """Read an SSE stream to its end → [(id, event, data)]."""
    out, cur = [], {}
    with c.stream("GET", url, headers=headers or {}) as r:
        assert r.status_code == 200
        for line in r.iter_lines():
            if not line:
                if cur:
                    out.append((cur.get("id"), cur.get("event"), json.loads(cur["data"])))
                cur = {}
            elif not line.startswith(":"):
                k, _, v = line.partition(": ")
                cur[k] = v
    return out


def test_upload_review_resume_then_use_the_statement(client, tmp_path):
    pdf, i, true_amount = typo_pdf(tmp_path)
    r = upload(client, pdf)
    assert r.status_code == 202
    sid = r.json()["statement_id"]

    evs = sse(client, f"/statements/{sid}/events")
    kinds = [e[1] for e in evs]
    assert kinds[0] == "queued" and kinds[-2:] == ["paused", "end"]
    nodes = [e[2]["node"] for e in evs if e[1] == "node"]
    assert nodes[:3] == ["parse", "extract_metadata", "repair_ambiguous"]
    assert evs[-2][2]["issues"] >= 1 and evs[-2][2]["headline"]
    assert client.get(f"/statements/{sid}").json()["job"]["status"] == "paused"

    review = client.get(f"/statements/{sid}/review").json()
    card = next(x for x in review["issues"] if x["id"] == f"row-{i}")
    fix = card["suggestions"][0]
    assert fix["likely"] and fix["rows"][0]["debit"].replace(",", "") == true_amount.replace(
        ",", "")
    others = [x["id"] for x in review["issues"] if x["id"] != card["id"]]
    r = client.post(f"/statements/{sid}/resume",
                    json={"action": "correct", "rows": fix["rows"], "keep": others})
    assert r.status_code == 202

    # replay only what happened after the pause (Last-Event-ID)
    after = sse(client, f"/statements/{sid}/events", {"Last-Event-ID": evs[-2][0]})
    assert after[0][1] == "resumed" and after[-2][1] == "done" and after[-1][1] == "end"
    # a full replay runs past the earlier pause to the final state
    full = [e[1] for e in sse(client, f"/statements/{sid}/events")]
    assert "paused" in full and full[-2:] == ["done", "end"]
    assert [e[2]["node"] for e in after if e[1] == "node"][-4:] == [
        "categorize", "anomaly", "summarize", "index"]

    d = client.get(f"/statements/{sid}").json()
    assert d["statement"]["status"] == "ok" and d["counts"]["corrected"] == 1
    tx = client.get(f"/statements/{sid}/transactions?limit=5").json()
    assert tx["total"] == d["counts"]["rows"] and len(tx["rows"]) == 5
    assert tx["rows"][0]["category"] and "text" in tx["rows"][0]["balance"]
    ins = client.get(f"/statements/{sid}/insights").json()
    assert ins["fact_sheet"]["totals"]["transactions"] > 0 and ins["narrative"]
    png = client.get(f"/statements/{sid}/pages/1?zoom=1")
    assert png.status_code == 200 and png.content[:4] == b"\x89PNG"
    assert client.get("/statements").json()[0]["id"] == sid

    with client.stream("POST", "/chat", json={"question": "How much did I spend on dining?"}) as r:
        body = "".join(r.iter_text())
    events = [b for b in body.split("\n\n") if b.strip()]
    assert events[0].startswith("event: thread") and events[-1].startswith("event: answer")
    ans = json.loads(events[-1].split("data: ", 1)[1])
    assert ans["path"] == "sql" and ans["citations"] and "₹" in ans["answer"]


def test_state_errors(client, tmp_path):
    pdf, _, _ = typo_pdf(tmp_path)
    assert client.get("/statements/st_nope").status_code == 404
    assert client.get("/statements/st_nope/events").status_code == 404
    bad = tmp_path / "x.pdf"
    bad.write_bytes(b"hello, not a pdf")
    assert upload(client, bad).status_code == 415
    sid = upload(client, pdf).json()["statement_id"]
    again = upload(client, pdf)  # still paused
    assert again.status_code == 409 and again.json()["detail"]["status"] == "paused"
    assert client.post(f"/statements/{sid}/resume", json={"action": "nope"}).status_code == 422
    client.post(f"/statements/{sid}/resume", json={"action": "accept"})
    assert client.get(f"/statements/{sid}").json()["job"]["status"] == "done"
    assert client.post(f"/statements/{sid}/resume", json={"action": "accept"}).status_code == 409
    assert client.get(f"/statements/{sid}/review").status_code == 409
    assert client.get(f"/statements/{sid}/pages/99").status_code == 404


def test_too_large(client, tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "max_upload_mb", 0)
    pdf, _, _ = typo_pdf(tmp_path)
    assert upload(client, pdf).status_code == 413


def test_category_correction_and_delete(client, tmp_path):
    tr = next(t for t in SYN if t.id.startswith("coral_01"))
    sid = upload(client, tr.pdf).json()["statement_id"]
    assert sse(client, f"/statements/{sid}/events")[-2][1] == "done"
    row = client.get(f"/statements/{sid}/transactions?limit=50").json()["rows"]
    t = next(x for x in row if x["debit"] and x["merchant"])
    same = [x for x in row if x["merchant"] == t["merchant"] and x["debit"]]
    r = client.patch(f"/transactions/{t['id']}", json={"category": "Health"})
    assert r.status_code == 200 and r.json()["rows_updated"] >= len(same)
    after = client.get(f"/statements/{sid}/transactions?limit=50").json()["rows"]
    assert all(x["category"] == "Health" for x in after
               if x["merchant"] == t["merchant"] and x["debit"])
    from app.db import connect
    from app.db.repo import cache_lookup
    with connect() as conn:
        assert cache_lookup(conn, [t["merchant"]])[t["merchant"]][0] == "Health"
    assert client.patch(f"/transactions/{t['id']}", json={"category": "Nope"}).status_code == 422
    assert client.delete(f"/statements/{sid}").status_code == 200
    assert client.get(f"/statements/{sid}").status_code == 404


def test_upload_with_cloud_llm_off_makes_no_llm_calls(client, tmp_path, monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "llm_disabled", False)  # LLM available globally …
    calls = []
    from app.llm import client as llm_client

    def no_network(self, method, path, body=None):
        calls.append(path)
        raise AssertionError("network call")

    monkeypatch.setattr(llm_client.LLMClient, "_request", no_network)
    tr = next(t for t in SYN if t.id.startswith("coral_01"))
    sid = upload(client, tr.pdf, use_cloud_llm=False).json()["statement_id"]  # … but not here
    assert sse(client, f"/statements/{sid}/events")[-2][1] == "done"
    with client.stream("POST", "/chat", json={"question": "top merchants?",
                                              "use_cloud_llm": False}) as r:
        assert "event: answer" in "".join(r.iter_text())
    assert calls == []


def test_masking_happens_inside_the_llm_client():
    from app.llm.client import LLMClient
    body = LLMClient(get_settings())._chat_body(
        [{"role": "user", "content": "A/c 50100234567890, paid 1,23,456.78 on 05/01/2025"}])
    text = body["messages"][0]["content"]
    assert "50100234567890" not in text and "7890" in text and "1,23,456.78" in text


def test_evals_endpoint_reads_latest_results(client, tmp_path):
    d = get_settings().data_dir / "evals"
    d.mkdir(parents=True, exist_ok=True)
    (d / "20260101_000000_qa.json").write_text(json.dumps({"summary": {"routed": 1}, "detail": []}))
    (d / "20260102_000000_qa.json").write_text(json.dumps({"summary": {"routed": 2}}))
    out = client.get("/evals").json()
    assert out["qa"]["file"] == "20260102_000000_qa.json"
    assert "detail" not in out["qa"]["result"]
