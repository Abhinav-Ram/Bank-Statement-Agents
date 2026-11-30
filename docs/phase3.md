# Phase 3 spec: index, hybrid retrieval, query graph (SQL tools + RAG), golden Q&A

## Decisions
- **Embeddings run locally**: `fastembed` (ONNX, CPU, no torch) with `BAAI/bge-small-en-v1.5`
  (384-dim, ~70 MB download, cached in `data/cache/embed/`).
  - Statement text never leaves the machine for indexing, which matters for real statements.
  - It fits an 8 GB Mac and needs no API key or quota.
  - `EMBED_PROVIDER=local|openai` keeps the OpenAI-compatible `/embeddings` path as an
    alternative. Tests use a deterministic fake embedder (no network, no model).
- **Chat LLM unchanged** (Groq/Qwen) for the router and the answer. Each has a rule-based /
  template fallback, so the whole query graph runs with the LLM switched off (offline evals,
  quota-free testing).
- **Scope**: single user. Questions run over all ingested statements; filters narrow them by
  date, category, amount or statement.

## Index (graph A, after summarize: `index` node)
`chunks(id, statement_id, transaction_id NULL, kind, text, embedding vector(384), tsv, metadata)`

| kind | one chunk per | text (example) |
|---|---|---|
| `txn` | transaction | `05 Jan 2025 · debit ₹15,620.00 · HDB FINANCIAL · EMI/Loans · ACH D- HDB FINANCIAL SERV-4539…` |
| `month_summary` | statement month | income, spending, top categories and merchants for the month |
| `category_summary` | category | total, count, merchants for the statement |
| `anomaly` | flagged item | type + explanation, linked to its transaction |
| `narrative` | statement | the summary narrative |

- **Indexes**: HNSW (cosine) on `embedding`; GIN on `tsv` (English full-text); trigram on `text`.
- **`metadata`**: date, month, category, amount, direction, merchant.
- **Re-indexing** a statement replaces its chunks. `scripts/index_existing.py` backfills
  statements saved before Phase 3.

## Graph B: query
```
question (+ chat history) → route → [sql_tools | retrieve | both] → answer (grounded, cited) → END
```
### Routing
`route` (LLM, strict schema) returns:
- the path: `sql` | `retrieval` | `hybrid`;
- pre-built tool calls with typed arguments;
- a retrieval query plus filters.

Without the LLM, keyword rules choose the path. A forced path (`sql`, `rag`, `hybrid`) is used
for the comparison eval.

### Pre-built SQL tools (`app/tools/sql_tools.py`, parameterised SQL only)

| Tool | What it returns |
|---|---|
| `spend_by_category` | Spend per category |
| `top_merchants` | The largest merchants |
| `monthly_totals` | Income, spending and net per month |
| `search_transactions` | Matches on merchant/description, amount range, date range, category, direction |
| `list_anomalies` | Flagged items |
| `balance_on` | The balance on a date |

Every tool returns rows plus the transaction ids behind them.

### Free-form SQL fallback (`app/tools/sql_guard.py`)
Used only when no tool fits. The LLM writes the query, and the guard enforces:
- one statement, `SELECT` only (CTEs allowed, no writes, no `INTO`);
- a table allowlist (`transactions`, `categories`, `statements`, `anomalies`, `summaries`);
- a function denylist (`pg_*`, `dblink`, `lo_*`, file and sleep functions, `set_config`…);
- a forced `LIMIT`;
- execution as a **read-only DB role** (`bank_ro`, SELECT on allowlisted tables only), inside
  a `READ ONLY` transaction with a `statement_timeout`.

### Hybrid retrieval (`app/retrieval/hybrid.py`)
1. Run three searches, all with the same metadata filters (date range, category, amount range,
   kind, statements):
   - vector search (cosine);
   - full-text search (`websearch_to_tsquery`);
   - trigram `word_similarity`, so messy merchants match ("amazon" → `AMZN MKTP`, "plumber" →
     `RAMESH PLUMBER`).
2. Merge them with **reciprocal-rank fusion** (k = 60).
3. **Light rerank**: a bonus for query tokens or amounts that appear in the chunk.

The result is chunks with transaction ids.

### Answer
The LLM answers from the returned rows only (strict schema: `answer`, `cited_ids`).
- **Guardrails**: cited ids must be among the returned rows (others are dropped), and every
  number in the answer must appear in the results (one regeneration, then the template).
- **Template answer**: without the LLM, a deterministic answer is built from the tool results /
  hits.
- **Output**: `{answer, citations: [{transaction_id, date, description, amount}], path,
  tools_used, retrieval_hits}`.
- **Chat memory**: the LangGraph Postgres checkpointer, keyed by thread id. The last turns go to
  the router, so follow-ups ("and in February?") work.

## Golden Q&A (`evals/qa.py`)
- **Database**: a dedicated eval database (`bank_agents_eval`), filled by ingesting fixed
  synthetic statements in skip mode, with no LLM.
- **Questions**: ~25, generated from ground truth, so every answer is known exactly.
  - **Aggregate**: "How much did I spend on Groceries in Jan 2025?", top merchant, monthly
    totals, a balance on a date. Scored by whether the expected number appears in the evidence
    (and the answer).
  - **Retrieval-first**: "the transfer to the plumber", "which subscriptions do I pay for",
    "unusual charges", "Amazon purchases" (messy strings), "how did spending change after
    January?". Scored by recall of the expected transaction ids in the cited/retrieved set.
- **Comparison**: each question is run as `sql`-only, `rag`-only and `hybrid` (routed).
  Results go to `data/evals/` and `eval_runs`.
- **Offline by default**: rule router + template answer, which scores the evidence each path
  finds. The LLM router and answer are scored in Phase 4b.

## Guardrail tests first
- SQL validator: rejects writes/DDL, multiple statements, unlisted tables, dangerous functions.
- Read-only role: a write fails even if the validator were bypassed.
- Tool arguments are validated, and amounts are converted to paise.
- RRF merge order.
- The answer check drops uncited or invented ids, and rejects invented numbers.
- Indexing writes one `txn` chunk per transaction and replaces chunks on re-index.

## Groq budget
Per question: route 1 + answer 1 (+1 regeneration at most), plus 1 if free-form SQL is used.
This phase's development is offline. The only Groq use is a ≤5-call smoke test of the two new
prompts.
