"""Build the retrieval index for one statement: chunks → embeddings → pgvector.

Kinds: txn (one per transaction), month_summary, category_summary, anomaly, narrative.
Chunk text is written for search, not display: date in words, direction, ₹ amount, merchant
(with common bank abbreviations expanded), category and the raw narration.
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import date

import psycopg
from psycopg.types.json import Jsonb

from app.retrieval.embed import Embedder
from app.services.review import inr

# Abbreviations that appear in Indian bank narrations. Expanded into the chunk text so that a
# question in plain words ("amazon", "metro", "petrol") finds them; the embedding model alone
# does not link "amazon" to "AMZN MKTP".
ALIASES: list[tuple[str, str]] = [
    (r"\bAMZN\b", "Amazon"), (r"\bMKTP\b", "marketplace"), (r"\bFKRT\b", "Flipkart"),
    (r"\bIOCL\b", "Indian Oil petrol fuel"), (r"\bBPCL\b", "Bharat Petroleum petrol fuel"),
    (r"\bHPCL\b", "Hindustan Petroleum petrol fuel"), (r"\bBMRCL\b", "Namma Metro Bangalore metro"),
    (r"\bBESCOM\b", "electricity bill"), (r"\bFIBERNET\b", "broadband internet"),
    (r"\bNEFT\b|\bIMPS\b|\bRTGS\b", "bank transfer"), (r"\bUPI\b", "UPI payment"),
    (r"\bACH\b|\bNACH\b|\bECS\b", "auto-debit mandate"), (r"\bATW\b|\bATM\b", "ATM cash"),
    (r"NETFLIX|HOTSTAR|SPOTIFY|YOUTUBE|PRIME VIDEO|SONYLIV|ZEE5", "streaming subscription"),
    (r"\bCHGS\b", "charges fee"), (r"\bPOS\b", "card payment"), (r"\bBILLPAY\b", "bill payment"),
]


def aliases_for(text: str) -> str:
    found = []
    for pat, words in ALIASES:
        if re.search(pat, text, re.IGNORECASE) and words not in found:
            found.append(words)
    return ", ".join(found)


def _date_text(d: date | None) -> str:
    return d.strftime("%d %b %Y") if d else "undated"


def _month_text(m: str) -> str:
    return date.fromisoformat(m + "-01").strftime("%B %Y")


def txn_text(t: dict) -> str:
    direction = "debit" if t["debit"] else "credit" if t["credit"] else "zero-amount"
    amount = t["debit"] or t["credit"]
    merchant = (t.get("merchant") or "").title()
    extra = aliases_for(f"{t['description']} {t.get('merchant') or ''}")
    parts = [_date_text(t["date"]), f"{direction} {inr(amount)}", merchant,
             t.get("category") or "", t["description"]]
    if extra:
        parts.append(f"({extra})")
    return " · ".join(p for p in parts if p)


def build_chunks(conn: psycopg.Connection, stmt_id: str) -> list[dict]:
    txns = conn.execute(
        """SELECT t.id, t.date, t.description, t.merchant, t.debit, t.credit, c.name AS category
           FROM transactions t LEFT JOIN categories c ON c.id = t.category_id
           WHERE t.statement_id = %s AND t.duplicate_of IS NULL ORDER BY t.idx""",
        (stmt_id,)).fetchall()
    out: list[dict] = []
    for t in txns:
        out.append({"kind": "txn", "transaction_id": t["id"], "text": txn_text(t), "metadata": {
            "date": t["date"].isoformat() if t["date"] else None,
            "month": t["date"].strftime("%Y-%m") if t["date"] else None,
            "category": t["category"], "merchant": t["merchant"],
            "direction": "debit" if t["debit"] else "credit",
            "amount": t["debit"] or t["credit"]}})

    by_month: dict[str, list[dict]] = defaultdict(list)
    by_cat: dict[str, list[dict]] = defaultdict(list)
    for t in txns:
        if t["date"]:
            by_month[t["date"].strftime("%Y-%m")].append(t)
        if t["category"]:
            by_cat[t["category"]].append(t)
    for m, ts in sorted(by_month.items()):
        inc, exp = sum(t["credit"] for t in ts), sum(t["debit"] for t in ts)
        cats: dict[str, int] = defaultdict(int)
        merch: dict[str, int] = defaultdict(int)
        for t in ts:
            if t["debit"]:
                cats[t["category"] or "Uncategorised"] += t["debit"]
                merch[(t["merchant"] or "?").title()] += t["debit"]
        top_c = ", ".join(f"{c} {inr(v)}" for c, v in sorted(cats.items(), key=lambda x: -x[1])[:4])
        top_m = ", ".join(f"{c} {inr(v)}" for c, v in sorted(merch.items(), key=lambda x: -x[1])[:4])
        out.append({"kind": "month_summary", "transaction_id": None, "metadata": {"month": m},
                    "text": (f"{_month_text(m)} summary: income {inr(inc)}, spending {inr(exp)}, "
                             f"net {inr(inc - exp)} over {len(ts)} transactions. Top spending "
                             f"categories: {top_c}. Top merchants: {top_m}.")})
    for c, ts in sorted(by_cat.items()):
        total = sum(t["debit"] or t["credit"] for t in ts)
        merchants = sorted({(t["merchant"] or "?").title() for t in ts})
        months = sorted({t["date"].strftime("%B %Y") for t in ts if t["date"]})
        out.append({"kind": "category_summary", "transaction_id": None,
                    "metadata": {"category": c},
                    "text": (f"{c}: {inr(total)} over {len(ts)} transactions in "
                             f"{', '.join(months)}. Merchants: {', '.join(merchants[:12])}.")})

    for a in conn.execute(
            """SELECT a.type, a.explanation, a.transaction_id, t.date FROM anomalies a
               LEFT JOIN transactions t ON t.id = a.transaction_id
               WHERE a.statement_id = %s AND t.duplicate_of IS NULL ORDER BY a.id""",
            (stmt_id,)):
        label = a["type"].replace("_", " ")
        out.append({"kind": "anomaly", "transaction_id": a["transaction_id"],
                    "metadata": {"type": a["type"],
                                 "date": a["date"].isoformat() if a["date"] else None},
                    "text": f"Unusual / flagged ({label}): {a['explanation'] or ''}"})
    s = conn.execute("SELECT narrative, period FROM summaries WHERE statement_id = %s",
                     (stmt_id,)).fetchone()
    if s and s["narrative"]:
        out.append({"kind": "narrative", "transaction_id": None, "metadata": {},
                    "text": f"Statement summary ({s['period']}): {s['narrative']}"})
    return out


def _vec(v: list[float]) -> str:
    return "[" + ",".join(f"{x:.6f}" for x in v) + "]"


def index_statement(conn: psycopg.Connection, stmt_id: str, embedder: Embedder) -> dict:
    """Replace the statement's chunks. Returns counts per kind."""
    chunks = build_chunks(conn, stmt_id)
    vecs = embedder.embed_docs([c["text"] for c in chunks]) if chunks else []
    conn.execute("DELETE FROM chunks WHERE statement_id = %s", (stmt_id,))
    with conn.cursor() as cur:
        cur.executemany(
            """INSERT INTO chunks (statement_id, transaction_id, kind, text, embedding, metadata)
               VALUES (%s, %s, %s, %s, %s::vector, %s)""",
            [(stmt_id, c["transaction_id"], c["kind"], c["text"], _vec(v), Jsonb(c["metadata"]))
             for c, v in zip(chunks, vecs, strict=True)])
    conn.commit()
    counts: dict[str, int] = defaultdict(int)
    for c in chunks:
        counts[c["kind"]] += 1
    return dict(counts)
