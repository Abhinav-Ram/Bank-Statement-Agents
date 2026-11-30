"""Hybrid retrieval over `chunks`: vector + full-text + trigram, same filters, merged by RRF.

vector   : cosine distance on bge embeddings (meaning: "streaming services" ~ Netflix)
fulltext : English tsvector, OR of the question's content words (exact words, stemmed)
trigram  : pg_trgm word similarity per content word (messy strings: "plumbr", "zomato ltd")
Each source returns its top `per_source`; reciprocal-rank fusion (k=60) merges them; a light
rerank adds a small bonus for content words / amounts that literally appear in the chunk.
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import date
from typing import Literal

import psycopg
from pydantic import BaseModel, ConfigDict

from app.retrieval.embed import Embedder

RRF_K = 60
STOP = set("""a an the and or of to in on at for from by with about into over after before
between during is are was were be been am do does did done have has had i me my mine we our you
your it its this that these those there what which who whom whose when where why how much many
any all some show list find tell give get got spend spent spending pay paid payment payments
please can could would should will shall money rs rupees inr total amount transactions
transaction statement month months""".split())  # noqa: SIM905

Kind = Literal["txn", "month_summary", "category_summary", "anomaly", "narrative"]


class RetrievalFilters(BaseModel):
    model_config = ConfigDict(extra="ignore")
    date_from: date | None = None
    date_to: date | None = None
    category: str | None = None
    min_amount: float | None = None  # rupees
    max_amount: float | None = None
    kinds: list[Kind] | None = None
    statement_ids: list[str] | None = None


class Hit(BaseModel):
    chunk_id: int
    kind: str
    text: str
    transaction_id: int | None
    statement_id: str
    score: float
    ranks: dict[str, int]  # source → 1-based rank (which searches found it)
    metadata: dict


def content_words(q: str) -> list[str]:
    words = re.findall(r"[a-z0-9]+", q.lower())
    return [w for w in dict.fromkeys(words) if len(w) >= 3 and w not in STOP and not w.isdigit()]


def numbers_in_query(q: str) -> list[int]:
    """Amounts mentioned in the question, in paise ('₹2,500', '2500 rupees')."""
    out = []
    for m in re.findall(r"\d[\d,]*(?:\.\d{1,2})?", q):
        v = m.replace(",", "")
        if v.isdigit() and len(v) == 4 and 1900 <= int(v) <= 2100:
            continue  # a year
        out.append(round(float(v) * 100))
    return out


def _filter_sql(f: RetrievalFilters) -> tuple[str, dict]:
    sql, p = [], {}
    if f.date_from or f.date_to:
        lo, hi = f.date_from or date.min, f.date_to or date.max
        sql.append("""((c.metadata->>'date') IS NOT NULL AND (c.metadata->>'date')::date
                         BETWEEN %(lo)s AND %(hi)s
                       OR (c.metadata->>'date') IS NULL AND (c.metadata->>'month') IS NOT NULL
                         AND (c.metadata->>'month') BETWEEN %(lo_m)s AND %(hi_m)s)""")
        p |= {"lo": lo, "hi": hi, "lo_m": lo.strftime("%Y-%m"), "hi_m": hi.strftime("%Y-%m")}
    if f.category:
        sql.append("c.metadata->>'category' = %(cat)s")
        p["cat"] = f.category
    if f.min_amount is not None:
        sql.append("(c.metadata->>'amount')::bigint >= %(amin)s")
        p["amin"] = round(f.min_amount * 100)
    if f.max_amount is not None:
        sql.append("(c.metadata->>'amount')::bigint <= %(amax)s")
        p["amax"] = round(f.max_amount * 100)
    if f.kinds:
        sql.append("c.kind = ANY(%(kinds)s)")
        p["kinds"] = list(f.kinds)
    if f.statement_ids:
        sql.append("c.statement_id = ANY(%(stmts)s)")
        p["stmts"] = f.statement_ids
    return (" AND ".join(sql) or "TRUE"), p


def _vector(conn, qvec: list[float], where: str, p: dict, n: int) -> list[int]:
    conn.execute("SET LOCAL hnsw.ef_search = 100")
    vec = "[" + ",".join(f"{x:.6f}" for x in qvec) + "]"
    return [r["id"] for r in conn.execute(
        f"SELECT c.id FROM chunks c WHERE {where} ORDER BY c.embedding <=> %(qv)s::vector "
        f"LIMIT {int(n)}", p | {"qv": vec})]


def _fulltext(conn, words: list[str], where: str, p: dict, n: int) -> list[int]:
    if not words:
        return []
    tsq = " | ".join(words)  # OR: any content word may match; ts_rank orders by how many
    return [r["id"] for r in conn.execute(
        f"""SELECT c.id FROM chunks c, to_tsquery('english', %(tsq)s) q
            WHERE {where} AND c.tsv @@ q ORDER BY ts_rank(c.tsv, q) DESC LIMIT {int(n)}""",
        p | {"tsq": tsq})]


def _trigram(conn, words: list[str], where: str, p: dict, n: int) -> list[int]:
    if not words:
        return []
    return [r["id"] for r in conn.execute(
        f"""SELECT c.id, s FROM chunks c,
                   LATERAL (SELECT max(word_similarity(w, c.text)) AS s
                            FROM unnest(%(words)s::text[]) w) x
            WHERE {where} AND s >= 0.55 ORDER BY s DESC LIMIT {int(n)}""",
        p | {"words": words})]


def rrf(rankings: dict[str, list[int]], k: int = RRF_K) -> dict[int, tuple[float, dict]]:
    """id → (fused score, {source: rank}). Earlier ranks and more sources score higher."""
    out: dict[int, list] = defaultdict(lambda: [0.0, {}])
    for source, ids in rankings.items():
        for rank, cid in enumerate(ids, 1):
            out[cid][0] += 1.0 / (k + rank)
            out[cid][1][source] = rank
    return {cid: (s, r) for cid, (s, r) in out.items()}


def search(conn: psycopg.Connection, query: str, embedder: Embedder,
           filters: RetrievalFilters | None = None, k: int = 10, per_source: int = 30,
           sources: tuple[str, ...] = ("vector", "fulltext", "trigram")) -> list[Hit]:
    f = filters or RetrievalFilters()
    where, p = _filter_sql(f)
    words = content_words(query)
    rankings: dict[str, list[int]] = {}
    with conn.transaction():
        if "vector" in sources:
            rankings["vector"] = _vector(conn, embedder.embed_query(query), where, p, per_source)
        if "fulltext" in sources:
            rankings["fulltext"] = _fulltext(conn, words, where, p, per_source)
        if "trigram" in sources:
            rankings["trigram"] = _trigram(conn, words, where, p, per_source)
    fused = rrf(rankings)
    if not fused:
        return []
    rows = {r["id"]: r for r in conn.execute(
        """SELECT id, kind, text, transaction_id, statement_id, metadata FROM chunks
           WHERE id = ANY(%s)""", (list(fused),))}
    amounts = set(numbers_in_query(query))
    hits = []
    for cid, (score, ranks) in fused.items():
        r = rows[cid]
        low = r["text"].lower()
        bonus = 0.004 * sum(w in low for w in words)  # light rerank: literal word overlap
        if amounts and (r["metadata"] or {}).get("amount") in amounts:
            bonus += 0.02  # the exact amount the question mentions
        hits.append(Hit(chunk_id=cid, kind=r["kind"], text=r["text"],
                        transaction_id=r["transaction_id"], statement_id=r["statement_id"],
                        score=round(score + bonus, 5), ranks=ranks, metadata=r["metadata"] or {}))
    hits.sort(key=lambda h: -h.score)
    return hits[:k]
